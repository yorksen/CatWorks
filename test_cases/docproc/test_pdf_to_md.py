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
"""test_pdf_to_md.py — PDF 解析模块（sources/docproc/pdf_to_md.py）用例。

覆盖 spec：《PDF 文档解析.md》AC-2、AC-4 ~ AC-11、AC-16、AC-19 ~ AC-21。

用例输入 PDF 由 conftest 的 ``make_pdf`` fixture 程序化构造；视觉模型与翻译器
均以 monkeypatch 替换，不发起任何真实网络调用。
"""

import re
import sys

import pytest

from sources.docproc import pdf_to_md

# 测试用图片：2x2 红绿像素的 DeviceRGB 原始样本
RED_GREEN = b"\xff\x00\x00\xff\x00\x00" + b"\x00\xff\x00\x00\xff\x00"
IMG = {"Im1": (2, 2, RED_GREEN)}


class _FakeDescriber:
    """替身视觉模型：记录调用，返回固定描述。"""

    def __init__(self):
        self.calls = []

    def describe(self, image_path, blob, prompt=None):
        self.calls.append(image_path.name)
        return "一张测试图片"


class _FakeTranslator:
    """替身翻译器：把英文映射为固定中文（模拟批量翻译回填）。"""

    def __init__(self):
        self.calls = []

    def translate_all(self, texts):
        texts = list(texts)
        self.calls.append(texts)
        return {t: "译文" for t in texts}


class _NoopTranslator:
    """不改变任何文本的翻译器（用于比较轻量/重量解析结果是否一致）。"""

    def translate_all(self, texts):
        return {}


@pytest.fixture()
def models(monkeypatch):
    """替换视觉模型与翻译器，返回 (describer, translator) 供断言调用情况。"""
    describer, translator = _FakeDescriber(), _FakeTranslator()
    monkeypatch.setattr(pdf_to_md, "get_image_describer", lambda: describer)
    monkeypatch.setattr(pdf_to_md, "get_translator", lambda: translator)
    return describer, translator


@pytest.fixture()
def out(tmp_path):
    """输出目录三元组：(md 输出目录, 图片根目录)。"""
    return tmp_path / "source", tmp_path / "images"


def _convert(pdf, out, enhance):
    src, images = out
    return pdf_to_md.convert_pdf_to_md(pdf, out_dir=src, images_root=images,
                                       enhance=enhance)


# ---------------------------------------------------------------- AC-2 格式识别

def test_sniff_pdf_magic(tmp_path):
    """仅按魔数 %PDF- 判定，不依赖扩展名。"""
    real = tmp_path / "a.bin"
    real.write_bytes(b"%PDF-1.7\nrest")
    assert pdf_to_md.sniff_pdf_format(real) == "pdf"

    fake = tmp_path / "b.pdf"
    fake.write_bytes(b"not a pdf at all")
    assert pdf_to_md.sniff_pdf_format(fake) is None

    assert pdf_to_md.sniff_pdf_format(tmp_path / "missing.pdf") is None


def test_fake_pdf_raises(tmp_path, out):
    """扩展名为 .pdf 但内容非 PDF：明确失败，不产出空文档。"""
    fake = tmp_path / "伪装.pdf"
    fake.write_bytes("这不是 PDF".encode("utf-8"))

    with pytest.raises(RuntimeError, match="%PDF-"):
        _convert(fake, out, enhance=False)
    assert not list(out[0].glob("*.md"))

    with pytest.raises(RuntimeError, match="%PDF-"):
        pdf_to_md.extract_pdf_text(fake)


def test_empty_document_fails(tmp_path, out, make_pdf):
    """0 页文档（页面树为空）明确失败，不静默产出 0 个文件。"""
    pdf = make_pdf([], path=tmp_path / "empty.pdf")
    with pytest.raises(RuntimeError):
        _convert(pdf, out, enhance=False)


# ---------------------------------------------------------------- AC-4 分页与命名

def test_page_count_and_naming(out, make_pdf):
    """多页 PDF 生成 <stem>_page_NNN.md，数量等于实际页数，补零宽度与 Word 一致。"""
    pdf = make_pdf([{"texts": [(72, 700, 10, f"Page {i} body")]}
                    for i in range(1, 4)], path=None)
    files = _convert(pdf, out, enhance=False)

    assert [f.name for f in files] == [
        f"{pdf.stem}_page_001.md", f"{pdf.stem}_page_002.md",
        f"{pdf.stem}_page_003.md"]
    assert [f.read_text(encoding="utf-8").strip() for f in files] == [
        "Page 1 body", "Page 2 body", "Page 3 body"]


def test_out_stem_keeps_same_stem_docs_apart(out, make_pdf, tmp_path):
    """out_stem 带源扩展名：a.docx 与 a.pdf 的分页产物互不覆盖，旧命名被清理。"""
    src, images = out
    src.mkdir(parents=True, exist_ok=True)
    docx_like = make_pdf([{"texts": [(72, 700, 10, "docx body")]}],
                         path=tmp_path / "a.docx")
    pdf_like = make_pdf([{"texts": [(72, 700, 10, "pdf body")]}],
                        path=tmp_path / "a.pdf")
    (src / "a_page_001.md").write_text("旧产物", encoding="utf-8")

    pdf_to_md.convert_pdf_to_md(docx_like, out_dir=src, images_root=images,
                                enhance=False, out_stem="a_docx")
    pdf_to_md.convert_pdf_to_md(pdf_like, out_dir=src, images_root=images,
                                enhance=False, out_stem="a_pdf")

    assert (src / "a_docx_page_001.md").is_file()
    assert (src / "a_pdf_page_001.md").is_file()
    assert not (src / "a_page_001.md").exists()


def test_repaged_output_has_no_stale_files(out, make_pdf, tmp_path):
    """重新解析页数变少时清理旧分页文件，不残留。"""
    src = out[0]
    src.mkdir(parents=True, exist_ok=True)
    pdf = make_pdf([{"texts": [(72, 700, 10, "only")]},
                    {"texts": [(72, 700, 10, "two")]}],
                   path=tmp_path / "重排.pdf")
    _convert(pdf, out, enhance=False)
    assert (src / "重排_page_002.md").is_file()

    shorter = make_pdf([{"texts": [(72, 700, 10, "only")]}],
                       path=tmp_path / "short.pdf")
    (src / "short_page_009.md").write_text("stale", encoding="utf-8")
    pdf_to_md.convert_pdf_to_md(shorter, out_dir=src, images_root=out[1],
                                enhance=False)
    assert not (src / "short_page_009.md").exists()


# ---------------------------------------------------------------- 标题与正文

def test_heading_and_paragraph(out, make_pdf):
    """字号显著大于正文的文本判为标题，其余为段落。"""
    pdf = make_pdf([{"texts": [
        {"x": 72, "y": 720, "size": 24, "text": "Chapter One"},
        {"x": 72, "y": 690, "size": 10, "text": "Body text goes here."},
    ]}])
    md = _convert(pdf, out, enhance=False)[0].read_text(encoding="utf-8")
    assert md.startswith("# Chapter One")
    assert "Body text goes here." in md


# ---------------------------------------------------------------- AC-5 图片

def test_heavy_extracts_images_and_inserts_desc(models, out, make_pdf):
    """重量级：图片落盘到 images/<stem>/，描述文字写入对应页 md。"""
    describer, translator = models
    pdf = make_pdf([{"texts": [(72, 700, 10, "Body")],
                     "images": [{"name": "Im1", "x": 72, "y": 400,
                                 "w": 100, "h": 100}]}], IMG)
    files = _convert(pdf, out, enhance=True)
    md = files[0].read_text(encoding="utf-8")

    img_dir = out[1] / pdf.stem
    written = sorted(p.name for p in img_dir.iterdir())
    assert written == ["image_1.png"]
    assert (img_dir / "image_1.png").read_bytes().startswith(b"\x89PNG")
    assert "一张测试图片" in md
    assert "image_1.png" in md
    assert describer.calls == ["image_1.png"]
    # 英文内容触发批量翻译（复用 word_to_md.apply_translations）
    assert translator.calls


def test_image_desc_cache_hit(monkeypatch, out, make_pdf, tmp_path):
    """两页引用同一张图片：md5 命中描述缓存，视觉模型只调用一次。"""
    import sources.docproc.image_describer as idmod
    from sources.core import app_core

    monkeypatch.setattr(app_core, "get_vision_config", lambda: {
        "provider": "dashscope", "model": "qwen3-vl-plus",
        "api_key": "test-key", "base_url": ""})
    calls = []

    class _Message:
        content = [{"text": "图片描述"}]

    class _Choice:
        message = _Message()

    class _Output:
        choices = [_Choice()]

    class _Resp:
        status_code = 200
        output = _Output()

    monkeypatch.setattr(idmod.MultiModalConversation, "call",
                        lambda **kw: calls.append(kw) or _Resp())

    describer = idmod.ImageDescriber(tmp_path / "desc_cache.json")
    monkeypatch.setattr(pdf_to_md, "get_image_describer", lambda: describer)
    monkeypatch.setattr(pdf_to_md, "get_translator",
                        lambda: _FakeTranslator())

    page = {"texts": [(72, 700, 10, "Body")],
            "images": [{"name": "Im1", "x": 72, "y": 400, "w": 100, "h": 100}]}
    pdf = make_pdf([dict(page), dict(page)], IMG)
    files = _convert(pdf, out, enhance=True)

    assert len(calls) == 1
    for f in files:
        assert "图片描述" in f.read_text(encoding="utf-8")


# ---------------------------------------------------------------- AC-19/20/21 矢量图形与扫描页

FIG_LINES = [                       # 矩形框图（无文字）：应识别为图形区域
    (72, 300, 272, 300), (272, 300, 272, 420),
    (272, 420, 72, 420), (72, 420, 72, 300),
]


class _FakeRenderer:
    """替身 pdfium 渲染器：不加载 pdfium，返回固定尺寸位图并记录调用。"""

    def __init__(self, color=(200, 100, 50)):
        self.color = color
        self.calls = []
        self.closed = False

    def page_count(self):
        return 1

    def render_region(self, page_no, bbox):
        self.calls.append((page_no, bbox))
        w, h = 40, 20
        return (w, h, 8, 2, [bytes(self.color) * w] * h)

    def close(self):
        self.closed = True


@pytest.fixture()
def fake_renderer(monkeypatch):
    """重量档位换成替身渲染器，避免用例依赖真实 pdfium 与图形内容。"""
    renderer = _FakeRenderer()
    monkeypatch.setattr(pdf_to_md, "_make_renderer", lambda pdf, n: renderer)
    return renderer


def test_vector_figure_rendered_as_image(fake_renderer, models, out, make_pdf):
    """线条绘制的矢量图形：按原样渲染为图片落盘，不再输出大片空表格。"""
    describer, _ = models
    pdf = make_pdf([{"texts": [(72, 700, 10, "Body")], "lines": FIG_LINES}])
    md = _convert(pdf, out, enhance=True)[0].read_text(encoding="utf-8")

    img_dir = out[1] / pdf.stem
    assert sorted(p.name for p in img_dir.iterdir()) == ["image_1.png"]
    assert (img_dir / "image_1.png").read_bytes().startswith(b"\x89PNG")
    assert "image_1.png" in md
    assert "<table" not in md                 # 图形渲染为图片，而非空表格
    assert describer.calls == ["image_1.png"]
    assert fake_renderer.calls and fake_renderer.calls[0][0] == 1
    assert fake_renderer.closed


def test_light_path_does_not_create_renderer(out, make_pdf, monkeypatch):
    """轻量档位不加载 pdfium：图形区域只出 [图片] 占位，不创建渲染器。"""
    def _boom(pdf, n):
        raise AssertionError("轻量档位不应创建渲染器")

    monkeypatch.setattr(pdf_to_md, "_make_renderer", _boom)
    pdf = make_pdf([{"texts": [(72, 700, 10, "Body")], "lines": FIG_LINES}])
    md = _convert(pdf, out, enhance=False)[0].read_text(encoding="utf-8")

    assert "[图片]" in md
    assert not (out[1] / pdf.stem).exists()


def test_jbig2_image_falls_back_to_render(fake_renderer, models, out, make_pdf):
    """pdfminer 无法解码的内嵌图片（JBIG2 扫描页）：退回 pdfium 渲染为 PNG。"""
    describer, _ = models
    img = {"Im1": {"width": 20, "height": 20, "data": b"\x00\x01\x02\x03",
                   "filter": "/JBIG2Decode", "color": "/DeviceGray", "bits": 1}}
    pdf = make_pdf([{"images": [{"name": "Im1", "x": 0, "y": 0,
                                 "w": 612, "h": 792}]}], img)
    md = _convert(pdf, out, enhance=True)[0].read_text(encoding="utf-8")

    written = sorted(p.name for p in (out[1] / pdf.stem).iterdir())
    assert written == ["image_1.png"]
    assert "image_1.png" in md
    assert describer.calls == ["image_1.png"]
    assert len(fake_renderer.calls) == 1      # 取不到内嵌数据，改走渲染


def test_dct_image_extracted_as_jpeg(fake_renderer, models, out, make_pdf):
    """DCTDecode（JPEG）内嵌图片：原样取出为 .jpg，无需渲染。"""
    jpeg = b"\xff\xd8\xff\xe0" + b"\x00" * 32 + b"\xff\xd9"
    img = {"Im1": {"width": 20, "height": 20, "data": jpeg, "filter": "/DCTDecode"}}
    pdf = make_pdf([{"images": [{"name": "Im1", "x": 72, "y": 400,
                                 "w": 100, "h": 100}]}], img)
    md = _convert(pdf, out, enhance=True)[0].read_text(encoding="utf-8")

    blob = (out[1] / pdf.stem / "image_1.jpg").read_bytes()
    assert blob.startswith(b"\xff\xd8\xff")
    assert "image_1.jpg" in md
    assert fake_renderer.calls == []          # 可直接取出，不调用渲染器


# ---------------------------------------------------------------- AC-6/20 表格

TABLE_LINES = [
    (72, 600, 300, 600), (72, 580, 300, 580), (72, 560, 300, 560),
    (72, 600, 72, 560), (186, 600, 186, 560), (300, 600, 300, 560),
]


def _table_pdf(make_pdf):
    return make_pdf([{
        "texts": [(80, 585, 10, "A1"), (194, 585, 10, "B1"),
                  (80, 565, 10, "A2"), (194, 565, 10, "B2")],
        "lines": TABLE_LINES,
    }])


def test_table_with_lines_to_html(out, make_pdf):
    """带规则线条的表格转 HTML <table>，行列顺序与原文一致。"""
    md = _convert(_table_pdf(make_pdf), out, enhance=False)[0] \
        .read_text(encoding="utf-8")

    assert "<table" in md and "</table>" in md
    for cell in ("A1", "B1", "A2", "B2"):
        assert f">{cell}<" in md
    # 阅读顺序：同行从左到右，行序从上到下
    assert md.index("A1") < md.index("B1") < md.index("A2") < md.index("B2")
    # 已归入表格的文本不再作为段落重复输出
    assert md.count("A1") == 1


def test_table_without_lines_falls_back(out, make_pdf):
    """无线条表格降级为段落，不报错。"""
    pdf = make_pdf([{"texts": [(80, 585, 10, "A1"), (194, 585, 10, "B1"),
                               (80, 565, 10, "A2"), (194, 565, 10, "B2")]}])
    files = _convert(pdf, out, enhance=False)
    md = files[0].read_text(encoding="utf-8")

    assert "<table" not in md
    for cell in ("A1", "B1", "A2", "B2"):
        assert cell in md


LOW_FILL_LINES = (
    [(x, 300, x, 420) for x in (72, 132, 192, 252, 312, 372)]
    + [(72, y, 372, y) for y in (300, 324, 348, 372, 396, 420)]
)


def test_low_fill_line_grid_not_table(out, make_pdf):
    """线条网格几乎全空（来自矢量图形）时不判为表格，避免输出大片空表格。"""
    pdf = make_pdf([{"texts": [(80, 405, 10, "L1"), (140, 405, 10, "L2")],
                     "lines": LOW_FILL_LINES}])
    md = _convert(pdf, out, enhance=False)[0].read_text(encoding="utf-8")

    assert "<table" not in md
    assert "[图片]" in md               # 整个网格识别为图形区域
    assert "L1" in md and "L2" in md    # 图内文字仍作为文本保留，不丢字


# ---------------------------------------------------------------- AC-7 无文本层

def test_no_text_page_uses_embedded_image(models, out, make_pdf):
    """无文本层页仅含整页图片：不报错，交视觉模型生成描述。"""
    describer, _ = models
    pdf = make_pdf([{"images": [{"name": "Im1", "x": 0, "y": 0,
                                 "w": 612, "h": 792}]}], IMG)
    md = _convert(pdf, out, enhance=True)[0].read_text(encoding="utf-8")

    assert describer.calls == ["image_1.png"]
    assert "一张测试图片" in md


def test_no_text_no_image_placeholder(out, make_pdf):
    """既无文本也无图片的页：输出占位提示。"""
    md = _convert(make_pdf([{}]), out, enhance=False)[0] \
        .read_text(encoding="utf-8")
    assert pdf_to_md.EMPTY_PAGE_TEXT in md


# ---------------------------------------------------------------- AC-8 不做 OCR

def test_no_ocr_engine_imported():
    """解析全过程不引入任何 OCR 引擎。"""
    source = open(pdf_to_md.__file__, encoding="utf-8").read()
    assert not re.search(r"^\s*(?:import|from)\s+\S*(ocr|tesseract|paddle)",
                         source, re.M | re.I)
    leaked = [m for m in sys.modules
              if re.search(r"tesseract|paddleocr|easyocr|pytesseract", m, re.I)]
    assert leaked == []


# ---------------------------------------------------------------- AC-9 单页失败

def test_single_page_failure_does_not_abort(out, make_pdf, monkeypatch):
    """单页解析异常：该页输出占位提示，其余页正常产出。"""
    pdf = make_pdf([{"texts": [(72, 700, 10, f"Body {i}")]} for i in range(3)])
    original = pdf_to_md._page_blocks
    seen = {"n": 0}

    def flaky(page, *args, **kwargs):
        seen["n"] += 1
        if seen["n"] == 2:
            raise ValueError("模拟版面解析失败")
        return original(page, *args, **kwargs)

    monkeypatch.setattr(pdf_to_md, "_page_blocks", flaky)
    files = _convert(pdf, out, enhance=False)

    assert len(files) == 3
    texts = [f.read_text(encoding="utf-8") for f in files]
    assert "Body 0" in texts[0]
    assert "解析失败" in texts[1] and "ValueError" in texts[1]
    assert "Body 2" in texts[2]


def test_process_file_reports_partial_failure(out, make_pdf, monkeypatch):
    """process_file：存在失败页时返回 None，使 ingest 失败清单包含该文件。"""
    pdf = make_pdf([{"texts": [(72, 700, 10, "Body")]}])

    def boom(page, *args, **kwargs):
        raise ValueError("模拟失败")

    monkeypatch.setattr(pdf_to_md, "_page_blocks", boom)
    monkeypatch.setattr(pdf_to_md, "SOURCE_DIR", out[0])
    monkeypatch.setattr(pdf_to_md, "IMAGES_ROOT", out[1])
    assert pdf_to_md.process_file(pdf) is None
    # 占位文档仍然产出，失败原因可见
    placeholder = sorted(out[0].glob("*.md"))[0].read_text(encoding="utf-8")
    assert "解析失败" in placeholder


# ---------------------------------------------------------------- AC-10/11 轻量档位

def test_light_no_model_calls_and_placeholder(out, make_pdf, monkeypatch):
    """轻量档位：不调用视觉模型与翻译，图片仅 [图片] 占位，不落盘图片。"""
    def _fail():
        raise AssertionError("轻量档位不应调用模型")

    monkeypatch.setattr(pdf_to_md, "get_image_describer", _fail)
    monkeypatch.setattr(pdf_to_md, "get_translator", _fail)

    pdf = make_pdf([{"texts": [(72, 700, 10, "Body")],
                     "images": [{"name": "Im1", "x": 72, "y": 400,
                                 "w": 100, "h": 100}]}], IMG)
    md = _convert(pdf, out, enhance=False)[0].read_text(encoding="utf-8")

    assert "[图片]" in md
    assert not (out[1] / pdf.stem).exists()


def test_light_and_heavy_share_module(out, make_pdf, monkeypatch):
    """轻量级与重量级共用同一解析模块：分页与表格结果完全一致，无第二套实现。"""
    monkeypatch.setattr(pdf_to_md, "get_translator", lambda: _NoopTranslator())
    monkeypatch.setattr(pdf_to_md, "get_image_describer",
                        lambda: _FakeDescriber())
    pdf = _table_pdf(make_pdf)

    light = _convert(pdf, out, enhance=False)
    heavy_src = out[0].parent / "source_heavy"
    heavy = pdf_to_md.convert_pdf_to_md(pdf, out_dir=heavy_src,
                                        images_root=out[1], enhance=True)

    # 同一物理页 -> 同一 md 名；同一套分页/表格逻辑 -> 完全相同的内容
    assert [f.name for f in light] == [f.name for f in heavy]
    light_md = light[0].read_text(encoding="utf-8")
    heavy_md = heavy[0].read_text(encoding="utf-8")
    assert light_md == heavy_md
    assert "<table" in light_md


# ---------------------------------------------------------------- AC-16 跨平台

def test_cross_platform_parse(make_pdf, tmp_path):
    """解析层无平台分支：Windows 与 macOS 走同一套代码，行为一致。"""
    source = open(pdf_to_md.__file__, encoding="utf-8").read()
    assert "sys.platform" not in source
    assert "platform.system" not in source
    assert "os.name" not in source

    # 同一份 PDF 在本地平台可正常解析（两端执行同样断言，不存在平台跳过）
    pdf = make_pdf([{"texts": [(72, 700, 10, "Cross platform")]}])
    files = pdf_to_md.convert_pdf_to_md(
        pdf, out_dir=tmp_path / "s", images_root=tmp_path / "i", enhance=False)
    assert "Cross platform" in files[0].read_text(encoding="utf-8")


def test_extract_pdf_text(make_pdf):
    """轻量纯文本抽取：供会话资产读取复用，同样做魔数校验。"""
    pdf = make_pdf([{"texts": [(72, 700, 12, "Hello PDF")]}])
    assert "Hello PDF" in pdf_to_md.extract_pdf_text(pdf)
