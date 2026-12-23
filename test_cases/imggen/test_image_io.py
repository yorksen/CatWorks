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
"""image_io 图片字节工具测试。

覆盖《图像生成与编辑工具》AC-22/25/26/28 及《图片资产与图片参考》的图片校验口径：
- 魔数识别（png/jpeg/gif/bmp/webp）拒绝「仅改扩展名」的伪图片；
- 上传/zip/拖入统一校验入口 validate_image：大小上限、魔数、扩展名家族一致；
- 参考图专用校验 validate_reference：追加 10MB 上限；
- data URI 编码、尺寸字符串归一、宽高读取与结果下载校验。
"""

import base64

import pytest

from sources.imggen import image_io
from test_cases.conftest import build_jpeg_bytes, build_png_bytes


# ---- 魔数识别 ----

@pytest.mark.parametrize("data,kind", [
    (build_png_bytes(), "png"),
    (build_jpeg_bytes(), "jpeg"),
    (b"GIF89a" + b"\x00" * 8, "gif"),
    (b"BM" + b"\x00" * 14, "bmp"),
    (b"RIFF\x00\x00\x00\x00WEBP" + b"\x00" * 8, "webp"),
    (b"not an image", None),
    (b"", None),
    (None, None),
])
def test_sniff_image(data, kind):
    """按文件头魔数识别图片类型，非图片返回 None。"""
    assert image_io.sniff_image(data) == kind


def test_image_mime_and_kind_suffix():
    """家族与 MIME / 推荐后缀的映射。"""
    assert image_io.image_mime("png") == "image/png"
    assert image_io.image_mime("jpeg") == "image/jpeg"
    assert image_io.image_mime("unknown") == "application/octet-stream"
    assert image_io.kind_suffix("jpeg") == ".jpg"
    assert image_io.kind_suffix("png") == ".png"
    assert image_io.kind_suffix("unknown") == ""


# ---- probe_image_info：格式 / 尺寸 / 色彩（仅标准库解析文件头） ----

def test_probe_png_info(tmp_path):
    p = tmp_path / "a.png"
    p.write_bytes(build_png_bytes(320, 180))
    info, err = image_io.probe_image_info(p)
    assert err is None
    assert (info["format"], info["width"], info["height"]) == ("PNG", 320, 180)
    assert info["color"] == "真彩 RGB" and info["bit_depth"] == 8
    assert info["size_bytes"] == p.stat().st_size


def test_probe_jpeg_info(tmp_path):
    p = tmp_path / "a.jpg"
    p.write_bytes(build_jpeg_bytes(800, 600))
    info, err = image_io.probe_image_info(p)
    assert err is None
    assert (info["format"], info["width"], info["height"]) == ("JPEG", 800, 600)


def test_probe_webp_vp8x_info(tmp_path):
    payload = (b"\x00" + b"\x00" * 3 + (640 - 1).to_bytes(3, "little")
               + (480 - 1).to_bytes(3, "little"))
    data = (b"RIFF" + b"\x00" * 4 + b"WEBP" + b"VP8X"
            + b"\x00" * 4 + payload)
    p = tmp_path / "a.webp"
    p.write_bytes(data)
    info, err = image_io.probe_image_info(p)
    assert err is None
    assert (info["format"], info["width"], info["height"]) == ("WebP", 640, 480)
    assert info["color"] == "扩展（VP8X）"


def test_probe_image_info_rejects_non_image(tmp_path):
    p = tmp_path / "a.png"
    p.write_bytes(b"not an image")
    info, err = image_io.probe_image_info(p)
    assert info is None and "不是有效图片" in err


def test_probe_image_info_missing_file(tmp_path):
    info, err = image_io.probe_image_info(tmp_path / "missing.png")
    assert info is None and "读取失败" in err


# ---- validate_image：上传 / ZIP / 拖入统一入口 ----

def test_validate_image_ok(png_bytes):
    """合法的 PNG 与 .jpg/.jpeg 同族都通过。"""
    assert image_io.validate_image(png_bytes, "a.png") == ("png", None)
    assert image_io.validate_image(build_jpeg_bytes(), "a.jpg") == ("jpeg", None)
    assert image_io.validate_image(build_jpeg_bytes(), "a.jpeg") == ("jpeg", None)


def test_validate_image_rejects_fake_suffix(jpeg_bytes):
    """内容为 JPEG 却声明 .png：扩展名与内容不一致。"""
    kind, reason = image_io.validate_image(jpeg_bytes, "a.png")
    assert kind is None and reason == "扩展名与图片内容不一致"


def test_validate_image_rejects_non_image():
    """内容不是图片（仅改扩展名）直接拒绝。"""
    kind, reason = image_io.validate_image(b"hello", "a.png")
    assert kind is None and reason == "文件内容不是有效图片"


def test_validate_image_rejects_unknown_suffix(png_bytes):
    """不在白名单内的后缀（如 .tiff）拒绝。"""
    kind, reason = image_io.validate_image(png_bytes, "a.tiff")
    assert kind is None and reason == "不支持的图片类型"


def test_validate_image_rejects_oversized(png_bytes):
    """超过 MAX_IMAGE_BYTES（20MB）的图片被拒绝。"""
    big = png_bytes + b"\x00" * (image_io.MAX_IMAGE_BYTES + 1)
    kind, reason = image_io.validate_image(big, "a.png")
    assert kind is None and reason == "超过单张图片大小限制"


# ---- validate_reference：参考图专用（10MB 上限）----

def test_validate_reference_missing_file(tmp_path):
    """参考图不存在。"""
    kind, reason = image_io.validate_reference(tmp_path / "none.png")
    assert kind is None and reason == "参考图片不存在"


def test_validate_reference_ok(tmp_path, png_bytes):
    """10MB 以内的参考图校验通过并返回家族。"""
    p = tmp_path / "ref.png"
    p.write_bytes(png_bytes)
    assert image_io.validate_reference(p) == ("png", None)


def test_validate_reference_oversized(tmp_path, png_bytes):
    """超过 10MB 的参考图返回「参考图片超过 10MB」。"""
    p = tmp_path / "big.png"
    p.write_bytes(png_bytes + b"\x00" * (image_io.MAX_REFERENCE_IMAGE_BYTES + 1))
    kind, reason = image_io.validate_reference(p)
    assert kind is None and reason == "参考图片超过 10MB"


def test_validate_reference_custom_max_bytes(tmp_path, png_bytes):
    """视频等入口可传入更大的单张上限（wan3.0-video 为 20MB）。"""
    p = tmp_path / "a.png"
    p.write_bytes(png_bytes + b"\x00" * 32)
    kind, reason = image_io.validate_reference(p, max_bytes=16)
    assert kind is None and reason == "参考图片超过 16 字节"
    assert image_io.validate_reference(p, max_bytes=image_io.MAX_IMAGE_BYTES) == ("png", None)


# ---- to_data_uri ----

def test_to_data_uri_prefix_and_payload(tmp_path, png_bytes):
    """data URI 前缀为 image/png，base64 可解回原始字节。"""
    p = tmp_path / "a.png"
    p.write_bytes(png_bytes)
    uri = image_io.to_data_uri(p)
    assert uri.startswith("data:image/png;base64,")
    assert base64.b64decode(uri.split(",", 1)[1]) == png_bytes


def test_to_data_uri_invalid_raises(tmp_path):
    """非图片文件编码抛 ValueError。"""
    p = tmp_path / "a.png"
    p.write_text("not image", encoding="utf-8")
    with pytest.raises(ValueError):
        image_io.to_data_uri(p)


# ---- normalize_size ----

@pytest.mark.parametrize("text,expected", [
    ("", ""), ("  ", ""), (None, ""),
    ("1024x1024", "1024*1024"),
    ("1024X1024", "1024*1024"),
    ("1024*1024", "1024*1024"),
    (" 768 x 1024 ", "768*1024"),
])
def test_normalize_size_ok(text, expected):
    """不同分隔符与空白归一为 W*H；空串表示自动推荐。"""
    assert image_io.normalize_size(text) == expected


@pytest.mark.parametrize("text", ["abc", "1024", "0x0", "5000x5000", "-1x1024"])
def test_normalize_size_invalid(text):
    """格式非法或超出 64~4096 抛 ValueError。"""
    with pytest.raises(ValueError):
        image_io.normalize_size(text)


# ---- image_dimensions ----

def test_image_dimensions_png_and_jpeg():
    """PNG IHDR 与 JPEG SOF 中的宽高可被读出。"""
    assert image_io.image_dimensions(build_png_bytes(120, 80)) == (120, 80)
    assert image_io.image_dimensions(build_jpeg_bytes(120, 80)) == (120, 80)
    assert image_io.image_dimensions(b"not image") == (0, 0)


# ---- download_image：结果下载校验 ----

class _FakeResp:
    """requests.get 的最小替身。"""

    def __init__(self, data, status_error=False):
        self._data = data
        self._status_error = status_error

    def raise_for_status(self):
        if self._status_error:
            raise RuntimeError("500 Server Error")

    def iter_content(self, chunk_size=65536):
        for i in range(0, len(self._data), chunk_size):
            yield self._data[i:i + chunk_size]


def _patch_get(monkeypatch, resp):
    import requests

    monkeypatch.setattr(requests, "get", lambda url, timeout=None, stream=False: resp)


def test_download_image_ok(monkeypatch, png_bytes):
    """下载到有效图片返回 (bytes, kind)。"""
    _patch_get(monkeypatch, _FakeResp(png_bytes))
    data, kind = image_io.download_image("https://example.com/a.png")
    assert data == png_bytes and kind == "png"


def test_download_image_non_image(monkeypatch):
    """服务端返回非图片内容 → ValueError（AC-10 的底层保障）。"""
    _patch_get(monkeypatch, _FakeResp(b"<html>error</html>"))
    with pytest.raises(ValueError, match="不是有效图片"):
        image_io.download_image("https://example.com/a.png")


def test_download_image_oversized(monkeypatch, png_bytes):
    """下载体积超过 20MB 时中途报错。"""
    big = png_bytes + b"\x00" * (image_io.MAX_IMAGE_BYTES + 1)
    _patch_get(monkeypatch, _FakeResp(big))
    with pytest.raises(ValueError, match="超过单张图片大小限制"):
        image_io.download_image("https://example.com/a.png")
