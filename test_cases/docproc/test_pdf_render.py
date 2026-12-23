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
"""test_pdf_render.py — PDF 版面栅格化模块（sources/docproc/pdf_render.py）用例。

覆盖 spec：《PDF 文档解析.md》AC-5（矢量图形与扫描页渲染）。

位图通道换算用替身位图对象直接验证，不依赖 pdfium；真实渲染只做烟雾测试，
pypdfium2 缺失（如未装依赖的环境）时自动跳过。
"""

import pytest

from sources.docproc import pdf_render


class _FakeBitmap:
    """替身 pdfium 位图：只具备 width/height/stride/format/buffer 四个属性。"""

    def __init__(self, width, height, stride, fmt, buffer):
        self.width, self.height = width, height
        self.stride, self.format = stride, fmt
        self.buffer = buffer


def test_bitmap_rows_bgr_to_rgb():
    """BGR 位图转成 RGB 行序列（通道对调后交给自研 PNG 编码器）。"""
    bit = _FakeBitmap(2, 1, 6, 2, bytes([1, 2, 3, 4, 5, 6]))
    assert pdf_render._bitmap_to_rows(bit) == (2, 1, 8, 2,
                                              [bytes([3, 2, 1, 6, 5, 4])])


def test_bitmap_rows_bgra_ignores_alpha():
    """BGRA 位图忽略透明度通道，仅取 RGB。"""
    bit = _FakeBitmap(1, 2, 4, 4, bytes([10, 20, 30, 0, 40, 50, 60, 255]))
    assert pdf_render._bitmap_to_rows(bit) == (1, 2, 8, 2,
                                              [bytes([30, 20, 10]),
                                               bytes([60, 50, 40])])


def test_bitmap_rows_gray():
    """灰度位图原样按 1 字节/像素输出（对应 PNG 灰度色型 0）。"""
    bit = _FakeBitmap(3, 1, 3, 1, bytes([10, 20, 30]))
    assert pdf_render._bitmap_to_rows(bit) == (3, 1, 8, 0, [bytes([10, 20, 30])])


def test_bitmap_rows_rejects_unusable_bpp():
    """每像素字节数不足 3 的彩色位图视为不可用，返回 None。"""
    bit = _FakeBitmap(4, 1, 8, 2, bytes(8))          # stride // width = 2
    assert pdf_render._bitmap_to_rows(bit) is None


def test_render_region_real_pdfium(make_pdf):
    """真实 pdfium 烟雾测试：打开合成 PDF 并渲染出与 bbox 匹配的位图。"""
    pytest.importorskip("pypdfium2")
    renderer = pdf_render.PdfRenderer(make_pdf([{"lines": [
        (72, 100, 200, 100), (200, 100, 200, 200),
        (200, 200, 72, 200), (72, 200, 72, 100)]}]))
    try:
        assert renderer.page_count() == 1
        w, h, depth, ctype, rows = renderer.render_region(1, (72, 100, 200, 200))
        assert depth == 8 and ctype in (0, 2)
        assert len(rows) == h
        assert all(len(r) == w * (1 if ctype == 0 else 3) for r in rows)
        assert w >= 128 and h >= 100                 # 缩放比 >= 1，不小于 bbox
    finally:
        renderer.close()


def test_render_region_degrades_without_raising(make_pdf):
    """越界页序与退化 bbox 不抛异常，返回 None 交由调用方降级。"""
    pytest.importorskip("pypdfium2")
    renderer = pdf_render.PdfRenderer(make_pdf([{"texts": [(72, 700, 10, "x")]}]))
    try:
        assert renderer.render_region(99, (0, 0, 100, 100)) is None
        assert renderer.render_region(1, (100, 100, 100, 200)) is None
    finally:
        renderer.close()
