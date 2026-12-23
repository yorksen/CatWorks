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
"""test_gen_index.py — 总索引生成（sources.kb.gen_index）单元测试

覆盖 specs/索引库与向量库构建.md 第 4 节「总索引生成」相关验收点：
- 术语/源文档清单按 BATCH_SIZE=200 分批（build_term_batches / build_source_batches）
- 分批结果串行聚合：遗漏项归入「其他」，文件名 _→/ 变体经 lookup 还原
- index.md 内容结构：YAML frontmatter 计数、概念/实体/源文档三大目录、链接格式
- call_llm 重试与 JSON 解析（mock app_core.call_llm，不访问网络）
"""

import time

import pytest

from sources.core import app_core
from sources.kb import gen_index


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch):
    """重试逻辑中的 time.sleep 一律置空，避免拖慢用例。"""
    monkeypatch.setattr(time, "sleep", lambda *_a, **_kw: None)


# ---- 常量约定（BATCH_SIZE=200、MAX_TOKENS=8192、MAX_RETRY=3） ----

def test_constants_match_spec():
    assert gen_index.BATCH_SIZE == 200
    assert gen_index.MAX_TOKENS == 8192
    assert gen_index.MAX_RETRY == 3


# ---- extract_json：从 LLM 响应中提取 JSON 数组 ----

def test_extract_json_plain_array():
    assert gen_index.extract_json('[{"term": "甲"}]') == [{"term": "甲"}]


def test_extract_json_wrapped_in_prose():
    assert gen_index.extract_json('结果：[{"a": 1}]\n完毕') == [{"a": 1}]


def test_extract_json_invalid_returns_none():
    assert gen_index.extract_json("不是 JSON") is None
    assert gen_index.extract_json('{"对象": "而非数组"}') == {"对象": "而非数组"}


# ---- 分批规范 ----

def test_build_term_batches_split_and_lookup():
    terms = [f"术语{i}" for i in range(250)] + ["纽约_新泽西"]
    specs, lookup = gen_index.build_term_batches(terms, "实体")
    assert len(specs) == 2                       # 251 个术语按 200 分批 → 2 批
    assert specs[0]["batch"] == terms[:200]
    assert specs[1]["batch"] == terms[200:]
    assert specs[0]["batch_num"] == 1 and specs[0]["n_batches"] == 2
    assert specs[1]["batch_num"] == 2
    assert all(s["kind"] == "terms" and s["term_type"] == "实体" for s in specs)
    # lookup 含 _ → / 变体还原映射
    assert lookup["纽约_新泽西"] == "纽约_新泽西"
    assert lookup["纽约/新泽西"] == "纽约_新泽西"


def test_build_term_batches_empty():
    specs, lookup = gen_index.build_term_batches([], "概念")
    assert specs == []
    assert lookup == {}


def test_build_source_batches():
    sources = [f"文档{i}" for i in range(205)]
    specs = gen_index.build_source_batches(sources)
    assert len(specs) == 2
    assert specs[0]["batch"] == sources[:200]
    assert specs[1]["batch"] == sources[200:]
    assert all(s["kind"] == "sources" for s in specs)


# ---- 聚合：主线程串行聚合分批结果 ----

def test_aggregate_terms_maps_variants_and_fills_missing():
    terms = ["甲", "乙", "丙_丁"]
    specs, lookup = gen_index.build_term_batches(terms, "概念")
    results = [[
        {"term": "甲", "category": "框架", "desc": "说明甲"},
        {"term": "丙/丁", "category": "赛事", "desc": ""},   # 变体名需经 lookup 还原
    ]]
    data = gen_index.aggregate_terms(terms, specs, results)
    assert data["甲"] == ("框架", "说明甲")
    assert data["丙_丁"] == ("赛事", "")
    assert data["乙"] == ("其他", "")            # 遗漏术语归入「其他」


def test_aggregate_terms_empty_specs():
    data = gen_index.aggregate_terms(["甲"], [], [])
    assert data == {"甲": ("其他", "")}


def test_aggregate_sources_fills_missing():
    specs = gen_index.build_source_batches(["a", "b", "c"])
    results = [[{"title": "a", "category": "体育"}]]
    data = gen_index.aggregate_sources(["a", "b", "c"], specs, results)
    assert data == {"a": "体育", "b": "其他", "c": "其他"}


# ---- call_llm：重试与解析（mock app_core.call_llm） ----

def test_call_llm_returns_list(monkeypatch):
    monkeypatch.setattr(app_core, "call_llm", lambda *a, **kw: '[{"term": "甲"}]')
    assert gen_index.call_llm([{"role": "user", "content": "x"}]) == [{"term": "甲"}]


def test_call_llm_retries_on_failure(monkeypatch):
    calls = []

    def fake(*a, **kw):
        calls.append(1)
        return None if len(calls) == 1 else '[{"term": "甲"}]'

    monkeypatch.setattr(app_core, "call_llm", fake)
    assert gen_index.call_llm([]) == [{"term": "甲"}]
    assert len(calls) == 2


def test_call_llm_gives_up_after_max_retry(monkeypatch):
    monkeypatch.setattr(app_core, "call_llm", lambda *a, **kw: None)
    assert gen_index.call_llm([]) is None


def test_call_llm_non_list_json_gives_up(monkeypatch):
    monkeypatch.setattr(app_core, "call_llm", lambda *a, **kw: '{"不是": "数组"}')
    assert gen_index.call_llm([]) is None


# ---- generate_index：index.md 内容结构 ----

def test_generate_index_structure():
    entity_data = {"华为": ("公司", "科技企业")}
    concept_data = {"云栖大会": ("会议", "")}
    source_data = {"年度报告": "资料"}
    counts = {"source": 1, "entity": 1, "concept": 1}

    content = gen_index.generate_index(entity_data, concept_data, source_data, counts)

    # YAML frontmatter 与计数
    assert content.startswith("---\ntype: index")
    assert "source-count: 1" in content
    assert "entity-count: 1" in content
    assert "concept-count: 1" in content
    # 三大目录章节与链接格式
    assert "## 一、概念体系目录（concepts）" in content
    assert "## 二、实体对象目录（entities）" in content
    assert "## 三、原始资料索引（sources）" in content
    assert "[[concept/云栖大会]]" in content
    assert "[[entity/华为]] — 科技企业" in content   # 有 desc 时附说明
    assert "[[source/年度报告]]" in content
    # 分类小标题
    assert "### 会议" in content and "### 公司" in content and "### 资料" in content
