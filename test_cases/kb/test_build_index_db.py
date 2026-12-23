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
"""test_build_index_db.py — SQLite 索引库构建（sources.kb.build_index_db）测试

覆盖 specs/索引库与向量库构建.md 的验收标准：
- wiki_index.db 三表（terms/documents/term_document）与三个加速索引结构正确
- term_document 外键 ON DELETE CASCADE：删除文档记录后关联记录自动清除
- 构建结果：术语出现次数 occurrences 按文档计数；同一文档内 _ 与 / 别名合并计数
- covered_sources 收敛：集合之外的源文档不写入索引
- 纯本地构建，不涉及网络与 LLM
"""

import sqlite3

import pytest

from sources.kb import build_index_db


# ---- Schema：三表三索引与 CASCADE 外键 ----

def _open_tmp_db(tmp_path):
    conn = sqlite3.connect(str(tmp_path / "wiki_index.db"))
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.executescript(build_index_db.SCHEMA)
    return conn


def test_schema_creates_three_tables_and_three_indexes(tmp_path):
    conn = _open_tmp_db(tmp_path)
    tables = {r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}
    indexes = {r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='index' AND name LIKE 'idx_%'")}
    conn.close()
    assert tables == {"terms", "documents", "term_document"}
    assert indexes == {"idx_terms_name", "idx_td_term_id", "idx_td_doc_id"}


def test_cascade_delete_document_removes_links(tmp_path):
    """删除 documents 行后，其 term_document 关联记录自动清除。"""
    conn = _open_tmp_db(tmp_path)
    conn.execute("INSERT INTO terms (name, type, file_path) VALUES ('华为', 'entity', 'entity/华为.md')")
    conn.execute("INSERT INTO documents (name, file_path) VALUES ('a.md', 'source/a.md')")
    conn.execute("INSERT INTO term_document (term_id, document_id, occurrences) VALUES (1, 1, 3)")
    conn.commit()

    conn.execute("DELETE FROM documents WHERE name = 'a.md'")
    n_links = conn.execute("SELECT COUNT(*) FROM term_document").fetchone()[0]
    n_terms = conn.execute("SELECT COUNT(*) FROM terms").fetchone()[0]
    conn.close()
    assert n_links == 0        # 关联记录被级联清除
    assert n_terms == 1        # 术语行本身不受删文档影响


def test_cascade_delete_term_removes_links(tmp_path):
    """删除 terms 行后，其 term_document 关联记录同样自动清除。"""
    conn = _open_tmp_db(tmp_path)
    conn.execute("INSERT INTO terms (name, type, file_path) VALUES ('华为', 'entity', 'entity/华为.md')")
    conn.execute("INSERT INTO documents (name, file_path) VALUES ('a.md', 'source/a.md')")
    conn.execute("INSERT INTO term_document (term_id, document_id, occurrences) VALUES (1, 1, 3)")
    conn.commit()

    conn.execute("DELETE FROM terms WHERE name = '华为'")
    n_links = conn.execute("SELECT COUNT(*) FROM term_document").fetchone()[0]
    conn.close()
    assert n_links == 0


def test_connect_db_enables_foreign_keys(tmp_path, monkeypatch):
    monkeypatch.setattr(build_index_db, "DB_PATH", tmp_path / "wiki_index.db")
    conn = build_index_db.connect_db()
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    conn.close()


# ---- _variants：术语名 _ 与 / 变体 ----

def test_variants():
    assert build_index_db._variants("纽约_新泽西") == {"纽约_新泽西", "纽约/新泽西"}
    assert build_index_db._variants("纽约/新泽西") == {"纽约_新泽西", "纽约/新泽西"}
    assert build_index_db._variants("华为") == {"华为"}


# ---- build_index：端到端构建（tmp_path 迷你 Wiki） ----

@pytest.fixture()
def mini_wiki(tmp_path, monkeypatch):
    """构造迷你 Wiki 目录并把 build_index_db 的模块路径指向它。"""
    wiki = tmp_path / "Wiki"
    source = wiki / "source"
    entity = wiki / "entity"
    concept = wiki / "concept"
    for d in (source, entity, concept):
        d.mkdir(parents=True)
    monkeypatch.setattr(build_index_db, "WIKI_DIR", wiki)
    monkeypatch.setattr(build_index_db, "SOURCE_DIR", source)
    monkeypatch.setattr(build_index_db, "ENTITY_DIR", entity)
    monkeypatch.setattr(build_index_db, "CONCEPT_DIR", concept)
    monkeypatch.setattr(build_index_db, "DB_PATH", wiki / "wiki_index.db")
    return wiki


def _query_db(db_path, sql, args=()):
    conn = sqlite3.connect(str(db_path))
    rows = conn.execute(sql, args).fetchall()
    conn.close()
    return rows


def test_build_index_counts_and_occurrences(mini_wiki):
    """术语出现次数按文档计数；type 按目录区分 entity/concept。"""
    (mini_wiki / "entity" / "华为.md").write_text("", encoding="utf-8")
    (mini_wiki / "concept" / "云栖大会.md").write_text("", encoding="utf-8")
    (mini_wiki / "source" / "a.md").write_text(
        "[[华为]]出现两次[[华为]]，还有[[云栖大会]]", encoding="utf-8")
    (mini_wiki / "source" / "b.md").write_text("提到[[华为]]一次", encoding="utf-8")

    build_index_db.build_index()

    db = mini_wiki / "wiki_index.db"
    terms = dict(_query_db(db, "SELECT name, type FROM terms"))
    assert terms == {"华为": "entity", "云栖大会": "concept"}
    docs = {r[0] for r in _query_db(db, "SELECT name FROM documents")}
    assert docs == {"a.md", "b.md"}
    rels = _query_db(
        db,
        "SELECT t.name, d.name, td.occurrences FROM term_document td "
        "JOIN terms t ON t.id=td.term_id JOIN documents d ON d.id=td.document_id")
    assert sorted(rels) == [("云栖大会", "a.md", 1), ("华为", "a.md", 2), ("华为", "b.md", 1)]


def test_build_index_merges_alias_links(mini_wiki):
    """同一文档内 [[纽约_新泽西]] 与 [[纽约/新泽西]] 是同一规范术语的别名，计数合并。"""
    (mini_wiki / "entity" / "纽约_新泽西.md").write_text("", encoding="utf-8")
    (mini_wiki / "source" / "a.md").write_text(
        "[[纽约/新泽西]]与[[纽约_新泽西]]同城", encoding="utf-8")

    build_index_db.build_index()

    rels = _query_db(
        mini_wiki / "wiki_index.db",
        "SELECT t.name, td.occurrences FROM term_document td "
        "JOIN terms t ON t.id=td.term_id")
    assert rels == [("纽约_新泽西", 2)]   # 合并为一条关联记录，次数相加


def test_build_index_covered_sources_filters(mini_wiki):
    """covered_sources 之外的源文档不写入索引（按向量库实际覆盖收敛）。"""
    (mini_wiki / "entity" / "华为.md").write_text("", encoding="utf-8")
    (mini_wiki / "source" / "a.md").write_text("[[华为]]", encoding="utf-8")
    (mini_wiki / "source" / "b.md").write_text("[[华为]][[华为]]", encoding="utf-8")

    build_index_db.build_index(covered_sources={"a.md"})

    docs = {r[0] for r in _query_db(mini_wiki / "wiki_index.db", "SELECT name FROM documents")}
    assert docs == {"a.md"}
    rels = _query_db(
        mini_wiki / "wiki_index.db",
        "SELECT d.name, td.occurrences FROM term_document td "
        "JOIN documents d ON d.id=td.document_id")
    assert rels == [("a.md", 1)]


def test_build_index_missing_dirs_exits(mini_wiki):
    """source 目录不存在时以 SystemExit 明确终止。"""
    import shutil
    shutil.rmtree(mini_wiki / "source")
    with pytest.raises(SystemExit):
        build_index_db.build_index()
