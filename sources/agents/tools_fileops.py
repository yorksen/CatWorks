#!/usr/bin/env python
"""tools_fileops.py — agent 的文件资产管理与协同编辑工具

职责单一：定义 LLM 可调用的会话资产文件操作工具（16 个）与操作指南工具，
操作范围锁死在当前会话的资产目录内：
  - 目录：create_directory / delete_directory / rename_directory
  - 文件：create_file / delete_file / write_file_content / rename_file
  - 复制/移动：copy_file / copy_directory / move_file / move_directory
  - 查看：list_directory / read_file
  - 协同编辑：get_current_asset_file / list_unsaved_files / save_asset_file
  - 指南：file_ops_guide（改动文件系统前必须先调用）

会话资产根目录与会话 ID 由 agent_context 的 contextvars 注入（按请求隔离），
编辑器状态读写统一交给 editor_state（RLock 保护），供前端 HTTP 轮询接口同步读取。
"""

import json
import shutil
from pathlib import Path

from langchain_core.tools import tool

from sources.core import editor_state
from sources.core import prompt_enhancers
from sources.webui.assets import copy_asset_paths, move_asset_paths
from sources.agents.agent_context import (
    _flag_file_ops,
    _get_assets_root,
    _get_session_id,
)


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
    rel = (rel or "").strip().strip('/')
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


def _ensure_md(path: Path) -> Path:
    """确保文件名以 .md 结尾。"""
    if path.suffix.lower() != '.md':
        path = path.with_suffix('.md')
    return path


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


@tool
def delete_directory(path: str) -> str:
    """删除当前会话资产目录下的子目录（含其全部内容）。path 为相对路径。
    不允许删除根目录本身。请谨慎使用：删除不可恢复。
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
        shutil.rmtree(target)
    except Exception as e:
        return f"删除目录失败：{type(e).__name__}: {e}"
    _flag_file_ops({"tool": "delete_directory", "path": path})
    # 该目录下若有打开（浏览或编辑）的文件：通知前端关闭面板，并清除其未保存内容缓存
    sid = _get_session_id()
    if sid:
        editor_state.on_deleted(sid, path, True)
    return f"已删除目录：{path}"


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
    """在当前会话的资产目录下创建新 Markdown 文件并写入内容。path 为相对路径（如 "notes.md" 或 "docs/plan.md"）。
    文件扩展名始终为 .md（自动补全）。content 为 Markdown 格式的内容。
    若文件已存在则覆盖写入。父目录不存在时自动创建。"""
    if _get_assets_root() is None:
        return "错误：未指定当前会话资产目录，无法操作。"
    target = _safe_resolve(path)
    if target is None:
        return f"错误：路径「{path}」不合法或越出资产目录范围。"
    target = _ensure_md(target)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content or "", encoding="utf-8")
        rel = target.relative_to(_get_assets_root().resolve())
        _flag_file_ops({"tool": "create_file", "path": str(rel)})
        return f"已创建文件：{rel}"
    except Exception as e:
        return f"创建文件失败：{type(e).__name__}: {e}"


@tool
def delete_file(path: str) -> str:
    """删除当前会话资产目录下的文件。
    path：文件的**完整相对路径**（如 "docs/notes.md"），必须来自
      get_current_asset_file 返回的 path 字段，不要只传文件名。仅删除文件，不删除目录。
    若该文件正在被用户查看或编辑，删除后其查看/编辑面板会自动关闭，未保存内容一并清除。"""
    if _get_assets_root() is None:
        return "错误：未指定当前会话资产目录，无法操作。"
    target = _safe_resolve(path, must_exist=True)
    if target is None:
        return f"错误：文件「{path}」不存在或路径越界。"
    if not target.is_file():
        return f"错误：「{path}」不是文件。"
    try:
        target.unlink()
    except Exception as e:
        return f"删除文件失败：{type(e).__name__}: {e}"
    _flag_file_ops({"tool": "delete_file", "path": path})
    # 该文件若处于打开（浏览或编辑）状态：通知前端关闭面板，并清除未保存内容缓存
    sid = _get_session_id()
    if sid:
        rel = target.relative_to(_get_assets_root().resolve()).as_posix()
        editor_state.on_deleted(sid, rel, False)
    return f"已删除文件：{path}"


@tool
def write_file_content(path: str, content: str) -> str:
    """向当前会话资产目录下的文件写入内容（覆盖原有内容）。
    path：文件的**完整相对路径**（如 "docs/notes.md"）。若覆盖已打开的文件，
      必须使用 get_current_asset_file 返回的 path 字段，不要只传文件名。
      文件扩展名始终为 .md（自动补全）。content 为 Markdown 格式。
    文件不存在时自动创建；父目录不存在时自动创建。
    写入位置由系统自动判断：若目标正是当前打开的**编辑态**文件，则只更新内存
    （标记未保存，等待 save_asset_file 或用户点「完成」才落盘）；否则直接写入磁盘。
    你无需关心最终写入内存还是磁盘。"""
    if _get_assets_root() is None:
        return "错误：未指定当前会话资产目录，无法操作。"
    target = _safe_resolve(path)
    if target is None:
        return f"错误：路径「{path}」不合法或越出资产目录范围。"
    target = _ensure_md(target)
    # 若精确路径不存在，但资产树中已有同名文件（LLM 可能只传了文件名），
    # 则覆盖那个已有文件，避免在根目录误建同名文件。
    if not target.exists():
        root = _get_assets_root().resolve()
        matches = [p for p in root.rglob(target.name) if p.is_file()]
        if len(matches) == 1:
            target = matches[0]
    try:
        root = _get_assets_root().resolve()
        rel = target.relative_to(root).as_posix()
        # 若目标恰好是当前处于**编辑态**的文件：只写内存（dirty + pending），
        # 不写磁盘——编辑态下内存内容优先，由用户点"完成"或 save_asset_file 落盘。
        sid = _get_session_id()
        cur = editor_state.get_current(sid) if sid else None
        if cur and cur.get("path") == rel and cur.get("editing"):
            editor_state.mark_dirty(sid, rel, content, target)
            editor_state.set_pending(sid, rel, content)
            _flag_file_ops({"tool": "write_file_content", "path": rel})
            return f"已更新当前编辑中的文件：{rel}（{len(content)} 字符，未保存）"
        # 非当前编辑文件或非编辑态：直接写入磁盘
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        # 若写入的是当前打开但非编辑态的文件，也设 pending 让 UI 刷新（非编辑态无未保存标记）
        if cur and cur.get("path") == rel and not cur.get("editing"):
            editor_state.set_pending(sid, rel, content)
        _flag_file_ops({"tool": "write_file_content", "path": rel})
        return f"已写入文件：{rel}（{len(content)} 字符）"
    except Exception as e:
        return f"写入文件失败：{type(e).__name__}: {e}"


@tool
def rename_file(path: str, new_name: str) -> str:
    """重命名当前会话资产目录下的文件。
    path：文件的**完整相对路径**（如 "docs/持久层详细设计.md"），必须来自
      get_current_asset_file 返回的 path 字段，不要只传文件名。
    new_name：新文件名（仅名称，不含路径），不以 .md 结尾会自动补全。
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
    if new_name_path.suffix.lower() != '.md':
        new_name = new_name_path.with_suffix('.md').name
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


@tool
def read_file(path: str) -> str:
    """读取当前会话资产目录下指定文件的内容。
    path：文件的**完整相对路径**（如 "docs/notes.md"），必须来自
      get_current_asset_file 返回的 path 字段，不要只传文件名。
    用于查看已有文件的内容，以便基于其内容回答问题、修改文件或创建新文件。"""
    if _get_assets_root() is None:
        return "错误：未指定当前会话资产目录，无法操作。"
    target = _safe_resolve(path, must_exist=True)
    if target is None:
        return f"错误：文件「{path}」不存在或路径越界。"
    if not target.is_file():
        return f"错误：「{path}」不是文件。"
    try:
        content = target.read_text(encoding="utf-8")
        max_chars = 8000
        if len(content) > max_chars:
            return content[:max_chars] + f"\n\n（文件内容超过 {max_chars} 字符，已截断显示前 {max_chars} 字符。如需完整内容请分段读取或直接基于已有内容操作。）"
        return content
    except Exception as e:
        return f"读取文件失败：{type(e).__name__}: {e}"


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
      - 用户要求「保存/存档当前文件」：先调用 `get_current_asset_file` 取 **path**，再传入本工具。
      - 用户要求「保存所有文件」：先用 `list_unsaved_files` 取出全部未保存路径，
        再对每个路径依次调用本工具（不要与 `list_unsaved_files` 放在同一批并发发出）。
    参数 path 为完整相对路径（如 "docs/a.md"）。
    返回 JSON 字符串：success / path / saved（saved=false 表示该文件无未保存内容、未发生写盘）。"""
    sid = _get_session_id()
    if not sid:
        return "错误：当前问答没有会话上下文，无法存档。"
    res = editor_state.save(sid, path)
    if not res.get("ok"):
        return f"存档失败：{res.get('error', '未知错误')}"
    if res.get("saved"):
        _flag_file_ops({"tool": "save_asset_file", "path": res.get("path", "")})
    return json.dumps({"success": True, "path": res.get("path"),
                       "saved": bool(res.get("saved"))}, ensure_ascii=False)


# 提供给 agent 注册的文件操作工具集合（与文件操作相关的全部 @tool）
FILEOPS_TOOLS = [
    file_ops_guide,
    create_directory, delete_directory, rename_directory,
    create_file, delete_file, write_file_content, rename_file,
    copy_file, copy_directory, move_file, move_directory,
    list_directory, read_file,
    get_current_asset_file, list_unsaved_files, save_asset_file,
]
