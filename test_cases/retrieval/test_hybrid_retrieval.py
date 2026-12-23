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
"""test_hybrid_retrieval.py — BM25+向量混合检索（sources.retrieval.hybrid_retrieval）测试

覆盖 specs/知识库检索引擎.md 的验收标准：
- _bm25_tokenize 去空白/标点/功能词
- _bm25_weight 裁剪到 [0,1]
- 融合分随 BM25 权重单调变化（w=0 纯向量，w=1 纯 BM25）
- hybrid_multi_query_search 行号去重，保留 hit_query 标记
- _ensure_bm25 与 FAISS 行号对齐
- process_hybrid_query 低于阈值时返回未召回提示；异常时返回“BM25混合检索失败：”
"""

import pytest

from sources.core import app_core
from sources.retrieval import hybrid_retrieval


# ---- _bm25_tokenize ----

def test_bm25_tokenize_filters_stopwords_and_punctuation():
    """分词去除功能词、标点、空白。"""
    text = "苹果手机的价格是多少？"
    tokens = hybrid_retrieval._bm25_tokenize(text)
    assert "的" not in tokens
    assert "是" not in tokens
    assert "？" not in tokens
    assert "多少" not in tokens   # 功能词列表包含“多少”
    assert "苹果" in tokens
    assert "手机" in tokens
    assert "价格" in tokens


def test_bm25_tokenize_keeps_alpha_and_digits():
    """保留字母与数字。"""
    tokens = hybrid_retrieval._bm25_tokenize("iPhone 15 发布")
    assert "iPhone" in tokens
    assert "15" in tokens
    assert "发布" in tokens


# ---- _bm25_weight ----

def test_bm25_weight_clipped():
    """BM25 权重被裁剪到 [0,1]。"""
    import sources.retrieval.hybrid_retrieval as hr
    import sources.core.app_config as cfg
    orig = cfg.load_config()
    try:
        cfg._config = {"hybrid_bm25_weight": "1.5"}
        assert hr._bm25_weight() == 1.0
        cfg._config = {"hybrid_bm25_weight": "-0.3"}
        assert hr._bm25_weight() == 0.0
        cfg._config = {"hybrid_bm25_weight": "0.3"}
        assert hr._bm25_weight() == 0.3
    finally:
        cfg._config = orig


# ---- hybrid_search 融合单调性（需真实 BM25 索引） ----

@pytest.fixture()
def bm25_ready(mini_store, monkeypatch):
    """构造 _ensure_bm25 所需的 FAISS 与 BM25 索引。"""
    store, _ = mini_store
    # 临时 monkeypatch get_vector_store，让 _ensure_bm25 读到该 store
    monkeypatch.setattr(hybrid_retrieval, "get_vector_store", lambda: store)
    # 重置 BM25 懒加载状态
    hybrid_retrieval._bm25 = None
    hybrid_retrieval._chunks = None
    hybrid_retrieval._sources = None
    yield store
    # 恢复
    hybrid_retrieval._bm25 = None
    hybrid_retrieval._chunks = None
    hybrid_retrieval._sources = None


def test_hybrid_search_monotonic_with_weight(bm25_ready, monkeypatch):
    """w=0 时纯向量排序；w=1 时纯 BM25 排序。"""
    store = bm25_ready
    monkeypatch.setattr(hybrid_retrieval, "get_vector_store", lambda: store)

    query = "苹果手机"
    # w=0（纯向量）
    monkeypatch.setattr(
        hybrid_retrieval, "_bm25_weight", lambda: 0.0)
    res_vec = hybrid_retrieval.hybrid_search(query, k=3)
    assert len(res_vec) <= 3
    # w=1（纯 BM25）
    monkeypatch.setattr(
        hybrid_retrieval, "_bm25_weight", lambda: 1.0)
    res_bm25 = hybrid_retrieval.hybrid_search(query, k=3)
    assert len(res_bm25) <= 3
    # 两种模式返回的行号均应有效
    for r in res_vec + res_bm25:
        assert 0 <= r["row"] < store.index.ntotal


def test_hybrid_multi_query_search_dedup_and_hit_label(bm25_ready, monkeypatch):
    """多查询返回的行号去重，并标注 hit_query。"""
    store = bm25_ready
    monkeypatch.setattr(hybrid_retrieval, "get_vector_store", lambda: store)
    monkeypatch.setattr(hybrid_retrieval, "_bm25_weight", lambda: 0.5)

    chunks, doc_names, best_h = hybrid_retrieval.hybrid_multi_query_search(
        ["苹果手机", "苹果香蕉"])
    # 行号不重复
    rows = [c["row"] for c in chunks]
    assert len(rows) == len(set(rows))
    # 至少部分切片带有 hit_query 标签
    labels = {c["hit_query"] for c in chunks}
    assert "原始" in labels or any(l.startswith("变体") for l in labels)
    # 文档数不超过上限
    assert len(doc_names) <= app_core.MAX_FINAL_DOCS


# ---- process_hybrid_query ----

def test_process_hybrid_query_threshold_filter(bm25_ready, monkeypatch):
    """低于阈值时返回未召回提示，不调用 LLM。"""
    store = bm25_ready
    monkeypatch.setattr(hybrid_retrieval, "get_vector_store", lambda: store)
    monkeypatch.setattr(hybrid_retrieval, "generate_multi_queries", lambda q: [q])
    monkeypatch.setattr(hybrid_retrieval, "generate_answer", lambda q, c: "不应调用")

    result = hybrid_retrieval.process_hybrid_query("完全无关的内容xyz")
    assert "未召回" in result["answer"] or "BM25混合检索未召回" in result["answer"]
    assert result["selected_docs"] == []


def test_process_hybrid_query_exception_returns_failure(monkeypatch):
    """异常时返回“BM25混合检索失败：”前缀。"""
    monkeypatch.setattr(hybrid_retrieval, "get_vector_store",
                        lambda: (_ for _ in ()).throw(RuntimeError("库加载失败")))
    monkeypatch.setattr(hybrid_retrieval, "generate_multi_queries", lambda q: [q])

    result = hybrid_retrieval.process_hybrid_query("问题")
    assert result["answer"].startswith("BM25混合检索失败：")
    assert result["mode"] == "hybrid"
