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
"""test_md_to_word.py — md_to_word（Markdown → docx 导出）测试

覆盖 specs/文档解析与格式转换.md 第 6 节的验收标准：
- 标题字号 H1=18pt 至 H6=12pt、颜色 #1A1A1A
- 表格 Table Grid 样式、表头底纹 EFEFEF
- 代码块 Consolas 9.5pt、底纹 F5F5F5、@@FENCE_LANG:: 隐藏语言标记
- Mermaid：@@MERMAID_PNG::<dataURL>@@ 预渲染 PNG 嵌入（192dpi，宽 1.5~6 英寸），
  源码整块隐藏；无预渲染结果时降级为可见代码块
- 文中图片缺失时插入 [图片缺失：...] 占位而非报错
- 超链接颜色 0563C1
- 附加：docx → md 往返（经 doc_to_md 还原 ```mermaid 围栏）

全部本地完成：python-docx 生成并回读 docx 验证，无网络/外部工具。
"""

import base64
import io
import struct
import zlib

import pytest
from docx import Document
from docx.oxml.ns import qn
from docx.shared import Pt

from sources.docproc import doc_to_md
from sources.docproc import md_to_word


# ---- 测试辅助 ----

def make_png(width=100, height=50):
    """生成指定像素尺寸的合法 PNG。"""

    def chunk(typ, data):
        return (struct.pack(">I", len(data)) + typ + data
                + struct.pack(">I", zlib.crc32(typ + data) & 0xffffffff))

    raw = b"".join(b"\x00" + b"\xee\xee\xee" * width for _ in range(height))
    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw))
            + chunk(b"IEND", b""))


def to_docx(md_text, tmp_path, source_dir=None, name="out.docx"):
    out = tmp_path / name
    md_to_word.convert_md_text(md_text, str(out), source_dir=source_dir)
    return Document(str(out))


def run_is_hidden(run):
    return run._r.find(qn("w:rPr")) is not None and \
        run._r.find(qn("w:rPr")).find(qn("w:vanish")) is not None


def para_shading(para):
    shd = para._p.find(qn("w:pPr")).find(qn("w:shd")) \
        if para._p.find(qn("w:pPr")) is not None else None
    return shd.get(qn("w:fill")) if shd is not None else None


def visible_text(doc):
    """拼接全部未隐藏 run 的文本（隐藏源码不应出现在可见文字里）。"""
    parts = []
    for para in doc.paragraphs:
        for r in para.runs:
            if not run_is_hidden(r):
                parts.append(r.text)
    return "\n".join(parts)


# ---- 标题 ----

class TestHeadings:
    @pytest.mark.parametrize("level,size", [(1, 18), (2, 16), (3, 14),
                                            (4, 13), (5, 12), (6, 12)])
    def test_heading_sizes_and_color(self, tmp_path, level, size):
        doc = to_docx("#" * level + " 标题文字", tmp_path)
        para = doc.paragraphs[0]
        assert para.style.name == f"Heading {level}"
        for r in para.runs:
            assert r.font.size == Pt(size)               # 字号符合第 6 节
            assert str(r.font.color.rgb) == "1A1A1A"     # 覆盖默认蓝色
            assert r.bold is True

    def test_optional_title_prepended_as_h1(self, tmp_path):
        out = tmp_path / "t.docx"
        md_to_word.convert_md_text("正文", str(out), title="文档标题")
        doc = Document(str(out))
        assert doc.paragraphs[0].style.name == "Heading 1"
        assert doc.paragraphs[0].runs[0].text == "文档标题"


# ---- 表格 ----

class TestTable:
    def test_grid_style_and_header_shading(self, tmp_path):
        md = "| 名称 | 数量 |\n| --- | --- |\n| 苹果 | 3 |\n"
        doc = to_docx(md, tmp_path)
        table = doc.tables[0]
        assert table.style.name == "Table Grid"
        header_cell = table.cell(0, 0)
        shd = header_cell._tc.find(qn("w:tcPr")).find(qn("w:shd"))
        assert shd.get(qn("w:fill")) == "EFEFEF"          # 表头底纹
        assert all(r.bold for r in header_cell.paragraphs[0].runs)
        assert table.cell(1, 0).text == "苹果"
        body_shd = table.cell(1, 0)._tc.find(qn("w:tcPr")).find(qn("w:shd"))
        assert body_shd is None                           # 数据行无底纹


# ---- 代码块 ----

class TestCodeBlock:
    def test_code_block_style_and_hidden_lang_marker(self, tmp_path):
        doc = to_docx("```python\nprint(1)\n```", tmp_path)
        para = doc.paragraphs[0]
        assert para_shading(para) == "F5F5F5"             # 段落底纹
        marker = para.runs[0]
        assert marker.text == "@@FENCE_LANG::python@@"    # 语言隐藏标记
        assert run_is_hidden(marker)
        assert marker.font.name == "Consolas"
        assert marker.font.size == Pt(9.5)
        code_run = para.runs[1]
        assert code_run.text == "print(1)"
        assert code_run.font.name == "Consolas"
        assert code_run.font.size == Pt(9.5)
        assert not run_is_hidden(code_run)                # 源码可见

    def test_fence_without_lang_has_no_marker(self, tmp_path):
        doc = to_docx("```\nplain\n```", tmp_path)
        para = doc.paragraphs[0]
        assert all("@@FENCE_LANG" not in r.text for r in para.runs)


# ---- Mermaid ----

class TestMermaid:
    MERMAID_MD = "@@MERMAID_PNG::{data_url}@@\n```mermaid\ngraph TD\nA-->B\n```\n"

    def _md_with_png(self, width=1000):
        data_url = "data:image/png;base64," + \
            base64.b64encode(make_png(width=width)).decode("ascii")
        return self.MERMAID_MD.format(data_url=data_url)

    def test_prerendered_png_embedded_and_source_hidden(self, tmp_path):
        doc = to_docx(self._md_with_png(), tmp_path)
        assert len(doc.inline_shapes) == 1                # PNG 已嵌入
        assert "graph TD" not in visible_text(doc)         # 源码整块隐藏
        # 隐藏源码仍在文档中（供 doc_to_md 往返还原）
        all_text = "".join(r.text for p in doc.paragraphs for r in p.runs)
        assert "graph TD" in all_text
        assert "@@FENCE_LANG::mermaid@@" in all_text

    def test_png_width_clamped_to_1_5_6_inches(self, tmp_path):
        # 1000px / 192dpi ≈ 5.2 英寸，落在 1.5~6 区间
        doc = to_docx(self._md_with_png(1000), tmp_path)
        width_in = doc.inline_shapes[0].width / 914400
        assert 1.5 <= width_in <= 6.0
        # 极宽图（4000px → 20.8in）应被钳到 6 英寸
        doc2 = to_docx(self._md_with_png(4000), tmp_path, name="w.docx")
        assert doc2.inline_shapes[0].width / 914400 == pytest.approx(6.0)

    def test_mermaid_without_png_falls_back_to_visible_code(self, tmp_path):
        doc = to_docx("```mermaid\ngraph TD\nA-->B\n```", tmp_path)
        assert len(doc.inline_shapes) == 0                # 无图可嵌
        assert "graph TD" in visible_text(doc)             # 降级为可见代码块
        all_text = "".join(r.text for p in doc.paragraphs for r in p.runs)
        assert "@@FENCE_LANG::mermaid@@" in all_text       # 语言标记仍在

    def test_roundtrip_mermaid_restored_by_doc_to_md(self, tmp_path):
        """md → docx → md 往返：```mermaid 围栏经隐藏标记完整还原。"""
        out = tmp_path / "rt.docx"
        md_to_word.convert_md_text(self._md_with_png(), str(out))
        md_back = doc_to_md.convert_docx_to_md(str(out))
        assert "```mermaid" in md_back
        assert "graph TD" in md_back and "A-->B" in md_back


# ---- 图片 ----

class TestImages:
    def test_missing_image_inserts_placeholder(self, tmp_path):
        doc = to_docx("![示意图](no/such.png)", tmp_path, source_dir=tmp_path)
        text = visible_text(doc)
        assert "[图片缺失：示意图]" in text                  # 占位而非报错
        assert len(doc.inline_shapes) == 0

    def test_local_image_embedded_with_caption(self, tmp_path):
        (tmp_path / "cat.png").write_bytes(make_png())
        doc = to_docx("![猫](cat.png)", tmp_path, source_dir=tmp_path)
        assert len(doc.inline_shapes) == 1
        assert "猫" in visible_text(doc)                   # 图片说明

    def test_path_traversal_rejected(self, tmp_path):
        """引用资产目录之外的图片按缺失处理，拒绝路径穿越。"""
        outside = tmp_path / "secret.png"
        outside.write_bytes(make_png())
        sub = tmp_path / "sub"
        sub.mkdir()
        doc = to_docx("![x](../secret.png)", tmp_path, source_dir=sub)
        assert len(doc.inline_shapes) == 0
        assert "[图片缺失：x]" in visible_text(doc)

    def test_remote_image_not_embedded(self, tmp_path):
        doc = to_docx("![网图](https://a.com/x.png)", tmp_path, source_dir=tmp_path)
        assert len(doc.inline_shapes) == 0
        assert "[图片缺失：网图]" in visible_text(doc)

    def test_dataurl_image_embedded(self, tmp_path):
        data_url = "data:image/png;base64," + \
            base64.b64encode(make_png()).decode("ascii")
        doc = to_docx(f"![内联]({data_url})", tmp_path)
        assert len(doc.inline_shapes) == 1


# ---- 超链接 ----

class TestHyperlink:
    def test_link_color_and_target(self, tmp_path):
        doc = to_docx("参见[示例站](https://example.com)链接", tmp_path)
        para = doc.paragraphs[0]
        hyperlinks = para._p.findall(qn("w:hyperlink"))
        assert len(hyperlinks) == 1
        run = hyperlinks[0].find(qn("w:r"))
        color = run.find(qn("w:rPr")).find(qn("w:color"))
        assert color.get(qn("w:val")) == "0563C1"          # 链接颜色
        assert run.find(qn("w:t")).text == "示例站"
        # 真实外部链接关系
        rid = hyperlinks[0].get(qn("r:id"))
        rel = para.part.rels[rid]
        assert rel.target_ref == "https://example.com"
        assert rel.is_external


# ---- 其他块级元素 ----

class TestMiscBlocks:
    def test_quote_shading_and_border(self, tmp_path):
        doc = to_docx("> 引用文字", tmp_path)
        para = doc.paragraphs[0]
        assert para_shading(para) == "FAFAFA"
        p_bdr = para._p.find(qn("w:pPr")).find(qn("w:pBdr"))
        assert p_bdr is not None and p_bdr.find(qn("w:left")) is not None

    def test_ordered_list_numbering_continues(self, tmp_path):
        doc = to_docx("1. 第一\n2. 第二\n3. 第三", tmp_path)
        texts = [p.runs[0].text for p in doc.paragraphs[:3]]
        assert texts == ["1. ", "2. ", "3. "]

    def test_inline_code_run_style(self, tmp_path):
        doc = to_docx("调用 `print()` 函数", tmp_path)
        para = doc.paragraphs[0]
        mono = [r for r in para.runs if r.text == "print()"]
        assert mono and mono[0].font.name == "Consolas"
        shd = mono[0]._r.find(qn("w:rPr")).find(qn("w:shd"))
        assert shd.get(qn("w:fill")) == "F2F2F2"

    def test_convert_md_file_rejects_non_md(self, tmp_path):
        with pytest.raises(ValueError, match="仅支持"):
            md_to_word.convert_md_file(tmp_path / "a.txt")

    def test_convert_md_file_output_naming(self, tmp_path):
        md = tmp_path / "笔记.md"
        md.write_text("# 标题", encoding="utf-8")
        out = md_to_word.convert_md_file(md)
        assert out == tmp_path / "笔记.docx"
        assert out.is_file()
