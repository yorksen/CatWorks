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
"""pdf_render.py — 用 pdfium 把 PDF 页面区域渲染为位图（仅知识库重量级解析使用）

背景：pdfminer 只能解析文字与线条，无法还原两类内容——
  1) 由线条/矩形绘制的矢量图形（架构框图、流程图）：pdfminer 只给出线条与文字，
     既取不到内嵌图片，又会被线条网格误判成空表格；
  2) 用 JBIG2 等滤镜压缩的扫描页位图：pdfminer 对 JBIG2 是 pass-through，
     码流不是图片格式，无法直接落盘。
本模块用 pypdfium2（Chromium pdfium 的 Python 绑定）把指定区域按原样栅格化，
交由 pdf_to_md 复用其自研 PNG 编码器落盘，从而保住图形与扫描页。

设计约束：
  - 按需加载：pypdfium2 仅在知识库重量级解析（enhance=True）时才会被 import，
    轻量链路（外部拖入 / 会话资产）完全不触碰；
  - 无循环依赖：本模块不 import pdf_to_md，只返回 (宽, 高, 位深, 颜色类型, 行)，
    PNG 编码由调用方完成；
  - 失败即降级：未安装 / 加载失败 / 遇到不支持的特性一律返回 None，由调用方
    退回「仅文字 + 可解码图片」，绝不让整篇解析失败；
  - 跨平台一致：Windows 与 macOS 共用同一份逻辑，pdfium 官方提供两平台 wheel。

坐标换算（已在真实 PDF 上逐像素比对验证）：
  入参 bbox 为 pdfminer 坐标系 (x0, y0, x1, y1)，原点在页面左下、y 轴向上；
  pdfium 的 crop 参数是「从各边裁掉多少」，原点在页面左上、y 轴向下，故
  crop = (x0, y0, 页面宽 - x1, 页面高 - y1)。
"""

import math

# 单次渲染的像素上限（宽 × 高）：控制内存与耗时，超出则按比例降低缩放比
MAX_RENDER_PIXELS = 1600 * 1600
# 缩放比上限（scale=1 约为 72dpi，2.0 约为 144dpi，扫描页文字足够清晰）
MAX_SCALE = 2.0
# pdfium 位图格式常量 FPDFBitmap_*：1 灰度 / 2 BGR / 3 BGRx / 4 BGRA
_FMT_GRAY = 1


def _import_pdfium():
    import pypdfium2 as pdfium
    return pdfium


class PdfRenderer:
    """单个 PDF 的渲染器：持有 pdfium 文档句柄，按页渲染指定区域。

    非线程安全：一个实例只在单篇文档的解析线程内串行使用。
    """

    def __init__(self, pdf_path):
        self._doc = _import_pdfium().PdfDocument(str(pdf_path))

    def page_count(self):
        return len(self._doc)

    def close(self):
        try:
            self._doc.close()
        except Exception:
            pass

    def render_region(self, page_no, bbox):
        """渲染页面区域，返回 (width, height, bit_depth, color_type, rows) 或 None。

        page_no 为 1 基页序，与 pdfminer 的页序一致。bit_depth/color_type 与 PNG
        约定一致：灰度 (8, 0) 或 RGB (8, 2)；rows 是逐行字节列表，可直接交给
        pdf_to_md._encode_png。任何异常都返回 None（由调用方降级处理）。
        """
        x0, y0, x1, y1 = bbox
        w_pt, h_pt = x1 - x0, y1 - y0
        if w_pt <= 0 or h_pt <= 0:
            return None
        try:
            page = self._doc[page_no - 1]
        except Exception:
            return None
        try:
            if page.get_rotation() % 360 != 0:
                # 旋转页的坐标换算未经验证，宁可不渲染也不产出错图
                return None
            pw, ph = page.get_size()
            scale = min(MAX_SCALE,
                        max(1.0, math.sqrt(MAX_RENDER_PIXELS / (w_pt * h_pt))))
            bit = page.render(scale=scale, crop=(x0, y0, pw - x1, ph - y1))
        except Exception:
            return None
        try:
            return _bitmap_to_rows(bit)
        finally:
            try:
                bit.close()
            except Exception:
                pass


def _bitmap_to_rows(bit):
    """把 pdfium 位图转成 (宽, 高, 位深, 颜色类型, 行) 供自研 PNG 编码器使用。"""
    width, height, stride, fmt = bit.width, bit.height, bit.stride, bit.format
    if width <= 0 or height <= 0 or stride <= 0:
        return None
    buf = bytes(bit.buffer)
    if fmt == _FMT_GRAY:
        rows = [buf[y * stride:y * stride + width] for y in range(height)]
        return (width, height, 8, 0, rows)
    bpp = stride // width                      # 每像素字节数（含 BGRx/BGRA 的填充）
    if bpp < 3:
        return None
    import numpy as np                         # numpy 为项目一阶依赖
    arr = np.frombuffer(buf, dtype=np.uint8, count=stride * height)
    arr = arr.reshape(height, stride)[:, :width * bpp].reshape(height, width, bpp)
    rgb = arr[:, :, 2::-1].reshape(height, width * 3).tobytes()   # BGR(A) -> RGB
    step = width * 3
    return (width, height, 8, 2,
            [rgb[i:i + step] for i in range(0, len(rgb), step)])
