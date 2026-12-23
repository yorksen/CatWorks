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
"""test_vector_retrieval.py — 向量检索（sources.retrieval.vector_retrieval）测试

覆盖 specs/知识库检索引擎.md 的验收标准：
- _cosine_from_l2 由 L2 距离反推余弦相似度，裁剪到 [0,1]
- vector_search 限制 k、切片内容去重、文档按最佳相似度降序、最多 MAX_FINAL_DOCS 篇
- process_vector_query 低于阈值时返回未召回提示；异常时返回“向量检索失败：”
"""

import numpy as np
import pytest

from sources.core import app_core
from sources.retrieval import vector_retrieval


# ---- _cosine_from_l2 ----

def test_cosine_from_l2_identical():
    """相同向量 L2 距离为 0，余弦应为 1。"""
    v = np.array([1.0, 2.0, 3.0])
    assert vector_retrieval._cosine_from_l2(v, v, 0.0) == pytest.approx(1.0)


def test_cosine_from_l2_orthogonal():
    """正交向量余弦应为 0。"""
    q = np.array([1.0, 0.0])
    d = np.array([0.0, 1.0])
    l2_sq = float(np.sum((q - d) ** 2))
    assert vector_retrieval._cosine_from_l2(q, d, l2_sq) == pytest.approx(0.0)


def test_cosine_from_l2_clipped_to_zero_one():
    """极端距离下余弦被裁剪到 [0, 1]。"""
    q = np.array([1.0])
    d = np.array([1.0])
    # 人为构造一个使公式结果 >1 的负距离
    assert vector_retrieval._cosine_from_l2(q, d, -1.0) == 1.0
    # 零模向量安全返回 0
    assert vector_retrieval._cosine_from_l2(np.array([0.0]), d, 0.0) == 0.0


# ---- vector_search ----

def test_vector_search_limits_and_dedup(mini_store, fake_embeddings, monkeypatch):
    """k 限制、同文本切片去重、文档按最佳相似度排序。"""
    store, _ = mini_store
    monkeypatch.setattr(vector_retrieval, "get_vector_store", lambda: store)

    chunks, doc_names, best_sim = vector_retrieval.vector_search(
        ["苹果手机"], k=2)
    # k=2 时最多返回 2 个切片（可能去重后更少）
    assert len(chunks) <= 2
    # 相同文本切片不重复出现
    texts = [c["snippet"] for c in chunks]
    assert len(texts) == len(set(texts))
    # 文档按最佳相似度降序
    sims = [best_sim[d] for d in doc_names]
    assert sims == sorted(sims, reverse=True)


def test_vector_search_max_final_docs(mini_store, fake_embeddings, monkeypatch):
    """返回文档数不超过 MAX_FINAL_DOCS。"""
    store, _ = mini_store
    monkeypatch.setattr(vector_retrieval, "get_vector_store", lambda: store)

    chunks, doc_names, _ = vector_retrieval.vector_search(
        ["苹果手机", "香蕉", "云栖大会"], k=3)
    assert len(doc_names) <= app_core.MAX_FINAL_DOCS


# ---- process_vector_query ----

def test_process_vector_query_threshold_filter(mini_store, fake_embeddings, monkeypatch):
    """相似度低于阈值时返回未召回提示，不调用 LLM。"""
    store, _ = mini_store
    monkeypatch.setattr(vector_retrieval, "get_vector_store", lambda: store)
    monkeypatch.setattr(vector_retrieval, "generate_multi_queries",
                        lambda q: [q])
    monkeypatch.setattr(vector_retrieval, "generate_answer",
                        lambda q, c: "不应调用")

    # 用一个与所有切片都正交无关的查询
    result = vector_retrieval.process_vector_query("完全无关的内容xyz")
    assert "未召回" in result["answer"] or "向量检索未召回" in result["answer"]
    assert result["selected_docs"] == []


def test_process_vector_query_exception_returns_failure(mini_store, fake_embeddings, monkeypatch):
    """检索异常时返回“向量检索失败：”前缀。"""
    def boom():
        raise RuntimeError("库不存在")

    monkeypatch.setattr(vector_retrieval, "get_vector_store", boom)
    monkeypatch.setattr(vector_retrieval, "generate_multi_queries", lambda q: [q])

    result = vector_retrieval.process_vector_query("任意问题")
    assert result["answer"].startswith("向量检索失败：")
    assert result["mode"] == "vector"


def test_process_vector_query_success(mini_store, fake_embeddings, monkeypatch):
    """正常流程返回选中-doc、上下文与回答。"""
    store, _ = mini_store
    monkeypatch.setattr(vector_retrieval, "get_vector_store", lambda: store)
    monkeypatch.setattr(vector_retrieval, "generate_multi_queries",
                        lambda q: [q])
    monkeypatch.setattr(vector_retrieval, "build_context_with_evidence",
                        lambda docs, chunks: "上下文")
    monkeypatch.setattr(vector_retrieval, "generate_answer",
                        lambda q, c: f"回答:{q}")

    result = vector_retrieval.process_vector_query("苹果手机")
    assert result["answer"] == "回答:苹果手机"
    assert result["mode"] == "vector"
    assert result["selected_docs"]
