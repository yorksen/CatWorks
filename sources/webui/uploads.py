# 猫工坊（MaoGongFang）
# Copyright (C) 2026 yorksen, yangsu, 不屑猫
#
# 本文件依据 GNU Affero 通用公共许可证第 3 版（AGPL-3.0）发布：
# 可自由使用、修改与再分发，但衍生作品须同样以 AGPL-3.0 开放对应源码；
# 若通过网络向用户提供服务，须向这些用户提供完整对应源码。
# 商业闭源使用需另行取得商业许可，详见项目根目录 COMMERCIAL-LICENSE.md。
#
# 作者：yorksen, yangsu, 不屑猫
# 日期：2026-12-23
# SPDX-License-Identifier: AGPL-3.0-only
"""webui.uploads — 问答附件解析、multipart 解析、zip 解压与 doc→md 转换。"""

import hashlib
import json
import os
import posixpath
import re
import shutil
import sys
import tempfile
import threading
import zipfile
from io import BytesIO
from pathlib import Path
from urllib.parse import unquote

from sources.core.paths import BASE, SESSION_FILES_DIR

from sources.docproc import doc_rebuilder
from sources.docproc import doc_to_md
from sources.docproc import md_parser
from sources.docproc import pdf_to_md
from sources.docproc import txt_to_md
from sources.docproc import word_to_md
from sources.imggen import image_io
from sources.media import media_io

from .sessions import ASSETS_DIR

# ============================== 上传允许的扩展名与临时上下文限制 ==============================

# 上传允许的扩展名（与 Raw 支持的文件类型一致；.txt 入库前转为 .md）
UPLOAD_EXTENSIONS = {".md", ".txt", ".doc", ".docx", ".pdf"}


# ============================== 中断安全落盘与残留清理 ==============================

_PART_SUFFIX = ".part"

# 原子写入统一由 core.fs_atomic 提供；此处保留同名导入，兼容既有调用方与测试。
from sources.core.fs_atomic import (  # noqa: E402
    atomic_write_bytes,
    atomic_write_text,
)


# 解析工作目录前缀（api_ask 的 wiki_ctx_、api_assets 的 wiki_asset_）
_STALE_TEMP_PREFIXES = ("wiki_ctx_", "wiki_asset_")
# 残留清理的年龄阈值：太新的目录可能属于另一个正在运行的实例，跳过。
# 与 .staging 孤儿清理、传输卡死兜底统一为 30 分钟。
_STALE_MIN_AGE = 1800.0


def cleanup_stale_artifacts(min_age=_STALE_MIN_AGE):
    """清理上次进程被强杀时遗留的中间产物（启动时调用，幂等）。

    覆盖两类残留：
      1. 系统临时目录下 wiki_ctx_* / wiki_asset_* 解析工作目录；
      2. 资产库与 SessionFiles 目录下原子写残留的隐藏 ``*.part`` 文件。
    单条失败不影响其余条目；返回成功清理的条目数。
    """
    import time

    now = time.time()
    removed = 0

    tmp_root = Path(tempfile.gettempdir())
    try:
        entries = list(tmp_root.iterdir())
    except OSError:
        entries = []
    for entry in entries:
        try:
            if not entry.is_dir() or not entry.name.startswith(_STALE_TEMP_PREFIXES):
                continue
            if now - entry.stat().st_mtime < min_age:
                continue
            shutil.rmtree(entry, ignore_errors=True)
            removed += 1
        except OSError:
            continue

    for root in (ASSETS_DIR, SESSION_FILES_DIR):
        if not root.is_dir():
            continue
        try:
            for part in root.rglob("*" + _PART_SUFFIX):
                if not part.name.startswith("."):
                    continue
                try:
                    if now - part.stat().st_mtime < min_age:
                        continue
                    part.unlink()
                    removed += 1
                except OSError:
                    continue
        except OSError:
            continue

    # 统一暂存目录：超过阈值的 op_id 目录可安全删除
    try:
        from sources.core import fs_atomic
        removed += fs_atomic.sweep_staging(min_age)
    except Exception:
        pass

    # 会话创建事务：清理「有 .creating 标记且会话库无记录」的孤儿目录
    try:
        from .sessions import reconcile_creating_dirs
        removed += reconcile_creating_dirs()
    except Exception:
        pass

    # 会话导入事务：清理进程重启遗留的 .importing 半拉子会话
    try:
        from .session_transfer import reconcile_import_markers
        removed += reconcile_import_markers()
    except Exception:
        pass

    # 知识库写时复制的切换残留（新库未接替、旧库备份未删）
    try:
        from sources.core import app_core
        for stale in (app_core.WIKI_DIR / "vector_db.next",
                      app_core.WIKI_DIR / "vector_db.old"):
            if stale.exists() and now - stale.stat().st_mtime >= min_age:
                shutil.rmtree(stale, ignore_errors=True)
                removed += 1
        for suffix in (".next.db", ".next.db-wal", ".next.db-shm"):
            p = app_core.WIKI_DIR / f"wiki_index{suffix}"
            if p.exists() and now - p.stat().st_mtime >= min_age:
                p.unlink(missing_ok=True)
                removed += 1
    except Exception:
        pass
    return removed


def cleanup_stale_artifacts_async():
    """后台线程执行残留清理，不阻塞服务启动。"""
    threading.Thread(target=cleanup_stale_artifacts, daemon=True).start()


def _parse_pinned_files(data):
    """从问答请求体中提取用户拖拽指定的文件名白名单。

    仅保留 Raw 目录中真实存在的基名（防路径穿越），去重；不限制数量。
    """
    raw = data.get("files", []) if isinstance(data, dict) else []
    if not isinstance(raw, list):
        return []
    existing = {p.name for p in doc_rebuilder.RAW_DIR.glob("*") if p.is_file()}
    out, seen = [], set()
    for f in raw:
        if not isinstance(f, str) or f in seen:
            continue
        if f in existing:
            out.append(f)
            seen.add(f)
    return out


# 临时上下文文件（外部拖入/选择，不入库不建索引）的限制
CONTEXT_EXTENSIONS = {".md", ".txt", ".doc", ".docx", ".pdf", ".json", ".lrc"}
CONTEXT_MAX_UPLOAD_BYTES = 20 * 1024 * 1024   # 单文件上传大小上限 20MB
CONTEXT_MAX_TEXT_CHARS = 20000                # 单篇解析文本回传上限


def _parse_external_docs(data):
    """校验问答请求体中的外部文档，返回清洗后的列表。

    两类条目：
      普通附件  {name, text}          —— 前端已解析的全文；
      引用条目  {name, ref: True, kind} —— 只按名引用此前发送过的文件，
      内容由 resolve_ref_docs 按会话缓存/资产目录解析，不重复传输全文。
    name 保留资产相对路径（含子目录，如 "报告/notes.md"），供 LLM 调用
    read_file 时准确定位；但禁止路径穿越（..）和绝对路径。
    """
    raw = data.get("external_docs", []) if isinstance(data, dict) else []
    if not isinstance(raw, list):
        return []
    out, seen = [], set()
    for d in raw:
        if not isinstance(d, dict):
            continue
        name = d.get("name", "")
        text = d.get("text", "")
        if not isinstance(name, str) or not isinstance(text, str):
            continue
        name = name.strip().strip('/')
        # 安全：禁止路径穿越与绝对路径
        if not name or '..' in name.split('/') \
                or name.startswith('/') or name.startswith('\\'):
            continue
        is_image = Path(name).suffix.lower() in image_io.IMAGE_INPUT_SUFFIXES
        if d.get("ref") or is_image:
            # 引用条目：仅携带名字与来源类型（ext/asset/asset-folder），
            # 无需后缀校验（资产文件夹没有扩展名），文本由后端解析；
            # key 为落盘文件名（见 save_session_ext_file），跨启动按 key 回读
            kind = d.get("kind", "ext")
            if kind not in ("ext", "asset", "asset-folder"):
                kind = "ext"
            entry = {"name": name, "text": "", "ref": True, "kind": kind}
            key = d.get("key", "")
            if isinstance(key, str) and _EXT_KEY_RE.match(key) and '..' not in key:
                entry["key"] = key
            ident = ("asset-folder" if kind == "asset-folder" else kind, key or name)
            if ident in seen:
                continue
            seen.add(ident)
            out.append(entry)
            continue
        if Path(name).suffix.lower() not in CONTEXT_EXTENSIONS:
            continue
        entry = {"name": name, "text": text[:CONTEXT_MAX_TEXT_CHARS]}
        # 会话资产目录中的真实文件：保留 kind 供 build_pinned_context 给出
        # read_file/write_file_content 引导；外部临时附件（ext/缺省）不带 kind，
        # 内容已随消息给出，禁止 LLM 再去文件系统查找
        kind = "asset" if d.get("kind") == "asset" else "ext"
        if kind == "asset":
            entry["kind"] = "asset"
        key = d.get("key", "")
        if isinstance(key, str) and _EXT_KEY_RE.match(key) and '..' not in key:
            entry["key"] = key
        # 去重按「来源 + 身份」：资产相对路径与外部 key‖名 同名也不互相吞
        ident = (kind, key or name)
        if ident in seen:
            continue
        seen.add(ident)
        out.append(entry)
    return out


# ============================== 会话级外部文档缓存（引用解析） ==============================

# sid -> {key: 解析文本}。引用型附件发送时只带名字/key，内容从这里取回，
# 避免同一文件的内容在请求中重复传输。仅存内存，随进程退出销毁；
# 跨启动的持久化由 SessionFiles 落盘（见下方 save/load_session_ext_file）。
# 缓存按「总字节」设上限（不是按文档数）：磁盘上的 SessionFiles 才是权威源，
# 淘汰只影响读取性能，不影响任何附件能否被引用/解析。
_SESSION_DOC_CACHE = {}
_SESSION_DOC_BYTES = {}
_SESSION_DOC_CACHE_BYTES = 256 * 1024 * 1024


def store_session_docs(sid, docs):
    """把本次请求携带全文的外部文档存入会话缓存（引用条目按名/key取回用）。

    缓存键优先用落盘 key（同名不同内容的文件各自独立），无 key 时退回文件名
    （兼容旧版前端/旧会话恢复的数据）。
    """
    if not sid:
        return
    bucket = _SESSION_DOC_CACHE.setdefault(sid, {})
    total = _SESSION_DOC_BYTES.get(sid, 0)
    for d in docs:
        name, text = d.get("name"), d.get("text")
        if name and isinstance(text, str) and text:
            k = d.get("key") if isinstance(d.get("key"), str) and d.get("key") else name
            old = bucket.pop(k, None)      # 重新存入即移到末尾（近似 LRU）
            if old is not None:
                total -= len(old.encode("utf-8"))
            bucket[k] = text
            total += len(text.encode("utf-8"))
    while total > _SESSION_DOC_CACHE_BYTES and bucket:
        oldest = next(iter(bucket))
        total -= len(bucket.pop(oldest).encode("utf-8"))
    _SESSION_DOC_BYTES[sid] = total


def drop_session_docs(sid):
    """会话删除时清理其缓存。"""
    _SESSION_DOC_CACHE.pop(sid, None)
    _SESSION_DOC_BYTES.pop(sid, None)


# ============================== 会话外部文件落盘（SessionFiles） ==============================

# 每个会话在 Workspace/SessionFiles/<sid>/ 下保存拖入的外部文件解析文本：
# - 文件名 = 原名去扩展名 + 内容 md5 前 8 位 + ".md"，同名同内容自动去重复用，
#   同名不同内容因哈希不同而共存（芯片显示原名，内部按 key 定位）；
# - 会话删除时整目录清除；应用重启后仍可按 key 回读（双击预览/引用解析）。
# 目录常量统一由 sources.core.paths 提供。

# key 合法字符：须与 _BAD_STEM_CHARS 保持同一字符集——即「文件名净化后可能保留的
# 任何字符」（中文、字母数字、点、连字符，以及全角括号等标点）都应接受，仅禁止
# Windows 非法字符 \/:*?"<>| 、控制符与空白。旧规则 ^[\w.-]{1,160}$ 只允许 \w，
# 会拒绝净化后仍保留的全角标点（如（）），造成「能落盘却读不回」的不对称 bug；
# ".." 由各调用方另行排除，防路径穿越。
_EXT_KEY_RE = re.compile(r'^[^\\/:*?"<>|\x00-\x1f\s]{1,160}$')
_SID_RE = re.compile(r'^[A-Za-z0-9_-]{1,64}$')
_BAD_STEM_CHARS = re.compile(r'[\\/:*?"<>|\x00-\x1f\s]')

# ============================== 跨平台上传名净化与控制台安全打印 ==============================

# Windows（NTFS）文件名非法字符：< > : " / \ | ? * 及 0x00-0x1f 控制符。
# macOS（APFS）允许这些字符，故以下净化仅在 sys.platform == "win32" 时生效，
# 保证 mac 侧上传命名行为与修复前完全一致。
_WIN_ILLEGAL_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
# Windows 保留设备名（不区分大小写，带扩展名亦然），不能作为文件 stem
_WIN_RESERVED_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


def sanitize_upload_name_for_os(name):
    """按目标操作系统净化上传文件名（保留扩展名）。

    Windows 下 NTFS 不允许 < > : " / \\ | ? * 与控制符，且文件名不得以点/空格
    结尾、不得为裸保留设备名；直接写盘会抛 OSError(Errno 22)，进而令上传 handler
    线程崩溃、前端报 "Failed to fetch"。此处把非法字符替换为 "_"、去尾部点/空格、
    给保留名加前缀，净化后继续入库（不丢弃用户文件）。
    macOS 下原样返回，不影响既有实现。
    """
    if sys.platform != "win32":
        return name
    stem, dot, ext = name.rpartition(".")
    if not dot:                      # 无扩展名（上传路径已校验扩展名，此行仅兜底）
        stem, ext = name, ""
    stem = _WIN_ILLEGAL_CHARS.sub("_", stem).rstrip(" .")
    if stem.upper() in _WIN_RESERVED_NAMES:
        stem = "_" + stem
    if not stem:
        stem = "file"
    return f"{stem}.{ext}" if ext else stem


def safe_print(*args, **kwargs):
    """print 的编码安全包装。

    Windows 打包（windowed）应用中 stdout 编码可能非 UTF-8（如 cp936），此时打印
    emoji/生僻字符会抛 UnicodeEncodeError，反噬业务流程（曾致上传 handler 崩溃 →
    "Failed to fetch"）。这里降级为「按控制台编码替换不可编码字符」，并吞掉打印
    本身的一切异常，确保日志永不阻断主流程。mac 侧 stdout 为 UTF-8，行为不变。
    """
    try:
        print(*args, **kwargs)
    except UnicodeEncodeError:
        try:
            enc = getattr(sys.stdout, "encoding", None) or "utf-8"
            print(*(str(a).encode(enc, "replace").decode(enc, "replace")
                    for a in args), **kwargs)
        except Exception:
            pass
    except Exception:
        pass


def session_ext_dir(sid):
    """会话外部文件子目录（不存在则连同 Workspace 一起懒创建）。"""
    if not isinstance(sid, str) or not _SID_RE.match(sid) or '..' in sid:
        raise ValueError("非法会话 ID")
    d = SESSION_FILES_DIR / sid
    d.mkdir(parents=True, exist_ok=True)
    return d


def save_session_ext_file(sid, name, text):
    """把外部文件解析文本落盘到会话临时目录，返回定位 key（文件名）。

    同名同内容 → 哈希相同 → 复用已有文件；同名不同内容 → 哈希不同 → 共存。
    .txt 保留原扩展名（可直接回读/下载），其余文本类仍落为 .md。
    失败返回 None（落盘属增强能力，不阻塞解析主流程）。
    """
    try:
        stem = _session_ext_stem(name)
        h8 = hashlib.md5(text.encode('utf-8')).hexdigest()[:8]
        ext = ".txt" if Path(name).suffix.lower() == ".txt" else ".md"
        key = f"{stem}.{h8}{ext}"
        d = session_ext_dir(sid)
        p = d / key
        if not p.exists():
            atomic_write_text(p, text)
        return key
    except Exception:
        return None


def save_session_ext_file_as(sid, key, text):
    """按显式 key 落盘外部文件解析文本（富解析链路的 key 在解析期已确定）。

    与 save_session_ext_file 的区别仅在于 key 由调用方给定——其哈希取自
    「改写图片引用前的文本」，与同批内嵌图片目录名 <stem>.<hash8> 保持一致，
    使删除 key 时可反推图片目录；其余安全校验与幂等语义相同。
    """
    try:
        if (not _EXT_KEY_RE.match(key) or '..' in key
                or Path(key).suffix.lower() not in (".md", ".txt")):
            return None
        d = session_ext_dir(sid)
        p = d / key
        if not p.exists():
            atomic_write_text(p, text)
        return key
    except Exception:
        return None


def load_session_ext_file(sid, key):
    """按 key 读取会话外部文件文本；不存在/非法返回 None。

    仅支持 .md/.txt 文本副本：图片等二进制 key 一律返回 None，绝不按文本读二进制。
    """
    if not isinstance(sid, str) or not isinstance(key, str):
        return None
    if not _EXT_KEY_RE.match(key) or '..' in key or not _SID_RE.match(sid) or '..' in sid:
        return None
    if Path(key).suffix.lower() not in (".md", ".txt"):
        return None
    try:
        d = SESSION_FILES_DIR / sid
        p = (d / key).resolve()
        p.relative_to(SESSION_FILES_DIR.resolve())   # 防路径穿越
    except (ValueError, OSError):
        return None
    try:
        if not p.is_file():
            return None
        return p.read_text(encoding='utf-8', errors='replace')
    except OSError:
        return None


def is_image_ext_key(key):
    """判断 key 是否为图片落盘副本（按扩展名）。"""
    return isinstance(key, str) and Path(key).suffix.lower() in image_io.IMAGE_INPUT_SUFFIXES


def _save_session_ext_binary(sid, name, data):
    """把外部二进制文件原样落盘到会话临时目录，返回定位 key（文件名）。

    key = <清洗 stem>.<内容 md5 前 8 位><原扩展名>：同内容复用、同名不同内容共存。
    失败返回 None（落盘属增强能力，不阻塞解析主流程）。
    """
    try:
        ext = Path(name).suffix.lower()
        stem = _session_ext_stem(name)
        h8 = hashlib.md5(data).hexdigest()[:8]
        key = f"{stem}.{h8}{ext}"
        d = session_ext_dir(sid)
        p = d / key
        if not p.exists():
            atomic_write_bytes(p, data)
        return key
    except Exception:
        return None


def save_session_ext_image(sid, name, data):
    """把外部图片原样落盘到会话临时目录，返回定位 key（文件名）。"""
    return _save_session_ext_binary(sid, name, data)


def save_session_ext_media(sid, name, data):
    """把外部音频/视频原样落盘到会话临时目录，返回定位 key（文件名）。"""
    return _save_session_ext_binary(sid, name, data)


def load_session_ext_image(sid, key):
    """按 key 定位会话外部图片路径；非法/不存在/非图片返回 None。"""
    if not isinstance(sid, str) or not isinstance(key, str):
        return None
    if not _EXT_KEY_RE.match(key) or '..' in key or not _SID_RE.match(sid) or '..' in sid:
        return None
    if not is_image_ext_key(key):
        return None
    try:
        p = (SESSION_FILES_DIR / sid / key).resolve()
        p.relative_to(SESSION_FILES_DIR.resolve())   # 防路径穿越
    except (ValueError, OSError):
        return None
    try:
        if not p.is_file():
            return None
        return p
    except OSError:
        return None


def load_session_ext_rel_image(sid, rel):
    """按 images/<子目录>/<文件名> 嵌套 key 定位富解析图片；非法/不存在返回 None。

    与 load_session_ext_image（平铺 key，聊天粘贴图）互补：富解析内嵌图片按
    images/<stem>.<hash8>/ 子目录组织。逐段校验防路径穿越，最终必须落在
    SessionFiles/<sid>/images/ 之下。
    """
    if not isinstance(sid, str) or not isinstance(rel, str):
        return None
    if not _SID_RE.match(sid) or ".." in sid:
        return None
    rel = rel.replace("\\", "/")
    if not rel.startswith("images/") or not is_image_ext_key(rel):
        return None
    segs = rel.split("/")
    if any(s in ("", ".", "..") for s in segs):
        return None
    images_root = SESSION_FILES_DIR / sid / "images"
    try:
        p = (images_root / "/".join(segs[1:])).resolve()
        p.relative_to(images_root.resolve())   # 防路径穿越
    except (ValueError, OSError):
        return None
    try:
        return p if p.is_file() else None
    except OSError:
        return None


def _session_rel_path(sid, key):
    """把会话目录下的相对 key 解析为绝对路径（支持平铺与 videos/ 嵌套），失败返回 None。"""
    if not isinstance(sid, str) or not isinstance(key, str):
        return None
    if not _SID_RE.match(sid) or ".." in sid or not key.strip():
        return None
    rel = key.replace("\\", "/").strip("/")
    segs = rel.split("/")
    if any(s in ("", ".", "..") for s in segs):
        return None
    base = SESSION_FILES_DIR / sid
    try:
        p = (base / "/".join(segs)).resolve()
        p.relative_to(base.resolve())   # 防路径穿越
    except (ValueError, OSError):
        return None
    return p


def load_session_ext_media(sid, key):
    """按 key 定位会话外部音频/视频路径；支持平铺 key 与 "videos/视频-….mp4" 嵌套 key。

    非法、不存在或非媒体后缀一律返回 None，绝不按文本读取二进制。
    """
    if not isinstance(key, str) or media_io.media_kind(key) is None:
        return None
    p = _session_rel_path(sid, key)
    if p is None:
        return None
    try:
        return p if p.is_file() else None
    except OSError:
        return None


def _session_ext_stem(name):
    """外部文件名 → 落盘 key 使用的清洗 stem（与 save_session_ext_file 保持一致）。"""
    stem = _BAD_STEM_CHARS.sub('_', Path(name).stem).replace('..', '_').strip('._ ') or 'file'
    return stem[:80]


def find_session_ext_by_name(sid, name, suffix=None):
    """无 key 历史附件的兜底：按原文件名的 stem 扫描会话目录下「stem.<8位hash><后缀>」。

    返回匹配的 key 列表（0/1/多个；按文件修改时间**新→旧**排序，最新的在首位）。
    修复前拖入引用丢失 key 的历史消息可用本函数补救：恰好 1 个时可唯一回读；
    多个时调用方取第 0 项即是最新版本（最常见场景是用户多次拖入同一份文件）。
    非法 sid 返回空列表。suffix 为空时扫描文本副本 .md/.txt；图片等按原扩展名传入。
    """
    if not isinstance(sid, str) or not _SID_RE.match(sid) or '..' in sid:
        return []
    suffixes = (".md", ".txt") if not suffix else (suffix,)
    stem = _session_ext_stem(name)
    d = SESSION_FILES_DIR / sid
    if not d.is_dir():
        return []
    pats = [re.compile(r'^' + re.escape(stem) + r'\.[0-9a-f]{8}'
                       + re.escape(s.lower()) + r'$', re.IGNORECASE)
            for s in suffixes]
    out = []
    try:
        for p in d.iterdir():
            if p.is_file() and any(pat.match(p.name) for pat in pats):
                try:
                    mtime = p.stat().st_mtime
                except OSError:
                    mtime = 0
                out.append((mtime, p.name))
    except OSError:
        return []
    # 新 → 旧：mtime 大的排前面
    out.sort(key=lambda x: x[0], reverse=True)
    return [name for _, name in out]


def load_session_ext_by_name(sid, name):
    """按原文件名兜底回读：返回 (text, key, ambiguous)。

    - 唯一匹配：(文本, key, False)
    - 多个同名不同内容：**返回最新修改的那一份**（最稳妥启发式——
      用户重复拖入同一份文件时最新版本即最终版）；同时 ambiguous=True
      让上层知道存在多份，可选做额外提示。不再像旧版那样硬失败让用户手动删。
    - 无匹配/非法：(None, None, False)
    """
    candidates = find_session_ext_by_name(sid, name)
    if not candidates:
        return None, None, False
    # 永远取第 0 项（find_session_ext_by_name 已按 mtime 新→旧排好）
    key = candidates[0]
    ambiguous = len(candidates) > 1
    return load_session_ext_file(sid, key), key, ambiguous


def delete_session_ext_file(sid, key):
    """删除会话外部文件的落盘副本（输入框附件点 x 移除、且无历史消息引用时）。

    调用方必须先用 sessions.is_session_ext_key_referenced 确认无历史气泡引用，
    否则历史消息双击将无法回读。文件不存在视为删除成功（幂等）；
    sid/key 非法或删除失败返回 False。

    对 .md 类型 key 自动联动清理其富解析内嵌图片目录（images/<stem>.<hash8>/，
    目录名与 key 的哈希同源）；目录不存在（轻量解析产物）时静默跳过；
    图片等其他类型 key 不触发任何目录清理。
    """
    if not isinstance(sid, str) or not isinstance(key, str):
        return False
    if '..' in key:
        return False
    # 支持平铺附件 key 与 videos/… 这类嵌套 key（临时视频）
    p = _session_rel_path(sid, key)
    if p is None:
        return False
    try:
        p.unlink()
    except FileNotFoundError:
        pass
    except OSError:
        return False
    _cleanup_session_ext_images(sid, key)
    _cleanup_session_audio_splits(sid, key)
    return True


_AUDIO_SPLIT_SUFFIXES = (".wav", ".mp3", ".m4a", ".aac")


def _cleanup_session_audio_splits(sid, key):
    """删除临时音频时联动清理其切分子目录 audio_split/<源key无后缀>/（幂等）。

    仅对音频后缀生效；资产音频删除不走本函数，因此不会联动删除切片。
    """
    if Path(str(key or "")).suffix.lower() not in _AUDIO_SPLIT_SUFFIXES:
        return
    if not isinstance(sid, str) or not isinstance(key, str) or ".." in key:
        return
    rel = key.replace("\\", "/").strip("/")
    segs = [s for s in rel.split("/") if s and s != "."]
    if not segs:
        return
    parts = segs[:-1] + [Path(segs[-1]).stem]
    base = SESSION_FILES_DIR / sid / "audio_split"
    try:
        d = base.joinpath(*parts).resolve()
        d.relative_to((SESSION_FILES_DIR / sid).resolve())   # 防路径穿越
    except (ValueError, OSError):
        return
    shutil.rmtree(d, ignore_errors=True)
    # 顺手收掉空的 audio_split/ 父目录，避免留下空壳
    try:
        base.rmdir()
    except OSError:
        pass


# 富解析 .md key 的内嵌图片目录名模式：<stem>.<hash8>.md → images/<stem>.<hash8>/
_EXT_MD_KEY_RE = re.compile(r'^(.*)\.([0-9a-f]{8})\.md$', re.IGNORECASE)


def _cleanup_session_ext_images(sid, key):
    """删除 .md 落盘 key 关联的富解析图片目录（存在才删，幂等）。

    最后一个图片子目录删除后顺手收掉空的 images/ 父目录，不留空壳残留。
    """
    m = _EXT_MD_KEY_RE.match(key)
    if not m:
        return
    dir_name = f"{m.group(1)}.{m.group(2)}"
    try:
        images_root = (SESSION_FILES_DIR / sid / "images").resolve()
        d = (images_root / dir_name).resolve()
        d.relative_to(SESSION_FILES_DIR.resolve())   # 防路径穿越
    except (ValueError, OSError):
        return
    shutil.rmtree(d, ignore_errors=True)
    try:
        images_root.rmdir()   # 仅当为空时生效
    except OSError:
        pass


def drop_session_ext_dir(sid):
    """会话删除时清除其外部文件子目录。"""
    if not isinstance(sid, str) or not _SID_RE.match(sid) or '..' in sid:
        return
    import shutil
    shutil.rmtree(SESSION_FILES_DIR / sid, ignore_errors=True)


def _read_asset_text(assets_root, rel, kind):
    """读取资产文件/目录文本（引用解析用）；目录拼接全部文件内容。

    图片文件一律跳过（返回 None / 不参与拼接），绝不把二进制当文本读。
    """
    try:
        root = Path(assets_root).resolve()
        target = (root / rel).resolve()
        target.relative_to(root)   # 防路径穿越
    except (ValueError, OSError):
        return None
    try:
        if not target.exists():
            return None
        if target.is_file():
            if target.suffix.lower() in image_io.IMAGE_INPUT_SUFFIXES:
                return None
            return target.read_text(encoding="utf-8", errors="replace")
        parts = []
        for p in sorted(target.rglob("*")):
            if p.is_file() and p.suffix.lower() not in image_io.IMAGE_INPUT_SUFFIXES:
                try:
                    parts.append(p.read_text(encoding="utf-8", errors="replace"))
                except Exception:
                    pass
        return "\n\n".join(parts)
    except Exception:
        return None


def _collect_asset_images(assets_root, rel):
    """收集资产文件/目录内的图片路径，返回 [{"name": <rel>, "path": <abs>}]。"""
    out = []
    try:
        root = Path(assets_root).resolve()
        target = (root / rel).resolve()
        target.relative_to(root)   # 防路径穿越
        if not target.exists():
            return out
        candidates = [target] if target.is_file() else sorted(target.rglob("*"))
        for p in candidates:
            if not p.is_file() or p.suffix.lower() not in image_io.IMAGE_INPUT_SUFFIXES:
                continue
            try:
                item_rel = p.resolve().relative_to(root).as_posix()
            except ValueError:
                continue
            out.append({"name": item_rel, "path": str(p.resolve())})
    except (ValueError, OSError):
        return out
    return out


def resolve_ref_docs(sid, docs, assets_root=None):
    """把 ref 引用条目解析为真实文本：

    - ext           → 会话缓存（该文件首次发送时由 store_session_docs 存入），
      未命中且带 key 时回退到 SessionFiles 落盘文件（跨启动仍可解析）；
    - asset/asset-folder → 资产目录现读（内容以磁盘当前状态为准，无需缓存）。
    解析失败的条目替换为占位说明，让模型告知用户重新添加。
    解析后的条目保留 ref 标记，供 build_pinned_context 标注「引用」。
    """
    out = []
    for d in docs:
        if not d.get("ref"):
            out.append(d)
            continue
        name, kind = d["name"], d.get("kind", "ext")
        key = d.get("key", "")
        text = None
        suffix = Path(name).suffix.lower()
        # 图片条目必须先于文本缓存/落盘回读判定：图片没有文本内容，
        # 只产出 image_path（绝对路径）与一句说明，供 edit_image 解析参考图
        if kind == "ext" and media_io.media_kind(key or name):
            media = media_io.media_kind(key or name)
            path = load_session_ext_media(sid, key) if (sid and key) else None
            entry = {"name": name, "ref": True, "kind": f"media-{kind}",
                     "media": media,
                     "text": (f"（附件《{name}》为{'音频' if media == 'audio' else '视频'}文件，"
                             "无法解析其内容；查询规格或切分/截取时，把附件名"
                             + (f"或落盘 key「{key}」" if isinstance(key, str) and key else "")
                             + "作为 source 传给媒体工具）")}
            if isinstance(key, str) and key:
                entry["key"] = key
            if path is not None:
                entry["media_path"] = str(path)
            out.append(entry)
            continue
        if kind == "asset" and media_io.media_kind(name):
            media = media_io.media_kind(name)
            available = False
            if assets_root:
                try:
                    target = (Path(assets_root).resolve() / name).resolve()
                    target.relative_to(Path(assets_root).resolve())
                    available = target.is_file()
                except (ValueError, OSError):
                    available = False
            out.append({"name": name, "ref": True, "kind": "media-asset",
                        "media": media,
                        "text": (f"（资产{'音频' if media == 'audio' else '视频'}「{name}」，无法解析其内容；"
                                 "查询规格或切分/截取时，把该相对路径作为 source 传给媒体工具）"
                                 if available else
                                 f"（资产文件「{name}」不存在或已删除，请提示用户重新选择）")})
            continue
        if kind == "ext" and (is_image_ext_key(key) or suffix in image_io.IMAGE_INPUT_SUFFIXES):
            path = load_session_ext_image(sid, key) if (sid and key) else None
            if path is None and sid and suffix in image_io.IMAGE_INPUT_SUFFIXES:
                # 无 key（旧版前端/历史消息）按原名兜底，取最新一份
                for cand in find_session_ext_by_name(sid, name, suffix):
                    path = load_session_ext_image(sid, cand)
                    if path is not None:
                        key = cand
                        break
            if path is None:
                out.append({"name": name, "ref": True, "kind": "image-ext",
                            "text": f"（引用的参考图片「{name}」已不可用，"
                                    "请提示用户重新拖入后再试）"})
            else:
                entry = {"name": name, "ref": True, "kind": "image-ext",
                         "image_path": str(path),
                         "text": f"（用户拖入的参考图片，可用于 edit_image；引用名：{name}）"}
                if isinstance(key, str) and key:
                    entry["key"] = key
                out.append(entry)
            continue
        if kind == "asset" and suffix in image_io.IMAGE_INPUT_SUFFIXES:
            images = _collect_asset_images(assets_root, name) if assets_root else []
            image_path = images[0]["path"] if images else None
            if image_path is None:
                out.append({"name": name, "ref": True,
                            "text": f"（资产图片「{name}」不存在或已删除，"
                                    "请提示用户重新选择）"})
            else:
                out.append({"name": name, "ref": True, "kind": "image-asset",
                            "image_path": image_path,
                            "text": f"（资产图片，可用于 edit_image；路径：{name}）"})
            continue
        if kind == "ext":
            cache_key = key if (isinstance(key, str) and key) else name
            text = _SESSION_DOC_CACHE.get(sid or "", {}).get(cache_key)
            if text is None and sid:
                if key:
                    # 带 key：按 key 精确回读（同名不同内容各自独立）
                    text = load_session_ext_file(sid, key)
                else:
                    # 无 key（修复前产生的历史引用）：按文件名兜底。
                    # 新版本 load_session_ext_by_name 在同名多份时返回最新修改的那一份，
                    # 不再因为语义歧义硬失败；仍会把 ambiguous 标志回来，
                    # 但调用方直接用返回文本即可（用户场景大多是重复拖入同一份文件）。
                    text, _, _ = load_session_ext_by_name(sid, name)
        elif kind in ("asset", "asset-folder") and assets_root:
            text = _read_asset_text(assets_root, name, kind)
        if text is None:
            out.append({"name": name, "ref": True,
                        "text": f"（引用的文件「{name}」内容暂不可用："
                                f"临时附件内容未随本会话缓存，请提示用户重新添加该文件后引用）"})
        else:
            # key 必须继续透传：两个同名不同内容的 ext 引用要靠 key 在
            # build_pinned_context 中保持各自身份，否则会再次被按名去重吞掉一份；
            # asset 类保留 kind 以保留 read_file/write_file_content 引导
            entry = {"name": name, "text": text, "ref": True}
            if isinstance(key, str) and key:
                entry["key"] = key
            if kind in ("asset", "asset-folder"):
                entry["kind"] = kind
            if kind == "asset-folder" and assets_root:
                # 目录内图片不读二进制：改为清单，供固定上下文与 edit_image 使用
                images = _collect_asset_images(assets_root, name)
                if images:
                    entry["image_paths"] = images
            out.append(entry)
    return out


class ParseAborted(Exception):
    """解析任务被用户取消（前端移除占位 chip / 连接中断）时抛出，中止解析流程。"""


def _extract_context_file_text(name, payload, work_dir, progress=None, should_stop=None,
                               save_images=False, translate=False,
                               images_dest_root=None, images_dest_name=None):
    """把单个外部文件解析为纯文本（Markdown 形式），返回 (text, 图片子目录名或 None)。

    - .md：直接按 UTF-8 读取；translate 开启时对正文/表格做非中文附译；
    - .txt：识别编码并归一化换行后按 md 文本处理（无图片/表格），translate
      开启时同样附译；
    - .doc/.docx：复用 word_to_md 的解析逻辑（doc→docx→块→分页 md），再拼回文本；
    - .pdf：复用 pdf_to_md 的同一解析模块，拼回各物理页文本。
    解析中间产物全部落在 work_dir，调用方负责整体删除。

    save_images=True（「上传解析」开关开启）时提取内嵌图片、落盘并调用视觉模型
    生成描述；translate 控制非中文翻译（聊天框/资产面板仅在开启「上传解析」时
    传 True，知识库 Pipeline 恒为 True）。
    images_dest_root 给出图片最终落盘根目录（聊天框：
    SessionFiles/<sid>/images；资产面板：<目标目录>/images），子目录名规则：
      - images_dest_name 显式给出时直接使用（资产面板：与最终 .md 同 stem）；
      - 否则取「净化 stem + . + md5(改写前文本)[:8]」，与 save_session_ext_file
        的 key 哈希同源——同名不同内容的文件各自独立、互不覆盖，删除 .md key 时
        可由 key 反推该子目录（见 delete_session_ext_file）。
    md 文本中的图片相对引用同步改写为 images/<子目录名>/xxx.png，与最终落盘
    位置一致。未提供 images_dest_root 时按轻量档位解析（图片 [图片] 占位），
    避免产出悬空引用。

    富解析失败（如视觉模型配置异常）时自动降级为轻量档位重试，保住文本与表格，
    文件仍按解析成功返回（调用方无感知）。

    progress(pct)：可选进度回调，在 A~D 检查点分别上报解析进度 15/30/50/70
    （E=90 落盘、F=100 结果就绪由调用方负责）；should_stop()：可选停止标记
    检查，任一检查点命中即抛 ParseAborted，保证用户点 × 后能尽快中止。
    """
    def _ckpt(pct):
        if should_stop is not None and should_stop():
            raise ParseAborted(name)
        if progress is not None:
            progress(pct)

    suffix = Path(name).suffix.lower()
    _ckpt(15)   # A：文件字节读取完成（payload 已随请求体读入内存）
    if suffix in (".md", ".txt", ".json", ".lrc"):
        if suffix == ".md":
            text = payload.decode("utf-8", errors="replace")
        else:
            # .txt/.json/.lrc 无图片、无表格：识别编码并归一化换行后按 md 文本处理
            text = txt_to_md.convert_txt_to_md(payload)
        _ckpt(30)   # B：格式识别完成（纯文本无需转换）
        # JSON 是结构化文本，LRC 是时间轴歌词，翻译会改写键值/时间标签，故只对 .txt 附译
        if translate and suffix not in (".json", ".lrc"):
            text = word_to_md.translate_markdown(text)
        _ckpt(50)   # C：正文转换（含非中文附译）完成
        _ckpt(70)   # D：后处理与拼接完成
        return text, None

    # 富解析需要最终落盘根目录才能产出有效图片引用；未给出时按轻量档位处理
    rich = bool(save_images and images_dest_root is not None)

    # 解析/翻译阶段进度映射：解析器内部以 0~1 上报（word：解析完成 0.6、
    # 翻译完成 0.9；pdf：逐页线性），映射到 30~C 区间。开启翻译时翻译占额外
    # 份额，C 从 50 推迟到 65，让翻译耗时在进度条上可见；单调递增，避免
    # 降级重试时进度回退。
    conv_hi = 65 if translate else 50
    last_pct = [30]

    def _conv_progress(frac):
        if should_stop is not None and should_stop():
            raise ParseAborted(name)
        pct = round(30 + max(0.0, min(1.0, frac)) * (conv_hi - 30))
        if pct > last_pct[0]:
            last_pct[0] = pct
            if progress is not None:
                progress(pct)

    def _convert(with_images, with_translate):
        if suffix in pdf_to_md.SUPPORTED_EXTENSIONS:
            raw_path = work_dir / Path(name).name
            raw_path.write_bytes(payload)
            return pdf_to_md.convert_pdf_to_md(
                raw_path,
                out_dir=work_dir / "md",
                images_root=work_dir / "images",
                save_images=with_images,
                translate=with_translate,
                progress=_conv_progress,
            )
        if suffix in word_to_md.SUPPORTED_EXTENSIONS:
            raw_path = work_dir / Path(name).name
            raw_path.write_bytes(payload)
            return word_to_md.convert_word_to_md(
                raw_path,
                out_dir=work_dir / "md",
                images_root=work_dir / "images",
                convert_dir=work_dir / "convert",
                save_images=with_images,
                translate=with_translate,
                progress=_conv_progress,
            )
        raise ValueError("不支持的扩展名")

    _ckpt(30)   # B：格式识别完成、开始转换
    try:
        md_files = _convert(rich, translate)
    except Exception as e:
        if not rich:
            raise
        # AC-30：富解析失败（视觉模型不可用等）自动降级轻量档位（图片、翻译
        # 一并关闭，保证降级尽量成功），文件不进 skipped
        safe_print(f"[富解析降级] {name}：{type(e).__name__}: {e}，改用轻量档位重试")
        rich = False
        md_files = _convert(False, False)
    _ckpt(conv_hi)   # C：正文/分页转换（与翻译）完成

    def _page_no(p):
        m = re.search(r"page_(\d+)", p.name)
        return int(m.group(1)) if m else 0

    parts = [p.read_text(encoding="utf-8", errors="replace")
             for p in sorted(md_files, key=_page_no)]
    text = "\n\n".join(parts)
    _ckpt(70)   # D：文本后处理与拼接完成
    image_subdir = None
    if rich:
        text, image_subdir = _relocate_context_images(
            name, work_dir, text, images_dest_root, images_dest_name)
    return text, image_subdir


def encode_md_image_url(url):
    """把 md 图片引用 URL 中的空格与括号按 URL 规范百分号编码。

    Markdown 规范要求 URL 中的空格必须编码（否则标准解析器会在空格处截断）；
    括号虽在配对时合法，但会让「到最近的 ) 为止」的简易解析提前截断（资产
    重名后缀「 (1)」正是如此）。编码后形如 images/%E5%...%20%281%29/img.jpg，
    服务端路由 unquote 一次即可还原为磁盘原始路径。中文等非 ASCII 字符保留
    原样，保证 md 源码可读。
    """
    if not isinstance(url, str):
        return url
    return url.replace(" ", "%20").replace("(", "%28").replace(")", "%29")


def _relocate_context_images(name, work_dir, text, images_dest_root, images_dest_name):
    """把解析期落在 work_dir/images/<stem>/ 的内嵌图片迁移到最终目录，并把 md
    文本中的相对引用改写为 images/<子目录名>/。

    返回 (改写后的 text, 图片子目录名)；解析未产出任何图片或迁移失败时返回
    (原文本, None)。子目录名：images_dest_name 显式给出时直接使用；否则为
    「净化 stem + . + md5(改写前文本)[:8]」——与 save_session_ext_file 的 key
    哈希同源，同名不同内容的文件各自独立，删除 .md key 时可由 key 反推该目录。
    """
    src_dir = Path(work_dir) / "images" / Path(name).stem
    if not src_dir.is_dir():
        return text, None
    if images_dest_name:
        dir_name = images_dest_name
    else:
        stem = _session_ext_stem(name)
        h8 = hashlib.md5(text.encode("utf-8")).hexdigest()[:8]
        dir_name = f"{stem}.{h8}"
    dest_root = Path(images_dest_root)
    dest = dest_root / dir_name
    try:
        dest_root.mkdir(parents=True, exist_ok=True)
        if dest.exists():
            shutil.rmtree(dest, ignore_errors=True)   # 同内容重传：整体替换，幂等
        shutil.move(str(src_dir), str(dest))
    except OSError:
        return text, None
    # 解析器生成的引用形如 ../images/<原stem>/xxx.png（relpath：work_dir/md →
    # work_dir/images/<stem>），改写为相对最终 .md 所在目录的 images/<子目录>/
    # 子目录名（含资产重名后缀「 (1)」等）按 URL 规范编码，保证 md 引用合法
    new_text = text.replace(f"../images/{Path(name).stem}/",
                            f"images/{encode_md_image_url(dir_name)}/")
    return new_text, dir_name


def _unique_path(dest_dir, name):
    """在 dest_dir 下为 name 生成不冲突的路径（重名追加 (1)(2)）。"""
    dest_dir = Path(dest_dir)
    base = dest_dir / name
    if not base.exists():
        return base
    stem, suffix = Path(name).stem, Path(name).suffix
    i = 1
    while True:
        cand = dest_dir / f"{stem} ({i}){suffix}"
        if not cand.exists():
            return cand
        i += 1


def _safe_upload_rel_path(fname, target_dir):
    """把上传文件名安全解析到 target_dir 内，保留其中的相对目录结构。

    拖拽上传时文件名可能是形如「目录A/子目录/b.md」的相对路径；文件选择框
    上传时通常只是「b.md」。本函数统一处理两种情况：
      - 统一斜杠，丢弃空段与「.」段；
      - 出现「..」段一律拒绝（防目录穿越）；
      - 最终解析后的绝对路径必须仍在 target_dir 内。

    返回 (target_path, rel_posix)；不合法或越界时返回 (None, None)。
    """
    parts = []
    for seg in str(fname).replace("\\", "/").split("/"):
        if seg in ("", "."):
            continue
        if seg == "..":
            return None, None
        parts.append(seg)
    if not parts:
        return None, None
    target_dir = Path(target_dir)
    target = (target_dir.joinpath(*parts)).resolve()
    try:
        target.relative_to(target_dir.resolve())
    except ValueError:
        return None, None
    return target, "/".join(parts)


def _safe_zip_member_path(member_name, dest_dir):
    """安全解析 zip 成员路径到 dest_dir，防 Zip Slip。返回 None 表示越界。"""
    member_name = member_name.replace("\\", "/")
    # 去掉开头的 / 或 ./
    while member_name.startswith("/"):
        member_name = member_name[1:]
    member_name = member_name.lstrip("./")
    if not member_name:
        return None
    target = (Path(dest_dir) / member_name).resolve()
    dest_resolved = Path(dest_dir).resolve()
    try:
        target.relative_to(dest_resolved)
    except ValueError:
        return None
    return target


def _zip_rich_convert(member, name, data, md_target, skipped, should_stop=None):
    """zip 内 doc/docx/pdf 的富解析：与单文件上传同一链路，内嵌图片落盘到
    md 同级的 images/<stem>/ 子目录并生成视觉模型描述，同时执行英译中翻译。
    失败时把成员记入 skipped（不静默）；取消（ParseAborted）向上抛出。"""
    try:
        with tempfile.TemporaryDirectory(prefix="wiki_zip_") as work:
            md_text, _sub = _extract_context_file_text(
                name, data, Path(work),
                should_stop=should_stop,
                save_images=True, translate=True,
                images_dest_root=md_target.parent / "images",
                images_dest_name=md_target.stem)
        md_target.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(md_target, md_text)
    except ParseAborted:
        raise
    except Exception as e:
        skipped.append({"name": member,
                        "reason": f"转换失败：{type(e).__name__}: {e}"})


def _process_zip_upload(zip_data, dest_dir, skipped, save_images=False,
                        assets_root=None, batch_files=None,
                        batch_basenames=None, pending_md=None,
                        should_stop=None, created=None, created_dirs=None):
    """递归解压 zip 到 dest_dir，转换 doc/docx/pdf/txt 为 md，嵌套 zip 继续解压。

    - .md       写入（save_images=True 时等整包解压完再富解析图片引用，见下）
    - .txt      保留 .txt 写入（编码识别/换行归一化；save_images=True 时附译）
    - .doc/.docx 转换为 .md 写入（save_images=True 时走富解析链路，图片落盘到
      images/<stem>/；False 时保持 doc_to_md 轻量转换）
    - .pdf      按物理页解析后拼接为单个 .md 写入（save_images=True 时同样富解析）
    - .zip      递归解压到同名子目录
    - 其他文件   加入 skipped 列表，不写入

    save_images=True 时，整包（含嵌套 zip）解压完成后统一对 md 做图片引用富解析：
    把引用的同包图片复制到 <md 目录>/images/<md stem>/、改写引用并生成视觉描述。
    assets_root 为资产根（用于相对路径登记与越界校验）；batch_files /
    batch_basenames / pending_md 由顶层创建并共享给嵌套 zip。
    should_stop()：可选取消检查，命中即停止后续成员（单文件取消用）；
    created / created_dirs 记录本次解压新产出的文件与图片目录，供取消时清理。

    skipped 为 list[dict]，会就地追加 {"name": 原相对路径, "reason": 原因}。
    """
    dest_dir = Path(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    top_level = pending_md is None
    if top_level:
        pending_md = []
        batch_files = {} if batch_files is None else batch_files
        batch_basenames = {} if batch_basenames is None else batch_basenames
    root_path = Path(assets_root).resolve() if assets_root else None

    def _stop():
        return should_stop is not None and should_stop()

    def _rel_of(p):
        if root_path is None:
            return None
        try:
            return p.resolve().relative_to(root_path).as_posix()
        except (ValueError, OSError):
            return None

    if _stop():
        return
    try:
        zf = zipfile.ZipFile(BytesIO(zip_data))
    except zipfile.BadZipFile:
        skipped.append({"name": "(zip文件损坏)", "reason": "不是有效的 ZIP 文件"})
        return
    with zf:
        for member in zf.namelist():
            if _stop():
                return
            if member.endswith("/"):
                continue  # 目录条目
            target = _safe_zip_member_path(member, dest_dir)
            if target is None:
                skipped.append({"name": member, "reason": "路径越界，已忽略"})
                continue
            suffix = target.suffix.lower()
            data = zf.read(member)
            if suffix == ".md":
                target.parent.mkdir(parents=True, exist_ok=True)
                atomic_write_bytes(target, data)
                if created is not None:
                    created.append(target)
                rel = _rel_of(target)
                if save_images:
                    # 图片成员可能排在 md 之后，等整包解压完再统一解析
                    pending_md.append({"name": member, "target": target,
                                       "rel": rel or target.name})
                if rel:
                    batch_files[rel] = target
            elif suffix in (".json", ".lrc"):
                # JSON/LRC 资产：JSON 校验为合法 UTF-8 JSON，LRC 校验为可解码 UTF-8 文本；
                # 两者均按原文写入（不转 md、不解析），保证 MTV 等流程按相对路径直接读取
                is_json = suffix == ".json"
                try:
                    text = data.decode("utf-8-sig")
                    if is_json:
                        json.loads(text)
                except (UnicodeDecodeError, ValueError) as e:
                    label = "JSON 文件格式不合法" if is_json else "LRC 文件不是合法 UTF-8 文本"
                    skipped.append({"name": member, "reason": f"{label}：{e}"})
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                atomic_write_bytes(target, data)
                if created is not None:
                    created.append(target)
                rel = _rel_of(target)
                if rel:
                    batch_files[rel] = target
            elif suffix in media_io.MEDIA_SUFFIXES:
                # 音频/视频资产：校验后原样写入（保留子目录结构）
                reason = media_io.validate_media(target.name, data[:64])
                if reason:
                    skipped.append({"name": member, "reason": reason})
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                atomic_write_bytes(target, data)
                rel = _rel_of(target)
                if rel:
                    batch_files[rel] = target
            elif suffix in image_io.IMAGE_INPUT_SUFFIXES:
                # 图片资产：原样写入（保留子目录结构），校验不过则跳过
                kind, reason = image_io.validate_image(data, target.name)
                if reason:
                    skipped.append({"name": member, "reason": reason})
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                atomic_write_bytes(target, data)
                rel = _rel_of(target)
                if rel:
                    batch_files[rel] = target
                batch_basenames.setdefault(target.name.lower(), target)
            elif suffix == ".txt":
                # 纯文本保留 .txt（编码识别/换行归一化）；save_images（即「上传解析」）开启时附译
                txt_target = _unique_path(target.parent, target.name)
                try:
                    txt_target.parent.mkdir(parents=True, exist_ok=True)
                    txt_text = txt_to_md.convert_txt_to_md(data)
                    if save_images:
                        txt_text = word_to_md.translate_markdown(txt_text)
                    atomic_write_text(txt_target, txt_text)
                    if created is not None:
                        created.append(txt_target)
                    rel = _rel_of(txt_target)
                    if rel:
                        batch_files[rel] = txt_target
                except Exception as e:
                    skipped.append({"name": member,
                                    "reason": f"转换失败：{type(e).__name__}: {e}"})
            elif suffix in (".doc", ".docx"):
                # 转换为 .md，用唯一路径避免与已有 .md 重名覆盖
                md_target = _unique_path(target.parent, target.stem + ".md")
                if save_images:
                    images_dir = md_target.parent / "images" / md_target.stem
                    images_existed = images_dir.exists()
                    try:
                        _zip_rich_convert(member, target.name, data, md_target,
                                          skipped, should_stop=should_stop)
                    except ParseAborted:
                        return
                    if created is not None:
                        created.append(md_target)
                    if created_dirs is not None and not images_existed:
                        created_dirs.append(images_dir)
                    rel = _rel_of(md_target)
                    if rel:
                        batch_files[rel] = md_target
                    continue
                try:
                    with tempfile.NamedTemporaryFile(
                            suffix=suffix, delete=False) as tmp:
                        tmp.write(data)
                        tmp_path = tmp.name
                    md_text = doc_to_md.convert_docx_to_md(tmp_path) \
                        if suffix == ".docx" \
                        else doc_to_md.convert_doc_to_md(tmp_path, md_target)
                    # convert_doc_to_md 会写文件；convert_docx_to_md 返回文本
                    if suffix == ".docx":
                        md_target.parent.mkdir(parents=True, exist_ok=True)
                        atomic_write_text(md_target, md_text)
                    if created is not None:
                        created.append(md_target)
                    rel = _rel_of(md_target)
                    if rel:
                        batch_files[rel] = md_target
                except Exception as e:
                    skipped.append({"name": member,
                                    "reason": f"转换失败：{type(e).__name__}: {e}"})
                finally:
                    try:
                        os.unlink(tmp_path)
                    except Exception:
                        pass
            elif suffix in pdf_to_md.SUPPORTED_EXTENSIONS:
                # 转换为 .md（复用外部文件解析链路：分页解析后拼为单篇）
                md_target = _unique_path(target.parent, target.stem + ".md")
                if save_images:
                    images_dir = md_target.parent / "images" / md_target.stem
                    images_existed = images_dir.exists()
                    try:
                        _zip_rich_convert(member, target.name, data, md_target,
                                          skipped, should_stop=should_stop)
                    except ParseAborted:
                        return
                    if created is not None:
                        created.append(md_target)
                    if created_dirs is not None and not images_existed:
                        created_dirs.append(images_dir)
                    rel = _rel_of(md_target)
                    if rel:
                        batch_files[rel] = md_target
                    continue
                try:
                    with tempfile.TemporaryDirectory(prefix="wiki_zip_") as work:
                        md_text, _sub = _extract_context_file_text(
                            target.name, data, Path(work))
                    md_target.parent.mkdir(parents=True, exist_ok=True)
                    md_target.write_text(md_text, encoding="utf-8")
                    if created is not None:
                        created.append(md_target)
                    rel = _rel_of(md_target)
                    if rel:
                        batch_files[rel] = md_target
                except Exception as e:
                    skipped.append({"name": member,
                                    "reason": f"转换失败：{type(e).__name__}: {e}"})
            elif suffix == ".zip":
                # 嵌套 zip：解压到同名子目录（去掉 .zip 后缀），共享待解析 md 与
                # 同包文件登记，由顶层统一在整包解压完成后处理
                sub_dest = target.with_suffix("")
                sub_dest.mkdir(parents=True, exist_ok=True)
                _process_zip_upload(
                    data, sub_dest, skipped, save_images=save_images,
                    assets_root=assets_root, batch_files=batch_files,
                    batch_basenames=batch_basenames, pending_md=pending_md,
                    should_stop=should_stop,
                    created=created, created_dirs=created_dirs)
            else:
                skipped.append({"name": member, "reason": "不支持的文件类型"})

    # 整包（含嵌套 zip）解压完成：对 md 统一做图片引用富解析（失败降级保留原样）
    if top_level and save_images:
        for item in pending_md:
            if _stop():
                return
            images_dir = item["target"].parent / "images" / item["target"].stem
            images_existed = images_dir.exists()
            try:
                md_text = item["target"].read_text(
                    encoding="utf-8", errors="replace")
                new_text, n = enhance_asset_md_images(
                    md_text, item["rel"], item["target"],
                    assets_root or dest_dir,
                    batch_files=batch_files,
                    batch_basenames=batch_basenames)
                if n:
                    atomic_write_text(item["target"], new_text)
                    if created_dirs is not None and not images_existed:
                        created_dirs.append(images_dir)
                    safe_print(f"[上传解析] {item['name']} 图片 {n} 张")
            except Exception as e:
                # 降级：保留原样解压的 md，不中断整包
                safe_print(f"[上传解析降级] {item['name']}："
                           f"{type(e).__name__}: {e}")


# ============================== Markdown 图片引用收集与改写 ==============================

# 复用 md_parser 的图片引用正则与判定规则，保持口径一致
_IMAGE_REF_RE = md_parser._IMAGE_REF_RE
_REMOTE_RE = md_parser._REMOTE_RE
_IMAGE_SUFFIXES = md_parser._IMAGE_SUFFIXES
_split_image_ref = md_parser._split_image_ref


def scan_md_local_image_refs(md_text):
    """扫描 Markdown 文本中的本地图片引用，返回去重后的 src 列表（保持首次出现顺序）。

    本地图片：非远程（http/https/ftp/file/data:）且扩展名在 _IMAGE_SUFFIXES 中。
    src 可含空白（资产库导出的绝对路径含空格），通过 _split_image_ref 与 title 分离。
    """
    seen = set()
    refs = []
    for m in _IMAGE_REF_RE.finditer(md_text):
        src, _title = _split_image_ref(m.group(2))
        if _REMOTE_RE.match(src):
            continue
        if Path(src).suffix.lower() not in _IMAGE_SUFFIXES:
            continue
        if src not in seen:
            seen.add(src)
            refs.append(src)
    return refs


def rewrite_md_image_refs(md_text, rewrite_map):
    """按 rewrite_map（旧 src -> 新 src）改写 Markdown 中的图片引用。

    不在 rewrite_map 中的引用原样保留，title 一并保留。
    """
    if not rewrite_map:
        return md_text

    def _repl(m):
        alt = m.group(1)
        src, title = _split_image_ref(m.group(2))
        new_src = rewrite_map.get(src)
        if new_src is None:
            return m.group(0)
        if title:
            return f'![{alt}]({new_src} "{title}")'
        return f'![{alt}]({new_src})'

    return _IMAGE_REF_RE.sub(_repl, md_text)


def _batch_rel_join(base_rel, src):
    """把 md 内引用 src 按 md 所在批次目录 base_rel 归一化为批次相对路径。

    绝对路径、盘符路径与越界（含 ..）返回 None，防止跨目录误匹配。
    """
    rel = str(src).replace("\\", "/")
    if rel.startswith("/") or re.match(r"^[A-Za-z]:", rel):
        return None
    joined = posixpath.normpath(posixpath.join(base_rel or "", rel))
    if joined in (".", "..") or joined.startswith("../"):
        return None
    return joined


def enhance_asset_md_images(md_text, md_rel, md_path, assets_root,
                            batch_files=None, batch_basenames=None):
    """资产面板「上传解析」开启时对 .md 的富解析（图片落盘 + 视觉描述 + 附译）。

    把 md 引用的本地图片按以下顺序匹配：
      1. 相对 md 所在批次目录的同批文件；
      2. 同批完整相对路径；
      3. 资产目录中已存在的文件（相对 md 所在目录，防路径穿越）；
      4. 同批图片基名兜底。
    命中的图片复制到 <md 所在目录>/images/<md stem>/，引用改写为
    images/<md stem>/<文件名>；并调用视觉模型生成描述（结构图转 Mermaid），
    追加在引用之后。正文/表格结构与知识库 md 解析一致地保留，外文附中文翻译
    （与 doc/docx/pdf 开启上传解析时同一口径）。

    参数：
      md_text         原始 md 文本
      md_rel          md 相对上传目标目录的路径（正斜杠）
      md_path         md 最终落盘的绝对路径（决定 images 子目录位置）
      assets_root     资产根目录（越界校验基准）
      batch_files     {批次相对路径: 最终落盘绝对路径}，覆盖本批全部文件
      batch_basenames {小写文件名: 图片绝对路径}，仅本批图片
    返回 (改写后文本, 成功处理的图片引用数)；无匹配时原样返回。
    """
    batch_files = batch_files or {}
    batch_basenames = batch_basenames or {}
    md_path = Path(md_path)
    assets_root = Path(assets_root).resolve()
    images_dir = md_path.parent / "images" / md_path.stem
    md_dir_rel = posixpath.dirname(str(md_rel or "").replace("\\", "/"))
    copied = {}

    def _is_image(p):
        p = Path(p)
        return p.is_file() and p.suffix.lower() in _IMAGE_SUFFIXES

    def _resolve_once(src):
        rel = str(src).replace("\\", "/")
        # 1. 相对 md 所在批次目录的同批文件
        cand = _batch_rel_join(md_dir_rel, rel)
        if cand and cand in batch_files and _is_image(batch_files[cand]):
            return Path(batch_files[cand])
        # 2. 同批完整相对路径
        norm = posixpath.normpath(rel)
        if not (norm in (".", "..") or norm.startswith("../")
                or posixpath.isabs(norm)):
            p = batch_files.get(norm)
            if p and _is_image(p):
                return Path(p)
        # 3. 资产目录中已有文件（相对 md 所在目录）
        try:
            existing = (md_path.parent / rel).resolve()
            existing.relative_to(assets_root)
        except (ValueError, OSError):
            existing = None
        if existing is not None and _is_image(existing):
            return existing
        # 4. 同批图片基名兜底
        p = batch_basenames.get(Path(rel).name.lower())
        return Path(p) if p and _is_image(p) else None

    def _resolve(src):
        p = _resolve_once(src)
        if p is None and "%" in str(src):
            # 历史 md 可能保存了百分号编码的引用（空格/括号），解码后再试一次
            p = _resolve_once(unquote(str(src)))
        return p

    def _place(path):
        path = Path(path)
        if path in copied:
            return copied[path]
        images_dir.mkdir(parents=True, exist_ok=True)
        dest = md_parser._unique_target(images_dir, path.name, path)
        if not dest.exists():
            shutil.copy2(path, dest)
        copied[path] = dest
        return dest

    def _resolve_and_place(src):
        p = _resolve(src)
        return None if p is None else _place(p)

    def _make_src(_src, target):
        return encode_md_image_url(f"images/{md_path.stem}/{Path(target).name}")

    # 先附译正文/表格，再处理图片：图片描述本身已由视觉模型附中文，不重复翻译
    md_text = word_to_md.translate_markdown(md_text)
    return md_parser.process_images(md_text, _resolve_and_place, _make_src)


def raw_images_dir(raw_dir, stem):
    """返回 Raw 下该 Markdown 专属图片目录：Raw/images/<stem>/。"""
    return Path(raw_dir) / "images" / stem

