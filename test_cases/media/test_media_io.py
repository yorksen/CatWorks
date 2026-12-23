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
"""媒体类型与魔数校验（sources/media/media_io.py）。

覆盖《视频生成》AC-46、AC-49：
- 音频/视频后缀集合与媒体类型判定；
- MIME 映射（macOS 与 Windows 一致）；
- 上传魔数嗅探（wav / mp3 / adts / ftyp / webm）与后缀家族校验；
- 超过上限的文件在调用方按 MEDIA_MAX_UPLOAD_BYTES 拦截。
"""

import pytest

from sources.media import media_io


def _build_mp4():
    return b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom"


def _build_webm():
    return b"\x1a\x45\xdf\xa3" + b"\x00" * 12


def _build_wav():
    return b"RIFF" + b"\x00\x00\x00\x00" + b"WAVE" + b"\x00" * 8


def _build_mp3():
    return b"ID3\x03\x00\x00\x00\x00\x00\x00"


# ---- 类型判定 ----

@pytest.mark.parametrize("name,kind", [
    ("a.mp3", "audio"), ("a.wav", "audio"), ("a.m4a", "audio"), ("a.aac", "audio"),
    ("a.mp4", "video"), ("a.m4v", "video"), ("a.webm", "video"),
    ("a.txt", None), ("a.png", None), ("a.PDF", None),
])
def test_media_kind(name, kind):
    """AC-46：仅音频/视频后缀被识别为媒体，其余返回 None。"""
    assert media_io.media_kind(name) == kind


def test_suffix_and_mime():
    """MIME 映射覆盖两个平台的常见类型，未知后缀回退二进制流。"""
    assert media_io.suffix_of("A.MP4") == ".mp4"
    assert media_io.media_mime("a.mp4") == "video/mp4"
    assert media_io.media_mime("a.m4v") == "video/mp4"
    assert media_io.media_mime("a.webm") == "video/webm"
    assert media_io.media_mime("a.mp3") == "audio/mpeg"
    assert media_io.media_mime("a.wav") == "audio/wav"
    assert media_io.media_mime("a.m4a") == "audio/mp4"
    assert media_io.media_mime("a.aac") == "audio/aac"
    assert media_io.media_mime("a.bin") == "application/octet-stream"


# ---- 魔数嗅探 ----

def test_sniff_known_families():
    assert media_io.sniff_family(_build_wav()) == "wav"
    assert media_io.sniff_family(_build_mp3()) == "mp3"
    assert media_io.sniff_family(b"\xff\xf1\x50\x80" + b"\x00" * 4) == "adts"
    assert media_io.sniff_family(_build_mp4()) == "ftyp"
    assert media_io.sniff_family(_build_webm()) == "webm"
    assert media_io.sniff_family(b"plain text") is None


def test_validate_media_accepts_matching_suffix():
    assert media_io.validate_media("a.mp4", _build_mp4()) is None
    assert media_io.validate_media("a.wav", _build_wav()) is None
    assert media_io.validate_media("a.webm", _build_webm()) is None
    assert media_io.validate_media("a.mp3", _build_mp3()) is None


def test_validate_media_rejects_mismatch():
    """AC-49：魔数与后缀家族不符时返回中文原因与允许后缀。"""
    reason = media_io.validate_media("a.mp4", _build_webm())
    assert reason and "mp4" in reason
    reason = media_io.validate_media("a.wav", _build_mp3())
    assert reason and "wav" in reason
    reason = media_io.validate_media("a.mp4", b"not a media at all")
    assert reason and "可识别" in reason


def test_validate_media_rejects_non_media_suffix():
    reason = media_io.validate_media("a.txt", b"hello")
    assert reason and "仅支持" in reason


def test_upload_limit_declared():
    """AC-49：媒体上传上限为 200MB，供接口层统一拦截。"""
    assert media_io.MEDIA_MAX_UPLOAD_BYTES == 200 * 1024 * 1024
    assert media_io.REF_AUDIO_SUFFIXES == {".wav", ".mp3"}
