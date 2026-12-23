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
"""build_index_db.py — 构建实体/概念 与 源文档 关联索引数据库

将 Wiki 中提取出的实体、概念与其在 source 文档中出现的关联关系
存储到 SQLite 数据库，支持按实体/概念名快速检索其关联的所有源文档。

存储与检索均为纯文本解析 + SQL 查询，不调用 LLM。

用法:
  python build_index_db.py build            # (默认) 扫描 Wiki 目录，构建/重建索引库
  python build_index_db.py search <术语>    # 精确检索术语关联的文档
  python build_index_db.py search <术语> --like  # 模糊（子串）检索
  python build_index_db.py stats            # 打印数据库统计信息
"""

from sources.core.paths import BASE

import argparse
import re
import sqlite3
import sys
from pathlib import Path

from sources.core import fs_atomic
from sources.core import parallel_utils


WIKI_DIR = BASE / "Workspace" / "Wiki"
SOURCE_DIR = WIKI_DIR / "source"
ENTITY_DIR = WIKI_DIR / "entity"
CONCEPT_DIR = WIKI_DIR / "concept"
DB_PATH = WIKI_DIR / "wiki_index.db"

# 匹配 [[...]] 中的链接文本（非贪婪，不含嵌套方括号）
BRACKET_RE = re.compile(r"\[\[([^\[\]]+?)\]\]")


# ---------- 数据库 Schema ----------

SCHEMA = """
CREATE TABLE IF NOT EXISTS terms (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    name      TEXT NOT NULL UNIQUE,        -- 术语名（文件 stem）
    type      TEXT NOT NULL,               -- 'entity' 或 'concept'
    file_path TEXT NOT NULL                -- 相对 WIKI_DIR 的 .md 文件路径
);

CREATE TABLE IF NOT EXISTS documents (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    name      TEXT NOT NULL UNIQUE,        -- 源文档文件名
    file_path TEXT NOT NULL                -- 相对 WIKI_DIR 的路径
);

CREATE TABLE IF NOT EXISTS term_document (
    term_id     INTEGER NOT NULL,
    document_id INTEGER NOT NULL,
    occurrences INTEGER NOT NULL DEFAULT 1, -- 术语在该文档中出现的次数
    PRIMARY KEY (term_id, document_id),
    FOREIGN KEY (term_id)     REFERENCES terms(id)     ON DELETE CASCADE,
    FOREIGN KEY (document_id) REFERENCES documents(id) ON DELETE CASCADE
);

-- 加速按术语名查找
CREATE INDEX IF NOT EXISTS idx_terms_name ON terms(name);
-- 加速按术语 ID 查关联文档
CREATE INDEX IF NOT EXISTS idx_td_term_id ON term_document(term_id);
CREATE INDEX IF NOT EXISTS idx_td_doc_id  ON term_document(document_id);
"""


def connect_db() -> sqlite3.Connection:
    conn = sqlite3.connect(str(DB_PATH), timeout=5.0)
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA busy_timeout = 5000;")
    return conn


def init_db(conn: sqlite3.Connection):
    conn.executescript(SCHEMA)
    conn.commit()


# ---------- 构建索引 ----------

def collect_terms():
    """收集 entity / concept 目录下的术语文件。
    返回 (entity_terms, concept_terms)，每个元素为 (stem, relative_path)。
    """
    entities = []
    concepts = []
    if ENTITY_DIR.is_dir():
        for f in sorted(ENTITY_DIR.glob("*.md")):
            entities.append((f.stem, str(f.relative_to(WIKI_DIR))))
    if CONCEPT_DIR.is_dir():
        for f in sorted(CONCEPT_DIR.glob("*.md")):
            concepts.append((f.stem, str(f.relative_to(WIKI_DIR))))
    return entities, concepts


def build_link_to_term_map(entity_terms, concept_terms):
    """构建 链接文本 -> (canonical_term, type) 的映射。
    链接文本可能是 stem 本身，或 stem 中 '_' 还原为 '/' 的变体
    （因 sanitize_filename 将 '/' 替换为 '_'）。
    """
    mapping = {}
    for stem, _ in entity_terms:
        mapping.setdefault(stem, (stem, "entity"))
        if "_" in stem:
            mapping.setdefault(stem.replace("_", "/"), (stem, "entity"))
    for stem, _ in concept_terms:
        mapping.setdefault(stem, (stem, "concept"))
        if "_" in stem:
            mapping.setdefault(stem.replace("_", "/"), (stem, "concept"))
    return mapping


def build_index(covered_sources=None):
    """扫描 Wiki 目录，重建关联数据库。

    covered_sources：可选的"允许入索引"的源文档文件名集合。提供时，集合之外
    的源文档不写入索引——重建收尾时按向量库实际覆盖收敛，使嵌入失败的文件
    不留下"有索引记录但无向量切片"的不一致数据（历史残留行也随之清除）。
    """
    if not SOURCE_DIR.is_dir():
        raise SystemExit(f"未找到 source 目录: {SOURCE_DIR}")
    if not ENTITY_DIR.is_dir() and not CONCEPT_DIR.is_dir():
        raise SystemExit("未找到 entity / concept 目录")

    entity_terms, concept_terms = collect_terms()
    print(f"加载术语：实体 {len(entity_terms)}，概念 {len(concept_terms)}")

    source_files = sorted(SOURCE_DIR.glob("*.md"))
    if covered_sources is not None:
        source_files = [f for f in source_files if f.name in covered_sources]
    print(f"源文档：{len(source_files)} 个")

    link_map = build_link_to_term_map(entity_terms, concept_terms)

    # 写时复制：先在临时库完整重建并通过完整性校验，再原子替换正式库。
    # 磁盘写满或校验失败时正式库保持原样，不会出现空表/半套索引。
    next_path = DB_PATH.with_name("wiki_index.next.db")
    sidecars = [Path(str(next_path) + s) for s in ("-wal", "-shm")]
    next_path.unlink(missing_ok=True)
    for p in sidecars:
        p.unlink(missing_ok=True)
    conn = sqlite3.connect(str(next_path), timeout=5.0)
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA busy_timeout = 5000;")
    try:
        init_db(conn)
        _build_index_inner(conn, entity_terms, concept_terms, source_files, link_map)
        check = conn.execute("PRAGMA integrity_check").fetchone()
        if not check or check[0] != "ok":
            raise RuntimeError(f"索引库完整性校验失败：{check}")
        conn.commit()
        conn.execute("PRAGMA journal_mode = DELETE;")
    finally:
        conn.close()
    for p in sidecars:
        p.unlink(missing_ok=True)
    fs_atomic.swap_file(next_path, DB_PATH, retries=10, delay=0.1)


def _build_index_inner(conn, entity_terms, concept_terms, source_files, link_map):
    """实际构建逻辑。异常时由调用方关闭连接，避免残留数据库锁。"""

    # 清空旧数据（重建）
    conn.execute("DELETE FROM term_document;")
    conn.execute("DELETE FROM terms;")
    conn.execute("DELETE FROM documents;")
    conn.commit()

    # 1) 写入 terms
    term_name_to_id = {}
    rows = []
    for stem, rel_path in entity_terms:
        rows.append((stem, "entity", rel_path))
    for stem, rel_path in concept_terms:
        rows.append((stem, "concept", rel_path))
    conn.executemany(
        "INSERT INTO terms (name, type, file_path) VALUES (?, ?, ?)", rows
    )
    for row in conn.execute("SELECT id, name FROM terms"):
        term_name_to_id[row[1]] = row[0]
    conn.commit()

    # 2) 写入 documents
    doc_name_to_id = {}
    doc_rows = []
    for f in source_files:
        rel_path = str(f.relative_to(WIKI_DIR))
        doc_rows.append((f.name, rel_path))
    conn.executemany(
        "INSERT INTO documents (name, file_path) VALUES (?, ?)", doc_rows
    )
    for row in conn.execute("SELECT id, name FROM documents"):
        doc_name_to_id[row[1]] = row[0]
    conn.commit()

    # 3) 扫描每个源文档，统计每个术语的出现次数
    # 按 (term_id, document_id) 聚合：同一文档内多个链接文本（如 A_B 与 A/B
    # 两种写法）可能是同一规范术语的别名，需合并计数，避免主键冲突。
    def count_one(md_file):
        """单文件任务：只读自己的文件，统计 {链接文本: 次数}（原始计数，不做映射）。"""
        text = md_file.read_text(encoding="utf-8")
        counts = {}
        for m in BRACKET_RE.finditer(text):
            inner = m.group(1)
            counts[inner] = counts.get(inner, 0) + 1
        return doc_name_to_id[md_file.name], counts

    # 并行统计（共享字典 link_map/term_name_to_id 只读）；聚合由主线程串行完成，
    # 保证 relation_map 无数据竞争；SQL 写入也只在主线程进行。
    per_file = parallel_utils.run_ordered(source_files, count_one, label="db-count")

    relation_map = {}  # (term_id, doc_id) -> occurrences
    n_unmapped = 0
    for r in per_file:
        if r is None:
            continue
        doc_id, counts = r
        for link_text, cnt in counts.items():
            mapped = link_map.get(link_text)
            if mapped is None:
                # link_terms.py 已清理死链，理论上不会出现；记录但跳过
                n_unmapped += 1
                continue
            canonical, _type = mapped
            term_id = term_name_to_id[canonical]
            key = (term_id, doc_id)
            relation_map[key] = relation_map.get(key, 0) + cnt

    relation_rows = [
        (term_id, doc_id, cnt) for (term_id, doc_id), cnt in relation_map.items()
    ]
    conn.executemany(
        "INSERT INTO term_document (term_id, document_id, occurrences) VALUES (?, ?, ?)",
        relation_rows,
    )
    conn.commit()

    n_terms = conn.execute("SELECT COUNT(*) FROM terms").fetchone()[0]
    n_docs = conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0]
    n_rels = conn.execute("SELECT COUNT(*) FROM term_document").fetchone()[0]
    print(f"\n索引构建完成：")
    print(f"  术语 {n_terms} 个，源文档 {n_docs} 个，关联记录 {n_rels} 条")
    if n_unmapped:
        print(f"  警告：{n_unmapped} 个链接文本未匹配到术语文件（死链残留）")
    print(f"  数据库: {DB_PATH}")


# ---------- 检索 ----------

def _variants(term: str):
    """返回术语名的 _ 与 / 变体集合（用于精确匹配）。"""
    vs = {term}
    if "_" in term:
        vs.add(term.replace("_", "/"))
    if "/" in term:
        vs.add(term.replace("/", "_"))
    return vs


def search_term(term: str, like: bool = False):
    """按术语名检索其关联的所有源文档。

    精确模式：返回该术语关联的所有文档，按出现次数降序。
    模糊模式：匹配所有名称含子串的术语，按文档聚合并叠加出现次数。
    """
    conn = connect_db()
    init_db(conn)

    if like:
        patterns = [f"%{term}%"]
        for alt in _variants(term):
            if alt != term:
                patterns.append(f"%{alt}%")
        rows = []
        for pat in patterns:
            rows = conn.execute(
                """
                SELECT t.name, t.type, d.name, d.file_path, td.occurrences
                FROM term_document td
                JOIN terms t     ON t.id = td.term_id
                JOIN documents d ON d.id = td.document_id
                WHERE t.name LIKE ?
                """,
                (pat,),
            ).fetchall()
            if rows:
                break
    else:
        variants = list(_variants(term))
        placeholders = ",".join("?" * len(variants))
        rows = conn.execute(
            f"""
            SELECT t.name, t.type, d.name, d.file_path, td.occurrences
            FROM term_document td
            JOIN terms t     ON t.id = td.term_id
            JOIN documents d ON d.id = td.document_id
            WHERE t.name IN ({placeholders})
            """,
            variants,
        ).fetchall()

    if not rows:
        print(f"未找到与「{term}」关联的文档")
        conn.close()
        return

    if like and len({r[0] for r in rows}) > 1:
        # 模糊模式匹配到多个术语 → 按文档聚合，叠加出现次数
        matched_terms = sorted({(r[0], r[1]) for r in rows}, key=lambda x: x[0])
        agg = {}
        for _name, _type, doc_name, _path, occ in rows:
            agg[doc_name] = agg.get(doc_name, 0) + occ
        docs = sorted(agg.items(), key=lambda x: (-x[1], x[0]))
        print(f"匹配到 {len(matched_terms)} 个术语：")
        for tname, ttype in matched_terms:
            print(f"  - {tname}（{ttype}）")
        print(f"\n关联的源文档（共 {len(docs)} 篇，次数为所有匹配术语的叠加）：\n")
        for doc_name, occ in docs:
            print(f"  [{occ:>3}次] {doc_name}")
    else:
        # 精确模式或仅命中单个术语
        rows = sorted(rows, key=lambda r: (-r[4], r[2]))
        print(f"术语「{rows[0][0]}」({rows[0][1]}) 关联的源文档（共 {len(rows)} 篇）：\n")
        for _name, _type, doc_name, _path, occ in rows:
            print(f"  [{occ:>3}次] {doc_name}")
    conn.close()


def print_stats():
    conn = connect_db()
    init_db(conn)
    n_terms = conn.execute("SELECT COUNT(*) FROM terms").fetchone()[0]
    n_entities = conn.execute(
        "SELECT COUNT(*) FROM terms WHERE type='entity'"
    ).fetchone()[0]
    n_concepts = conn.execute(
        "SELECT COUNT(*) FROM terms WHERE type='concept'"
    ).fetchone()[0]
    n_docs = conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0]
    n_rels = conn.execute("SELECT COUNT(*) FROM term_document").fetchone()[0]
    top = conn.execute(
        """
        SELECT t.name, t.type, COUNT(td.document_id) AS doc_cnt
        FROM terms t
        LEFT JOIN term_document td ON td.term_id = t.id
        GROUP BY t.id
        ORDER BY doc_cnt DESC, t.name ASC
        LIMIT 10
        """
    ).fetchall()
    conn.close()

    print(f"数据库: {DB_PATH}")
    print(f"  术语总数: {n_terms}（实体 {n_entities}，概念 {n_concepts}）")
    print(f"  源文档数: {n_docs}")
    print(f"  关联记录: {n_rels}")
    print(f"\n关联文档数最多的前 10 个术语：")
    for name, ttype, cnt in top:
        print(f"  {cnt:>4} 篇  {name}（{ttype}）")


def main():
    parser = argparse.ArgumentParser(
        description="实体/概念 与 源文档 关联索引数据库（SQLite，纯本地，不调用 LLM）",
    )
    sub = parser.add_subparsers(dest="command")

    p_build = sub.add_parser("build", help="构建/重建索引数据库（默认命令）")

    p_search = sub.add_parser("search", help="按术语名检索关联文档")
    p_search.add_argument("term", help="要检索的实体/概念名")
    p_search.add_argument(
        "--like", action="store_true", help="模糊（子串）匹配而非精确匹配"
    )

    p_stats = sub.add_parser("stats", help="打印数据库统计信息")

    args = parser.parse_args()
    cmd = args.command or "build"

    if cmd == "build":
        build_index()
    elif cmd == "search":
        search_term(args.term, like=args.like)
    elif cmd == "stats":
        print_stats()


if __name__ == "__main__":
    main()
