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
"""test_ingest_pipeline.py — 摄入调度（sources.kb.ingest_raw）与流水线辅助

覆盖 specs/知识库重建流水线.md 的验收标准：
- 隐藏文件与 ~$ 文件不参与重建；无解析器的扩展名被跳过
- 尾页字符数小于页限 30% 时并入前一页（word_to_md.split_pages）
- 流水线 run_step 在打包模式下返回 False 而不是尝试子进程

不涉及网络；解析器函数以假模块 + SimpleNamespace 替换。
"""

import sys
import types
from pathlib import Path

import pytest

from sources.docproc import word_to_md
from sources.kb import ingest_raw, pipeline


# ---- ingest_raw 摄入规则 ----

@pytest.fixture()
def fake_raw_dir(tmp_path):
    raw = tmp_path / "Raw"
    raw.mkdir()
    return raw


def test_ingest_skips_hidden_and_tilde_lock_files(fake_raw_dir, monkeypatch, capsys):
    """隐藏文件（. 开头）与 Word 临时锁文件（~$ 开头）不参与重建。"""
    (fake_raw_dir / "ok.md").write_text("正文", encoding="utf-8")
    (fake_raw_dir / ".hidden.md").write_text("隐藏", encoding="utf-8")
    (fake_raw_dir / "~$lock.docx").write_bytes(b"lock")

    processed = []

    class FakeModule(types.SimpleNamespace):
        SUPPORTED_EXTENSIONS = (".md",)
        def process_one(self, path):
            processed.append(Path(path).name)
            return "ok"   # 返回 None 会被 ingest 判定为失败

    fake_mod = FakeModule()
    monkeypatch.setattr(ingest_raw, "PARSERS", [(fake_mod, fake_mod.process_one)])
    failed = ingest_raw.ingest(fake_raw_dir)
    assert failed == []
    assert processed == ["ok.md"]


def test_ingest_records_failed_parses(fake_raw_dir, monkeypatch):
    """解析函数返回 None → 文件计入 failed 列表。"""
    (fake_raw_dir / "a.md").write_text("x", encoding="utf-8")
    (fake_raw_dir / "b.md").write_text("x", encoding="utf-8")

    class FakeModule(types.SimpleNamespace):
        SUPPORTED_EXTENSIONS = (".md",)
        def process_one(self, path):
            return None if Path(path).name == "b.md" else "ok"

    fake_mod = FakeModule()
    monkeypatch.setattr(ingest_raw, "PARSERS", [(fake_mod, fake_mod.process_one)])
    assert ingest_raw.ingest(fake_raw_dir) == ["b.md"]


def test_ingest_unknown_extensions_skipped(fake_raw_dir, monkeypatch, capsys):
    (fake_raw_dir / "a.md").write_text("x", encoding="utf-8")
    (fake_raw_dir / "b.txt").write_text("x", encoding="utf-8")

    class FakeModule(types.SimpleNamespace):
        SUPPORTED_EXTENSIONS = (".md",)
        def process_one(self, path):
            return "ok"

    fake_mod = FakeModule()
    monkeypatch.setattr(ingest_raw, "PARSERS", [(fake_mod, fake_mod.process_one)])
    failed = ingest_raw.ingest(fake_raw_dir)
    assert failed == []
    captured = capsys.readouterr()
    assert ".txt" in captured.out and "跳过" in captured.out


def test_ingest_no_files_returns_none(fake_raw_dir, monkeypatch):
    """无文件时返回 None。"""
    monkeypatch.setattr(ingest_raw, "PARSERS", [])
    assert ingest_raw.ingest(fake_raw_dir) is None


def test_build_ext_map_parsers(fake_raw_dir, monkeypatch):
    """扩展名到解析函数的映射来自各解析器注册的 SUPPORTED_EXTENSIONS。"""
    class M1(types.SimpleNamespace):
        SUPPORTED_EXTENSIONS = (".md",)
        def f(self, path): return "ok"
    class M2(types.SimpleNamespace):
        SUPPORTED_EXTENSIONS = (".doc", ".docx")
        def g(self, path): return "ok"
    monkeypatch.setattr(ingest_raw, "PARSERS", [(M1(), M1.f), (M2(), M2.g)])
    m = ingest_raw.build_ext_map()
    assert m[".md"] == M1.f
    assert m[".doc"] == M2.g
    assert m[".docx"] == M2.g


def test_real_registry_includes_pdf():
    """真实注册表中 .pdf 由 pdf_to_md 处理。"""
    from sources.docproc import pdf_to_md

    assert ingest_raw.build_ext_map()[".pdf"] is pdf_to_md.process_file


# ---- PDF 摄入（spec《PDF 文档解析.md》AC-1、AC-9）----

@pytest.fixture()
def pdf_ingest_env(tmp_path, monkeypatch):
    """把 pdf_to_md 的输出目录指向临时工作区，并替换视觉模型与翻译器。"""
    from sources.docproc import pdf_to_md

    source = tmp_path / "Wiki" / "source"
    images = tmp_path / "Wiki" / "images"
    monkeypatch.setattr(pdf_to_md, "SOURCE_DIR", source)
    monkeypatch.setattr(pdf_to_md, "IMAGES_ROOT", images)

    class _D:
        def describe(self, image_path, blob, prompt=None):
            return "图片描述"

    class _T:
        def translate_all(self, texts):
            return {}

    monkeypatch.setattr(pdf_to_md, "get_image_describer", lambda: _D())
    monkeypatch.setattr(pdf_to_md, "get_translator", lambda: _T())
    return source, images


def test_pdf_ingested(fake_raw_dir, pdf_ingest_env, make_pdf):
    """.pdf 进入真实摄入流程：解析为分页 source md，不报失败。"""
    source, _images = pdf_ingest_env
    pdf = make_pdf([{"texts": [(72, 700, 10, "Page one body")]},
                    {"texts": [(72, 700, 10, "Page two body")]}])
    (fake_raw_dir / pdf.name).write_bytes(pdf.read_bytes())

    assert ingest_raw.ingest(fake_raw_dir) == []
    assert (source / f"{pdf.stem}_page_001.md").is_file()
    assert (source / f"{pdf.stem}_page_002.md").is_file()
    assert "Page one body" in (source / f"{pdf.stem}_page_001.md").read_text(
        encoding="utf-8")


def test_pdf_partial_failure_reported(fake_raw_dir, pdf_ingest_env, make_pdf,
                                      monkeypatch):
    """存在失败页的 PDF 计入 ingest 失败清单（不静默成功），其余页仍产出。"""
    from sources.docproc import pdf_to_md

    source, _images = pdf_ingest_env
    pdf = make_pdf([{"texts": [(72, 700, 10, "Page one body")]},
                    {"texts": [(72, 700, 10, "Page two body")]}])
    (fake_raw_dir / pdf.name).write_bytes(pdf.read_bytes())

    original = pdf_to_md._page_blocks
    seen = {"n": 0}

    def flaky(page, *args, **kwargs):
        seen["n"] += 1
        if seen["n"] == 2:
            raise ValueError("模拟第二页失败")
        return original(page, *args, **kwargs)

    monkeypatch.setattr(pdf_to_md, "_page_blocks", flaky)
    assert ingest_raw.ingest(fake_raw_dir) == [pdf.name]
    # 失败页输出占位提示，成功页照常入库
    assert "Page one body" in (source / f"{pdf.stem}_page_001.md").read_text(
        encoding="utf-8")
    assert "解析失败" in (source / f"{pdf.stem}_page_002.md").read_text(
        encoding="utf-8")


def test_pdf_fake_content_reported_failed(fake_raw_dir, pdf_ingest_env):
    """伪装 .pdf（非 %PDF- 内容）整体失败并计入失败清单。"""
    (fake_raw_dir / "bad.pdf").write_bytes(b"plain text, not a pdf")
    assert ingest_raw.ingest(fake_raw_dir) == ["bad.pdf"]


# ---- word_to_md.split_pages：尾页合并与分页符 ----

def test_split_pages_tail_under_30_percent_merged():
    """尾页字符数 < page_char_limit * 0.3 时并入前一页。"""
    blocks = [{"type": "para", "text": "一" * 600},
              {"type": "para", "text": "二" * 500},
              {"type": "para", "text": "三" * 200}]        # 尾页 200 < 1000*0.3
    pages = word_to_md.split_pages(blocks, 1000)
    assert len(pages) == 1
    assert sum(len(b["text"]) for b in pages[0]) == 1300   # 尾页并入前一页


def test_split_pages_tail_over_30_percent_kept():
    """尾页字符数 ≥ page_char_limit * 0.3 时保留独立页。"""
    blocks = [{"type": "para", "text": "一" * 600},
              {"type": "para", "text": "二" * 500},
              {"type": "para", "text": "三" * 400}]        # 尾页 400 ≥ 1000*0.3
    pages = word_to_md.split_pages(blocks, 1000)
    assert len(pages) == 2


def test_split_pages_break_marker_splits():
    """分页符优先于字符数限制拆分。"""
    blocks = [{"type": "para", "text": "一" * 400, "break_after": True},
              {"type": "para", "text": "二" * 400}]
    pages = word_to_md.split_pages(blocks, 1000)
    assert len(pages) == 2


def test_split_pages_atomic_block_not_truncated():
    """单一块即使超过页限也作为原子页保留，不会被截断。"""
    big_text = "大段文本" * 200
    blocks = [{"type": "para", "text": big_text}]
    pages = word_to_md.split_pages(blocks, 100)
    assert len(pages) == 1
    assert sum(len(b["text"]) for b in pages[0]) > 100   # 未截断


# ---- pipeline.run_step：打包模式直接拒绝（非子进程） ----

def test_run_step_frozen_mode_refuses(monkeypatch):
    """打包模式（sys.frozen）下 run_step 直接返回 False，不启子进程。"""
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(pipeline.subprocess, "run",
                        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("不应调用子进程")),
                        raising=False)
    assert pipeline.run_step("ingest", "sources.kb.ingest_raw", "解析") is False
