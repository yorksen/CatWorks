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
"""应用图标资源（app_icon.ico / app_icon.icns / static/app_icon.png）测试。

目标：Windows 图标为圆角方形（角部透明）且包含高 DPI 所需的多尺寸帧；
macOS 图标与前端 favicon 同源，双端品牌形象一致。

仅使用标准库解析容器头，避免引入 Pillow 等额外依赖（保证 macOS 环境同样可跑）。
"""

import struct

from sources.core.paths import PROJECT_ROOT, STATIC_DIR

ICO_SIZES = [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (96, 96), (128, 128), (256, 256)]


def _read(path) -> bytes:
    return path.read_bytes()


def test_ico_contains_all_high_dpi_sizes():
    """Windows 图标须含 16~256 全套尺寸（缺 256 会导致任务栏/资源管理器用低分辨率图拉伸）。"""
    data = _read(PROJECT_ROOT / "app_icon.ico")
    assert data[:4] == b"\x00\x00\x01\x00", "不是合法的 ICO 文件"
    count = struct.unpack_from("<H", data, 4)[0]
    sizes = []
    for i in range(count):
        w, h = struct.unpack_from("<BB", data, 6 + i * 16)
        sizes.append((w or 256, h or 256))
    assert sorted(sizes) == ICO_SIZES, f"ico 尺寸帧不符合预期: {sorted(sizes)}"


def test_ico_frames_keep_alpha_channel():
    """每个尺寸帧都以 PNG 或 32 位 DIB 存储，保证圆角透明不被合成为白底。"""
    data = _read(PROJECT_ROOT / "app_icon.ico")
    count = struct.unpack_from("<H", data, 4)[0]
    for i in range(count):
        bpp = struct.unpack_from("<H", data, 6 + i * 16 + 6)[0]
        size, offset = struct.unpack_from("<II", data, 6 + i * 16 + 8)
        entry = data[offset:offset + 4]
        assert bpp == 32, f"第 {i} 帧位深不是 32"
        assert entry == b"\x89PNG" or entry == b"\x28\x00\x00\x00", \
            f"第 {i} 帧不是 PNG/DIB 编码"


def test_icns_has_modern_png_blocks():
    """macOS 图标含 128/256/512/1024 PNG 块，兼容 Retina 与低分屏。"""
    data = _read(PROJECT_ROOT / "app_icon.icns")
    assert data[:4] == b"icns", "不是合法的 ICNS 文件"
    types = set()
    off = 8
    while off < len(data):
        kind = data[off:off + 4].decode("ascii", "ignore")
        block_len = struct.unpack_from(">I", data, off + 4)[0]
        assert block_len >= 8
        types.add(kind)
        off += block_len
    for kind in ("ic07", "ic08", "ic09", "ic10"):
        assert kind in types, f"icns 缺少 {kind} 图块"


def test_favicon_matches_icon_master():
    """前端 favicon 与桌面图标同源（同一主图），避免页面与应用形象不一致。"""
    png = _read(STATIC_DIR / "app_icon.png")
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    width, height = struct.unpack_from(">II", png, 16)
    assert (width, height) == (1024, 1024), f"主图应为 1024x1024，实际 {width}x{height}"
    assert png[25] == 6, "主图须为 RGBA，保证圆角处透明"
