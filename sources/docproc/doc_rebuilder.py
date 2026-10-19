#!/usr/bin/env python
"""doc_rebuilder.py — 选中 Raw 文件的增量重建引擎（供 Web 侧边栏"重建"调用）

对选中的每个 Raw 文件，依次执行与 pipeline 对应的增量流程：
  1. ingest  — 重新解析（.md 清洗 / .doc/.docx 转分页 md）
  2. extract — 对该文件的派生源文档调用 LLM 提取实体/概念，补充缺失的术语文件
  3. link    — 全局重链 [[...]]（纯本地正则，快），并清理死链/游离术语文件
  4. db      — 全量重建 SQLite 索引（纯本地扫描，快）
  5. vector  — 删除该文件旧向量切片，重新嵌入新切片并合入 FAISS

完整性保证：
  - 全局收尾（重链/SQLite/FAISS 落盘）在所有文件的阶段A完成后一次性执行，
    因此任意停止点上磁盘数据（source/术语/SQLite/FAISS）始终一致，
    不会产生"处理到一半"的脏数据。
  - 停止语义：设置停止标志后不再提交新文件，已在处理的文件继续跑完，
    未开始的文件标记为 skipped，随后仍执行一次全局收尾保证已完成部分入库。

线程模型：start_rebuild() 启动一个后台 daemon 线程；内部用线程池并行处理文件
（阶段A：ingest/LLM提取/嵌入计算），全部完成后串行执行全局收尾
（阶段B：重链/索引库/FAISS 合并落盘）。
前端通过 get_status() 轮询进度，request_stop() 请求停止。

并行安全性：
  - 阶段A各文件输出互不重叠（源文档按 raw 文件名派生，唯一）；
    术语文件创建由 _term_file_lock 保护"检查+创建"临界区；
    call_llm / DashScopeEmbeddings 均为无状态 HTTP 调用，线程安全；
    word_to_md 的缓存类自带锁。
  - 阶段B（SQLite / FAISS / 全局重链）只在所有阶段A完成后单线程执行一次，
    天然无写竞争；期间持有 doc_deleter._delete_lock。
  - 重建进行中只放行"已处理结束"的文件删除（delete_block_reason）：
    failed（解析失败，本任务不再触碰）与 skipped（停止后未提交）可立即删除，
    pending / running（尚未处理完）与 done（向量仍在内存、阶段B才落盘）
    一律禁止，避免删除与重建交错产生脏数据。
"""

import pickle
import re
import sys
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

# 切片/嵌入参数：切片大小与 overlap 由配置文件（设置页）决定，运行时实时读取，
# 因此新文档或重建文档始终使用最新配置；已存在的向量切片不会被自动重切。
EMBED_BATCH_SIZE = 10
EMBED_MAX_RETRY = 3
# 并行处理文件数（LLM/嵌入 API 并发，不宜过高）：由配置文件（设置页）决定，
# 每次重建启动时实时读取，运行中修改不影响本次任务
def _max_workers() -> int:
    return app_config.get("rebuild_max_workers")

# ---------- 任务状态 ----------

_task_lock = threading.Lock()       # 保证同一时刻只有一个重建任务
_state_lock = threading.Lock()      # 保护 _state 的读写
_term_file_lock = threading.Lock()  # 保护术语文件"检查存在+创建"临界区
_state = {
    "running": False,
    "stop_requested": False,
    "total": 0,
    "done": 0,            # 已完成（含失败）的文件数
    "succeeded": 0,
    "failed": 0,
    "current": None,      # 正在处理的文件名
    "files": {},          # name -> {"status": pending/running/done/failed/skipped, "detail": str}
    "started_at": None,
    "finished_at": None,
    "message": "",
    "fatal_error": None,  # 阶段B全局收尾（链接/向量库/SQLite）失败时的错误信息
}


def get_status():
    """返回当前任务状态的快照（供 API 轮询）。"""
    with _state_lock:
        return {
            **{k: v for k, v in _state.items() if k != "files"},
            "files": {k: dict(v) for k, v in _state["files"].items()},
        }


# 重建进行中仍可立即删除的文件状态：
#   failed  — 本文件解析已结束（失败），后续不会再被本次任务触碰；
#   skipped — 停止请求后未提交的文件，本次任务不会再处理。
# pending / running 尚未处理完；done 的切片向量仍留在内存、阶段B才落盘，
# 此时删除会留下"索引指向已删除源文档"的脏数据，因此都禁止。
DELETABLE_WHILE_RUNNING = ("failed", "skipped")


def delete_block_reason(name):
    """重建进行中判断单个 Raw 文件能否立即删除。

    返回 None 表示可立即删除；否则返回给用户看的原因文案。
    未在本次重建批次内的文件始终可删（本次任务不会触碰它）。
    非重建期间不做任何限制。
    """
    with _state_lock:
        if not _state["running"]:
            return None
        status = _state["files"].get(name, {}).get("status")
    if status is None or status in DELETABLE_WHILE_RUNNING:
        return None
    if status == "running":
        return "该文件正在解析中，完成后即可删除"
    if status == "pending":
        return "该文件尚未开始解析，完成后即可删除"
    return "该文件已解析完成、正在写入索引，请稍候再删除"


def _set_state(**kwargs):
    with _state_lock:
        _state.update(kwargs)


def _set_file(name, status, detail=""):
    with _state_lock:
        _state["files"][name] = {"status": status, "detail": detail}


def start_rebuild(files):
    """启动重建任务。返回 (ok, message)。已有任务运行时拒绝。"""
    if not _task_lock.acquire(blocking=False):
        return False, "已有重建任务正在进行中"

    # 校验文件名，剔除不存在的
    valid, invalid = [], []
    for name in files:
        if not isinstance(name, str) or not name:
            continue  # 忽略 null/空等非法输入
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
        _task_lock.release()
        return False, "没有有效的待重建文件" + (f"（无效: {', '.join(invalid)}）" if invalid else "")

    with _state_lock:
        _state.update({
            "running": True,
            "stop_requested": False,
            "total": len(valid),
            "done": 0,
            "succeeded": 0,
            "failed": 0,
            "current": None,
            "files": {n: {"status": "pending", "detail": ""} for n in valid},
            "started_at": time.time(),
            "finished_at": None,
            "message": "",
            "fatal_error": None,
        })

    t = threading.Thread(target=_run, args=(valid,), daemon=True)
    t.start()
    msg = f"已开始重建 {len(valid)} 个文件"
    if invalid:
        msg += f"（忽略无效文件 {len(invalid)} 个）"
    return True, msg


def request_stop():
    """请求停止：当前文件处理完后停止，后续文件不再处理。返回是否成功标记。"""
    with _state_lock:
        if not _state["running"]:
            return False
        _state["stop_requested"] = True
        return True


def _stop_requested():
    with _state_lock:
        return _state["stop_requested"]


# ---------- 单文件各阶段 ----------

def _ingest_one(raw_name):
    """步骤1：重新解析 Raw 文件到 source/，返回派生源文档文件名列表。"""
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
    """步骤2：对派生源文档调用 LLM 提取实体/概念，补充缺失的术语文件。

    只增不删：已存在的术语文件保留；新术语需在本文档文本中逐字可匹配
    （间隔符归一化），过滤 LLM 幻觉词。返回新建术语数。
    """
    corpus = _norm("".join(
        extract_terms.strip_wiki_markup((SOURCE_DIR / n).read_text(encoding="utf-8"))
        for n in source_names
    ))
    ents, cons = set(), set()
    for name in source_names:
        text = extract_terms.strip_wiki_markup(
            (SOURCE_DIR / name).read_text(encoding="utf-8")
        )
        cands = extract_terms.jieba_candidates(text)
        e, c = extract_terms.extract_from_doc(text, cands)
        ents.update(e)
        cons.update(c)
    cons -= ents  # 同词优先归为实体（与 extract_terms.py 一致）

    created = 0
    for terms, sub in ((ents, "entity"), (cons, "concept")):
        for term in sorted(terms):
            if len(term) > extract_terms.MAX_TERM_LEN:
                continue  # 超长术语视为抓取垃圾，直接丢弃
            if not _norm(term) or _norm(term) not in corpus:
                continue  # 逐字过滤幻觉词
            fname = extract_terms.sanitize_filename(term)
            if not fname:
                continue
            # 临界区：多线程并行提取时，"检查+创建"必须原子，
            # 否则两个线程可能为同一术语重复创建文件
            with _term_file_lock:
                # 同名术语在另一侧目录已存在时不再创建（terms.name 有唯一约束）
                if (ENTITY_DIR / f"{fname}.md").exists() or \
                   (CONCEPT_DIR / f"{fname}.md").exists():
                    continue
                f = (ENTITY_DIR if sub == "entity" else CONCEPT_DIR) / f"{fname}.md"
                f.write_text("", encoding="utf-8")
            created += 1
    return created


def _relink_all():
    """步骤3：全局重链（纯本地正则），并清理死链与游离术语文件。"""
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
    """分批调用嵌入接口（与 build_vector_db.py 同参数，批内重试）。

    并行重建时最常见的失败是嵌入接口限流（429）：重试间隔按 2^n 秒退避，
    失败信息中明确标注"限流"，前端据此提示用户稍后重建即可恢复。
    """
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


def _compute_vectors(source_names, splitter, embeddings):
    """阶段A（并行安全）：切片 + 调嵌入 API，结果仅存内存，不触碰 FAISS。
    返回 [(Document, vector), ...]。"""
    docs = []
    for name in source_names:
        text = (SOURCE_DIR / name).read_text(encoding="utf-8")
        for chunk in splitter.split_text(text):
            docs.append(Document(page_content=chunk, metadata={"source": name}))
    if not docs:
        return []
    vectors = _embed_batches([d.page_content for d in docs], embeddings)
    return list(zip(docs, vectors))


def _merge_vectors(old_names, new_items):
    """阶段B收尾（单线程）：单次加载 FAISS → 删除旧切片 → 合入新向量 →
    重建 doc_map → 落盘。
    返回 (新增向量数, 落盘后向量库实际覆盖的 source 名集合)。"""
    VECTOR_DB_DIR.mkdir(parents=True, exist_ok=True)
    embeddings = get_embeddings()  # 由配置决定 DashScope 或本地模型
    store = None
    if (VECTOR_DB_DIR / "index.faiss").exists():
        store = faiss_load_local(str(VECTOR_DB_DIR), embeddings)
        # 切换 Embedding 模型后旧向量维度与新模型不一致，旧向量全部作废，
        # 直接丢弃旧库（否则 merge 时维度不匹配报错；重建会重新生成全部向量）
        if new_items and store.index.d != len(new_items[0][1]):
            print(
                f"[重建] 向量维度变更（{store.index.d} → {len(new_items[0][1])}），"
                "旧向量库作废，按新模型重建"
            )
            store = None
    if store is not None:
        doomed = [
            ds_id for ds_id, doc in store.docstore._dict.items()
            if doc.metadata.get("source") in old_names
        ]
        if doomed:
            store.delete(ids=doomed)

    n_added = 0
    if new_items:
        new_store = FAISS.from_embeddings(
            [(d.page_content, v) for d, v in new_items],
            embeddings,
            metadatas=[d.metadata for d, _ in new_items],
        )
        if store is None:
            store = new_store
        else:
            store.merge_from(new_store)
        n_added = len(new_items)

    if store is None:
        return 0, set()
    doc_map = {
        row_idx: store.docstore.search(ds_id).metadata.get("source", "")
        for row_idx, ds_id in store.index_to_docstore_id.items()
    }
    faiss_save_local(store, str(VECTOR_DB_DIR))
    with open(VECTOR_DB_DIR / "doc_map.pkl", "wb") as f:
        pickle.dump(doc_map, f)
    return n_added, set(doc_map.values())


def _empty_source_names():
    """返回 source/ 下无正文内容的源文档名集合。

    空文档不产生向量切片属正常现象，仍应视为已建索引（与 gui_main.py
    _index_status_map 的判定口径一致）。
    """
    names = set()
    for p in SOURCE_DIR.glob("*.md"):
        try:
            if not p.read_text(encoding="utf-8").strip():
                names.add(p.name)
        except OSError:
            pass
    return names


def _process_file(raw_name, splitter, embeddings):
    """阶段A：单文件的 ingest + LLM提取 + 嵌入计算（线程池内并行执行）。
    只写本文件专属的派生源文档；术语文件创建有锁保护；向量仅算好存内存。
    返回 {"old_names", "source_names", "n_terms", "items"}。"""
    # 先记录旧派生源文档（页数可能变化，FAISS 清理需覆盖旧名字）
    old_names = {p.name for p in doc_deleter._derive_source_files(raw_name, SOURCE_DIR)}

    source_names = _ingest_one(raw_name)
    if not source_names:
        raise RuntimeError("解析后没有产生源文档")

    n_terms = _extract_one(source_names)
    items = _compute_vectors(source_names, splitter, embeddings)
    return {
        "old_names": old_names,
        "source_names": source_names,
        "n_terms": n_terms,
        "items": items,
    }


# ---------- 任务主循环（两阶段：并行处理 + 串行收尾）----------

def _run(files):
    results = {}  # name -> _process_file 的返回（仅成功的文件）
    try:
        # ---- 阶段A：线程池并行处理，停止后不再提交新文件 ----
        max_workers = _max_workers()  # 任务启动时读取一次，本次运行内固定
        print(f"[重建] 并发数：{max_workers}", flush=True)
        pending = list(files)
        running_futs = {}
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            embeddings = get_embeddings()  # 由配置决定 DashScope 或本地模型
            while pending or running_futs:
                while pending and not _stop_requested() and len(running_futs) < max_workers:
                    name = pending.pop(0)
                    _set_file(name, "running")
                    fut = pool.submit(_process_file, name, _make_splitter(), embeddings)
                    running_futs[fut] = name
                if not running_futs:
                    break
                done_set, _ = wait(running_futs.keys(), timeout=0.5,
                                   return_when=FIRST_COMPLETED)
                for fut in done_set:
                    name = running_futs.pop(fut)
                    try:
                        results[name] = fut.result()
                        _set_file(name, "done",
                                  f"源文档 {len(results[name]['source_names'])} 个，"
                                  f"新增术语 {results[name]['n_terms']} 个，"
                                  f"向量 {len(results[name]['items'])} 条")
                        with _state_lock:
                            _state["done"] += 1
                            _state["succeeded"] += 1
                    except Exception as e:
                        _set_file(name, "failed", f"{type(e).__name__}: {e}")
                        with _state_lock:
                            _state["done"] += 1
                            _state["failed"] += 1
                with _state_lock:
                    _state["current"] = "、".join(running_futs.values()) or None
        # 停止后未提交的文件标记 skipped
        for rest in pending:
            _set_file(rest, "skipped", "已停止")

        # ---- 阶段B：全局收尾（单线程，与删除互斥），磁盘数据一次性达到一致 ----
        stage_error = None
        if results:
            _set_state(message="正在写入索引与向量库…")
            try:
                with doc_deleter._delete_lock:
                    _relink_all()
                    old_names = set()
                    new_items = []
                    for r in results.values():
                        old_names |= r["old_names"] | set(r["source_names"])
                        new_items.extend(r["items"])
                    _, vec_covered = _merge_vectors(sorted(old_names), new_items)
                    # SQLite 索引按"向量库实际覆盖 + 无正文内容的空文档"收敛：
                    # 嵌入失败（如接口限流）的文件不写入索引，避免"有索引记录但
                    # 无向量切片"的不一致状态，历史残留的不一致记录也随之清除
                    build_index_db.build_index(
                        covered_sources=vec_covered | _empty_source_names())
            except Exception as e:
                # 收尾失败时逐文件状态仍为 done，必须单独显式上报，
                # 否则前端只看到"全部成功"而磁盘数据并未更新
                stage_error = f"{type(e).__name__}: {e}"
                print(f"[重建] 收尾失败：{stage_error}", flush=True)
                _set_state(fatal_error=stage_error,
                           message=f"收尾失败：{stage_error}")

        if stage_error is None:
            if pending:
                _set_state(message="已停止（进行中的文件已处理完，未开始的文件未处理）")
            else:
                _set_state(message="全部完成")
    finally:
        # 无论正常结束还是被停止：失效问答缓存，使下一次请求读到最新数据
        doc_deleter._invalidate_runtime_caches()
        _set_state(running=False, current=None, finished_at=time.time())
        _task_lock.release()
