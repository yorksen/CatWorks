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
"""test_kb_files.py — 知识库文件管理可测部分

覆盖 specs/知识库文件管理.md 的验收标准：
- clean_wiki 仅清空 Wiki 派生产物，保留 Raw 原始文件
- _derive_source_files 按扩展名精确定位 source md（分页正则匹配）
"""

from pathlib import Path

import pytest

from sources.docproc import doc_deleter
from sources.kb import pipeline


# ---- clean_wiki：保留 Raw，清空产物 ----

@pytest.fixture()
def fake_wiki(tmp_path, monkeypatch):
    """在临时目录构造 Wiki 结构，并 patch pipeline.WIKI_DIR。"""
    wiki = tmp_path / "Workspace" / "Wiki"
    wiki.mkdir(parents=True)
    raw = tmp_path / "Workspace" / "Raw"
    raw.mkdir(parents=True)
    monkeypatch.setattr(pipeline, "WIKI_DIR", wiki)
    return wiki, raw


def test_clean_wiki_removes_derivatives_keeps_raw(fake_wiki):
    """clean_wiki 删除 source/entity/concept/index/db/vector_db/images/.doc_converted，保留 Raw。"""
    wiki, raw = fake_wiki
    (wiki / "source").mkdir()
    (wiki / "source" / "a.md").write_text("src", encoding="utf-8")
    (wiki / "source" / ".cache_123.json").write_text("c", encoding="utf-8")
    (wiki / "entity").mkdir()
    (wiki / "entity" / "e.md").write_text("e", encoding="utf-8")
    (wiki / "concept").mkdir()
    (wiki / "concept" / "c.md").write_text("c", encoding="utf-8")
    (wiki / "index.md").write_text("index", encoding="utf-8")
    (wiki / "wiki_index.db").write_text("db", encoding="utf-8")
    (wiki / "wiki_index.db-wal").write_text("wal", encoding="utf-8")
    (wiki / "vector_db").mkdir()
    (wiki / "vector_db" / "index.faiss").write_text("faiss", encoding="utf-8")
    (wiki / "images").mkdir()
    (wiki / "images" / "x.png").write_text("img", encoding="utf-8")
    (wiki / ".doc_converted").mkdir()
    (wiki / ".doc_converted" / "t.docx").write_text("tmp", encoding="utf-8")
    (raw / "保留.md").write_text("raw", encoding="utf-8")

    ok = pipeline.clean_wiki(assume_yes=True)
    assert ok is True
    assert (raw / "保留.md").exists()
    assert not (wiki / "source" / "a.md").exists()
    assert not (wiki / "entity" / "e.md").exists()
    assert not (wiki / "concept" / "c.md").exists()
    assert not (wiki / "index.md").exists()
    assert not (wiki / "wiki_index.db").exists()
    assert not (wiki / "wiki_index.db-wal").exists()
    assert not (wiki / "vector_db").exists()
    assert not (wiki / "images").exists()
    assert not (wiki / ".doc_converted").exists()


def test_clean_wiki_no_files_returns_true(fake_wiki):
    """无产物时 clean_wiki 直接返回 True。"""
    wiki, raw = fake_wiki
    assert pipeline.clean_wiki(assume_yes=True) is True


def test_clean_wiki_cancel_returns_false(fake_wiki, monkeypatch):
    """未确认时返回 False，不删除任何文件。"""
    wiki, raw = fake_wiki
    (wiki / "source").mkdir()
    (wiki / "source" / "a.md").write_text("src", encoding="utf-8")
    monkeypatch.setattr("builtins.input", lambda _: "n")
    ok = pipeline.clean_wiki(assume_yes=False)
    assert ok is False
    assert (wiki / "source" / "a.md").exists()


# ---- _derive_source_files：分页正则定位 ----

def test_derive_md_same_name():
    """.md 直接对应同名的 source md。"""
    src = Path("/tmp/fake_src")
    # 由于 monkeypatch 路径较麻烦，函数接受 source_dir 参数，直接传临时目录
    assert doc_deleter._derive_source_files("x.md", src) == []


def test_derive_md_exists(tmp_path):
    """.md 存在时返回精确同名文件。"""
    s = tmp_path / "source"
    s.mkdir()
    (s / "x.md").write_text("a", encoding="utf-8")
    assert doc_deleter._derive_source_files("x.md", s) == [s / "x.md"]


def test_derive_docx_pages(tmp_path):
    """.docx 匹配 {stem}_page_数字.md 且仅返回该 stem 的分页。"""
    s = tmp_path / "source"
    s.mkdir()
    (s / "报告_page_001.md").write_text("a", encoding="utf-8")
    (s / "报告_page_002.md").write_text("b", encoding="utf-8")
    (s / "报告_page_010.md").write_text("c", encoding="utf-8")
    (s / "其他_page_001.md").write_text("d", encoding="utf-8")
    (s / "报告_草稿.md").write_text("e", encoding="utf-8")
    res = doc_deleter._derive_source_files("报告.docx", s)
    assert len(res) == 3
    assert [p.name for p in res] == [
        "报告_page_001.md", "报告_page_002.md", "报告_page_010.md"
    ]


def test_derive_unknown_extension(tmp_path):
    """未知扩展名返回空列表。"""
    s = tmp_path / "source"
    s.mkdir()
    assert doc_deleter._derive_source_files("x.txt", s) == []
