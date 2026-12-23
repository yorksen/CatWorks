#!/usr/bin/env python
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
"""tools_fileops.py — agent 的文件资产管理与协同编辑工具

职责单一：定义 LLM 可调用的文件操作工具（33 个）与操作指南工具：
  - 目录：create_directory / delete_directory / rename_directory
  - 文件：create_file / delete_file / write_file_content / append_file_content / rename_file
  - 局部编辑：replace_text / insert_after / insert_before / replace_lines / patch_file
    （只传差异，避免整篇重写）
  - 复制/移动：copy_file / copy_directory / move_file / move_directory
  - 查看：list_directory / list_session_files / read_file / read_lines / read_ext_file / read_ext_lines / read_kb_file
  - 临时文件：delete_session_file（仅删除会话临时目录中的单个文件）
  - 统计：count_file_chars / count_ext_file_chars / count_kb_file_chars
  - 协同编辑：get_current_asset_file / list_unsaved_files / save_asset_file /
    save_current_edit_file
  - 指南：file_ops_guide（改动文件系统前必须先调用）

资产类工具（read_file / count_file_chars 等）作用范围锁死在当前会话资产目录内；
`read_ext_file` / `count_ext_file_chars` 限本会话 SessionFiles，
`read_kb_file` / `count_kb_file_chars` 限知识库 Raw 目录。会话资产根目录与会话 ID 由 agent_context 的 contextvars 注入（按请求隔离），
编辑器状态读写统一交给 editor_state（RLock 保护），供前端 HTTP 轮询接口同步读取。
"""

import json
import re
import shutil
from pathlib import Path

from langchain_core.tools import tool

from sources.core import asset_paths
from sources.core import context_builder
from sources.core import delete_audit
from sources.core import editor_state
from sources.core import prompt_enhancers
from sources.core import recycle_bin
from sources.docproc import doc_deleter
from sources.docproc import doc_rebuilder
from sources.webui.assets import copy_asset_paths, move_asset_paths
from sources.agents.agent_context import (
    _flag_file_ops,
    _get_assets_root,
    _get_session_id,
)


# 匹配 Markdown 图片语法中引用 SessionFiles 临时图片的 URL：
# ![alt](/api/session_ext_image?sid=X&key=Y)
_SESSION_IMAGE_MD_RE = re.compile(
    r'!\[([^\]]*)\]\((/api/session_ext_image\?[^)]*)\)'
)


def _migrate_session_images_in_md(content, assets_root, sid, md_rel=""):
    """把 Markdown 中引用的 SessionFiles 临时图片迁移到资产目录。

    扫描 ``![alt](/api/session_ext_image?sid=X&key=Y)``：
    - 仅处理 sid 与当前会话一致的引用；sid 不一致、无 key、图片不存在、复制失败
      时均保留原 URL，不中断写入。
    - 命中时把图片从 SessionFiles 复制到 ``<md 所在目录>/images/<key>``
      （已存在则跳过，key 含内容 md5，天然去重），并重写为 ``![alt](images/<key>)``。
      图片落在 md 同级目录，使引用按 Markdown 通用约定（相对 md 所在目录）即可解析，
      与导入知识库时按文档目录找图的规则一致。

    返回 (new_content, migrated_rel_paths)。
    """
    if not content or not sid or assets_root is None:
        return content, []
    from sources.webui import uploads
    from urllib.parse import urlparse, parse_qs

    migrated = []
    root = Path(assets_root)
    # 多一层形参，避免与下方 repl 内拷贝使用过的 ``rel`` 变量重名
    parent = Path(md_rel).parent.as_posix() if md_rel else ""
    dest_dir = (root / parent / "images") if parent not in ("", ".") else (root / "images")

    def repl(m):
        alt = m.group(1)
        url = m.group(2)
        qs = parse_qs(urlparse(url).query)
        img_sid = (qs.get("sid") or [""])[0]
        key = (qs.get("key") or [""])[0]
        if img_sid != sid or not key:
            return m.group(0)
        src = uploads.load_session_ext_image(img_sid, key)
        if src is None:
            # 嵌套 key（如生成图片的 images/xxx.png）走 rel 读取
            src = uploads.load_session_ext_rel_image(img_sid, key)
        if src is None:
            return m.group(0)
        try:
            name = Path(key).name
            dest_dir.mkdir(parents=True, exist_ok=True)
            dest = dest_dir / name
            if not dest.exists():
                shutil.copy2(src, dest)
            rel = f"images/{name}"
            if rel not in migrated:
                migrated.append(rel)
            return f"![{alt}]({rel})"
        except Exception:
            return m.group(0)

    new_content = _SESSION_IMAGE_MD_RE.sub(repl, content)
    # 同时支持 AI 直接写「会话临时目录文件名 / 相对路径」形式的引用（如 list_session_files
    # 列出的 牛蛙-活体-01.6e218ad2.webp、images/xxx.png），命中当前会话临时目录则一并转存，
    # 避免手写临时文件名时系统不认、文档缺图。
    new_content, more = _migrate_session_temp_refs_in_md(new_content, assets_root, sid, md_rel)
    for rel in more:
        if rel not in migrated:
            migrated.append(rel)
    return new_content, migrated


_MD_IMAGE_REF_RE = re.compile(r"!\[([^\]]*)\]\(([^)]+)\)")


def _migrate_session_temp_refs_in_md(content, assets_root, sid, md_rel=""):
    """把 Markdown 中以「会话临时目录文件名/相对路径」直接引用的图片迁移到资产目录。

    AI 可能通过 ``list_session_files`` 看到临时文件名（如 ``牛蛙-活体-01.6e218ad2.webp``
    或嵌套的 ``images/xxx.png``）后直接写进文档，而未包成
    ``/api/session_ext_image?sid=...&key=...`` URL。这里对每个本地相对路径图片引用：

    - 已在 md 目录或资产根下存在 → 不动（已实体化，交由 ``_localize_md_image_refs``）；
    - 否则尝试在当前会话临时目录（``SessionFiles/<sid>``）定位该文件：平铺 key 走
      ``load_session_ext_image``，``images/...`` 嵌套 key 走 ``load_session_ext_rel_image``；
      命中则复制到 md 所在目录的 ``images/<basename>`` 并重写引用为 ``images/<basename>``；
    - 定位不到 → 原样保留，交由 ``_missing_image_refs`` 做缺图提醒。

    仅处理当前会话 sid 下的临时文件；远程 URL、绝对路径、``/api`` 端点、锚点一律跳过。
    返回 ``(new_content, migrated_rel_paths)``。
    """
    if not content or not sid or assets_root is None:
        return content, []
    from sources.docproc import md_parser
    from sources.webui import uploads

    migrated = []
    root = Path(assets_root)
    parent = Path(md_rel).parent.as_posix() if md_rel else ""
    dest_dir = (root / parent / "images") if parent not in ("", ".") else (root / "images")

    def repl(m):
        alt, raw = m.group(1), m.group(2)
        src = (md_parser._split_image_ref(raw)[0] or "").strip()
        if (not src or src.startswith(("/", "#"))
                or re.match(r"^(https?:|data:|mailto:)", src, re.IGNORECASE)):
            return m.group(0)
        name = Path(src).name
        images_rel = f"images/{name}"
        # 1) 引用本身已在 md 目录或资产根解析得到 → 不动（已实体化或本就正确）。
        if (root / parent / src).is_file() or (root / src).is_file():
            return m.group(0)
        # 2) 同名图片已转存在资产目录的 images/ 下（md 目录或资产根）→ 仅把引用修正为
        #    images/<name> 使其可解析，不重复复制、不计入迁移（key 含 md5，同名即同内容）。
        if src != images_rel and (
                (root / parent / images_rel).is_file() or (root / images_rel).is_file()):
            return f"![{alt}]({images_rel})"
        # 3) 否则去当前会话临时目录定位，命中则转存。
        src_path = uploads.load_session_ext_image(sid, src)
        if src_path is None:
            src_path = uploads.load_session_ext_rel_image(sid, src)
        if src_path is None:
            return m.group(0)
        try:
            dest_dir.mkdir(parents=True, exist_ok=True)
            dest = dest_dir / name
            if not dest.exists():
                shutil.copy2(src_path, dest)
            if images_rel not in migrated:
                migrated.append(images_rel)
            return f"![{alt}]({images_rel})"
        except Exception:
            return m.group(0)

    return _MD_IMAGE_REF_RE.sub(repl, content), migrated


def _localize_md_image_refs(content, assets_root, md_rel):
    """把「资产根相对」的图片引用实体化到 md 所在目录，使引用按 md 目录即可解析。

    LLM 生图工具返回的路径是资产根相对的（如 ``images/xxx.png``）；若 md 写在子目录，
    直接引用会与 Markdown 通用约定（相对 md 所在目录）不一致。这里对每个本地图片引用：

    - 以 md 所在目录解析已存在 → 保持不动（已符合约定）；
    - 否则若资产根下存在同名文件 → 复制到 ``<md 所在目录>/<src>``，引用文本不变；
    - 都找不到 → 保持原样（缺图交由后续流程处理）。

    md 位于资产根时无前缀差异，直接返回原内容。
    """
    if not content or assets_root is None or not md_rel:
        return content
    from sources.docproc import md_parser

    root = Path(assets_root)
    parent = Path(md_rel).parent.as_posix()
    if parent in ("", "."):
        return content

    def repl(m):
        alt, raw = m.group(1), m.group(2)
        src = (md_parser._split_image_ref(raw)[0] or "").strip()
        if (not src or src.startswith("/")
                or re.match(r"^(https?:|data:|mailto:|#)", src, re.IGNORECASE)):
            return m.group(0)
        md_target = root / parent / src
        if md_target.exists():
            return m.group(0)
        root_target = root / src
        if not root_target.is_file():
            return m.group(0)
        try:
            md_target.parent.mkdir(parents=True, exist_ok=True)
            if not md_target.exists():
                shutil.copy2(root_target, md_target)
        except Exception:
            return m.group(0)
        return m.group(0)  # 只做实体化，引用文本保持「相对 md 目录」的从简形式

    return _MD_IMAGE_REF_RE.sub(repl, content)


def _missing_image_refs(content, assets_root, md_rel):
    """返回文档引用、但 md 目录与资产根下都不存在的本地图片路径（去重保序）。

    写入后的即时自检：若模型手写 ``images/xxx.png`` 而未真正转存，图片文件并不存在，
    写入虽成功但文档引用会失效；据此在工具结果里提醒模型改用临时引用重写。
    """
    if not content or assets_root is None:
        return []
    from sources.docproc import md_parser

    root = Path(assets_root)
    parent = Path(md_rel).parent.as_posix() if md_rel else ""
    missing = []
    for m in _MD_IMAGE_REF_RE.finditer(content):
        src = (md_parser._split_image_ref(m.group(2))[0] or "").strip()
        if (not src or src.startswith(("/", "#"))
                or re.match(r"^(https?:|data:|mailto:)", src, re.IGNORECASE)):
            continue
        if (root / parent / src).is_file() or (root / src).is_file():
            continue
        if src not in missing:
            missing.append(src)
    return missing


def _image_missing_hint(content, assets_root, md_rel):
    """生成写入结果末尾的缺图提醒；没有缺失图片时返回空串。"""
    missing = _missing_image_refs(content, assets_root, md_rel)
    if not missing:
        return ""
    shown = "、".join(missing[:3]) + ("等" if len(missing) > 3 else "")
    return (
        f"\n提示：文档引用的本地图片不存在：{shown}。这些图片没有真正转存——"
        "请把 search_images / generate_image 返回的临时引用"
        "（/api/session_ext_image?sid=...&key=...）原样写入 content，由系统自动转存到"
        "资产目录；不要手写 images/xxx.png 资产路径。"
    )


def _image_migrated_note(migrated):
    """图片自动转存成功时，在工具结果末尾追加一条可被真实性校验识别的标记。

    文件写入工具（create_file / write_file_content / append_file_content /
    patch_file / replace_lines / replace_text / insert_* / save_asset_file）在落盘前
    会把文档引用的会话临时图片复制到资产 images/（_migrate_session_images_in_md）。
    这是隐式发生的「图片保存」：react_agent 的工具调用真实性校验只按工具名记账，
    若不把这件事暴露出来，agent 如实声明「图片已保存」会被误判为未执行而拦截。
    没有转存任何图片时返回空串，不改变无图写入的返回结果。
    """
    n = len(migrated or [])
    if not n:
        return ""
    return f"\n（已自动转存 {n} 张图片到文档目录的 images/）"


@tool
def file_ops_guide() -> str:
    """查询文件操作工具的完整使用指南。**在执行任何会改动文件系统的操作之前必须先调用本工具**，
    包括：创建文件、删除文件、重命名文件、复制/移动文件、创建目录、删除目录、重命名目录、
    复制/移动文件夹、写入/覆盖文件内容等。
    返回所有文件工具的用途、正确参数格式（完整相对路径）、选用决策树、典型场景步骤与常见错误。
    务必严格按其指引调用写入类工具，不要仅凭记忆直接在回复中描述操作结果。"""
    return prompt_enhancers.get_file_ops_guide()


def _safe_resolve(rel: str, must_exist: bool = False) -> Path | None:
    """将相对路径安全解析为资产目录内的绝对路径，越界返回 None。

    must_exist=True 时还校验目标是否存在；若精确路径不存在，则尝试按文件名
    在资产树中搜索匹配文件（LLM 可能只传了文件名而非完整相对路径），唯一
    匹配时返回该文件，否则返回 None。
    """
    _root = _get_assets_root()
    if _root is None:
        return None
    root = _root.resolve()
    rel = (rel or "").strip()
    # 绝对路径一律拒绝：不允许借剥离前导斜杠把越界路径变相当成相对路径
    if rel.startswith(("/", "\\")) or Path(rel).is_absolute():
        return None
    rel = rel.strip('/')
    if not rel:
        return root
    target = (root / rel).resolve()
    try:
        target.relative_to(root)
    except ValueError:
        return None
    if must_exist and not target.exists():
        # 精确路径不存在：按文件名在资产树中搜索（兼容 LLM 只传文件名的情况）
        name = Path(rel).name
        matches = [p for p in root.rglob(name) if p.is_file()]
        if len(matches) == 1:
            return matches[0].resolve()
        return None
    return target


TEXT_EXTS = (".md", ".txt", ".json", ".lrc")


def _ensure_text_ext(path: Path) -> Path:
    """确保文件名使用受支持的文本扩展名，未指定或不支持时补全为 .md。"""
    if path.suffix.lower() not in TEXT_EXTS:
        path = path.with_suffix('.md')
    return path


def _resolve_write_target(path: str, require_exist: bool):
    """解析写入/编辑目标文件（_write_asset_file 与局部编辑工具共用）。

    返回 (target, error)：error 非空时调用方直接作为结果返回；target 为资产目录内
    的绝对 Path。统一处理路径安全（_safe_resolve）、扩展名补全（.md/.txt/.json/.lrc
    原样保留，其余补 .md）、按文件名在资产树中兜底查找（兼容 LLM 只传文件名），
    避免多处重复实现。
    require_exist=True 时目标必须是已存在的文件，否则返回错误。
    """
    if _get_assets_root() is None:
        return None, "错误：未指定当前会话资产目录，无法操作。"
    target = _safe_resolve(path)
    if target is None:
        return None, f"错误：路径「{path}」不合法或越出资产目录范围。"
    target = _ensure_text_ext(target)
    if not target.exists():
        root = _get_assets_root().resolve()
        matches = [p for p in root.rglob(target.name) if p.is_file()]
        if len(matches) == 1:
            target = matches[0]
    if require_exist and not target.is_file():
        return None, f"错误：文件「{path}」不存在或路径越界。"
    return target, None


def _read_asset_base(sid, rel: str, target: Path):
    """读取目标文件的最新内容：优先取编辑态未保存缓存，其次取磁盘。

    局部编辑工具以此为基准做替换/插入，保证修改基于用户最新编辑内容而非磁盘旧版。
    无缓存且磁盘不可读时返回 None。
    """
    dirty = editor_state.get_dirty(sid, rel) if sid else None
    if dirty is not None:
        return dirty
    try:
        return target.read_text(encoding="utf-8")
    except Exception:
        return None


def _find_all(text: str, sub: str):
    """返回 sub 在 text 中所有非重叠出现的起始索引列表。"""
    if not sub:
        return []
    indices = []
    start = 0
    while True:
        i = text.find(sub, start)
        if i == -1:
            break
        indices.append(i)
        start = i + len(sub)
    return indices


def _line_of(text: str, index: int) -> int:
    """返回 text 中 index 位置所在的行号（1-based）。"""
    return text[:index].count("\n") + 1


def _persist_asset_content(rel: str, target: Path, content: str,
                           tool_name: str, disk_msg: str, memory_msg: str) -> str:
    """写入编辑结果：编辑态或存在未保存内容时只写内存缓存，否则直接落盘。

    与 _write_asset_file 共用同一套分流逻辑：
      - in_memory（有 dirty 或正处于编辑态）：mark_dirty 标记未保存，面板仍打开
        时附 pending 驱动前端刷新，不落盘；
      - 否则：写磁盘；当前打开但非编辑态的文件写盘后也设 pending 驱动 UI 刷新。
    调用方需在传入前对 content 完成 SessionFiles 图片迁移与引用实体化。
    """
    sid = _get_session_id()
    cur = editor_state.get_current(sid) if sid else None
    dirty = editor_state.get_dirty(sid, rel) if sid else None
    editing = bool(cur and cur.get("path") == rel and cur.get("editing"))
    in_memory = dirty is not None or editing
    hint = (_image_missing_hint(content, _get_assets_root(), rel)
            if Path(rel).suffix.lower() == ".md" else "")
    if in_memory:
        editor_state.mark_dirty(sid, rel, content, target)
        if cur and cur.get("path") == rel:
            editor_state.set_pending(sid, rel, content)
        _flag_file_ops({"tool": tool_name, "path": rel})
        return memory_msg + hint
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    if cur and cur.get("path") == rel and not cur.get("editing"):
        editor_state.set_pending(sid, rel, content)
    _flag_file_ops({"tool": tool_name, "path": rel})
    return disk_msg + hint


def _commit_edit(rel: str, target: Path, new_content: str, root, sid,
                 tool_name: str, disk_msg: str) -> str:
    """局部编辑结果提交（replace_text / insert_* 共用）：
    Markdown 先执行 SessionFiles 图片迁移与引用实体化，JSON 保持原文；
    再按编辑态分流落盘或写内存。"""
    migrated = []
    if target.suffix.lower() == ".md":
        new_content, migrated = _migrate_session_images_in_md(new_content, root, sid, rel)
        new_content = _localize_md_image_refs(new_content, root, rel)
    note = _image_migrated_note(migrated)
    if note:
        disk_msg = disk_msg + note
    memory_msg = disk_msg + "（未保存，保存后落盘）"
    return _persist_asset_content(rel, target, new_content, tool_name, disk_msg, memory_msg)


@tool
def create_directory(path: str) -> str:
    """在当前会话的资产目录下创建子目录。path 为相对路径，如 "docs" 或 "project/notes"。
    支持多级目录创建（父目录不存在时自动创建）。目录已存在时视为成功。"""
    if _get_assets_root() is None:
        return "错误：未指定当前会话资产目录，无法操作。"
    target = _safe_resolve(path)
    if target is None:
        return f"错误：路径「{path}」不合法或越出资产目录范围。"
    try:
        target.mkdir(parents=True, exist_ok=True)
        _flag_file_ops({"tool": "create_directory", "path": path})
        return f"已创建目录：{path}"
    except Exception as e:
        return f"创建目录失败：{type(e).__name__}: {e}"


def _remove_prefer_trash(target: Path, tool_name: str) -> str:
    """删除资产文件/目录：优先移入系统回收站，不可用时降级直接删除。

    返回 "trash"（已移入回收站）或 "direct"（回收站不可用，已直接删除）。
    - 回收站机制不可用（TrashUnavailable）：先直接删除，成功后写审计日志留痕，
      便于回溯「哪次删除是因为回收站不可用而直接删的」；
    - 单项移入失败（TrashFailed，如文件被占用）：原样抛出，由调用方转成工具错误，
      不退化为直接删除（避免把单项问题误判成机制不可用而永久删除）。
    """
    try:
        recycle_bin.move_to_trash(target)
        return "trash"
    except recycle_bin.TrashUnavailable as e:
        if target.is_dir():
            shutil.rmtree(target)
        else:
            target.unlink()
        delete_audit.log_direct_delete(
            target, str(e) or "回收站不可用",
            tool=tool_name, session_id=_get_session_id() or "")
        return "direct"


@tool
def delete_directory(path: str) -> str:
    """删除当前会话资产目录下的子目录（含其全部内容）。path 为相对路径。
    不允许删除根目录本身。删除会优先把整个目录移动到系统回收站，可在回收站中还原；
    回收站不可用时才直接删除，此时不可恢复。
    若该目录下的文件正在被用户查看或编辑，删除后其查看/编辑面板会自动关闭，未保存内容一并清除。"""
    if _get_assets_root() is None:
        return "错误：未指定当前会话资产目录，无法操作。"
    target = _safe_resolve(path, must_exist=True)
    if target is None:
        return f"错误：目录「{path}」不存在或路径越界。"
    if target == _get_assets_root().resolve():
        return "错误：不允许删除根目录。"
    if not target.is_dir():
        return f"错误：「{path}」不是目录。"
    try:
        mode = _remove_prefer_trash(target, "delete_directory")
    except recycle_bin.TrashFailed as e:
        return f"删除目录失败：{e}"
    except Exception as e:
        return f"删除目录失败：{type(e).__name__}: {e}"
    _flag_file_ops({"tool": "delete_directory", "path": path})
    # 该目录下若有打开（浏览或编辑）的文件：通知前端关闭面板，并清除其未保存内容缓存
    sid = _get_session_id()
    if sid:
        editor_state.on_deleted(sid, path, True)
    suffix = "（已移入系统回收站）" if mode == "trash" else "（回收站不可用，已直接删除）"
    return f"已删除目录：{path}{suffix}"


@tool
def rename_directory(path: str, new_name: str) -> str:
    """重命名当前会话资产目录下的子目录。path 为目录相对路径，new_name 为新目录名（仅名称，不含路径）。
    不允许重命名根目录。若该目录下存在未保存文件或正在编辑的文件，重命名后相关状态会自动迁移。"""
    if _get_assets_root() is None:
        return "错误：未指定当前会话资产目录，无法操作。"
    target = _safe_resolve(path, must_exist=True)
    if target is None:
        return f"错误：目录「{path}」不存在或路径越界。"
    if target == _get_assets_root().resolve():
        return "错误：不允许重命名根目录。"
    if not target.is_dir():
        return f"错误：「{path}」不是目录。"
    new_name = (new_name or "").strip().strip('/')
    if not new_name or '/' in new_name:
        return "错误：new_name 不能为空且不能含路径分隔符。"
    dest = target.parent / new_name
    try:
        dest.resolve().relative_to(_get_assets_root().resolve())
    except ValueError:
        return "错误：目标路径越界。"
    if dest.exists():
        return f"错误：目标名称「{new_name}」已存在。"
    # 迁移目录下所有文件的编辑器状态到新目录前缀
    sid = _get_session_id()
    try:
        target.rename(dest)
    except Exception as e:
        return f"重命名目录失败：{type(e).__name__}: {e}"
    new_rel = (path.rsplit('/', 1)[0] + '/' + new_name) if '/' in path else new_name
    if sid:
        editor_state.rename_dir(sid, path, new_rel, str(target), str(dest))
    _flag_file_ops({"tool": "rename_directory", "path": path, "target": new_rel})
    return f"已将目录「{path}」重命名为「{new_name}」"


@tool
def create_file(path: str, content: str = "") -> str:
    """在当前会话的资产目录下创建文本文件并写入内容。path 为相对路径（如 "notes.md" 或 "docs/plan.md"）。
    支持 .md、.txt、.json、.lrc 扩展名并原样保留；未指定扩展名或其他扩展名时自动补全为 .md。
    content 为对应格式的内容：.md 按 Markdown、.txt 按纯文本、.json 按 JSON、.lrc 按歌词时间标签写入，
    .txt/.json/.lrc 不做格式化、图片扫描或内容转换。
    若文件已存在则覆盖写入。父目录不存在时自动创建。"""
    if _get_assets_root() is None:
        return "错误：未指定当前会话资产目录，无法操作。"
    target = _safe_resolve(path)
    if target is None:
        return f"错误：路径「{path}」不合法或越出资产目录范围。"
    target = _ensure_text_ext(target)
    try:
        root = _get_assets_root().resolve()
        sid = _get_session_id()
        rel = target.relative_to(root).as_posix()
        content = content or ""
        migrated = []
        # 仅 Markdown 做图片迁移与引用实体化；其他文本格式必须按调用方原文写入。
        if target.suffix.lower() == ".md":
            content, migrated = _migrate_session_images_in_md(content, root, sid, rel)
            content = _localize_md_image_refs(content, root, rel)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        _flag_file_ops({"tool": "create_file", "path": rel})
        hint = _image_missing_hint(content, root, rel) if target.suffix.lower() == ".md" else ""
        return (f"已创建文件：{rel}" + _image_migrated_note(migrated) + hint)
    except Exception as e:
        return f"创建文件失败：{type(e).__name__}: {e}"


@tool
def delete_file(path: str) -> str:
    """删除当前会话资产目录下的文件。
    path：文件的**完整相对路径**（如 "docs/notes.md"），必须来自
      get_current_asset_file 返回的 path 字段，不要只传文件名。仅删除文件，不删除目录。
    删除会优先把文件移动到系统回收站，可在回收站中还原；回收站不可用时才直接删除。
    若该文件正在被用户查看或编辑，删除后其查看/编辑面板会自动关闭，未保存内容一并清除。"""
    if _get_assets_root() is None:
        return "错误：未指定当前会话资产目录，无法操作。"
    target = _safe_resolve(path, must_exist=True)
    if target is None:
        return f"错误：文件「{path}」不存在或路径越界。"
    if not target.is_file():
        return f"错误：「{path}」不是文件。"
    try:
        mode = _remove_prefer_trash(target, "delete_file")
    except recycle_bin.TrashFailed as e:
        return f"删除文件失败：{e}"
    except Exception as e:
        return f"删除文件失败：{type(e).__name__}: {e}"
    _flag_file_ops({"tool": "delete_file", "path": path})
    # 该文件若处于打开（浏览或编辑）状态：通知前端关闭面板，并清除未保存内容缓存
    sid = _get_session_id()
    if sid:
        rel = target.relative_to(_get_assets_root().resolve()).as_posix()
        editor_state.on_deleted(sid, rel, False)
    suffix = "（已移入系统回收站）" if mode == "trash" else "（回收站不可用，已直接删除）"
    return f"已删除文件：{path}{suffix}"


def _write_asset_file(path: str, content: str, append: bool) -> str:
    """写入/追加资产文件的公共实现（write_file_content 与 append_file_content 共用）。

    append=False 为覆盖写入，append=True 为在末尾追加。路径解析、编辑态联动
    （dirty + pending）与落盘分流统一交给 _resolve_write_target / _persist_asset_content，
    与局部编辑工具（replace_text / insert_after / insert_before）共享同一套实现，避免重复。
    """
    target, err = _resolve_write_target(path, require_exist=False)
    if err:
        return err
    try:
        root = _get_assets_root().resolve()
        rel = target.relative_to(root).as_posix()
        sid = _get_session_id()
        tool_name = "append_file_content" if append else "write_file_content"
        if append:
            # 追加：以「内存未保存内容 → 磁盘内容」为基准，保证始终基于最新内容
            base = _read_asset_base(sid, rel, target) or ""
            new_content = base + content
        else:
            new_content = content
        # 仅 Markdown 在写入前迁移 SessionFiles 图片并实体化引用；
        # .txt/.json/.lrc 必须按调用方原文写入，不能扫描或改写其中的类 Markdown 字符串。
        migrated = []
        if target.suffix.lower() == ".md":
            new_content, migrated = _migrate_session_images_in_md(new_content, root, sid, rel)
            new_content = _localize_md_image_refs(new_content, root, rel)
        note = _image_migrated_note(migrated)
        if append:
            disk_msg = f"已追加写入：{rel}（本次 {len(content)} 字符，累计 {len(new_content)} 字符）" + note
            memory_msg = disk_msg + "（未保存，保存后落盘）"
        else:
            disk_msg = f"已写入文件：{rel}（{len(content)} 字符）" + note
            memory_msg = f"已更新文件：{rel}（{len(content)} 字符，未保存，保存后落盘）" + note
        return _persist_asset_content(rel, target, new_content, tool_name, disk_msg, memory_msg)
    except Exception as e:
        return f"{'追加写入' if append else '写入文件'}失败：{type(e).__name__}: {e}"


@tool
def write_file_content(path: str, content: str) -> str:
    """向当前会话资产目录下的文件写入内容（覆盖原有内容）。
    path：文件的**完整相对路径**（如 "docs/notes.md"）。若覆盖已打开的文件，
      必须使用 get_current_asset_file 返回的 path 字段，不要只传文件名。
      文件扩展名支持 .md（非 .md/.txt/.json/.lrc 路径沿用 .md 自动补全/替换规则）与
      .txt/.json/.lrc（原样保留）。content 分别为 Markdown、纯文本、JSON 或 LRC 文本；
      .txt/.json/.lrc 不做格式化、图片扫描或内容转换。
    文件不存在时自动创建；父目录不存在时自动创建。
    本工具为**覆盖**语义，第二次调用会冲掉第一次内容；写长文档请改用
    「先 create_file 写首段，再逐段 append_file_content 追加」，切勿重复调用本工具追加。
    写入位置由系统自动判断：若目标存在**未保存内容**（编辑中，或面板已关闭但改动尚未存档），
    则只更新内存（标记未保存，等待 save_asset_file 或用户点「完成」才落盘）；否则直接写入磁盘。
    只更新内存时返回「已更新文件：…（未保存，保存后落盘）」，已落盘时返回「已写入文件：…」。"""
    return _write_asset_file(path, content, append=False)


@tool
def append_file_content(path: str, content: str) -> str:
    """在当前会话资产目录下的**文件末尾追加**内容（不覆盖原有内容）。
    path：文件的**完整相对路径**（如 "docs/notes.md"）。若追加到已打开的文件，
      必须使用 get_current_asset_file 返回的 path 字段，不要只传文件名。
      文件扩展名支持 .md（非 .md/.txt/.json/.lrc 路径沿用 .md 自动补全/替换规则）与
      .txt/.json/.lrc（原样保留）。content 分别为 Markdown、纯文本、JSON 或 LRC 文本；
      .txt/.json/.lrc 不做格式化、图片扫描或内容转换。
    文件或父目录不存在时自动创建。与 write_file_content 的覆盖写入互补：
    写长文档时用「先 create_file 写首段，再用本工具逐段追加」，禁止用省略标记代替正文。
    写入位置由系统自动判断：若目标存在**未保存内容**（编辑中，或面板已关闭但改动尚未存档），
    则只更新内存（标记未保存，等待 save_asset_file 或用户点「完成」才落盘）；否则直接追加到磁盘。
    返回本次追加与累计字符数；只更新内存时返回末尾会带「（未保存，保存后落盘）」，
    无此后缀表示已直接落盘。"""
    return _write_asset_file(path, content, append=True)


@tool
def replace_text(path: str, old: str, new: str = "", count: int = 1) -> str:
    """精确字符串替换：把当前会话资产文件中的 old 片段替换为 new，**只传差异、不传全文**，
    适合「改一句话 / 改一个参数值 / 改一个术语」，避免大文件整篇重写。
    path：文件的**完整相对路径**（如 "docs/设计.md"），修改前建议先用 read_file 读取确认锚点。
    old：待替换的原文片段，必须与文件内容**逐字符一致**（含空格、标点、全半角、换行）。
    new：替换后的新内容，可为空字符串（等价于删除匹配片段）。
    count：替换处数上限，默认 1。
      - count=1（默认）：只允许**唯一匹配**；匹配到 0 处或多处均报错（多处时返回所有候选行号，
        请加长 old 使其唯一，或改用 count=-1 替换全部）。
      - count=-1：替换**全部**匹配，返回替换总处数与每处行号。
      - count=0：非法值，直接报错。
    写入落点由系统自动判断：目标存在未保存内容或处于编辑态时只更新内存（标记未保存，
    保存后落盘），否则直接落盘；返回末尾带「（未保存，保存后落盘）」表示只写了内存。"""
    if not old:
        return "错误：old 不能为空。"
    if count == 0:
        return "错误：count 不能为 0（1=仅唯一匹配，-1=替换全部）。"
    target, err = _resolve_write_target(path, require_exist=True)
    if err:
        return err
    root = _get_assets_root().resolve()
    rel = target.relative_to(root).as_posix()
    sid = _get_session_id()
    base = _read_asset_base(sid, rel, target)
    if base is None:
        return f"错误：文件「{path}」无法读取。"
    matches = _find_all(base, old)
    n = len(matches)
    if n == 0:
        return ("错误：未找到锚点，请检查 old 是否与原文逐字符一致"
                "（空格、标点、全半角、换行都必须完全相同）。")
    if count == 1:
        if n > 1:
            lines = sorted({_line_of(base, i) for i in matches})
            return (f"错误：锚点不唯一，匹配到 {n} 处（行 {lines}），"
                    f"请加长 old 使其唯一，或改用 count=-1 替换全部。")
        line = _line_of(base, matches[0])
        new_content = base.replace(old, new, 1)
        disk_msg = f"已替换：{rel}（1 处，行 {line}）"
    else:
        replace_n = n if count == -1 else min(n, count)
        new_content = base.replace(old, new, replace_n)
        lines = sorted({_line_of(base, i) for i in matches[:replace_n]})
        if count == -1:
            disk_msg = f"已替换：{rel}（共 {replace_n} 处，行 {lines}）"
        else:
            disk_msg = f"已替换：{rel}（{replace_n}/{n} 处，行 {lines}）"
    return _commit_edit(rel, target, new_content, root, sid, "replace_text", disk_msg)


def _with_line_breaks(before: str, content: str, after: str) -> str:
    """保证插入内容与前后文本之间至少有一个换行分隔。

    insert_after / insert_before 用于插入块级 Markdown（新章节、新段落），若 AI 传入的
    content 首尾漏带换行，会与相邻行粘连到同一行（如分隔线 ``---`` 后紧跟 ``## 标题``
    变成 ``---## 标题``，Markdown 既不识别分隔线也不识别标题，章节看似消失）。这里在缺失
    侧补一个 ``\\n``，不额外增加空行；content 为空或两侧本就有换行时原样返回。
    """
    if not content:
        return content
    if before and not before.endswith("\n") and not content.startswith("\n"):
        content = "\n" + content
    if after and not after.startswith("\n") and not content.endswith("\n"):
        content = content + "\n"
    return content


def _insert_text(path: str, anchor: str, content: str, after: bool) -> str:
    """insert_after / insert_before 的公共实现：在唯一锚点前/后插入 content（不删原文）。"""
    if not anchor:
        return "错误：anchor 不能为空。"
    target, err = _resolve_write_target(path, require_exist=True)
    if err:
        return err
    root = _get_assets_root().resolve()
    rel = target.relative_to(root).as_posix()
    sid = _get_session_id()
    base = _read_asset_base(sid, rel, target)
    if base is None:
        return f"错误：文件「{path}」无法读取。"
    matches = _find_all(base, anchor)
    n = len(matches)
    if n == 0:
        return ("错误：未找到锚点，请检查 anchor 是否与原文逐字符一致"
                "（空格、标点、全半角、换行都必须完全相同）。")
    if n > 1:
        lines = sorted({_line_of(base, i) for i in matches})
        return f"错误：锚点不唯一，匹配到 {n} 处（行 {lines}），请加长 anchor 使其唯一。"
    idx = matches[0]
    insert_at = idx + len(anchor) if after else idx
    before, after_text = base[:insert_at], base[insert_at:]
    content = _with_line_breaks(before, content, after_text)
    new_content = before + content + after_text
    line = _line_of(base, idx)
    pos = "锚点后" if after else "锚点前"
    tool = "insert_after" if after else "insert_before"
    disk_msg = f"已在{pos}插入：{rel}（行 {line}，本次 {len(content)} 字符）"
    return _commit_edit(rel, target, new_content, root, sid, tool, disk_msg)


@tool
def insert_after(path: str, anchor: str, content: str) -> str:
    """在当前会话资产文件的**锚点字符串之后**插入内容（不删除原文），补上「插入」语义，
    适合「在某小节后新增一段 / 在某标题后插入新章节」，避免整篇重写。
    path：文件的**完整相对路径**；修改前建议先用 read_file 读取确认锚点。
    anchor：定位用的**唯一字符串**，建议取一整行（如小标题「## 3. 接口」）而非短词，避免多处匹配。
    content：要插入的 Markdown 内容。**系统会自动在插入内容与前后文本之间补换行分隔**，保证标题、
    分隔线（---）、列表等块级元素各自独占一行，不会粘连失效；无需自行在首尾补「\\n」。
    anchor 要求**唯一匹配**：匹配到 0 处或多处均报错（多处时返回所有候选行号，请加长 anchor）。
    插入位置在 anchor 结束位置之后。写入落点由系统自动判断：目标存在未保存内容或处于编辑态时
    只更新内存（标记未保存，保存后落盘），否则直接落盘；返回末尾带「（未保存，保存后落盘）」
    表示只写了内存。"""
    return _insert_text(path, anchor, content, after=True)


@tool
def insert_before(path: str, anchor: str, content: str) -> str:
    """在当前会话资产文件的**锚点字符串之前**插入内容（不删除原文），补上「插入」语义，
    适合「在某标题前插入新章节」，避免整篇重写。
    path：文件的**完整相对路径**；修改前建议先用 read_file 读取确认锚点。
    anchor：定位用的**唯一字符串**，建议取一整行而非短词，避免多处匹配。
    content：要插入的 Markdown 内容。**系统会自动在插入内容与前后文本之间补换行分隔**，保证标题、
    分隔线（---）、列表等块级元素各自独占一行，不会粘连失效；无需自行在首尾补「\\n」。
    anchor 要求**唯一匹配**：匹配到 0 处或多处均报错（多处时返回所有候选行号，请加长 anchor）。
    插入位置在 anchor 起始位置之前。写入落点由系统自动判断：目标存在未保存内容或处于编辑态时
    只更新内存（标记未保存，保存后落盘），否则直接落盘；返回末尾带「（未保存，保存后落盘）」
    表示只写了内存。"""
    return _insert_text(path, anchor, content, after=False)


def _text_lines(text: str):
    """按行拆分正文（丢弃换行符），并返回文件主导换行符（\\r\\n / \\n）。"""
    return text.splitlines(), ("\r\n" if "\r\n" in text else "\n")


def _format_line_range(lines, start, end, empty_label: str):
    """按 1-based 行号区间格式化「行号| 正文」并附分页尾注。

    返回 `(text, err)`：`err` 非空表示行号参数或范围非法；内容为空时返回
    「（<empty_label>，共 0 行）」。资产文件与外部附件共用，避免两处重复实现。
    """
    total = len(lines)
    if total == 0:
        return f"（{empty_label}，共 0 行）", ""
    s = _to_int(start, 1)
    e = _to_int(end, 0)
    if s < 1:
        return None, "错误：start 必须 >= 1（行号从 1 开始）。"
    if e != 0 and e < s:
        return None, f"错误：end（{e}）不能小于 start（{s}）。"
    if s > total:
        return None, f"错误：起始行 {s} 超出文件总行数 {total}。"
    truncated = e > total
    if e == 0 or e > total:
        e = total
    body = "\n".join(f"{i}| {lines[i - 1]}" for i in range(s, e + 1))
    tail = f"\n\n（共 {total} 行，本次读取第 {s}~{e} 行"
    if e < total:
        tail += f"，已截断；剩余可继续读 start={e + 1}"
    elif truncated:
        tail += f"，请求的 end 超出总行数，已截断到 {total}"
    tail += "）"
    return body + tail, ""


@tool
def read_lines(path: str, start: int = 1, end: int = 0) -> str:
    """按**行号**读取当前会话资产文件的内容（1-based，含首含尾），比字符 offset 更符合
    「第几行」的直觉，便于配合 replace_lines / patch_file 做精确局部编辑。
    path：文件的**完整相对路径**（如 "docs/设计.md"）。
    start：起始行号（默认 1）。
    end：结束行号（默认 0 表示读到文件末尾；超出总行数自动截断并提示实际总行数）。
    返回每行形如「行号| 正文」；存在未保存的编辑缓存时优先返回缓存内容。
    末尾附总行数与本次区间，便于继续分页读取。"""
    if _get_assets_root() is None:
        return "错误：未指定当前会话资产目录，无法操作。"
    target, err = _resolve_write_target(path, require_exist=True)
    if err:
        return err
    try:
        root = _get_assets_root().resolve()
        rel = target.relative_to(root).as_posix()
        content = _read_asset_base(_get_session_id(), rel, target)
        if content is None:
            return f"错误：文件「{path}」无法读取。"
        lines, _nl = _text_lines(content)
        body, ferr = _format_line_range(lines, start, end, f"文件为空：{rel}")
        return ferr or body
    except Exception as e:
        return f"读取文件失败：{type(e).__name__}: {e}"


@tool
def replace_lines(path: str, start: int, end: int, content: str = "") -> str:
    """按**行号区间**替换当前会话资产文件的内容（1-based，含首含尾），**只传差异、不传全文**，
    适合「第 120~135 行整段换掉」这类需求，避免大文件整篇重写。
    path：文件的**完整相对路径**（如 "docs/设计.md"）；建议先用 read_lines 确认行号。
    start / end：替换区间的起止行号（end >= start；end 超出总行数按末行截断）。
    content：替换后的新内容；为空字符串等价于删除该行区间；行数可与原区间不同。
    写入落点由系统自动判断：目标存在未保存内容或处于编辑态时只更新内存（标记未保存，
    保存后落盘），否则直接落盘；返回末尾带「（未保存，保存后落盘）」表示只写了内存。"""
    s = _to_int(start, 0)
    e = _to_int(end, 0)
    if s < 1:
        return "错误：start 必须 >= 1（行号从 1 开始）。"
    if e < s:
        return f"错误：end（{e}）不能小于 start（{s}）。"
    target, err = _resolve_write_target(path, require_exist=True)
    if err:
        return err
    root = _get_assets_root().resolve()
    rel = target.relative_to(root).as_posix()
    sid = _get_session_id()
    base = _read_asset_base(sid, rel, target)
    if base is None:
        return f"错误：文件「{path}」无法读取。"
    raw = base.splitlines(keepends=True)
    total = len(raw)
    if total == 0:
        return "错误：文件为空，无可替换的行。"
    if s > total:
        return f"错误：起始行 {s} 超出文件总行数 {total}。"
    if e > total:
        e = total
    nl = "\r\n" if "\r\n" in base else "\n"
    before = [x.rstrip("\r\n") for x in raw[:s - 1]]
    after = [x.rstrip("\r\n") for x in raw[e:]]
    new_lines = content.splitlines() if content else []
    new_content = nl.join(before + new_lines + after)
    if base.endswith(("\n", "\r")):
        new_content += nl
    disk_msg = (f"已替换行区间：{rel}（第 {s}~{e} 行 → {len(new_lines)} 行，"
                f"原 {e - s + 1} 行，本次 {len(content)} 字符）")
    return _commit_edit(rel, target, new_content, root, sid, "replace_lines", disk_msg)


def _patch_line_offsets(raw):
    """raw 为 splitlines(keepends=True) 结果：offs[k] 为第 k+1 行起始偏移。"""
    offs = [0]
    acc = 0
    for ln in raw:
        acc += len(ln)
        offs.append(acc)
    return offs


@tool
def patch_file(path: str, diffs: list) -> str:
    """一次性提交**多处局部修改**（批量原子编辑），只传差异、不传全文，适合一篇文档多处小改。
    path：文件的**完整相对路径**（如 "docs/设计.md"）。
    diffs：操作数组，每项按 op 区分必填字段：
      - {"op":"replace","old":"旧片段","new":"新片段"}：唯一匹配后替换（new 省略即删除）；
      - {"op":"delete","old":"旧片段"}：删除唯一匹配的片段；
      - {"op":"insert_after","anchor":"唯一锚点","content":"插入内容"}：锚点后插入；
      - {"op":"insert_before","anchor":"唯一锚点","content":"插入内容"}：锚点前插入；
      - {"op":"replace_lines","start":120,"end":135,"content":"整段新内容"}：按行号区间替换
        （1-based 含首含尾；content 为空等价删除该区间）。
    任一操作失败（锚点 0 处/多处、行号越界、区间重叠）→ **整体回滚**，文件保持原样，
    返回失败项序号与原因。内部按位置从后往前应用，前面的改动不会顶偏后面的位置。
    写入落点与 replace_text 一致：存在未保存内容或处于编辑态时只更新内存（标记未保存，
    保存后落盘），否则直接落盘。返回每项操作的行号与改动字符数。"""
    if isinstance(diffs, str):
        try:
            diffs = json.loads(diffs)
        except Exception:
            return "错误：diffs 必须是操作数组（JSON 数组文本或列表）。"
    if not isinstance(diffs, list):
        return "错误：diffs 必须是操作数组。"
    if not diffs:
        return "无操作：diffs 为空，文件未改动。"
    target, err = _resolve_write_target(path, require_exist=True)
    if err:
        return err
    root = _get_assets_root().resolve()
    rel = target.relative_to(root).as_posix()
    sid = _get_session_id()
    base = _read_asset_base(sid, rel, target)
    if base is None:
        return f"错误：文件「{path}」无法读取。"
    raw = base.splitlines(keepends=True)
    total = len(raw)
    offs = _patch_line_offsets(raw)

    ops = []  # (start, end, repl, label)
    for i, item in enumerate(diffs):
        if not isinstance(item, dict):
            return f"错误：第 {i} 项操作格式非法（应为对象）。文件未改动（原子回滚）。"
        op = str(item.get("op", "")).strip().lower()
        try:
            if op in ("replace", "delete"):
                old = item.get("old", "")
                if not isinstance(old, str) or not old:
                    raise ValueError("old 必须是字符串且不能为空")
                new = "" if op == "delete" else item.get("new", "") or ""
                if not isinstance(new, str):
                    raise ValueError("new 必须是字符串")
                hits = _find_all(base, old)
                if not hits:
                    raise ValueError("未找到 old 匹配片段（请检查空格/标点/全半角/换行）")
                if len(hits) > 1:
                    lines = sorted({_line_of(base, h) for h in hits})
                    raise ValueError(f"old 匹配到 {len(hits)} 处（行 {lines}），请加长使其唯一")
                idx = hits[0]
                ops.append((idx, idx + len(old), new,
                            f"{op} 行 {_line_of(base, idx)}（-{len(old)}/+{len(new)} 字符）"))
            elif op in ("insert_after", "insert_before"):
                anchor = item.get("anchor", "")
                if not isinstance(anchor, str) or not anchor:
                    raise ValueError("anchor 必须是字符串且不能为空")
                content = item.get("content", "") or ""
                if not isinstance(content, str):
                    raise ValueError("content 必须是字符串")
                hits = _find_all(base, anchor)
                if not hits:
                    raise ValueError("未找到 anchor 匹配片段（请检查空格/标点/全半角/换行）")
                if len(hits) > 1:
                    lines = sorted({_line_of(base, h) for h in hits})
                    raise ValueError(f"anchor 匹配到 {len(hits)} 处（行 {lines}），请加长使其唯一")
                idx = hits[0] + (len(anchor) if op == "insert_after" else 0)
                pos = "锚点后" if op == "insert_after" else "锚点前"
                ops.append((idx, idx, content,
                            f"{op} {pos} 行 {_line_of(base, hits[0])}（+{len(content)} 字符）"))
            elif op == "replace_lines":
                s = _to_int(item.get("start"), 0)
                e = _to_int(item.get("end"), 0)
                if s < 1:
                    raise ValueError("start 必须 >= 1（行号从 1 开始）")
                if e < s:
                    raise ValueError(f"end（{e}）不能小于 start（{s}）")
                if s > total:
                    raise ValueError(f"起始行 {s} 超出文件总行数 {total}")
                if e > total:
                    e = total
                content = item.get("content", "") or ""
                if not isinstance(content, str):
                    raise ValueError("content 必须是字符串")
                start_off = offs[s - 1]
                end_off = offs[e] if e < len(offs) else len(base)
                # 原区间以换行结尾时，新内容若未以换行结尾则补一个，保证后续内容独立成行
                if content and not content.endswith("\n") and base[end_off - 1:end_off] == "\n":
                    content += "\n"
                ops.append((start_off, end_off, content,
                            f"replace_lines 第 {s}~{e} 行（-{end_off - start_off}/+{len(content)} 字符）"))
            else:
                raise ValueError(f"不支持的 op「{op}」")
        except ValueError as ex:
            return f"错误：第 {i} 项操作失败：{ex}。文件未改动（原子回滚）。"

    # 区间重叠/位置冲突校验（插入点为零宽区间）
    max_end = -1
    max_end_i = -1
    for i in sorted(range(len(ops)), key=lambda k: ops[k][0]):
        s0, e0 = ops[i][0], ops[i][1]
        if s0 < max_end:
            return (f"错误：第 {i} 项与第 {max_end_i} 项操作区间重叠/位置冲突。"
                    "文件未改动（原子回滚）。")
        if e0 > max_end:
            max_end, max_end_i = e0, i

    # 从后往前应用，位置偏移互不影响；同位置插入按 diffs 数组顺序生效
    new_content = base
    for i in sorted(range(len(ops)), key=lambda k: (ops[k][0], k), reverse=True):
        s0, e0, repl, _label = ops[i]
        if s0 == e0:  # 插入操作：保证与两侧换行分隔，避免标题/分隔线粘连失效
            repl = _with_line_breaks(new_content[:s0], repl, new_content[e0:])
        new_content = new_content[:s0] + repl + new_content[e0:]

    summary = [f"已应用 {len(ops)} 处修改：{rel}"]
    summary += [f"- [{i}] {ops[i][3]}" for i in range(len(ops))]
    return _commit_edit(rel, target, new_content, root, sid, "patch_file", "\n".join(summary))


@tool
def rename_file(path: str, new_name: str) -> str:
    """重命名当前会话资产目录下的文件。
    path：文件的**完整相对路径**（如 "docs/持久层详细设计.md"），必须来自
      get_current_asset_file 返回的 path 字段，不要只传文件名。
    new_name：新文件名（仅名称，不含路径），**必须带扩展名**（如 "01_clip.mp4"、
      "笔记.md"）。若省略扩展名会报错，不会自动补全或继承。
    若该文件有未保存内容或正处于编辑状态，重命名后未保存内容与编辑状态会
    自动迁移到新路径，不会丢失。"""
    if _get_assets_root() is None:
        return "错误：未指定当前会话资产目录，无法操作。"
    target = _safe_resolve(path, must_exist=True)
    if target is None:
        return f"错误：文件「{path}」不存在或路径越界。"
    if not target.is_file():
        return f"错误：「{path}」不是文件。"
    new_name = (new_name or "").strip().strip('/')
    if not new_name or '/' in new_name:
        return "错误：new_name 不能为空且不能含路径分隔符。"
    new_name_path = Path(new_name)
    if not new_name_path.suffix:
        return (f"错误：new_name「{new_name}」缺少扩展名，请带上原文件扩展名"
                f"（如「{new_name}{target.suffix}」）后重试。")
    new_name = new_name_path.name
    dest = target.parent / new_name
    if dest.exists():
        return f"错误：目标名称「{new_name}」已存在。"
    try:
        target.rename(dest)
    except Exception as e:
        return f"重命名文件失败：{type(e).__name__}: {e}"
    # 迁移编辑器状态（current / dirty / pending / mtime）到新路径。
    # 用解析后的真实相对路径（含子目录），而非 LLM 传入的可能不完整路径。
    sid = _get_session_id()
    root = _get_assets_root().resolve()
    old_rel = target.relative_to(root).as_posix()
    new_rel = dest.relative_to(root).as_posix()
    if sid:
        editor_state.rename(sid, old_rel, new_rel, dest)
    _flag_file_ops({"tool": "rename_file", "path": old_rel, "target": new_rel})
    return f"已将文件「{old_rel}」重命名为「{new_name}」"


def _copy_move_src_dest(path: str, target_dir: str, src_is_dir: bool):
    """复制/移动工具的公共校验：资产根、源（存在且类型正确）、目标目录（已存在）。

    返回 (root, src, dest_dir, error)；error 非空时调用方直接把它作为结果返回。
    """
    if _get_assets_root() is None:
        return None, None, None, "错误：未指定当前会话资产目录，无法操作。"
    src = _safe_resolve(path, must_exist=True)
    if src is None:
        kind = "目录" if src_is_dir else "文件"
        return None, None, None, f"错误：{kind}「{path}」不存在或路径越界。"
    if src_is_dir:
        if src == _get_assets_root().resolve():
            return None, None, None, "错误：不允许对资产根目录执行该操作。"
        if not src.is_dir():
            return None, None, None, f"错误：「{path}」不是目录。"
    elif not src.is_file():
        return None, None, None, f"错误：「{path}」不是文件。"
    dest_dir = _safe_resolve(target_dir or "", must_exist=False)
    if dest_dir is None:
        return None, None, None, f"错误：目标目录「{target_dir}」路径越界。"
    if not dest_dir.exists() or not dest_dir.is_dir():
        shown = target_dir or "（资产根目录）"
        return None, None, None, (
            f"错误：目标目录「{shown}」不存在，请先用 create_directory 创建后再操作。")
    root = _get_assets_root().resolve()
    return root, src, dest_dir, None


@tool
def copy_file(path: str, target_dir: str = "") -> str:
    """复制当前会话资产目录下的一个文件到指定目录（保留原文件，适用于任意类型文件，不止 .md）。
    path：被复制文件的**完整相对路径**（如 "docs/a.md"），不要只传文件名。
    target_dir：目标目录的相对路径（如 "backup" 或 "project/notes"），留空表示资产根目录；
      目标目录必须已经存在（不存在请先 create_directory）。
    命名规则与系统文件管理器一致：
      - 复制到该文件**所在的同一目录**：副本名在扩展名前加「 副本」
        （a.md → a 副本.md；再次复制 → a 副本 2.md）；
      - 复制到**其他目录**：保留原名；若目标目录已有同名文件，则自动改用
        「原名 副本.ext」，**绝不覆盖**已有文件。
    成功后返回新文件的完整相对路径。"""
    root, src, dest_dir, err = _copy_move_src_dest(path, target_dir, False)
    if err:
        return err
    src_rel = src.relative_to(root).as_posix()
    dest_rel = "" if dest_dir.resolve() == root else dest_dir.relative_to(root).as_posix()
    created, errors = copy_asset_paths(root, [src_rel], dest_rel)
    if not created:
        return f"复制失败：{'; '.join(errors) or '未知原因'}"
    _flag_file_ops({"tool": "copy_file", "path": src_rel, "target": created[0]})
    return f"已复制文件：{src_rel} → {created[0]}"


@tool
def copy_directory(path: str, target_dir: str = "") -> str:
    """递归复制当前会话资产目录下的一个文件夹（含其全部子目录与文件）到指定目录，原文件夹保留。
    path：被复制文件夹的**完整相对路径**（如 "docs"），不允许复制资产根目录。
    target_dir：目标目录相对路径，留空表示资产根目录；必须已经存在。
    命名规则：复制到同一父目录 → 文件夹名整体追加「 副本」（docs → docs 副本，
    重复 → docs 副本 2；名字中的点不拆扩展名，v1.2 → v1.2 副本）；
    复制到其他目录保留原名，同名时自动改用「原名 副本」，绝不覆盖。
    禁止把文件夹复制到它自身的子目录中。成功后返回新文件夹的完整相对路径。"""
    root, src, dest_dir, err = _copy_move_src_dest(path, target_dir, True)
    if err:
        return err
    src_rel = src.relative_to(root).as_posix()
    dest_rel = "" if dest_dir.resolve() == root else dest_dir.relative_to(root).as_posix()
    created, errors = copy_asset_paths(root, [src_rel], dest_rel)
    if not created:
        return f"复制失败：{'; '.join(errors) or '未知原因'}"
    _flag_file_ops({"tool": "copy_directory", "path": src_rel, "target": created[0]})
    return f"已复制文件夹：{src_rel} → {created[0]}"


@tool
def move_file(path: str, target_dir: str) -> str:
    """把当前会话资产目录下的一个文件移动到另一个目录（跨目录移动，原位置不再保留）。
    path：被移动文件的**完整相对路径**（如 "docs/a.md"），不要只传文件名。
    target_dir：目标目录相对路径（如 "archive"），留空表示资产根目录；必须已经存在。
    移动后文件名保持不变；若目标目录已存在同名文件则报错且**不覆盖**（需要保留两份
    请改用 copy_file）。目标目录不能与文件当前所在目录相同。
    若该文件有未保存内容或正在被编辑，状态会自动迁移到新路径，不会丢失。
    成功后返回文件的新完整相对路径。"""
    root, src, dest_dir, err = _copy_move_src_dest(path, target_dir, False)
    if err:
        return err
    src_rel = src.relative_to(root).as_posix()
    dest_rel = "" if dest_dir.resolve() == root else dest_dir.relative_to(root).as_posix()
    moved, errors = move_asset_paths(root, [src_rel], dest_rel)
    if not moved:
        return f"移动失败：{'; '.join(errors) or '未知原因'}"
    new_rel = moved[0]
    sid = _get_session_id()
    if sid:
        editor_state.rename(sid, src_rel, new_rel, root / new_rel)
    _flag_file_ops({"tool": "move_file", "path": src_rel, "target": new_rel})
    return f"已移动文件：{src_rel} → {new_rel}"


@tool
def move_directory(path: str, target_dir: str) -> str:
    """把当前会话资产目录下的一个文件夹（含全部内容）移动到另一个目录下，原位置不再保留。
    path：被移动文件夹的**完整相对路径**，不允许移动资产根目录。
    target_dir：目标目录相对路径，留空表示资产根目录；必须已经存在。
    移动后文件夹名不变；目标已存在同名文件夹时报错且不覆盖；不能移入自身或自身子目录。
    文件夹下若有正在编辑/未保存的文件，其编辑状态会随目录一起迁移，不会丢失。
    成功后返回文件夹的新完整相对路径。"""
    root, src, dest_dir, err = _copy_move_src_dest(path, target_dir, True)
    if err:
        return err
    src_rel = src.relative_to(root).as_posix()
    dest_rel = "" if dest_dir.resolve() == root else dest_dir.relative_to(root).as_posix()
    moved, errors = move_asset_paths(root, [src_rel], dest_rel)
    if not moved:
        return f"移动失败：{'; '.join(errors) or '未知原因'}"
    new_rel = moved[0]
    sid = _get_session_id()
    if sid:
        editor_state.rename_dir(sid, src_rel, new_rel, str(src), str(root / new_rel))
    _flag_file_ops({"tool": "move_directory", "path": src_rel, "target": new_rel})
    return f"已移动文件夹：{src_rel} → {new_rel}"


@tool
def list_directory(path: str = "") -> str:
    """列出当前会话资产目录下指定子目录的内容。path 为目录相对路径，留空表示列出根目录。
    返回文件和子目录列表（含类型标识）。用于查看已有文件结构、确认操作结果。"""
    if _get_assets_root() is None:
        return "错误：未指定当前会话资产目录，无法操作。"
    target = _safe_resolve(path)
    if target is None:
        return f"错误：路径「{path}」不合法或越出资产目录范围。"
    if not target.exists():
        return f"错误：目录「{path or '根目录'}」不存在。"
    if not target.is_dir():
        return f"错误：「{path}」不是目录。"
    try:
        entries = sorted(target.iterdir(), key=lambda e: (not e.is_dir(), e.name.lower()))
        if not entries:
            return f"目录「{path or '根目录'}」为空。"
        lines = []
        for e in entries:
            tag = "[目录]" if e.is_dir() else "[文件]"
            lines.append(f"{tag} {e.name}")
        return f"目录「{path or '根目录'}」内容：\n" + "\n".join(lines)
    except Exception as e:
        return f"列目录失败：{type(e).__name__}: {e}"


def _human_size(n: int) -> str:
    """把字节数格式化为便于阅读的大小文本。"""
    if n >= 1048576:
        return f"{n / 1048576:.1f} MB"
    if n >= 1024:
        return f"{max(1, n // 1024)} KB"
    return f"{n} 字节"


@tool
def list_session_files(path: str = "") -> str:
    """列出当前会话临时目录（SessionFiles/<会话>）下指定子目录的内容。
    path 为相对会话临时目录的路径，留空表示根目录。返回文件与子目录的相对路径
    （文件附大小），用于查看本会话已生成/搜索到的图片、视频、音频与外部附件，
    这些相对路径可直接作为 edit_image / clip_video / describe_image 等工具的参考素材。
    只读操作，不修改任何文件；资产目录请改用 list_directory。"""
    root, err = asset_paths.session_temp_root(_get_session_id())
    if err:
        return err
    parts, err = asset_paths.normalize_rel(path)
    if err:
        return err
    target = root.joinpath(*parts) if parts else root
    try:
        target.resolve().relative_to(root.resolve())
    except (ValueError, OSError):
        return "错误：路径不合法或越界。"
    if not target.exists():
        return f"错误：会话临时目录「{path or '根目录'}」不存在。"
    if not target.is_dir():
        return f"错误：「{path}」不是目录。"
    try:
        entries = sorted(target.iterdir(), key=lambda e: (not e.is_dir(), e.name.lower()))
    except Exception as e:
        return f"列目录失败：{type(e).__name__}: {e}"
    if not entries:
        return f"会话临时目录「{path or '根目录'}」为空。"
    lines = []
    for e in entries:
        rel = e.relative_to(root).as_posix()
        if e.is_dir():
            lines.append(f"[目录] {rel}")
        else:
            try:
                size = e.stat().st_size
            except OSError:
                size = 0
            lines.append(f"[文件] {rel}（{_human_size(size)}）")
    return (f"会话临时目录「{path or '根目录'}」内容：\n" + "\n".join(lines)
            + "\n（以上相对路径可直接作为参考素材传给图片/视频工具。）")


@tool
def delete_session_file(path: str) -> str:
    """删除当前会话临时目录（SessionFiles/<会话>）中的单个文件。
    path 为相对会话临时目录的路径（如 "images/一只猫-20261123-114302.png"）。
    只删临时文件，不影响资产目录；目录、越界路径与不存在的文件均返回错误。
    注意：不要删除仍被回答内容或文档引用的临时文件，也不要在用户未明确要求时
    删除用户上传的附件（否则聊天中的图片/视频会失效）。"""
    root, err = asset_paths.session_temp_root(_get_session_id())
    if err:
        return err
    parts, err = asset_paths.normalize_rel(path)
    if err:
        return err
    if not parts:
        return "错误：请提供要删除的临时文件相对路径。"
    rel = "/".join(parts)
    target = root.joinpath(*parts)
    try:
        target.resolve().relative_to(root.resolve())
    except (ValueError, OSError):
        return "错误：路径不合法或越界。"
    if not target.exists():
        return f"错误：临时文件不存在：{rel}"
    if target.is_dir():
        return f"错误：「{rel}」是目录，本工具只删除临时文件。"
    try:
        size = target.stat().st_size
        target.unlink()
    except Exception as e:
        return f"删除临时文件失败：{type(e).__name__}: {e}"
    return f"已删除临时文件：{rel}（{_human_size(size)}）"


def _to_int(value, default: int) -> int:
    """把可能的字符串/None 分页参数安全转为 int，失败回退 default。"""
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _paginated_read(body: str, offset, limit, legacy_short: bool = False) -> str:
    """按字符区间分页截取正文并附加分页元信息（三个读取工具共用）。

    返回：本次区间正文 + 末尾元信息（总字符数、本次区间 [off, end)、是否读完、
    下一步 offset 建议）。legacy_short=True 时，从头一次读得完的短正文原样返回，
    以保持 read_file 的默认行为与旧版一致（短文件不带元信息）。
    """
    total = len(body)
    off = _to_int(offset, 0)
    lim = _to_int(limit, 8000)
    if lim <= 0:
        lim = 8000
    if off < 0:
        off = 0
    if off > total:
        off = total
    if legacy_short and off == 0 and total <= lim:
        return body
    chunk = body[off:off + lim]
    end = off + len(chunk)
    if end >= total:
        tail = f"\n\n（共 {total} 字符，本次读取区间 [{off}, {end})，已读完。）"
    else:
        tail = (f"\n\n（共 {total} 字符，本次读取区间 [{off}, {end})，已截断，尚未读完；"
                f"剩余可用 offset={end} 继续读取。）")
    return chunk + tail


@tool
def read_file(path: str, offset: int = 0, limit: int = 8000) -> str:
    """读取当前会话**资产目录**下指定文件的内容（支持 offset/limit 分段）。
    path：文件的**完整相对路径**（如 "docs/notes.md"），必须来自
      get_current_asset_file 返回的 path 字段，不要只传文件名。
    offset：起始字符位置（默认 0，从头读）；limit：本次最多读取的字符数（默认 8000）。
    用于查看已有文件的内容，以便基于其内容回答问题、修改文件或创建新文件。
    若该文件存在已编辑但未保存的内容，优先返回内存中的最新内容（与用户编辑框一致），
    保证修改基于编辑缓存而不是磁盘旧版。
    若返回末尾提示「尚未读完 / 剩余可用 offset=xxx」，请用该 offset 继续分段读取直到读全。"""
    if _get_assets_root() is None:
        return "错误：未指定当前会话资产目录，无法操作。"
    target = _safe_resolve(path, must_exist=True)
    if target is None:
        return f"错误：文件「{path}」不存在或路径越界。"
    if not target.is_file():
        return f"错误：「{path}」不是文件。"
    try:
        root = _get_assets_root().resolve()
        rel = target.relative_to(root).as_posix()
        sid = _get_session_id()
        dirty = editor_state.get_dirty(sid, rel) if sid else None
        content = dirty if dirty is not None else target.read_text(encoding="utf-8")
        return _paginated_read(content, offset, limit, legacy_short=True)
    except Exception as e:
        return f"读取文件失败：{type(e).__name__}: {e}"


def _load_ext_text(name: str, key=None):
    """定位并读取本会话外部拖入附件的完整正文（不截断）。

    返回 `(text, used_key, ambiguous, err)`：`text` 为 None 时 `err` 说明原因。
    定位逻辑（key 精确 → name 兜底取最新）与 read_ext_file / count_ext_file_chars 共用，
    避免两处重复实现。
    """
    sid = _get_session_id()
    if not sid:
        return None, "", False, "错误：当前问答没有会话上下文，无法读取外部附件。"
    # 延迟导入：webui 包的 __init__ 会引入 handler 链路（api_ask → react_agent），
    # 若在本模块顶层导入会与 react_agent 导入本模块形成循环，故改为调用期导入。
    from sources.webui import uploads
    text, used_key, ambiguous = None, "", False
    if isinstance(key, str) and key:
        text = uploads.load_session_ext_file(sid, key)
        if text is not None:
            used_key = key
    if text is None:
        # key 非法/缺失或未命中：按 name 兜底（同名多份取最新）
        text, used_key, ambiguous = uploads.load_session_ext_by_name(sid, name)
    if text is None:
        return None, "", False, f"错误：本会话中找不到外部附件「{name}」（key 或文件名均未匹配）。"
    return text, used_key, ambiguous, ""


def _load_kb_text(name: str):
    """定位并读取知识库附件（Raw 原始文档的派生正文）的完整文本（不截断）。

    返回 `(body, err)`：`body` 为 None 时 `err` 说明原因。
    定位逻辑（白名单校验 + 派生 source md 拼接）与 read_kb_file / count_kb_file_chars 共用。
    """
    try:
        doc_deleter._validate_raw_name(name)
    except Exception:
        return None, f"错误：文件名「{name}」非法。"
    existing = {p.name for p in doc_rebuilder.RAW_DIR.glob("*") if p.is_file()}
    if name not in existing:
        return None, f"错误：「{name}」不在知识库 Raw 目录的白名单中。"
    pages = doc_deleter._derive_source_files(name, doc_rebuilder.SOURCE_DIR)
    texts = []
    for p in pages:
        try:
            texts.append(p.read_text(encoding="utf-8", errors="replace"))
        except Exception:
            pass
    body = context_builder.strip_links("\n".join(texts)).strip() if texts else ""
    if not body:
        return None, f"提示：知识库附件「{name}」暂无可读取的派生正文（可能尚未完成解析转换）。"
    return body, ""


@tool
def read_ext_file(name: str, key: str = None, offset: int = 0, limit: int = 8000) -> str:
    """读取**当前会话外部拖入附件**的完整正文（支持 offset/limit 分段，作用域仅限本会话）。
    与 read_file（资产文件）不同：外部临时附件不在资产目录内，只能用本工具读取。
    name：附件原名（如 "报告.pdf"）；key：落盘定位名（可选，来自上下文标注的短码），
      缺省或非法时按 name 兜底取最新一份。
    offset/limit 语义同 read_file（起始字符 / 本次字符数，默认 0 / 8000）。
    同名多份时取最新一份并在返回中标注。"""
    text, used_key, ambiguous, err = _load_ext_text(name, key)
    if err:
        return err
    note = ""
    if ambiguous:
        note = f"（本会话存在多份同名附件，已取最新一份 key={used_key}。）"
    body = _paginated_read(text, offset, limit)
    return f"--- 外部附件：{name}{note} ---\n{body}"


@tool
def read_ext_lines(name: str, key: str = None, start: int = 1, end: int = 0) -> str:
    """按**行号**读取当前会话外部拖入附件的正文（1-based，含首含尾）。
    与 read_lines（资产文件）对应，适合用「第几行」定位较长的外部附件；
    与 read_ext_file 不同，本工具按行号而非字符偏移分页。
    name：附件原名（如 "报告.pdf"）；key：落盘定位名（可选，来自上下文标注的短码），
      缺省或非法时按 name 兜底取最新一份；同名多份时取最新一份并在返回中标注。
    start：起始行号（默认 1）；end：结束行号（默认 0 表示读到末尾）。
    返回每行形如「行号| 正文」，末尾附总行数与本次区间，便于继续分页读取。"""
    text, used_key, ambiguous, err = _load_ext_text(name, key)
    if err:
        return err
    note = ""
    if ambiguous:
        note = f"（本会话存在多份同名附件，已取最新一份 key={used_key}。）"
    lines, _nl = _text_lines(text)
    body, ferr = _format_line_range(lines, start, end, f"附件为空：{name}")
    if ferr:
        return ferr
    return f"--- 外部附件：{name}{note} ---\n{body}"


@tool
def read_kb_file(name: str, offset: int = 0, limit: int = 8000) -> str:
    """读取**知识库附件**（Raw 原始文档的派生正文）的完整内容（支持 offset/limit 分段）。
    与 read_file（资产文件）、read_ext_file（外部拖入）不同：知识库附件位于 Raw 目录。
    name：Raw 目录中的文件基名（如 "报告.docx"），须为白名单内真实存在的文件。
    offset/limit 语义同 read_file（起始字符 / 本次字符数，默认 0 / 8000）。
    读取的是由原始文档解析转换而来的派生 md；无派生文本时返回明确提示。"""
    body, err = _load_kb_text(name)
    if err:
        return err
    return f"--- 知识库附件：{name} ---\n" + _paginated_read(body, offset, limit)


@tool
def count_file_chars(path: str) -> str:
    """统计**当前会话资产目录**下某个文件的**总字符数（字数）**。
    path：文件的**完整相对路径**（如 "docs/notes.md"），须来自 list_directory /
      get_current_asset_file 返回的 path，不要只传文件名。
    当用户询问某个资产文件「有多少字 / 共多少字符」时使用；本工具只统计、不返回正文，
      也不分段——需要正文请改用 read_file。"""
    if _get_assets_root() is None:
        return "错误：未指定当前会话资产目录，无法操作。"
    target = _safe_resolve(path, must_exist=True)
    if target is None:
        return f"错误：文件「{path}」不存在或路径越界。"
    if not target.is_file():
        return f"错误：「{path}」不是文件。"
    try:
        text = target.read_text(encoding="utf-8")
    except Exception as e:
        return f"统计文件字符数失败：{type(e).__name__}: {e}"
    return f"资产文件「{path}」共 {len(text)} 字符。"


@tool
def count_ext_file_chars(name: str, key: str = None) -> str:
    """统计**当前会话外部拖入附件**的**总字符数（字数）**（作用域仅限本会话）。
    与 count_file_chars（资产文件）、count_kb_file_chars（知识库）不同：外部临时附件不在
      资产目录内，只能用本工具统计。
    name：附件原名（如 "报告.pdf"）；key：落盘定位名（可选，来自上下文标注的短码），
      缺省或非法时按 name 兜底取最新一份；同名多份时取最新一份并在返回中标注。
    当用户询问某个外部附件「有多少字 / 共多少字符」时使用；本工具只统计、不返回正文，
      需要正文请改用 read_ext_file。"""
    text, used_key, ambiguous, err = _load_ext_text(name, key)
    if err:
        return err
    note = "（本会话存在多份同名附件，已取最新一份。）" if ambiguous else ""
    return f"外部附件「{name}」共 {len(text)} 字符。{note}"


@tool
def count_kb_file_chars(name: str) -> str:
    """统计**知识库附件**（Raw 原始文档的派生正文）的**总字符数（字数）**。
    与 count_file_chars（资产文件）、count_ext_file_chars（外部拖入）不同：知识库附件
      位于 Raw 目录。
    name：Raw 目录中的文件基名（如 "报告.docx"），须为白名单内真实存在的文件。
    统计的是由原始文档解析转换而来的派生 md；无派生文本时返回明确提示。
    当用户询问某个知识库文件「有多少字 / 共多少字符」时使用；本工具只统计、不返回正文，
      需要正文请改用 read_kb_file。"""
    body, err = _load_kb_text(name)
    if err:
        return err
    return f"知识库附件「{name}」共 {len(body)} 字符。"


@tool
def get_current_asset_file() -> str:
    """获取当前会话中已打开的资产文件（编辑面板或主面板）的信息。
    当用户提到「当前文件」「这个文件」「正在编辑的文件」等、你需要确认指的是哪个
    资产文件时调用。返回 JSON 字符串，字段说明：
      - path：文件的完整相对路径（如 "docs/持久层详细设计.md"），
        **调用 rename_file / delete_file / write_file_content / read_file 时必须传入此 path**，
        不要使用 filename 字段（filename 仅是不含目录的文件名，传入会导致找不到文件）。
      - filename：仅文件名（不含目录），仅供展示。
      - editing：是否处于编辑状态（true=编辑中，false=浏览/预览）。
      - dirty：是否有未保存内容。
    当前会话没有打开任何资产文件时 filename 为 null。"""
    sid = _get_session_id()
    if not sid:
        return json.dumps({"filename": None, "reason": "当前问答没有会话上下文"},
                          ensure_ascii=False)
    cur = editor_state.get_current(sid)
    if not cur:
        return json.dumps({"filename": None}, ensure_ascii=False)
    return json.dumps({
        "filename": cur["filename"],
        "path": cur["path"],
        "editing": cur["editing"],
        "dirty": cur["dirty"],
    }, ensure_ascii=False)


@tool
def list_unsaved_files() -> str:
    """列出当前会话下所有「已编辑但未保存（未存档）」的资产文件相对路径。
    当用户要求「保存所有文件」「保存全部未保存文件」「把改过的都存档」等、
    你需要先确认有哪些文件处于未保存状态时调用；随后对返回的每个路径依次调用
    `save_asset_file(path)` 存档。返回 JSON 字符串，字段说明：
      - files：未保存文件的完整相对路径列表（如 ["docs/a.md", "笔记/b.md"]）
      - count：未保存文件数量
    当前会话没有未保存文件时 files 为空列表、count 为 0。"""
    sid = _get_session_id()
    if not sid:
        return json.dumps({"files": [], "count": 0, "reason": "当前问答没有会话上下文"},
                          ensure_ascii=False)
    paths = editor_state.dirty_paths(sid)
    return json.dumps({"files": paths, "count": len(paths)}, ensure_ascii=False)


@tool
def save_asset_file(path: str) -> str:
    """将**指定资产文件**的未保存内容写入磁盘（存档）。
    存储时由系统判断该文件是否存在「已编辑但未保存」的内存内容：
      - 存在：将内存内容写入磁盘，并清除该文件的未保存标记；
      - 不存在：什么都不做（视为已是最新）。
    因此本工具可存档**任意**文件，不限于当前打开的文件。
    用法：
      - 用户要求「保存/存档当前编辑内容」：优先调用 `save_current_edit_file`（无需路径）。
      - 用户要求存档某个指定路径的文件：直接传入本工具。
      - 用户要求「保存所有文件」：先用 `list_unsaved_files` 取出全部未保存路径，
        再对每个路径依次调用本工具（不要与 `list_unsaved_files` 放在同一批并发发出）。
    参数 path 为完整相对路径（如 "docs/a.md"）。
    返回 JSON 字符串：success / path / saved（saved=false 表示该文件无未保存内容、未发生写盘）。"""
    sid = _get_session_id()
    if not sid:
        return "错误：当前问答没有会话上下文，无法存档。"
    res = _save_asset_to_disk(sid, path)
    if not res.get("ok"):
        return f"存档失败：{res.get('error', '未知错误')}"
    if res.get("saved"):
        _flag_file_ops({"tool": "save_asset_file", "path": res.get("path", "")})
    return json.dumps({"success": True, "path": res.get("path"),
                       "saved": bool(res.get("saved")),
                       "migrated_images": res.get("migrated_images", 0)}, ensure_ascii=False)


def _save_asset_to_disk(sid, path):
    """把指定路径的未保存内容写盘（供 save_asset_file / save_current_edit_file 共用）。

    Markdown 落盘前迁移编辑态内存中引用的 SessionFiles 临时图片到资产目录。
    若内容由 LLM 写入（_write_asset_file 已迁移），此处为幂等的二次校验；
    若内容来自前端编辑器（用户粘贴了含临时图片引用的文本），此处完成迁移。
    JSON/LRC 不做 Markdown 图片处理，直接保存 dirty 缓存原文。
    """
    dirty = editor_state.get_dirty(sid, path)
    assets_root = _get_assets_root()
    migrated_n = 0
    if (dirty is not None and assets_root is not None
            and Path(path).suffix.lower() == ".md"):
        migrated_content, migrated_list = _migrate_session_images_in_md(dirty, assets_root, sid, path)
        migrated_n = len(migrated_list or [])
        migrated_content = _localize_md_image_refs(migrated_content, assets_root, path)
        res = editor_state.save(sid, path, content=migrated_content)
    else:
        # JSON/LRC 与其他非 Markdown 文本直接保存缓存原文，不执行 Markdown 图片处理。
        res = editor_state.save(sid, path)
    if isinstance(res, dict):
        # 暴露本次落盘自动转存的图片数量，供真实性校验识别「图片保存」已发生
        res["migrated_images"] = migrated_n
    return res


@tool
def save_current_edit_file() -> str:
    """将当前会话**正在打开/编辑的资产文件**的未保存内容写入磁盘（存档）。
    当用户要求「保存当前编辑内容」「保存这个文件」「存档」「保存当前文件」时
    直接调用本工具，无需先调用 `get_current_asset_file` 取路径。
    保存后该文件与所在会话的未保存标记（红色星号）自动清除。
    返回 JSON 字符串：success / filename / path / saved
    （saved=false 表示该文件没有未保存内容、未发生写盘）；
    当前会话没有打开任何资产文件时返回 success=false 与 error 说明。"""
    sid = _get_session_id()
    if not sid:
        return "错误：当前问答没有会话上下文，无法存档。"
    cur = editor_state.get_current(sid)
    if not cur:
        return json.dumps({"success": False, "error": "当前会话没有打开任何资产文件"},
                          ensure_ascii=False)
    res = _save_asset_to_disk(sid, cur["path"])
    if not res.get("ok"):
        return f"存档失败：{res.get('error', '未知错误')}"
    if res.get("saved"):
        _flag_file_ops({"tool": "save_current_edit_file", "path": res.get("path", "")})
    return json.dumps({"success": True, "filename": cur["filename"],
                       "path": res.get("path"),
                       "saved": bool(res.get("saved")),
                       "migrated_images": res.get("migrated_images", 0)}, ensure_ascii=False)


# 提供给 agent 注册的文件操作工具集合（与文件操作相关的全部 @tool）
FILEOPS_TOOLS = [
    file_ops_guide,
    create_directory, delete_directory, rename_directory,
    create_file, delete_file, write_file_content, append_file_content, rename_file,
    replace_text, insert_after, insert_before,
    replace_lines, patch_file,
    copy_file, copy_directory, move_file, move_directory,
    list_directory, list_session_files, delete_session_file,
    read_file, read_lines, read_ext_file, read_ext_lines, read_kb_file,
    count_file_chars, count_ext_file_chars, count_kb_file_chars,
    get_current_asset_file, list_unsaved_files, save_asset_file,
    save_current_edit_file,
]
