#!/usr/bin/env python
"""doc_rebuilder.py — per-file 增量重建调度器

按文件独立调度，每个 Raw 文件拥有自己的状态机与停止信号：
  queued → running → done / failed / stopped

所有任务共享一个 ThreadPoolExecutor，并发度 `rebuild_max_workers`。
Phase B（FAISS 增量 + SQLite + 术语重链）由串行队列线程统一持有
`doc_deleter._delete_lock` 执行，多个 Phase B 项在同一锁持有窗口内
批量落盘——避免 per-file FAISS load/save I/O 放大。

停止语义：协作式取消（无法强制 kill 线程）。每个长步骤边界点检查 per-file
cancel_event，收到即立即返回。停止延迟上限 = 当前步骤耗时（PDF 解析最慢可能
10-20s）。调用方需知晓此延迟，UI 如实呈现"停止请求已发出"。

删除语义（永不硬拒绝）：若目标文件有 running/queued 任务，后端内部先
协作式停止并 wait 到终态，再执行 doc_deleter.delete_raw_file 级联清理。
对调用方透明。

接口：
  start_rebuild(files)        — 提交 per-file 任务，立即返回
  request_stop(files=None)    — files=None 停止全部 running/queued；否则仅停止指定文件
  delete_file(name)           — 停止 + wait + 级联清理
  get_status()                — 返回 per-file 状态字典（聚合出 totals）
"""

import pickle
import queue
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
from pathlib import Path

from sources.core import app_core
from sources.core import app_config
from sources.docproc import doc_deleter
from sources.docproc import md_parser
from sources.docproc import pdf_to_md
from sources.docproc import word_to_md
from sources.kb import extract_terms
from sources.kb import link_terms
from sources.kb import build_index_db
from langchain_text_splitters import RecursiveCharacterTextSplitter
from sources.core.vector_store import get_embeddings, faiss_load_local, faiss_save_local
from langchain_community.vectorstores import FAISS
from langchain_core.documents import Document
from sources.core.paths import BASE

RAW_DIR = BASE / "Workspace" / "Raw"
WIKI_DIR = BASE / "Workspace" / "Wiki"
SOURCE_DIR = WIKI_DIR / "source"
ENTITY_DIR = WIKI_DIR / "entity"
CONCEPT_DIR = WIKI_DIR / "concept"
VECTOR_DB_DIR = WIKI_DIR / "vector_db"

EMBED_BATCH_SIZE = 10
EMBED_MAX_RETRY = 3


def _max_workers() -> int:
    return app_config.get("rebuild_max_workers")


# -------------- 模块级共享资源（调度器）--------------

_state_lock = threading.Lock()    # 保护 _state 的读写
_exec_lock = threading.Lock()     # 保护 _executor / _phase_b_queue / _phase_b_thread 的创建

# per-file 状态表：name -> {"status", "detail", "cancel_event", "future", "phase_b", ...}
_state = {}
# ThreadPoolExecutor（惰性创建，模块级单例，所有 per-file 任务共享）
_executor = None
# Phase B 串行队列（_phase_b_thread 单消费者，持有 _delete_lock）
_phase_b_queue = None
_phase_b_thread = None


# -------------- 状态查询 --------------

def get_status():
    """返回状态快照：per-file 字典 + 聚合 totals。"""
    with _state_lock:
        files = {}
        for name, v in _state.items():
            files[name] = {
                "status": v["status"],
                "detail": v["detail"],
                "started_at": v.get("started_at"),
                "finished_at": v.get("finished_at"),
            }
        totals = {"queued": 0, "running": 0, "done": 0, "failed": 0, "stopped": 0}
        for v in _state.values():
            s = v["status"]
            if s in totals:
                totals[s] += 1
        running_count = totals["queued"] + totals["running"]
        return {
            "running_count": running_count,
            "total": len(_state),
            "files": files,
            **totals,
        }


# -------------- 调度器初始化 --------------

def _ensure_scheduler():
    """惰性创建共享线程池、Phase B 队列与串行线程（幂等）。"""
    global _executor, _phase_b_queue, _phase_b_thread
    with _exec_lock:
        if _executor is not None:
            return
        _executor = ThreadPoolExecutor(max_workers=max(1, _max_workers()))
        _phase_b_queue = queue.Queue()
        _phase_b_thread = threading.Thread(target=_phase_b_loop, daemon=True)
        _phase_b_thread.start()


# -------------- API 入口 --------------

def start_rebuild(files):
    """提交 per-file 任务。返回 (ok, message)。不存在/非法文件跳过。

    若某文件已有 queued/running 的任务，先发 cancel 信号让它退出，再等
    Future 结束后提交新任务（避免同一文件两份任务交错写盘）。等待时间上限
    30s（协作式取消的最坏情况）。
    """
    if not files:
        return False, "没有指定要重建的文件"
    _ensure_scheduler()

    valid, invalid = [], []
    for name in files:
        if not isinstance(name, str) or not name:
            continue
        try:
            doc_deleter._validate_raw_name(name)
        except ValueError:
            invalid.append(name)
            continue
        if (RAW_DIR / name).is_file():
            valid.append(name)
        else:
            invalid.append(name)
    if not valid:
        return False, "没有有效的待重建文件" + (f"（无效: {', '.join(invalid)}）" if invalid else "")

    submitted = 0
    for name in valid:
        existing = _state.get(name)
        if existing and existing["status"] in ("queued", "running"):
            # 协作式等待旧任务退出，再提交新任务
            existing["cancel_event"].set()
            fut = existing.get("future")
            if fut:
                try:
                    fut.result(timeout=30)
                except Exception:
                    pass  # 超时或已完成都放行
            # 前置清理：仅删旧派生产物，保留 Raw 原文供重新解析
            try:
                doc_deleter.clear_derived_for_rebuild(name)
            except Exception:
                pass
        elif existing and existing["status"] in ("stopped", "failed"):
            # 上次运行残留：仅删旧派生产物，保留 Raw 原文供重新解析
            try:
                doc_deleter.clear_derived_for_rebuild(name)
            except Exception:
                pass

        cancel_event = threading.Event()
        # 先登记状态，再提交任务——避免 executor 线程先跑起来时状态表还没条目
        with _state_lock:
            _state[name] = {
                "status": "queued",
                "detail": "",
                "cancel_event": cancel_event,
                "future": None,  # 下面 submit 后补写
                "phase_b": False,  # 是否已提交 Phase B 队列（停止后丢弃未提交）
                "started_at": None,
                "finished_at": None,
            }
        future = _executor.submit(_task_per_file, name, cancel_event)
        with _state_lock:
            v = _state.get(name)
            if v is not None:
                v["future"] = future
        submitted += 1

    msg = f"已开始重建 {submitted} 个文件"
    if invalid:
        msg += f"（忽略无效文件 {len(invalid)} 个）"
    return True, msg


def request_stop(files=None):
    """给目标任务发协作式停止信号。

    files=None 或空列表 → 给全部 queued/running 任务发停止信号（等价于全局停止）。
    files=[...] → 仅给列表中的任务发停止信号。
    返回 {"stopped": [...], "not_found": [...]}
    """
    stopped, not_found = [], []
    if not files:
        with _state_lock:
            for name, v in _state.items():
                if v["status"] in ("queued", "running"):
                    v["cancel_event"].set()
                    stopped.append(name)
    else:
        with _state_lock:
            for name in files:
                v = _state.get(name)
                if v and v["status"] in ("queued", "running"):
                    v["cancel_event"].set()
                    stopped.append(name)
                else:
                    not_found.append(name)
    return {"stopped": stopped, "not_found": not_found}


def delete_file(name):
    """停止 + wait + 级联清理。永不硬拒绝。

    返回 {"ok": bool, "stats": dict | None, "error": str | None}。
    """
    existing = _state.get(name)
    fut = existing.get("future") if existing else None
    if existing and existing["status"] in ("queued", "running"):
        existing["cancel_event"].set()
        if fut:
            try:
                fut.result(timeout=30)
            except Exception:
                pass  # 超时继续（协作式取消的最坏情况）

    try:
        stats = doc_deleter.delete_raw_file(name)
        # 从状态表移除（若存在）
        with _state_lock:
            _state.pop(name, None)
        return {"ok": True, "stats": stats, "error": None}
    except (FileNotFoundError, ValueError) as e:
        return {"ok": False, "stats": None, "error": str(e)}
    except Exception as e:
        return {"ok": False, "stats": None, "error": f"{type(e).__name__}: {e}"}


# -------------- 状态设置辅助 --------------

def _set_file_state(name, status, detail="", phase_b=False, finished=False):
    with _state_lock:
        v = _state.get(name)
        if v is None:
            return
        v["status"] = status
        v["detail"] = detail
        v["phase_b"] = phase_b
        if v["started_at"] is None:
            v["started_at"] = time.time()
        if finished:
            v["finished_at"] = time.time()


# -------------- per-file 任务主体 --------------

def _task_per_file(raw_name, cancel_event):
    """一个文件的完整生命周期：Phase A +（若未取消则入队 Phase B）。"""
    _set_file_state(raw_name, "running")
    splitter = _make_splitter()
    embeddings = get_embeddings()
    try:
        # ---- 阶段 A：ingest → extract → compute_vectors ----
        if cancel_event.is_set():
            raise RuntimeError("已停止")

        old_names = {p.name for p in doc_deleter._derive_source_files(raw_name, SOURCE_DIR)}

        # 步骤 1：ingest
        source_names = _ingest_one(raw_name)
        if not source_names:
            raise RuntimeError("解析后没有产生源文档")

        if cancel_event.is_set():
            # 停止发生在 ingest 之后、extract 之前——留了半成品派生源文档
            # 置 stopped，删除操作会级联清理
            _set_file_state(raw_name, "stopped", "已停止（ingest 已完成，其余未执行）", finished=True)
            return

        # 步骤 2：extract
        n_terms = _extract_one(source_names)

        if cancel_event.is_set():
            _set_file_state(raw_name, "stopped", "已停止（ingest + extract 已完成）", finished=True)
            return

        # 步骤 3：compute_vectors（内部会检查 cancel_event）
        items = _compute_vectors(source_names, splitter, embeddings, cancel_event)

        if cancel_event.is_set():
            _set_file_state(raw_name, "stopped", "已停止（ingest + extract + compute 已完成）", finished=True)
            return

        # ---- 阶段 B：提交串行队列（持有 _delete_lock 批量落盘）----
        _phase_b_queue.put({
            "raw_name": raw_name,
            "old_names": old_names | set(source_names),
            "source_names": source_names,
            "n_terms": n_terms,
            "items": items,
        })
        _set_file_state(raw_name, "running", "Phase B 排队中…", phase_b=True)

    except Exception as e:
        if cancel_event.is_set() and "已停止" in str(e):
            return  # 已在上面处理
        print(f"[重建] {raw_name} 失败：{type(e).__name__}: {e}", flush=True)
        _set_file_state(raw_name, "failed", f"{type(e).__name__}: {e}", finished=True)


# -------------- Phase B 串行队列 --------------

def _phase_b_loop():
    """单消费者线程：批量落盘 FAISS / SQLite / 术语重链。

    队列项可能跨文件：线程持有一次 _delete_lock，批量 drain 所有可用项，
    避免 per-file FAISS load/save I/O 放大。每拿到一个 queue 项就继续 batch。
    """
    # 等待并处理队列项；None 是 shutdown 哨兵
    while True:
        try:
            first = _phase_b_queue.get(timeout=300)
        except queue.Empty:
            continue
        if first is None:
            return
        batch = [first]
        # 批量 drain 短时间内到达的更多项
        while True:
            try:
                more = _phase_b_queue.get_nowait()
                if more is None:
                    break
                batch.append(more)
            except queue.Empty:
                break
        try:
            _phase_b_commit_batch(batch)
        except Exception as e:
            print(f"[重建] Phase B 批量落盘失败：{type(e).__name__}: {e}", flush=True)
        finally:
            for it in batch:
                raw_name = it["raw_name"]
                _set_file_state(raw_name, "done",
                                f"源文档 {len(it['source_names'])} 个，"
                                f"新增术语 {it['n_terms']} 个，"
                                f"向量 {len(it['items'])} 条",
                                phase_b=False, finished=True)


def _phase_b_commit_batch(items):
    """持有 _delete_lock，对多个文件的 Phase B 结果一次性落盘。

    流程：
      1. 加载 FAISS（若维度变更则废弃旧库）
      2. 对每个 item：按 old_names 删除旧切片 → 按 new_items 写入新切片
      3. 落盘 FAISS + 更新 doc_map.pkl
      4. 重建 SQLite 索引（按"向量库覆盖 + 无正文"收敛）
      5. 术语重链 + 清理死链（全局一次性）
    """
    if not items:
        return
    with doc_deleter._delete_lock:
        VECTOR_DB_DIR.mkdir(parents=True, exist_ok=True)
        embeddings = get_embeddings()
        store = None
        any_items = any(it["items"] for it in items)

        if (VECTOR_DB_DIR / "index.faiss").exists():
            store = faiss_load_local(str(VECTOR_DB_DIR), embeddings)
            if store is not None and any_items:
                new_dim = len(items[0]["items"][0][1])
                if store.index.d != new_dim:
                    print(
                        f"[重建] 向量维度变更（{store.index.d} → {new_dim}），"
                        "旧向量库作废，按新模型重建", flush=True)
                    store = None

        all_old_names = set()
        all_new_items = []
        all_source_names = set()
        for item in items:
            old_names = item["old_names"]
            new_items = item["items"]
            all_old_names |= old_names
            all_new_items.extend(new_items)
            all_source_names |= set(item["source_names"])
            if store is not None and old_names:
                doomed = [
                    ds_id for ds_id, doc in store.docstore._dict.items()
                    if doc.metadata.get("source") in old_names
                ]
                if doomed:
                    store.delete(ids=doomed)

        if all_new_items:
            new_store = FAISS.from_embeddings(
                [(d.page_content, v) for d, v in all_new_items],
                embeddings,
                metadatas=[d.metadata for d, _ in all_new_items],
            )
            if store is None:
                store = new_store
            else:
                store.merge_from(new_store)

        if store is None:
            covered = set()
        else:
            doc_map = {
                row_idx: store.docstore.search(ds_id).metadata.get("source", "")
                for row_idx, ds_id in store.index_to_docstore_id.items()
            }
            faiss_save_local(store, str(VECTOR_DB_DIR))
            with open(VECTOR_DB_DIR / "doc_map.pkl", "wb") as f:
                pickle.dump(doc_map, f)
            covered = set(doc_map.values())

        # SQLite 按"向量库覆盖 + 无正文"收敛
        covered |= _empty_source_names()
        build_index_db.build_index(covered_sources=covered)

        # 术语重链 + 清理死链（全局一次性）
        _relink_all()


# -------------- Phase A 各步骤（与原实现一致，不做破坏性改动）--------------

def _ingest_one(raw_name):
    """步骤 1：重新解析 Raw 文件到 source/，返回派生源文档文件名列表。"""
    raw_path = RAW_DIR / raw_name
    suffix = raw_path.suffix.lower()
    if suffix == ".md":
        md_parser.process_one(raw_path)
    elif suffix in word_to_md.SUPPORTED_EXTENSIONS:
        word_to_md.convert_word_to_md(raw_path)
    elif suffix in pdf_to_md.SUPPORTED_EXTENSIONS:
        pdf_to_md.convert_pdf_to_md(raw_path)
    else:
        raise RuntimeError(f"不支持的文件类型: {suffix}")
    return [p.name for p in doc_deleter._derive_source_files(raw_name, SOURCE_DIR)]


_DOT_SPACE_RE = re.compile(r"[·・‧ ]")


def _norm(s):
    return _DOT_SPACE_RE.sub("", s)


def _extract_one(source_names):
    """步骤 2：LLM 提取实体/概念，补充缺失术语文件（只增不删，过滤幻觉词）。"""
    corpus = _norm("".join(
        extract_terms.strip_wiki_markup((SOURCE_DIR / n).read_text(encoding="utf-8"))
        for n in source_names
    ))
    ents, cons = set(), set()
    for name in source_names:
        text = extract_terms.strip_wiki_markup(
            (SOURCE_DIR / name).read_text(encoding="utf-8"))
        cands = extract_terms.jieba_candidates(text)
        e, c = extract_terms.extract_from_doc(text, cands)
        ents.update(e)
        cons.update(c)
    cons -= ents

    created = 0
    for terms, sub in ((ents, "entity"), (cons, "concept")):
        for term in sorted(terms):
            if len(term) > extract_terms.MAX_TERM_LEN:
                continue
            if not _norm(term) or _norm(term) not in corpus:
                continue
            fname = extract_terms.sanitize_filename(term)
            if not fname:
                continue
            with _state_lock:  # 复用作为术语文件锁（轻量）
                if (ENTITY_DIR / f"{fname}.md").exists() or \
                   (CONCEPT_DIR / f"{fname}.md").exists():
                    continue
                f = (ENTITY_DIR if sub == "entity" else CONCEPT_DIR) / f"{fname}.md"
                f.write_text("", encoding="utf-8")
            created += 1
    return created


def _relink_all():
    """步骤 3：全局重链 + 清理死链与游离术语文件。"""
    terms = link_terms.collect_terms()
    if not terms:
        return
    pattern = link_terms.build_pattern(terms)
    files = sorted(SOURCE_DIR.glob("*.md"))
    for f in files:
        text = f.read_text(encoding="utf-8")
        new_text, n = link_terms.link_text(text, pattern, terms)
        if n:
            f.write_text(new_text, encoding="utf-8")
    link_terms.cleanup_dead_links(files)
    link_terms.cleanup_orphans(files)


def _embed_batches(texts, embeddings):
    """分批调用嵌入接口（重试 + 限流提示）。"""
    batches = [texts[i:i + EMBED_BATCH_SIZE] for i in range(0, len(texts), EMBED_BATCH_SIZE)]
    vectors = []
    for batch in batches:
        got, last_err = None, None
        for attempt in range(1, EMBED_MAX_RETRY + 1):
            try:
                got = embeddings.embed_documents(batch)
                if len(got) == len(batch):
                    break
                got = None
            except Exception as e:
                got, last_err = None, e
                if attempt < EMBED_MAX_RETRY:
                    time.sleep(min(2 ** attempt, 8))
        if got is None:
            detail = str(last_err or "返回向量数与文本数不匹配")
            if "429" in detail or "rate" in detail.lower() or "限流" in detail:
                detail = f"嵌入接口限流（429），稍后重新重建该文件即可恢复：{detail[:120]}"
            raise RuntimeError(f"嵌入批次失败：{detail}")
        vectors.extend(got)
    return vectors


def _make_splitter():
    return RecursiveCharacterTextSplitter(
        separators=["\n\n", "\n", "。", "！", "？", ".", "！", " ", ""],
        chunk_size=app_config.get("chunk_size"),
        chunk_overlap=app_config.chunk_overlap(),
        length_function=len,
    )


def _compute_vectors(source_names, splitter, embeddings, cancel_event=None):
    """切片 + 调嵌入 API。cancel_event 存在时在每个批次边界检查停止。"""
    docs = []
    for name in source_names:
        text = (SOURCE_DIR / name).read_text(encoding="utf-8")
        for chunk in splitter.split_text(text):
            if cancel_event and cancel_event.is_set():
                raise RuntimeError("已停止")
            docs.append(Document(page_content=chunk, metadata={"source": name}))
    if not docs:
        return []
    batches_docs = [docs[i:i + EMBED_BATCH_SIZE]
                    for i in range(0, len(docs), EMBED_BATCH_SIZE)]
    vectors = []
    for bd in batches_docs:
        if cancel_event and cancel_event.is_set():
            raise RuntimeError("已停止")
        texts = [d.page_content for d in bd]
        vectors.extend(_embed_batches(texts, embeddings))
    return list(zip(docs, vectors))


def _empty_source_names():
    names = set()
    for p in SOURCE_DIR.glob("*.md"):
        try:
            if not p.read_text(encoding="utf-8").strip():
                names.add(p.name)
        except OSError:
            pass
    return names


# -------------- 兼容层：已废弃但暂保留（API 不变）--------------

def _merge_vectors(old_names, new_items):
    """单文件/小批次的 FAISS 增量（兼容包装）。

    新架构由 Phase B 串行队列一次性批量落盘 FAISS，这个函数仅为
    backward compat + 测试用（维度变更 / 旧切片删除等纯数据层验证）。
    """
    if not new_items:
        return 0, set()
    VECTOR_DB_DIR.mkdir(parents=True, exist_ok=True)
    embeddings = get_embeddings()
    store = None
    if (VECTOR_DB_DIR / "index.faiss").exists():
        store = faiss_load_local(str(VECTOR_DB_DIR), embeddings)
        if store is not None and store.index.d != len(new_items[0][1]):
            print(
                f"[重建] 向量维度变更（{store.index.d} → {len(new_items[0][1])}），"
                "旧向量库作废，按新模型重建", flush=True)
            store = None
    if store is not None and old_names:
        doomed = [
            ds_id for ds_id, doc in store.docstore._dict.items()
            if doc.metadata.get("source") in old_names
        ]
        if doomed:
            store.delete(ids=doomed)
    new_store = FAISS.from_embeddings(
        [(d.page_content, v) for d, v in new_items],
        embeddings,
        metadatas=[d.metadata for d, _ in new_items],
    )
    if store is None:
        store = new_store
    else:
        store.merge_from(new_store)
    faiss_save_local(store, str(VECTOR_DB_DIR))
    doc_map = {
        row_idx: store.docstore.search(ds_id).metadata.get("source", "")
        for row_idx, ds_id in store.index_to_docstore_id.items()
    }
    with open(VECTOR_DB_DIR / "doc_map.pkl", "wb") as f:
        pickle.dump(doc_map, f)
    return len(new_items), set(doc_map.values())


def delete_block_reason(name):
    """已废弃。旧 API / 旧前端可能调用，统一返回 None（永不硬拒绝）。

    真正的停止 + wait + 删除由 delete_file 内部处理，api_files.py 的新路由
    会改用 delete_file；在过渡期间若收到此调用，说明调用方尚未升级，
    为了兼容不抛错，直接放行。
    """
    return None


def request_stop_all():
    """兼容旧签名（无参全局停止）。"""
    return request_stop()


# -------------- 模块级清理（进程退出时）--------------

def shutdown():
    """优雅关闭调度器：停止线程池，清空状态。

    允许在调度器尚未初始化时调用（幂等）。
    """
    global _executor, _phase_b_queue, _phase_b_thread
    if _phase_b_queue is not None:
        try:
            _phase_b_queue.put(None)
        except Exception:
            pass
    if _executor is not None:
        _executor.shutdown(wait=False)
        _executor = None
    _phase_b_queue = None
    _phase_b_thread = None
    with _state_lock:
        _state.clear()


# 兜底：模块卸载时尝试关闭
import atexit
atexit.register(shutdown)
