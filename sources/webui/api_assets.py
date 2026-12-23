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
"""webui.api_assets — 会话文件资产 CRUD 路由（/api/assets/*）。"""

import json
import mimetypes
import os
import re
import shutil
import tempfile
import threading
import time
import zipfile

# 视频/音频/图片等已高压缩过的二进制后缀，ZIP 里用 STORED 比 DEFLATED 快 1~2 个数量级，
# 且压缩收益接近 0；文本类后缀才值得用 DEFLATED。
_STORED_EXTS = frozenset(
    ".mp4 .mov .mkv .avi .wmv .flv .webm .m4v .mpeg .mpg .ts .wav .mp3 .flac .m4a "
    ".ogg .aac .wma .opus .jpg .jpeg .png .webp .gif .bmp .tiff .tif .psd .heic "
    ".pdf .docx .pptx .xlsx .odt .ods .odp "
    ".zip .7z .rar .bz2 .gz .xz .iso"
    .split()
)


def _compression_for(path_like):
    """按文件后缀选 ZIP 压缩方式。文本/代码走 DEFLATED，媒体/归档走 STORED。"""
    if not path_like:
        return zipfile.ZIP_DEFLATED
    ext = Path(str(path_like)).suffix.lower()
    return zipfile.ZIP_STORED if ext in _STORED_EXTS else zipfile.ZIP_DEFLATED


# ==============================================================
#  下载任务注册中心：异步打包 + 进度查询
# --------------------------------------------------------------
#  POST  /download_start → 立刻返回 task_id，后台线程打包
#  GET   /download_status?task_id=... → 返回 {status, pct, ...}
#  GET   /download_result?task_id=... → 流式返回临时 zip，用完清理
#
#  状态机： packing → ready → (result 消费后清理)
#                       └───→ error
#  5 分钟没被访问（没轮询 status/没拿 result）的任务会被清理线程扔了。
# ==============================================================
_DOWNLOAD_TASKS = {}          # task_id -> 任务状态字典
_DOWNLOAD_TASKS_LOCK = threading.Lock()
_DOWNLOAD_TASK_TTL = 300      # 秒


def _tidy_download_tasks():
    """删除超时任务（不在热路径上，每次查询顺便清）。"""
    now = time.time()
    with _DOWNLOAD_TASKS_LOCK:
        dead = [tid for tid, t in _DOWNLOAD_TASKS.items()
                if now - t.get("created_at", 0) > _DOWNLOAD_TASK_TTL]
        for tid in dead:
            t = _DOWNLOAD_TASKS.pop(tid, None)
            if t is not None and t.get("ready_path"):
                try:
                    os.remove(t["ready_path"])
                except OSError:
                    pass


def _download_busy_conflict(target):
    """目标是否与 packing 中的下载任务冲突。

    创建下载任务时登记了本次涉及的每个文件的绝对路径；删除前在下载任务锁内
    检查：目标路径等于某个登记文件，或目标目录是某个登记文件的祖先目录，
    即视为冲突（spec §6.3）。任务进入 ready / error 后不再拦截。
    """
    try:
        target_abs = os.path.normcase(os.path.abspath(str(target)))
    except OSError:
        return False
    with _DOWNLOAD_TASKS_LOCK:
        files = []
        for task in _DOWNLOAD_TASKS.values():
            if task.get("status") == "packing":
                files.extend(task.get("files") or [])
    if not files:
        return False
    prefix = target_abs.rstrip(os.sep) + os.sep
    for f in files:
        try:
            file_abs = os.path.normcase(os.path.abspath(str(f)))
        except OSError:
            continue
        if file_abs == target_abs or file_abs.startswith(prefix):
            return True
    return False


def _spawn_pack_thread(task_id, items, final_arc, dl_name, ctype,
                       single_direct, docx_converted, n_items):
    """后台线程：把 items 打包成 zip，实时更新任务进度。

    items 是收集阶段生成的 (top_name, inner_rel, Path) 三元组；
    final_arc(top, inner) → ZIP 内完整路径字符串；
    docx_converted 非空时（docx 格式走了 md→docx），直接用它而不是 items。
    """
    task = _DOWNLOAD_TASKS.get(task_id)
    if task is None:
        return
    total_bytes = task["total_bytes"]
    if single_direct:
        # 单文件直传：直接把 payload 放好，跳过打包
        try:
            _, _, target = items[0]
            task["payload"] = target.read_bytes()
            task["status"] = "ready"
            task["packed_bytes"] = total_bytes
        except Exception as e:
            task["status"] = "error"
            task["error"] = f"读取文件失败：{type(e).__name__}: {e}"
        return

    try:
        tf = tempfile.NamedTemporaryFile(delete=False, suffix=".zip")
        tf_path = tf.name
        tf.close()

        packed = 0
        with zipfile.ZipFile(tf_path, "w") as zf:
            if docx_converted:
                # docx 分支已经把 md→docx 转好，直接用 (arc, bytes, _ok) 三元组
                for arc, data, _ok in docx_converted:
                    zf.writestr(
                        zipfile.ZipInfo(arc), data,
                        compress_type=_compression_for(arc))
                    packed += len(data)
                    task["packed_bytes"] = packed
            else:
                for top_name, inner_rel, target in items:
                    data = target.read_bytes()
                    zf.writestr(
                        zipfile.ZipInfo(final_arc(top_name, inner_rel)),
                        data, compress_type=_compression_for(target))
                    packed += len(data)
                    task["packed_bytes"] = packed

        task["ready_path"] = tf_path
        task["dl_size"] = os.path.getsize(tf_path)
        task["packed_bytes"] = total_bytes
        task["status"] = "ready"
    except Exception as e:
        task["status"] = "error"
        task["error"] = f"{type(e).__name__}: {e}"
        # 失败也把临时文件清了
        if tf_path:
            try:
                os.remove(tf_path)
            except OSError:
                pass


# AssetsApiMixin 上挂一个辅助方法，让 download / download_result 分支共用
def _api_assets_do_download_result(self, task_id, task):
    """下发 ready 任务的最终字节流，下发后清理临时文件和注册条目。

    清理逻辑放在 finally 里：即使 wfile.write 到一半客户端断连（socket 抛异常），
    临时文件也会立刻被删掉，不残留到 5 分钟 TTL。函数无论成功还是抛异常都
    吞掉异常并 return True，避免 handler 把请求当成未处理的再走 404 分支。
    """
    try:
        if task.get("payload") is not None:
            self._send_download(task["payload"], filename=task["dl_name"],
                                content_type=task["ctype"])
        elif task.get("ready_path"):
            self._send_download(
                filepath=task["ready_path"], filename=task["dl_name"],
                content_type=task["ctype"], size=task.get("dl_size"))
        else:
            self._send_json(
                {"ok": False, "error": "任务未生成可下载内容"}, 500)
    except Exception as e:
        # 客户端断连 / 写 socket 失败：日志后 return True，清理由 finally 兜底
        import sys as _sys
        print(f"[download_result] 下发中断：{type(e).__name__}: {e}",
              file=_sys.stderr)
    finally:
        path = task.get("ready_path")
        if path:
            try: os.remove(path)
            except OSError: pass
        _DOWNLOAD_TASKS.pop(task_id, None)
    return True

from hashlib import md5
from io import BytesIO
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from sources.docproc import doc_to_md
from sources.docproc import pdf_to_md
from sources.core import editor_state
from sources.core import fs_atomic
from sources.core import recycle_bin
from sources.docproc import md_to_word
from sources.imggen import image_io
from sources.media import media_io
from sources.mediaops import naming
from sources.mediaops.tools import (
    merge_local_videos,
    resolve_split_seconds,
    split_local_audio,
)

from .api_ask import _PARSE_TASKS, _TASK_ID_RE, _parse_tasks_lock
from .assets import (
    _assets_root,
    _build_tree,
    _safe_assets_path,
    copy_asset_paths,
    move_asset_paths,
)
from .multipart import parse_multipart
from sources.core.fs_atomic import is_disk_full
from .uploads import (
    ParseAborted,
    _extract_context_file_text,
    _process_zip_upload,
    _safe_upload_rel_path,
    _unique_path,
    atomic_write_bytes,
    atomic_write_text,
    enhance_asset_md_images,
    safe_print,
)

# 资产上传安全限制（模块级常量，便于测试 monkeypatch）
ASSET_MAX_UPLOAD_BYTES = 100 * 1024 * 1024   # 单文件 100MB

# 资产上传「按文件取消」预登记：删除上传占位行的取消请求，可能先于上传 handler
# 读完 multipart body（此时 task 尚未注册）到达本地服务，先按 task_id 记下来，
# 上传 handler 注册任务时合并进 task["cancel"]。过期条目在下次写入时顺带清理。
_UPLOAD_CANCELS = {}            # task_id -> {"files": set[str], "at": monotonic}
_UPLOAD_CANCEL_TTL = 3600.0


def _read_asset_content(path, suffix):
    """读取会话资产文件的文本内容。

    支持：.md 直接读；.docx/.doc 用 doc_to_md 转 md；.pdf 用 pdf_to_md 抽文本。
    其它后缀（.txt、.json、.lrc 等可读纯文本）回退到 read_text；完全不可读的二进制则抛异常。
    该接口不写盘，纯读取转换结果返回。
    """
    if suffix == ".md":
        return path.read_text(encoding="utf-8", errors="replace")

    if suffix == ".docx":
        return doc_to_md.convert_docx_to_md(path)

    if suffix == ".doc":
        # 真 OLE .doc：LibreOffice 转 docx → convert_docx_to_md；失败时 olefile 抽纯文本兜底
        fmt = doc_to_md.sniff_word_format(path)
        if fmt == "docx":
            return doc_to_md.convert_docx_to_md(path)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                import subprocess
                out = Path(tmp) / (path.stem + ".docx")
                subprocess.run(
                    ["soffice", "--headless", "--convert-to", "docx", "--outdir", tmp, str(path)],
                    check=True, capture_output=True, timeout=120,
                )
                if out.is_file():
                    return doc_to_md.convert_docx_to_md(out)
        except Exception:
            pass
        return doc_to_md.extract_ole_doc_text(path)

    if suffix == ".pdf":
        # 复用 pdf_to_md 的统一解析入口（魔数校验 + 明确错误提示）
        return pdf_to_md.extract_pdf_text(path)

    # 其他纯文本类（.txt / .json / .yaml / .csv 等）——用 mimetype + 后缀简单兜底
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except Exception as e:
        raise RuntimeError(f"该类型文件 {suffix} 暂不支持文本读取: {e}")


def _unique_create_path(target, is_dir):
    """新建时的同名冲突处理：追加 (1)、(2)…。

    文件保留扩展名（新建文件(1).txt）；目录整体追加（新建目录(1)）。
    与上传用的 _unique_path 不同，这里按用户要求不加空格。
    """
    if not target.exists():
        return target
    if is_dir or not target.suffix:
        stem, suffix = target.name, ""
    else:
        stem, suffix = target.stem, target.suffix
    i = 1
    while True:
        cand = target.with_name(f"{stem}({i}){suffix}")
        if not cand.exists():
            return cand
        i += 1


class AssetsApiMixin:
    def _route_get_assets(self, path):
        """GET /api/assets/<sid>/{tree,checksum,content}"""
        if path.startswith("/api/assets/") and path.endswith("/tree"):
            # 文件资产：列出当前会话的资产目录树
            sid = unquote(path[len("/api/assets/"):-len("/tree")])
            root = _assets_root(sid)
            if root is None:
                self._send_json({"ok": False, "error": "会话不存在"}, 404)
            else:
                self._send_json({"ok": True, "tree": _build_tree(root), "root": root.name})
        elif path.startswith("/api/assets/") and path.endswith("/checksum"):
            # 文件资产：轻量变更检测 — 递归遍历资产目录，用文件相对路径+mtime+size
            # 的 md5 作为指纹。若为空目录则直接返回空字符串。
            sid = unquote(path[len("/api/assets/"):-len("/checksum")])
            root = _assets_root(sid)
            if root is None or not root.exists():
                self._send_json({"ok": True, "checksum": ""})
            else:
                h = md5()
                for p in sorted(root.rglob("*")):
                    # 跳过原子写残留的隐藏 .part 文件：它们不代表资产的真实状态
                    if p.name.startswith(".") and p.name.endswith(".part"):
                        continue
                    try:
                        st = p.stat()
                    except OSError:
                        continue
                    key = p.relative_to(root).as_posix().encode()
                    if p.is_file():
                        h.update(b"F")
                        h.update(key)
                        h.update(f":{st.st_mtime_ns}:{st.st_size}".encode())
                    elif p.is_dir():
                        h.update(b"D")
                        h.update(key)
                self._send_json({"ok": True, "checksum": h.hexdigest()})
        elif path.startswith("/api/assets/") and path.endswith("/content"):
            # 文件资产：读取指定文件内容，或递归列出目录下所有文件内容（供拖拽到聊天时取上下文）
            sid = unquote(path[len("/api/assets/"):-len("/content")])
            root = _assets_root(sid)
            qs = parse_qs(urlparse(self.path).query)
            rel = unquote(qs.get("path", [""])[0]).strip().strip('/')
            if root is None:
                self._send_json({"ok": False, "error": "会话不存在"}, 404)
            else:
                target = _safe_assets_path(root, rel) if rel else root
                if target is None or not target.exists():
                    self._send_json({"ok": False, "error": "路径不存在或越界"}, 400)
                elif target.is_file():
                    suffix = target.suffix.lower()
                    if suffix in media_io.MEDIA_SUFFIXES:
                        # 音频/视频资产：只回元信息（类型/大小），播放走
                        # /assets/<sid>/<rel> 的 Range 直出，绝不按文本读取
                        try:
                            size = target.stat().st_size
                        except OSError:
                            size = 0
                        self._send_json({"ok": True, "name": target.name,
                                         "type": "media",
                                         "media": media_io.media_kind(target.name),
                                         "path": target.relative_to(root).as_posix(),
                                         "size": size})
                    elif suffix in image_io.IMAGE_INPUT_SUFFIXES:
                        # 图片资产：只回元信息，绝不 read_text / 绝不返回 md 字段
                        try:
                            size = target.stat().st_size
                        except OSError:
                            size = 0
                        self._send_json({"ok": True, "name": target.name,
                                         "type": "image",
                                         "path": target.relative_to(root).as_posix(),
                                         "size": size})
                    else:
                        try:
                            md_text = _read_asset_content(target, suffix)
                            self._send_json({"ok": True, "name": target.name,
                                             "type": "md", "md": md_text})
                        except Exception as e:
                            self._send_json({"ok": False, "error": f"读取失败: {e}"}, 500)
                else:
                    # 目录：递归收集所有文件内容（.doc/.docx/.pdf 自动转 md）
                    files = []
                    for p in sorted(target.rglob("*")):
                        if p.is_file():
                            try:
                                if p.suffix.lower() in media_io.MEDIA_SUFFIXES:
                                    rel = p.relative_to(root).as_posix()
                                    files.append({"name": rel, "type": "media",
                                                  "media": media_io.media_kind(p.name),
                                                  "path": rel})
                                elif p.suffix.lower() in image_io.IMAGE_INPUT_SUFFIXES:
                                    rel = p.relative_to(root).as_posix()
                                    files.append({"name": rel, "type": "image",
                                                  "path": rel})
                                else:
                                    files.append({"name": p.relative_to(root).as_posix(),
                                                  "md": _read_asset_content(p, p.suffix.lower())})
                            except Exception:
                                pass
                    self._send_json({"ok": True, "type": "dir", "name": target.name, "files": files})
        elif path.startswith("/api/assets/") and path.endswith("/download_status"):
            # 异步下载任务：查询打包进度（前端轮询用，200ms 间隔）
            qs = parse_qs(urlparse(self.path).query)
            tid = (qs.get("task_id") or [""])[0]
            if not tid or tid not in _DOWNLOAD_TASKS:
                self._send_json({"ok": False, "error": "任务不存在"}, 404)
                return True
            _tidy_download_tasks()
            task = _DOWNLOAD_TASKS.get(tid)
            if not task:
                self._send_json({"ok": False, "error": "任务不存在"}, 404)
                return True
            total = max(task["total_bytes"], 1)
            pct = int(task["packed_bytes"] * 100 / total)
            self._send_json({
                "ok": True, "status": task["status"],
                "pct": pct, "packed_bytes": task["packed_bytes"],
                "total_bytes": task["total_bytes"],
                "dl_name": task["dl_name"], "ctype": task["ctype"],
                "ready": task["status"] == "ready",
                "error": task.get("error"),
            })
        elif path.startswith("/api/assets/") and path.endswith("/download_result"):
            # 异步下载任务：打包完成后流式拿 zip / 单文件 payload
            qs = parse_qs(urlparse(self.path).query)
            tid = (qs.get("task_id") or [""])[0]
            if not tid or tid not in _DOWNLOAD_TASKS:
                self._send_json({"ok": False, "error": "任务不存在"}, 404)
                return True
            task = _DOWNLOAD_TASKS.get(tid)
            if not task:
                self._send_json({"ok": False, "error": "任务不存在"}, 404)
                return True
            if task["status"] != "ready":
                self._send_json(
                    {"ok": False,
                     "error": ("任务尚未准备好，请先查询 status 等到 ready "
                               f"（当前：{task['status']}）")}, 409)
                return True
            self._do_download_result(tid, task)
        else:
            return False
        return True
    def _route_media_batch(self, path, body):
        """资产面板批量切分音频 / 合并视频（与 LLM 工具共用同一套实现）。"""
        try:
            data = json.loads(body.decode("utf-8"))
        except Exception:
            data = {}
        sid = str(data.get("sid", "")).strip()
        root = _assets_root(sid)
        if root is None:
            self._send_json({"ok": False, "error": "会话不存在"}, 404)
            return True
        raw_paths = data.get("paths") or []
        if not isinstance(raw_paths, list) or not raw_paths:
            self._send_json({"ok": False, "error": "请先选择文件"}, 400)
            return True
        rels = []
        for item in raw_paths[:50]:
            rel = str(item or "").strip().strip("/")
            if rel and rel not in rels:
                rels.append(rel)
        if path == "/api/assets/split_audio":
            seconds, why = resolve_split_seconds(data.get("segment_seconds", 0))
            if why:
                self._send_json({"ok": False, "error": why}, 400)
                return True
            results, ok_count = [], 0
            for rel in rels:
                src = _safe_assets_path(root, rel)
                if (src is None or not src.is_file()
                        or src.suffix.lower() not in (".wav", ".mp3", ".m4a", ".aac")):
                    results.append({"path": rel, "ok": False,
                                    "error": "不是可切分的音频文件"})
                    continue
                out_dir = src.parent / f"{src.stem}_splits"
                segments, err = split_local_audio(src, out_dir, seconds)
                if err:
                    results.append({"path": rel, "ok": False, "error": err})
                    continue
                ok_count += 1
                results.append({
                    "path": rel, "ok": True,
                    "segments": [p.relative_to(root).as_posix() for p in segments],
                })
            self._send_json({"ok": ok_count > 0, "seconds": seconds,
                             "results": results, "tree": _build_tree(root)})
            return True
        # merge_videos
        resolved, failed = [], []
        for rel in rels:
            src = _safe_assets_path(root, rel)
            if (src is None or not src.is_file()
                    or src.suffix.lower() not in (".mp4", ".m4v")):
                failed.append(rel)
            else:
                resolved.append((rel, src))
        if failed or len(resolved) < 2:
            detail = ("以下文件不是可合并的视频：" + "、".join(failed)) if failed \
                else "至少需要选择 2 个视频文件"
            self._send_json({"ok": False, "error": detail}, 400)
            return True
        order = sorted(resolved, key=lambda x: naming.natural_key(x[1].name))
        first = order[0][1]
        target = _unique_path(first.parent, naming.merged_name(first))
        # 合并可能重编码整片（长片可达数分钟）：登记视频进度注册表，资产面板轮询
        # /api/video/progress?key=<sid>#assets 显示百分比与耗时。用 #assets 独立命名
        # 空间，避免覆盖聊天里正在显示的超分/调色/截取进度；结束（含失败）清空。
        from sources.video import progress

        job = progress.begin(f"{sid}#assets", "merge_videos", "ffmpeg")
        progress.update(job, stage="encoding", percent=0)
        last = {"pct": 0.0}

        def _on_pct(pct):
            last["pct"] = max(last["pct"], float(pct))
            progress.update(job, percent=round(min(99.0, last["pct"]), 1))

        try:
            reencoded, err = merge_local_videos([p for _, p in order], target,
                                               on_percent=_on_pct)
        finally:
            progress.finish(job)
        if err:
            self._send_json({"ok": False, "error": err}, 500)
            return True
        self._send_json({
            "ok": True,
            "path": target.relative_to(root).as_posix(),
            "reencoded": reencoded,
            "order": [rel for rel, _ in order],
            "tree": _build_tree(root),
        })
        return True

    def _route_post_assets(self, path, body, staged_files=None, fields=None):
        """POST /api/assets/<sid>/{create,rename,delete,save,move,download,upload,cancel_upload}
        | /api/assets/split_audio | /api/assets/merge_videos"""
        if path in ("/api/assets/split_audio", "/api/assets/merge_videos"):
            return self._route_media_batch(path, body)
        if path.startswith("/api/assets/"):
            # ===== 文件资产 CRUD =====
            rest = path[len("/api/assets/"):]
            parts = rest.split("/", 1)
            sid = unquote(parts[0])
            action = parts[1] if len(parts) > 1 else "tree"
            root = _assets_root(sid)
            if root is None:
                self._send_json({"ok": False, "error": "会话不存在"}, 404)
            elif action == "create":
                try:
                    data = json.loads(body.decode("utf-8"))
                except Exception:
                    data = {}
                rel = (data.get("path") or "").strip().strip('/')
                is_dir = bool(data.get("is_dir", False))
                # 界面「新建文件/新建目录」传 auto_suffix=True：同名时自动
                # 追加 (1)(2)…；其他内部调用保持原 409「已存在」语义
                auto_suffix = bool(data.get("auto_suffix", False))
                target = _safe_assets_path(root, rel)
                if target is None:
                    self._send_json({"ok": False, "error": "路径不合法"}, 400)
                elif is_dir:
                    final = _unique_create_path(target, True) if auto_suffix else target
                    try:
                        final.mkdir(parents=True, exist_ok=False)
                        self._send_json({"ok": True, "path": final.relative_to(root).as_posix(),
                                         "renamed": final.name != target.name,
                                         "tree": _build_tree(root)})
                    except FileExistsError:
                        self._send_json({"ok": False, "error": "已存在"}, 409)
                    except Exception as e:
                        self._send_json({"ok": False, "error": str(e)}, 500)
                elif target.exists() and not auto_suffix:
                    self._send_json({"ok": False, "error": "文件已存在"}, 409)
                else:
                    final = _unique_create_path(target, False) if auto_suffix else target
                    try:
                        final.parent.mkdir(parents=True, exist_ok=True)
                        final.touch(exist_ok=False)
                        self._send_json({"ok": True, "path": final.relative_to(root).as_posix(),
                                         "renamed": final.name != target.name,
                                         "tree": _build_tree(root)})
                    except FileExistsError:
                        self._send_json({"ok": False, "error": "文件已存在"}, 409)
                    except Exception as e:
                        self._send_json({"ok": False, "error": str(e)}, 500)
            elif action == "rename":
                try:
                    data = json.loads(body.decode("utf-8"))
                except Exception:
                    data = {}
                old_rel = (data.get("path") or "").strip().strip('/')
                new_name = (data.get("new_name") or "").strip()
                if not old_rel or not new_name:
                    self._send_json({"ok": False, "error": "路径和名称不能为空"}, 400)
                elif '/' in new_name or '\\' in new_name or new_name in ('.', '..'):
                    self._send_json({"ok": False, "error": "名称不合法"}, 400)
                else:
                    old_path = _safe_assets_path(root, old_rel)
                    if old_path is None or not old_path.exists():
                        self._send_json({"ok": False, "error": "原文件不存在"}, 404)
                    else:
                        new_path = old_path.parent / new_name
                        if new_path.exists():
                            self._send_json({"ok": False, "error": "目标名称已存在"}, 409)
                        else:
                            try:
                                old_path.rename(new_path)
                                self._send_json({"ok": True, "tree": _build_tree(root)})
                            except Exception as e:
                                self._send_json({"ok": False, "error": str(e)}, 500)
            elif action == "cancel_upload":
                # 取消上传中的单个文件（删除占位行触发）：只跳过指定文件，
                # 同批其他文件继续处理。请求成功即返回，实际中断由上传 handler
                # 在文件边界 / 解析检查点观察 task["cancel"] 完成。
                try:
                    data = json.loads(body.decode("utf-8"))
                except Exception:
                    data = {}
                task_id = str(data.get("task_id") or "")
                names = [n for n in (data.get("files") or [])
                         if isinstance(n, str) and n]
                if not _TASK_ID_RE.match(task_id) or not names:
                    self._send_json(
                        {"ok": False, "error": "缺少或非法的 task_id/files"}, 400)
                else:
                    now = time.monotonic()
                    with _parse_tasks_lock:
                        task = _PARSE_TASKS.get(task_id)
                        if task is not None:
                            task.setdefault("cancel", set()).update(names)
                        else:
                            for k in [k for k, v in _UPLOAD_CANCELS.items()
                                      if now - v["at"] > _UPLOAD_CANCEL_TTL]:
                                _UPLOAD_CANCELS.pop(k, None)
                            entry = _UPLOAD_CANCELS.setdefault(
                                task_id, {"files": set(), "at": now})
                            entry["files"].update(names)
                            entry["at"] = now
                    self._send_json({"ok": True})
            elif action == "delete":
                try:
                    data = json.loads(body.decode("utf-8"))
                except Exception:
                    data = {}
                rel = (data.get("path") or "").strip().strip('/')
                trash = bool(data.get("trash", False))
                target = _safe_assets_path(root, rel)
                if target is None or not target.exists():
                    self._send_json({"ok": False, "error": "路径不存在"}, 404)
                elif target == root:
                    self._send_json({"ok": False, "error": "不能删除根目录"}, 400)
                elif _download_busy_conflict(target):
                    # 文件正在被下载打包读取：保留目标，由前端跳过该项并提示稍后再删
                    self._send_json({
                        "ok": False,
                        "code": "busy_download",
                        "error": "正在打包下载，请稍后再删除",
                    }, 409)
                else:
                    is_dir = target.is_dir()
                    if trash:
                        try:
                            recycle_bin.move_to_trash(target)
                        except recycle_bin.TrashUnavailable as e:
                            # 机制级不可用：不删除任何内容，由前端弹降级确认框
                            self._send_json({
                                "ok": False,
                                "code": "trash_unavailable",
                                "error": str(e) or "回收站不可用",
                            }, 409)
                            return True
                        except recycle_bin.TrashFailed as e:
                            # 单项失败：按普通失败处理，不返回 code
                            self._send_json({"ok": False, "error": str(e)}, 500)
                            return True
                    else:
                        try:
                            if is_dir:
                                shutil.rmtree(target, ignore_errors=False)
                            else:
                                target.unlink()
                        except Exception as e:
                            self._send_json({"ok": False, "error": str(e)}, 500)
                            return True
                    # 被删文件/目录若处于打开（浏览或编辑）状态：通知前端关闭面板，
                    # 并清除其未保存内容缓存（避免内存泄漏）
                    editor_state.on_deleted(sid, rel, is_dir)
                    self._send_json({"ok": True, "tree": _build_tree(root)})
            elif action == "save":
                # 保存资产 .md/.txt 文件的编辑内容（仅允许已存在的文本文件）
                try:
                    data = json.loads(body.decode("utf-8"))
                except Exception:
                    data = {}
                rel = (data.get("path") or "").strip().strip('/')
                content = data.get("content")
                target = _safe_assets_path(root, rel) if rel else None
                if target is None:
                    self._send_json({"ok": False, "error": "路径不合法"}, 400)
                elif target.suffix.lower() not in (".md", ".txt"):
                    self._send_json({"ok": False, "error": "仅支持编辑 .md / .txt 文件"}, 400)
                elif not target.exists() or not target.is_file():
                    self._send_json({"ok": False, "error": "文件不存在"}, 404)
                elif not isinstance(content, str):
                    self._send_json({"ok": False, "error": "内容不合法"}, 400)
                else:
                    try:
                        # 原子写入：磁盘写满时保留修改前的完整旧内容
                        atomic_write_text(target, content)
                        self._send_json({"ok": True})
                    except Exception as e:
                        if is_disk_full(e):
                            self._send_json({"ok": False, "code": "disk_full",
                                             "error": str(e)}, 507)
                        else:
                            self._send_json({"ok": False, "error": str(e)}, 500)
            elif action == "move":
                # 批量移动文件/目录到目标目录（移动不自动改名，同名冲突报错）
                try:
                    data = json.loads(body.decode("utf-8"))
                except Exception:
                    data = {}
                paths = data.get("paths", [])
                target_rel = (data.get("target_dir") or "").strip().strip('/')
                if not paths:
                    self._send_json({"ok": False, "error": "未指定移动项"}, 400)
                else:
                    moved, errors = move_asset_paths(root, paths, target_rel)
                    if moved:
                        self._send_json({"ok": True, "moved": len(moved),
                                         "errors": errors,
                                         "tree": _build_tree(root)})
                    else:
                        self._send_json(
                            {"ok": False, "error": "; ".join(errors) or "无有效移动"}, 400)
            elif action == "copy":
                # 批量复制文件/目录到目标目录（Option/Ctrl+拖拽触发）：
                # 同目录复制自动加「 副本」；跨目录保留原名，同名退化「 副本」
                try:
                    data = json.loads(body.decode("utf-8"))
                except Exception:
                    data = {}
                paths = data.get("paths", [])
                target_rel = (data.get("target_dir") or "").strip().strip('/')
                if not paths:
                    self._send_json({"ok": False, "error": "未指定复制项"}, 400)
                else:
                    created, errors = copy_asset_paths(root, paths, target_rel)
                    if created:
                        self._send_json({"ok": True, "copied": len(created),
                                         "created": created, "errors": errors,
                                         "tree": _build_tree(root)})
                    else:
                        self._send_json(
                            {"ok": False, "error": "; ".join(errors) or "无有效复制"}, 400)
            elif action in ("download", "download_start"):
                # 资产下载：支持选择文件与/或目录；目录递归收集其下所有子目录与文件。
                #   format=md   原样打包全部文件（含子目录结构）；单文件直接下载 .md
                #   format=docx .md 文件转 .docx，其他文件原样保留；单 .md 直接下载 .docx
                #
                # 入口二选一：
                #   download_start  —— 异步：立即返回 task_id，后台线程打包并写进度
                #   download        —— 同步兼容：内部走 start → 轮询 → result，老调用方不改
                try:
                    data = json.loads(body.decode("utf-8"))
                except Exception:
                    data = {}
                rel_paths = data.get("paths") or []
                fmt = (data.get("format") or "md").strip().lower()
                output_dir = (data.get("output_dir") or "").strip().strip('/')
                md_texts = data.get("md_texts") or {}
                if not isinstance(md_texts, dict):
                    md_texts = {}
                if output_dir and (
                    '/' in output_dir or '\\' in output_dir
                    or output_dir in ('.', '..')
                ):
                    self._send_json({"ok": False, "error": "压缩包文件名不合法"}, 400)
                    return True
                if fmt not in ("md", "docx"):
                    self._send_json({"ok": False, "error": "不支持的下载格式"}, 400)
                    return True
                elif not isinstance(rel_paths, list) or not rel_paths:
                    self._send_json({"ok": False, "error": "未选择下载项"}, 400)
                    return True

                # ---------- 收集文件条目（同步，秒级） ----------
                root_name = (root.name or "").strip() or "全部资产"
                items, seen, errors = [], set(), []
                has_dir = False
                for p in rel_paths:
                    if not isinstance(p, str):
                        continue
                    rel = p.strip().strip('/')
                    if not rel:
                        target = root
                    else:
                        target = _safe_assets_path(root, rel)
                        if target is None:
                            errors.append(f"{p}: 路径越界"); continue
                        if not target.exists():
                            errors.append(f"{p}: 不存在"); continue
                    if target.is_file():
                        key = str(target.resolve())
                        if key in seen: continue
                        seen.add(key)
                        items.append((rel, "", target))
                    else:
                        has_dir = True
                        for fp in sorted(target.rglob("*")):
                            if not fp.is_file(): continue
                            key = str(fp.resolve())
                            if key in seen: continue
                            seen.add(key)
                            inner = fp.relative_to(target).as_posix()
                            top = rel
                            if not rel and not output_dir:
                                top = root_name
                            items.append((top, inner, fp))
                if errors:
                    self._send_json({"ok": False, "error": "；".join(errors)}, 400)
                    return True
                elif not items:
                    self._send_json({"ok": False, "error": "未找到可下载的文件"}, 400)
                    return True

                if len(rel_paths) == 1:
                    only = rel_paths[0].strip().strip('/')
                    default_zip_name = root_name if not only else Path(only).name
                else:
                    default_zip_name = "资产文件"

                def final_arc(top_name, inner_rel):
                    if top_name and inner_rel:
                        rel = f"{top_name}/{inner_rel}"
                    elif top_name:
                        rel = top_name
                    else:
                        rel = inner_rel
                    return f"{output_dir}/{rel}" if output_dir else rel

                single_direct = (len(items) == 1 and not has_dir and not output_dir)
                total_bytes = sum(fp.stat().st_size for _, _, fp in items)

                # ---------- docx 格式：预转换 md → docx ----------
                docx_converted = None
                dl_name = ""
                ctype = ""
                if fmt == "docx":
                    docx_ctype = (
                        "application/vnd.openxmlformats-officedocument."
                        "wordprocessingml.document")
                    converted = []
                    for top_name, inner_rel, target in items:
                        arc = final_arc(top_name, inner_rel)
                        if target.suffix.lower() == ".md":
                            rel_key = target.relative_to(root).as_posix()
                            override = md_texts.get(rel_key)
                            text = (override
                                    if isinstance(override, str) and override
                                    else target.read_text(encoding="utf-8",
                                                          errors="replace"))
                            out_buf = BytesIO()
                            md_to_word.convert_md_text(
                                text, out_buf, source_dir=target.parent)
                            arc = str(Path(arc).with_suffix(".docx"))
                            converted.append((arc, out_buf.getvalue(), True))
                        else:
                            converted.append((arc, target.read_bytes(), False))
                    docx_converted = converted
                    if single_direct and converted[0][2]:
                        dl_name = Path(items[0][0]).stem + ".docx"
                        ctype = docx_ctype
                    else:
                        dl_name = (output_dir if output_dir
                                   else default_zip_name) + ".zip"
                        ctype = "application/zip"
                else:  # md
                    if single_direct:
                        _, _, target = items[0]
                        dl_name = target.name
                        ctype = mimetypes.guess_type(target.name)[0] \
                            or "application/octet-stream"
                    else:
                        dl_name = (output_dir if output_dir
                                   else default_zip_name) + ".zip"
                        ctype = "application/zip"

                # ---------- 防重入：同会话已有 packing 中的任务直接拒绝 ----------
                _tidy_download_tasks()
                with _DOWNLOAD_TASKS_LOCK:
                    busy = [t for t in _DOWNLOAD_TASKS.values()
                            if t.get("sid") == sid
                            and t.get("status") == "packing"]
                if busy:
                    self._send_json({
                        "ok": False,
                        "error": "已有下载任务正在处理，请稍候",
                    }, 409)
                    return True

                # ---------- 注册任务 + 起后台线程 ----------
                import uuid as _uuid
                task_id = _uuid.uuid4().hex
                with _DOWNLOAD_TASKS_LOCK:
                    _DOWNLOAD_TASKS[task_id] = {
                        "sid": sid, "dl_name": dl_name, "ctype": ctype,
                        "total_bytes": total_bytes,
                        "status": "packing", "packed_bytes": 0,
                        "ready_path": None, "dl_size": None,
                        "error": None, "payload": None,
                        "created_at": time.time(),
                        "single_direct": single_direct,
                        # 登记本次涉及的每个文件绝对路径：删除前据此拦截
                        # 「正在打包下载」的目标（spec §6.3）
                        "files": [str(fp) for _, _, fp in items],
                    }
                t = threading.Thread(
                    target=_spawn_pack_thread, daemon=True,
                    args=(task_id, items, final_arc, dl_name, ctype,
                          single_direct, docx_converted, len(items)),
                )
                t.start()

                if action == "download_start":
                    self._send_json({
                        "ok": True, "task_id": task_id,
                        "total_bytes": total_bytes, "n_files": len(items),
                        "single_direct": single_direct,
                        "dl_name": dl_name, "ctype": ctype,
                    })
                else:
                    # 兼容旧 download：同步等 ready → 直接 result 流式下发
                    import time as _time
                    deadline = _time.time() + 180
                    while _time.time() < deadline:
                        task = _DOWNLOAD_TASKS.get(task_id)
                        if not task:
                            self._send_json(
                                {"ok": False, "error": "任务已清理"}, 410)
                            return True
                        status = task["status"]
                        if status == "ready": break
                        if status == "error":
                            err = task.get("error") or "打包失败"
                            self._send_json({"ok": False, "error": err}, 500)
                            _DOWNLOAD_TASKS.pop(task_id, None)
                            return True
                        _time.sleep(0.05)
                    else:
                        # 超时
                        self._send_json(
                            {"ok": False, "error": "打包超时"}, 504)
                        _DOWNLOAD_TASKS.pop(task_id, None)
                        return True
                    # ready：用 result 的逻辑直接下发
                    task = _DOWNLOAD_TASKS.get(task_id)
                    if not task:
                        self._send_json(
                            {"ok": False, "error": "任务已清理"}, 410)
                        return True
                    self._do_download_result(task_id, task)
            elif action == "download_cancel":
                # 用户点取消 → 主动清理 ready 的临时 zip 和注册条目（不等 TTL）。
                # POST 体或 query 参数任选；status/result 也会消费后清理。
                try:
                    data = json.loads(body.decode("utf-8"))
                except Exception:
                    data = {}
                tid = str(data.get("task_id") or "").strip()
                if not tid:
                    qs = parse_qs(urlparse(self.path).query)
                    tid = (qs.get("task_id") or [""])[0]
                if not tid:
                    self._send_json({"ok": False, "error": "缺少 task_id"}, 400)
                    return True
                task = _DOWNLOAD_TASKS.pop(tid, None)
                if task is None:
                    self._send_json({"ok": False, "error": "任务不存在或已清理"}, 404)
                    return True
                if task.get("ready_path"):
                    try: os.remove(task["ready_path"])
                    except OSError: pass
                self._send_json({"ok": True})
            elif action == "upload":
                # 资产上传（task_id 必填的流式 NDJSON）：
                #   progress(task_id, pct) — 解析阶段进度（15/30/50/70/90，折算到多文件份额）
                #   file_result(task_id, name, ok, skipped) — 单文件处理完
                #   result(task_id, ok, tree, uploaded, skipped) — 全部处理完
                # 上传阶段占 30%（前端 XHR upload.onprogress 自行计算），
                # 解析阶段占 70%（本路由流式上报，多文件按份额折算）。
                # 后端 /api/context/parse/cancel 对同一 task_id 同样有效（复用注册表）。
                ctype = self.headers.get("Content-Type", "")
                if not ctype.startswith("multipart/form-data"):
                    self._send_json({"ok": False, "error": "需要 multipart/form-data"}, 400)
                    return True
                if staged_files is not None:
                    files = staged_files
                else:
                    parsed, fields = parse_multipart(body, ctype)
                    files = [(name, None, data) for name, data in parsed]
                fields = fields or {}
                # 可选字段 enhance=true：开启「上传解析」富解析档位（doc/docx/pdf
                # 落盘内嵌图片 + 视觉描述 + 英译中；md 解析图片引用、复制图片并
                # 生成视觉描述，正文不翻译）
                enhance = (fields.get("enhance") or "").strip().lower() == "true"
                target_rel = (fields.get("target_dir") or "").strip().strip('/')
                if target_rel:
                    target_dir = _safe_assets_path(root, target_rel)
                    if target_dir is None:
                        self._send_json({"ok": False, "error": "目标路径不合法"}, 400)
                        return True
                    if not target_dir.is_dir():
                        self._send_json({"ok": False, "error": "目标不是目录"}, 400)
                        return True
                else:
                    target_dir = root
                # 空目录清单（拖拽/原生目录选择提交）：即使所选目录内没有任何
                # 文件，也按相对路径创建出来，避免「空目录不会被上传」。
                # 实际建目录延后到空间预检之后，确保磁盘不足时资产目录零改动。
                dirs_created = 0
                dirs_raw = (fields.get("dirs") or "").strip()
                dir_list = []
                if dirs_raw:
                    try:
                        dir_list = json.loads(dirs_raw)
                    except Exception:
                        dir_list = []
                    if not isinstance(dir_list, list):
                        dir_list = []
                task_id = (fields.get("task_id") or "").strip()
                if not _TASK_ID_RE.match(task_id):
                    self._send_json({"ok": False, "error": "缺少或非法的 task_id"}, 400)
                    return True
                # 空间预检（尽力而为）：本批实际字节数 + 保留量不足时整批拒绝，
                # 不写任何文件、不建任何目录；预检通过后仍可能写满，由逐项原子写兜底。
                need_bytes = 0
                for _fname, _staged, _inline in files:
                    if _staged is not None:
                        # 流式：_staged 是暂存路径，_inline 是文件大小(int)
                        if isinstance(_inline, int):
                            need_bytes += _inline
                        else:
                            try:
                                need_bytes += _staged.stat().st_size
                            except OSError:
                                pass
                    elif _inline is not None:
                        # 非流式：_inline 是文件内容(bytes)
                        need_bytes += len(_inline)
                try:
                    fs_atomic.ensure_free_space(root, need_bytes)
                except fs_atomic.DiskFull as exc:
                    self._send_json({
                        "ok": False, "code": "disk_full",
                        "error": f"磁盘空间不足，未上传任何文件（{exc}）"}, 507)
                    return True
                for d in dir_list:
                    dpath, _ = _safe_upload_rel_path(str(d), target_dir)
                    if dpath is None:
                        continue
                    try:
                        existed = dpath.exists()
                        dpath.mkdir(parents=True, exist_ok=True)
                        if not existed:
                            dirs_created += 1
                    except OSError:
                        continue
                task = {"stop": threading.Event(), "sid": sid, "cancel": set()}
                with _parse_tasks_lock:
                    # 若 cancel 已先到达（stop 事件已被设置），保留其状态
                    existing = _PARSE_TASKS.get(task_id)
                    if existing is not None:
                        if existing["stop"].is_set():
                            task["stop"] = existing["stop"]
                        task["cancel"].update(existing.get("cancel") or ())
                    # 读 body 期间到达的「按文件取消」预登记，合并后移除
                    pending_cancel = _UPLOAD_CANCELS.pop(task_id, None)
                    if pending_cancel:
                        task["cancel"].update(pending_cancel["files"])
                    _PARSE_TASKS[task_id] = task
                self.send_response(200)
                self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("X-Accel-Buffering", "no")
                # 流式响应无 Content-Length：显式关闭连接，客户端才能以 EOF 判定结束
                self.send_header("Connection", "close")
                self.close_connection = True
                self.end_headers()

                # 已产生 file_result 的文件名：提交阶段磁盘写满时据此区分
                # 已处理项与未处理项，保证 NDJSON 同时给出成功与失败清单
                finished_names = set()

                def _emit(obj):
                    if obj.get("type") == "file_result" and obj.get("name"):
                        finished_names.add(obj["name"])
                    self.wfile.write((json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8"))
                    self.wfile.flush()

                uploaded = []
                skipped = []
                # 本批已落盘文件：{批次相对路径(posix): 绝对路径}，供 md 富解析匹配图片；
                # pending_md：enhance 时暂存待富解析的 md，等整批文件落盘后再处理
                batch_files = {}
                batch_image_basenames = {}
                pending_md = []
                total = len(files)
                if total == 0:
                    _emit({"type": "progress", "task_id": task_id, "pct": 100})
                    _emit({"type": "result", "task_id": task_id, "ok": True,
                           "uploaded": [], "skipped": skipped,
                           "dirs_created": dirs_created, "tree": _build_tree(root)})
                    return True
                share = 70.0 / total if total else 70.0  # 每个文件在解析阶段占的份额（百分比）

                def _is_cancelled(name):
                    """该文件是否已被用户取消（删除其上传占位行）。"""
                    with _parse_tasks_lock:
                        return name in task["cancel"]

                def _emit_cancelled(name, base, share):
                    """单文件取消收尾：记 skipped 并通知前端移除占位行。"""
                    skipped.append({"name": name, "reason": "已取消"})
                    _emit({"type": "progress", "task_id": task_id,
                           "pct": round(base + share)})
                    _emit({"type": "file_result", "task_id": task_id,
                           "name": name, "ok": False, "skipped": skipped[-1]})

                try:
                    for idx, (fname, staged, inline) in enumerate(files):
                        if task["stop"].is_set():
                            break
                        base = 30 + idx * share  # 该文件解析进度 0% 对应的总进度
                        if _is_cancelled(fname):
                            _emit_cancelled(fname, base, share)
                            continue
                        data = staged.read_bytes() if staged is not None else inline
                        # 单文件内部 progress 回调：把 0-100% 折算到 base → base+share
                        def _progress(p, base=base, share=share):
                            if not task["stop"].is_set():
                                total_pct = round(base + p * share / 100)
                                _emit({"type": "progress", "task_id": task_id, "pct": total_pct})

                        # A 检查点（15% 内部 → base + 15*share/100 总进度）：文件字节已随请求体读入
                        # —— 前置安全校验：空文件、单文件大小（不限制文件数量）
                        if not data:
                            skipped.append({"name": fname, "reason": "空文件"})
                            _emit({"type": "progress", "task_id": task_id,
                                   "pct": round(base + share)})
                            _emit({"type": "file_result", "task_id": task_id,
                                   "name": fname, "ok": False,
                                   "skipped": {"name": fname, "reason": "空文件"}})
                            continue
                        if len(data) > ASSET_MAX_UPLOAD_BYTES:
                            skipped.append({"name": fname, "reason": "超过单文件大小限制"})
                            _emit({"type": "progress", "task_id": task_id,
                                   "pct": round(base + share)})
                            _emit({"type": "file_result", "task_id": task_id,
                                   "name": fname, "ok": False,
                                   "skipped": {"name": fname,
                                               "reason": "超过单文件大小限制"}})
                            continue
                        target, rel = _safe_upload_rel_path(fname, target_dir)
                        if target is None:
                            skipped.append({"name": fname, "reason": "文件路径不合法"})
                            _emit({"type": "progress", "task_id": task_id,
                                   "pct": round(base + share)})
                            _emit({"type": "file_result", "task_id": task_id,
                                   "name": fname, "ok": False,
                                   "skipped": {"name": fname, "reason": "文件路径不合法"}})
                            continue
                        suffix = target.suffix.lower()
                        rel_posix = rel.replace("\\", "/")
                        if suffix == ".md":
                            target.parent.mkdir(parents=True, exist_ok=True)
                            if enhance:
                                # 「上传解析」开启：延迟落盘，等该批文件全部落盘后统一
                                # 解析图片引用再写入，避免解析期间 md 已出现在资产树中、
                                # 与占位行并存造成「同名文件重复」的观感
                                pending_md.append({
                                    "fname": fname, "rel": rel_posix,
                                    "target": target,
                                    "data": data if staged is None else None,
                                    "staged": staged,
                                    "base": base, "share": share,
                                })
                                _emit({"type": "progress", "task_id": task_id,
                                       "pct": round(base + 10 * share / 100)})
                            else:
                                # 直存：无解析阶段，直接跳过份额
                                out = _unique_path(target.parent, target.name)
                                atomic_write_bytes(out, data)
                                rel_out = out.relative_to(root).as_posix()
                                batch_files[rel_posix] = out
                                uploaded.append(rel_out)
                                _emit({"type": "progress", "task_id": task_id,
                                       "pct": round(base + share)})
                                _emit({"type": "file_result", "task_id": task_id,
                                       "name": fname, "ok": True,
                                       "path": rel_out})
                        elif suffix in (".json", ".lrc"):
                            # JSON/LRC 资产：JSON 校验语法，LRC 校验 UTF-8 文本；
                            # 两者均按原文落盘（不转 md、不解析），供 MTV 等流程直接读取
                            is_json = suffix == ".json"
                            try:
                                text = data.decode("utf-8-sig")
                                if is_json:
                                    json.loads(text)
                            except (UnicodeDecodeError, ValueError) as e:
                                label = ("JSON 文件格式不合法" if is_json
                                         else "LRC 文件不是合法 UTF-8 文本")
                                reason = f"{label}：{e}"
                                skipped.append({"name": fname, "reason": reason})
                                _emit({"type": "progress", "task_id": task_id,
                                       "pct": round(base + share)})
                                _emit({"type": "file_result", "task_id": task_id,
                                       "name": fname, "ok": False,
                                       "skipped": {"name": fname, "reason": reason}})
                                continue
                            target.parent.mkdir(parents=True, exist_ok=True)
                            out = _unique_path(target.parent, target.name)
                            atomic_write_bytes(out, data)
                            batch_files[rel_posix] = out
                            rel_out = out.relative_to(root).as_posix()
                            uploaded.append(rel_out)
                            _emit({"type": "progress", "task_id": task_id,
                                   "pct": round(base + share)})
                            _emit({"type": "file_result", "task_id": task_id,
                                   "name": fname, "ok": True, "path": rel_out})
                        elif suffix == ".txt":
                            # 纯文本资产：保留 .txt 原扩展名，支持下载与简化编辑；
                            # 「上传解析」开启时对非中文正文附译（与聊天临时附件一致）
                            target.parent.mkdir(parents=True, exist_ok=True)
                            out = _unique_path(target.parent, target.name)
                            try:
                                with tempfile.TemporaryDirectory(prefix="wiki_asset_") as tmp:
                                    txt_text, _image_sub = _extract_context_file_text(
                                        target.name, data, Path(tmp),
                                        progress=_progress,
                                        should_stop=lambda: (task["stop"].is_set()
                                                             or _is_cancelled(fname)),
                                        save_images=False,
                                        translate=enhance,
                                    )
                                if task["stop"].is_set():
                                    break
                                if _is_cancelled(fname):
                                    _emit_cancelled(fname, base, share)
                                    continue
                                atomic_write_text(out, txt_text)
                                batch_files[rel_posix] = out
                            except ParseAborted:
                                if task["stop"].is_set():
                                    break
                                _emit_cancelled(fname, base, share)
                                continue
                            except Exception as e:
                                skipped.append({"name": fname,
                                                "reason": f"转换失败：{type(e).__name__}: {e}"})
                                _emit({"type": "progress", "task_id": task_id,
                                       "pct": round(base + share)})
                                _emit({"type": "file_result", "task_id": task_id,
                                       "name": fname, "ok": False,
                                       "skipped": {"name": fname, "reason": f"转换失败：{type(e).__name__}: {e}"}})
                                continue
                            _emit({"type": "progress", "task_id": task_id,
                                   "pct": round(base + 90 * share / 100)})
                            uploaded.append(out.relative_to(root).as_posix())
                            _emit({"type": "progress", "task_id": task_id,
                                   "pct": round(base + share)})
                            _emit({"type": "file_result", "task_id": task_id,
                                   "name": fname, "ok": True,
                                   "path": out.relative_to(root).as_posix()})
                        elif suffix in pdf_to_md.SUPPORTED_EXTENSIONS or suffix in (".doc", ".docx"):
                            # 统一走 _extract_context_file_text（pdf/doc/docx 转 md 链路，带 A~D 进度检查点）
                            # enhance 开启时内嵌图片落盘到 <目标目录>/images/<stem>/，
                            # 子目录名与最终 .md 同 stem（out 已唯一化，同名不同内容不互相覆盖）
                            target.parent.mkdir(parents=True, exist_ok=True)
                            out = _unique_path(target.parent, target.stem + ".md")
                            try:
                                with tempfile.TemporaryDirectory(prefix="wiki_asset_") as tmp:
                                    md_text, _image_sub = _extract_context_file_text(
                                        target.name, data, Path(tmp),
                                        progress=_progress,
                                        should_stop=lambda: (task["stop"].is_set()
                                                             or _is_cancelled(fname)),
                                        save_images=enhance,
                                        translate=enhance,
                                        images_dest_root=(target.parent / "images")
                                                         if enhance else None,
                                        images_dest_name=out.stem if enhance else None,
                                    )
                                if task["stop"].is_set():
                                    break
                                if _is_cancelled(fname):
                                    # 解析期间被取消：清掉已迁移的图片目录，不落盘 md
                                    if enhance and _image_sub:
                                        shutil.rmtree(
                                            target.parent / "images" / _image_sub,
                                            ignore_errors=True)
                                    _emit_cancelled(fname, base, share)
                                    continue
                                atomic_write_text(out, md_text)
                                batch_files[rel_posix] = out
                            except ParseAborted:
                                if task["stop"].is_set():
                                    break
                                # 单文件取消：只跳过该文件，同批其余文件继续
                                _emit_cancelled(fname, base, share)
                                continue
                            except Exception as e:
                                skipped.append({"name": fname,
                                                "reason": f"转换失败：{type(e).__name__}: {e}"})
                                _emit({"type": "progress", "task_id": task_id,
                                       "pct": round(base + share)})
                                _emit({"type": "file_result", "task_id": task_id,
                                       "name": fname, "ok": False,
                                       "skipped": {"name": fname, "reason": f"转换失败：{type(e).__name__}: {e}"}})
                                continue
                            # E 检查点（90% 内部 → base + 90*share/100）：资产树更新（等全部文件完了再 build）
                            _emit({"type": "progress", "task_id": task_id,
                                   "pct": round(base + 90 * share / 100)})
                            uploaded.append(out.relative_to(root).as_posix())
                            _emit({"type": "progress", "task_id": task_id,
                                   "pct": round(base + share)})
                            _emit({"type": "file_result", "task_id": task_id,
                                   "name": fname, "ok": True,
                                   "path": out.relative_to(root).as_posix()})
                        elif suffix in image_io.IMAGE_INPUT_SUFFIXES:
                            # 图片资产：校验魔数/大小/扩展名一致性后原样写入，不做转码
                            kind, reason = image_io.validate_image(data, target.name)
                            if reason:
                                skipped.append({"name": fname, "reason": reason})
                                _emit({"type": "progress", "task_id": task_id,
                                       "pct": round(base + share)})
                                _emit({"type": "file_result", "task_id": task_id,
                                       "name": fname, "ok": False,
                                       "skipped": {"name": fname, "reason": reason}})
                                continue
                            target.parent.mkdir(parents=True, exist_ok=True)
                            out = _unique_path(target.parent, target.name)
                            atomic_write_bytes(out, data)
                            batch_files[rel_posix] = out
                            batch_image_basenames.setdefault(out.name.lower(), out)
                            _emit({"type": "progress", "task_id": task_id,
                                   "pct": round(base + 90 * share / 100)})
                            rel_out = out.relative_to(root).as_posix()
                            uploaded.append(rel_out)
                            _emit({"type": "progress", "task_id": task_id,
                                   "pct": round(base + share)})
                            _emit({"type": "file_result", "task_id": task_id,
                                   "name": fname, "ok": True, "path": rel_out})
                        elif suffix in media_io.MEDIA_SUFFIXES:
                            # 音频/视频资产：校验后缀与魔数后原样写入，不做转码
                            reason = media_io.validate_media(target.name, data[:64])
                            if reason:
                                skipped.append({"name": fname, "reason": reason})
                                _emit({"type": "progress", "task_id": task_id,
                                       "pct": round(base + share)})
                                _emit({"type": "file_result", "task_id": task_id,
                                       "name": fname, "ok": False,
                                       "skipped": {"name": fname, "reason": reason}})
                                continue
                            target.parent.mkdir(parents=True, exist_ok=True)
                            out = _unique_path(target.parent, target.name)
                            atomic_write_bytes(out, data)
                            _emit({"type": "progress", "task_id": task_id,
                                   "pct": round(base + 90 * share / 100)})
                            rel_out = out.relative_to(root).as_posix()
                            uploaded.append(rel_out)
                            _emit({"type": "progress", "task_id": task_id,
                                   "pct": round(base + share)})
                            _emit({"type": "file_result", "task_id": task_id,
                                   "name": fname, "ok": True, "path": rel_out})
                        elif suffix == ".zip":
                            # zip 解压：粗粒度进度（开始→结束），内部递归不细分。
                            # created/created_dirs 记录本次解压新产出的文件与图片
                            # 目录，单文件取消时据此清理，不误删既有资产。
                            zip_stem = target.stem or "解压文件"
                            sub_dir = target.parent / zip_stem
                            sub_dir.mkdir(parents=True, exist_ok=True)
                            _emit({"type": "progress", "task_id": task_id,
                                   "pct": round(base + 10 * share / 100)})
                            created, created_dirs = [], []
                            _process_zip_upload(
                                data, sub_dir, skipped,
                                save_images=enhance, assets_root=root,
                                should_stop=lambda: (task["stop"].is_set()
                                                     or _is_cancelled(fname)),
                                created=created, created_dirs=created_dirs)
                            if task["stop"].is_set():
                                break
                            if _is_cancelled(fname):
                                for d in created_dirs:
                                    shutil.rmtree(d, ignore_errors=True)
                                for p in created:
                                    try:
                                        p.unlink()
                                    except OSError:
                                        pass
                                # 自底向上删除已空目录（非空目录保留，保护既有资产）
                                for d in sorted({p.parent for p in created},
                                                key=lambda x: len(x.parts),
                                                reverse=True):
                                    try:
                                        d.rmdir()
                                    except OSError:
                                        pass
                                _emit_cancelled(fname, base, share)
                                continue
                            for p in sub_dir.rglob("*"):
                                if p.is_file():
                                    uploaded.append(p.relative_to(root).as_posix())
                            _emit({"type": "progress", "task_id": task_id,
                                   "pct": round(base + share)})
                            _emit({"type": "file_result", "task_id": task_id,
                                   "name": fname, "ok": True})
                        else:
                            skipped.append({"name": fname, "reason": "不支持的文件类型"})
                            _emit({"type": "progress", "task_id": task_id,
                                   "pct": round(base + share)})
                            _emit({"type": "file_result", "task_id": task_id,
                                   "name": fname, "ok": False,
                                   "skipped": {"name": fname, "reason": "不支持的文件类型"}})
                    # 富解析暂存的 md：此时整批文件（含同批图片）均已落盘，统一解析后
                    # 再写入最终路径（重名判断也在这里做，保证 md 只在完成时才出现在树上）
                    if not task["stop"].is_set():
                        for item in pending_md:
                            if task["stop"].is_set():
                                break
                            if _is_cancelled(item["fname"]):
                                _emit_cancelled(item["fname"], item["base"],
                                                item["share"])
                                continue
                            out = None
                            try:
                                md_bytes = item.get("data")
                                if md_bytes is None:
                                    md_bytes = item["staged"].read_bytes()
                                out = _unique_path(item["target"].parent, item["target"].name)
                                md_text = md_bytes.decode("utf-8", errors="replace")
                                new_text, n = enhance_asset_md_images(
                                    md_text, item["rel"], out, root,
                                    batch_files=batch_files,
                                    batch_basenames=batch_image_basenames)
                                if _is_cancelled(item["fname"]):
                                    # 富解析期间被取消：删除刚复制的图片，不落盘 md
                                    if n:
                                        shutil.rmtree(out.parent / "images" / out.stem,
                                                      ignore_errors=True)
                                    _emit_cancelled(item["fname"], item["base"],
                                                    item["share"])
                                    continue
                                normalized = md_text.replace("\r\n", "\n").replace("\r", "\n")
                                if n or new_text != normalized:
                                    atomic_write_text(out, new_text)
                                    if n:
                                        safe_print(
                                            f"[上传解析] {item['fname']} 图片 {n} 张")
                                    else:
                                        safe_print(
                                            f"[上传解析] {item['fname']} 正文附译")
                                else:
                                    # 无图片引用、无外文：按原字节直存，不改动换行/编码
                                    atomic_write_bytes(out, md_bytes)
                            except Exception as e:
                                # 富解析失败降级：原样落盘，文件仍算上传成功
                                safe_print(
                                    f"[上传解析降级] {item['fname']}："
                                    f"{type(e).__name__}: {e}")
                                try:
                                    if out is None:
                                        out = _unique_path(item["target"].parent,
                                                           item["target"].name)
                                    atomic_write_bytes(out, md_bytes)
                                except Exception as e2:
                                    skipped.append({
                                        "name": item["fname"],
                                        "reason": f"写入失败：{type(e2).__name__}: {e2}"})
                                    _emit({"type": "progress", "task_id": task_id,
                                           "pct": round(item["base"] + item["share"])})
                                    _emit({"type": "file_result", "task_id": task_id,
                                           "name": item["fname"], "ok": False,
                                           "skipped": skipped[-1]})
                                    continue
                            rel_out = out.relative_to(root).as_posix()
                            uploaded.append(rel_out)
                            _emit({"type": "progress", "task_id": task_id,
                                   "pct": round(item["base"] + item["share"])})
                            _emit({"type": "file_result", "task_id": task_id,
                                   "name": item["fname"], "ok": True,
                                   "path": rel_out})
                    # F 检查点（100%）：整体资产树 build + 收尾
                    if not task["stop"].is_set():
                        tree = _build_tree(root)
                        _emit({"type": "progress", "task_id": task_id, "pct": 100})
                        _emit({"type": "result", "task_id": task_id, "ok": True,
                               "uploaded": uploaded, "skipped": skipped,
                               "dirs_created": dirs_created, "tree": tree})
                    else:
                        _emit({"type": "aborted", "task_id": task_id})
                except (BrokenPipeError, ConnectionResetError):
                    pass
                except Exception as e:
                    try:
                        if is_disk_full(e):
                            # 提交阶段写满：已提交项完整保留并如实上报，未处理项
                            # 记为「磁盘空间不足」，不再继续写盘（AC-7）
                            for fname, _staged, _inline in files:
                                if fname not in finished_names:
                                    skipped.append({"name": fname,
                                                    "reason": "磁盘空间不足"})
                            _emit({"type": "result", "task_id": task_id, "ok": True,
                                   "uploaded": uploaded, "skipped": skipped,
                                   "dirs_created": dirs_created,
                                   "tree": _build_tree(root)})
                        else:
                            _emit({"type": "error", "task_id": task_id,
                                   "error": f"{type(e).__name__}: {e}"})
                    except Exception:
                        pass
                finally:
                    with _parse_tasks_lock:
                        _PARSE_TASKS.pop(task_id, None)
            else:
                self._send_json({"ok": False, "error": "不支持的操作"}, 404)
        else:
            return False
        return True


# 在 AssetsApiMixin 类定义结束后把辅助函数挂为实例方法
AssetsApiMixin._do_download_result = _api_assets_do_download_result
