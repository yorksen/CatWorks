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
"""pdf_to_md.py — PDF 文档解析为多个 Markdown 文件

pipeline 解析步骤的 PDF 分支：由 ingest_raw.py 按扩展名调度，将 Workspace/Raw
下的 PDF 解析后输出到 Workspace/Wiki/source，使后续的实体提取、链接、索引、
向量化步骤无需任何改动即可消费这些文档。

行为与 word_to_md 完全对齐（本体解析不同，产出的块结构与渲染完全复用）：
  - 一个物理页    -> 一个源文档 <stem>_page_<NNN>.md（与 Word 相同的按页召回粒度；
                    知识库重建传入带源扩展名的 stem，如 a_pdf_page_001.md，
                    使 a.docx 与 a.pdf 的同名文档可以共存）
  - 标题          -> Markdown 标题（按字号相对正文的倍数 / 加粗启发式推断层级）
  - 正文          -> Markdown 段落
  - 图片          -> 提取到 Wiki/images/<文档名>/，调用多模态模型生成文字描述（带缓存）
  - 表格          -> 按页面内的横竖线条重建网格，文本按中心点归位，转 HTML 表格
  - 非中文文字    -> 批量调用文本模型附中文翻译（带缓存）
  - 渲染/表格 HTML/翻译/块结构 直接复用 word_to_md 的既有函数，不另起一份实现

两个档位共用同一解析模块，仅以 enhance 参数区分：
  enhance=True （知识库摄入）：图片落盘 + 视觉模型描述 + 翻译；
  enhance=False（外部拖入 / 会话资产）：不落盘图片、不调用任何模型，
                             图片仅输出 [图片] 占位，用于需要快速返回的场景。

不做扫描件 OCR：无文本层页面仅由视觉模型给出整页描述；既无文本也无图片时
输出占位提示。解析层为纯 Python（pdfminer.six），无平台专属分支，Windows 与
macOS 行为一致。

用法:
  python pdf_to_md.py                 # 批量解析 Raw 下全部 pdf
  python pdf_to_md.py <文件.pdf>      # 解析单个文件
  python pdf_to_md.py <目录>          # 批量解析某目录
"""

import os
import re
import struct
import sys
import zlib
from pathlib import Path

from sources.core import parallel_utils
from sources.docproc import word_to_md
from sources.docproc.batch_translator import get_translator
from sources.docproc.image_describer import get_image_describer
from pdfminer.high_level import extract_text
from pdfminer.layout import (
    LAParams,
    LTChar,
    LTContainer,
    LTCurve,
    LTImage,
    LTTextContainer,
    LTTextLine,
)
from pdfminer.pdfdocument import PDFDocument
from pdfminer.pdfinterp import PDFPageInterpreter, PDFResourceManager
from pdfminer.pdfpage import PDFPage
from pdfminer.pdfparser import PDFParser
from pdfminer.converter import PDFPageAggregator

# 路径与公共能力直接复用 word_to_md，保证两条链路产物落在同一处
RAW_DIR = word_to_md.RAW_DIR
SOURCE_DIR = word_to_md.SOURCE_DIR
IMAGES_ROOT = word_to_md.IMAGES_ROOT

# 本解析器负责的扩展名（供 ingest_raw.py 调度注册）
SUPPORTED_EXTENSIONS = (".pdf",)

# PDF 文件头魔数（扩展名不可信，一律以魔数判定）
PDF_MAGIC = b"%PDF-"

# 标题判定：使字号相对正文字号的倍数
_HEADING_RATIOS = ((1.60, 1), (1.35, 2), (1.18, 3), (1.10, 4))

# 加粗字体名特征（不同厂商命名差异大，取常见关键词）
_BOLD_FONT_RE = re.compile(r"bold|black|heavy|semibold|demi", re.IGNORECASE)

# CJK（含中日韩标点与全角字符）：相邻行拼接时无需补空格
_CJK_RE = re.compile(r"[\u2e80-\u9fff\uac00-\ud7af\uf900-\ufaff\uff00-\uffef"
                     r"\u3000-\u303f\u2000-\u206f]")

# 线条/网格判定的容差（PDF 用户单位，约 1/72 英寸）
_RULE_TOL = 1.0
# 表格网格的最小边长与最少单元格数（过滤装饰性边框）
_MIN_GRID_SPAN = 20.0
_MIN_GRID_CELLS = 2
# 表格网格的最低填充率（有文本的单元格占全部单元格的比例）：线条网格也可能来自
# 矢量图形（框图/流程图），其单元格几乎全空；用填充率把图形框与真实表格分开，
# 避免把图形框输出成大片空表格。
_MIN_TABLE_FILL = 0.30

# 矢量图形区域判定：由线条/矩形绘制的框图、流程图，pdfminer 只能给出线条与文字、
# 取不到可落盘的图片，改由 pdfium 按原样渲染（见 pdf_render.py）。
_FIG_GAP = 8.0              # 图元聚类时的合并间隙
_MIN_FIG_SPAN = 30.0        # 图形区域的最小边长
_MIN_FIG_CURVES = 4         # 构成图形区域的最少线条数
_MAX_FIG_PAGE_RATIO = 0.75  # 区域面积占页面面积上限（排除页面边框/整页装饰）
_MAX_FIG_TEXT_RATIO = 0.30  # 区域内文本面积占比上限（排除带下划线的正文）
_FIG_PAD = 6.0              # 渲染图形区域时的四周余量（避免图内标签被边界裁掉）

# 单页无内容时的占位提示
EMPTY_PAGE_TEXT = "[本页没有可提取的文本与图片]"


# ---------------------------------------------------------------- 格式嗅探

def sniff_pdf_format(path):
    """按文件头魔数判断是否为 PDF：返回 'pdf' 或 None（不依赖扩展名）。"""
    try:
        with open(path, "rb") as f:
            head = f.read(len(PDF_MAGIC))
    except OSError:
        return None
    return "pdf" if head == PDF_MAGIC else None


def _require_pdf(path):
    """魔数校验，非 PDF 抛明确错误（由上层转成用户可见提示）。"""
    if sniff_pdf_format(path) != "pdf":
        raise RuntimeError(
            f"不是有效的 PDF 文件（文件头缺少 %PDF- 标识）：{Path(path).name}")


def _open_document(fp):
    """打开 PDFDocument 并校验是否可提取（加密/受限 PDF 明确失败）。"""
    try:
        doc = PDFDocument(PDFParser(fp))
    except Exception as e:
        raise RuntimeError(f"无法打开 PDF 文件：{type(e).__name__}: {e}") from e
    if not doc.is_extractable:
        raise RuntimeError("该 PDF 受密码保护或禁止提取内容，无法解析")
    return doc


# ---------------------------------------------------------------- 页面遍历

def _iter_page_layouts(path):
    """逐页产出 LTPage（版面分析结果），惰性迭代避免整篇驻留内存。"""
    with open(path, "rb") as fp:
        doc = _open_document(fp)
        rsrcmgr = PDFResourceManager()
        device = PDFPageAggregator(rsrcmgr, laparams=LAParams())
        interpreter = PDFPageInterpreter(rsrcmgr, device)
        for page in PDFPage.create_pages(doc):
            interpreter.process_page(page)
            yield device.get_result()


def _count_pages(path):
    """快速统计物理页数（只走 xref，不解析页面内容），用于补零宽度。"""
    with open(path, "rb") as fp:
        doc = _open_document(fp)
        return sum(1 for _ in PDFPage.create_pages(doc))


def _iter_elements(element):
    """递归产出页面下的叶子元素：文本块 / 图片 / 线条（含嵌套 LTFigure）。"""
    if isinstance(element, LTTextLine):
        return
    if isinstance(element, LTTextContainer):     # LTTextBox
        yield element
        return
    if isinstance(element, LTImage):
        yield element
        return
    if isinstance(element, LTCurve):             # LTLine / LTRect
        yield element
        return
    if isinstance(element, LTContainer):
        for child in element:
            yield from _iter_elements(child)


def _iter_boxes(page):
    return [e for e in _iter_elements(page) if isinstance(e, LTTextContainer)]


def _iter_images(page):
    return [e for e in _iter_elements(page) if isinstance(e, LTImage)]


# ---------------------------------------------------------------- 文本与标题

def _iter_chars(container):
    for line in container:
        if not isinstance(line, LTTextLine):
            continue
        for ch in line:
            if isinstance(ch, LTChar):
                yield ch


def _is_bold_font(name):
    return bool(_BOLD_FONT_RE.search(name or ""))


def _page_body_size(page):
    """页面正文字号＝全页字符按字号出现次数的众数（0 表示无文本）。"""
    counts = {}
    for box in _iter_boxes(page):
        for ch in _iter_chars(box):
            k = round(ch.size, 1)
            counts[k] = counts.get(k, 0) + 1
    if not counts:
        return 0.0
    return max(counts.items(), key=lambda kv: kv[1])[0]


def _block_style(box):
    """返回 (块主字号, 是否加粗)。"""
    counts, total, bold = {}, 0, 0
    for ch in _iter_chars(box):
        k = round(ch.size, 1)
        counts[k] = counts.get(k, 0) + 1
        total += 1
        if _is_bold_font(ch.fontname):
            bold += 1
    if not total:
        return 0.0, False
    size = max(counts.items(), key=lambda kv: kv[1])[0]
    return size, bold * 5 >= total * 3


def _heading_level(size, body, bold):
    """按字号倍数与加粗推断标题层级；非标题返回 None。"""
    if body <= 0 or size <= 0:
        return None
    ratio = size / body
    for limit, level in _HEADING_RATIOS:
        if ratio >= limit:
            return level
    if bold and ratio >= 0.98:
        return 5
    return None


def _need_space(prev, nxt):
    """相邻两行拼接是否需要补空格（CJK 之间不补）。"""
    if not prev or not nxt:
        return False
    if _CJK_RE.match(prev) or _CJK_RE.match(nxt):
        return False
    return prev.isalnum() and nxt.isalnum()


def _join_lines(lines):
    out = ""
    for line in lines:
        if not out:
            out = line
        elif _need_space(out[-1], line[0]):
            out = out + " " + line
        else:
            out = out + line
    return out


def _box_text(box):
    """文本块 -> 单段文本：行内拼接，拉丁文之间补空格。"""
    lines = []
    for line in box:
        if not isinstance(line, LTTextLine):
            continue
        t = line.get_text().strip()
        if t:
            lines.append(t)
    return _join_lines(lines)


# ---------------------------------------------------------------- 表格重建

def _dedupe(values, tol=_RULE_TOL):
    out = []
    for v in sorted(values):
        if not out or v - out[-1] > tol:
            out.append(v)
    return out


def _collect_rules(page):
    """收集页面内的横竖线条坐标（斜线与曲线不计入）。"""
    xs, ys = [], []
    for el in _iter_elements(page):
        if isinstance(el, LTCurve):
            x0, y0, x1, y1 = el.bbox
            if abs(y1 - y0) <= _RULE_TOL and abs(x1 - x0) > _RULE_TOL:
                ys.append((y0 + y1) / 2)          # 横线
            elif abs(x1 - x0) <= _RULE_TOL and abs(y1 - y0) > _RULE_TOL:
                xs.append((x0 + x1) / 2)          # 竖线
    return xs, ys


def _bucket(edges, v):
    for i in range(len(edges) - 1):
        if edges[i] - _RULE_TOL <= v <= edges[i + 1] + _RULE_TOL:
            return i
    return None


def _table_grid(page, boxes):
    """按横竖线条重建表格网格。

    返回 (rows, ys_top, consumed_ids, bbox) 或 None：
      rows        单元格网格（每格 {"content","rowspan","colspan"}），可直接复用
                  word_to_md.render_table；
      ys_top      网格顶端 y（用于页面内的阅读顺序排序）；
      consumed_ids 已归入表格的文本块 id 集合（不再作为段落输出）；
      bbox        网格外接矩形（供图形区域探测排除表格自身线条）。
    """
    raw_xs, raw_ys = _collect_rules(page)
    xs, ys = _dedupe(raw_xs), _dedupe(raw_ys)
    if len(xs) < 2 or len(ys) < 2:
        return None
    if xs[-1] - xs[0] < _MIN_GRID_SPAN or ys[-1] - ys[0] < _MIN_GRID_SPAN:
        return None
    nrows, ncols = len(ys) - 1, len(xs) - 1
    if nrows * ncols < _MIN_GRID_CELLS:
        return None

    cells, consumed = {}, set()
    for box in boxes:
        x0, y0, x1, y1 = box.bbox
        col = _bucket(xs, (x0 + x1) / 2)
        yb = _bucket(ys, (y0 + y1) / 2)
        if col is None or yb is None:
            continue
        consumed.add(id(box))
        text = _box_text(box)
        if text:
            row = nrows - 1 - yb                  # PDF 的 y 轴向上，第 0 行为最上一行
            cells.setdefault((row, col), []).append(text)
    # 单元格几乎全空的线条网格来自矢量图形而非表格，直接放弃网格重建
    if len(consumed) < 2 or len(cells) < _MIN_GRID_CELLS:
        return None
    if len(cells) / (nrows * ncols) < _MIN_TABLE_FILL:
        return None

    rows = []
    for r in range(nrows):
        tds = []
        for c in range(ncols):
            content = "\n".join(cells.get((r, c), []))
            tds.append({"content": content, "rowspan": 1, "colspan": 1})
        rows.append(tds)
    return rows, ys[-1], consumed, (xs[0], ys[0], xs[-1], ys[-1])


# ---------------------------------------------------------------- 图片提取

# 落盘图片的扩展名（按内容魔数判定，避免扩展名与真实编码不符）
_IMAGE_SIGS = (
    (b"\xff\xd8\xff", ".jpg"),
    (b"\x89PNG\r\n\x1a\n", ".png"),
    (b"GIF87a", ".gif"),
    (b"GIF89a", ".gif"),
    (b"BM", ".bmp"),
    (b"II*\x00", ".tif"),
    (b"MM\x00*", ".tif"),
)


def _png_chunk(typ, data):
    return (struct.pack(">I", len(data)) + typ + data
            + struct.pack(">I", zlib.crc32(typ + data) & 0xffffffff))


def _encode_png(width, height, bit_depth, color_type, rows):
    """把已按位深打包的原始样本行编码为 PNG 字节。"""
    raw = b"".join(b"\x00" + r for r in rows)
    return (b"\x89PNG\r\n\x1a\n"
            + _png_chunk(b"IHDR", struct.pack(">IIBBBBB", width, height,
                                              bit_depth, color_type, 0, 0, 0))
            + _png_chunk(b"IDAT", zlib.compress(raw))
            + _png_chunk(b"IEND", b""))


def _filter_names(stream):
    """取流过滤器名称列表。

    pdfminer 的过滤器名是 PSLiteral（只认 .name 字符串），直接与字符串比较恒为
    False，必须取其 name 再比较，否则 JPEG/JPEG2000/JBIG2 流会被漏判。
    """
    try:
        filters = stream.get_filters() or []
    except Exception:
        return []
    names = []
    for f in filters:
        name = getattr(f[0], "name", f[0])
        if isinstance(name, bytes):
            name = name.decode("latin-1", "replace")
        names.append(str(name))
    return names


def _image_bytes(lt_image):
    """从 LTImage 取出可落盘的图片字节，返回 (blob, ext)；无法解码返回 None。

    JPEG / JPEG2000 属原始编码，直接取流解码数据（pdfminer 对这两种滤镜是
    pass-through，get_data() 返回原始码流）。JBIG2 码流不是图片格式、pdfminer
    也不解码，返回 None 交由调用方改用 pdfium 渲染。其余位图重新编码为 PNG
    （仅支持 1 位灰度、8 位灰度与 8 位 RGB，即 pdfminer 能无外部依赖解码的形态）。
    """
    stream = getattr(lt_image, "stream", None)
    if stream is None:
        return None
    names = _filter_names(stream)
    try:
        if "JBIG2Decode" in names:
            return None                          # 交由 pdfium 按页渲染兜底
        if "DCTDecode" in names:
            blob = stream.get_data()
            return ((blob, ".jpg")
                    if blob and blob.startswith(b"\xff\xd8\xff") else None)
        if "JPXDecode" in names:
            blob = stream.get_data()
            return (blob, ".jp2") if blob else None
    except Exception:
        return None

    try:
        width, height = lt_image.srcsize
        bits = getattr(lt_image, "bits", 0)
        cs = getattr(lt_image, "colorspace", "") or ""
        data = stream.get_data()
    except Exception:
        return None
    if isinstance(cs, (list, tuple)):          # PSLiteral 列表，如 [/DeviceRGB]
        cs = "".join(str(c) for c in cs)
    else:
        cs = str(cs)
    if not width or not height or not data:
        return None

    def _rows(row_bytes):
        if len(data) < row_bytes * height:
            return None
        return [data[i * row_bytes:(i + 1) * row_bytes] for i in range(height)]

    if bits == 1:
        rows = _rows((width + 7) // 8)
        return (None if rows is None
                else (_encode_png(width, height, 1, 0, rows), ".png"))
    if bits == 8 and "RGB" in cs:
        rows = _rows(width * 3)
        return (None if rows is None
                else (_encode_png(width, height, 8, 2, rows), ".png"))
    if bits == 8 and "Gray" in cs:
        rows = _rows(width)
        return (None if rows is None
                else (_encode_png(width, height, 8, 0, rows), ".png"))
    return None


def _image_ext(blob, default=".png"):
    for sig, ext in _IMAGE_SIGS:
        if blob.startswith(sig):
            return ext
    return default


# ---------------------------------------------------------------- 矢量图形区域

def _bbox_close(b1, b2, gap):
    """两个外接矩形（扩展 gap 后）是否有交叠。"""
    return not (b1[2] + gap < b2[0] or b2[2] + gap < b1[0]
                or b1[3] + gap < b2[1] or b2[3] + gap < b1[1])


def _bbox_overlap_ratio(b, others):
    """b 与 others 中任一矩形交叠面积占 b 面积的最高比例。"""
    area = (b[2] - b[0]) * (b[3] - b[1])
    if area <= 0:
        return 0.0
    best = 0.0
    for o in others:
        iw = min(b[2], o[2]) - max(b[0], o[0])
        ih = min(b[3], o[3]) - max(b[1], o[1])
        if iw > 0 and ih > 0:
            best = max(best, (iw * ih) / area)
    return best


def _pad_bbox(b, pad, page):
    """把 bbox 四周外扩 pad，并裁剪到页面范围内。"""
    return (max(page.bbox[0], b[0] - pad), max(page.bbox[1], b[1] - pad),
            min(page.bbox[2], b[2] + pad), min(page.bbox[3], b[3] + pad))


def _figure_regions(page, boxes, exclude):
    """探测由线条/矩形绘制的矢量图形区域（框图、流程图、示意图）。

    pdfminer 只能给出线条与文字，无法栅格化矢量图形，故这里先按线条聚簇定位
    区域，再由调用方交给 pdfium 按原样渲染。返回区域 bbox 列表。

    排除三类误检：
      - 与表格网格、内嵌图片重叠的簇（两者已另行处理，避免重复输出）；
      - 覆盖页面绝大部分面积的簇（多为页面边框或整页装饰线）；
      - 区域内部文本占比过高的簇（多为带下划线的正文，并非图形）。
    """
    items = []
    for el in _iter_elements(page):
        if isinstance(el, LTCurve):
            x0, y0, x1, y1 = el.bbox
            if x1 - x0 <= _RULE_TOL and y1 - y0 <= _RULE_TOL:
                continue                       # 点状图元无意义
            items.append((x0, y0, x1, y1))
    if len(items) < _MIN_FIG_CURVES:
        return []

    # 按扩展间隙做连通聚簇：相交或足够接近的图元归为同一图形
    groups = [{"bbox": b, "count": 1} for b in items]
    changed = True
    while changed:
        changed = False
        merged = []
        for g in groups:
            for h in merged:
                if _bbox_close(h["bbox"], g["bbox"], _FIG_GAP):
                    hb, gb = h["bbox"], g["bbox"]
                    h["bbox"] = (min(hb[0], gb[0]), min(hb[1], gb[1]),
                                 max(hb[2], gb[2]), max(hb[3], gb[3]))
                    h["count"] += g["count"]
                    changed = True
                    break
            else:
                merged.append(g)
        groups = merged

    pw = page.bbox[2] - page.bbox[0]
    ph = page.bbox[3] - page.bbox[1]
    page_area = (pw * ph) or 1.0
    regions = []
    for g in groups:
        if g["count"] < _MIN_FIG_CURVES:
            continue
        bx = g["bbox"]
        w, h = bx[2] - bx[0], bx[3] - bx[1]
        if w < _MIN_FIG_SPAN or h < _MIN_FIG_SPAN:
            continue
        if (w * h) / page_area > _MAX_FIG_PAGE_RATIO:
            continue                           # 覆盖整页，视为边框/装饰
        if _bbox_overlap_ratio(bx, exclude) > 0.5:
            continue                           # 与表格/图片区域重叠，已另行处理
        text_area = 0.0
        for box in boxes:
            iw = min(bx[2], box.bbox[2]) - max(bx[0], box.bbox[0])
            ih = min(bx[3], box.bbox[3]) - max(bx[1], box.bbox[1])
            if iw > 0 and ih > 0:
                text_area += iw * ih
        if text_area / (w * h) > _MAX_FIG_TEXT_RATIO:
            continue                           # 文本占比过高，更像带下划线的正文
        regions.append(bx)
    return regions


def _render_region(renderer, page_no, bbox):
    """用 pdfium 渲染区域并编码为 PNG；渲染器不可用或渲染失败时返回 None。"""
    if renderer is None:
        return None
    try:
        res = renderer.render_region(page_no, bbox)
    except Exception as e:
        parallel_utils.log(f"[PDF] 图形渲染失败：{type(e).__name__}: {e}")
        return None
    if not res:
        return None
    return _encode_png(*res), ".png"


def _resolve_image(payload, renderer, page_no):
    """取图片字节，返回 (blob, ext) 或 None。

    payload 为 LTImage 或 ("figure", bbox)：图形区域直接走 pdfium 渲染；内嵌图片
    先用 pdfminer 取原始数据，取不到（如 JBIG2 扫描页）再退回 pdfium 渲染。
    """
    if isinstance(payload, tuple):
        return _render_region(renderer, page_no, payload[1])
    got = _image_bytes(payload)
    if got is not None:
        return got
    return _render_region(renderer, page_no, payload.bbox)


# ---------------------------------------------------------------- 页面 -> 块

def _page_blocks(page, page_no, renderer, images_dir, img_rel, describer,
                 save_images, state):
    """把单个物理页解析为块序列（heading / para / image / table）。

    renderer 为 pdf_render.PdfRenderer 或 None：非 None 时，pdfminer 取不到
    的内嵌图片（如 JBIG2 扫描页）与线条绘制的矢量图形改为用 pdfium 渲染。
    page_no 为 1 基页序，供渲染器按页定位。
    """
    body = _page_body_size(page)
    boxes = _iter_boxes(page)
    images = _iter_images(page)
    pending = []          # (y_top, x0, kind, payload)
    consumed = set()
    exclude = [lt_image.bbox for lt_image in images]   # 已被内嵌图片占用的区域

    grid = _table_grid(page, boxes)
    if grid:
        rows, top, consumed_ids, table_bbox = grid
        pending.append((top, -1e9, "table", {"type": "table", "rows": rows}))
        consumed = set(consumed_ids)
        exclude.append(table_bbox)

    # 矢量图形区域（框图/流程图）：与内嵌图片一样作为图片块，按阅读顺序插入。
    # 图形内的文字标签仍照常作为文本输出（保证纯文本档位不丢字），渲染时四周
    # 留少量余量，避免标签紧贴边界被裁掉。
    for bx in _figure_regions(page, boxes, exclude):
        pending.append((bx[3], bx[0], "image",
                        ("figure", _pad_bbox(bx, _FIG_PAD, page))))

    for box in boxes:
        if id(box) in consumed:
            continue
        text = _box_text(box)
        if not text:
            continue
        x0, _y0, _x1, y1 = box.bbox
        size, bold = _block_style(box)
        level = _heading_level(size, body, bold)
        item = ({"type": "heading", "level": level, "text": text} if level
                else {"type": "para", "text": text})
        pending.append((y1, x0, "text", item))

    for lt_image in images:
        x0, _y0, _x1, y1 = lt_image.bbox
        pending.append((y1, x0, "image", lt_image))

    pending.sort(key=lambda it: (-it[0], it[1]))

    blocks = []
    for _top, _x, kind, payload in pending:
        if kind != "image":
            blocks.append(payload)
            continue
        if not save_images:
            blocks.append({"type": "para", "text": "[图片]"})
            continue
        got = _resolve_image(payload, renderer, page_no)
        if got is None:
            parallel_utils.log("[PDF] 跳过无法提取或渲染的图片")
            continue
        blob, ext = got
        state["img"] += 1
        name = f"image_{state['img']}{ext or _image_ext(blob)}"
        img_path = images_dir / name
        try:
            img_path.write_bytes(blob)
        except OSError as e:
            parallel_utils.log(f"[PDF] 图片落盘失败（{name}）：{e}")
            continue
        blocks.append({
            "type": "image",
            "idx": state["img"],
            "rel": f"{img_rel}/{name}",
            "desc": describer.describe(img_path, blob),
        })

    if not blocks:
        blocks.append({"type": "para", "text": EMPTY_PAGE_TEXT})
    return blocks


# ---------------------------------------------------------------- 主流程

def _make_renderer(pdf_path, page_count):
    """按需创建 pdfium 渲染器（仅知识库重量级解析用）。

    渲染器不可用（未安装 pypdfium2 / 加载失败 / 与 pdfminer 页数不一致）时返回
    None，调用方退回「仅文字 + 可解码图片」的降级路径，不影响整篇解析。
    """
    try:
        from sources.docproc.pdf_render import PdfRenderer
        renderer = PdfRenderer(pdf_path)
    except Exception as e:
        parallel_utils.log(f"[{Path(pdf_path).stem}] 图形渲染不可用"
                           f"（{type(e).__name__}: {e}），仅输出文字与可解码图片")
        return None
    try:
        if renderer.page_count() != page_count:
            parallel_utils.log(f"[{Path(pdf_path).stem}] pdfium 页数"
                               f"({renderer.page_count()})与 pdfminer({page_count})"
                               f"不一致，停用图形渲染")
            renderer.close()
            return None
    except Exception:
        renderer.close()
        return None
    return renderer


def _convert(pdf_path, out_dir, images_root, save_images, translate,
             progress=None, out_stem=None):
    """解析 PDF 为分页 md，返回 (输出路径列表, 失败页序号列表)。

    progress(frac)：可选进度回调（0~1），每页完成（含该页图片处理与翻译）
    后按页推进，供上传链路把解析/翻译耗时折算进进度条。
    out_stem：产物 stem（默认取源文件名 stem）；知识库重建传入带扩展名的
    stem（如 a_pdf），避免 a.docx / a.pdf 同名时互相覆盖。
    """
    pdf_path = Path(pdf_path)
    _require_pdf(pdf_path)
    stem = pdf_path.stem
    emit_stem = out_stem or stem

    src_dir = Path(out_dir) if out_dir else SOURCE_DIR
    src_dir.mkdir(parents=True, exist_ok=True)
    # 清理该文档的旧分页文件，避免页数变少时残留（glob 含 stem，不动其他文档）；
    # out_stem 带扩展名时顺带清理旧版本的无扩展名产物（迁移兼容）
    for old in src_dir.glob(f"{emit_stem}_page_*.md"):
        old.unlink()
    if emit_stem != stem:
        for old in src_dir.glob(f"{stem}_page_*.md"):
            old.unlink()

    page_count = _count_pages(pdf_path)
    if page_count <= 0:
        raise RuntimeError(f"PDF 没有可解析的页面：{pdf_path.name}")

    renderer = None
    translator = None
    if save_images:
        images_dir = (Path(images_root) if images_root else IMAGES_ROOT) / emit_stem
        images_dir.mkdir(parents=True, exist_ok=True)
        img_rel = os.path.relpath(images_dir, src_dir)
        describer = get_image_describer()
        # 矢量图形与无法解码的扫描页图片，按需用 pdfium 渲染兜底
        renderer = _make_renderer(pdf_path, page_count)
        parallel_utils.log(f"[{stem}] 解析 PDF（共 {page_count} 页）...")
    else:
        images_dir, img_rel, describer = src_dir, ".", None
    if translate:
        translator = get_translator()

    width = max(3, len(str(page_count)))
    out_files, failed = [], []
    state = {"img": 0}
    try:
        for i, page in enumerate(_iter_page_layouts(pdf_path), 1):
            try:
                blocks = _page_blocks(page, i, renderer, images_dir, img_rel,
                                      describer, save_images, state)
                if translator is not None:
                    word_to_md.apply_translations(blocks, translator)
                text = "\n".join(word_to_md.render_block(b) for b in blocks)
            except Exception as e:
                # 单页失败不阻断其余页：输出占位提示并记日志（失败原因可见）
                failed.append(i)
                reason = f"{type(e).__name__}: {e}"
                parallel_utils.log(f"[{stem}] 第 {i} 页解析失败：{reason}")
                text = f"[第 {i} 页解析失败：{reason}]\n"
            md_path = src_dir / f"{emit_stem}_page_{i:0{width}d}.md"
            md_path.write_text(text, encoding="utf-8")
            out_files.append(md_path)
            if progress:
                progress(i / page_count)   # 逐页推进（含图片描述与翻译耗时）
    finally:
        if renderer is not None:
            renderer.close()

    if failed:
        parallel_utils.log(
            f"[{stem}] PDF 解析完成但存在失败页：{failed}（共 {page_count} 页）")
    else:
        parallel_utils.log(f"[{stem}] 完成：{len(out_files)} 个 md 文件")
    return out_files, failed


def convert_pdf_to_md(pdf_path, out_dir=None, images_root=None, enhance=True,
                      save_images=None, translate=None, progress=None,
                      out_stem=None):
    """将单个 PDF 转为多个分页 md 文件，返回输出路径列表。

    线程安全前提：每个文档的 stem 唯一，拥有独立的 images/<stem>/ 目录和
    <stem>_page_*.md 输出文件；共享的只有图片描述器/翻译器单例（内部带锁）。

    可选目录参数（缺省走正式 Wiki 目录）：
      out_dir      md 输出目录（默认 SOURCE_DIR）
      images_root  图片根目录（默认 IMAGES_ROOT），其下按 stem 分子目录
    解析档位由 save_images / translate 两个独立开关控制（语义同
    word_to_md.convert_word_to_md）；缺省（None）时回退到 enhance 取值，
    保持既有调用点零改动。enhance=False 时跳过图片提取/落盘/LLM 描述与翻译，
    仅解析文本与表格，适合"临时文件转 md 作为上下文、即用即删"的快速场景。
    progress(frac)：可选进度回调（0~1），逐页推进（含翻译耗时）。
    out_stem：产物 stem（默认取源文件名 stem）；知识库重建传入带源扩展名的
    stem（如 a_pdf），避免 a.docx / a.pdf 同名时互相覆盖。
    """
    if save_images is None:
        save_images = enhance
    if translate is None:
        translate = enhance
    return _convert(pdf_path, out_dir, images_root, save_images, translate,
                    progress=progress, out_stem=out_stem)[0]


def process_file(file_path):
    """知识库摄入约定的单文件入口：解析为分页 md。

    存在失败页时返回 None，使 ingest 的失败清单包含该文件（不静默成功）；
    失败页仍会产出占位提示文档，其余页正常入库。
    """
    files, failed = _convert(file_path, None, None, save_images=True,
                             translate=True)
    return None if failed else files


def extract_pdf_text(path):
    """轻量纯文本抽取（供会话资产读取等复用），不含图片与表格结构。"""
    path = Path(path)
    _require_pdf(path)
    try:
        return extract_text(str(path), laparams=LAParams()) or ""
    except Exception as e:
        raise RuntimeError(f"解析 PDF 失败：{type(e).__name__}: {e}") from e


def convert_all(raw_dir=RAW_DIR):
    """并行解析目录下全部 .pdf。返回 (成功数, 失败文件名列表)。"""
    files = sorted(
        p for p in Path(raw_dir).iterdir()
        if p.suffix.lower() in SUPPORTED_EXTENSIONS and not p.name.startswith("~$")
    )
    if not files:
        print(f"未在 {raw_dir} 找到 pdf 文件")
        return 0, []

    print(f"批量解析 PDF 文档：{len(files)} 个\n")
    results = parallel_utils.run_ordered(files, convert_pdf_to_md, label="pdf")
    failed = [f.name for f, r in zip(files, results) if r is None]
    ok = len(files) - len(failed)
    print(f"===== PDF 解析结束：成功 {ok}，失败 {len(failed)} =====")
    for name in failed:
        print(f"  失败: {name}")
    return ok, failed


def main():
    arg = sys.argv[1] if len(sys.argv) > 1 else None
    if arg:
        src = Path(arg)
        if src.is_dir():
            _, failed = convert_all(src)
            sys.exit(1 if failed else 0)
        if src.suffix.lower() in SUPPORTED_EXTENSIONS:
            convert_pdf_to_md(src)
            return
        sys.exit("仅支持 .pdf 文件或包含它们的目录")
    _, failed = convert_all(RAW_DIR)
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
