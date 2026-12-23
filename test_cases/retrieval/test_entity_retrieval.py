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
"""test_entity_retrieval.py — 实体检索（sources.retrieval.entity_retrieval）测试

覆盖 specs/知识库检索引擎.md 的验收标准：
- extract_entities 在 SQLite 术语表中做最长非重叠匹配
- recall_docs 按出现次数降序取 top_k，支持 _ 与 / 变体
- _normalize_doc_name 把 LLM 返回名映射回真实候选名，幻觉名返回 None
- decide_documents 丢弃幻觉名；全部幻觉时降级为并集（≤MAX_FINAL_DOCS）
- process_entity_query 端到端产出 graph 节点/边（e:/d: 前缀）
"""

import json
import sqlite3
from pathlib import Path

import pytest

from sources.core import app_core
from sources.retrieval import entity_retrieval


# ---- 沙箱 DB fixture ----

@pytest.fixture()
def mini_db(tmp_path, monkeypatch):
    """在临时 SQLite 构造 terms/documents/term_document 三表。"""
    db = tmp_path / "wiki_index.db"
    conn = sqlite3.connect(str(db))
    conn.executescript("""
        CREATE TABLE terms (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT UNIQUE NOT NULL,
            type TEXT NOT NULL,
            file_path TEXT NOT NULL
        );
        CREATE TABLE documents (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT UNIQUE NOT NULL,
            file_path TEXT NOT NULL
        );
        CREATE TABLE term_document (
            term_id INTEGER NOT NULL REFERENCES terms(id) ON DELETE CASCADE,
            document_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
            occurrences INTEGER NOT NULL,
            PRIMARY KEY (term_id, document_id)
        );
    """)
    terms = [("华为", "entity"), ("小米", "entity"), ("云栖大会", "concept"),
             ("纽约_新泽西", "entity"), ("苹果手机", "entity")]
    term_ids = {}
    for name, ttype in terms:
        cur = conn.execute(
            "INSERT INTO terms (name, type, file_path) VALUES (?, ?, ?)",
            (name, ttype, f"{ttype}/{name}.md"))
        term_ids[name] = cur.lastrowid
    docs = ["A.md", "B.md", "C.md"]
    doc_ids = {}
    for name in docs:
        cur = conn.execute(
            "INSERT INTO documents (name, file_path) VALUES (?, ?)",
            (name, f"source/{name}"))
        doc_ids[name] = cur.lastrowid
    links = [
        ("华为", "A.md", 3), ("华为", "B.md", 1),
        ("小米", "A.md", 2), ("云栖大会", "C.md", 5),
        ("纽约_新泽西", "B.md", 2),
    ]
    for term, doc, occ in links:
        conn.execute(
            "INSERT INTO term_document (term_id, document_id, occurrences) "
            "VALUES (?, ?, ?)", (term_ids[term], doc_ids[doc], occ))
    conn.commit()
    conn.close()
    monkeypatch.setattr(entity_retrieval, "DB_PATH", db)
    yield db


# ---- extract_entities ----

def test_extract_entities_longest_non_overlapping(mini_db):
    """最长匹配优先，不重叠。"""
    matches = entity_retrieval.extract_entities("华为和小米都参加了云栖大会")
    names = [m[0] for m in matches]
    assert "华为" in names
    assert "小米" in names
    assert "云栖大会" in names
    # 按位置升序
    positions = [m[2] for m in matches]
    assert positions == sorted(positions)


def test_extract_entities_skips_short_terms(mini_db):
    """长度 <2 的术语不参与匹配（避免单字误命中）。"""
    # 构造一个单字术语（先插入）
    conn = sqlite3.connect(str(mini_db))
    conn.execute("INSERT INTO terms (name, type, file_path) VALUES (?, ?, ?)",
                 ("华", "entity", "entity/华.md"))
    conn.commit()
    conn.close()
    matches = entity_retrieval.extract_entities("华为")
    names = [m[0] for m in matches]
    assert "华为" in names
    assert "华" not in names


# ---- recall_docs ----

def test_recall_docs_ordered_by_occurrences(mini_db):
    """按 occurrences 降序，支持 _ 与 / 变体。"""
    rows = entity_retrieval.recall_docs("华为")
    assert rows[0][0] == "A.md"   # occ=3 排第一
    assert rows[0][1] == 3

    # 变体：纽约_新泽西 应能查到 纽约/新泽西 的关联（虽然 DB 中只有 _ 形式）
    rows2 = entity_retrieval.recall_docs("纽约/新泽西")
    assert rows2 and rows2[0][0] == "B.md"


def test_recall_docs_respects_top_k(mini_db):
    """top_k 限制返回条数。"""
    rows = entity_retrieval.recall_docs("华为", top_k=1)
    assert len(rows) == 1


# ---- _normalize_doc_name ----

def test_normalize_doc_name_exact_and_md_suffix():
    candidates = {"A.md", "B.md", "C.md"}
    assert entity_retrieval._normalize_doc_name("A.md", candidates) == "A.md"
    assert entity_retrieval._normalize_doc_name("A", candidates) == "A.md"
    assert entity_retrieval._normalize_doc_name("a.md", candidates) == "A.md"  # 大小写不敏感


def test_normalize_doc_name_hallucination_returns_none():
    candidates = {"A.md", "B.md"}
    assert entity_retrieval._normalize_doc_name("不存在.md", candidates) is None
    assert entity_retrieval._normalize_doc_name("", candidates) is None


# ---- decide_documents ----

def test_decide_documents_filters_hallucinations(mini_db, monkeypatch):
    """LLM 返回的幻觉名被丢弃，真实名归一化保留。"""
    monkeypatch.setattr(entity_retrieval, "call_llm",
                        lambda *a, **kw: json.dumps(["A.md", "不存在.md", "B"]))
    result = entity_retrieval.decide_documents(
        "查询", {"华为": ["A.md"], "小米": ["B.md"]})
    assert result == ["A.md", "B.md"]


def test_decide_documents_all_hallucination_falls_back_to_union(mini_db, monkeypatch):
    """LLM 全部返回幻觉名时，降级为候选并集（≤MAX_FINAL_DOCS）。"""
    monkeypatch.setattr(entity_retrieval, "call_llm",
                        lambda *a, **kw: json.dumps(["X.md", "Y.md"]))
    result = entity_retrieval.decide_documents(
        "查询", {"华为": ["A.md", "B.md"], "小米": ["C.md"]})
    assert set(result) == {"A.md", "B.md", "C.md"}
    assert len(result) <= app_core.MAX_FINAL_DOCS


def test_decide_documents_empty_llm_falls_back(mini_db, monkeypatch):
    """LLM 返回空时降级为并集。"""
    monkeypatch.setattr(entity_retrieval, "call_llm", lambda *a, **kw: "")
    result = entity_retrieval.decide_documents(
        "查询", {"华为": ["A.md"], "小米": ["B.md"]})
    assert set(result) == {"A.md", "B.md"}


# ---- process_entity_query ----

def test_process_entity_query_no_entities(mini_db, monkeypatch):
    """未提取到实体时直接返回提示。"""
    monkeypatch.setattr(entity_retrieval, "extract_entities", lambda q: [])
    result = entity_retrieval.process_entity_query("没有实体")
    assert "未在知识库中找到" in result["answer"]
    assert result["entities"] == []


def test_process_entity_query_end_to_end(mini_db, monkeypatch):
    """端到端：提取实体 → 召回文档 → LLM 选文档 → 产出 graph 与回答。"""
    monkeypatch.setattr(entity_retrieval, "call_llm",
                        lambda *a, **kw: json.dumps(["A.md", "B.md"]))
    monkeypatch.setattr(entity_retrieval, "build_context",
                        lambda docs: "上下文")
    monkeypatch.setattr(entity_retrieval, "generate_answer",
                        lambda q, c: f"回答:{q}")

    result = entity_retrieval.process_entity_query("华为和小米的区别")
    assert result["mode"] == "entity"
    assert result["answer"] == "回答:华为和小米的区别"
    assert "华为" in [e["name"] for e in result["entities"]]
    assert "小米" in [e["name"] for e in result["entities"]]
    # graph 节点/边存在且带 e:/d: 前缀
    node_ids = {n["id"] for n in result["graph"]["nodes"]}
    assert "e:华为" in node_ids
    assert "d:A.md" in node_ids
    for edge in result["graph"]["edges"]:
        assert edge["from"].startswith("e:")
        assert edge["to"].startswith("d:")
