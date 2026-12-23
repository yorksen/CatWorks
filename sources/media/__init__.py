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
