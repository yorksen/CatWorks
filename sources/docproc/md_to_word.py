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
"""md_to_word.py — Markdown 文件转 Word（.docx）

资产文件导出功能的 Word 分支：将会话资产目录中的 .md 文件转换为 .docx，
供 gui_main.py 的 /api/assets/<sid>/export 接口（format=docx）调度，
也可作为命令行工具单独使用。

仅依赖 python-docx（requirements.txt 已锁定）与标准库。

支持的 Markdown 元素：
  - 标题        # ~ ######（ATX 形式，转为 Word 标题样式，黑色加粗）
  - 段落        连续行合并为同一段落，段内换行用软换行
  - 粗体/斜体   **粗体** __粗体__ *斜体* _斜体_
  - 删除线      ~~文字~~
  - 行内代码    `code`（等宽字体 + 浅灰底）
  - 超链接      [文字](url)（真实可点击链接）
  - 图片        ![alt](相对路径)（嵌入图片；缺失或网络路径时插入占位文字）
  - 无序列表    - / * / +（支持缩进嵌套）
  - 有序列表    1. / 1)（自动连续编号，支持缩进嵌套）
  - 引用块      > 文字（灰色缩进 + 左边框）
  - 代码块      ``` 围栏（等宽字体 + 浅灰底，原样保留）
  - 表格        | a | b | 管道表格（Table Grid 边框，表头加粗灰底）
  - 分隔线      --- / *** / ___
  - 转义字符    \\* \\# 等反斜杠转义

用法:
  python md_to_word.py a.md                 # 在同目录生成 a.docx
  python md_to_word.py a.md b.md -o outdir  # 批量转换到指定目录
"""

import argparse
import base64
import io
import re
import sys
from pathlib import Path

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.opc.constants import RELATIONSHIP_TYPE as RT
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import RGBColor, Inches, Pt

# 支持嵌入的图片扩展名
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp", ".tif", ".tiff"}

# 围栏语言隐藏标记（与 doc_to_md.py 约定）：导出代码块时写入一个带 w:vanish 的
# 隐藏 run，文本为 @@FENCE_LANG::<lang>@@；导入 Word 时据此还原 ```<lang>，
# 让 Mermaid 等代码块在 md→docx→md 往返后仍能被识别和渲染。
_FENCE_LANG_PREFIX = "@@FENCE_LANG::"

# Mermaid 预渲染 PNG 标记（与前端 docx-export.js 约定）：导出 docx 前，前端把
# 每个 mermaid 代码块渲染成 PNG，并在该围栏前插入一行标记携带 PNG dataURL。
# 后端遇到 ```mermaid 围栏时取走标记：嵌入图片 + 源码整块隐藏（w:vanish），
# Word 中只见图；doc_to_md 往返时经 @@FENCE_LANG 标记仍还原 ```mermaid。
_MERMAID_PNG_RE = re.compile(r"^@@MERMAID_PNG::(.+)@@\s*$")
# dataURL 中 base64 载荷部分
_DATAURL_RE = re.compile(r"^data:image/(png|jpeg|jpg|gif|bmp|webp);base64,(.+)$",
                         re.IGNORECASE)

# 标题字号（磅），H1 ~ H6
HEADING_SIZES = {1: 18, 2: 16, 3: 14, 4: 13, 5: 12, 6: 12}

# 行内元素分词：顺序敏感（粗斜体先于粗体，粗体先于斜体，链接整体匹配）
_INLINE_RE = re.compile(
    r"!\[[^\]]*\]\([^)\s]+(?:\s+\"[^\"]*\")?\)"   # 行内图片（降级为文字）
    r"|\[[^\]]+\]\([^)\s]+(?:\s+\"[^\"]*\")?\)"   # 超链接
    r"|\*\*\*[^*]+\*\*\*"                          # ***粗斜体***
    r"|___[^_]+___"                                # ___粗斜体___
    r"|\*\*[^*]+\*\*"                              # **粗体**
    r"|__[^_]+__"                                  # __粗体__
    r"|~~[^~]+~~"                                  # ~~删除线~~
    r"|`[^`]+`"                                    # `行内代码`
    r"|\*[^*\n]+\*"                                # *斜体*
    r"|_[^_\n]+_"                                  # _斜体_
)
_LINK_RE = re.compile(r"^\[([^\]]+)\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)$")
_IMAGE_RE = re.compile(r"^!\[([^\]]*)\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)$")
_ESCAPE_RE = re.compile(r"\\([\\`*_{}\[\]()#+\-.!>~|])")

# 反斜杠转义保护：解析前把 \X 替换为私有区占位符，避免转义字符被当作
# Markdown 标记匹配；解析后再还原为原字符。
_ESCAPABLE = "\\`*_{}[]()#+-.!>~|"
_ESC_MAP = {c: chr(0xE000 + i) for i, c in enumerate(_ESCAPABLE)}
_REV_ESC_MAP = {v: k for k, v in _ESC_MAP.items()}
_ESCAPE_PAIR_RE = re.compile(r"\\(\\|[`*_{}\[\]()#+\-.!>~|])")


def _protect_escapes(text):
    return _ESCAPE_PAIR_RE.sub(lambda m: _ESC_MAP[m.group(1)], text)


def _restore_escapes(text):
    return "".join(_REV_ESC_MAP.get(ch, ch) for ch in text)


def _unescape(text):
    """去掉 Markdown 反斜杠转义的反斜杠，保留原字符。"""
    return _ESCAPE_RE.sub(lambda m: m.group(1), text)

_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
_HR_RE = re.compile(r"^\s*([-*_])(?:\s*\1){2,}\s*$")
_BULLET_RE = re.compile(r"^(\s*)[-*+]\s+(.*\S)\s*$")
_ORDERED_RE = re.compile(r"^(\s*)\d+[.)]\s+(.*\S)\s*$")
_QUOTE_RE = re.compile(r"^(>\s?)(.*)$")
_FENCE_RE = re.compile(r"^\s*```(.*)$")
_TABLE_SEP_CELL_RE = re.compile(r"^\s*:?-{1,}:?\s*$")


# ---------------------------------------------------------------- 低层辅助

def _unescape(text):
    """去掉 Markdown 反斜杠转义的反斜杠，保留原字符。"""
    return _ESCAPE_RE.sub(lambda m: m.group(1), text)


def _shade_paragraph(paragraph, fill):
    """给段落加底纹（fill 为十六进制颜色，如 F5F5F5）。"""
    p_pr = paragraph._p.get_or_add_pPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), fill)
    p_pr.append(shd)


def _shade_run(run, fill):
    """给 run（行内代码）加底纹。"""
    r_pr = run._r.get_or_add_rPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), fill)
    r_pr.append(shd)


def _hide_run(run):
    """把 run 标记为 Word 隐藏文字（w:vanish）。

    按 CT_RPr 的元素顺序，将 w:vanish 插到 w:sz 之前（rFonts 等更早，
    sz/szCs 更晚），避免出现 schema 顺序错误。
    """
    rpr = run._r.get_or_add_rPr()
    if rpr.find(qn("w:vanish")) is not None:
        return
    vanish = OxmlElement("w:vanish")
    anchor = rpr.find(qn("w:sz"))
    if anchor is not None:
        anchor.addprevious(vanish)
    else:
        rpr.append(vanish)


def _left_border(paragraph, color="BFBFBF", size="18"):
    """给段落加左边框（引用块样式）。"""
    p_pr = paragraph._p.get_or_add_pPr()
    p_bdr = p_pr.find(qn("w:pBdr"))
    if p_bdr is None:
        p_bdr = OxmlElement("w:pBdr")
        p_pr.append(p_bdr)
    left = OxmlElement("w:left")
    left.set(qn("w:val"), "single")
    left.set(qn("w:sz"), size)
    left.set(qn("w:space"), "8")
    left.set(qn("w:color"), color)
    p_bdr.append(left)


def _add_hyperlink(paragraph, url, text):
    """在段落中插入真实超链接（蓝色下划线，可 Ctrl/Cmd 点击）。"""
    r_id = paragraph.part.relate_to(url, RT.HYPERLINK, is_external=True)
    hyperlink = OxmlElement("w:hyperlink")
    hyperlink.set(qn("r:id"), r_id)

    new_run = OxmlElement("w:r")
    r_pr = OxmlElement("w:rPr")
    color = OxmlElement("w:color")
    color.set(qn("w:val"), "0563C1")
    r_pr.append(color)
    underline = OxmlElement("w:u")
    underline.set(qn("w:val"), "single")
    r_pr.append(underline)
    new_run.append(r_pr)

    t = OxmlElement("w:t")
    t.set(qn("xml:space"), "preserve")
    t.text = text
    new_run.append(t)
    hyperlink.append(new_run)
    paragraph._p.append(hyperlink)


def add_inline(paragraph, text, gray=False):
    """把一段含行内 Markdown 的文本解析为多个 run 追加到段落。

    支持：粗体 / 斜体 / 粗斜体 / 删除线 / 行内代码 / 超链接 /
    行内图片（降级文字）/ 反斜杠转义。
    """
    # 先保护 \X 转义，使其不参与标记匹配
    protected = _protect_escapes(text)
    pos = 0

    def plain(seg):
        run = paragraph.add_run(_restore_escapes(seg))
        if gray:
            run.font.color.rgb = RGBColor(0x80, 0x80, 0x80)

    for m in _INLINE_RE.finditer(protected):
        if m.start() > pos:
            plain(protected[pos:m.start()])
        token = m.group(0)

        # 单词内部的下划线不当作强调（如 snake_case、a_b c_d）
        if token.startswith("_"):
            before = protected[m.start() - 1] if m.start() > 0 else " "
            after = protected[m.end()] if m.end() < len(protected) else " "
            if before.isalnum() or after.isalnum():
                plain(token)
                pos = m.end()
                continue

        img = _IMAGE_RE.match(token)
        if img:
            # 段落中间无法插图，降级为占位文字
            alt = _restore_escapes(img.group(1)) or img.group(2)
            run = paragraph.add_run(f"[图片：{_restore_escapes(alt)}]")
            run.font.color.rgb = RGBColor(0x80, 0x80, 0x80)
            run.italic = True
            pos = m.end()
            continue

        link = _LINK_RE.match(token)
        if link:
            label = _restore_escapes(link.group(1))
            url = _restore_escapes(link.group(2))
            try:
                _add_hyperlink(paragraph, url, label)
            except Exception:
                # 非法 URL 等异常：降级为纯文本
                run = paragraph.add_run(label)
                run.font.color.rgb = RGBColor(0x05, 0x63, 0xC1)
                run.underline = True
            pos = m.end()
            continue

        if token.startswith(("***", "___")):
            run = paragraph.add_run(_restore_escapes(token[3:-3]))
            run.bold = True
            run.italic = True
        elif token.startswith(("**", "__")):
            run = paragraph.add_run(_restore_escapes(token[2:-2]))
            run.bold = True
        elif token.startswith("~~"):
            run = paragraph.add_run(_restore_escapes(token[2:-2]))
            run.font.strike = True
        elif token.startswith("`"):
            run = paragraph.add_run(_restore_escapes(token[1:-1]))
            run.font.name = "Consolas"
            run.font.size = Pt(10.5)
            _shade_run(run, "F2F2F2")
        else:  # *斜体* 或 _斜体_
            run = paragraph.add_run(_restore_escapes(token[1:-1]))
            run.italic = True
        pos = m.end()

    if pos < len(protected):
        plain(protected[pos:])


# ---------------------------------------------------------------- 块级元素

def _add_heading(doc, level, text):
    # 直接套用 Heading N 样式（保留 Word 大纲导航），内容走行内解析
    p = doc.add_paragraph(style=f"Heading {min(level, 6)}")
    add_inline(p, text)
    size = HEADING_SIZES.get(level, 12)
    for r in p.runs:
        r.font.size = Pt(size)
        r.font.color.rgb = RGBColor(0x1A, 0x1A, 0x1A)  # 覆盖默认蓝色
        r.bold = True
    return p


def _add_code_block(doc, lines, lang=""):
    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(4)
    p.paragraph_format.space_after = Pt(4)
    p.paragraph_format.left_indent = Inches(0.15)
    _shade_paragraph(p, "F5F5F5")
    # 围栏语言：写入带 w:vanish 的隐藏标记 run，供 doc_to_md 还原 ```<lang>
    # （mermaid 围栏据此在往返后仍被识别并渲染成图）
    if lang:
        marker = p.add_run(f"{_FENCE_LANG_PREFIX}{lang}@@")
        marker.font.name = "Consolas"
        marker.font.size = Pt(9.5)
        _hide_run(marker)
    for i, line in enumerate(lines):
        run = p.add_run()
        if line:
            run.text = line
        run.font.name = "Consolas"
        run.font.size = Pt(9.5)
        # 等宽字体同时设置东亚字体，避免中文回退导致错位
        r_pr = run._r.get_or_add_rPr()
        r_fonts = r_pr.find(qn("w:rFonts"))
        if r_fonts is None:
            r_fonts = OxmlElement("w:rFonts")
            r_pr.append(r_fonts)
        r_fonts.set(qn("w:eastAsia"), "Consolas")
        if i:
            # 换行插到 rPr 之后、文本之前。注意 Run.text 的 setter 会清空 run
            # 内已有内容，故必须先设文本、再插入 w:br，否则换行会被删除。
            r_pr.addnext(OxmlElement("w:br"))


def _add_mermaid_block(doc, lines, png_bytes):
    """前端预渲染成功的 Mermaid 块：嵌入 PNG 图，源码整块隐藏写入。

    源码 runs 全部加 w:vanish（Word 中不可见），并写入 @@FENCE_LANG::mermaid@@
    隐藏标记，doc_to_md 导入时可完整还原 ```mermaid 代码块（双向往返）。
    嵌图失败时降级为普通可见代码块。
    """
    if _embed_png_bytes(doc, png_bytes):
        p = doc.add_paragraph()
        p.paragraph_format.space_before = Pt(4)
        p.paragraph_format.space_after = Pt(4)
        p.paragraph_format.left_indent = Inches(0.15)
        marker = p.add_run(f"{_FENCE_LANG_PREFIX}mermaid@@")
        marker.font.name = "Consolas"
        marker.font.size = Pt(9.5)
        _hide_run(marker)
        for i, line in enumerate(lines):
            run = p.add_run()
            if line:
                run.text = line
            run.font.name = "Consolas"
            run.font.size = Pt(9.5)
            r_pr = run._r.get_or_add_rPr()
            r_fonts = r_pr.find(qn("w:rFonts"))
            if r_fonts is None:
                r_fonts = OxmlElement("w:rFonts")
                r_pr.append(r_fonts)
            r_fonts.set(qn("w:eastAsia"), "Consolas")
            _hide_run(run)
            if i:
                r_pr.addnext(OxmlElement("w:br"))
    else:
        _add_code_block(doc, lines, "mermaid")


def _add_quote(doc, level, text):
    p = doc.add_paragraph()
    p.paragraph_format.left_indent = Inches(0.3 + 0.25 * (level - 1))
    p.paragraph_format.space_before = Pt(2)
    p.paragraph_format.space_after = Pt(2)
    _left_border(p)
    _shade_paragraph(p, "FAFAFA")
    add_inline(p, text, gray=True)


def _add_hr(doc):
    p = doc.add_paragraph()
    p_pr = p._p.get_or_add_pPr()
    p_bdr = OxmlElement("w:pBdr")
    bottom = OxmlElement("w:bottom")
    bottom.set(qn("w:val"), "single")
    bottom.set(qn("w:sz"), "6")
    bottom.set(qn("w:space"), "1")
    bottom.set(qn("w:color"), "BFBFBF")
    p_bdr.append(bottom)
    p_pr.append(p_bdr)


def _add_list_item(doc, level, ordered, number, text):
    p = doc.add_paragraph()
    p.paragraph_format.left_indent = Inches(0.3 * (level + 1))
    p.paragraph_format.space_before = Pt(0)
    p.paragraph_format.space_after = Pt(2)
    prefix = f"{number}. " if ordered else "- "
    marker = p.add_run(prefix)
    if ordered:
        marker.bold = False
    add_inline(p, text)


def _split_table_row(line):
    """解析一行管道表格为单元格列表（允许首尾没有竖线）。"""
    line = line.strip()
    if line.startswith("|"):
        line = line[1:]
    if line.endswith("|"):
        line = line[:-1]
    # 表格单元格内一般不会出现转义竖线；做简单支持 \|
    cells, cur, escaped = [], [], False
    for ch in line:
        if escaped:
            cur.append(ch if ch == "|" else "\\" + ch)
            escaped = False
        elif ch == "\\":
            escaped = True
        elif ch == "|":
            cells.append("".join(cur).strip())
            cur = []
        else:
            cur.append(ch)
    cells.append("".join(cur).strip())
    return cells


def _is_table_sep(line):
    cells = _split_table_row(line)
    return bool(cells) and all(_TABLE_SEP_CELL_RE.match(c) for c in cells) and \
        all("-" in c for c in cells)


def _shade_cell(cell, fill):
    tc_pr = cell._tc.get_or_add_tcPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), fill)
    tc_pr.append(shd)


def _add_table(doc, rows):
    """rows: 二维列表，第一行为表头。"""
    n_cols = max(len(r) for r in rows)
    table = doc.add_table(rows=len(rows), cols=n_cols)
    try:
        table.style = "Table Grid"
    except KeyError:
        pass  # 模板缺少该样式时退化为无边框表
    table.autofit = True
    for i, row in enumerate(rows):
        for j in range(n_cols):
            cell = table.cell(i, j)
            cell.text = ""
            p = cell.paragraphs[0]
            add_inline(p, row[j] if j < len(row) else "")
            if i == 0:
                for r in p.runs:
                    r.bold = True
                _shade_cell(cell, "EFEFEF")
    doc.add_paragraph()  # 表格后留空行，与正文隔开


def _resolve_image(source_dir, src):
    """解析图片路径：仅嵌入资产目录内的本地图片；网络/越界/缺失返回 None。"""
    if re.match(r"^(https?|data|ftp):", src, re.IGNORECASE):
        return None
    if source_dir is None:
        return None
    candidate = (Path(source_dir) / src).resolve()
    try:
        candidate.relative_to(Path(source_dir).resolve())
    except ValueError:
        return None  # 路径穿越，拒绝嵌入
    if candidate.is_file() and candidate.suffix.lower() in IMAGE_SUFFIXES:
        return candidate
    return None


def _png_pixel_width(data):
    """读取 PNG IHDR 的像素宽度，解析失败返回 None。"""
    if len(data) < 24 or data[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    return int.from_bytes(data[16:20], "big")


def _embed_png_bytes(doc, png_bytes):
    """居中嵌入 PNG 字节，返回是否成功。

    宽度按前端 2x 渲染分辨率（192 dpi）换算，并限制在 1.5~6 英寸。
    """
    try:
        px_w = _png_pixel_width(png_bytes) or 0
        width = Inches(min(6.0, max(1.5, px_w / 192))) if px_w else Inches(6.0)
        p = doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p.add_run().add_picture(io.BytesIO(png_bytes), width=width)
        return True
    except Exception:
        return False


def _add_image(doc, alt, src, source_dir):
    dm = _DATAURL_RE.match(src)
    if dm:
        # 内联 dataURL 图片（含前端预渲染的 Mermaid PNG）：解码后直接嵌入
        try:
            png = base64.b64decode(dm.group(2))
        except Exception:
            png = None
        if png and _embed_png_bytes(doc, png):
            return  # dataURL 无需图片说明行
    image_path = _resolve_image(source_dir, src)
    if image_path is not None:
        try:
            p = doc.add_paragraph()
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            run = p.add_run()
            run.add_picture(str(image_path), width=Inches(6.0))
            if alt:
                cap = doc.add_paragraph()
                cap.alignment = WD_ALIGN_PARAGRAPH.CENTER
                r = cap.add_run(_unescape(alt))
                r.font.size = Pt(9)
                r.font.color.rgb = RGBColor(0x80, 0x80, 0x80)
            return
        except Exception:
            pass  # 图片损坏等：降级为占位文字
    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    label = alt or src
    run = p.add_run(f"[图片缺失：{_unescape(label)}]")
    run.italic = True
    run.font.color.rgb = RGBColor(0x80, 0x80, 0x80)


# ---------------------------------------------------------------- 主解析

def _list_indent(leading_spaces):
    """前导空格数 → 列表层级（2 空格与 4 空格缩进都视为一级）。"""
    return max(0, (len(leading_spaces) + 2) // 4) if leading_spaces else 0


def convert_md_text(md_text, out, source_dir=None, title=None):
    """将 Markdown 文本转换为 docx。

    参数:
      md_text     Markdown 字符串
      out         docx 输出路径（str/Path）或可写文件对象（如 BytesIO）
      source_dir  md 文件所在目录，用于解析相对路径图片；纯文本可传 None
      title       可选文档标题（写在正文最前面，作为一级标题）
    """
    doc = Document()
    # 正文默认字号与行距，兼顾中英文可读性
    normal = doc.styles["Normal"]
    normal.font.size = Pt(11)

    if title:
        _add_heading(doc, 1, title)

    lines = md_text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    i = 0
    n = len(lines)

    para_buf = []          # 待输出普通段落的连续行
    ordered_counters = {}  # 各层级有序列表计数；遇空行/其他块时重置
    pending_mermaid_png = None  # @@MERMAID_PNG:: 标记携带的 dataURL（紧跟 mermaid 围栏）

    def flush_para():
        nonlocal para_buf
        if para_buf:
            p = doc.add_paragraph()
            for j, line in enumerate(para_buf):
                if j:
                    p.add_run().add_break()  # 段内软换行
                add_inline(p, line)
            para_buf = []

    def reset_list():
        ordered_counters.clear()

    while i < n:
        raw = lines[i]
        line = raw.rstrip()

        # Mermaid 预渲染 PNG 标记行（前端导出时注入）：取走 dataURL，
        # 供紧随其后的 ```mermaid 围栏嵌入图片
        m_png = _MERMAID_PNG_RE.match(line.strip())
        if m_png:
            flush_para()
            reset_list()
            pending_mermaid_png = m_png.group(1).strip()
            i += 1
            continue

        # 围栏代码块：原样收集到结束围栏
        fence = _FENCE_RE.match(line)
        if fence:
            flush_para()
            reset_list()
            # info 串首个 token 即围栏语言（mermaid / python …），写入隐藏标记
            # run，供导入 Word 时还原 ```<lang>，保证 Mermaid 往返后仍渲染成图
            info = fence.group(1).strip()
            code_lang = info.split()[0] if info else ""
            code_lines = []
            i += 1
            while i < n and not _FENCE_RE.match(lines[i].rstrip()):
                code_lines.append(lines[i].rstrip())
                i += 1
            i += 1  # 跳过结束围栏（文件结束时也无妨）
            dm = _DATAURL_RE.match(pending_mermaid_png or "")
            if code_lang.lower() == "mermaid" and dm:
                # 有前端预渲染结果：嵌图 + 隐藏源码；否则按普通代码块输出
                try:
                    png = base64.b64decode(dm.group(2))
                except Exception:
                    png = None
                if png:
                    _add_mermaid_block(doc, code_lines, png)
                else:
                    _add_code_block(doc, code_lines, code_lang)
            else:
                _add_code_block(doc, code_lines, code_lang)
            pending_mermaid_png = None
            continue

        # 标记后未紧跟 mermaid 围栏：丢弃，避免串位
        pending_mermaid_png = None

        # 空行：段落与列表的分隔
        if not line.strip():
            flush_para()
            reset_list()
            i += 1
            continue

        # 标题
        m = _HEADING_RE.match(line)
        if m:
            flush_para()
            reset_list()
            _add_heading(doc, len(m.group(1)), m.group(2).strip())
            i += 1
            continue

        # 分隔线
        if _HR_RE.match(line):
            flush_para()
            reset_list()
            _add_hr(doc)
            i += 1
            continue

        # 图片独占一行
        m = _IMAGE_RE.match(line.strip())
        if m:
            flush_para()
            reset_list()
            _add_image(doc, m.group(1).strip(), m.group(2).strip(), source_dir)
            i += 1
            continue

        # 引用块
        m = _QUOTE_RE.match(line)
        if m:
            flush_para()
            reset_list()
            rest = line
            level = 0
            while rest.startswith(">"):
                level += 1
                rest = rest[1:]
                if rest.startswith(" "):
                    rest = rest[1:]
            _add_quote(doc, max(1, level), rest.strip())
            i += 1
            continue

        # 管道表格：当前行像表格行且下一行为分隔行
        if "|" in line and i + 1 < n and _is_table_sep(lines[i + 1].strip()):
            flush_para()
            reset_list()
            header = _split_table_row(line)
            i += 2  # 跳过表头与分隔行
            body = []
            while i < n and "|" in lines[i] and lines[i].strip():
                body.append(_split_table_row(lines[i].strip()))
                i += 1
            _add_table(doc, [header] + body)
            continue

        # 列表项
        mb = _BULLET_RE.match(line)
        mo = _ORDERED_RE.match(line)
        if mb or mo:
            flush_para()
            mm = mb or mo
            ordered = mo is not None
            level = _list_indent(mm.group(1).replace("\t", "    "))
            # 回到更浅层：清掉更深层的编号
            for lv in [k for k in ordered_counters if k > level]:
                ordered_counters.pop(lv, None)
            if ordered:
                ordered_counters[level] = ordered_counters.get(level, 0) + 1
                number = ordered_counters[level]
            else:
                number = None
            _add_list_item(doc, level, ordered, number, mm.group(2).strip())
            i += 1
            continue

        # 普通文本行：累积到段落缓冲（连续行用软换行连接）
        para_buf.append(line.strip())
        i += 1

    flush_para()
    doc.save(out)


def convert_md_file(md_path, docx_path=None):
    """将单个 .md 文件转换为同名 .docx。

    返回生成的 docx 路径（Path）。docx_path 既可指定文件路径，也可指定
    输出目录（目录时沿用 md 的 stem 命名）。
    """
    md_path = Path(md_path)
    if md_path.suffix.lower() != ".md":
        raise ValueError(f"仅支持 .md 文件：{md_path.name}")
    text = md_path.read_text(encoding="utf-8", errors="replace")

    if docx_path is None:
        out_path = md_path.with_suffix(".docx")
    else:
        out_path = Path(docx_path)
        if out_path.is_dir():
            out_path = out_path / (md_path.stem + ".docx")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    convert_md_text(text, str(out_path), source_dir=md_path.parent)
    return out_path


def main():
    parser = argparse.ArgumentParser(description="Markdown 转 Word（.docx）")
    parser.add_argument("md_files", nargs="+", help="一个或多个 .md 文件")
    parser.add_argument("-o", "--outdir", default=None, help="输出目录（默认与 md 同目录）")
    args = parser.parse_args()

    outdir = Path(args.outdir) if args.outdir else None
    if outdir:
        outdir.mkdir(parents=True, exist_ok=True)

    ok, failed = 0, []
    for name in args.md_files:
        src = Path(name)
        if not src.is_file():
            print(f"[失败] 文件不存在：{name}")
            failed.append(name)
            continue
        try:
            out = convert_md_file(src, outdir)
            print(f"[完成] {src} -> {out}")
            ok += 1
        except Exception as e:
            print(f"[失败] {name}：{type(e).__name__}: {e}")
            failed.append(name)
    print(f"转换结束：成功 {ok}，失败 {len(failed)}")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
