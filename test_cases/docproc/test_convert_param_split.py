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
"""解析器 save_images / translate 参数拆分测试。

覆盖 Spec《上传解析开关与富解析链路》§5.1 与 AC-32：
- convert_word_to_md / convert_pdf_to_md 的 enhance 兼容映射（缺省回退 enhance）；
- save_images / translate 独立开关分别控制视觉模型描述器与翻译器的加载。
"""

import pytest

from sources.docproc import pdf_to_md, word_to_md


@pytest.fixture()
def blank_docx(tmp_path):
    """最小可解析的空白 .docx。"""
    from docx import Document
    p = tmp_path / "空白.docx"
    Document().save(str(p))
    return p


@pytest.fixture()
def word_mocks(tmp_path, monkeypatch):
    """mock 视觉模型/翻译器/块解析，记录各组件是否被调用。"""
    calls = {"describer": 0, "translator": 0, "translations": 0, "parse": []}

    def _recorder(key):
        def _f():
            calls[key] += 1
            return object()
        return _f

    def fake_parse(doc, images_dir, img_rel, describer, save_images=False):
        calls["parse"].append({"save_images": save_images,
                               "has_describer": describer is not None})
        return []

    monkeypatch.setattr(word_to_md, "get_image_describer", _recorder("describer"))
    monkeypatch.setattr(word_to_md, "get_translator", _recorder("translator"))
    monkeypatch.setattr(word_to_md, "parse_blocks", fake_parse)

    def fake_apply(blocks, translator):
        calls["translations"] += 1
    monkeypatch.setattr(word_to_md, "apply_translations", fake_apply)
    return calls


def _convert_word(path, tmp_path, **kw):
    return word_to_md.convert_word_to_md(
        path, out_dir=tmp_path / "md", images_root=tmp_path / "images",
        convert_dir=tmp_path / "convert", **kw)


def test_word_enhance_true_loads_both(blank_docx, tmp_path, word_mocks):
    """AC-32：enhance=True（知识库默认）等价 save_images+translate 均 True。"""
    _convert_word(blank_docx, tmp_path, enhance=True)
    assert word_mocks["describer"] == 1
    assert word_mocks["translator"] == 1
    assert word_mocks["translations"] == 1
    assert word_mocks["parse"][0] == {"save_images": True, "has_describer": True}


def test_word_enhance_false_loads_neither(blank_docx, tmp_path, word_mocks):
    """轻量档位：不加载视觉模型与翻译器，parse_blocks 收到 save_images=False。"""
    _convert_word(blank_docx, tmp_path, enhance=False)
    assert word_mocks["describer"] == 0
    assert word_mocks["translator"] == 0
    assert word_mocks["translations"] == 0
    assert word_mocks["parse"][0] == {"save_images": False,
                                      "has_describer": False}


def test_word_save_images_only(blank_docx, tmp_path, word_mocks):
    """独立开关：save_images=True, translate=False 只加载视觉模型。"""
    _convert_word(blank_docx, tmp_path, save_images=True, translate=False)
    assert word_mocks["describer"] == 1
    assert word_mocks["translator"] == 0
    assert word_mocks["translations"] == 0
    assert word_mocks["parse"][0]["save_images"] is True


def test_word_translate_only(blank_docx, tmp_path, word_mocks):
    """独立开关：save_images=False, translate=True 只加载翻译器。"""
    _convert_word(blank_docx, tmp_path, save_images=False, translate=True)
    assert word_mocks["describer"] == 0
    assert word_mocks["translator"] == 1
    assert word_mocks["translations"] == 1
    assert word_mocks["parse"][0] == {"save_images": False,
                                      "has_describer": False}


@pytest.fixture()
def pdf_mocks(monkeypatch):
    """mock pdf 链路的视觉模型/翻译器/渲染器，记录加载次数。"""
    calls = {"describer": 0, "translator": 0, "translations": 0}

    def _recorder(key):
        def _f():
            calls[key] += 1
            return object()
        return _f

    monkeypatch.setattr(pdf_to_md, "get_image_describer", _recorder("describer"))
    monkeypatch.setattr(pdf_to_md, "get_translator", _recorder("translator"))
    monkeypatch.setattr(pdf_to_md, "_make_renderer", lambda *a, **k: None)

    # pdf_to_md 复用 word_to_md.apply_translations 做逐页翻译
    def fake_apply(blocks, translator):
        calls["translations"] += 1
    monkeypatch.setattr(word_to_md, "apply_translations", fake_apply)
    return calls


def _one_page_pdf(make_pdf):
    return make_pdf([{"texts": [(72, 700, 10, "hello")]}])


def test_pdf_enhance_true_loads_both(make_pdf, tmp_path, pdf_mocks):
    """AC-32：pdf 侧 enhance=True 同样等价两开关均 True。"""
    pdf_to_md.convert_pdf_to_md(_one_page_pdf(make_pdf),
                                out_dir=tmp_path / "md",
                                images_root=tmp_path / "images", enhance=True)
    assert pdf_mocks["describer"] == 1
    assert pdf_mocks["translator"] == 1
    assert pdf_mocks["translations"] == 1


def test_pdf_save_images_only(make_pdf, tmp_path, pdf_mocks):
    pdf_to_md.convert_pdf_to_md(_one_page_pdf(make_pdf),
                                out_dir=tmp_path / "md",
                                images_root=tmp_path / "images",
                                save_images=True, translate=False)
    assert pdf_mocks["describer"] == 1
    assert pdf_mocks["translator"] == 0
    assert pdf_mocks["translations"] == 0


def test_pdf_translate_only(make_pdf, tmp_path, pdf_mocks):
    pdf_to_md.convert_pdf_to_md(_one_page_pdf(make_pdf),
                                out_dir=tmp_path / "md",
                                images_root=tmp_path / "images",
                                save_images=False, translate=True)
    assert pdf_mocks["describer"] == 0
    assert pdf_mocks["translator"] == 1
    assert pdf_mocks["translations"] == 1
