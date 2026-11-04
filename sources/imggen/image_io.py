#!/usr/bin/env python
"""image_io.py — 图片字节工具（imggen 与 webui 共用）

职责单一：图片后缀白名单、文件头魔数校验、大小上限、data URI 编码、
尺寸字符串归一与结果图片下载。所有入口的图片合法性规则都在这里，
上层（资产上传、ZIP 解压、聊天拖入、图像工具）不得自行复制这套规则。
"""

import base64
import re
import struct
from pathlib import Path

# 可作为参考图 / 资产上传的图片类型
IMAGE_INPUT_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"}
# 生成结果允许落盘的类型（百炼当前图像模型实际输出 PNG）
IMAGE_OUTPUT_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp"}

# 资产上传 / 结果下载的单张上限
MAX_IMAGE_BYTES = 20 * 1024 * 1024
# 作为参考图送入模型时的单张上限（与百炼 I2I 输入 10MB 限制对齐）
MAX_REFERENCE_IMAGE_BYTES = 10 * 1024 * 1024

_MIME = {
    "png": "image/png",
    "jpeg": "image/jpeg",
    "webp": "image/webp",
    "gif": "image/gif",
    "bmp": "image/bmp",
}

# 扩展名 → 内容家族（.jpg 与 .jpeg 同属 jpeg）
_SUFFIX_KIND = {
    ".png": "png",
    ".jpg": "jpeg",
    ".jpeg": "jpeg",
    ".webp": "webp",
    ".gif": "gif",
    ".bmp": "bmp",
}

# 内容家族 → 落盘推荐后缀
_KIND_SUFFIX = {"png": ".png", "jpeg": ".jpg", "webp": ".webp", "gif": ".gif", "bmp": ".bmp"}


def sniff_image(data) -> str:
    """按文件头魔数判断图片类型，无法识别返回 None。

    不接受「仅改扩展名」的伪图片。
    """
    if not data:
        return None
    head = data[:16]
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if head.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if head.startswith(b"GIF8"):
        return "gif"
    if head.startswith(b"BM"):
        return "bmp"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "webp"
    return None


def image_mime(kind) -> str:
    """图片家族 → MIME；未知类型返回 application/octet-stream。"""
    return _MIME.get(kind or "", "application/octet-stream")


def kind_suffix(kind) -> str:
    """图片家族 → 推荐扩展名（如 png → .png、jpeg → .jpg）。"""
    return _KIND_SUFFIX.get(kind or "", "")


def validate_image(data, filename):
    """上传 / ZIP / 外部拖入的统一图片校验入口。

    依次校验：大小上限 → 魔数可识别 → 扩展名家族与魔数家族一致。
    返回 (kind, None) 或 (None, 中文原因)。
    """
    if len(data or b"") > MAX_IMAGE_BYTES:
        return None, "超过单张图片大小限制"
    kind = sniff_image(data)
    if kind is None:
        return None, "文件内容不是有效图片"
    suffix = Path(filename or "").suffix.lower()
    expected = _SUFFIX_KIND.get(suffix)
    if expected is None:
        return None, "不支持的图片类型"
    if expected != kind:
        return None, "扩展名与图片内容不一致"
    return kind, None


def validate_reference(path, max_bytes=None):
    """参考图专用校验：在 validate_image 基础上追加上限（默认 10MB）。

    max_bytes 供视频等单张上限不同的入口传入（如 wan3.0-video 官方 20MB）。
    """
    limit = MAX_REFERENCE_IMAGE_BYTES if max_bytes is None else int(max_bytes)
    limit_text = (f"{limit // (1024 * 1024)}MB"
                  if limit >= 1024 * 1024 and limit % (1024 * 1024) == 0
                  else f"{limit} 字节")
    try:
        p = Path(path)
        if not p.is_file():
            return None, "参考图片不存在"
        if p.stat().st_size > limit:
            return None, f"参考图片超过 {limit_text}"
        data = p.read_bytes()
    except OSError:
        return None, "参考图片读取失败"
    if len(data) > limit:
        return None, f"参考图片超过 {limit_text}"
    return validate_image(data, p.name)


def to_data_uri(path):
    """读取图片并编码为 data:image/<kind>;base64,...。失败抛 ValueError。"""
    p = Path(path)
    data = p.read_bytes()
    kind = sniff_image(data)
    if kind is None:
        raise ValueError(f"不是有效图片：{p.name}")
    return f"data:{image_mime(kind)};base64," + base64.b64encode(data).decode("ascii")


_SIZE_RE = re.compile(r"^\s*(\d{1,5})\s*[xX*]\s*(\d{1,5})\s*$")


def normalize_size(text) -> str:
    """把 1024x1024 / 1024X1024 / 1024*1024 归一为 1024*1024；空串原样返回。

    宽高限定 64~4096 的整数，非法抛 ValueError。空串表示交给模型按提示词
    自动推荐分辨率。
    """
    s = (text or "").strip()
    if not s:
        return ""
    m = _SIZE_RE.match(s)
    if not m:
        raise ValueError("尺寸格式不正确，应为 宽x高（如 1024x1024）")
    w, h = int(m.group(1)), int(m.group(2))
    if not (64 <= w <= 4096 and 64 <= h <= 4096):
        raise ValueError("尺寸超出允许范围（64~4096）")
    return f"{w}*{h}"


def image_dimensions(data):
    """从图片字节读取宽高（PNG/JPEG/WEBP/GIF/BMP），失败返回 (0, 0)。

    仅用于生成结果的说明文案，不依赖第三方库。
    """
    kind = sniff_image(data)
    try:
        if kind == "png" and len(data) >= 24:
            w, h = struct.unpack(">II", data[16:24])
            return int(w), int(h)
        if kind == "gif" and len(data) >= 10:
            w, h = struct.unpack("<HH", data[6:10])
            return int(w), int(h)
        if kind == "bmp" and len(data) >= 26:
            w, h = struct.unpack("<ii", data[18:26])
            return abs(int(w)), abs(int(h))
        if kind == "webp" and len(data) >= 30:
            return _webp_dimensions(data)
        if kind == "jpeg":
            return _jpeg_dimensions(data)
    except Exception:
        pass
    return 0, 0


def _webp_dimensions(data):
    """解析 WEBP 的 VP8 / VP8L / VP8X 头部宽高。"""
    chunk = data[12:16]
    if chunk == b"VP8X" and len(data) >= 30:
        w = int.from_bytes(data[24:27], "little") + 1
        h = int.from_bytes(data[27:30], "little") + 1
        return w, h
    if chunk == b"VP8 " and len(data) >= 30:
        w = struct.unpack("<H", data[26:28])[0] & 0x3FFF
        h = struct.unpack("<H", data[28:30])[0] & 0x3FFF
        return w, h
    if chunk == b"VP8L" and len(data) >= 25:
        b = data[21:25]
        w = 1 + (((b[1] & 0x3F) << 8) | b[0])
        h = 1 + (((b[3] & 0x0F) << 10) | (b[2] << 2) | ((b[1] & 0xC0) >> 6))
        return w, h
    return 0, 0


def _jpeg_dimensions(data):
    """扫描 JPEG 段标记读取 SOF 中的宽高。"""
    i, n = 2, len(data)
    while i + 9 < n:
        if data[i] != 0xFF:
            i += 1
            continue
        marker = data[i + 1]
        if marker in (0xD8, 0xD9) or 0xD0 <= marker <= 0xD7:
            i += 2
            continue
        seg_len = struct.unpack(">H", data[i + 2:i + 4])[0]
        if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7,
                      0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
            h, w = struct.unpack(">HH", data[i + 5:i + 9])
            return int(w), int(h)
        i += 2 + seg_len
    return 0, 0


def download_image(url, timeout=60):
    """下载生成结果到内存；超过 MAX_IMAGE_BYTES 或魔数校验失败抛 ValueError。

    返回 (bytes, kind)。百炼结果 URL 有效期约 24 小时，调用方必须立即落盘。
    """
    import requests
    try:
        resp = requests.get(url, timeout=(10, timeout), stream=True)
        resp.raise_for_status()
        chunks = []
        total = 0
        for chunk in resp.iter_content(chunk_size=65536):
            if not chunk:
                continue
            total += len(chunk)
            if total > MAX_IMAGE_BYTES:
                raise ValueError("生成结果超过单张图片大小限制")
            chunks.append(chunk)
    except ValueError:
        raise
    except Exception as e:
        raise ValueError(f"结果图片下载失败：{type(e).__name__}: {e}")
    data = b"".join(chunks)
    kind = sniff_image(data)
    if kind is None:
        raise ValueError("生成结果不是有效图片")
    return data, kind
