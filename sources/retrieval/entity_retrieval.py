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
"""entity_retrieval.py — 实体检索后端流程

流程：
  1. 从用户问题中提取已知实体/概念（在 SQLite 索引库中做最长子串匹配，不调用 LLM）
  2. 对每个实体从索引库召回关联文档（按出现次数取 top-N）
  3. 调用 LLM 判断多个实体的文档集合之间应取交集/并集/补集等，选出最终文档
  4. 将选中文档内容交给共享模块构建上下文并生成回答，同时产出实体-文档关系图数据

共享配置与工具见 app_core.py。
"""

import json
import sqlite3

from sources.core import prompts
from sources.core.app_core import (
    DB_PATH,
    TOP_K_PER_ENTITY,
    MAX_FINAL_DOCS,
    call_llm,
    generate_answer,
)
from sources.core.context_builder import build_context


# ---------- 数据库工具 ----------

def connect_db() -> sqlite3.Connection:
    conn = sqlite3.connect(str(DB_PATH))
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn


def get_all_terms():
    """返回所有术语 [(name, type), ...]，按长度降序用于最长匹配"""
    conn = connect_db()
    rows = conn.execute("SELECT name, type FROM terms").fetchall()
    conn.close()
    return sorted(rows, key=lambda r: (-len(r[0]), r[0]))


def recall_docs(term: str, top_k: int = TOP_K_PER_ENTITY):
    """召回某术语关联的 top_k 篇文档，返回 [(doc_name, occurrences), ...]"""
    variants = {term}
    if "_" in term:
        variants.add(term.replace("_", "/"))
    if "/" in term:
        variants.add(term.replace("/", "_"))
    placeholders = ",".join("?" * len(variants))
    conn = connect_db()
    rows = conn.execute(
        f"""
        SELECT d.name, td.occurrences
        FROM term_document td
        JOIN terms t ON t.id=td.term_id
        JOIN documents d ON d.id=td.document_id
        WHERE t.name IN ({placeholders})
        ORDER BY td.occurrences DESC, d.name ASC
        LIMIT ?
        """,
        (*variants, top_k),
    ).fetchall()
    conn.close()
    return rows


# ---------- 实体提取 ----------

def extract_entities(query: str):
    """从查询字符串中提取已知实体/概念。
    采用最长非重叠匹配，返回 [(name, type, start, end), ...]。
    """
    terms = get_all_terms()
    matches = []
    used = [False] * len(query)
    for name, ttype in terms:
        if len(name) < 2:
            continue
        idx = 0
        while True:
            pos = query.find(name, idx)
            if pos == -1:
                break
            end = pos + len(name)
            # 检查是否与已匹配区间重叠
            if not any(used[pos:end]):
                matches.append((name, ttype, pos, end))
                for i in range(pos, end):
                    used[i] = True
            idx = end
    matches.sort(key=lambda m: m[2])
    return matches


# ---------- LLM 集合决策 ----------

def _normalize_doc_name(name, candidates):
    """把 LLM 返回的文档名映射回候选集中的真实文件名（带 .md）。

    LLM 有时会去掉 .md 扩展名或微调标点，导致 build_context 找不到文件。
    依次尝试：精确匹配 → 补 .md → 去 .md 后匹配 → 大小写不敏感包含。
    匹配不上（幻觉名）返回 None，由调用方丢弃。
    """
    name = str(name).strip()
    if not name:
        return None
    if name in candidates:
        return name
    md = name if name.endswith(".md") else name + ".md"
    if md in candidates:
        return md
    cand_stems = {c[:-3] if c.endswith(".md") else c: c for c in candidates}
    stem = name[:-3] if name.endswith(".md") else name
    if stem in cand_stems:
        return cand_stems[stem]
    # 兜底：大小写不敏感精确匹配
    lower_map = {c.lower(): c for c in candidates}
    if name.lower() in lower_map:
        return lower_map[name.lower()]
    return None


def decide_documents(query: str, entity_doc_sets: dict) -> list:
    """让 LLM 判断应取哪些文档。
    entity_doc_sets: {entity_name: [doc_name, ...]}
    返回最终选中的文档名列表（均为带 .md 的真实文件名）。
    """
    # 候选集：所有召回文档名的并集（用于归一化 LLM 输出，丢弃幻觉名）
    candidates = set()
    for docs in entity_doc_sets.values():
        candidates.update(docs)

    sets_desc = []
    for ent, docs in entity_doc_sets.items():
        sets_desc.append(f"实体「{ent}」召回文档：{', '.join(docs)}")
    sets_text = "\n".join(sets_desc)

    prompt = prompts.doc_select_prompt(query, sets_text, MAX_FINAL_DOCS)
    messages = [
        {"role": "system", "content": prompts.DOC_SELECT_SYSTEM},
        {"role": "user", "content": prompt},
    ]
    text = call_llm(messages, max_tokens=1024)

    def _union_fallback():
        seen = []
        for docs in entity_doc_sets.values():
            for d in docs:
                if d not in seen:
                    seen.append(d)
        return seen[:MAX_FINAL_DOCS]

    if not text:
        return _union_fallback()

    def _filter_real(names):
        out = []
        for n in names:
            real = _normalize_doc_name(n, candidates)
            if real and real not in out:
                out.append(real)
        return out[:MAX_FINAL_DOCS]

    # 解析 JSON
    try:
        data = json.loads(text)
        if isinstance(data, list):
            result = _filter_real(data)
            if result:
                return result
    except Exception:
        pass
    start = text.find("[")
    end = text.rfind("]")
    if start != -1 and end != -1 and end > start:
        try:
            data = json.loads(text[start:end + 1])
            if isinstance(data, list):
                result = _filter_real(data)
                if result:
                    return result
        except Exception:
            pass
    # 降级：取所有文档的并集
    return _union_fallback()


# ---------- 实体检索完整流程 ----------

def process_entity_query(query: str) -> dict:
    """实体检索完整处理流程，返回前端所需的全部数据"""
    # 1. 提取实体
    entities = extract_entities(query)
    entity_list = [{"name": e[0], "type": e[1]} for e in entities]

    if not entities:
        return {
            "mode": "entity",
            "entities": [],
            "doc_sets": {},
            "graph": {"nodes": [], "edges": []},
            "selected_docs": [],
            "context": "",
            "answer": "未在知识库中找到与问题相关的实体/概念。",
        }

    # 2. 召回文档
    entity_doc_sets = {}
    graph_nodes = []
    graph_edges = []
    node_ids = set()

    for name, ttype, _s, _e in entities:
        docs = recall_docs(name)
        entity_doc_sets[name] = [d[0] for d in docs]
        if name not in node_ids:
            graph_nodes.append({
                "id": f"e:{name}",
                "label": name,
                "group": "entity" if ttype == "entity" else "concept",
            })
            node_ids.add(name)
        for doc_name, occ in docs:
            if doc_name not in node_ids:
                graph_nodes.append({
                    "id": f"d:{doc_name}",
                    "label": doc_name,
                    "group": "document",
                })
                node_ids.add(doc_name)
            graph_edges.append({
                "from": f"e:{name}",
                "to": f"d:{doc_name}",
                "value": occ,
            })

    # 3. LLM 决定文档集合
    selected_docs = decide_documents(query, entity_doc_sets)

    # 4. 构建上下文并生成回答
    context = build_context(selected_docs)
    answer = generate_answer(query, context)

    return {
        "mode": "entity",
        "entities": entity_list,
        "doc_sets": entity_doc_sets,
        "graph": {"nodes": graph_nodes, "edges": graph_edges},
        "selected_docs": selected_docs,
        "context": context,
        "answer": answer,
    }
