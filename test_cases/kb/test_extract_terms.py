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
"""test_extract_terms.py — 术语抽取（sources.kb.extract_terms）单元测试

覆盖 specs/索引库与向量库构建.md 的验收标准：
- 抽取的术语长度均 ≤ 30 字符（MAX_TERM_LEN 常量与调用方过滤约定）
- LLM 抽取结果去重、解析健壮（extract_from_doc / extract_json）
- 术语文件名清洗（sanitize_filename，含 / → _ 变体约定的上游）

LLM 调用全部 mock（patch sources.core.app_core.call_llm），不访问网络；
真实 LLM 幻觉词过滤与并发写保护见 test_doc_rebuilder.py 的 _extract_one 用例。
"""

import time

import pytest

from sources.core import app_core
from sources.kb import extract_terms


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch):
    """重试逻辑中的 time.sleep 一律置空，避免拖慢用例。"""
    monkeypatch.setattr(time, "sleep", lambda *_a, **_kw: None)


# ---- 常量约定（验收标准：术语最长 30、上限 150 候选、最多 3 次重试） ----

def test_constants_match_spec():
    assert extract_terms.MAX_TERM_LEN == 30
    assert extract_terms.MAX_RETRY == 3


# ---- sanitize_filename：术语转文件名的清洗规则 ----

def test_sanitize_filename_replaces_illegal_chars():
    assert extract_terms.sanitize_filename('a/b\\c:d*e?f"g<h>i|j') == "a_b_c_d_e_f_g_h_i_j"


def test_sanitize_filename_strips_dots_spaces_and_blanks():
    assert extract_terms.sanitize_filename("  术语  ") == "术语"
    assert extract_terms.sanitize_filename("..术语..") == "术语"
    assert extract_terms.sanitize_filename(" . ") == ""


def test_sanitize_filename_truncates_to_80():
    name = "长" * 100
    assert extract_terms.sanitize_filename(name) == "长" * 80


# ---- extract_json：从 LLM 响应中提取 JSON 对象 ----

def test_extract_json_plain_object():
    assert extract_terms.extract_json('{"entity": ["甲"], "concept": []}') == {
        "entity": ["甲"], "concept": []}


def test_extract_json_wrapped_in_prose():
    text = '好的，结果如下：\n{"entity": ["甲"]}\n以上。'
    assert extract_terms.extract_json(text) == {"entity": ["甲"]}


def test_extract_json_invalid_returns_none():
    assert extract_terms.extract_json("这不是 JSON") is None
    assert extract_terms.extract_json("{未闭合") is None


# ---- jieba_candidates：分词候选（去重、长度≥2、上限 cap） ----

def test_jieba_candidates_dedup_and_min_len():
    text = "苹果公司发布了新产品，苹果公司股价大涨，苹果公司前景广阔"
    cands = extract_terms.jieba_candidates(text)
    assert len(cands) == len(set(cands))          # 去重
    assert all(len(w) >= 2 for w in cands)        # 长度均 ≥ 2
    assert "苹果公司" in cands


def test_jieba_candidates_respects_cap():
    text = "、".join(f"术语{i}号" for i in range(300))
    cands = extract_terms.jieba_candidates(text, cap=10)
    assert len(cands) <= 10


# ---- extract_from_doc：LLM 抽取（mock call_llm） ----

def test_extract_from_doc_parses_and_dedups(monkeypatch):
    """合法 JSON：去空白、去重保序，实体与概念分别返回。"""
    monkeypatch.setattr(
        app_core, "call_llm",
        lambda *a, **kw: '{"entity": [" 甲 ", "甲", "乙"], "concept": ["丙", "丙"]}',
    )
    ents, cons = extract_terms.extract_from_doc("正文", ["甲"])
    assert ents == ["甲", "乙"]
    assert cons == ["丙"]


def test_extract_from_doc_retries_then_succeeds(monkeypatch):
    """第一次返回非法 JSON，第二次合法：重试后取到结果。"""
    calls = []

    def fake_call_llm(*a, **kw):
        calls.append(1)
        return "不是JSON" if len(calls) == 1 else '{"entity": ["甲"], "concept": []}'

    monkeypatch.setattr(app_core, "call_llm", fake_call_llm)
    ents, cons = extract_terms.extract_from_doc("正文", [])
    assert ents == ["甲"]
    assert len(calls) == 2


def test_extract_from_doc_all_fail_returns_empty(monkeypatch):
    """LLM 持续返回 None：重试 MAX_RETRY 次后返回空列表，不抛异常。"""
    calls = []

    def fake_call_llm(*a, **kw):
        calls.append(1)
        return None

    monkeypatch.setattr(app_core, "call_llm", fake_call_llm)
    ents, cons = extract_terms.extract_from_doc("正文", [])
    assert (ents, cons) == ([], [])
    assert len(calls) == extract_terms.MAX_RETRY


def test_extract_from_doc_non_dict_json_retries_then_empty(monkeypatch):
    """返回 JSON 数组（非对象）视为解析失败，重试后返回空。"""
    monkeypatch.setattr(app_core, "call_llm", lambda *a, **kw: '["甲", "乙"]')
    ents, cons = extract_terms.extract_from_doc("正文", [])
    assert (ents, cons) == ([], [])


def test_extract_from_doc_exception_retries(monkeypatch):
    """LLM 调用抛异常同样走重试路径，最终返回空列表。"""
    def boom(*a, **kw):
        raise RuntimeError("网络异常")

    monkeypatch.setattr(app_core, "call_llm", boom)
    ents, cons = extract_terms.extract_from_doc("正文", [])
    assert (ents, cons) == ([], [])


# ---- strip_wiki_markup：抽取候选前还原 [[X]] 为纯文本 ----

def test_strip_wiki_markup():
    assert extract_terms.strip_wiki_markup("见[[机器学习]]与[[深度学习|别名]]") \
        == "见机器学习与深度学习|别名"
