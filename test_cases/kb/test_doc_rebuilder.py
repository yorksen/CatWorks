#!/usr/bin/env python
"""test_doc_rebuilder.py — 增量重建引擎（sources.docproc.doc_rebuilder）测试

覆盖 specs/知识库重建流水线.md 的验收标准：
- 状态机：running/done/succeeded/failed/skipped 正确流转
- 重复启动拒绝；停止后未开始的文件标记 skipped
- 阶段B 收尾持有 doc_deleter._delete_lock
- _embed_batches 重试至多 3 次
- _merge_vectors 维度变更时整库重建，旧切片不残留
- _extract_one 幻觉过滤与术语文件创建
- _empty_source_names 识别空文档
- _invalidate_runtime_caches 必执行

全程离线：FAISS 用真实库 + MagicMock embeddings（不调用网络）。
"""

import threading
import time
from pathlib import Path
from unittest.mock import MagicMock

import numpy as np
import pytest
from langchain_community.vectorstores import FAISS

from sources.core import vector_store
from sources.docproc import doc_deleter, doc_rebuilder
from sources.kb import extract_terms


class _PdfFakeDescriber:
    def describe(self, image_path, blob, prompt=None):
        return "图片描述"


class _PdfFakeTranslator:
    def translate_all(self, texts):
        return {}


# ---- 路径隔离 fixture ----

@pytest.fixture()
def rb(tmp_path, monkeypatch):
    """把 doc_rebuilder 的模块级路径绑定到临时目录。"""
    raw = tmp_path / "Raw"
    wiki = tmp_path / "Wiki"
    source = wiki / "source"
    entity = wiki / "entity"
    concept = wiki / "concept"
    vector = wiki / "vector_db"
    for d in (raw, source, entity, concept):
        d.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(doc_rebuilder, "RAW_DIR", raw)
    monkeypatch.setattr(doc_rebuilder, "WIKI_DIR", wiki)
    monkeypatch.setattr(doc_rebuilder, "SOURCE_DIR", source)
    monkeypatch.setattr(doc_rebuilder, "ENTITY_DIR", entity)
    monkeypatch.setattr(doc_rebuilder, "CONCEPT_DIR", concept)
    monkeypatch.setattr(doc_rebuilder, "VECTOR_DB_DIR", vector)
    yield doc_rebuilder, raw, source, entity, concept, vector


@pytest.fixture(autouse=True)
def _reset_state():
    """每个用例前重置模块级任务状态，避免跨用例污染。"""
    doc_rebuilder._state.update({
        "running": False,
        "stop_requested": False,
        "total": 0,
        "done": 0,
        "succeeded": 0,
        "failed": 0,
        "current": None,
        "files": {},
        "started_at": None,
        "finished_at": None,
        "message": "",
        "fatal_error": None,
    })
    yield


# ---- 状态查询与快照隔离 ----

def test_get_status_snapshot_isolated():
    """get_status 返回的 files 是深拷贝，外部修改不影响内部状态。"""
    doc_rebuilder._state["files"] = {"a.md": {"status": "done", "detail": "ok"}}
    snap = doc_rebuilder.get_status()
    snap["files"]["a.md"]["status"] = "hacked"
    assert doc_rebuilder._state["files"]["a.md"]["status"] == "done"


def test_request_stop_only_when_running():
    """非运行状态 request_stop 返回 False。"""
    assert doc_rebuilder.request_stop() is False
    doc_rebuilder._state["running"] = True
    assert doc_rebuilder.request_stop() is True
    assert doc_rebuilder._state["stop_requested"] is True


# ---- delete_block_reason：重建进行中的删除放行范围 ----

def test_delete_block_reason_idle_always_allows():
    """非重建期间不限制任何文件（含不存在于状态表中的名字）。"""
    assert doc_rebuilder.delete_block_reason("任意.md") is None
    doc_rebuilder._state["files"] = {"a.md": {"status": "running"}}
    assert doc_rebuilder.delete_block_reason("a.md") is None


def test_delete_block_reason_allows_finished_failures():
    """重建中：解析已失败 / 停止跳过 / 不在本批次内的文件可立即删除。"""
    doc_rebuilder._state["running"] = True
    doc_rebuilder._state["files"] = {
        "加密.pdf": {"status": "failed"},
        "待处理.md": {"status": "skipped"},
    }
    assert doc_rebuilder.delete_block_reason("加密.pdf") is None
    assert doc_rebuilder.delete_block_reason("待处理.md") is None
    assert doc_rebuilder.delete_block_reason("未参与本次重建.md") is None


def test_delete_block_reason_blocks_in_flight_and_done():
    """重建中：pending/running（未处理完）与 done（向量未落盘）一律给原因。"""
    doc_rebuilder._state["running"] = True
    doc_rebuilder._state["files"] = {
        "排队中.md": {"status": "pending"},
        "解析中.md": {"status": "running"},
        "已完成.md": {"status": "done"},
    }
    assert "尚未开始解析" in doc_rebuilder.delete_block_reason("排队中.md")
    assert "正在解析中" in doc_rebuilder.delete_block_reason("解析中.md")
    assert "请稍候再删除" in doc_rebuilder.delete_block_reason("已完成.md")


# ---- start_rebuild：校验与重复启动拒绝 ----

def test_start_rebuild_rejects_invalid_files(rb):
    module, raw, *_ = rb
    ok, msg = module.start_rebuild(["不存在.md", "../x.md"])
    assert ok is False
    assert "没有有效" in msg


def test_start_rebuild_accepts_valid_files(rb, monkeypatch):
    module, raw, *_ = rb
    (raw / "a.md").write_text("x", encoding="utf-8")
    # 阻止真实后台线程执行
    monkeypatch.setattr(module, "_run", lambda files: None)
    ok, msg = module.start_rebuild(["a.md"])
    assert ok is True
    assert "已开始重建" in msg
    assert module.get_status()["running"] is True
    # 手动释放锁，避免影响其他用例
    module._task_lock.release()
    module._state["running"] = False


def test_start_rebuild_rejects_when_running(rb, monkeypatch):
    module, raw, *_ = rb
    (raw / "a.md").write_text("x", encoding="utf-8")
    monkeypatch.setattr(module, "_run", lambda files: None)
    ok1, _ = module.start_rebuild(["a.md"])
    assert ok1 is True
    ok2, msg2 = module.start_rebuild(["a.md"])
    assert ok2 is False
    assert "已有重建任务" in msg2
    module._task_lock.release()
    module._state["running"] = False


# ---- _run 状态流转（同步调用，fake 阶段A/阶段B）----

def test_run_marks_done_and_skipped(rb, monkeypatch):
    module, raw, *_ = rb
    for name in ("a.md", "b.md", "c.md"):
        (raw / name).write_text("x", encoding="utf-8")

    processed = []

    def fake_process(name, splitter, embeddings):
        processed.append(name)
        if name == "a.md":
            return {"old_names": set(), "source_names": ["a.md"], "n_terms": 0, "items": []}
        raise RuntimeError("模拟失败")

    monkeypatch.setattr(module, "_process_file", fake_process)
    monkeypatch.setattr(module, "_max_workers", lambda: 1)
    monkeypatch.setattr(module, "_relink_all", lambda: None)
    monkeypatch.setattr(module, "_merge_vectors", lambda old, new: (0, set()))
    monkeypatch.setattr(module.build_index_db, "build_index", lambda **kw: None)
    monkeypatch.setattr(module.doc_deleter, "_invalidate_runtime_caches", lambda: None)

    # 第一个文件完成后请求停止，后续文件应 skipped
    original_wait = module.wait

    def stop_after_first(*args, **kwargs):
        result = original_wait(*args, **kwargs)
        module._state["stop_requested"] = True
        return result

    monkeypatch.setattr(module, "wait", stop_after_first)
    module._task_lock.acquire()   # _run 结束时 release，需先持有
    module._run(["a.md", "b.md", "c.md"])

    st = module.get_status()
    assert st["running"] is False
    assert st["succeeded"] == 1
    assert st["failed"] == 0  # b/c 未执行，不算失败
    assert st["files"]["a.md"]["status"] == "done"
    assert st["files"]["b.md"]["status"] == "skipped"
    assert st["files"]["c.md"]["status"] == "skipped"
    assert "已停止" in st["message"]


def test_run_failure_detail_recorded(rb, monkeypatch):
    module, raw, *_ = rb
    (raw / "a.md").write_text("x", encoding="utf-8")

    def fake_process(name, splitter, embeddings):
        raise RuntimeError("解析出错")

    monkeypatch.setattr(module, "_process_file", fake_process)
    monkeypatch.setattr(module, "_max_workers", lambda: 1)
    monkeypatch.setattr(module, "_relink_all", lambda: None)
    monkeypatch.setattr(module, "_merge_vectors", lambda old, new: (0, set()))
    monkeypatch.setattr(module.build_index_db, "build_index", lambda **kw: None)
    monkeypatch.setattr(module.doc_deleter, "_invalidate_runtime_caches", lambda: None)

    module._task_lock.acquire()
    module._run(["a.md"])
    st = module.get_status()
    assert st["failed"] == 1
    assert "解析出错" in st["files"]["a.md"]["detail"]


def test_run_stage_b_holds_delete_lock(rb, monkeypatch):
    """阶段B 执行时必须持有 doc_deleter._delete_lock。"""
    module, raw, *_ = rb
    (raw / "a.md").write_text("x", encoding="utf-8")

    monkeypatch.setattr(module, "_process_file",
                        lambda *a: {"old_names": set(), "source_names": ["a.md"],
                                    "n_terms": 0, "items": []})
    monkeypatch.setattr(module, "_max_workers", lambda: 1)
    monkeypatch.setattr(module, "_merge_vectors", lambda old, new: (0, set()))
    monkeypatch.setattr(module.build_index_db, "build_index", lambda **kw: None)
    monkeypatch.setattr(module.doc_deleter, "_invalidate_runtime_caches", lambda: None)

    lock_held = []

    def fake_relink():
        lock_held.append(module.doc_deleter._delete_lock.locked())

    monkeypatch.setattr(module, "_relink_all", fake_relink)
    module._task_lock.acquire()
    module._run(["a.md"])
    assert lock_held == [True]


def test_run_invalidates_caches_even_on_error(rb, monkeypatch):
    """阶段B 出错时仍必须执行缓存失效。"""
    module, raw, *_ = rb
    (raw / "a.md").write_text("x", encoding="utf-8")

    monkeypatch.setattr(module, "_process_file",
                        lambda *a: {"old_names": set(), "source_names": ["a.md"],
                                    "n_terms": 0, "items": []})
    monkeypatch.setattr(module, "_max_workers", lambda: 1)
    monkeypatch.setattr(module, "_relink_all", lambda: None)
    monkeypatch.setattr(module, "_merge_vectors",
                        lambda old, new: (_ for _ in ()).throw(RuntimeError("合并失败")))
    monkeypatch.setattr(module.build_index_db, "build_index", lambda **kw: None)

    invalidated = []
    monkeypatch.setattr(module.doc_deleter, "_invalidate_runtime_caches",
                        lambda: invalidated.append(True))

    module._task_lock.acquire()
    module._run(["a.md"])
    st = module.get_status()
    assert st["fatal_error"] is not None
    assert "合并失败" in st["fatal_error"]
    assert invalidated == [True]


# ---- _embed_batches：重试与错误信息 ----

def test_embed_batches_retries_then_fails():
    emb = MagicMock()
    emb.embed_documents.side_effect = RuntimeError("限流 429")
    with pytest.raises(RuntimeError, match="嵌入接口限流"):
        doc_rebuilder._embed_batches(["文本1", "文本2"], emb)
    assert emb.embed_documents.call_count == doc_rebuilder.EMBED_MAX_RETRY


def test_embed_batches_success():
    emb = MagicMock()
    emb.embed_documents.return_value = [[0.1] * 4, [0.2] * 4]
    vecs = doc_rebuilder._embed_batches(["a", "b"], emb)
    assert vecs == [[0.1] * 4, [0.2] * 4]


# ---- _merge_vectors：维度变更整库重建 ----

def _build_store(vector_dir, chunks, dim):
    rng = np.random.default_rng(42)
    texts = [c["text"] for c in chunks]
    vectors = [rng.random(dim).astype("float32") for _ in chunks]
    metas = [{"source": c["source"]} for c in chunks]
    store = FAISS.from_embeddings(list(zip(texts, vectors)), MagicMock(), metadatas=metas)
    vector_dir.mkdir(parents=True, exist_ok=True)
    store.save_local(str(vector_dir))
    doc_map = {
        row_idx: store.docstore.search(ds_id).metadata.get("source", "")
        for row_idx, ds_id in store.index_to_docstore_id.items()
    }
    import pickle
    with open(vector_dir / "doc_map.pkl", "wb") as f:
        pickle.dump(doc_map, f)


def test_merge_vectors_dimension_change_rebuilds(rb, monkeypatch):
    """旧库维度 4，新向量维度 8 → 旧库作废，新库仅含新数据。"""
    module, _, source, _, _, vector = rb
    _build_store(vector, [{"text": "旧内容", "source": "old.md"}], dim=4)

    monkeypatch.setattr(module, "get_embeddings", lambda: MagicMock())
    from langchain_core.documents import Document
    new_items = [
        (Document(page_content="新内容一", metadata={"source": "new.md"}),
         np.random.default_rng(1).random(8).astype("float32")),
    ]
    n_added, covered = module._merge_vectors(["old.md"], new_items)
    assert n_added == 1
    assert covered == {"new.md"}
    # 磁盘重新加载后维度应为 8，且不含旧切片
    store = FAISS.load_local(str(vector), MagicMock(), allow_dangerous_deserialization=True)
    assert store.index.d == 8
    assert store.index.ntotal == 1
    sources = {d.metadata.get("source") for d in store.docstore._dict.values()}
    assert sources == {"new.md"}


def test_merge_vectors_deletes_old_chunks(rb, monkeypatch):
    """同名 source 的旧切片被删除，新切片写入。"""
    module, _, source, _, _, vector = rb
    _build_store(vector, [
        {"text": "旧切片1", "source": "a.md"},
        {"text": "旧切片2", "source": "a.md"},
        {"text": "其他", "source": "b.md"},
    ], dim=8)

    monkeypatch.setattr(module, "get_embeddings", lambda: MagicMock())
    from langchain_core.documents import Document
    new_items = [
        (Document(page_content="新切片", metadata={"source": "a.md"}),
         np.random.default_rng(1).random(8).astype("float32")),
    ]
    n_added, covered = module._merge_vectors(["a.md"], new_items)
    assert n_added == 1
    assert covered == {"a.md", "b.md"}
    store = FAISS.load_local(str(vector), MagicMock(), allow_dangerous_deserialization=True)
    assert store.index.ntotal == 2  # b.md 保留 + a.md 新切片
    sources = {d.metadata.get("source") for d in store.docstore._dict.values()}
    assert sources == {"a.md", "b.md"}


# ---- _extract_one：幻觉过滤与术语创建 ----

def test_extract_one_creates_terms_and_filters_hallucination(rb, monkeypatch):
    module, _, source, entity, concept, _ = rb
    (source / "a.md").write_text("华为发布了新产品，云栖大会在杭州举办。", encoding="utf-8")

    def fake_extract(text, cands):
        return {"华为", "不存在的词"}, {"云栖大会"}

    monkeypatch.setattr(module.extract_terms, "extract_from_doc", fake_extract)
    monkeypatch.setattr(module.extract_terms, "jieba_candidates", lambda t: set())

    n = module._extract_one(["a.md"])
    assert n == 2
    assert (entity / "华为.md").exists()
    assert (concept / "云栖大会.md").exists()
    # 幻觉词不创建文件
    assert not (entity / "不存在的词.md").exists()
    assert not (concept / "不存在的词.md").exists()


def test_extract_one_skips_existing_term_file(rb, monkeypatch):
    module, _, source, entity, concept, _ = rb
    (source / "a.md").write_text("华为", encoding="utf-8")
    (entity / "华为.md").write_text("已存在", encoding="utf-8")

    monkeypatch.setattr(module.extract_terms, "extract_from_doc",
                        lambda t, c: ({"华为"}, set()))
    monkeypatch.setattr(module.extract_terms, "jieba_candidates", lambda t: set())

    n = module._extract_one(["a.md"])
    assert n == 0
    assert (entity / "华为.md").read_text(encoding="utf-8") == "已存在"


# ---- _ingest_one：PDF 重建（spec《PDF 文档解析.md》AC-14） ----

def test_rebuild_pdf_regenerates_pages(rb, make_pdf, monkeypatch):
    """Raw 中的 PDF 重建：重新生成分页源文档，不产生重复或残留分页文件。"""
    from sources.docproc import pdf_to_md

    module, raw, source, *_ = rb
    monkeypatch.setattr(pdf_to_md, "SOURCE_DIR", source)
    monkeypatch.setattr(pdf_to_md, "IMAGES_ROOT", source.parent / "images")
    monkeypatch.setattr(pdf_to_md, "get_image_describer",
                        lambda: _PdfFakeDescriber())
    monkeypatch.setattr(pdf_to_md, "get_translator",
                        lambda: _PdfFakeTranslator())

    make_pdf([{"texts": [(72, 700, 10, "Page one body")]},
              {"texts": [(72, 700, 10, "Page two body")]}],
             path=raw / "手册.pdf")

    names = module._ingest_one("手册.pdf")
    assert names == ["手册_page_001.md", "手册_page_002.md"]
    # 重复重建：同名分页被覆盖，不产生 "(1)" 之类的重复文件
    assert module._ingest_one("手册.pdf") == names
    assert sorted(p.name for p in source.glob("手册*.md")) == names
    # 页数变少时旧分页不残留
    make_pdf([{"texts": [(72, 700, 10, "Only page")]}],
             path=raw / "手册.pdf")
    assert module._ingest_one("手册.pdf") == ["手册_page_001.md"]
    assert (source / "手册_page_002.md").exists() is False


# ---- _empty_source_names ----

def test_empty_source_names(rb):
    module, _, source, *_ = rb
    (source / "empty.md").write_text("   \n  ", encoding="utf-8")
    (source / "normal.md").write_text("正文", encoding="utf-8")
    assert module._empty_source_names() == {"empty.md"}


# ---- _norm 间隔符归一化 ----

def test_norm_removes_dots_and_spaces():
    assert doc_rebuilder._norm("蒂姆·库克") == "蒂姆库克"
    assert doc_rebuilder._norm("蒂姆 库克") == "蒂姆库克"
    assert doc_rebuilder._norm("蒂姆・库克") == "蒂姆库克"
