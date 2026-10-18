"""test_doc_to_md.py — doc_to_md（Word → Markdown 轻量转换）测试

覆盖 specs/文档解析与格式转换.md 的验收标准：
- 扩展名与真实格式不符时按魔数嗅探（伪 .doc = ZIP 直读；.docx 名 OLE 内容
  按 spec 应嗅探走兜底，当前实现直接抛错 → xfail 记录）
- 无 LibreOffice 且非 macOS 时 .doc 由 olefile 纯 Python 兜底抽出可读正文
- sniff_word_format / find_soffice 的格式与工具探测
- convert_docx_to_md 对标题/内联格式/列表/表格/代码块/引用/图片占位的解析
- _clean_ole_text 对控制符与空白的清洗

全程离线：olefile 用假模块注入，系统转换器一律 mock，不触发真实进程。
"""

import io
import struct
import sys
import types

import pytest
from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Inches

from sources.docproc import doc_to_md


# ---- 格式嗅探 ----

class TestSniffWordFormat:
    """sniff_word_format：按文件头魔数识别，不依赖扩展名。"""

    def test_zip_magic_recognized_as_docx(self, tmp_path):
        p = tmp_path / "a.doc"
        p.write_bytes(b"PK\x03\x04" + b"\x00" * 16)
        assert doc_to_md.sniff_word_format(p) == "docx"

    def test_ole_magic_recognized_as_ole(self, tmp_path):
        p = tmp_path / "a.docx"
        p.write_bytes(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 16)
        assert doc_to_md.sniff_word_format(p) == "ole"

    def test_unknown_magic_returns_none(self, tmp_path):
        p = tmp_path / "a.doc"
        p.write_bytes(b"not-a-word-file")
        assert doc_to_md.sniff_word_format(p) is None

    def test_missing_file_returns_none(self, tmp_path):
        assert doc_to_md.sniff_word_format(tmp_path / "不存在.doc") is None


class TestFindSoffice:
    """find_soffice：PATH 优先，候选安装路径兜底，全找不到返回 None。"""

    def test_found_in_path(self, monkeypatch):
        monkeypatch.setattr(doc_to_md.shutil, "which",
                            lambda name: "/usr/bin/soffice" if name == "soffice" else None)
        assert doc_to_md.find_soffice() == "/usr/bin/soffice"

    def test_not_found_anywhere(self, monkeypatch):
        monkeypatch.setattr(doc_to_md.shutil, "which", lambda name: None)

        class _NoPath:
            """候选安装路径全部不存在。"""

            def __init__(self, _s):
                pass

            def exists(self):
                return False

        monkeypatch.setattr(doc_to_md, "Path", _NoPath)
        assert doc_to_md.find_soffice() is None

    def test_candidate_install_path(self, monkeypatch):
        monkeypatch.setattr(doc_to_md.shutil, "which", lambda name: None)
        hit = "/Applications/LibreOffice.app/Contents/MacOS/soffice"

        class _FakePath:
            def __init__(self, s):
                self._s = str(s)

            def exists(self):
                return self._s == hit

        monkeypatch.setattr(doc_to_md, "Path", _FakePath)
        assert doc_to_md.find_soffice() == hit


# ---- 假 OLE 文件构造（注入假 olefile 模块）----

def _build_ole_streams(text, compressed=False):
    """构造最小 Word97 OLE 流：WordDocument(FIB) + 1Table(CLX/piece table)。"""
    wd = bytearray(0x400)
    struct.pack_into("<H", wd, 0x000A, 0x0200)   # fWhichTblStm=1 → 分片表在 1Table
    fc_text = 0x200
    if compressed:
        raw = text.encode("cp1252")
        wd[fc_text:fc_text + len(raw)] = raw
        fc_field = 0x40000000 | (fc_text * 2)    # 压缩分片：CP1252，偏移*2 存低位
    else:
        raw = text.encode("utf-16-le")
        wd[fc_text:fc_text + len(raw)] = raw
        fc_field = fc_text
    cps = struct.pack("<II", 0, len(text))
    pcd = b"\x00\x00" + struct.pack("<I", fc_field) + b"\x00\x00"
    plc = cps + pcd
    clx = bytes([0x02]) + struct.pack("<I", len(plc)) + plc   # 直接进入 Pcdt
    struct.pack_into("<II", wd, 0x01A2, 0, len(clx))
    return {"WordDocument": bytes(wd), "1Table": bytes(clx)}


class _FakeOleFile:
    def __init__(self, streams):
        self._streams = streams

    def exists(self, name):
        return name in self._streams

    def openstream(self, name):
        return io.BytesIO(self._streams[name])

    def close(self):
        pass


def _install_fake_olefile(monkeypatch, streams):
    fake = types.SimpleNamespace(OleFileIO=lambda _path: _FakeOleFile(streams))
    monkeypatch.setitem(sys.modules, "olefile", fake)


# ---- OLE 纯文本兜底 ----

class TestExtractOleDocText:
    """无系统转换器时由 olefile 按 FIB/piece table 抽取正文。"""

    def test_extracts_unicode_text_and_cleans_controls(self, tmp_path, monkeypatch):
        text = "你好文档\x0b软换行\x07表格尾\x0c新一页"
        _install_fake_olefile(monkeypatch, _build_ole_streams(text))
        out = doc_to_md.extract_ole_doc_text(tmp_path / "old.doc")
        assert "你好文档" in out
        assert "软换行" in out and "表格尾" in out and "新一页" in out
        # 控制符被转换为换行，正文中不再残留
        for ch in ("\x0b", "\x07", "\x0c"):
            assert ch not in out
        assert out.endswith("\n")

    def test_extracts_compressed_cp1252_piece(self, tmp_path, monkeypatch):
        _install_fake_olefile(monkeypatch, _build_ole_streams("Hello", compressed=True))
        out = doc_to_md.extract_ole_doc_text(tmp_path / "old.doc")
        assert "Hello" in out

    def test_missing_olefile_package_raises(self, tmp_path, monkeypatch):
        monkeypatch.setitem(sys.modules, "olefile", None)  # import 即 ImportError
        with pytest.raises(RuntimeError, match="olefile"):
            doc_to_md.extract_ole_doc_text(tmp_path / "old.doc")

    def test_not_an_ole_file_raises(self, tmp_path, monkeypatch):
        bad = tmp_path / "bad.doc"
        bad.write_bytes(b"plain text")
        monkeypatch.setitem(
            sys.modules, "olefile",
            types.SimpleNamespace(
                OleFileIO=lambda _p: (_ for _ in ()).throw(ValueError("not OLE"))),
        )
        with pytest.raises(RuntimeError, match="无法打开"):
            doc_to_md.extract_ole_doc_text(bad)

    def test_missing_worddocument_stream_raises(self, tmp_path, monkeypatch):
        _install_fake_olefile(monkeypatch, {"1Table": b"x"})
        with pytest.raises(RuntimeError, match="WordDocument"):
            doc_to_md.extract_ole_doc_text(tmp_path / "old.doc")


class TestCleanOleText:
    """_clean_ole_text：换行/控制符归一化与空白折叠。"""

    def test_normalizes_line_endings_and_folds_spaces(self):
        raw = "第一行\r\n第二行\r第三行\x0b第四\x0c第五\x07第六  \t  折叠"
        out = doc_to_md._clean_ole_text(raw)
        assert "第一行\n第二行\n第三行\n第四" in out
        assert "第五\n第六" in out or "第五\n\n第六" in out
        assert "折叠" in out
        assert "  折叠" not in out           # 连续空白折叠
        assert out.endswith("\n")


# ---- convert_doc_to_md 路由 ----

def _make_docx_bytes(builder):
    doc = Document()
    builder(doc)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


class TestConvertDocToMdRouting:
    """convert_doc_to_md：按魔数而非扩展名选择解析路径。"""

    def test_reject_unsupported_suffix(self, tmp_path):
        with pytest.raises(ValueError, match="不支持"):
            doc_to_md.convert_doc_to_md(tmp_path / "a.txt")

    def test_fake_doc_with_zip_content_parsed_directly(self, tmp_path):
        """扩展名 .doc 但内容为 ZIP（伪 .doc）→ 直接按 docx 解析。"""
        fake = tmp_path / "伪装.doc"
        fake.write_bytes(_make_docx_bytes(lambda d: d.add_heading("嗅探标题", level=1)))
        out = doc_to_md.convert_doc_to_md(fake, tmp_path / "out.md")
        text = (tmp_path / "out.md").read_text(encoding="utf-8")
        assert out.endswith("out.md")
        assert "# 嗅探标题" in text

    def test_real_ole_doc_falls_back_to_olefile(self, tmp_path, monkeypatch):
        """真 OLE .doc：textutil/LibreOffice 均不可用 → olefile 纯文本兜底。"""
        monkeypatch.setattr(doc_to_md.shutil, "which", lambda name: None)
        monkeypatch.setattr(doc_to_md, "find_soffice", lambda: None)
        _install_fake_olefile(monkeypatch, _build_ole_streams("兜底正文内容"))

        doc = tmp_path / "真.doc"
        doc.write_bytes(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 64)
        out = doc_to_md.convert_doc_to_md(doc, tmp_path / "out.md")
        text = (tmp_path / "out.md").read_text(encoding="utf-8")
        assert "兜底正文内容" in text
        assert out.endswith("out.md")

    def test_default_output_path_is_sibling_md(self, tmp_path):
        p = tmp_path / "同目录.docx"
        p.write_bytes(_make_docx_bytes(lambda d: d.add_paragraph("正文")))
        out = doc_to_md.convert_doc_to_md(p)
        assert out == str(tmp_path / "同目录.md")
        assert (tmp_path / "同目录.md").is_file()

    @pytest.mark.xfail(
        reason="spec与实现不符：spec 要求扩展名 .docx 但内容为 OLE 的文件按魔数"
               "嗅探走转换/兜底链，实现却优先按扩展名直读而抛 PackageNotFoundError",
        strict=False)
    def test_docx_suffix_with_ole_content_sniffed_by_magic(self, tmp_path, monkeypatch):
        """扩展名 .docx 实际为 .doc：按 spec 应由魔数嗅探后正确解析。"""
        monkeypatch.setattr(doc_to_md.shutil, "which", lambda name: None)
        monkeypatch.setattr(doc_to_md, "find_soffice", lambda: None)
        _install_fake_olefile(monkeypatch, _build_ole_streams("魔数兜底正文"))
        p = tmp_path / "伪装.docx"
        p.write_bytes(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 64)
        doc_to_md.convert_doc_to_md(p, tmp_path / "out.md")
        assert "魔数兜底正文" in (tmp_path / "out.md").read_text(encoding="utf-8")


# ---- convert_docx_to_md 结构解析 ----

class TestConvertDocxToMd:
    """convert_docx_to_md：标题/内联/列表/表格/代码块/引用/图片占位。"""

    def _convert(self, tmp_path, builder):
        p = tmp_path / "in.docx"
        p.write_bytes(_make_docx_bytes(builder))
        return doc_to_md.convert_docx_to_md(p)

    def test_heading_and_inline_marks(self, tmp_path):
        def build(doc):
            doc.add_heading("章节名", level=2)
            para = doc.add_paragraph()
            para.add_run("普通")
            para.add_run("粗体").bold = True
            para.add_run("斜体").italic = True
            para.add_run("粗斜").bold = True
            para.runs[-1].italic = True
            para.add_run("删除").font.strike = True

        md = self._convert(tmp_path, build)
        assert "## 章节名" in md
        assert "**粗体**" in md
        assert "*斜体*" in md
        assert "***粗斜***" in md
        assert "~~删除~~" in md

    def test_mono_font_run_becomes_inline_code(self, tmp_path):
        def build(doc):
            para = doc.add_paragraph()
            para.add_run("调用 ")
            r = para.add_run("print()")
            r.font.name = "Consolas"

        md = self._convert(tmp_path, build)
        assert "`print()`" in md

    def test_full_mono_paragraph_becomes_code_fence(self, tmp_path):
        def build(doc):
            para = doc.add_paragraph()
            r = para.add_run("line1")
            r.font.name = "Consolas"
            r.add_break()
            r.add_text("line2")

        md = self._convert(tmp_path, build)
        assert "```\nline1\nline2\n```" in md

    def test_hidden_fence_lang_marker_restored(self, tmp_path):
        """带 w:vanish 的 @@FENCE_LANG:: 隐藏标记 → 还原 ```mermaid 围栏。"""
        def build(doc):
            para = doc.add_paragraph()
            marker = para.add_run("@@FENCE_LANG::mermaid@@")
            marker._r.get_or_add_rPr().append(OxmlElement("w:vanish"))
            r = para.add_run("graph TD")
            r.font.name = "Consolas"
            r.add_break()
            r.add_text("A-->B")

        md = self._convert(tmp_path, build)
        assert "```mermaid" in md
        assert "graph TD" in md and "A-->B" in md
        # 隐藏标记本身不进入正文
        assert "@@FENCE_LANG" not in md

    def test_table_becomes_pipe_table(self, tmp_path):
        def build(doc):
            table = doc.add_table(rows=2, cols=2)
            table.cell(0, 0).text = "表头一"
            table.cell(0, 1).text = "表头二"
            table.cell(1, 0).text = "含|竖线"
            table.cell(1, 1).text = "单元"

        md = self._convert(tmp_path, build)
        assert "| 表头一 | 表头二 |" in md
        assert "| --- | --- |" in md
        assert "含\\|竖线" in md               # 单元格内竖线被转义

    def test_indented_paragraph_becomes_quote(self, tmp_path):
        def build(doc):
            p = doc.add_paragraph("被引用的文字")
            p.paragraph_format.left_indent = Inches(0.6)  # ≥720 twips → 引用

        md = self._convert(tmp_path, build)
        assert "> 被引用的文字" in md

    def test_textual_list_fallback(self, tmp_path):
        """numbering 缺失时按文本符号回退识别列表。"""
        def build(doc):
            doc.add_paragraph("• 苹果")
            doc.add_paragraph("1. 第一步")
            doc.add_paragraph("2. 第二步")

        md = self._convert(tmp_path, build)
        assert "- 苹果" in md
        assert "1. 第一步" in md
        assert "2. 第二步" in md

    @pytest.mark.xfail(
        reason="spec与实现不符：模块约定图片转为 '> [图片]' 占位文字，但 "
               "_paragraph_has_image 用 find(qn('w:drawing')) 只查直接子节点，"
               "w:drawing 实际嵌套在 w:r 内，图片段落恒判为无图而被丢弃",
        strict=False)
    def test_image_paragraph_becomes_placeholder(self, tmp_path):
        from docx.shared import Inches as _In
        import zlib

        def chunk(typ, data):
            return (struct.pack(">I", len(data)) + typ + data
                    + struct.pack(">I", zlib.crc32(typ + data) & 0xffffffff))

        png = (b"\x89PNG\r\n\x1a\n"
               + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
               + chunk(b"IDAT", zlib.compress(b"\x00\xff\xff\xff"))
               + chunk(b"IEND", b""))

        def build(doc):
            doc.add_paragraph("前文")
            doc.add_picture(io.BytesIO(png), width=_In(1))

        md = self._convert(tmp_path, build)
        assert "> [图片]" in md                # 轻量链路图片仅占位
        assert "前文" in md
