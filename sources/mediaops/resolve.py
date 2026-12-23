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
"""resolve.py — 媒体引用解析（会话临时 key / 资产相对路径 → 本地文件）

职责单一：把 LLM 传入的音频/视频引用按统一规则解析为本地文件，
供媒体工具与视频生成工具共用；解析顺序与参考图一致：
资产根优先 → 会话临时目录 → 参考素材注册表。
"""

import re
from pathlib import Path

from sources.agents.agent_context import (
    _get_assets_root,
    _get_reference_images,
    _get_session_id,
)
from sources.core import asset_paths

AUDIO_SUFFIXES = (".wav", ".mp3", ".m4a", ".aac")
VIDEO_SUFFIXES = (".mp4", ".m4v")

# 聊天上传的媒体落盘为「<净化 stem>.<内容哈希8位><后缀>」；LLM 通常只知道附件显示名，
# 故按「同名」或「同 stem + 同后缀 + 8 位哈希」兜底匹配（与 webui.uploads 命名规则一致）。
_HASHED_NAME_RE = re.compile(r"^(?P<stem>.+)\.[0-9a-f]{8}(?P<ext>\.[^.]+)$", re.IGNORECASE)
_BAD_STEM_CHARS = re.compile(r'[\\/:*?"<>|\x00-\x1f\s]')


def _sanitize_stem(name):
    """与 webui.uploads._session_ext_stem 保持同一净化规则。"""
    return (_BAD_STEM_CHARS.sub("_", Path(name).stem).replace("..", "_").strip("._ ")
            or "file")


def _find_by_name(root, token, suffixes):
    """在 root 下按同名或「同 stem + 哈希后缀」查找媒体文件候选。"""
    name = Path(token).name
    ext = Path(name).suffix.lower()
    stem = _sanitize_stem(name)
    found = []
    try:
        for p in Path(root).rglob("*"):
            try:
                if not p.is_file() or p.suffix.lower() not in suffixes:
                    continue
            except OSError:
                continue
            if p.name == name:
                found.append(p)
                continue
            m = _HASHED_NAME_RE.match(p.name)
            if m and m.group("ext").lower() == ext and m.group("stem") == stem:
                found.append(p)
    except OSError:
        return []
    return found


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
    raw = str(ref or "").strip()
    if not raw:
        return None, f"错误：{label}引用为空。"
    # 必须在去掉首尾斜杠前校验，否则 /absolute/path 会被误当成会话相对路径。
    if re.match(r"(?i)^(?:https?|oss|data|file):", raw):
        return None, f"错误：仅支持当前会话临时 / 资产中的本地{label}文件，不接受 URL 或 OSS 地址。"
    parts, err = asset_paths.normalize_rel(raw)
    if err or not parts:
        return None, f"错误：{label}路径不合法或越界（{ref}）。"
    token = "/".join(parts)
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
    # 兜底一：只给了附件显示名 / 文件名（如「合并-….mp4」「03 芝华华.mp3」），
    # 实际文件在资产子目录或会话临时子目录（videos/…）里——按文件名唯一匹配。
    for root, storage in ((Path(asset_root).resolve() if asset_root is not None else None, "asset"),
                          (temp_root if temp_err is None else None, "temp")):
        if root is None:
            continue
        found = _find_by_name(root, token, suffixes)
        if not found:
            continue
        if len(found) > 1:
            shown = "、".join(asset_paths.rel_posix(root, p) for p in found[:3])
            return None, (f"错误：{label}「{ref}」匹配到多个文件（{shown}…），"
                          "请传入完整相对路径以明确指向。")
        fp = found[0].resolve()
        return {"path": fp, "storage": storage,
                "ref": asset_paths.rel_posix(root, fp), "root": root}, None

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
    return None, (f"错误：找不到{label}「{ref}」。聊天上传的附件可直接传显示文件名"
                  "（如 音乐.mp3）；会话临时视频传 videos/… 这类 key；资产文件请传完整相对路径。")
