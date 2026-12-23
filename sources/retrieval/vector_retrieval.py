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
"""vector_retrieval.py — 向量检索后端流程

流程：
  1. 调用 LLM 将用户问题改写出多个类似问题（Multi-Query，提高召回质量）
  2. 每个问题在 FAISS 向量库中检索最相关的 top-K 切片（多切片可能命中同一文档）
  3. 将 L2 距离换算为绝对余弦相似度（归一化到 0~1，跨查询可比）
  4. 按切片来源对文档去重，按最佳相似度排序，取上限内的完整文档交给 LLM 回答；
     相似度低于阈值的文档不被选用

共享配置、向量库加载与多查询改写见 app_core.py，
向量库由 build_vector_db.py 构建。
"""

import numpy as np

from sources.core.app_core import (
    MAX_FINAL_DOCS,
    VECTOR_K,
    generate_answer,
    generate_multi_queries,
)
from sources.core.context_builder import build_context_with_evidence, strip_links
from sources.core.vector_store import get_vector_store
from sources.core import app_config


def _cosine_from_l2(q_vec, d_vec, l2_sq_dist):
    """由 FAISS 返回的 L2 平方距离与两侧向量的模长，反推绝对余弦相似度，裁剪到 [0, 1]。

    FAISS 的 IndexFlatL2.search 返回的是 **平方** L2 距离：
        l2_sq_dist = ||q - d||^2 = ||q||^2 + ||d||^2 - 2·q·d
    故余弦相似度：
        cos = (||q||^2 + ||d||^2 - l2_sq_dist) / (2 * ||q|| * ||d||)
    文本嵌入的余弦一般落在 [0, 1]，裁剪后作为归一化相似度。
    """
    qn = float(np.linalg.norm(q_vec))
    dn = float(np.linalg.norm(d_vec))
    if qn <= 0 or dn <= 0:
        return 0.0
    cos = (qn * qn + dn * dn - l2_sq_dist) / (2.0 * qn * dn)
    return float(max(0.0, min(1.0, cos)))


def vector_search(queries: list, k: int = VECTOR_K):
    """对多个问题执行 FAISS 相似度检索，返回切片信息与去重后的文档列表。

    返回:
      chunks: [{"source": 文档名, "score": L2距离, "sim": 余弦相似度(0~1),
                "snippet": 切片前200字}, ...]
              （切片内容去重；多个切片可能来自同一文档）
      doc_names: 按来源去重后的文档名列表，按各文档最佳相似度降序，
                 最多 MAX_FINAL_DOCS 篇
      best_sim: source -> 最佳相似度，供阈值过滤使用
    """
    vs = get_vector_store()
    index = vs.index
    ntotal = index.ntotal

    seen_chunk_texts = set()
    chunks = []
    best_sim = {}   # source -> 最高余弦相似度

    for q in queries:
        q_vec = np.array(vs.embeddings.embed_query(q), dtype="float32")
        k = min(ntotal, k) if ntotal > 0 else 0
        if k == 0:
            continue
        distances, indices = index.search(np.array([q_vec], dtype="float32"), k)
        for dist, row in zip(distances[0], indices[0]):
            if row < 0 or row >= ntotal:
                continue
            # 通过 index_to_docstore_id 直接定位 docstore 中的切片
            try:
                doc = vs.docstore.search(vs.index_to_docstore_id[row])
            except Exception:
                continue
            source = doc.metadata.get("source", "")
            sval = float(dist)
            # 由 FAISS 索引重建该切片的向量，换算绝对余弦相似度
            try:
                d_vec = index.reconstruct(int(row))
                sim = _cosine_from_l2(q_vec, d_vec, sval)
            except Exception:
                sim = 0.0
            if source:
                if source not in best_sim or sim > best_sim[source]:
                    best_sim[source] = sim
            if doc.page_content not in seen_chunk_texts:
                seen_chunk_texts.add(doc.page_content)
                chunks.append({
                    "source": source,
                    "score": round(sval, 2),
                    "sim": round(sim, 4),
                    "snippet": strip_links(doc.page_content)[:200],
                })

    doc_names = sorted(best_sim, key=lambda s: best_sim[s], reverse=True)[:MAX_FINAL_DOCS]
    return chunks, doc_names, best_sim


def process_vector_query(query: str) -> dict:
    """向量检索完整流程"""
    threshold = float(app_config.get("retrieval_threshold") or 0.0)
    try:
        # 1. 多查询改写
        rewritten = generate_multi_queries(query)
        # 2. 向量检索 + 文档去重
        chunks, doc_names, best_sim = vector_search(rewritten)
    except Exception as e:
        print(f"  向量检索异常: {e}")
        return {
            "mode": "vector",
            "rewritten_queries": [],
            "entities": [],
            "doc_sets": {},
            "recalled_chunks": [],
            "graph": {"nodes": [], "edges": []},
            "selected_docs": [],
            "context": "",
            "answer": f"向量检索失败：{e}",
        }

    # 阈值过滤：仅保留相似度 >= 阈值的文档
    selected = [d for d in doc_names if best_sim.get(d, 0.0) >= threshold]
    if not selected:
        return {
            "mode": "vector",
            "rewritten_queries": rewritten,
            "entities": [],
            "doc_sets": {},
            "recalled_chunks": chunks,
            "graph": {"nodes": [], "edges": []},
            "selected_docs": [],
            "context": "",
            "answer": f"向量检索未召回到相似度 ≥ {threshold:.2f} 的相关文档。",
        }

    # 3. 去重后的完整文档构建上下文（以命中切片位置为中心取窗口）并生成回答
    context = build_context_with_evidence(selected, chunks)
    answer = generate_answer(query, context)

    return {
        "mode": "vector",
        "rewritten_queries": rewritten,
        "entities": [],
        "doc_sets": {},
        "recalled_chunks": chunks,
        "graph": {"nodes": [], "edges": []},
        "selected_docs": selected,
        "context": context,
        "answer": answer,
    }
