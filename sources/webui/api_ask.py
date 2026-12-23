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
"""webui.api_ask — 问答路由：临时上下文解析、同步/流式问答。"""

import asyncio
import json
import re
import shutil
import tempfile
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from sources.core import app_config
from sources.core import chat_history
from sources.core import fs_atomic
from sources.core import history_compactor as compactor
from sources.core import memory_extractor
from sources.core import memory_recall
from sources.agents import react_agent
from sources.imggen import image_io
from sources.media import cancel as media_cancel
from sources.media.media_io import MEDIA_MAX_UPLOAD_BYTES, media_kind, validate_media
from sources.mediaops import ffmpeg as media_ffmpeg
from sources.tasks import board as task_board
from sources.tasks import controller as task_controller_mod
from sources.tasks import question as task_question

from .assets import _assets_root
from . import completion_notifications
from .execution_lock import release as _release_exec, try_acquire as _try_acquire_exec
from .multipart import parse_multipart
from .sessions import (
    _persist_session_messages, append_session_log, append_session_messages,
    create_session, get_session_summary, get_session_ui_prefs, save_session_summary,
    session_exists,
)
from .uiprefs import load_session_prefs
from .uploads import (
    CONTEXT_EXTENSIONS, CONTEXT_MAX_TEXT_CHARS,
    CONTEXT_MAX_UPLOAD_BYTES, ParseAborted, _extract_context_file_text,
    _parse_external_docs, _parse_pinned_files,
    delete_session_ext_file, resolve_ref_docs, save_session_ext_file,
    save_session_ext_file_as, save_session_ext_image, save_session_ext_media,
    session_ext_dir, store_session_docs,
)

# 流式问答共用的长期事件循环（懒启动、守护线程，随进程退出）
_stream_loop = None
_stream_loop_lock = threading.Lock()

# 临时上下文解析任务注册表：task_id → {"stop": Event, "keys": [已落盘 key], "sid"}
# 前端每个文件一次请求一个 task_id；取消/进度/迟到结果一律按 task_id 匹配
_PARSE_TASKS = {}
_parse_tasks_lock = threading.Lock()
_TASK_ID_RE = re.compile(r'^[A-Za-z0-9_-]{1,64}$')

# 流式问答取消注册表：turn_id → {"stop": threading.Event, "reason": "manual"|"insert"}
# reason 区分用户手动停止与「强行插入」顶替：仅手动停止才保留部分输出并补终止提示。
_ASK_TURNS = {}
_ask_turns_lock = threading.Lock()
_TURN_ID_RE = re.compile(r'^[A-Za-z0-9_-]{1,64}$')

# 任务确认问题答复：POST /api/tasks/runs/{run_id}/answer
_ANSWER_ROUTE_RE = re.compile(r'^/api/tasks/runs/([A-Za-z0-9_-]{1,64})/answer$')
_SESSION_ID_RE = _TURN_ID_RE

# 手动停止提示：随已获取的部分输出一起写入会话历史，前端渲染为末尾灰色小字
STOPPED_NOTE = "输出被手动终止"


def _approval_mode_for_session(sid, fallback="manual"):
    """运行中读取会话审批模式；会话从未保存过该配置时沿用本次请求快照。"""
    if not sid:
        return fallback
    try:
        raw = get_session_ui_prefs(sid) or {}
        mode = raw.get("approvalMode")
    except Exception:
        mode = None
    return mode if mode in ("manual", "ai") else fallback


def _purge_parse_task_artifacts(task):
    """清理解析任务已落盘的半成品（取消 / 中止 / 连接中断时调用，幂等）。

    delete_session_ext_file 对 .md key 会自动联动删除其富解析图片目录
    （images/<stem>.<hash8>/）；task["image_dirs"] 兜底覆盖「图片已迁移但
    key 尚未写入」的孤儿目录。
    """
    sid = task.get("sid")
    for key in task.get("keys", []):
        if sid:
            delete_session_ext_file(sid, key)
    task["keys"] = []
    for d in task.get("image_dirs", []):
        shutil.rmtree(d, ignore_errors=True)
    task["image_dirs"] = []


def _get_stream_loop():
    """返回进程内长期运行的 asyncio 事件循环。

    流式问答底层用 langchain 的 ChatOpenAI，其内部 httpx.AsyncClient 会绑定到
    首次使用的事件循环；若每个请求都 new_event_loop() 再 close()，第二个请求
    复用已绑定到已关闭循环的客户端就会报 RuntimeError: Event loop is closed
    （Windows 上必现）。改为所有请求共用同一长期事件循环即可根治，且与平台无关。
    """
    global _stream_loop
    if _stream_loop is None:
        with _stream_loop_lock:
            if _stream_loop is None:
                loop = asyncio.new_event_loop()
                threading.Thread(target=loop.run_forever, daemon=True,
                                 name="ask-stream-loop").start()
                _stream_loop = loop
    return _stream_loop


# ===== 历史对话压缩：专用线程池、并发槽位与重试冷却 =====
# 摘要调用放在独立线程池，与会话持久化所用的默认线程池隔离：
# 一次卡死的摘要调用不会拖慢消息入库或本轮 done 的落库。
_COMPACTION_POOL = ThreadPoolExecutor(
    max_workers=compactor.COMPACTION_MAX_INFLIGHT,
    thread_name_prefix="history-compaction")
_COMPACTION_LOCK = threading.Lock()
_COMPACTION_GLOBAL = 0                 # 全局在途摘要调用数
_COMPACTION_SESSIONS = set()           # 在途摘要调用所属会话
# sid → (覆盖水位 covered_rounds, 冷却截止 monotonic)；水位变化（压缩成功）即清除
_COMPACTION_BACKOFF = {}
COMPACTION_RETRY_BACKOFF = 60.0        # 同会话同水位失败/停止后的重试冷却（秒）


def _max_turns() -> int:
    """压缩阈值：沿用「最大对话轮数」设置（默认 50）。"""
    try:
        return int(app_config.get("agent_max_turns") or 50)
    except (TypeError, ValueError):
        return 50


def _compaction_timeout_seconds() -> int:
    """单次压缩的总等待预算（秒）= 设置页档位 × 60，默认 5 分钟。"""
    try:
        minutes = int(app_config.get("agent_compaction_timeout_min") or 5)
    except (TypeError, ValueError):
        minutes = 5
    if minutes not in app_config.AGENT_COMPACTION_TIMEOUT_CHOICES:
        minutes = 5
    return minutes * 60


def _try_acquire_compaction_slot(sid, covered_rounds):
    """原子占用摘要槽位（全局 ≤2、每会话 ≤1）。占不到即本轮跳过，不排队。"""
    global _COMPACTION_GLOBAL
    now = time.monotonic()
    with _COMPACTION_LOCK:
        until = _COMPACTION_BACKOFF.get(sid)
        if until and until[0] == covered_rounds and until[1] > now:
            return False
        if _COMPACTION_GLOBAL >= compactor.COMPACTION_MAX_INFLIGHT:
            return False
        if sid in _COMPACTION_SESSIONS:
            return False
        _COMPACTION_GLOBAL += 1
        _COMPACTION_SESSIONS.add(sid)
        return True


def _release_compaction_slot(sid):
    """释放槽位：由摘要线程的 finally 调用（协程放弃等待不释放）。"""
    global _COMPACTION_GLOBAL
    with _COMPACTION_LOCK:
        if sid in _COMPACTION_SESSIONS:
            _COMPACTION_SESSIONS.discard(sid)
            _COMPACTION_GLOBAL = max(0, _COMPACTION_GLOBAL - 1)


def _set_compaction_backoff(sid, covered_rounds):
    with _COMPACTION_LOCK:
        _COMPACTION_BACKOFF[sid] = (covered_rounds,
                                    time.monotonic() + COMPACTION_RETRY_BACKOFF)


def _clear_compaction_backoff(sid):
    with _COMPACTION_LOCK:
        _COMPACTION_BACKOFF.pop(sid, None)


def _start_compaction_job(sid, plan, old_summary):
    """提交摘要任务到专用线程池；返回 job 句柄（done/result/error/abandoned）。"""
    job = {"done": False, "abandoned": False, "result": None,
           "error": "", "lock": threading.Lock()}

    def _worker():
        try:
            result = compactor.compact(old_summary, plan.get("to_compress") or [])
            summary = (result.get("summary") or "").strip()
            with job["lock"]:
                if job["abandoned"]:
                    job["done"] = True
                    return
                if not summary:
                    job["error"] = "模型返回为空"
                    job["done"] = True
                    return
                record = {
                    "summary": summary,
                    "covered_rounds": int(plan.get("total_covered_rounds") or 0),
                    "covered_user_mids": plan.get("covered_user_mids") or [],
                    "watermark_mid": int(plan.get("watermark_mid") or 0),
                    "source_chars": int(result.get("source_chars") or 0),
                    "summary_chars": int(result.get("summary_chars") or len(summary)),
                    "model": str(result.get("model") or ""),
                    "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime()),
                }
                try:
                    saved = save_session_summary(sid, record)
                except Exception as e:
                    job["error"] = f"写入摘要失败：{type(e).__name__}: {e}"
                    job["done"] = True
                    return
                if not saved:
                    job["error"] = "写入摘要失败"
                    job["done"] = True
                    return
                job["result"] = {
                    "summary": summary,
                    "covered_rounds": record["covered_rounds"],
                    "source_chars": record["source_chars"],
                    "summary_chars": record["summary_chars"],
                    "model": record["model"],
                }
                job["done"] = True
        except Exception as e:
            with job["lock"]:
                job["error"] = f"调用异常：{type(e).__name__}: {e}"
                job["done"] = True
        finally:
            _release_compaction_slot(sid)

    try:
        _COMPACTION_POOL.submit(_worker)
    except Exception as e:
        with job["lock"]:
            job["error"] = f"提交任务失败：{type(e).__name__}: {e}"
            job["done"] = True
        _release_compaction_slot(sid)
    return job


def _job_state(job):
    with job["lock"]:
        return job["done"], job["result"], job["error"]


def _abandon_job(job):
    """放弃等待：标记后线程即使算出结果也不写库；返回可能已写库的结果。"""
    with job["lock"]:
        job["abandoned"] = True
        return job["result"]


async def _wait_job_async(job, should_stop, deadline):
    """等待「完成 / 停止 / 软截止」，0.2 秒轮询，任一先到即返回。"""
    while True:
        if _job_state(job)[0]:
            return "done"
        if should_stop is not None and should_stop():
            return "stopped"
        if time.monotonic() >= deadline:
            return "timeout"
        await asyncio.sleep(0.2)


def _prepare_compaction(sid, history):
    """读取摘要记录并计算有效视图 / 压缩区间。"""
    record = None
    if sid:
        try:
            record = get_session_summary(sid)
        except Exception as e:
            print(f"[历史压缩] 读取摘要失败：{type(e).__name__}: {e}")
            record = None
    plan = compactor.build_plan(history, record, _max_turns())
    return record, plan


async def _run_compaction_async(sid, history, should_stop, emit_event):
    """本轮回答前的历史压缩编排。

    返回 (effective_history, result)：
      - result 为 None 表示未触发压缩（可直接沿用原 notice 语义）；
      - result["applied"] 为 True 表示摘要已写库并可复用；
      - result["skipped"] 为 True 表示因槽位/冷却跳过（静默，不提示）；
      - result["stopped"] 为 True 表示停止先到，调用方应直接按停止语义收尾。
    emit_event(ev, persist)：persist=True 的事件需随 turn_events 持久化。
    """
    if sid == "__nosession__":
        sid = None  # 无会话（临时对话）：无持久化锚点，不压缩
    record, plan = _prepare_compaction(sid, history)
    if not sid or not plan.get("needs_compaction"):
        return plan.get("effective", history), None

    covered = int(plan.get("covered_rounds") or 0)
    if not _try_acquire_compaction_slot(sid, covered):
        return plan.get("effective", history), {
            "applied": False, "skipped": True, "reason": plan.get("reason"),
            "compressed_rounds": plan.get("pending_rounds", 0),
            "total_covered_rounds": plan.get("total_covered_rounds", 0),
            "kept_rounds": plan.get("kept_rounds", 0),
        }

    timeout_s = _compaction_timeout_seconds()
    deadline = time.monotonic() + timeout_s
    cid = "c" + uuid.uuid4().hex[:12]
    start_ev = {
        "type": "history_compaction_start", "cid": cid,
        "reason": plan.get("reason"), "limit": plan.get("limit"),
        "effective_rounds": plan.get("effective_rounds"),
        "pending_rounds": plan.get("pending_rounds", 0),
        "kept_rounds": plan.get("kept_rounds", 0),
        "soft_deadline_ms": timeout_s * 1000,
        "text": compactor.start_text(plan),
    }
    try:
        emit_event(start_ev, False)
    except (BrokenPipeError, ConnectionResetError):
        # 客户端已离开：不发起摘要调用，直接向上抛出让本轮结束
        _release_compaction_slot(sid)
        raise

    # 记录本次新并入的 user mid 与水位，供摘要写入（覆盖前缀）使用
    users = compactor.user_indices(history)
    new_mids = []
    for idx in users[covered:]:
        if plan.get("tail_start") is not None and idx >= plan["tail_start"]:
            break
        key = compactor._mid_key(history[idx].get("mid"))
        if key is not None:
            new_mids.append(int(key) if key.lstrip("-").isdigit() else key)
    plan["covered_user_mids"] = (
        list((record or {}).get("covered_user_mids") or [])[:covered]
        if plan.get("valid") else [])
    plan["covered_user_mids"] = plan["covered_user_mids"] + new_mids
    plan["watermark_mid"] = plan["covered_user_mids"][-1] \
        if plan["covered_user_mids"] else 0

    old_summary = (record or {}).get("summary") if plan.get("valid") else ""

    # 停止在提交摘要前已到达：不再发起模型调用，直接按停止语义收尾
    if should_stop is not None and should_stop():
        _release_compaction_slot(sid)
        _set_compaction_backoff(sid, covered)
        return plan.get("effective", history), {
            "applied": False, "stopped": True, "reason": plan.get("reason"),
            "compressed_rounds": plan.get("pending_rounds", 0),
            "total_covered_rounds": plan.get("total_covered_rounds", 0),
            "kept_rounds": plan.get("kept_rounds", 0),
            "duration_ms": 0, "cid": cid,
        }

    job = _start_compaction_job(sid, plan, old_summary)
    t0 = time.monotonic()
    outcome = await _wait_job_async(job, should_stop, deadline)
    elapsed_ms = int((time.monotonic() - t0) * 1000)
    done, result, error = _job_state(job)

    base = {
        "reason": plan.get("reason"),
        "compressed_rounds": plan.get("pending_rounds", 0),
        "total_covered_rounds": plan.get("total_covered_rounds", 0),
        "kept_rounds": plan.get("kept_rounds", 0),
        "duration_ms": elapsed_ms,
        "cid": cid,
    }

    if outcome == "stopped":
        _abandon_job(job)
        _set_compaction_backoff(sid, covered)
        return plan.get("effective", history), {**base, "applied": False,
                                                "stopped": True}

    if outcome == "done" and result:
        _clear_compaction_backoff(sid)
        effective = compactor.apply_summary(
            history, int(result.get("covered_rounds") or 0), result.get("summary"))
        done_ev = {
            "type": "history_compaction_done", **base,
            "source_chars": result.get("source_chars", 0),
            "summary_chars": result.get("summary_chars", 0),
            "model": result.get("model", ""),
            "text": compactor.done_text(base["compressed_rounds"], base["kept_rounds"]),
        }
        try:
            emit_event(done_ev, True)
        except (BrokenPipeError, ConnectionResetError):
            pass
        try:
            memory_extractor.schedule_refine(sid, result.get("summary") or "")
        except Exception as e:
            print(f"[记忆精炼] 调度失败：{type(e).__name__}: {e}")
        _log_compaction(sid, plan, elapsed_ms, True, result.get("source_chars", 0),
                        result.get("summary_chars", 0))
        return effective, {**base, "applied": True, "model": result.get("model", ""),
                           "summary_chars": result.get("summary_chars", 0)}

    # 超时 / 空返回 / 异常：丢弃结果（未写库），本轮沿用原上下文
    _abandon_job(job)
    _set_compaction_backoff(sid, covered)
    reason_text = "超时" if outcome == "timeout" else (error or "未知原因")
    fail_ev = {
        "type": "history_compaction_failed", "cid": cid,
        "reason": plan.get("reason"), "duration_ms": elapsed_ms,
        "text": compactor.failed_text(reason_text),
    }
    try:
        emit_event(fail_ev, True)
    except (BrokenPipeError, ConnectionResetError):
        pass
    _log_compaction(sid, plan, elapsed_ms, False, 0, 0)
    return plan.get("effective", history), {**base, "applied": False,
                                            "error": reason_text}


def _log_compaction(sid, plan, duration_ms, ok, source_chars, summary_chars):
    """交互日志：只记元数据，不记录摘要正文与原文。"""
    try:
        append_session_log(
            sid, "history_compaction", reason=plan.get("reason"),
            compressed_rounds=plan.get("pending_rounds", 0),
            total_covered_rounds=plan.get("total_covered_rounds", 0),
            source_chars=int(source_chars or 0),
            summary_chars=int(summary_chars or 0),
            duration_ms=int(duration_ms), ok=bool(ok))
    except Exception:
        pass


def _recall_memory_for_request(query, sid):
    """按原始问题召回本轮实际注入的记忆；异常时静默降级。"""
    if not app_config.get("memory_enabled"):
        return None
    recall_sid = None if sid in (None, "", "__nosession__") else sid
    try:
        result = memory_recall.recall(query, recall_sid)
        if result.get("session") or result.get("global"):
            return result
    except Exception as e:
        print(f"[记忆召回] 本轮已降级为不注入：{type(e).__name__}: {e}")
    return None


def _schedule_memory_done(sid, event, query, answer, turn_events, resume_answer=None):
    """仅为正常完成且有最终回答的会话轮次调度记忆抽取。"""
    if not sid or sid == "__nosession__" or not str(answer or "").strip():
        return False
    status = str((event or {}).get("task_run_status") or "")
    if status in ("waiting_for_user", "stopped", "failed", "blocked",
                  "completed_with_errors"):
        return False
    if any(isinstance(ev, dict) and ev.get("type") == "error"
           for ev in turn_events or []):
        return False
    try:
        memory_extractor.schedule_done(
            sid, query, answer, resume_answer=resume_answer)
    except Exception as e:
        print(f"[记忆抽取] 调度失败：{type(e).__name__}: {e}")
        return False
    return True


class AskApiMixin:
    def _tasks_answer(self, run_id, body):
        """POST /api/tasks/runs/{run_id}/answer — 提交选项/自由文本并恢复执行。"""
        try:
            data = json.loads(body.decode("utf-8")) if body else {}
        except Exception:
            data = {}
        if not isinstance(data, dict):
            data = {}
        sid = str(data.get("session_id") or "").strip()
        if not sid or not _SESSION_ID_RE.match(sid):
            self._send_json({"ok": False, "error": "缺少或非法的 session_id"}, 400)
            return
        try:
            board = task_board.load_board(sid, run_id)
        except task_board.BoardError as e:
            self._send_json({"ok": False, "error": str(e)}, 500)
            return
        if board is None or str(board.get("session_id") or "") != sid:
            self._send_json({"ok": False, "error": "任务运行不存在"}, 404)
            return
        if (board.get("status") != task_board.RUN_WAITING_FOR_USER
                or not isinstance(board.get("pending_input"), dict)):
            self._send_json({"ok": False, "code": "not_waiting",
                             "error": "该任务当前没有待确认问题"}, 409)
            return

        action = str(data.get("action") or "").strip()
        option_id = str(data.get("option_id") or "").strip()
        text = str(data.get("text") or "").strip()
        pending0 = board.get("pending_input") or {}
        pending_key = (pending0.get("step_id"), pending0.get("asked_at"))
        decision = None
        if action == "ai":
            try:
                decision = asyncio.run_coroutine_threadsafe(
                    react_agent.decide_task_question(board), _get_stream_loop()).result()
            except Exception as e:
                self._send_json({"ok": False, "error": f"AI 审批失败：{e}"}, 500)
                return
            if decision.get("needs_human"):
                self._send_json({
                    "ok": False, "code": "needs_human",
                    "error": "该问题需人工确认：" + (decision.get("reason") or ""),
                }, 409)
                return
        else:
            answer, err = task_question.validate_answer(
                board.get("pending_input"), option_id, text)
            if err:
                self._send_json({"ok": False, "error": err}, 400)
                return

        if not _try_acquire_exec(sid):
            self._send_json({"ok": False, "code": "busy",
                             "error": "该会话正在执行其他请求，请稍后再试"}, 409)
            return
        try:
            # 取得执行权后重新读取，避免并发重复答复
            fresh = task_board.load_board(sid, run_id)
            if (fresh is None
                    or fresh.get("status") != task_board.RUN_WAITING_FOR_USER
                    or not isinstance(fresh.get("pending_input"), dict)):
                _release_exec(sid)
                self._send_json({"ok": False, "code": "not_waiting",
                                 "error": "该问题已被处理"}, 409)
                return
            fresh_pending = fresh.get("pending_input") or {}
            if ((fresh_pending.get("step_id"), fresh_pending.get("asked_at"))
                    != pending_key):
                _release_exec(sid)
                self._send_json({"ok": False, "code": "not_waiting",
                                 "error": "问题已更新，请刷新后重新确认"}, 409)
                return
            board = fresh
            controller = task_controller_mod.TaskController(
                board, sid, write_domains=react_agent._WRITE_TOOL_DOMAINS)
            if action == "ai":
                ok, msg = controller.resolve_ai(decision)
                if not ok:
                    _release_exec(sid)
                    self._send_json({"ok": False, "error": msg}, 409)
                    return
                resolved_ev = {
                    "type": "task_question_resolved", "run_id": run_id,
                    "step_id": (board.get("last_question") or {}).get("step_id", ""),
                    "option_id": decision.get("option_id", ""),
                    "answer": decision.get("answer", ""),
                    "source": "ai", "reason": decision.get("reason", ""),
                }
                resume_answer = {"option_id": decision.get("option_id", ""),
                                 "answer": decision.get("answer", ""), "text": ""}
            else:
                answer, err = controller.accept_answer(option_id, text, "user")
                if err:
                    _release_exec(sid)
                    self._send_json({"ok": False, "error": err}, 400)
                    return
                resolved_ev = {
                    "type": "task_question_resolved", "run_id": run_id,
                    "step_id": (board.get("last_question") or {}).get("step_id", ""),
                    "option_id": answer.get("option_id", ""),
                    "answer": answer.get("answer", ""),
                    "source": "user", "reason": "",
                }
                resume_answer = answer

            memory_turn_open = True
            memory_turn_scheduled = False
            memory_extractor.note_turn_start(sid)
            turn_id = uuid.uuid4().hex
            stop_evt = threading.Event()
            with _ask_turns_lock:
                _ASK_TURNS[turn_id] = {"stop": stop_evt, "reason": "manual",
                                       "sid": sid}
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "close")
            self.send_header("X-Accel-Buffering", "no")
            self.close_connection = True
            self.end_headers()

            answer_parts = []
            turn_events = []

            def _provider():
                return _approval_mode_for_session(
                    sid, board.get("approval_mode", "manual"))

            async def _emit():
                nonlocal memory_turn_open, memory_turn_scheduled
                turn_events.append(resolved_ev)
                self.wfile.write(
                    ("data: " + json.dumps(resolved_ev, ensure_ascii=False) + "\n\n")
                    .encode("utf-8"))
                self.wfile.flush()
                try:
                    async for ev in react_agent.resume_task_run(
                            board, should_stop=stop_evt.is_set,
                            approval_mode_provider=_provider,
                            resume_answer=resume_answer):
                        turn_events.append(ev)
                        if ev.get("type") == "finalize_answer":
                            answer_parts.append(ev.get("text", ""))
                        if ev.get("type") == "done":
                            final = "".join(answer_parts).strip()
                            if final:
                                await asyncio.to_thread(
                                    append_session_messages, sid, [{
                                        "role": "assistant", "content": final,
                                        "events": turn_events,
                                    }])
                            if _schedule_memory_done(
                                    sid, ev, board.get("request") or "", final,
                                    turn_events, resume_answer=resume_answer):
                                memory_turn_scheduled = True
                                memory_turn_open = False
                        if ev.get("type") == "done":
                            tone = completion_notifications.dispatch_done(
                                sid, ev, board.get("request") or "",
                                board.get("request_attachments") or [], run_id,
                                turn_events)
                            # 前端据此播放成功/失败提示音；Web 与桌面行为一致
                            if tone:
                                ev = dict(ev, completion_notify=tone)
                        self.wfile.write(
                            ("data: " + json.dumps(ev, ensure_ascii=False) + "\n\n")
                            .encode("utf-8"))
                        self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError):
                    pass

            try:
                fut = asyncio.run_coroutine_threadsafe(_emit(), _get_stream_loop())
                fut.result()
            except Exception as e:
                try:
                    err = "data: " + json.dumps(
                        {"type": "error", "message": f"{type(e).__name__}: {e}"},
                        ensure_ascii=False) + "\n\n"
                    self.wfile.write(err.encode("utf-8"))
                    self.wfile.flush()
                except Exception:
                    pass
            finally:
                with _ask_turns_lock:
                    _ASK_TURNS.pop(turn_id, None)
                if memory_turn_open and not memory_turn_scheduled:
                    memory_extractor.note_turn_end(sid)
        finally:
            _release_exec(sid)

    def _route_post_ask(self, path, body, staged_files=None, fields=None):
        """POST /api/context/parse | /api/context/parse/cancel | /api/ask | /api/ask/stream |
        /api/tasks/runs/{run_id}/answer"""
        m_answer = _ANSWER_ROUTE_RE.match(path)
        if m_answer:
            self._tasks_answer(m_answer.group(1), body)
            return True
        if path == "/api/ask/stream/cancel":
            # 协作式取消：置位该轮停止标记，由流式循环在下一个事件边界退出；
            # 同时联动取消该会话正在跑的生图/生视频任务——否则工具在阻塞轮询期间
            # 无法响应本轮停止（前端注释已指出此问题）。幂等，不做持久化。
            try:
                data = json.loads(body.decode("utf-8"))
                turn_id = str(data.get("turn_id") or "")
                reason = str(data.get("reason") or "manual")
            except Exception:
                turn_id, reason = "", "manual"
            if reason not in ("manual", "insert"):
                reason = "manual"
            sid = None
            with _ask_turns_lock:
                turn = _ASK_TURNS.get(turn_id)
                if turn is not None:
                    turn["reason"] = reason
                    turn["stop"].set()
                    sid = turn.get("sid")
            if sid:
                media_cancel.cancel(sid)
                # ffmpeg 是进程内阻塞子进程，停止本轮时一并终止，
                # 否则合并/超分等长任务会在后台继续跑完（用户实测）。
                media_ffmpeg.cancel_session(sid)
            self._send_json({"ok": True})
        elif path == "/api/media/cancel":
            # 取消指定会话正在跑的生图/生视频任务（删除气泡时调用）。
            # 各 provider 的中断差异封在 sources.media.cancel 注册表的 on_callback
            # 里（ComfyUI → POST /interrupt；DashScope → POST /tasks/{id}/cancel）；
            # 同时停止本轮问答，避免工具报错后继续向已删除的气泡流式输出。幂等。
            try:
                data = json.loads(body.decode("utf-8"))
            except Exception:
                data = {}
            sid = str(data.get("sid") or "")
            turn_id = str(data.get("turn_id") or "")
            kind = data.get("kind")
            if kind not in ("image", "video"):
                kind = None
            cancelled = media_cancel.cancel(sid, kind=kind) if sid else []
            if sid:
                media_ffmpeg.cancel_session(sid)
            if turn_id:
                with _ask_turns_lock:
                    turn = _ASK_TURNS.get(turn_id)
                    if turn is not None:
                        turn["stop"].set()
            self._send_json({"ok": True, "cancelled": cancelled})
        elif path == "/api/context/parse/cancel":
            # 取消解析任务：设置停止标记（幂等：不存在/已结束/已取消一律 ok）；
            # 已写入 SessionFiles 的半成品立即删除
            try:
                data = json.loads(body.decode("utf-8"))
                task_id = str(data.get("task_id") or "")
            except Exception:
                task_id = ""
            with _parse_tasks_lock:
                task = _PARSE_TASKS.get(task_id)
                if task is not None:
                    task["stop"].set()
            if task is not None:
                _purge_parse_task_artifacts(task)
            self._send_json({"ok": True})
        elif path == "/api/context/parse":
            # 临时上下文文件：仅解析为文本回传给前端作为问答上下文，
            # 不落 Raw、不建索引，转换产物全部放在临时目录并用完即删。
            # task_id 必填，响应为流式 NDJSON：
            #   {"type":"progress","task_id":..,"pct":15~90} 若干行
            #   {"type":"result",...} / {"type":"aborted",..} / {"type":"error",..} 收尾
            # 可选字段 enhance=true：开启「上传解析」富解析档位（图片落盘+视觉
            # 模型描述+英译中翻译），内嵌图片持久化到 SessionFiles/<sid>/images/
            ctype = self.headers.get("Content-Type", "")
            if not ctype.startswith("multipart/form-data"):
                self._send_json({"ok": False, "error": "需要 multipart/form-data"}, 400)
                return True
            if staged_files is not None:
                pairs = staged_files
                mfields = fields or {}
            else:
                parsed, mfields = parse_multipart(body, ctype)
                pairs = [(name, None, data) for name, data in parsed]
            session_id = (mfields.get("session_id") or "").strip() or None
            task_id = (mfields.get("task_id") or "").strip()
            enhance = (mfields.get("enhance") or "").strip().lower() == "true"
            if not _TASK_ID_RE.match(task_id):
                self._send_json({"ok": False, "error": "缺少或非法的 task_id"}, 400)
                return True
            task = {"stop": threading.Event(), "keys": [], "image_dirs": [],
                    "sid": session_id}
            with _parse_tasks_lock:
                _PARSE_TASKS[task_id] = task

            self.send_response(200)
            self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("X-Accel-Buffering", "no")
            # 流式响应无 Content-Length：显式关闭连接，让客户端能以 EOF 判定结束。
            # 否则 HTTP/1.0 + keep-alive 下响应永不结束，收尾事件一旦丢失就会
            # 永久卡在「解析中」。
            self.send_header("Connection", "close")
            self.close_connection = True
            self.end_headers()

            def _emit(obj):
                self.wfile.write((json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8"))
                self.wfile.flush()

            def _progress(pct):
                # 已取消的任务不再推送进度（前端 chip 已移除，事件会被丢弃）
                if not task["stop"].is_set():
                    _emit({"type": "progress", "task_id": task_id, "pct": pct})

            work_root = None
            try:
                work_root = tempfile.mkdtemp(prefix="wiki_ctx_")
                # 富解析图片最终落盘根目录（无会话时退化为轻量档位，见 uploads）
                images_dest = (session_ext_dir(session_id) / "images") \
                    if (enhance and session_id) else None
                docs, skipped = [], []
                seen = set()
                aborted = False
                for idx, (fname, staged, inline) in enumerate(pairs):
                    payload = staged.read_bytes() if staged is not None else inline
                    safe = Path(fname).name
                    if not safe or safe.startswith(("~$", ".")):
                        skipped.append({"file": fname, "reason": "不合法的文件名"})
                        continue
                    ext = Path(safe).suffix.lower()
                    is_image = ext in image_io.IMAGE_INPUT_SUFFIXES
                    media = media_kind(safe)
                    if ext not in CONTEXT_EXTENSIONS and not is_image and not media:
                        skipped.append({"file": safe,
                                        "reason": "不支持的扩展名（仅 .md/.txt/.doc/.docx/.pdf/.json、图片与音频/视频）"})
                        continue
                    if not payload:
                        skipped.append({"file": safe, "reason": "空文件"})
                        continue
                    if is_image:
                        # 外部图片只作参考图：按 10MB 上限拦截，校验通过后原样落盘
                        if len(payload) > image_io.MAX_REFERENCE_IMAGE_BYTES:
                            skipped.append({"file": safe, "reason": "参考图片超过 10MB"})
                            continue
                        kind, reason = image_io.validate_image(payload, safe)
                        if reason:
                            skipped.append({"file": safe, "reason": reason})
                            continue
                        _progress(15)
                        if task["stop"].is_set():
                            aborted = True
                            break
                        key = save_session_ext_image(session_id, safe, payload) \
                            if session_id else None
                        if key:
                            task["keys"].append(key)
                        _progress(60)
                        ident = key or safe
                        if ident in seen:
                            skipped.append({"file": safe,
                                            "reason": "与已添加的附件内容相同" if key
                                                      else "同名文件重复"})
                            continue
                        seen.add(ident)
                        docs.append({"name": safe, "size": len(payload),
                                     "image": True, **({"key": key} if key else {})})
                        _progress(90)
                        print(f"[临时上下文·图片] {safe}（{len(payload)} 字节）")
                        continue
                    if media:
                        # 音频/视频：只原样落盘为会话临时媒体，供播放与引用，
                        # 不解析内容（DashScope 参考音频另有公网 URL 限制，故上传
                        # 仅能管理/试听，不能直接当作参考音频）
                        if len(payload) > MEDIA_MAX_UPLOAD_BYTES:
                            skipped.append({"file": safe, "reason": "音频/视频超过 200MB 大小限制"})
                            continue
                        reason = validate_media(safe, payload[:64])
                        if reason:
                            skipped.append({"file": safe, "reason": reason})
                            continue
                        _progress(20)
                        if task["stop"].is_set():
                            aborted = True
                            break
                        key = save_session_ext_media(session_id, safe, payload) \
                            if session_id else None
                        if key:
                            task["keys"].append(key)
                        _progress(90)
                        ident = key or safe
                        if ident in seen:
                            skipped.append({"file": safe,
                                            "reason": "与已添加的附件内容相同" if key
                                                      else "同名文件重复"})
                            continue
                        seen.add(ident)
                        docs.append({"name": safe, "size": len(payload),
                                     "media": media, "ref": True,
                                     **({"key": key} if key else {})})
                        print(f"[临时上下文·媒体] {safe}（{media}，{len(payload)} 字节）")
                        continue
                    if len(payload) > CONTEXT_MAX_UPLOAD_BYTES:
                        skipped.append({"file": safe, "reason": "超过 20MB 大小限制"})
                        continue
                    sub = Path(work_root) / f"f{idx}"
                    sub.mkdir(parents=True, exist_ok=True)
                    try:
                        text, image_sub = _extract_context_file_text(
                            safe, payload, sub,
                            progress=_progress, should_stop=task["stop"].is_set,
                            save_images=enhance, translate=enhance,
                            images_dest_root=images_dest)
                        if image_sub:
                            # 图片已迁移到 SessionFiles：立即登记，保证取消时
                            # 能清理（即使后续 key 写入前被中止）
                            task["image_dirs"].append(str(images_dest / image_sub))
                    except ParseAborted:
                        aborted = True
                        break
                    except Exception as e:
                        reason = ("磁盘空间不足" if fs_atomic.is_disk_full(e)
                                  else f"解析失败：{type(e).__name__}: {e}")
                        skipped.append({"file": safe, "reason": reason})
                        continue
                    if not text.strip():
                        skipped.append({"file": safe, "reason": "未解析出文本内容"})
                        continue
                    # E 检查点：SessionFiles 落盘（落盘前再查一次停止标记）
                    key = None
                    if session_id:
                        if task["stop"].is_set():
                            aborted = True
                            break
                        if image_sub:
                            # 富解析：key 哈希在解析期已确定，与图片目录同名
                            # （<stem>.<hash8>），删除 key 时可反推图片目录
                            key = save_session_ext_file_as(
                                session_id, image_sub + ".md", text)
                        else:
                            key = save_session_ext_file(session_id, safe, text)
                        if key:
                            task["keys"].append(key)
                        _progress(90)
                    # 同名不同内容共存（按内容哈希区分）；同内容重复则跳过，
                    # 无落盘副本时退回按文件名去重
                    ident = key or safe
                    if ident in seen:
                        skipped.append({"file": safe,
                                        "reason": "与已添加的附件内容相同" if key
                                                  else "同名文件重复"})
                        continue
                    seen.add(ident)
                    docs.append({"name": safe,
                                 "text": text[:CONTEXT_MAX_TEXT_CHARS],
                                 **({"key": key} if key else {})})
                    print(f"[临时上下文] {safe}（{len(payload)} 字节 → {len(text)} 字符）")
                if aborted:
                    # 中止：清理本任务已落盘的全部半成品
                    _purge_parse_task_artifacts(task)
                    _emit({"type": "aborted", "task_id": task_id})
                else:
                    # F 检查点（100%）：结果就绪
                    _emit({"type": "result", "task_id": task_id, "ok": True,
                           "docs": docs, "skipped": skipped})
            except (BrokenPipeError, ConnectionResetError):
                # 连接中断（刷新页面/点 × 中止 XHR）视为取消：清理半成品
                _purge_parse_task_artifacts(task)
            except Exception as e:
                try:
                    _emit({"type": "error", "task_id": task_id,
                           "error": f"{type(e).__name__}: {e}"})
                except Exception:
                    pass
            finally:
                with _parse_tasks_lock:
                    _PARSE_TASKS.pop(task_id, None)
                if work_root is not None:
                    shutil.rmtree(work_root, ignore_errors=True)
        elif path == "/api/ask":
            try:
                data = json.loads(body.decode("utf-8"))
                query = data.get("query", "")
                mode = data.get("mode")
                history = data.get("history", [])
                if not isinstance(history, list):
                    history = []
            except Exception:
                data, query, mode, history = {}, "", None, []
            pinned_files = _parse_pinned_files(data)
            external_docs = _parse_external_docs(data)
            web_search = bool(data.get("web_search", False))
            deep_think = data.get("deep_think", "off")
            session_id = (data.get("session_id") or "").strip() or None
            # 会话不存在时自动补建，保证资产目录与消息容器可用
            if session_id and not session_exists(session_id):
                create_session(sid=session_id)
            # mode 省略时取该会话自己保存的检索模式，非法值回退 auto
            if mode is None and session_id:
                mode = load_session_prefs(session_id)["mode"]
            if mode not in ("entity", "vector", "hybrid", "auto", "none"):
                mode = "auto"
            # 工作指南：开关开启时读取当前会话资产目录根目录下的 AGENTS.md
            work_guide = react_agent.load_work_guide(
                _assets_root(session_id) if session_id else None)
            memory_hit = _recall_memory_for_request(query, session_id)
            memory_block = memory_recall.build_block(memory_hit) if memory_hit else ""
            # 引用型附件：无会话上下文，外部临时引用无法按名取回内容（占位说明）
            external_docs = resolve_ref_docs(None, external_docs, None)
            print(f"\n[提问] ({mode}) {query}" + (f" 附文件: {pinned_files}" if pinned_files else "")
                  + (f" 外部文档: {[d['name'] for d in external_docs]}" if external_docs else "")
                  + (f" 联网搜索: 开" if web_search else "")
                  + (f" 深度思考: {deep_think}" if deep_think != "off" else ""))
            t0 = time.time()
            memory_turn_open = bool(session_id and session_id != "__nosession__")
            if memory_turn_open:
                memory_extractor.note_turn_start(session_id)
            # 与流式链路执行同样的历史压缩：只改变发给模型的上下文，
            # 结果对象携带 compaction 元数据；该接口不渲染灰字提示。
            effective_history = history
            compaction = None
            try:
                effective_history, compaction = asyncio.run_coroutine_threadsafe(
                    _run_compaction_async(session_id, history, None,
                                          lambda ev, persist: None),
                    _get_stream_loop()).result()
            except Exception as e:
                print(f"[历史压缩] 同步链路压缩异常：{type(e).__name__}: {e}")
                effective_history, compaction = history, None
            notice = "" if compaction is not None \
                else react_agent.round_limit_notice(effective_history)
            try:
                result = react_agent.run_query(query, mode=mode, history=effective_history,
                                               files=pinned_files, external_docs=external_docs,
                                               web_search=web_search, deep_think=deep_think,
                                               session_id=session_id, work_guide=work_guide,
                                               memory_block=memory_block)
                run_ok = True
            except Exception as e:
                run_ok = False
                result = {"answer": f"问答失败：{type(e).__name__}: {e}", "tool_calls": []}
            memory_scheduled = False
            if run_ok:
                memory_scheduled = _schedule_memory_done(
                    session_id, {}, query, result.get("answer") or "", [])
            if memory_turn_open and not memory_scheduled:
                memory_extractor.note_turn_end(session_id)
            if compaction is not None:
                result["compaction"] = {
                    "applied": bool(compaction.get("applied")),
                    "reason": compaction.get("reason"),
                    "compressed_rounds": int(compaction.get("compressed_rounds") or 0),
                    "total_covered_rounds": int(
                        compaction.get("total_covered_rounds") or 0),
                    "kept_rounds": int(compaction.get("kept_rounds") or 0),
                }
            if notice:
                # 未触发压缩但轮数仍超限：仅提示，不中断本轮执行
                result["notice"] = notice
                result["answer"] = f"{notice}\n\n{result.get('answer', '')}"
            print(f"[完成] 耗时 {time.time()-t0:.1f}s，调用工具 {result['tool_calls']}")
            # 存入历史
            if query.strip():
                chat_history.add_history(query)
            self._send_json(result)
        elif path == "/api/ask/stream":
            # SSE 流式问答：逐 token 推送推理/回答 + 工具调用事件
            try:
                data = json.loads(body.decode("utf-8"))
                query = data.get("query", "")
                mode = data.get("mode")
                history = data.get("history", [])
                if not isinstance(history, list):
                    history = []
            except Exception:
                data, query, mode, history = {}, "", None, []
            pinned_files = _parse_pinned_files(data)
            external_docs = _parse_external_docs(data)
            web_search = bool(data.get("web_search", False))
            deep_think = data.get("deep_think", "off")
            session_id = (data.get("session_id") or "").strip() or None
            approval_mode = str(data.get("approval_mode") or "").strip()
            turn_id = str(data.get("turn_id") or "").strip()
            if not _TURN_ID_RE.match(turn_id):
                turn_id = uuid.uuid4().hex
            # 用户消息发出时刻（毫秒 epoch）：前端发送时生成并回传，随会话消息持久化，
            # 供聊天窗口按与上一条消息的时间间隔决定是否显示时间分隔。
            try:
                _user_ts = int(data.get("msg_ts") or 0)
            except (TypeError, ValueError):
                _user_ts = 0
            # 会话不存在时自动补建，保证资产目录与消息容器可用
            if session_id and not session_exists(session_id):
                create_session(sid=session_id)
            # mode 省略时取该会话自己保存的检索模式，非法值回退 auto
            if mode is None and session_id:
                mode = load_session_prefs(session_id)["mode"]
            # 工作指南：开关开启时读取当前会话资产目录根目录下的 AGENTS.md
            assets_root = _assets_root(session_id) if session_id else None
            work_guide = react_agent.load_work_guide(assets_root)
            memory_hit = _recall_memory_for_request(query, session_id)
            memory_block = memory_recall.build_block(memory_hit) if memory_hit else ""
            # 引用型附件解析：先缓存本次携带全文的文档，再把 ref 条目按名解析为文本
            #（ext→会话缓存；asset/asset-folder→资产目录现读；知识库引用在前端已并入 files）
            store_session_docs(session_id, [d for d in external_docs if not d.get("ref")])
            external_docs = resolve_ref_docs(session_id, external_docs, assets_root)
            # 附件元信息（名称+类型，引用条目含原始来源 orig），用于会话恢复时重建附件胶囊
            raw_att = data.get("msg_attachments", []) if isinstance(data, dict) else []
            msg_attachments = []
            if isinstance(raw_att, list):
                for a in raw_att:
                    if isinstance(a, dict):
                        name = str(a.get("name", "")).strip()
                        kind = str(a.get("kind", "in")).strip()
                        orig = str(a.get("orig", "")).strip()
                        if name:
                            entry = {"name": name, "kind": kind}
                            if orig:
                                entry["orig"] = orig
                            # key：外部附件落盘文件名（SessionFiles），气泡恢复后
                            # 双击可跨启动回读；随 attachments 持久化到会话
                            akey = str(a.get("key", "")).strip()
                            if akey:
                                entry["key"] = akey
                            msg_attachments.append(entry)
            if mode not in ("entity", "vector", "hybrid", "auto", "none"):
                mode = "auto"
            # 审批模式：请求显式携带优先，否则取该会话自己的配置（默认人工）
            if approval_mode not in ("manual", "ai"):
                approval_mode = ((load_session_prefs(session_id) or {}).get(
                    "approvalMode", "manual") if session_id else "manual")
            # 本轮配置快照：随用户消息一起入库，供气泡重发/排队时原样复用
            _turn_options = {"mode": mode, "web_search": web_search,
                             "deep_think": deep_think or "off"}
            if query.strip():
                chat_history.add_history(query)
            print(f"\n[提问·流式] ({mode}) {query}" + (f" 附文件: {pinned_files}" if pinned_files else "")
                  + (f" 外部文档: {[d['name'] for d in external_docs]}" if external_docs else "")
                  + (f" 联网搜索: 开" if web_search else "")
                  + (f" 深度思考: {deep_think}" if deep_think != "off" else "")
                  + (f" 会话: {session_id}" if session_id else ""))
            # 单会话执行权：普通发送、队列自动发送与强行插入共用；冲突返回 409
            if not _try_acquire_exec(session_id):
                self._send_json({"ok": False, "code": "busy",
                                 "error": "该会话正在执行其他请求，请稍后再试"}, 409)
                return True
            memory_turn_open = bool(session_id and session_id != "__nosession__")
            memory_turn_scheduled = False
            if memory_turn_open:
                memory_extractor.note_turn_start(session_id)
            # TaskIntake：任何任务副作用之前先做结构化接入（direct / task_run）
            task_plan = None
            intake_usage = None
            try:
                plan = asyncio.run_coroutine_threadsafe(
                    react_agent.task_intake(query, history), _get_stream_loop()).result()
            except Exception as e:
                plan = None
                print(f"[TaskIntake] 接入异常：{type(e).__name__}: {e}")
            if plan is not None:
                if plan.get("mode") == "error":
                    if memory_turn_open:
                        memory_extractor.note_turn_end(session_id)
                        memory_turn_open = False
                    _release_exec(session_id)
                    self._send_json({"ok": False, "code": "intake_failed",
                                     "error": plan.get("error") or "任务接入失败"}, 422)
                    return True
                intake_usage = plan.get("usage")
                if plan.get("mode") == "task_run":
                    plan["request_attachments"] = msg_attachments
                    task_plan = plan
            # 取消信号：必须在发送响应头前注册，避免前端极早取消时找不到 turn；
            # sid 用于「停止本轮 / 删除气泡」时联动取消该会话正在跑的生图/生视频任务
            _stop_evt = threading.Event()
            with _ask_turns_lock:
                _ASK_TURNS[turn_id] = {"stop": _stop_evt, "reason": "manual",
                                       "sid": session_id}
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            # 流式响应没有 Content-Length / chunked：必须声明 close 并在收尾后
            # 关闭连接，浏览器才能以 EOF 判定本轮真正结束。此前保持 keep-alive
            # 会让响应永不终止，一旦 done/stopped 没被前端消费就永久卡住。
            self.send_header("Connection", "close")
            self.send_header("X-Accel-Buffering", "no")
            self.close_connection = True
            self.end_headers()

            answer_parts = []  # 收集最终回答文本，用于持久化到会话
            streamed_parts = []  # 已流出的全部正文 token（停止时兜底为部分输出）
            stream_meta = []
            turn_events = []  # 捕获本轮所有事件，用于会话恢复时重建工具调用块
            done_seen = False  # 是否已正常完成（避免取消请求晚到导致 stopped 覆盖已持久化结果）

            def _approval_mode_now():
                """运行中读取会话当前审批模式：切换只影响之后产生的问题。"""
                return _approval_mode_for_session(session_id, approval_mode)

            async def _emit():
                nonlocal stream_meta, done_seen, memory_turn_open, memory_turn_scheduled
                # 工作指南事件：必须先于思考 / 工具 / 回答事件下发，前端据此把灰色
                # 提示放在气泡最前面；随 turn_events 持久化，会话恢复时仍可见。
                if work_guide:
                    _wg_ev = {"type": "work_guide", "path": work_guide["path"],
                              "truncated": bool(work_guide.get("truncated"))}
                    turn_events.append(_wg_ev)
                    self.wfile.write(
                        ("data: " + json.dumps(_wg_ev, ensure_ascii=False) + "\n\n")
                        .encode("utf-8"))
                    self.wfile.flush()
                # 记忆召回事件紧随工作指南，且先于压缩、思考、工具与回答事件。
                if memory_hit:
                    _memory_ev = {
                        "type": "memory_recall",
                        "session": list(memory_hit.get("session") or []),
                        "global": list(memory_hit.get("global") or []),
                    }
                    turn_events.append(_memory_ev)
                    self.wfile.write(
                        ("data: " + json.dumps(_memory_ev, ensure_ascii=False) + "\n\n")
                        .encode("utf-8"))
                    self.wfile.flush()
                # 1) 先记录本轮用户输入（日志时间顺序的起点）；附件名一并记录
                if session_id and query.strip():
                    _user_fields = {"text": query}
                    _att_names = [a.get("name", "") for a in msg_attachments if a.get("name")]
                    if _att_names:
                        _user_fields["attachments"] = _att_names
                    append_session_log(session_id, "user", **_user_fields)
                # 历史对话压缩：超过设置轮数上限时，先把较早轮次滚动压缩为摘要，
                # 只改变发给模型的上下文；聊天窗口仅新增一行灰色小字说明。
                def _emit_compaction(ev, persist):
                    if persist:
                        turn_events.append(ev)
                    self.wfile.write(
                        ("data: " + json.dumps(ev, ensure_ascii=False) + "\n\n")
                        .encode("utf-8"))
                    self.wfile.flush()

                _history = history
                _comp_result = None
                try:
                    _history, _comp_result = await _run_compaction_async(
                        session_id, history, _stop_evt.is_set, _emit_compaction)
                except (BrokenPipeError, ConnectionResetError):
                    # 客户端已离开：结束本轮，不再生成回答
                    _comp_result = {"stopped": True}
                # 压缩期间用户点停止：不再生成回答，直接按停止语义收尾
                _comp_stopped = bool((_comp_result or {}).get("stopped"))
                # 未执行压缩（无会话 / 未超限）才沿用原有超限提示；
                # 因槽位或冷却跳过的轮次静默，不弹提示（避免连续操作刷屏）。
                _notice = ""
                if _comp_result is None:
                    _notice = react_agent.round_limit_notice(_history)
                if _notice and not _comp_stopped:
                    _ev = {"type": "notice", "text": _notice}
                    turn_events.append(_ev)
                    if session_id:
                        append_session_log(session_id, "notice", text=_notice)
                    self.wfile.write(
                        ("data: " + json.dumps(_ev, ensure_ascii=False) + "\n\n").encode("utf-8"))
                    self.wfile.flush()
                if not _comp_stopped:
                    try:
                        async for ev in react_agent.stream_query(query, mode=mode, history=_history,
                                                             files=pinned_files, external_docs=external_docs,
                                                             web_search=web_search,
                                                             assets_root=assets_root,
                                                             session_id=session_id,
                                                             deep_think=deep_think,
                                                             should_stop=_stop_evt.is_set,
                                                             work_guide=work_guide,
                                                             memory_block=memory_block,
                                                             task_plan=task_plan,
                                                             intake_usage=intake_usage,
                                                             approval_mode=approval_mode,
                                                             approval_mode_provider=_approval_mode_now):
                            turn_events.append(ev)
                            etype = ev.get("type")
                            if etype == "finalize_answer":
                                answer_parts.append(ev.get("text", ""))
                            elif etype == "thinking_token":
                                streamed_parts.append(ev.get("text", ""))
                            elif etype == "tool_call" and session_id:
                                # 2) 记录工具的选择（名称 + 输入摘要；媒体工具取含素材参数的明细）
                                append_session_log(session_id, "tool_call",
                                                   tool=ev.get("tool", ""),
                                                   input=ev.get("log_input") or ev.get("input", ""))
                            elif etype == "tool_result" and session_id:
                                # 3) 记录工具的执行结果（真实返回文本）
                                append_session_log(session_id, "tool_result",
                                                   tool=ev.get("tool", ""),
                                                   result=ev.get("output", ""))
                            if etype == "done":
                                done_seen = True
                                stream_meta = ev.get("metadata", [])
                                # 4) 记录大模型最终回答（排在工具调用/结果之后，符合时间顺序）
                                _final_answer = "".join(answer_parts).strip()
                                # 普通聊天结构化提问：模型只提出问题、没有正文时，
                                # 用问题文本作为助手消息正文落盘，保证刷新后上下文仍在
                                if not _final_answer:
                                    for _ev in turn_events:
                                        if isinstance(_ev, dict) and _ev.get("type") == "chat_question":
                                            _q = _ev.get("question") or {}
                                            _final_answer = str(
                                                _q.get("summary") or _q.get("question") or "").strip()
                                            break
                                _reasoning = ev.get("reasoning_content", "") or ""
                                if session_id and _final_answer:
                                    append_session_log(session_id, "answer", text=_final_answer,
                                                       reasoning_content=_reasoning)
                                # 拦截 done：先完成会话持久化（保存消息 + 事件 + 附件；首条自动
                                # 命名已改为后台线程，不阻塞），再发给前端。持久化含磁盘 IO，
                                # 放到工作线程执行，避免阻塞共享流事件循环拖慢其它会话。
                                # 等待用户确认时没有最终回答：仍保存用户消息，保证刷新后
                                # 能带着原问题继续，但问题卡片由任务白板恢复。
                                _waiting = (ev.get("task_run_status")
                                            == task_board.RUN_WAITING_FOR_USER)
                                await asyncio.to_thread(
                                    _persist_session_messages,
                                    session_id, query, _final_answer, turn_events,
                                    msg_attachments, reasoning_content=_reasoning,
                                    options=_turn_options, allow_empty_answer=_waiting,
                                    user_ts=_user_ts)
                                if _schedule_memory_done(
                                        session_id, ev, query, _final_answer, turn_events):
                                    memory_turn_scheduled = True
                                    memory_turn_open = False
                            if etype == "done":
                                tone = completion_notifications.dispatch_done(
                                    session_id, ev, query, msg_attachments, turn_id,
                                    turn_events)
                                # 前端据此播放成功/失败提示音；Web 与桌面行为一致
                                if tone:
                                    ev = dict(ev, completion_notify=tone)
                            line = "data: " + json.dumps(ev, ensure_ascii=False) + "\n\n"
                            self.wfile.write(line.encode("utf-8"))
                            self.wfile.flush()
                    except (BrokenPipeError, ConnectionResetError):
                        pass
                # 已请求取消：绝大多数情况下循环已在事件边界退出（不会产出 done），
                # 这里统一补发 stopped 收尾事件，前端据此结束「停止中」状态
                if _stop_evt.is_set() and not done_seen:
                    # 停止原因：manual（用户点停止）保留已获取的部分输出并补终止提示；
                    # insert（被强行插入顶替）维持原语义，只保留用户消息、不写半成品回答。
                    _stop_reason = "manual"
                    with _ask_turns_lock:
                        _turn = _ASK_TURNS.get(turn_id)
                        if _turn is not None:
                            _stop_reason = _turn.get("reason", "manual")
                    # 被停止的轮次仍要把用户消息写入会话：否则下一轮（以及重启后
                    # 从磁盘恢复时）拿不到上一轮的问题，模型会丢失上下文。
                    if session_id:
                        if _stop_reason == "manual":
                            _partial = ("".join(answer_parts).strip()
                                        or "".join(streamed_parts).strip())
                            _stopped_answer = (
                                (_partial + "\n\n") if _partial else "") + STOPPED_NOTE
                            # stopped 事件随会话持久化：重开会话重放时据此渲染末尾提示
                            await asyncio.to_thread(
                                _persist_session_messages,
                                session_id, query, _stopped_answer,
                                turn_events + [{"type": "stopped", "manual": True}],
                                msg_attachments, options=_turn_options,
                                auto_name=False, user_ts=_user_ts)
                        else:
                            await asyncio.to_thread(
                                _persist_session_messages,
                                session_id, query, "", turn_events, msg_attachments,
                                allow_empty_answer=True, options=_turn_options,
                                user_ts=_user_ts)
                    try:
                        stopped_ev = json.dumps({"type": "stopped"}, ensure_ascii=False)
                        self.wfile.write(("data: " + stopped_ev + "\n\n").encode("utf-8"))
                        self.wfile.flush()
                    except Exception:
                        pass

            try:
                # 提交到共享的长期事件循环执行，避免跨循环复用 httpx 异步客户端
                # 导致的 "Event loop is closed"；本线程阻塞等待流结束以保持连接
                fut = asyncio.run_coroutine_threadsafe(_emit(), _get_stream_loop())
                fut.result()
            except Exception as e:
                err = "data: " + json.dumps(
                    {"type": "error", "message": f"{type(e).__name__}: {e}"},
                    ensure_ascii=False) + "\n\n"
                try:
                    self.wfile.write(err.encode("utf-8"))
                    self.wfile.flush()
                except Exception:
                    pass
            finally:
                with _ask_turns_lock:
                    _ASK_TURNS.pop(turn_id, None)
                if memory_turn_open and not memory_turn_scheduled:
                    memory_extractor.note_turn_end(session_id)
                _release_exec(session_id)
            print(f"[完成·流式] {query}")
        else:
            return False
        return True
