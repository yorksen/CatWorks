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
"""test_doc_deleter.py — doc_deleter 级联删除的沙箱测试

在临时目录构造迷你 Wiki（Raw + source + entity/concept + SQLite + FAISS +
Word 派生图片/转换文件），验证删除单个 Raw 文件时：
  1. .md Raw → 同名 source 1:1 删除；.docx/.pdf Raw → 分页 md 1:N 删除
  2. SQLite documents/term_document 记录删除，仅被删文档引用的术语一并删除，
     仍被其他文档引用的术语保留
  3. 独占的 entity/concept .md 删除，共享的保留
  4. FAISS 中该文档的切片删除并重建 doc_map，磁盘库可重新加载
  5. Word 额外清理 images/<stem>/ 与 .doc_converted/<stem>.docx
  6. 文件名路径穿越被拒；不存在的文件抛 FileNotFoundError
  7. 删除后问答进程内缓存（向量库/BM25）被失效

全程离线：构造 FAISS 用 MagicMock 作为 embeddings（from_embeddings 不调用
嵌入接口）；删除阶段加载 FAISS 用占位 API key（load/delete/save 均不联网）。

运行:
  python test_doc_deleter.py
  python -m unittest test_doc_deleter -v
"""

import sys
from pathlib import Path

# 直接运行时确保项目根在 sys.path（pytest 场景由 test_cases/conftest.py 负责）
ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pickle
import shutil
import sqlite3
import tempfile
import unittest
from unittest.mock import MagicMock

import numpy as np


from sources.core import app_core
from sources.docproc import doc_deleter
from sources.kb import build_index_db
from langchain_community.vectorstores import FAISS


def _build_faiss(vector_dir, chunks):
    """在指定目录构造 FAISS 库（与 build_vector_db.py 相同的落盘格式）。

    chunks: [{"text": str, "source": str}, ...]
    """
    rng = np.random.default_rng(42)
    dim = 8
    texts, vectors, metadatas = [], [], []
    for c in chunks:
        texts.append(c["text"])
        vectors.append(rng.random(dim).astype("float32"))
        metadatas.append({"source": c["source"]})
    store = FAISS.from_embeddings(
        list(zip(texts, vectors)), MagicMock(), metadatas=metadatas
    )
    vector_dir.mkdir(parents=True, exist_ok=True)
    store.save_local(str(vector_dir))
    doc_map = {
        row_idx: store.docstore.search(ds_id).metadata.get("source", "")
        for row_idx, ds_id in store.index_to_docstore_id.items()
    }
    with open(vector_dir / "doc_map.pkl", "wb") as f:
        pickle.dump(doc_map, f)


def _load_faiss_sources(vector_dir):
    """重新从磁盘加载 FAISS，返回 (总行数, source 集合, doc_map)。"""
    store = FAISS.load_local(
        str(vector_dir), MagicMock(), allow_dangerous_deserialization=True
    )
    sources = {
        doc.metadata.get("source", "")
        for doc in store.docstore._dict.values()
    }
    with open(vector_dir / "doc_map.pkl", "rb") as f:
        doc_map = pickle.load(f)
    return store.index.ntotal, sources, doc_map


class Sandbox:
    """构造/销毁迷你 Wiki 沙箱。"""

    def __init__(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="wiki_delete_test_"))
        self.raw = self.tmp / "Raw"
        self.wiki = self.tmp / "Wiki"
        self.source = self.wiki / "source"
        self.entity = self.wiki / "entity"
        self.concept = self.wiki / "concept"
        self.vector = self.wiki / "vector_db"
        for d in (self.raw, self.source, self.entity, self.concept):
            d.mkdir(parents=True, exist_ok=True)

    def cleanup(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def add_raw(self, name, content="raw"):
        p = self.raw / name
        if isinstance(content, bytes):
            p.write_bytes(content)
        else:
            p.write_text(content, encoding="utf-8")
        return p

    def add_source(self, name, content):
        (self.source / name).write_text(content, encoding="utf-8")

    def add_term(self, ttype, name):
        d = self.entity if ttype == "entity" else self.concept
        (d / f"{name}.md").write_text("", encoding="utf-8")

    def build_db(self, docs, links):
        """建 SQLite。docs: [doc_name,...]；links: {doc_name: {term: occ}}。"""
        conn = sqlite3.connect(str(self.wiki / "wiki_index.db"))
        conn.executescript(build_index_db.SCHEMA)
        term_ids = {}
        for name, ttype in (
            ("华为", "entity"), ("小米", "entity"), ("特斯拉", "entity"),
            ("云栖大会", "concept"),
        ):
            cur = conn.execute(
                "INSERT INTO terms (name, type, file_path) VALUES (?, ?, ?)",
                (name, ttype, f"{ttype}/{name}.md"),
            )
            term_ids[name] = cur.lastrowid
        doc_ids = {}
        for name in docs:
            cur = conn.execute(
                "INSERT INTO documents (name, file_path) VALUES (?, ?)",
                (name, f"source/{name}"),
            )
            doc_ids[name] = cur.lastrowid
        for doc, term_occ in links.items():
            for term, occ in term_occ.items():
                conn.execute(
                    "INSERT INTO term_document (term_id, document_id, occurrences) "
                    "VALUES (?, ?, ?)",
                    (term_ids[term], doc_ids[doc], occ),
                )
        conn.commit()
        conn.close()

    def db_counts(self):
        conn = sqlite3.connect(str(self.wiki / "wiki_index.db"))
        q = lambda sql: conn.execute(sql).fetchone()[0]
        out = {
            "documents": q("SELECT COUNT(*) FROM documents"),
            "terms": q("SELECT COUNT(*) FROM terms"),
            "links": q("SELECT COUNT(*) FROM term_document"),
            "doc_names": {r[0] for r in conn.execute("SELECT name FROM documents")},
            "term_names": {r[0] for r in conn.execute("SELECT name FROM terms")},
        }
        conn.close()
        return out


class TestDocDeleter(unittest.TestCase):

    def setUp(self):
        self.sb = Sandbox()

    def tearDown(self):
        self.sb.cleanup()

    def _setup_full(self):
        """两个 md + 一个 docx 的完整沙箱。"""
        sb = self.sb
        sb.add_raw("A.md")
        sb.add_raw("B.md")
        sb.add_raw("产品手册.docx", b"fake-docx-bytes")  # deleter 不打开本体

        sb.add_source("A.md", "关于[[华为]]和[[小米]]的文档")
        sb.add_source("B.md", "[[华为]]出现三次：[[华为]][[华为]]，还有[[云栖大会]]")
        sb.add_source("产品手册_page_001.md", "[[特斯拉]]产品介绍，再次提到[[特斯拉]]")

        sb.add_term("entity", "华为")
        sb.add_term("entity", "小米")
        sb.add_term("entity", "特斯拉")
        sb.add_term("concept", "云栖大会")

        sb.build_db(
            ["A.md", "B.md", "产品手册_page_001.md"],
            {
                "A.md": {"华为": 1, "小米": 1},
                "B.md": {"华为": 3, "云栖大会": 1},
                "产品手册_page_001.md": {"特斯拉": 2},
            },
        )

        _build_faiss(sb.vector, [
            {"text": "A 的切片一", "source": "A.md"},
            {"text": "A 的切片二", "source": "A.md"},
            {"text": "B 的切片", "source": "B.md"},
            {"text": "产品分页一", "source": "产品手册_page_001.md"},
            {"text": "产品分页二", "source": "产品手册_page_001.md"},
        ])

        img_dir = sb.wiki / "images" / "产品手册"
        img_dir.mkdir(parents=True)
        (img_dir / "image_1.png").write_bytes(b"png")
        conv_dir = sb.wiki / ".doc_converted"
        conv_dir.mkdir(parents=True)
        (conv_dir / "产品手册.docx").write_bytes(b"converted")

    # ---------- 列举 ----------

    def test_list_raw_files(self):
        sb = self.sb
        sb.add_raw("中.md")
        sb.add_raw("a.docx")
        sb.add_raw("~$locked.docx", b"")
        (sb.raw / ".hidden").write_text("x", encoding="utf-8")
        names = doc_deleter.list_raw_files(sb.raw)
        self.assertEqual(names, ["a.docx", "中.md"])

    # ---------- md 级联删除 ----------

    def test_delete_md_keeps_shared_terms_and_removes_exclusive(self):
        sb = self.sb
        self._setup_full()

        stats = doc_deleter.delete_raw_file("A.md", raw_dir=sb.raw, wiki_dir=sb.wiki)

        # Raw 与派生源文档
        self.assertFalse((sb.raw / "A.md").exists())
        self.assertTrue((sb.raw / "B.md").exists())
        self.assertFalse((sb.source / "A.md").exists())
        self.assertTrue((sb.source / "B.md").exists())

        # 统计信息
        self.assertEqual(stats["source_files_removed"], ["A.md"])
        self.assertEqual(stats["term_document_links_removed"], 2)
        self.assertIn("entity/小米", stats["terms_removed"])
        self.assertIn("华为", stats["terms_kept"])
        self.assertEqual(stats["vectors_removed"], 2)

        # 独占术语 小米 删除；共享术语 华为 保留；其他术语不受影响
        self.assertFalse((sb.entity / "小米.md").exists())
        self.assertTrue((sb.entity / "华为.md").exists())
        self.assertTrue((sb.entity / "特斯拉.md").exists())
        self.assertTrue((sb.concept / "云栖大会.md").exists())

        counts = sb.db_counts()
        self.assertEqual(counts["documents"], 2)
        self.assertEqual(counts["links"], 3)  # 华为-B 3 次？行数：华为-B/云栖大会-B/特斯拉-page = 3 行
        self.assertEqual(counts["terms"], 3)
        self.assertNotIn("小米", counts["term_names"])
        self.assertNotIn("A.md", counts["doc_names"])

        # 向量库：A 的 2 个切片消失，doc_map 重建且可重新加载
        ntotal, sources, doc_map = _load_faiss_sources(sb.vector)
        self.assertEqual(ntotal, 3)
        self.assertEqual(sources, {"B.md", "产品手册_page_001.md"})
        self.assertEqual(
            set(doc_map.values()), {"B.md", "产品手册_page_001.md"}
        )
        self.assertEqual(set(doc_map.keys()), set(range(ntotal)))

    def test_sequential_delete_eventually_removes_shared_term(self):
        """B 也删除后，原本共享的 华为/云栖大会 变为无引用，应被级联删除。"""
        sb = self.sb
        self._setup_full()

        doc_deleter.delete_raw_file("A.md", raw_dir=sb.raw, wiki_dir=sb.wiki)
        stats = doc_deleter.delete_raw_file("B.md", raw_dir=sb.raw, wiki_dir=sb.wiki)

        self.assertFalse((sb.raw / "B.md").exists())
        self.assertFalse((sb.source / "B.md").exists())
        self.assertIn("entity/华为", stats["terms_removed"])
        self.assertIn("concept/云栖大会", stats["terms_removed"])
        self.assertFalse((sb.entity / "华为.md").exists())
        self.assertFalse((sb.concept / "云栖大会.md").exists())
        # docx 的产物原封不动
        self.assertTrue((sb.source / "产品手册_page_001.md").exists())
        self.assertTrue((sb.entity / "特斯拉.md").exists())

        counts = sb.db_counts()
        self.assertEqual(counts["documents"], 1)
        self.assertEqual(counts["terms"], 1)
        self.assertEqual(counts["links"], 1)  # 特斯拉-page 2 次 = 1 行

        ntotal, sources, _ = _load_faiss_sources(sb.vector)
        self.assertEqual(ntotal, 2)
        self.assertEqual(sources, {"产品手册_page_001.md"})

    # ---------- docx 1:N 级联删除 ----------

    def test_delete_docx_removes_pages_images_converted_and_vectors(self):
        sb = self.sb
        self._setup_full()

        stats = doc_deleter.delete_raw_file(
            "产品手册.docx", raw_dir=sb.raw, wiki_dir=sb.wiki
        )

        self.assertFalse((sb.raw / "产品手册.docx").exists())
        self.assertEqual(stats["source_files_removed"], ["产品手册_page_001.md"])
        self.assertFalse((sb.source / "产品手册_page_001.md").exists())
        self.assertTrue(stats["images_removed"])
        self.assertFalse((sb.wiki / "images" / "产品手册").exists())
        self.assertFalse((sb.wiki / ".doc_converted" / "产品手册.docx").exists())
        self.assertIn("entity/特斯拉", stats["terms_removed"])
        self.assertFalse((sb.entity / "特斯拉.md").exists())
        self.assertEqual(stats["vectors_removed"], 2)

        counts = sb.db_counts()
        self.assertEqual(counts["documents"], 2)
        self.assertNotIn("产品手册_page_001.md", counts["doc_names"])
        self.assertEqual(counts["terms"], 3)

        ntotal, sources, _ = _load_faiss_sources(sb.vector)
        self.assertEqual(ntotal, 3)
        self.assertEqual(sources, {"A.md", "B.md"})

    def test_delete_pdf_cleans_pages_images_vectors(self):
        """删除 Raw 中的 PDF：分页源文档、图片目录、索引与向量记录全部级联清理。"""
        sb = self.sb
        sb.add_raw("白皮书.pdf", b"%PDF-1.4 fake")
        sb.add_source("白皮书_page_001.md", "[[特斯拉]]开篇，提及[[特斯拉]]")
        sb.add_source("白皮书_page_002.md", "[[云栖大会]]的补充说明")
        # 同 stem 的其他文档分页不应被误删
        sb.add_source("白皮书附录_page_001.md", "无关文档")
        sb.add_term("entity", "特斯拉")
        sb.add_term("concept", "云栖大会")
        sb.build_db(
            ["白皮书_page_001.md", "白皮书_page_002.md", "白皮书附录_page_001.md"],
            {"白皮书_page_001.md": {"特斯拉": 2},
             "白皮书_page_002.md": {"云栖大会": 1}},
        )
        _build_faiss(sb.vector, [
            {"text": "白皮书分页一", "source": "白皮书_page_001.md"},
            {"text": "白皮书分页二", "source": "白皮书_page_002.md"},
            {"text": "附录", "source": "白皮书附录_page_001.md"},
        ])
        img_dir = sb.wiki / "images" / "白皮书"
        img_dir.mkdir(parents=True)
        (img_dir / "image_1.png").write_bytes(b"png")

        stats = doc_deleter.delete_raw_file(
            "白皮书.pdf", raw_dir=sb.raw, wiki_dir=sb.wiki)

        self.assertFalse((sb.raw / "白皮书.pdf").exists())
        self.assertEqual(stats["source_files_removed"],
                         ["白皮书_page_001.md", "白皮书_page_002.md"])
        self.assertFalse((sb.source / "白皮书_page_001.md").exists())
        self.assertFalse((sb.source / "白皮书_page_002.md").exists())
        self.assertTrue((sb.source / "白皮书附录_page_001.md").exists())
        self.assertTrue(stats["images_removed"])
        self.assertFalse(img_dir.exists())
        self.assertIn("entity/特斯拉", stats["terms_removed"])
        self.assertIn("concept/云栖大会", stats["terms_removed"])
        self.assertEqual(stats["vectors_removed"], 2)

        counts = sb.db_counts()
        self.assertEqual(counts["doc_names"], {"白皮书附录_page_001.md"})
        ntotal, sources, _ = _load_faiss_sources(sb.vector)
        self.assertEqual(ntotal, 1)
        self.assertEqual(sources, {"白皮书附录_page_001.md"})

    def test_same_stem_docx_and_pdf_coexist_without_overwrite(self):
        """同名 a.docx 与 a.pdf 的分页产物/图片目录按扩展名区分，互不覆盖。"""
        sb = self.sb
        sb.add_raw("a.docx", b"fake")
        sb.add_raw("a.pdf", b"%PDF-1.4 fake")
        sb.add_source("a_docx_page_001.md", "docx 内容")
        sb.add_source("a_pdf_page_001.md", "pdf 内容")
        sb.build_db(["a_docx_page_001.md", "a_pdf_page_001.md"], {})
        _build_faiss(sb.vector, [
            {"text": "docx", "source": "a_docx_page_001.md"},
            {"text": "pdf", "source": "a_pdf_page_001.md"},
        ])
        for tag in ("a_docx", "a_pdf"):
            d = sb.wiki / "images" / tag
            d.mkdir(parents=True)
            (d / "image_1.png").write_bytes(b"png")

        stats = doc_deleter.delete_raw_file(
            "a.docx", raw_dir=sb.raw, wiki_dir=sb.wiki)

        self.assertEqual(stats["source_files_removed"], ["a_docx_page_001.md"])
        self.assertFalse((sb.source / "a_docx_page_001.md").exists())
        self.assertTrue((sb.source / "a_pdf_page_001.md").exists())
        self.assertFalse((sb.wiki / "images" / "a_docx").exists())
        self.assertTrue((sb.wiki / "images" / "a_pdf" / "image_1.png").exists())
        self.assertEqual(sb.db_counts()["doc_names"], {"a_pdf_page_001.md"})
        _ntotal, sources, _ = _load_faiss_sources(sb.vector)
        self.assertEqual(sources, {"a_pdf_page_001.md"})

    def test_docx_does_not_touch_same_stem_md(self):
        """a.docx 与 a.md 共存：删除 a.docx 不动 a.md 的 source 与 images/a。"""
        sb = self.sb
        sb.add_raw("a.docx", b"fake")
        sb.add_raw("a.md", "# a")
        sb.add_source("a.md", "md 内容")
        sb.add_source("a_docx_page_001.md", "docx 内容")
        img_a = sb.wiki / "images" / "a"
        img_a.mkdir(parents=True)
        (img_a / "image_1.png").write_bytes(b"png")

        stats = doc_deleter.delete_raw_file(
            "a.docx", raw_dir=sb.raw, wiki_dir=sb.wiki)

        self.assertEqual(stats["source_files_removed"], ["a_docx_page_001.md"])
        self.assertTrue((sb.source / "a.md").exists())
        self.assertTrue((img_a / "image_1.png").exists())

    def test_delete_everything_leaves_empty_reloadable_store(self):
        """全部文件删完后，空向量库仍可加载，doc_map 为空。"""
        sb = self.sb
        self._setup_full()
        for name in ("A.md", "B.md", "产品手册.docx"):
            doc_deleter.delete_raw_file(name, raw_dir=sb.raw, wiki_dir=sb.wiki)

        ntotal, sources, doc_map = _load_faiss_sources(sb.vector)
        self.assertEqual(ntotal, 0)
        self.assertEqual(sources, set())
        self.assertEqual(doc_map, {})
        counts = sb.db_counts()
        self.assertEqual((counts["documents"], counts["terms"], counts["links"]),
                         (0, 0, 0))

    # ---------- 异常与边界 ----------

    def test_reject_path_traversal(self):
        sb = self.sb
        sb.add_raw("A.md")
        for bad in ("../A.md", "a/b.md", "..", "", "x\\y"):
            with self.assertRaises(ValueError):
                doc_deleter.delete_raw_file(bad, raw_dir=sb.raw, wiki_dir=sb.wiki)
        # 被拒后文件仍在
        self.assertTrue((sb.raw / "A.md").exists())

    def test_missing_file_raises(self):
        with self.assertRaises(FileNotFoundError):
            doc_deleter.delete_raw_file(
                "不存在.md", raw_dir=self.sb.raw, wiki_dir=self.sb.wiki
            )

    def test_raw_only_file_without_any_derived_data(self):
        """没有任何派生产物时，删 Raw 也应成功，不报错。"""
        sb = self.sb
        sb.add_raw("孤立.md")
        # 只有空 source/entity/concept 目录，无 DB、无向量库、无图片目录
        stats = doc_deleter.delete_raw_file("孤立.md", raw_dir=sb.raw, wiki_dir=sb.wiki)
        self.assertFalse((sb.raw / "孤立.md").exists())
        self.assertEqual(stats["source_files_removed"], [])
        self.assertEqual(stats["vectors_removed"], 0)
        self.assertEqual(stats["terms_removed"], [])

    # ---------- 运行时缓存失效 ----------

    def test_runtime_caches_invalidated(self):
        sb = self.sb
        self._setup_full()
        from sources.core import vector_store
        sentinel = object()
        vector_store._vector_store = sentinel
        from sources.retrieval import hybrid_retrieval
        hybrid_retrieval._bm25 = sentinel
        hybrid_retrieval._chunks = sentinel
        hybrid_retrieval._sources = sentinel

        doc_deleter.delete_raw_file("A.md", raw_dir=sb.raw, wiki_dir=sb.wiki)

        self.assertIsNone(vector_store._vector_store)
        self.assertIsNone(hybrid_retrieval._bm25)
        self.assertIsNone(hybrid_retrieval._chunks)
        self.assertIsNone(hybrid_retrieval._sources)


if __name__ == "__main__":
    unittest.main(verbosity=2)
