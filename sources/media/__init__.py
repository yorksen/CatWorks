#!/usr/bin/env python
"""media — 音频/视频媒体文件的公共工具模块

职责单一：提供媒体后缀集合、类别判定、魔数校验、MIME 与上传上限，
供聊天附件、会话资产、静态回读与视频工具共用。
"""

from sources.media.media_io import (
    MEDIA_ACCEPT,
    MEDIA_MAX_UPLOAD_BYTES,
    MEDIA_SUFFIXES,
    REF_AUDIO_SUFFIXES,
    media_kind,
    media_mime,
    validate_media,
)

__all__ = [
    "MEDIA_ACCEPT",
    "MEDIA_MAX_UPLOAD_BYTES",
    "MEDIA_SUFFIXES",
    "REF_AUDIO_SUFFIXES",
    "media_kind",
    "media_mime",
    "validate_media",
]
