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
"""media_io.py — 音频/视频媒体文件的类型、魔数与 MIME 公共工具

职责单一：把「后缀白名单 → 类别判定 → 魔数校验 → MIME → 上传上限」集中一处，
供聊天附件上传、资产上传、资产回读与视频工具复用，避免多处各判一套。
"""

import os

# 单个聊天附件 / 资产上传的大小上限：200MB
MEDIA_MAX_UPLOAD_BYTES = 200 * 1024 * 1024

# 允许上传与播放的音频 / 视频后缀（小写，含点）
AUDIO_SUFFIXES = frozenset({".mp3", ".wav", ".m4a", ".aac"})
VIDEO_SUFFIXES = frozenset({".mp4", ".m4v", ".webm"})
MEDIA_SUFFIXES = AUDIO_SUFFIXES | VIDEO_SUFFIXES

# 视频生成参考音频的严格后缀（只有 wav/mp3 可作为参考音频）
REF_AUDIO_SUFFIXES = frozenset({".wav", ".mp3"})

# 供前端 input[accept] 使用的后缀串
MEDIA_ACCEPT = ",".join(sorted(MEDIA_SUFFIXES))

_MIME = {
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".m4a": "audio/mp4",
    ".aac": "audio/aac",
    ".mp4": "video/mp4",
    ".m4v": "video/mp4",
    ".webm": "video/webm",
}

_SUFFIX_TEXT = "mp3 / wav / m4a / aac / mp4 / m4v / webm"


def suffix_of(name):
    """取文件后缀（小写含点），如 "cat.MP4" → ".mp4"。"""
    try:
        return os.path.splitext(str(name or ""))[1].lower()
    except Exception:
        return ""


def media_kind(name):
    """按后缀判定媒体类别：返回 "audio" / "video" / None。"""
    suffix = suffix_of(name)
    if suffix in AUDIO_SUFFIXES:
        return "audio"
    if suffix in VIDEO_SUFFIXES:
        return "video"
    return None


def media_mime(name):
    """按后缀返回媒体 MIME；非媒体返回 application/octet-stream。"""
    return _MIME.get(suffix_of(name), "application/octet-stream")


def suffix_text():
    """错误提示用的允许后缀文案。"""
    return _SUFFIX_TEXT


def sniff_family(head):
    """按文件头判定真实容器家族：mp3/wav/ftyp/adts/webm/None。"""
    data = head or b""
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WAVE":
        return "wav"
    if data[:3] == b"ID3":
        return "mp3"
    if len(data) >= 2 and data[0] == 0xFF and (data[1] & 0xE0) == 0xE0:
        # 0xFFEx 的 MPEG 音频帧同步；同时覆盖 ADTS
        if (data[1] & 0xF6) == 0xF0:
            return "adts"
        return "mp3"
    if len(data) >= 8 and data[4:8] == b"ftyp":
        return "ftyp"
    if len(data) >= 4 and data[:4] == b"\x1aE\xdf\xa3":
        return "webm"
    return None


def _expected_families(suffix):
    """后缀对应的可接受魔数家族集合。"""
    if suffix == ".mp3":
        return ("mp3",)
    if suffix == ".wav":
        return ("wav",)
    if suffix in (".m4a", ".aac"):
        return ("ftyp", "adts")
    if suffix in (".mp4", ".m4v"):
        return ("ftyp",)
    if suffix == ".webm":
        return ("webm",)
    return ()


def validate_media(name, head):
    """校验媒体后缀与魔数，返回 None 或中文错误说明（不含「错误：」前缀）。"""
    suffix = suffix_of(name)
    kind = media_kind(name)
    if not kind:
        return f"仅支持音频/视频文件（{_SUFFIX_TEXT}）"
    if not head:
        return "文件内容为空"
    family = sniff_family(head)
    if not family:
        return "文件内容不是可识别的音频/视频（可能已损坏或被改名）"
    if family not in _expected_families(suffix):
        return f"文件内容与扩展名 {suffix} 不匹配（扩展名可能被改动）"
    return None
