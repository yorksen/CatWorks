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
"""test_word_to_md.py — word_to_md（docx → 分页 Markdown 主链路）测试

覆盖 specs/文档解析与格式转换.md 的验收标准：
- 轻量链路（enhance=False）全程不调用 LLM/视觉模型，图片仅输出占位符
- 重量链路产出 images 目录、图片描述文字与框图 Mermaid 源码
- 图片描述失败（返回带星号说明）不阻断整篇转换
- 非中文内容经翻译器映射为中文
- 分页：显式分页符拆分 / 字符数估算 / 原子块不截断 / 过少尾页合并
- ensure_docx 的 .doc → .docx 转换链（缓存复用、缓存损坏重转、LibreOffice
  与 textutil 分支、均无转换器时报错）
- 无转换器时真 OLE .doc 走纯文本兜底分页
- INCLUDEPICTURE 域字段解析与远程图片下载的魔数校验（mock 网络层）

python-docx 构造真实 docx 作为输入；多模态/翻译全部以假对象替换，离线运行。
"""

import io
import os
import struct
import zlib
from types import SimpleNamespace

import pytest
from docx import Document
from docx.enum.text import WD_BREAK

from sources.docproc import word_to_md


# ---- 测试辅助：构造最小 PNG 与 docx ----

def make_png(width=10, height=10):
    """生成指定尺寸的合法 PNG 字节（python-docx 可识别）。"""

    def chunk(typ, data):
        return (struct.pack(">I", len(data)) + typ + data
                + struct.pack(">I", zlib.crc32(typ + data) & 0xffffffff))

    raw = b"".join(b"\x00" + b"\xff\xff\xff" * width for _ in range(height))
    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw))
            + chunk(b"IEND", b""))


def build_docx(path, with_image=False, with_table=False, foreign_text=None,
               with_page_break=False):
    """构造测试用 docx：标题 + 段落 + 可选图片/表格/外文/分页符。"""
    doc = Document()
    doc.add_heading("第一章 概览", level=1)
    doc.add_paragraph("这是正文第一段。")
    if foreign_text:
        doc.add_paragraph(foreign_text)
    if with_image:
        doc.add_picture(io.BytesIO(make_png()))
    if with_table:
        table = doc.add_table(rows=2, cols=2)
        table.cell(0, 0).text = "表头A"
        table.cell(0, 1).text = "表头B"
        table.cell(1, 0).text = "值1"
        table.cell(1, 1).text = "值2"
    if with_page_break:
        p = doc.add_paragraph()
        r = p.add_run()
        r.add_break(WD_BREAK.PAGE)
        r.add_text("分页后的内容")
    doc.save(path)
    return path


# ---- 纯函数：Mermaid 提取 / 渲染 ----

class TestExtractMermaidCode:
    def test_extracts_code_block(self):
        text = "这是框图\n```mermaid\ngraph TD\nA-->B\n```\n结束"
        assert word_to_md.extract_mermaid_code(text) == "graph TD\nA-->B"

    def test_no_block_returns_none(self):
        assert word_to_md.extract_mermaid_code("普通描述文字") is None
        assert word_to_md.extract_mermaid_code(None) is None


class TestRenderBlock:
    def test_heading_and_para(self):
        assert word_to_md.render_block({"type": "heading", "level": 2, "text": "节"}) == "## 节\n"
        assert word_to_md.render_block({"type": "para", "text": "段"}) == "段\n"

    def test_image_plain_desc(self):
        b = {"type": "image", "idx": 1, "rel": "../images/d/image_1.png", "desc": "一只猫"}
        out = word_to_md.render_block(b)
        assert "![图片1](../images/d/image_1.png)" in out
        assert "> **图片描述**：一只猫" in out

    def test_image_multiline_desc_stays_in_quote_block(self):
        """多行描述逐行补引用前缀，后续行不得脱离描述引用块。"""
        b = {"type": "image", "idx": 3, "rel": "../images/d/image_3.png",
             "desc": "1. 整体内容与主题：\n画面说明文字。\n\n2. 可见文字：\n- 标题"}
        out = word_to_md.render_block(b)
        assert "> **图片描述**：1. 整体内容与主题：" in out
        assert "> 画面说明文字。" in out
        assert "> 2. 可见文字：" in out
        assert "> - 标题" in out
        assert "\n\n画面说明文字。" not in out      # 正文未脱离引用块

    def test_quote_block_strips_existing_prefix(self):
        """模型自带 ">" 前缀时做幂等归一化，不出现重复的 "> > "。"""
        text = "**图片描述**：1. 主题：\n> 正文\n> > 二级引用\n  > 缩进引用\n"
        out = word_to_md.quote_block(text)
        assert out == ("> **图片描述**：1. 主题：\n> 正文\n"
                       "> 二级引用\n> 缩进引用\n>")


class _FakeTranslator:
    """离线假翻译器：把 Hello 替换为附译形式，其余原样返回。"""

    def __init__(self):
        self.calls = []

    def translate_all(self, texts):
        self.calls.append(list(texts))
        return {t: t.replace("Hello", "Hello（你好）") for t in texts}


class TestTranslateMarkdown:
    def test_translates_heading_paragraph_and_table_cells(self):
        text = ("# Hello Title\n\nSome Hello text.\n\n"
                "| Name | Note |\n| --- | --- |\n| Hello | 中文 |\n")
        fake = _FakeTranslator()
        out = word_to_md.translate_markdown(text, fake)
        assert "# Hello（你好） Title" in out
        assert "Some Hello（你好） text." in out
        assert "| Hello（你好） | 中文 |" in out
        assert "| --- | --- |" in out
        assert "<table" not in out      # 保持管道表格，不转换成 HTML 表格
        # 纯中文单元格不产生翻译请求
        assert all("中文" not in t for t in fake.calls[0])

    def test_protects_code_and_image_and_link_urls(self):
        text = ("```python\nprint(\"Hello\")\n```\n\n"
                "`Hello` 与 [Hello](https://hello.example.com/Hello) "
                "以及 ![Hello](images/hello.png)\n")
        fake = _FakeTranslator()
        out = word_to_md.translate_markdown(text, fake)
        assert 'print("Hello")' in out
        assert "`Hello`" in out
        assert "https://hello.example.com/Hello" in out
        assert "![Hello](images/hello.png)" in out
        assert "[Hello（你好）]" in out

    def test_no_foreign_returns_original_without_calling(self):
        text = "纯中文正文。\n\n| 甲 | 乙 |\n| --- | --- |\n| 一 | 二 |\n"
        fake = _FakeTranslator()
        assert word_to_md.translate_markdown(text, fake) == text
        assert fake.calls == []

    def test_unconfigured_translator_keeps_source_bytes(self):
        """翻译器返回空映射（未配置 Key 等）时原样返回，不改动换行。"""
        class _EmptyTranslator:
            def translate_all(self, texts):
                return {}

        text = "# Hello\r\n\r\nHello world\r\n"
        assert word_to_md.translate_markdown(text, _EmptyTranslator()) == text

    def test_translated_returns_annotated_text(self):
        text = "# Hello\r\n"
        assert word_to_md.translate_markdown(
            text, _FakeTranslator()) == "# Hello（你好）\n"

    def test_image_mermaid_desc_keeps_both(self):
        b = {"type": "image", "idx": 2, "rel": "../images/d/image_2.png",
             "desc": "```mermaid\ngraph LR\nX-->Y\n```"}
        out = word_to_md.render_block(b)
        assert "![图片2](../images/d/image_2.png)" in out     # 原图保留
        assert "结构图" in out
        assert "```mermaid\ngraph LR\nX-->Y\n```" in out     # Mermaid 源码并存

    def test_table_colspan_rowspan_and_escape(self):
        rows = [[{"content": "<表头>&\"", "rowspan": 1, "colspan": 2}],
                [{"content": "行二\n换行", "rowspan": 2, "colspan": 1}]]
        out = word_to_md.render_block({"type": "table", "rows": rows})
        assert 'colspan="2"' in out
        assert 'rowspan="2"' in out
        assert "&lt;表头&gt;&amp;&quot;" in out              # HTML 转义
        assert "行二<br>换行" in out                          # 单元格内换行


# ---- 分页 ----

class TestSplitPages:
    def _para(self, text, **flags):
        b = {"type": "para", "text": text}
        b.update(flags)
        return b

    # 注：页限取小值以避免触发「过少尾页合并」干扰分页断言
    def test_break_before_splits(self):
        blocks = [self._para("第一页内容"), self._para("第二页内容", break_before=True)]
        pages = word_to_md.split_pages(blocks, page_char_limit=10)
        assert [[b["text"] for b in p] for p in pages] == [["第一页内容"], ["第二页内容"]]

    def test_break_after_splits(self):
        blocks = [self._para("上页内容完", break_after=True), self._para("下页内容始")]
        pages = word_to_md.split_pages(blocks, page_char_limit=10)
        assert len(pages) == 2

    def test_char_limit_split_when_no_markers(self):
        blocks = [self._para("甲" * 6), self._para("乙" * 6)]
        pages = word_to_md.split_pages(blocks, page_char_limit=5)
        assert [[b["text"] for b in p] for p in pages] == [["甲" * 6], ["乙" * 6]]

    def test_atomic_table_not_truncated(self):
        """表格块超过页限也作为整体保留在同一页，绝不截断。"""
        big = {"type": "table",
               "rows": [[{"content": "长" * 50, "rowspan": 1, "colspan": 1}]]}
        blocks = [self._para("前文"), big]
        pages = word_to_md.split_pages(blocks, page_char_limit=10)
        assert any(b is big for page in pages for b in page)
        assert sum(1 for page in pages for b in page if b is big) == 1

    def test_tiny_tail_page_merged_into_previous(self):
        """内容过少的尾页（如只剩章节标题）合并到前一页。"""
        blocks = [self._para("正" * 100, break_after=True), self._para("尾声")]
        pages = word_to_md.split_pages(blocks, page_char_limit=100)
        assert len(pages) == 1
        assert pages[0][-1]["text"] == "尾声"


# ---- 分页符检测（真实 docx 段落）----

class TestDetectPageBreak:
    def test_break_before_text(self, tmp_path):
        p = tmp_path / "b.docx"
        doc = Document()
        para = doc.add_paragraph()
        r = para.add_run()
        r.add_break(WD_BREAK.PAGE)
        r.add_text("新页开头")
        doc.save(p)
        doc2 = Document(str(p))
        has_break, break_before = word_to_md.detect_page_break(doc2.paragraphs[0])
        assert has_break is True
        assert break_before is True

    def test_break_after_text(self, tmp_path):
        p = tmp_path / "b.docx"
        doc = Document()
        para = doc.add_paragraph("页尾文字")
        para.add_run().add_break(WD_BREAK.PAGE)
        doc.save(p)
        doc2 = Document(str(p))
        has_break, break_before = word_to_md.detect_page_break(doc2.paragraphs[0])
        assert has_break is True
        assert break_before is False

    def test_no_break(self, tmp_path):
        p = tmp_path / "b.docx"
        doc = Document()
        doc.add_paragraph("普通段落")
        doc.save(p)
        doc2 = Document(str(p))
        assert word_to_md.detect_page_break(doc2.paragraphs[0]) == (False, False)


# ---- 轻量链路（enhance=False）----

class TestLightPipeline:
    """轻量链路：不调用任何模型，用于会话附件等快速场景。"""

    def test_no_llm_calls_and_no_images_dir(self, tmp_path, monkeypatch):
        monkeypatch.setattr(word_to_md, "get_image_describer",
                            lambda: pytest.fail("轻量链路不得创建图片描述器"))
        monkeypatch.setattr(word_to_md, "get_translator",
                            lambda: pytest.fail("轻量链路不得创建翻译器"))
        src = build_docx(tmp_path / "附件.docx", with_image=True, with_table=True)
        out_dir = tmp_path / "out"
        files = word_to_md.convert_word_to_md(
            src, out_dir=out_dir, images_root=tmp_path / "imgs", enhance=False)
        assert files and files[0].name == "附件_page_001.md"
        text = files[0].read_text(encoding="utf-8")
        assert "# 第一章 概览" in text
        assert "这是正文第一段。" in text
        assert "<table" in text                              # 表格保留
        assert "![图片" not in text                           # 图片未被增强处理
        assert not (tmp_path / "imgs").exists()               # 不落盘图片

    def test_out_stem_names_output_and_clears_legacy(self, tmp_path, monkeypatch):
        """out_stem 带源扩展名（a_docx）：产物按新名写入，旧命名产物一并清理。"""
        monkeypatch.setattr(word_to_md, "get_image_describer", lambda: None)
        monkeypatch.setattr(word_to_md, "get_translator", lambda: None)
        src = build_docx(tmp_path / "a.docx")
        out_dir = tmp_path / "out"
        out_dir.mkdir()
        (out_dir / "a_page_001.md").write_text("旧产物", encoding="utf-8")

        files = word_to_md.convert_word_to_md(
            src, out_dir=out_dir, enhance=False, out_stem="a_docx")

        assert [f.name for f in files] == ["a_docx_page_001.md"]
        assert not (out_dir / "a_page_001.md").exists()

    def test_clears_stale_page_files(self, tmp_path, monkeypatch):
        monkeypatch.setattr(word_to_md, "get_image_describer", lambda: None)
        monkeypatch.setattr(word_to_md, "get_translator", lambda: None)
        src = build_docx(tmp_path / "旧文档.docx")
        out_dir = tmp_path / "out"
        out_dir.mkdir()
        stale = out_dir / "旧文档_page_009.md"
        stale.write_text("残留", encoding="utf-8")
        word_to_md.convert_word_to_md(src, out_dir=out_dir, enhance=False)
        assert not stale.exists()

    def test_light_pipeline_keeps_image_placeholder(self, tmp_path, monkeypatch):
        """spec：轻量链路图片仅输出占位符（而非完全消失）。"""
        monkeypatch.setattr(word_to_md, "get_image_describer", lambda: None)
        monkeypatch.setattr(word_to_md, "get_translator", lambda: None)
        src = build_docx(tmp_path / "附图.docx", with_image=True)
        files = word_to_md.convert_word_to_md(
            src, out_dir=tmp_path / "out", enhance=False)
        text = files[0].read_text(encoding="utf-8")
        assert "[图片" in text or "![图片" in text


# ---- 重量链路（enhance=True）----

class TestHeavyPipeline:
    """重量链路：图片落盘 + 视觉模型描述 + 翻译（模型全部 mock）。"""

    @pytest.fixture(autouse=True)
    def _patch_models(self, monkeypatch):
        self.desc_calls = []
        monkeypatch.setattr(word_to_md, "get_image_describer",
                            lambda: self._describer)
        monkeypatch.setattr(word_to_md, "get_translator",
                            lambda: self._translator)

    def _setup_models(self, desc, translate_map=None):
        d = SimpleNamespace()
        d.describe = lambda path, blob: (self.desc_calls.append(path.name), desc)[1]
        self._describer = d
        self._translator = SimpleNamespace(
            translate_all=lambda texts: (translate_map or {}))

    def test_images_extracted_and_described(self, tmp_path):
        self._setup_models("一只猫的特写")
        src = build_docx(tmp_path / "产品.docx", with_image=True)
        files = word_to_md.convert_word_to_md(
            src, out_dir=tmp_path / "source", images_root=tmp_path / "images",
            enhance=True)
        img_dir = tmp_path / "images" / "产品"
        assert (img_dir / "image_1.png").is_file()            # 图片落盘
        rel = os.path.relpath(img_dir, tmp_path / "source")   # 平台相关相对路径
        text = files[0].read_text(encoding="utf-8")
        assert f"![图片1]({rel}/image_1.png)" in text           # 相对路径引用
        assert "> **图片描述**：一只猫的特写" in text
        assert self.desc_calls == ["image_1.png"]             # 每张图恰好一次

    def test_mermaid_diagram_block_emitted(self, tmp_path):
        self._setup_models("```mermaid\ngraph TD\nA-->B\n```")
        src = build_docx(tmp_path / "流程.docx", with_image=True)
        files = word_to_md.convert_word_to_md(
            src, out_dir=tmp_path / "source", images_root=tmp_path / "images",
            enhance=True)
        text = files[0].read_text(encoding="utf-8")
        assert "```mermaid\ngraph TD\nA-->B\n```" in text      # 框图转 Mermaid
        assert "![图片1]" in text                              # 原图引用并存

    def test_describe_failure_degrades_without_blocking(self, tmp_path):
        """图片描述失败（带星号的降级说明）不阻断整篇转换。"""
        self._setup_models("*（图片描述生成失败：Timeout）*")
        src = build_docx(tmp_path / "降级.docx", with_image=True)
        files = word_to_md.convert_word_to_md(
            src, out_dir=tmp_path / "source", images_root=tmp_path / "images",
            enhance=True)
        assert files                                            # 转换仍产出
        text = files[0].read_text(encoding="utf-8")
        assert "图片描述生成失败" in text                         # 降级说明入文

    def test_foreign_text_translated(self, tmp_path):
        self._setup_models("无关", translate_map={"Hello world": "你好世界"})
        src = build_docx(tmp_path / "外文.docx", foreign_text="Hello world")
        files = word_to_md.convert_word_to_md(
            src, out_dir=tmp_path / "source", images_root=tmp_path / "images",
            enhance=True)
        text = files[0].read_text(encoding="utf-8")
        assert "你好世界" in text
        assert "Hello world" not in text

    def test_page_break_produces_multiple_pages(self, tmp_path):
        self._setup_models("无图")
        src = build_docx(tmp_path / "分页.docx", with_page_break=True)
        files = word_to_md.convert_word_to_md(
            src, out_dir=tmp_path / "source", images_root=tmp_path / "images",
            page_chars=10, enhance=True)
        assert [f.name for f in files] == [
            "分页_page_001.md", "分页_page_002.md"]
        assert "分页后的内容" in files[1].read_text(encoding="utf-8")


# ---- .doc → .docx 转换链 ----

class TestEnsureDocx:
    def test_docx_passthrough(self, tmp_path):
        p = tmp_path / "已是.docx"
        p.write_bytes(b"PK\x03\x04fake")
        assert word_to_md.ensure_docx(p, convert_dir=tmp_path / "c") == p

    def test_valid_cache_reused_without_conversion(self, tmp_path, monkeypatch):
        cache_dir = tmp_path / "conv"
        cache_dir.mkdir()
        cached = cache_dir / "旧.docx"
        build_docx(cached)                                     # 合法 docx 缓存
        monkeypatch.setattr(word_to_md.subprocess, "run",
                            lambda *a, **k: pytest.fail("命中缓存不应再转换"))
        src = tmp_path / "旧.doc"
        src.write_bytes(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1")
        assert word_to_md.ensure_docx(src, convert_dir=cache_dir) == cached

    def test_corrupt_cache_discarded_and_reconverted(self, tmp_path, monkeypatch):
        cache_dir = tmp_path / "conv"
        cache_dir.mkdir()
        cached = cache_dir / "旧.docx"
        cached.write_bytes(b"corrupt-not-zip")                 # 损坏缓存
        calls = []

        def fake_run(cmd, **kwargs):
            calls.append(cmd)
            build_docx(cache_dir / "旧.docx")                  # 模拟 soffice 产出

        monkeypatch.setattr(word_to_md, "find_soffice", lambda: "soffice")
        monkeypatch.setattr(word_to_md.subprocess, "run", fake_run)
        src = tmp_path / "旧.doc"
        src.write_bytes(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1")
        out = word_to_md.ensure_docx(src, convert_dir=cache_dir)
        assert out == cached
        assert len(calls) == 1 and calls[0][0] == "soffice"    # LibreOffice 分支
        assert word_to_md._is_valid_docx(out)                  # 缓存已被重转替换

    def test_textutil_branch_when_no_soffice(self, tmp_path, monkeypatch):
        monkeypatch.setattr(word_to_md, "find_soffice", lambda: None)
        monkeypatch.setattr(word_to_md.shutil, "which",
                            lambda n: "/usr/bin/textutil" if n == "textutil" else None)
        calls = []

        def fake_run(cmd, **kwargs):
            calls.append(cmd)
            build_docx(tmp_path / "conv" / "文.docx")

        monkeypatch.setattr(word_to_md.subprocess, "run", fake_run)
        src = tmp_path / "文.doc"
        src.write_bytes(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1")
        out = word_to_md.ensure_docx(src, convert_dir=tmp_path / "conv")
        assert calls[0][0] == "textutil"                      # 直接调 PATH 中的 textutil
        assert calls[0][1:3] == ["-convert", "docx"]
        assert out.name == "文.docx"

    def test_no_converter_raises(self, tmp_path, monkeypatch):
        monkeypatch.setattr(word_to_md, "find_soffice", lambda: None)
        monkeypatch.setattr(word_to_md.shutil, "which", lambda n: None)
        src = tmp_path / "文.doc"
        src.write_bytes(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1")
        with pytest.raises(RuntimeError, match="无法转换"):
            word_to_md.ensure_docx(src, convert_dir=tmp_path / "conv")


class TestOlePlaintextFallback:
    """真 OLE .doc 且无任何系统转换器 → olefile 纯文本兜底分页入库。"""

    def test_fallback_writes_plaintext_pages(self, tmp_path, monkeypatch):
        monkeypatch.setattr(word_to_md, "find_soffice", lambda: None)
        monkeypatch.setattr(word_to_md.shutil, "which", lambda n: None)
        monkeypatch.setattr(word_to_md, "extract_ole_doc_text",
                            lambda p: "第一段兜底正文\n" + "长" * 30 + "\n第二段")
        src = tmp_path / "老文档.doc"
        src.write_bytes(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 64)
        out_dir = tmp_path / "source"
        files = word_to_md.convert_word_to_md(
            src, out_dir=out_dir, page_chars=20, enhance=True)
        names = [f.name for f in files]
        assert names == [
            "老文档_page_001.md", "老文档_page_002.md", "老文档_page_003.md"]
        joined = "\n".join(f.read_text(encoding="utf-8") for f in files)
        assert "第一段兜底正文" in joined
        assert "第二段" in joined

    def test_docx_suffix_with_ole_content_sniffed_by_magic(self, tmp_path, monkeypatch):
        monkeypatch.setattr(word_to_md, "find_soffice", lambda: None)
        monkeypatch.setattr(word_to_md.shutil, "which", lambda n: None)
        monkeypatch.setattr(word_to_md, "extract_ole_doc_text",
                            lambda p: "魔数兜底正文")
        src = tmp_path / "伪装.docx"
        src.write_bytes(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 64)
        files = word_to_md.convert_word_to_md(
            src, out_dir=tmp_path / "source", enhance=False)
        assert "魔数兜底正文" in files[0].read_text(encoding="utf-8")


# ---- INCLUDEPICTURE 域字段与远程图片下载 ----

class TestIncludePicture:
    def test_extract_urls_and_clean_text(self):
        text = '前文 INCLUDEPICTURE "http://a.com/x.png" \\* MERGEFORMATINET 后文'
        urls, cleaned = word_to_md.extract_include_picture_urls(text)
        assert urls == ["http://a.com/x.png"]
        assert "INCLUDEPICTURE" not in cleaned
        assert "前文" in cleaned and "后文" in cleaned

    def test_no_field_returns_none(self):
        assert word_to_md.extract_include_picture_urls("普通段落") is None
        assert word_to_md.extract_include_picture_urls("") is None


class TestDownloadImageBytes:
    """download_image_bytes：mock 网络层，校验魔数与扩展名推断。"""

    def _fake_urlopen(self, monkeypatch, payload):
        class Resp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return payload

        monkeypatch.setattr(word_to_md.urllib.request, "urlopen",
                            lambda req, timeout=15, **_: Resp())

    def test_valid_png_downloaded(self, monkeypatch):
        self._fake_urlopen(monkeypatch, make_png())
        blob, ext = word_to_md.download_image_bytes("http://a.com/pic.png")
        assert blob.startswith(b"\x89PNG")
        assert ext == ".png"

    def test_non_image_content_rejected(self, monkeypatch):
        """HTML 错误页等非图片内容按魔数拒绝，不落盘。"""
        self._fake_urlopen(monkeypatch, b"<html><body>404</body></html>")
        assert word_to_md.download_image_bytes("http://a.com/x.png") is None

    def test_network_failure_returns_none(self, monkeypatch):
        def boom(req, timeout=15, **_):
            raise OSError("network down")

        monkeypatch.setattr(word_to_md.urllib.request, "urlopen", boom)
        assert word_to_md.download_image_bytes("http://a.com/x.png") is None

    def test_unknown_extension_defaults_jpg(self, monkeypatch):
        self._fake_urlopen(monkeypatch, b"\xff\xd8\xff" + b"\x00" * 32)
        _, ext = word_to_md.download_image_bytes("http://a.com/pic.weird")
        assert ext == ".jpg"
