#!/usr/bin/env python
"""resolve.py — 媒体引用解析（会话临时 key / 资产相对路径 → 本地文件）

职责单一：把 LLM 传入的音频/视频引用按统一规则解析为本地文件，
供媒体工具与视频生成工具共用；解析顺序与参考图一致：
资产根优先 → 会话临时目录 → 参考素材注册表。
"""

from pathlib import Path

from sources.agents.agent_context import (
    _get_assets_root,
    _get_reference_images,
    _get_session_id,
)
from sources.core import asset_paths

AUDIO_SUFFIXES = (".wav", ".mp3", ".m4a", ".aac")
VIDEO_SUFFIXES = (".mp4", ".m4v")


def is_under(path, root):
    """判断 path 是否位于 root 之下。"""
    try:
        Path(path).resolve().relative_to(Path(root).resolve())
        return True
    except (ValueError, OSError):
        return False


def resolve_media_source(ref, suffixes, label):
    """把媒体引用解析为本地文件。

    返回 (dict{path, storage, ref, root}, 错误文案)。storage 为 "asset" 或 "temp"。
    """
    token = str(ref or "").strip().strip("/")
    if not token:
        return None, f"错误：{label}引用为空。"
    parts, err = asset_paths.normalize_rel(token)
    if err or not parts:
        return None, f"错误：{label}路径不合法或越界（{ref}）。"
    suffix = Path(parts[-1]).suffix.lower()
    if suffix not in suffixes:
        allowed = " / ".join(s.lstrip(".") for s in suffixes)
        return None, f"错误：仅支持 {allowed} 格式（{ref}）。"
    asset_root = _get_assets_root()
    if asset_root is not None:
        try:
            root = Path(asset_root).resolve()
            p = root.joinpath(*parts).resolve()
            p.relative_to(root)
            if p.is_file():
                return {"path": p, "storage": "asset", "ref": token, "root": root}, None
        except (ValueError, OSError):
            pass
    temp_root, temp_err = asset_paths.session_temp_root(_get_session_id())
    if temp_err is None:
        try:
            p = temp_root.joinpath(*parts).resolve()
            p.relative_to(temp_root.resolve())
            if p.is_file():
                return {"path": p, "storage": "temp", "ref": token,
                        "root": temp_root}, None
        except (ValueError, OSError):
            pass
    registry = _get_reference_images() or {}
    for bucket in ("assets", "keys", "names"):
        p = (registry.get(bucket) or {}).get(token)
        if p and Path(p).is_file() and Path(p).suffix.lower() in suffixes:
            fp = Path(p).resolve()
            storage = "temp" if temp_err is None and is_under(fp, temp_root) else "asset"
            if storage == "temp":
                root = temp_root
            elif asset_root is not None:
                root = Path(asset_root).resolve()
            else:
                root = fp.parent
            rel = asset_paths.rel_posix(root, fp) if root else fp.name
            return {"path": fp, "storage": storage, "ref": rel, "root": root}, None
    return None, f"错误：找不到{label}「{ref}」。请确认文件在会话临时目录或资产目录中。"
