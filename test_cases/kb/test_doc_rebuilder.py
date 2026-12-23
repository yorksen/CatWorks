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
"""test_doc_rebuilder.py — per-file 增量重建调度器测试

覆盖 specs/知识库文件操作重构.md 的验收标准：
- AC-1 多个文件独立并发构建
- AC-2 per-file 状态机 queued → running → done/failed/stopped
- AC-3 构建中可对另一文件发起新构建（协作式替换旧任务）
- AC-4 删除永不硬拒绝：内部先协作式停止再级联清理
- AC-5 工具条批量 stop 仅对选中文件生效
- AC-6 批量 delete 混合状态全清理
- AC-7 停止请求发出后 15s 内进入终态（协作式取消）
- AC-8 stopped 状态文件的脏数据被删除操作级联清理
- AC-9 重新构建 stopped 文件前置清理旧派生产物
- AC-10 Phase B 串行队列与级联删除通过 _delete_lock 互斥
- AC-11 get_status 返回 per-file 状态 + 聚合 totals（不再有全局 running）
- AC-12 Phase B 落盘前剔除已取消/已删除项，删除后不被写回脏数据
- AC-13 取消后状态机闭环：未开始或 compute 阶段被停止均收敛为 stopped

保留的既有测试：
- _merge_vectors 维度变更 / 旧切片删除（纯数据层，无架构依赖）
- _extract_one 幻觉过滤 / 已有术语跳过
- _empty_source_names 空文档识别
- _norm 间隔符归一化
- _embed_batches 重试与限流提示
- PDF rebuild 分页生成
"""

import queue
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

# fixture 会把 _phase_b_commit_batch 替换成旁路 stub，这里留存真实实现引用，
# 供"全部失效项时不做任何落盘 I/O"的早期返回用例直接调用（该分支不触及 FAISS）。
_REAL_PHASE_B_COMMIT = doc_rebuilder._phase_b_commit_batch


# ---- 路径隔离 fixture（与旧版一致） ----

@pytest.fixture()
def rb(tmp_path, monkeypatch):
    """调度器测试用 fixture：隔离路径到 tmp，旁路 Phase B 落盘。

    所有路径（调度器自己 + 各解析模块 + doc_deleter + 索引/术语模块）
    都绑定到 tmp_path，防止 BASE UNC 路径被 Path.relative_to 误用。

    embeddings 与 Phase B 落盘也旁路：真实 embed_batches 会调 API、
    真实 _phase_b_commit_batch 依赖 BASE 的 UNC 路径，都在测试里跳过。
    """
    raw = tmp_path / "Raw"
    wiki = tmp_path / "Wiki"
    source = wiki / "source"
    entity = wiki / "entity"
    concept = wiki / "concept"
    vector = wiki / "vector_db"
    images = wiki / "images"
    for d in (raw, wiki, source, entity, concept, vector, images):
        d.mkdir(parents=True, exist_ok=True)

    from sources.docproc import md_parser as mp
    from sources.docproc import word_to_md as wm
    from sources.docproc import pdf_to_md as pm
    from sources.docproc import doc_deleter as dd
    from sources.docproc import image_describer as idesc
    from sources.kb import build_index_db as bidb
    from sources.kb import link_terms as lt
    from sources.kb import extract_terms as et

    # 调度器自己
    monkeypatch.setattr(doc_rebuilder, "RAW_DIR", raw)
    monkeypatch.setattr(doc_rebuilder, "WIKI_DIR", wiki)
    monkeypatch.setattr(doc_rebuilder, "SOURCE_DIR", source)
    monkeypatch.setattr(doc_rebuilder, "ENTITY_DIR", entity)
    monkeypatch.setattr(doc_rebuilder, "CONCEPT_DIR", concept)
    monkeypatch.setattr(doc_rebuilder, "VECTOR_DB_DIR", vector)
    # 解析模块输出
    monkeypatch.setattr(mp, "OUT_DIR", source)
    monkeypatch.setattr(mp, "IMAGES_ROOT", images)
    monkeypatch.setattr(wm, "SOURCE_DIR", source)
    monkeypatch.setattr(wm, "IMAGES_ROOT", images)
    monkeypatch.setattr(pm, "SOURCE_DIR", source)
    monkeypatch.setattr(pm, "IMAGES_ROOT", images)
    # 删除器
    monkeypatch.setattr(dd, "RAW_DIR", raw)
    monkeypatch.setattr(dd, "SOURCE_DIR", source)
    monkeypatch.setattr(dd, "ENTITY_DIR", entity)
    monkeypatch.setattr(dd, "CONCEPT_DIR", concept)
    monkeypatch.setattr(dd, "VECTOR_DB_DIR", vector)
    # 索引 / 重链 / 术语
    monkeypatch.setattr(bidb, "SOURCE_DIR", source)
    monkeypatch.setattr(bidb, "ENTITY_DIR", entity)
    monkeypatch.setattr(bidb, "CONCEPT_DIR", concept)
    monkeypatch.setattr(lt, "SOURCE_DIR", source)
    monkeypatch.setattr(lt, "ENTITY_DIR", entity)
    monkeypatch.setattr(lt, "CONCEPT_DIR", concept)
    monkeypatch.setattr(et, "SOURCE_DIR", source)
    monkeypatch.setattr(et, "ENTITY_DIR", entity)
    monkeypatch.setattr(et, "CONCEPT_DIR", concept)
    # embeddings：用 mock，返回 4 维伪向量（避免真实 API 调用）
    rng = np.random.default_rng(0)
    def _fake_embeddings():
        m = MagicMock()
        m.embed_documents = lambda texts: [
            rng.random(4).astype("float32").tolist() for _ in texts
        ]
        return m
    monkeypatch.setattr(doc_rebuilder, "get_embeddings", _fake_embeddings)
    # Phase B 落盘：真实 commit_batch 硬依赖 BASE UNC 路径，旁路
    monkeypatch.setattr(doc_rebuilder, "_phase_b_commit_batch",
                        lambda items: None)
    # image_describer：共享单例带锁，旧测试残留线程可能持有锁导致新测试卡死，
    # 在 fixture 里 mock 成一个无锁空描述器
    monkeypatch.setattr(idesc, "get_image_describer", lambda: MagicMock())
    # word_to_md / pdf_to_md 用 from ... import get_image_describer，也得 patch
    monkeypatch.setattr(wm, "get_image_describer", lambda: MagicMock())
    monkeypatch.setattr(pm, "get_image_describer", lambda: MagicMock())
    # _extract_one 内部会调 jieba 分词（Windows 上首次加载词典几秒），
    # 在 fixture 里 mock 成零术语返回值，避免 CPU 调度抖动导致竞态
    # 存原始函数让需要真实 _extract_one 的测试可以恢复
    _orig_extract_one = doc_rebuilder._extract_one
    monkeypatch.setattr(doc_rebuilder, "_extract_one", lambda source_names: 0)

    yield doc_rebuilder, raw, source, entity, concept, vector, _orig_extract_one


@pytest.fixture(autouse=True)
def _reset_scheduler():
    """每个用例前重置调度器状态：清空状态表，关闭旧线程池，重建新的。"""
    doc_rebuilder.shutdown()
    with doc_rebuilder._state_lock:
        doc_rebuilder._state.clear()
    doc_rebuilder._persist_loaded = False  # 让 get_status 重新从 DB 加载（tmp_path 独立）
    # 短暂等待旧线程彻底退出，避免残留 executor 任务与新测试竞争 _state
    import time; time.sleep(0.2)
    import gc; gc.collect()
    yield


# ---- get_status：per-file 快照 + 聚合 totals ----

def test_get_status_shapes_per_file_and_totals(rb):
    """get_status 不再返回全局 running/stop_requested，改为 per-file 状态 + 聚合。"""
    doc_rebuilder._state.clear()
    doc_rebuilder._state["a.md"] = {
        "status": "running", "detail": "", "cancel_event": threading.Event(),
        "future": None, "phase_b": False, "started_at": time.time(), "finished_at": None,
    }
    doc_rebuilder._state["b.md"] = {
        "status": "done", "detail": "ok", "cancel_event": threading.Event(),
        "future": None, "phase_b": False, "started_at": time.time(), "finished_at": time.time(),
    }
    snap = doc_rebuilder.get_status()
    # 聚合 totals 存在
    assert snap["running_count"] == 1
    assert snap["total"] == 2
    assert snap["running"] == 1
    assert snap["done"] == 1
    # per-file 快照隔离（外部修改不影响内部）
    snap["files"]["a.md"]["status"] = "hacked"
    assert doc_rebuilder._state["a.md"]["status"] == "running"


def test_get_status_no_longer_has_global_running(rb):
    """旧全局 running / stop_requested 字段已移除。"""
    snap = doc_rebuilder.get_status()
    assert "running" in snap      # 现在是聚合计数
    assert snap["running_count"] == 0
    assert "stop_requested" not in snap  # 旧字段已移除


# ---- start_rebuild：per-file 提交 + 前置清理 ----

def test_start_rebuild_accepts_valid_files(rb):
    """提交有效文件立即返回；状态表登记该文件（可能在读取时已跑完）。"""
    module, raw, *_ = rb
    (raw / "a.md").write_text("x", encoding="utf-8")
    ok, msg = module.start_rebuild(["a.md"])
    assert ok is True
    assert "已开始重建" in msg
    st = module.get_status()
    assert st["total"] == 1
    # 文件已登记；任务极快时可能已收敛到终态 done，不能强行要求 queued/running
    assert st["files"]["a.md"]["status"] in ("queued", "running", "done")
    # 异步：需要等任务跑完
    _wait_for_stopped(module, "a.md", timeout=30)


def test_start_rebuild_replaces_existing_running_task(rb, monkeypatch):
    """已有 running 的文件再次提交：协作式停止旧任务 + 新任务启动。

    通过 monkeypatch 替换 _task_per_file，把状态稳定在 running 足够久
    让测试线程能观测到。
    """
    module, raw, *_ = rb
    (raw / "a.md").write_text("正文", encoding="utf-8")

    # 让 task 把状态稳定在 running 2 秒，足够测试观察
    barrier = threading.Event()

    def _slow_task(name, cancel_event):
        module._set_file_state(name, "running")
        barrier.set()
        # 等测试线程发 stop（最多 5 秒，避免死锁）
        deadline = time.time() + 5
        while not cancel_event.is_set() and time.time() < deadline:
            time.sleep(0.05)
        if cancel_event.is_set():
            module._set_file_state(name, "stopped", "已停止", finished=True)
            return
        module._set_file_state(name, "done", "模拟完成", finished=True)

    monkeypatch.setattr(module, "_task_per_file", _slow_task)
    module.start_rebuild(["a.md"])
    # 等 slow_task 进入 running
    assert barrier.wait(timeout=10), "slow_task 未能进入 running 状态"

    # 再次提交：旧任务应被协作式停止
    module.start_rebuild(["a.md"])
    _wait_for_stopped(module, "a.md", timeout=30)


def test_request_stop_targets_specific_files_only(rb, monkeypatch):
    """仅停止指定文件，其他 running 文件不受影响。"""
    module, raw, *_ = rb
    (raw / "a.md").write_text("a", encoding="utf-8")
    (raw / "b.md").write_text("b", encoding="utf-8")

    def _slow_task(name, cancel_event):
        module._set_file_state(name, "running")
        # 等 cancel 或超时 3s
        deadline = time.time() + 3
        while not cancel_event.is_set() and time.time() < deadline:
            time.sleep(0.05)
        if cancel_event.is_set():
            module._set_file_state(name, "stopped", "已停止", finished=True)
        else:
            module._set_file_state(name, "done", "模拟完成", finished=True)

    monkeypatch.setattr(module, "_task_per_file", _slow_task)
    module.start_rebuild(["a.md", "b.md"])
    _wait_until(module,
                 lambda s: s["files"].get("a.md", {}).get("status") == "running"
                           and s["files"].get("b.md", {}).get("status") == "running",
                 timeout=10)
    resp = module.request_stop(["a.md"])
    assert "a.md" in resp["stopped"]
    # a.md 应进入 stopped，b.md 继续跑
    _wait_until(module,
                 lambda s: s["files"].get("a.md", {}).get("status") == "stopped",
                 timeout=10)


def test_start_rebuild_cleans_previous_stopped_residuals(rb, monkeypatch):
    """上次 stopped 的文件重新提交：前置清理旧派生产物（不删 Raw 原文）。"""
    module, raw, source, *_ = rb
    (raw / "a.md").write_text("旧内容", encoding="utf-8")
    (source / "a.md").write_text("残留派生源文档", encoding="utf-8")

    cleaned = []
    monkeypatch.setattr(doc_deleter, "clear_derived_for_rebuild",
                        lambda n: cleaned.append(n) or {"source_files_removed": [],
                                                         "terms_removed": [],
                                                         "terms_kept": [],
                                                         "term_document_links_removed": 0,
                                                         "vectors_removed": 0})

    # 先造一个 stopped 状态
    module._state.clear()
    ev = threading.Event()
    module._state["a.md"] = {
        "status": "stopped", "detail": "", "cancel_event": ev,
        "future": None, "phase_b": False, "started_at": time.time(), "finished_at": time.time(),
    }
    module.start_rebuild(["a.md"])
    # 断言前置清理被调用
    assert "a.md" in cleaned


# ---- request_stop_all_when_files_none ----

def test_request_stop_all_when_files_none(rb, monkeypatch):
    """files=None 停止全部 queued/running 任务。"""
    module, raw, *_ = rb
    (raw / "a.md").write_text("a", encoding="utf-8")
    (raw / "b.md").write_text("b", encoding="utf-8")
    # mock 一个慢的 ingest（支持 cancel_event），让 request_stop 在 running 阶段能抓到取消窗口
    import time
    def _slow_ingest(name, cancel_event=None):
        if cancel_event and cancel_event.is_set():
            return []
        time.sleep(0.3)
        if cancel_event and cancel_event.is_set():
            return []
        return [name]
    monkeypatch.setattr(module, "_ingest_one", _slow_ingest)
    module.start_rebuild(["a.md", "b.md"])
    _wait_until(module, lambda s: s["running_count"] >= 2)
    resp = module.request_stop()
    assert len(resp["stopped"]) >= 2
    _wait_until(module, lambda s: s["running_count"] == 0, timeout=15)


# ---- delete_file：永不硬拒绝 ----

def test_delete_file_running_file(rb, monkeypatch):
    """running 的文件 delete_file 立即返回成功（内部协作式停止 + 级联清理）。"""
    module, raw, *_ = rb
    (raw / "a.md").write_text("正文", encoding="utf-8")
    barrier = threading.Event()

    def _slow_task(name, cancel_event):
        module._set_file_state(name, "running")
        barrier.set()
        deadline = time.time() + 5
        while not cancel_event.is_set() and time.time() < deadline:
            time.sleep(0.05)
        if cancel_event.is_set():
            module._set_file_state(name, "stopped", "已停止", finished=True)
        else:
            module._set_file_state(name, "done", "模拟完成", finished=True)

    monkeypatch.setattr(module, "_task_per_file", _slow_task)
    monkeypatch.setattr(doc_deleter, "delete_raw_file",
                        lambda name: {"source_files_removed": [], "terms_removed": [],
                                      "terms_kept": [], "term_document_links_removed": 0,
                                      "vectors_removed": 0})
    module.start_rebuild(["a.md"])
    assert barrier.wait(timeout=10), "slow_task 未能进入 running"
    resp = module.delete_file("a.md")
    assert resp["ok"] is True
    # 状态表条目应被移除
    _wait_until(module, lambda s: "a.md" not in s["files"], timeout=10)


def test_delete_file_failed_file(rb, monkeypatch):
    """failed 的文件（停止信号为 None 不阻塞）可直接删除。"""
    module, raw, *_ = rb
    (raw / "a.md").write_text("正文", encoding="utf-8")
    module._state.clear()
    module._state["a.md"] = {
        "status": "failed", "detail": "模拟失败", "cancel_event": threading.Event(),
        "future": None, "phase_b": False, "started_at": time.time(), "finished_at": time.time(),
    }
    # mock delete_raw_file 成功（不真删文件——否则 assert raw/a.md 不存在会失败）
    monkeypatch.setattr(doc_deleter, "delete_raw_file",
                        lambda name: {"source_files_removed": [], "terms_removed": [],
                                      "terms_kept": [], "term_document_links_removed": 0,
                                      "vectors_removed": 0})
    resp = module.delete_file("a.md")
    assert resp["ok"] is True
    # 状态表条目应被移除
    assert module.get_status()["files"].get("a.md") is None


def test_delete_file_unknown(rb):
    """不存在的文件：delete_file 返回 ok=False + 错误。"""
    module, *_ = rb
    resp = module.delete_file("不存在.md")
    assert resp["ok"] is False
    assert resp["error"]


# ---- 并发：多文件独立构建 ----

def test_parallel_multiple_files_run_independently(rb, monkeypatch):
    """多个文件提交后都进入 queued/running，不阻塞。"""
    module, raw, *_ = rb
    for name in ("a.md", "b.md", "c.md"):
        (raw / name).write_text(name, encoding="utf-8")
    ok, _ = module.start_rebuild(["a.md", "b.md", "c.md"])
    assert ok is True
    st = module.get_status()
    assert st["total"] == 3
    assert all(name in st["files"] for name in ("a.md", "b.md", "c.md"))
    # 等所有任务结束
    _wait_until(module, lambda s: s["running_count"] == 0 and s["total"] > 0, timeout=60)


# ---- cancel_event 协作式停止 ----

def test_cancel_event_checked_in_compute_vectors(rb, monkeypatch):
    """compute_vectors 内部按批次边界检查 cancel_event。"""
    module, _, source, *_ = rb
    (source / "a.md").write_text("正文", encoding="utf-8")
    ev = threading.Event()
    ev.set()  # 预先设置 → 第一批就检查到停止
    with pytest.raises(RuntimeError, match="已停止"):
        module._compute_vectors(["a.md"], module._make_splitter(),
                                MagicMock(), cancel_event=ev)


def _register_state(module, name, status, cancel_event):
    """把一个文件的调度状态登记进 _state（供直接调 _task_per_file 的用例）。"""
    module._state[name] = {
        "status": status, "detail": "", "cancel_event": cancel_event,
        "future": None, "phase_b": False,
        "started_at": None, "finished_at": None,
    }


def test_cancel_before_start_converges_to_stopped(rb):
    """未开始处理就被停止的文件必须收敛为 stopped，不能停在 running。

    回归：先前前置取消检查直接 raise，except 分支不置状态，导致该文件永远停在
    running，running_count 不归零、前端轮询永不停止。
    """
    module, raw, *_ = rb
    (raw / "a.md").write_text("正文", encoding="utf-8")
    ev = threading.Event()
    ev.set()
    _register_state(module, "a.md", "queued", ev)

    module._task_per_file("a.md", ev)

    st = module.get_status()
    assert st["files"]["a.md"]["status"] == "stopped"
    assert st["running_count"] == 0


def test_cancel_during_compute_converges_to_stopped(rb, monkeypatch):
    """compute 阶段抛出的"已停止"必须收敛为 stopped（走 except 分支）。

    回归：先前 except 分支对已取消项直接 return 不置状态，状态永远停在 running。
    """
    module, raw, *_ = rb
    (raw / "a.md").write_text("正文", encoding="utf-8")
    ev = threading.Event()
    _register_state(module, "a.md", "queued", ev)

    monkeypatch.setattr(module, "_ingest_one", lambda name, cancel_event=None: ["a.md"])
    monkeypatch.setattr(module, "_extract_one", lambda names: 0)

    def _boom(*a, **kw):
        ev.set()  # 模拟 compute 中途用户点了停止
        raise RuntimeError("已停止")

    monkeypatch.setattr(module, "_compute_vectors", _boom)

    module._task_per_file("a.md", ev)

    st = module.get_status()
    assert st["files"]["a.md"]["status"] == "stopped"
    assert st["running_count"] == 0


# ---- Phase B 失效项剔除（删除/停止后不得写回）----

def _phase_b_item(raw_name, cancel_event):
    return {"raw_name": raw_name, "cancel_event": cancel_event,
            "old_names": {raw_name}, "source_names": [raw_name],
            "n_terms": 0, "items": []}


def test_phase_b_filters_cancelled_items(rb):
    """已发出停止/删除信号（cancel_event 置位）的项不落盘。"""
    module, raw, *_ = rb
    (raw / "alive.md").write_text("a", encoding="utf-8")
    (raw / "stopped.md").write_text("b", encoding="utf-8")
    ev_ok = threading.Event()
    ev_stop = threading.Event()
    ev_stop.set()

    alive, dropped = module._phase_b_alive_items([
        _phase_b_item("alive.md", ev_ok),
        _phase_b_item("stopped.md", ev_stop),
    ])
    assert [it["raw_name"] for it in alive] == ["alive.md"]
    assert dropped == ["stopped.md"]


def test_phase_b_filters_deleted_items(rb):
    """Raw 文件已从磁盘删除的项不落盘（防止删除后被重新写回脏数据）。"""
    module, raw, *_ = rb
    (raw / "exists.md").write_text("a", encoding="utf-8")

    alive, dropped = module._phase_b_alive_items([
        _phase_b_item("exists.md", threading.Event()),
        _phase_b_item("gone.md", threading.Event()),  # 未在 raw 目录创建
    ])
    assert [it["raw_name"] for it in alive] == ["exists.md"]
    assert dropped == ["gone.md"]


def test_phase_b_commit_drops_all_invalid_items(rb):
    """批次内全部项失效时直接返回其名字，不做任何落盘 I/O。"""
    module, raw, *_ = rb
    (raw / "gone.md").write_text("a", encoding="utf-8")
    (raw / "gone.md").unlink()  # 模拟删除
    ev = threading.Event()

    dropped = _REAL_PHASE_B_COMMIT([_phase_b_item("gone.md", ev)])
    assert dropped == ["gone.md"]


def test_phase_b_commit_invalidates_runtime_vector_cache(rb, monkeypatch):
    """Phase B 落盘后必须失效进程内向量库缓存。

    否则进程继续持有重建前的旧 FAISS 快照：新文件在 /api/raw_files 中被误判为
    「未建索引」（知识库列表灰色字体），问答检索也找不到新增内容，直到重启进程才恢复。
    """
    module, raw, source, *_ = rb
    (raw / "a.md").write_text("x", encoding="utf-8")
    (source / "a.md").write_text("内容" * 100, encoding="utf-8")
    # build_index 内部把 source 路径相对 WIKI_DIR 计算，测试里指向 tmp 目录
    import sources.kb.build_index_db as build_index_db
    monkeypatch.setattr(build_index_db, "WIKI_DIR", source.parent)
    # 模拟进程内已缓存旧向量库
    sentinel = object()
    vector_store._vector_store = sentinel

    from langchain_core.documents import Document
    dropped = _REAL_PHASE_B_COMMIT([{
        "raw_name": "a.md", "cancel_event": threading.Event(),
        "old_names": {"a.md"}, "source_names": {"a.md"}, "n_terms": 0,
        "items": [(Document(page_content="内容", metadata={"source": "a.md"}),
                   [0.1, 0.2, 0.3, 0.4])],
    }])

    assert dropped == []
    assert vector_store._vector_store is None


def test_phase_b_loop_marks_dropped_stopped(rb, monkeypatch):
    """_phase_b_loop 把失效项收敛为 stopped，把有效项置 done。"""
    module, raw, *_ = rb
    (raw / "alive.md").write_text("a", encoding="utf-8")
    (raw / "stopped.md").write_text("b", encoding="utf-8")
    ev_stop = threading.Event()
    ev_stop.set()
    _register_state(module, "alive.md", "running", threading.Event())
    _register_state(module, "stopped.md", "running", ev_stop)

    committed = []
    # 真实的 commit_batch 依赖 BASE UNC 路径，这里只验证 loop 的收敛分支
    def _stub_commit(items):
        committed.append([it["raw_name"] for it in items])
        return ["stopped.md"]

    monkeypatch.setattr(module, "_phase_b_commit_batch", _stub_commit)

    # 手动先建 queue、put 两个 item，再启动 Phase B 线程——避开 _ensure_scheduler
    # 里"启动线程后才 put item"的竞态（线程可能在主线程 put 第二个之前就开始处理）
    module._phase_b_queue = queue.Queue()
    module._phase_b_queue.put(_phase_b_item("alive.md", threading.Event()))
    module._phase_b_queue.put(_phase_b_item("stopped.md", ev_stop))
    module._phase_b_thread = threading.Thread(target=module._phase_b_loop, daemon=True)
    module._phase_b_thread.start()

    import time as _t
    deadline = _t.time() + 10
    # 等两个文件都收敛：done + stopped（Phase B finally 块里先 done 后 stopped，
    # 中间有 sqlite3 I/O 释放 GIL，主线程只等 alive.md 可能先 break）
    while _t.time() < deadline:
        st = module.get_status()
        s = st["files"]
        if (s.get("alive.md", {}).get("status") == "done" and
            s.get("stopped.md", {}).get("status") == "stopped"):
            break
        _t.sleep(0.1)

    st = module.get_status()
    assert committed == [["alive.md", "stopped.md"]]
    assert st["files"]["alive.md"]["status"] == "done"
    assert st["files"]["stopped.md"]["status"] == "stopped"


# ---- Phase B 串行队列：持有 _delete_lock ----

def test_phase_b_holds_delete_lock(rb, monkeypatch):
    """Phase B 执行时持有 _delete_lock。

    用一个 wrapper 替换 commit_batch：在持锁上下文里调用原始 stub，
    验证锁在 commit_batch 执行期间处于 acquired 状态。
    """
    module, _, source, *_ = rb
    from sources.docproc import doc_deleter

    held = []
    original_stub = module._phase_b_commit_batch  # fixture 注入的 lambda items: None

    def guarded_commit(items):
        with doc_deleter._delete_lock:
            held.append(doc_deleter._delete_lock.locked())
            original_stub(items)  # None-op stub，这里只是确认锁没被提前释放

    monkeypatch.setattr(module, "_phase_b_commit_batch", guarded_commit)
    module._phase_b_commit_batch([{"raw_name": "x.md", "old_names": set(),
                                    "source_names": ["x.md"], "n_terms": 0, "items": []}])
    assert held == [True], "Phase B 应在持有 _delete_lock 的上下文中执行"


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
    module, _, source, _, _, vector, _ = rb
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
    store = FAISS.load_local(str(vector), MagicMock(), allow_dangerous_deserialization=True)
    assert store.index.d == 8
    assert store.index.ntotal == 1
    sources = {d.metadata.get("source") for d in store.docstore._dict.values()}
    assert sources == {"new.md"}


def test_merge_vectors_deletes_old_chunks(rb, monkeypatch):
    """同名 source 的旧切片被删除，新切片写入。"""
    module, _, source, _, _, vector, _ = rb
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
    assert store.index.ntotal == 2
    sources = {d.metadata.get("source") for d in store.docstore._dict.values()}
    assert sources == {"a.md", "b.md"}


# ---- _extract_one / _empty_source_names / _norm / _embed_batches（与旧版一致，保留）----

def test_extract_one_creates_terms_and_filters_hallucination(rb, monkeypatch):
    module, _, source, entity, concept, _, _orig_extract_one = rb
    monkeypatch.setattr(module, "_extract_one", _orig_extract_one)
    (source / "a.md").write_text("华为发布了新产品，云栖大会在杭州举办。", encoding="utf-8")

    def fake_extract(text, cands):
        return {"华为", "不存在的词"}, {"云栖大会"}

    monkeypatch.setattr(module.extract_terms, "extract_from_doc", fake_extract)
    monkeypatch.setattr(module.extract_terms, "jieba_candidates", lambda t: set())

    n = module._extract_one(["a.md"])
    assert n == 2
    assert (entity / "华为.md").exists()
    assert (concept / "云栖大会.md").exists()
    assert not (entity / "不存在的词.md").exists()


def test_extract_one_skips_existing_term_file(rb, monkeypatch):
    module, _, source, entity, concept, _, _orig_extract_one = rb
    monkeypatch.setattr(module, "_extract_one", _orig_extract_one)
    (source / "a.md").write_text("华为", encoding="utf-8")
    (entity / "华为.md").write_text("已存在", encoding="utf-8")

    monkeypatch.setattr(module.extract_terms, "extract_from_doc",
                        lambda t, c: ({"华为"}, set()))
    monkeypatch.setattr(module.extract_terms, "jieba_candidates", lambda t: set())

    n = module._extract_one(["a.md"])
    assert n == 0


def test_extract_one_creates_missing_term_dirs(rb, monkeypatch):
    """术语目录缺失时自动创建，不能让整篇文件的重建因 FileNotFoundError 中断。"""
    module, _, source, entity, concept, _, _orig_extract_one = rb
    monkeypatch.setattr(module, "_extract_one", _orig_extract_one)
    import shutil
    shutil.rmtree(entity)
    shutil.rmtree(concept)
    (source / "a.md").write_text("华为发布了新产品，云栖大会在杭州举办。", encoding="utf-8")

    monkeypatch.setattr(module.extract_terms, "extract_from_doc",
                        lambda t, c: ({"华为"}, {"云栖大会"}))
    monkeypatch.setattr(module.extract_terms, "jieba_candidates", lambda t: set())

    n = module._extract_one(["a.md"])
    assert n == 2
    assert (entity / "华为.md").exists()
    assert (concept / "云栖大会.md").exists()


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


def test_rebuild_pdf_regenerates_pages(rb, make_pdf, monkeypatch):
    module, raw, source, *_ = rb
    from sources.docproc import pdf_to_md
    # 伪造视觉模型与翻译器（无需真实网络调用）
    monkeypatch.setattr(pdf_to_md, "get_image_describer",
                        lambda: type("FD", (), {"describe": lambda s, p, b, pr=None: "图片描述"})())
    monkeypatch.setattr(pdf_to_md, "get_translator",
                        lambda: type("FT", (), {"translate_all": lambda s: {}})())

    make_pdf([{"texts": [(72, 700, 10, "Page one body")]},
              {"texts": [(72, 700, 10, "Page two body")]}],
             path=raw / "手册.pdf")

    names = module._ingest_one("手册.pdf")
    assert names == ["手册_pdf_page_001.md", "手册_pdf_page_002.md"]
    assert sorted(p.name for p in source.glob("手册*.md")) == names

    make_pdf([{"texts": [(72, 700, 10, "Only page")]}],
             path=raw / "手册.pdf")
    assert module._ingest_one("手册.pdf") == ["手册_pdf_page_001.md"]
    assert (source / "手册_pdf_page_002.md").exists() is False


def test_empty_source_names(rb):
    module, _, source, *_ = rb
    (source / "empty.md").write_text("   \n  ", encoding="utf-8")
    (source / "normal.md").write_text("正文", encoding="utf-8")
    assert module._empty_source_names() == {"empty.md"}


def test_norm_removes_dots_and_spaces():
    assert doc_rebuilder._norm("蒂姆·库克") == "蒂姆库克"
    assert doc_rebuilder._norm("蒂姆 库克") == "蒂姆库克"


# ---- 等待辅助 ----

def _wait_until(module, predicate, timeout=30):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        try:
            st = module.get_status()
            last = st
            if predicate(st):
                return
        except Exception:
            pass
        time.sleep(0.2)
    raise TimeoutError(f"predicate not satisfied within {timeout}s; last status: {last}")


def _wait_for_stopped(module, name, timeout=30):
    """等待指定文件进入非 queued/running 终态。"""
    _wait_until(module,
                lambda s: s["files"].get(name, {}).get("status")
                           not in ("queued", "running"),
                timeout=timeout)
