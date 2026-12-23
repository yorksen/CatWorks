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
"""test_context_builder.py — 检索上下文构建（specs/知识库检索引擎.md 第 5 节）

覆盖验收标准：
- strip_links 去除 [[wikilink]] 标记，上下文文本中不出现 [[ ]] 链接标记
- 进入上下文的文档单篇 <= MAX_DOC_CHARS(1500) 字符，总量 <= MAX_TOTAL_CONTEXT(12000)
- build_context_with_evidence 围绕命中锚点截取证据片段，
  解决"检索命中、截断丢失"（相关段落靠近文末时仍进入上下文）
- 命中无法定位时切片文本本身作为证据纳入；无证据文档退化为文档头部
"""

import pytest

from sources.core import context_builder as cb


@pytest.fixture()
def source_dir(tmp_path, monkeypatch):
    """把源文档目录重定向到临时目录，返回该目录。"""
    d = tmp_path / "source"
    d.mkdir()
    monkeypatch.setattr(cb, "SOURCE_DIR", d)
    return d


def _write_doc(source_dir, name: str, text: str):
    (source_dir / name).write_text(text, encoding="utf-8")


# ---- strip_links ----

def test_strip_links_removes_wikilink_marks():
    """[[X]] 还原为 X，可处理多处标记。"""
    assert cb.strip_links("见 [[目标页]] 与 [[另一页]] 的内容") == "见 目标页 与 另一页 的内容"


def test_strip_links_keeps_plain_text():
    """无标记文本与不完整标记保持不变。"""
    assert cb.strip_links("普通文本") == "普通文本"
    assert cb.strip_links("单边 [[未闭合") == "单边 [[未闭合"


# ---- load_doc_content ----

def test_load_doc_content_truncates_and_strips(source_dir):
    """单篇文档去除链接标记并截断到 MAX_DOC_CHARS。"""
    _write_doc(source_dir, "a.md", "见 [[链接]] " + "文" * 3000)
    content = cb.load_doc_content("a.md")
    assert len(content) == cb.MAX_DOC_CHARS
    assert "[[" not in content
    assert content.startswith("见 链接 ")


def test_load_doc_content_missing_returns_empty(source_dir):
    """文档不存在时返回空字符串。"""
    assert cb.load_doc_content("不存在.md") == ""


# ---- build_context（头部截断拼接）----

def test_build_context_block_format(source_dir):
    """上下文块以 --- 文档：名 --- 开头并含正文。"""
    _write_doc(source_dir, "a.md", "正文内容")
    result = cb.build_context(["a.md"])
    assert result.startswith("--- 文档：a.md ---\n正文内容")


def test_build_context_skips_missing_and_empty(source_dir):
    """缺失文档与空文档不进入上下文。"""
    _write_doc(source_dir, "empty.md", "")
    _write_doc(source_dir, "a.md", "正文")
    result = cb.build_context(["缺失.md", "empty.md", "a.md"])
    assert "缺失.md" not in result
    assert "empty.md" not in result
    assert "a.md" in result


def test_build_context_respects_total_budget(source_dir):
    """总量超出 MAX_TOTAL_CONTEXT 时靠后文档被截断或丢弃。"""
    for i in range(10):
        _write_doc(source_dir, f"d{i}.md", "填" * cb.MAX_DOC_CHARS)
    result = cb.build_context([f"d{i}.md" for i in range(10)])
    # 10 篇 * (1500 + 块头) > 12000：第 9、10 篇进不了上下文
    assert "--- 文档：d8.md ---" not in result
    assert "--- 文档：d9.md ---" not in result
    assert len(result) <= cb.MAX_TOTAL_CONTEXT + 10  # join 分隔符开销


# ---- _locate_spans / _windows_within_budget ----

def test_locate_spans_normalizes_whitespace():
    """锚点与原文的空白差异（换行/空格）不影响定位。"""
    text = "开头 关键句 ABC 内容 XYZ长锚点 结尾"
    spans = cb._locate_spans(text, ["关键句ABC内容XYZ长锚点"])
    assert len(spans) == 1
    s, e = spans[0]
    assert text[s:e + 1].replace(" ", "") == "关键句ABC内容XYZ长锚点"


def test_locate_spans_skips_short_anchors():
    """过短锚点（去空白后 < 8 字符）不参与定位。"""
    assert cb._locate_spans("一二三四五六七八九十", ["一二三"]) == []


def test_locate_spans_merges_overlapping():
    """重叠命中区间合并为一个。"""
    text = "ABCDEFGHIJKLMNOPQRST"
    spans = cb._locate_spans(text, ["ABCDEFGHIJKL", "IJKLMNOPQRST"])
    assert spans == [(0, 19)]


def test_locate_spans_returns_sorted_disjoint():
    """不相交命中区间按起始位置排序返回。"""
    text = "AAAAAAAAAAAA" + "间隔" * 10 + "BBBBBBBBBBBB"
    spans = cb._locate_spans(text, ["BBBBBBBBBBBB", "AAAAAAAAAAAA"])
    assert len(spans) == 2
    assert spans[0][0] < spans[1][0]
    s, e = spans[0]
    assert text[s:e + 1] == "AAAAAAAAAAAA"


def test_windows_within_budget_stops_at_full_coverage():
    """窗口扩展到覆盖全文即停止，窗口总长不超出预算。"""
    windows = cb._windows_within_budget([(50, 60)], text_len=100, budget=5000)
    assert windows == [(0, 100)]


def test_windows_within_budget_caps_window_length():
    """窗口长度按预算裁剪。"""
    windows = cb._windows_within_budget([(5, 5)], text_len=10000, budget=30)
    assert sum(e - s for s, e in windows) <= 30


# ---- build_context_with_evidence（证据感知）----

def test_evidence_window_recovers_tail_hit(source_dir):
    """命中段落位于头部截断范围之外时，证据感知版仍能将其纳入上下文。"""
    hit = "关键命中段落ABC内容XYZ"
    _write_doc(source_dir, "doc.md", "开头" + "填" * 1998 + hit + "尾" * 100)
    chunks = [{"source": "doc.md", "snippet": hit}]

    plain = cb.build_context(["doc.md"])
    assert hit not in plain  # 头部截断丢失命中段落

    result = cb.build_context_with_evidence(["doc.md"], chunks)
    assert hit in result


def test_evidence_window_keeps_hit_at_very_end_of_long_doc(source_dir):
    """命中段落紧贴超长文档文末时，仍应进入上下文（spec：保证相关段落进入上下文）。"""
    hit = "关键命中段落ABC内容XYZ"
    _write_doc(source_dir, "doc.md", "开头" + "填" * 3000 + hit + "结尾")
    chunks = [{"source": "doc.md", "snippet": hit}]

    result = cb.build_context_with_evidence(["doc.md"], chunks)
    assert hit in result


def test_evidence_fallback_uses_snippet_when_unlocatable(source_dir):
    """命中无法定位时，切片文本本身作为证据纳入上下文。"""
    _write_doc(source_dir, "doc.md", "文档正文内容")
    chunks = [{"source": "doc.md", "snippet": "召回切片原文不在文档中的内容"}]
    result = cb.build_context_with_evidence(["doc.md"], chunks)
    assert "召回切片原文不在文档中的内容" in result


def test_evidence_deduplicates_snippets(source_dir):
    """定位失败时相同切片文本只纳入一次。"""
    _write_doc(source_dir, "doc.md", "文档正文内容")
    snippet = "无法定位的重复切片内容"
    chunks = [{"source": "doc.md", "snippet": snippet},
              {"source": "doc.md", "snippet": snippet}]
    result = cb.build_context_with_evidence(["doc.md"], chunks)
    assert result.count(snippet) == 1


def test_doc_without_evidence_falls_back_to_head(source_dir):
    """无切片证据的文档退化为文档头部（与 build_context 一致）。"""
    _write_doc(source_dir, "doc.md", "头" + "填" * 3000)
    result = cb.build_context_with_evidence(["doc.md"], [])
    assert "头" + "填" * (cb.MAX_DOC_CHARS - 1) in result


def test_evidence_chunks_without_source_or_snippet_ignored(source_dir):
    """缺 source / snippet 的切片条目被忽略。"""
    _write_doc(source_dir, "doc.md", "正文")
    chunks = [{"snippet": "无来源"}, {"source": "doc.md"}, {}]
    result = cb.build_context_with_evidence(["doc.md"], chunks)
    assert "正文" in result


def test_evidence_result_contains_no_wikilinks(source_dir):
    """上下文文本中不出现 [[ ]] 链接标记。"""
    _write_doc(source_dir, "doc.md", "见 [[页面甲]] 与 [[页面乙]]")
    result = cb.build_context_with_evidence(
        ["doc.md"], [{"source": "doc.md", "snippet": "页面甲"}])
    assert "[[" not in result
    assert "页面甲" in result
