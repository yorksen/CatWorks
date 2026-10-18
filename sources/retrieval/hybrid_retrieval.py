#!/usr/bin/env python
"""hybrid_retrieval.py — BM25 + 向量混合检索后端流程

与向量检索类似，但每个问题的切片得分由两种相似度加权融合确定：
  1. 调用 LLM 将用户问题改写出多个类似问题（Multi-Query）
  2. 对每个问题分别计算：
       - BM25Okapi 词面相似度（jieba 中文分词）
       - FAISS 向量相似度（L2 距离归一化为 0-1 得分）
     按权重加权融合（BM25 权重可在设置页调整，默认 50%）
  3. 聚合多查询命中的切片，按来源对文档去重，取上限内完整文档交 LLM 回答

BM25 索引在进程内懒加载构建（706 切片，jieba 分词，亚秒级），无需额外 pipeline 步骤。
共享配置、向量库加载与多查询改写见 app_core.py。
"""

import math
import re
import numpy as np
import jieba
from rank_bm25 import BM25Okapi

from sources.core.app_core import (
    MAX_FINAL_DOCS,
    generate_answer,
    generate_multi_queries,
)
from sources.core.context_builder import build_context_with_evidence, strip_links
from sources.core.vector_store import get_vector_store
from sources.retrieval.vector_retrieval import _cosine_from_l2
from sources.core import app_config

# ===== 混合检索参数 =====
HYBRID_K = 4         # 单个问题在混合检索中返回的切片数（参考脚本取 4）


def _bm25_weight() -> float:
    """BM25 在融合分中的权重（0~1），来自设置页 hybrid_bm25_weight，默认 0.5。
    融合分 hybrid = (1-w) * 向量余弦 + w * BM25 归一化分。
    """
    try:
        return max(0.0, min(1.0, float(app_config.get("hybrid_bm25_weight"))))
    except (TypeError, ValueError):
        return 0.5


# ---------- BM25 索引（与 FAISS 切片按行号对齐）----------

_bm25 = None
_chunks = None       # 行号顺序的切片文本
_sources = None      # 行号顺序的源文档名

# 分词时丢弃的功能词（短切片粒度下这些词 IDF 不低，但只反映疑问句式，
# 巧合命中会把不相关文档的分数抬高）。建索引与查询必须用同一套过滤规则。
_BM25_STOPWORDS = {
    "的", "了", "和", "与", "或", "在", "是", "我", "你", "他", "她", "它", "们",
    "这", "那", "之", "其", "以", "及", "等", "也", "都", "就", "还", "又", "把",
    "被", "让", "给", "对", "向", "从", "到", "为", "中", "上", "下", "里", "吗",
    "呢", "吧", "啊", "呀", "哦", "哈", "么", "什么", "如何", "怎么", "怎样",
    "为什么", "哪", "哪里", "哪些", "谁", "多少", "几", "请", "用", "有", "没有",
    "不", "没", "个", "能", "会", "可以", "需要", "关于", "对于", "以及", "或者",
    "还是", "但是", "可是", "然后", "因为", "所以", "如果", "虽然", "而且", "并且",
    "一个", "一句", "一句话", "一些", "这个", "那个",
}
# 仅保留含中文/字母/数字的词元，顺带滤掉 ？，。！「」（）等标点
_TOKEN_KEEP = re.compile(r"[0-9A-Za-z\u4e00-\u9fff]")


def _bm25_tokenize(text: str):
    """BM25 专用分词：jieba 粗切后去空白、标点与功能词。建索引/查询共用。"""
    return [
        t for t in jieba.cut(text)
        if t.strip() and _TOKEN_KEEP.search(t) and t not in _BM25_STOPWORDS
    ]


def _ensure_bm25():
    """从 FAISS 库导出行号对齐的切片并构建 BM25 索引（只构建一次）"""
    global _bm25, _chunks, _sources
    if _bm25 is not None:
        return
    vs = get_vector_store()
    chunks, sources = [], []
    # FAISS 行号 0..ntotal-1，经 docstore 取出对应切片内容与来源
    for row in range(vs.index.ntotal):
        doc = vs.docstore.search(vs.index_to_docstore_id[row])
        chunks.append(doc.page_content)
        sources.append(doc.metadata.get("source", ""))
    _chunks, _sources = chunks, sources
    tokenized = [_bm25_tokenize(c) for c in chunks]
    _bm25 = BM25Okapi(tokenized)


def _vector_cosine_scores(query: str, q_vec):
    """对单个问题执行 FAISS 检索，返回 {行号: 绝对余弦相似度(0~1)}。

    余弦相似度由 L2 距离与两侧向量模长反推（见 vector_retrieval._cosine_from_l2），
    是跨查询可比的绝对相似度，而非按最大值归一化的相对分。
    """
    vs = get_vector_store()
    index = vs.index
    ntotal = index.ntotal
    k = min(ntotal, HYBRID_K * 3) if ntotal > 0 else 0
    if k == 0:
        return {}
    distances, indices = index.search(np.array([q_vec], dtype="float32"), k)
    out = {}
    for dist, row in zip(distances[0], indices[0]):
        if row < 0 or row >= ntotal:
            continue
        try:
            d_vec = index.reconstruct(int(row))
            out[int(row)] = _cosine_from_l2(q_vec, d_vec, float(dist))
        except Exception:
            out[int(row)] = 0.0
    return out


def hybrid_search(query: str, k: int = HYBRID_K):
    """对单个问题执行 BM25 + 向量加权融合检索。

    两路相似度均归一化到 [0, 1]（都是跨查询可比的绝对分）：
      - BM25 原始分除以查询的理论满分 ΣIDF（不相关查询得分趋近 0）
      - 向量用绝对余弦相似度
    最终相似度 hybrid = (1-w) * 向量余弦 + w * BM25 归一化分，w 为设置页的 BM25 权重。

    返回 [{"row", "source", "bm25", "vector", "hybrid", "snippet"}, ...]，按融合分降序。
    """
    _ensure_bm25()

    # --- BM25 原始分 → 理论最大值归一化（绝对相似度，跨查询可比）---
    # BM25Okapi 中每个查询词的得分 = idf(词) × 词频饱和项，饱和项上界为 1，
    # 故一条查询的理论满分 = Σ idf(查询词)。用理论满分而非“本次实际最高分”
    # 归一化：不相关查询只偶然命中少数词，归一化后得分仍然很低，top 文档不会
    # 被强行抬到 1.0。语料中不存在的词按理论最大 IDF=ln(2N+1) 计入分母，
    # 避免核心词未命中却不扣分。
    q_tokens = _bm25_tokenize(query)
    if not q_tokens:
        bm25_norm = np.zeros(len(_chunks))
    else:
        bm25_raw = _bm25.get_scores(q_tokens)
        idf_table = _bm25.idf
        idf_unknown = math.log(2.0 * len(_chunks) + 1.0)
        idf_sum = 0.0
        for t in q_tokens:
            idf_val = idf_table.get(t)
            if idf_val is None:
                idf_val = idf_unknown
            idf_sum += max(0.0, float(idf_val))
        if idf_sum > 0:
            bm25_norm = np.clip(bm25_raw / idf_sum, 0.0, 1.0)
        else:
            bm25_norm = np.zeros_like(bm25_raw)

    # --- 向量绝对余弦相似度 ---
    vs = get_vector_store()
    q_vec = np.array(vs.embeddings.embed_query(query), dtype="float32")
    vector_cos = _vector_cosine_scores(query, q_vec)

    # --- 加权融合（对所有切片计算，再取 top-k）---
    # w 为 BM25 权重（设置页可调），向量余弦权重为 1-w
    w = _bm25_weight()
    scored = []
    for row in range(len(_chunks)):
        b = float(bm25_norm[row])
        v = float(vector_cos.get(row, 0.0))
        scored.append((row, (1.0 - w) * v + w * b, b, v))
    scored.sort(key=lambda x: x[1], reverse=True)

    results = []
    for row, h, b, v in scored[:k]:
        results.append({
            "row": row,
            "source": _sources[row],
            "bm25": round(b, 3),
            "vector": round(v, 3),
            "hybrid": round(h, 3),
            "snippet": strip_links(_chunks[row])[:200],
        })
    return results


# ---------- 多查询混合检索 + 文档去重 ----------

def hybrid_multi_query_search(queries: list):
    """对多个改写问题分别混合检索，返回切片信息与去重后的文档列表。

    返回:
      chunks: 行号去重的切片（保留最佳融合分与命中问题）；多个切片可来自同一文档
      doc_names: 按来源去重的文档名，按各文档最佳融合分降序，最多 MAX_FINAL_DOCS 篇
      best_hybrid: source -> 该文档命中切片的最高融合分（最终相似度），供阈值过滤
    """
    seen_rows = set()
    chunks = []
    best_hybrid = {}   # source -> 该文档命中切片的最高融合分

    for qi, q in enumerate(queries):
        for hit in hybrid_search(q):
            row = hit["row"]
            source = hit["source"]
            if source:
                if source not in best_hybrid or hit["hybrid"] > best_hybrid[source]:
                    best_hybrid[source] = hit["hybrid"]
            if row not in seen_rows:
                seen_rows.add(row)
                label = "原始" if qi == 0 else f"变体{qi}"
                chunks.append({**hit, "hit_query": label})

    doc_names = sorted(best_hybrid, key=lambda s: best_hybrid[s], reverse=True)
    doc_names = doc_names[:MAX_FINAL_DOCS]
    return chunks, doc_names, best_hybrid


def process_hybrid_query(query: str) -> dict:
    """BM25 混合检索完整流程"""
    threshold = float(app_config.get("retrieval_threshold") or 0.0)
    try:
        # 1. 多查询改写
        rewritten = generate_multi_queries(query)
        # 2. 混合检索 + 文档去重
        chunks, doc_names, best_hybrid = hybrid_multi_query_search(rewritten)
    except Exception as e:
        print(f"  混合检索异常: {e}")
        return {
            "mode": "hybrid",
            "rewritten_queries": [],
            "entities": [],
            "doc_sets": {},
            "recalled_chunks": [],
            "graph": {"nodes": [], "edges": []},
            "selected_docs": [],
            "context": "",
            "answer": f"BM25混合检索失败：{e}",
        }

    # 阈值过滤：最终相似度（融合分）< 阈值的文档不选用
    selected = [d for d in doc_names if best_hybrid.get(d, 0.0) >= threshold]
    if not selected:
        return {
            "mode": "hybrid",
            "rewritten_queries": rewritten,
            "entities": [],
            "doc_sets": {},
            "recalled_chunks": chunks,
            "graph": {"nodes": [], "edges": []},
            "selected_docs": [],
            "context": "",
            "answer": f"BM25混合检索未召回到相似度 ≥ {threshold:.2f} 的相关文档。",
        }

    # 3. 去重后的完整文档构建上下文（以命中切片位置为中心取窗口）并生成回答
    context = build_context_with_evidence(selected, chunks)
    answer = generate_answer(query, context)

    return {
        "mode": "hybrid",
        "rewritten_queries": rewritten,
        "entities": [],
        "doc_sets": {},
        "recalled_chunks": chunks,
        "graph": {"nodes": [], "edges": []},
        "selected_docs": selected,
        "context": context,
        "answer": answer,
    }
