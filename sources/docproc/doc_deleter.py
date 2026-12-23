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
"""doc_deleter.py — 删除单个 Raw 原始文件，并级联清理 pipeline 为其建立的全部数据。

这是跨存储（磁盘文件 + SQLite + FAISS）"强一致删除"的唯一入口，Web 页面只负责
收集文件名并调用 delete_raw_file()，不在 UI 层直连任何数据库。

删除一个 Raw 文件时按顺序清理（Raw 本体最后删除）：
  1. 定位其派生产物 source md：
       - .md        Raw X.md      → source/X.md（同名，1:1）
       - .doc/.docx Raw X.docx    → source/X_docx_page_*.md（1:N，分页产物）
       - .pdf       Raw X.pdf     → source/X_pdf_page_*.md（1:N，按物理页分页产物）
         （分页产物 stem 带源扩展名，使同名 X.docx / X.pdf 可以共存）
  2. 从这些 source 中收集它们引用的 [[链接]] 术语（删除前先记录）。
  3. 删除派生产物 source md。
  4. SQLite：删除对应 documents 行（外键 ON DELETE CASCADE 自动清掉
     term_document 关联）；再判断该文件引用过的每个术语——
       · 若在"其他剩余文档"中仍被引用：保留术语文件与 terms 行；
       · 若全库已无任何文档引用：删除 terms 行（级联）并删除其 entity/concept .md。
  5. FAISS：按切片 metadata.source 删除该文件的全部向量切片，重建 doc_map.pkl
     并重新持久化（删除/保存不调用嵌入接口，无 API 开销）。
  6. Word/PDF 文档额外删除提取图片目录 images/{stem}_{扩展名}/；.doc 还删除转换临时文件。
  7. 最后删除 Raw 文件本体。

所有路径参数化（默认取 app_core 常量），便于对沙箱副本做验证；delete 用
模块级锁串行化，避免 ThreadingHTTPServer 下并发删除造成跨存储不一致。
"""

import pickle
import re
import shutil
import sqlite3
import sys
import threading
from pathlib import Path

from sources.core import app_core
from sources.core.context_builder import BRACKET_RE
from langchain_community.vectorstores import FAISS

# 默认路径（可在调用时覆盖以做沙箱测试）
RAW_DIR = app_core.WIKI_DIR.parent / "Raw"        # Workspace/Raw
WIKI_DIR = app_core.WIKI_DIR
SOURCE_DIR = app_core.SOURCE_DIR
ENTITY_DIR = WIKI_DIR / "entity"
CONCEPT_DIR = WIKI_DIR / "concept"
DB_PATH = app_core.DB_PATH
VECTOR_DB_DIR = app_core.VECTOR_DB_DIR
IMAGES_ROOT = WIKI_DIR / "images"
DOC_CONVERT_DIR = WIKI_DIR / ".doc_converted"

# 会产生 {stem}_{扩展名}_page_*.md 分页产物的原始文件扩展名
PAGED_SUFFIXES = (".doc", ".docx", ".pdf")

# 会在 images/{stem}/ 下留下图片的原始文件扩展名
# .md：md_parser 会把其引用的本地图片复制到 Wiki/images/<stem>/ 并生成描述，
# 删除该 Raw 时同样需要级联清理，否则图片子目录残留。
IMAGE_SUFFIXES = (".doc", ".docx", ".pdf", ".md")

_delete_lock = threading.Lock()


# ---------- 列举 ----------

def list_raw_files(raw_dir=RAW_DIR):
    """返回 Raw 目录下全部原始文件名（跳过 Word 临时锁文件 ~$ 与隐藏文件），按名排序。"""
    raw_dir = Path(raw_dir)
    if not raw_dir.is_dir():
        return []
    return sorted(
        p.name for p in raw_dir.iterdir()
        if p.is_file() and not p.name.startswith(("~$", "."))
    )


# ---------- 安全校验 / 运行时缓存失效 ----------

def _validate_raw_name(raw_name):
    """拒绝任何带路径成分的名字，防止 Web 入参穿越 Raw 目录。"""
    if not isinstance(raw_name, str) or not raw_name:
        raise ValueError("文件名为空")
    if raw_name != Path(raw_name).name or raw_name in (".", ".."):
        raise ValueError(f"非法文件名: {raw_name}")
    if "/" in raw_name or "\\" in raw_name or "\x00" in raw_name:
        raise ValueError(f"非法文件名: {raw_name}")
    if raw_name.startswith(("~$", ".")):
        raise ValueError(f"非法文件名: {raw_name}")


def _invalidate_runtime_caches():
    """删除落盘后，重置问答进程内缓存的旧向量库/BM25 索引，
    使下一次请求重新从磁盘加载（否则进程仍会召回已删切片）。"""
    from sources.core import vector_store

    vector_store.reset_cache()
    hybrid = sys.modules.get("sources.retrieval.hybrid_retrieval")
    if hybrid is not None:
        hybrid._bm25 = None
        hybrid._chunks = None
        hybrid._sources = None


# ---------- 派生文件定位 ----------

def _derive_source_files(raw_name, source_dir):
    """按 Raw 扩展名精确定位其派生产物 source md 的 Path 列表。

    .md → 同名文件；.doc/.docx/.pdf → 文件名严格匹配
    {stem}_{扩展名}_page_数字.md（如 a_docx_page_001.md），使 a.docx 与 a.pdf
    的同名文档产物互不覆盖；新命名产物缺失时兼容旧版本的 {stem}_page_数字.md
    （用 re.escape + 正则精确匹配，避免 stem 中的 glob 魔术字符与短词前缀误匹配）。
    """
    source_dir = Path(source_dir)
    stem = Path(raw_name).stem
    suffix = Path(raw_name).suffix.lower()

    if suffix == ".md":
        f = source_dir / raw_name
        return [f] if f.exists() else []

    if suffix in PAGED_SUFFIXES:
        pat = re.compile(r"^" + re.escape(stem) + r"_"
                         + re.escape(suffix.lstrip(".")) + r"_page_\d+\.md$")
        files = sorted(f for f in source_dir.glob("*.md") if pat.match(f.name))
        if files:
            return files
        # 仅在新命名产物缺失时兜底旧命名，避免误删恰好同名的普通 .md 文档
        legacy = re.compile(r"^" + re.escape(stem) + r"_page_\d+\.md$")
        return sorted(f for f in source_dir.glob("*.md") if legacy.match(f.name))

    return []


def _link_canonical_map(entity_dir, concept_dir):
    """构建 链接文本 → 规范术语名 的映射（链接可能是 stem 或 _与/ 变体）。"""
    mapping = {}
    for d in (Path(entity_dir), Path(concept_dir)):
        if not d.is_dir():
            continue
        for f in d.glob("*.md"):
            stem = f.stem
            mapping.setdefault(stem, stem)
            if "_" in stem:
                mapping.setdefault(stem.replace("_", "/"), stem)
    return mapping


# ---------- SQLite ----------

def _connect(db_path):
    conn = sqlite3.connect(str(db_path))
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn


def _clean_sqlite(conn, doc_names, candidate_terms):
    """删除 documents（级联 term_document），再删除"全库已无引用"的 terms。

    返回 (被删关联记录数, [(canonical, type) 被删术语]）。
    被其他文档继续引用的术语不在返回列表中，其 terms 行保留。
    """
    placeholders = ",".join("?" * len(doc_names))

    # 删除前先统计将被移除的关联记录数
    n_removed_links = conn.execute(
        f"SELECT COUNT(*) FROM term_document td JOIN documents d ON d.id=td.document_id "
        f"WHERE d.name IN ({placeholders})",
        doc_names,
    ).fetchone()[0]

    # 删除 documents 行：ON DELETE CASCADE 自动删除其 term_document 关联
    conn.execute(
        f"DELETE FROM documents WHERE name IN ({placeholders})", doc_names
    )

    removed_terms = []
    for canonical in candidate_terms:
        remaining = conn.execute(
            "SELECT COUNT(*) FROM term_document td JOIN terms t ON t.id=td.term_id "
            "WHERE t.name = ?",
            (canonical,),
        ).fetchone()[0]
        if remaining == 0:
            # 全库已无文档引用该术语 → 连 terms 行一并删除（级联清残留关联）
            r = conn.execute(
                "SELECT type FROM terms WHERE name = ?", (canonical,)
            ).fetchone()
            ttype = r[0] if r else "entity"
            conn.execute("DELETE FROM terms WHERE name = ?", (canonical,))
            removed_terms.append((canonical, ttype))

    conn.commit()
    return n_removed_links, removed_terms


# ---------- FAISS ----------

def _clean_faiss(doc_names, vector_db_dir, embedding_model, api_key):
    """按 metadata.source 删除这些文档的全部向量切片，重建 doc_map 并持久化。

    返回删除的切片数；向量库不存在时返回 0。嵌入对象仅用于 load_local，
    delete/save 不会调用任何嵌入接口，故无 API key 时用占位串也能删除。
    """
    vector_db_dir = Path(vector_db_dir)
    if not vector_db_dir.is_dir() or not (vector_db_dir / "index.faiss").exists():
        return 0

    from sources.core import vector_store

    embeddings = vector_store.get_embeddings()  # 由配置决定 DashScope 或本地模型
    store = vector_store.faiss_load_local(str(vector_db_dir), embeddings)

    # 收集 metadata.source 命中的 docstore id
    ids_to_delete = []
    for ds_id, doc in store.docstore._dict.items():
        if doc.metadata.get("source") in doc_names:
            ids_to_delete.append(ds_id)

    if ids_to_delete:
        store.delete(ids=ids_to_delete)

    # 重建 FAISS 行号 → 源文档名 映射并重新持久化（与 build_vector_db.py 一致）
    doc_map = {}
    for row_idx, ds_id in store.index_to_docstore_id.items():
        doc = store.docstore.search(ds_id)
        doc_map[row_idx] = doc.metadata.get("source", "")
    from sources.core import vector_store

    vector_store.faiss_save_local(store, str(vector_db_dir))
    with open(vector_db_dir / "doc_map.pkl", "wb") as f:
        pickle.dump(doc_map, f)

    return len(ids_to_delete)


# ---------- 主入口 ----------

def _clear_derived(raw_name, raw_dir, wiki_dir):
    """清理 Raw 文件的全部派生产物（source/SQLite/FAISS/images/转换临时文件），
    但不删除 Raw 文件本体。返回统计字典（不含 raw_file 键）。

    供两处复用：
    - delete_raw_file：级联删除时清理派生 + 再删 Raw 本体
    - doc_rebuilder.start_rebuild：重建前置清理，仅删派生，保留 Raw 供重新解析
    """
    _validate_raw_name(raw_name)
    raw_dir = Path(raw_dir)
    wiki_dir = Path(wiki_dir)
    source_dir = wiki_dir / "source"
    entity_dir = wiki_dir / "entity"
    concept_dir = wiki_dir / "concept"
    db_path = wiki_dir / "wiki_index.db"
    vector_db_dir = wiki_dir / "vector_db"
    images_root = wiki_dir / "images"
    doc_convert_dir = wiki_dir / ".doc_converted"

    raw_path = raw_dir / raw_name
    if not raw_path.is_file() or raw_path.parent.resolve() != raw_dir.resolve():
        raise FileNotFoundError(f"Raw 文件不存在: {raw_name}")

    stem = Path(raw_name).stem
    suffix = Path(raw_name).suffix.lower()

    # 1) 定位派生产物 source
    derived = _derive_source_files(raw_name, source_dir)
    doc_names = [f.name for f in derived]

    # 2) 删除前收集这些 source 引用的术语（链接文本 → 规范术语）
    link_map = _link_canonical_map(entity_dir, concept_dir)
    candidate_terms = set()
    for f in derived:
        for m in BRACKET_RE.finditer(f.read_text(encoding="utf-8")):
            canonical = link_map.get(m.group(1))
            if canonical:
                candidate_terms.add(canonical)

    # 3) 删除派生产物 source md
    for f in derived:
        f.unlink()

    # 4) SQLite：删 documents（级联关联），再删无引用术语
    n_removed_links = 0
    removed_terms = []
    if db_path.exists() and doc_names:
        conn = _connect(db_path)
        try:
            n_removed_links, removed_terms = _clean_sqlite(
                conn, doc_names, candidate_terms
            )
            conn.commit()
            conn.execute("VACUUM")
        finally:
            conn.close()

    # 5) 删除无引用术语对应的 entity/concept .md 文件
    term_files_removed = []
    for canonical, ttype in removed_terms:
        for sub in ("entity", "concept"):
            tf = wiki_dir / sub / f"{canonical}.md"
            if tf.exists():
                tf.unlink()
                term_files_removed.append(f"{sub}/{canonical}")
                break

    # 6) FAISS：删除这些文档的向量切片
    n_vectors_removed = 0
    if doc_names:
        n_vectors_removed = _clean_faiss(
            doc_names, vector_db_dir,
            app_core.EMBEDDING_MODEL, app_core.dashscope.api_key,
        )

    # 7) Word/PDF 文档：删提取图片目录（新命名 images/{stem}_{扩展名}）；
    #    旧版本的 images/{stem} 仅在没有同名 .md 文档占用时一并清理，避免误删
    #    .doc 另删转换临时文件
    images_removed = False
    if suffix in IMAGE_SUFFIXES:
        if suffix in PAGED_SUFFIXES:
            img_dirs = [images_root / f"{stem}_{suffix.lstrip('.')}"]
            if not (raw_dir / f"{stem}.md").exists():
                img_dirs.append(images_root / stem)
        else:
            img_dirs = [images_root / stem]
        for img_dir in img_dirs:
            if img_dir.is_dir():
                shutil.rmtree(img_dir)
                images_removed = True
    if suffix in (".doc", ".docx"):
        converted = doc_convert_dir / f"{stem}.docx"
        if converted.exists():
            converted.unlink()

    return {
        "source_files_removed": doc_names,
        "term_document_links_removed": n_removed_links,
        "terms_removed": term_files_removed,
        "terms_kept": sorted(candidate_terms - {c for c, _ in removed_terms}),
        "vectors_removed": n_vectors_removed,
        "images_removed": images_removed,
    }


def clear_derived_for_rebuild(raw_name, *, raw_dir=RAW_DIR, wiki_dir=WIKI_DIR):
    """重建前置清理：删除该文件的全部派生产物，保留 Raw 文件本体。返回统计字典。

    线程安全：模块级锁串行化。
    """
    with _delete_lock:
        stats = _clear_derived(raw_name, raw_dir, wiki_dir)
        _invalidate_runtime_caches()
        return stats


def delete_raw_file(raw_name, *, raw_dir=RAW_DIR, wiki_dir=WIKI_DIR):
    """删除单个 Raw 文件并级联清理其全部派生产物。返回统计字典。

    线程安全：模块级锁串行化整个删除流程。文件不存在时抛 FileNotFoundError。
    """
    with _delete_lock:
        stats = _clear_derived(raw_name, raw_dir, wiki_dir)
        # 最后删除 Raw 文件本体
        raw_path = Path(raw_dir) / raw_name
        raw_path.unlink()
        # 清理该 Markdown 在 Raw 下的专属图片目录 Raw/images/<stem>/，
        # 避免导入时复制的图片残留。Raw/images/ 若变空也一并删除。
        stem = raw_path.stem
        raw_images_dir = Path(raw_dir) / "images" / stem
        if raw_images_dir.is_dir():
            shutil.rmtree(raw_images_dir, ignore_errors=True)
            try:
                images_root = Path(raw_dir) / "images"
                if images_root.is_dir() and not any(images_root.iterdir()):
                    images_root.rmdir()
            except OSError:
                pass
        # 失效问答进程内缓存的旧向量库/BM25（正在处理中的请求仍用旧引用，
        # 下一次请求起读到的就是删除后的状态）
        _invalidate_runtime_caches()
        return {"raw_file": raw_name, **stats}
