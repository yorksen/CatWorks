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
"""board.py — 任务白板：状态常量、结构校验、原子读写与依赖推进。

白板是任务状态的唯一事实源，持久化在
``Workspace/SessionFiles/<session_id>/tasks/<run_id>/run.json``。
"""

import json
import os
import time
import uuid
from pathlib import Path

from sources.core.paths import SESSION_FILES_DIR

SCHEMA_VERSION = 2
# 兼容读取旧版白板；新板一律按当前版本写入
_SUPPORTED_SCHEMA_VERSIONS = (1, SCHEMA_VERSION)

STATUS_PENDING = "pending"
STATUS_IN_PROGRESS = "in_progress"
STATUS_COMPLETED = "completed"
STATUS_FAILED = "failed"
STATUS_BLOCKED = "blocked"

TASK_STATUSES = (
    STATUS_PENDING, STATUS_IN_PROGRESS, STATUS_COMPLETED,
    STATUS_FAILED, STATUS_BLOCKED,
)

RUN_RUNNING = "running"
RUN_WAITING_FOR_USER = "waiting_for_user"
RUN_COMPLETED = "completed"
RUN_COMPLETED_WITH_ERRORS = "completed_with_errors"
RUN_BLOCKED = "blocked"
RUN_STOPPED = "stopped"
RUN_FAILED = "failed"

RUN_STATUSES = (
    RUN_RUNNING, RUN_WAITING_FOR_USER, RUN_COMPLETED, RUN_COMPLETED_WITH_ERRORS,
    RUN_BLOCKED, RUN_STOPPED, RUN_FAILED,
)

APPROVAL_MANUAL = "manual"
APPROVAL_AI = "ai"
APPROVAL_MODES = (APPROVAL_MANUAL, APPROVAL_AI)

EXPECTS_ANSWER = "answer"
EXPECTS_ACTION = "action"
EXPECTS_VALUES = (EXPECTS_ANSWER, EXPECTS_ACTION)

_RUN_ID_RE_LEN = 64


class BoardError(Exception):
    """白板结构非法、版本不支持或损坏。"""


def now_ms() -> int:
    return int(time.time() * 1000)


def new_run_id() -> str:
    return uuid.uuid4().hex[:16]


def normalize_task(raw: dict, ordinal: int) -> dict:
    """把 TaskIntake 的输出规整为白板任务结构（不含状态）。"""
    raw = raw if isinstance(raw, dict) else {}
    spans = raw.get("source_spans")
    if not isinstance(spans, list):
        spans = []
    targets = raw.get("targets")
    if not isinstance(targets, list):
        targets = []
    depends = raw.get("depends_on")
    if not isinstance(depends, list):
        depends = []
    expects = raw.get("expects")
    if expects not in EXPECTS_VALUES:
        expects = EXPECTS_ANSWER
    expected_writes = raw.get("expected_writes")
    if not isinstance(expected_writes, int) or isinstance(expected_writes, bool) \
            or expected_writes <= 0:
        expected_writes = None
    return {
        "step_id": str(raw.get("step_id") or f"s{ordinal + 1}"),
        "ordinal": ordinal,
        "title": str(raw.get("title") or "").strip(),
        "instruction": str(raw.get("instruction") or "").strip(),
        "expects": expects,
        "source_spans": [str(s) for s in spans if str(s).strip()],
        "targets": [str(t) for t in targets if str(t).strip()],
        "expected_writes": expected_writes,
        "depends_on": [int(d) for d in depends if isinstance(d, int) and not isinstance(d, bool)],
        "status": STATUS_PENDING,
        "result": "",
        "error": "",
        "tool_evidence": [],
        "updated_at": now_ms(),
    }


def create_board(run_id: str, session_id, request: str, tasks: list,
                 attachments=None) -> dict:
    """创建一块处于 running 状态的任务白板。"""
    normalized = [normalize_task(t, i) for i, t in enumerate(tasks or [])]
    attachment_names = []
    for item in attachments or []:
        name = item.get("name") if isinstance(item, dict) else item
        name = str(name or "").strip()
        if name:
            attachment_names.append(name)
    ts = now_ms()
    return {
        "schema_version": SCHEMA_VERSION,
        "run_id": run_id,
        "session_id": session_id or "",
        "request": request or "",
        "request_attachments": attachment_names,
        "status": RUN_RUNNING,
        "revision": 1,
        "current_step_id": None,
        "no_progress_count": 0,
        "tasks": normalized,
        "pending_input": None,
        "resume_cursor": None,
        "last_question": None,
        "approval_mode": APPROVAL_MANUAL,
        "created_at": ts,
        "updated_at": ts,
    }


def validate_board(board: dict) -> None:
    """校验白板结构；不合法时抛 BoardError（调用方据此把运行置为 failed）。"""
    if not isinstance(board, dict):
        raise BoardError("白板不是对象")
    if board.get("schema_version") not in _SUPPORTED_SCHEMA_VERSIONS:
        raise BoardError("白板版本不支持")
    if not isinstance(board.get("run_id"), str) or not board["run_id"]:
        raise BoardError("缺少 run_id")
    if board.get("status") not in RUN_STATUSES:
        raise BoardError("运行状态非法")
    if board.get("approval_mode") not in APPROVAL_MODES:
        raise BoardError("审批模式非法")
    pending = board.get("pending_input")
    if pending is not None:
        if not isinstance(pending, dict):
            raise BoardError("pending_input 非法")
        if not isinstance(pending.get("options", []), list):
            raise BoardError("pending_input.options 非法")
    if not isinstance(board.get("revision"), int) or board["revision"] < 1:
        raise BoardError("revision 非法")
    tasks = board.get("tasks")
    if not isinstance(tasks, list) or not tasks:
        raise BoardError("任务列表为空")
    seen = set()
    for i, t in enumerate(tasks):
        if not isinstance(t, dict):
            raise BoardError("任务项不是对象")
        sid = t.get("step_id")
        if not isinstance(sid, str) or not sid or sid in seen:
            raise BoardError("step_id 缺失或重复")
        seen.add(sid)
        if t.get("ordinal") != i:
            raise BoardError("任务顺序非法")
        if t.get("status") not in TASK_STATUSES:
            raise BoardError("任务状态非法")
        if t.get("expects") not in EXPECTS_VALUES:
            raise BoardError("任务 expects 非法")
        deps = t.get("depends_on")
        if not isinstance(deps, list) or any(
                not isinstance(d, int) or isinstance(d, bool) or d < 0 or d >= i for d in deps):
            raise BoardError("depends_on 非法")
        if not isinstance(t.get("tool_evidence"), list):
            raise BoardError("tool_evidence 非法")
    current = board.get("current_step_id")
    if current is not None and current not in seen:
        raise BoardError("current_step_id 非法")
    in_progress = [t["step_id"] for t in tasks if t["status"] == STATUS_IN_PROGRESS]
    if len(in_progress) > 1:
        raise BoardError("同时存在多个执行中任务")
    if in_progress and current != in_progress[0]:
        raise BoardError("current_step_id 与执行中任务不一致")


def board_dir(session_id: str, run_id: str) -> Path:
    return SESSION_FILES_DIR / str(session_id) / "tasks" / str(run_id)


def board_path(session_id: str, run_id: str) -> Path:
    return board_dir(session_id, run_id) / "run.json"


def save_board(board: dict, session_id) -> None:
    """原子落盘：先写同目录临时文件，再 os.replace 覆盖。"""
    if not session_id:
        return
    board["updated_at"] = now_ms()
    path = board_path(session_id, board["run_id"])
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".run.{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp")
    text = json.dumps(board, ensure_ascii=False, indent=2)
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def load_board(session_id: str, run_id: str):
    """读取白板；不存在返回 None，损坏抛 BoardError。"""
    path = board_path(session_id, run_id)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as e:
        raise BoardError(f"白板无法解析：{e}") from e
    # 旧版白板缺少确认流程字段：补齐默认值后按当前结构使用（下次写入升版）
    if isinstance(data, dict):
        data.setdefault("pending_input", None)
        data.setdefault("resume_cursor", None)
        data.setdefault("last_question", None)
        data.setdefault("approval_mode", APPROVAL_MANUAL)
        data.setdefault("request_attachments", [])
        if data.get("schema_version") in _SUPPORTED_SCHEMA_VERSIONS:
            data["schema_version"] = SCHEMA_VERSION
    validate_board(data)
    return data


def all_tasks_succeeded(board: dict) -> bool:
    """任务列表是否全部成功完成（用于完成后自动清空任务视图）。"""
    tasks = board.get("tasks") or []
    return bool(tasks) and all(t.get("status") == STATUS_COMPLETED for t in tasks)


# 用户手动清理任务列表时允许移除的任务状态：已终态且不会再被调度。
# 执行中/待执行任务禁止删除，避免与运行中的推进逻辑冲突。
DISMISSIBLE_STATUSES = (STATUS_COMPLETED, STATUS_FAILED, STATUS_BLOCKED)


def run_is_active(board: dict) -> bool:
    """运行是否仍在进行（执行中或等待用户确认），此时禁止手动删除任务。"""
    return board.get("status") in (RUN_RUNNING, RUN_WAITING_FOR_USER)


def dismiss_task(board: dict, step_id: str) -> bool:
    """把一条已终态任务标记为从任务列表移除（保留在白板中，供历史与上下文追溯）。

    只接受 ``completed`` / ``failed`` / ``blocked``；执行中、待执行任务不可删除。
    返回是否找到并允许该任务被移除（已标记过的同样返回 True，便于接口幂等）。
    """
    t = task_by_id(board, step_id)
    if not t or t.get("status") not in DISMISSIBLE_STATUSES:
        return False
    if not t.get("dismissed"):
        t["dismissed"] = True
        t["updated_at"] = now_ms()
    return True


def visible_snapshot(board: dict) -> dict:
    """前端展示用快照：剔除用户已手动删除的任务；全部删除时 ``tasks`` 为空。"""
    data = board_snapshot(board)
    data["tasks"] = [t for t in data.get("tasks") or [] if not t.get("dismissed")]
    return data


def find_active_run(session_id: str):
    """返回该会话当前 running 的白板；没有则返回最近一次运行；均无返回 None。

    最近一次运行的所有任务均成功完成时返回 None，让前端任务列表自动清空；
    只要存在失败/阻塞/停止/部分完成等情况，就保留整个列表供用户查看。
    """
    root = SESSION_FILES_DIR / str(session_id) / "tasks"
    if not root.is_dir():
        return None
    runs = []
    for child in root.iterdir():
        if not child.is_dir():
            continue
        try:
            b = load_board(session_id, child.name)
        except BoardError:
            continue
        if b:
            runs.append(b)
    if not runs:
        return None
    active = [b for b in runs
              if b.get("status") in (RUN_RUNNING, RUN_WAITING_FOR_USER)]
    if active:
        return sorted(active, key=lambda b: b.get("updated_at", 0))[-1]
    latest = sorted(runs, key=lambda b: b.get("updated_at", 0))[-1]
    if all_tasks_succeeded(latest):
        return None
    return latest


_INTERRUPT_REASON = "应用退出或异常中断，任务未完成，请重新发起"


def interrupt_board(board: dict, reason: str = _INTERRUPT_REASON) -> bool:
    """把仍处于 running 的白板置为终态 stopped，用于进程退出/异常后的对账兜底。

    - 只处理 ``status == RUN_RUNNING`` 的运行；``waiting_for_user`` 是合法的
      等待用户暂停态、以及已经终态的运行都不动，返回 ``False``。
    - 把当前 ``in_progress`` 任务标记为 ``failed`` 并写入原因，清除
      ``current_step_id``，使该运行不再被 ``find_active_run`` 当作活跃运行，
      也不会卡住本会话后续的新请求。
    返回是否对该白板做了变更。
    """
    if not isinstance(board, dict):
        return False
    if board.get("status") != RUN_RUNNING:
        return False
    for t in board.get("tasks") or []:
        if isinstance(t, dict) and t.get("status") == STATUS_IN_PROGRESS:
            t["status"] = STATUS_FAILED
            t["error"] = str(reason or _INTERRUPT_REASON)
            t["updated_at"] = now_ms()
    board["status"] = RUN_STOPPED
    board["current_step_id"] = None
    board["updated_at"] = now_ms()
    return True


def reconcile_orphaned_runs(root=None):
    """启动对账：扫描所有会话，把因进程退出残留为 running 的运行落为终态。

    进程（重新）启动时不存在仍在推进任务的 worker，因此任何 ``status == running``
    的 run 都属于上一进程的残留；``waiting_for_user`` 是合法暂停态，保留不动。
    损坏/半写入的 run.json 会被跳过，下次启动仍会被发现，不会越修越坏。

    ``root`` 默认为 ``SESSION_FILES_DIR``，传临时目录用于测试。
    返回被修正的 ``(session_id, run_id)`` 列表。
    """
    base = Path(root) if root is not None else SESSION_FILES_DIR
    fixed = []
    if not base.is_dir():
        return fixed
    for session_dir in base.iterdir():
        if not session_dir.is_dir():
            continue
        tasks_dir = session_dir / "tasks"
        if not tasks_dir.is_dir():
            continue
        for run_dir in tasks_dir.iterdir():
            if not run_dir.is_dir():
                continue
            path = run_dir / "run.json"
            if not path.is_file():
                continue
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                continue
            if not isinstance(data, dict) or data.get("status") != RUN_RUNNING:
                continue
            interrupt_board(data)
            try:
                validate_board(data)
            except BoardError:
                continue
            tmp = path.with_name(
                f".run.reconcile.{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp")
            try:
                tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2),
                               encoding="utf-8")
                os.replace(tmp, path)
            except Exception:
                if tmp.exists():
                    try:
                        tmp.unlink()
                    except Exception:
                        pass
                continue
            fixed.append((session_dir.name, data.get("run_id") or run_dir.name))
    return fixed


def board_snapshot(board: dict) -> dict:
    """返回给前端的只读快照（深拷贝，避免外部修改内部状态）。"""
    return json.loads(json.dumps(board, ensure_ascii=False))


def task_by_id(board: dict, step_id: str):
    for t in board.get("tasks") or []:
        if t.get("step_id") == step_id:
            return t
    return None


def current_task(board: dict):
    sid = board.get("current_step_id")
    return task_by_id(board, sid) if sid else None


def _dep_status(board: dict, task: dict):
    """返回依赖任务的状态列表。"""
    tasks = board.get("tasks") or []
    out = []
    for d in task.get("depends_on") or []:
        if 0 <= d < len(tasks):
            out.append(tasks[d].get("status"))
        else:
            out.append(STATUS_FAILED)
    return out


def mark_blocked_dependents(board: dict) -> int:
    """把直接或间接依赖失败/阻塞任务的 pending 任务标为 blocked，返回变更数。"""
    changed = 0
    tasks = board.get("tasks") or []
    # 依赖只能指向更早任务，按顺序单遍即可传播阻塞
    for i, t in enumerate(tasks):
        if t.get("status") != STATUS_PENDING:
            continue
        deps = _dep_status(board, t)
        if any(s in (STATUS_FAILED, STATUS_BLOCKED) for s in deps):
            t["status"] = STATUS_BLOCKED
            t["error"] = "依赖任务未成功完成，已阻塞"
            t["updated_at"] = now_ms()
            changed += 1
    return changed


def next_executable(board: dict):
    """取第一个可执行的 pending 任务（依赖均已完成），无则返回 None。"""
    tasks = board.get("tasks") or []
    for t in tasks:
        if t.get("status") != STATUS_PENDING:
            continue
        deps = _dep_status(board, t)
        if all(s == STATUS_COMPLETED for s in deps):
            return t
    return None


def all_terminal(board: dict) -> bool:
    return all(t.get("status") in (STATUS_COMPLETED, STATUS_FAILED, STATUS_BLOCKED)
               for t in board.get("tasks") or [])


def compute_run_status(board: dict) -> str:
    """按任务终态计算运行状态（仅在所有任务均已终态时调用）。"""
    tasks = board.get("tasks") or []
    if not tasks:
        return RUN_COMPLETED_WITH_ERRORS
    statuses = [t.get("status") for t in tasks]
    if all(s == STATUS_COMPLETED for s in statuses):
        return RUN_COMPLETED
    return RUN_COMPLETED_WITH_ERRORS


_STATUS_PREFIX = {
    STATUS_COMPLETED: "[完成]",
    STATUS_FAILED: "[失败]",
    STATUS_BLOCKED: "[阻塞]",
    STATUS_PENDING: "[待执行]",
    STATUS_IN_PROGRESS: "[执行中]",
}

_STATUS_LABEL = {
    STATUS_COMPLETED: "已完成",
    STATUS_FAILED: "失败",
    STATUS_BLOCKED: "阻塞",
    STATUS_PENDING: "待执行",
    STATUS_IN_PROGRESS: "执行中",
}


def board_compact_text(board: dict) -> str:
    """生成注入模型上下文的紧凑任务白板。"""
    lines = ["【任务白板】"]
    for t in board.get("tasks") or []:
        n = t.get("ordinal", 0) + 1
        label = _STATUS_LABEL.get(t.get("status"), t.get("status"))
        extra = ""
        if t.get("status") == STATUS_COMPLETED and t.get("result"):
            extra = f" —— 结果：{_one_line(t['result'])}"
        elif t.get("status") in (STATUS_FAILED, STATUS_BLOCKED) and t.get("error"):
            extra = f" —— 原因：{_one_line(t['error'])}"
        lines.append(f"{n}. [{label}] {t.get('title', '')}"
                     f"（step_id: {t.get('step_id')}）{extra}")
    pending = board.get("pending_input")
    if isinstance(pending, dict):
        lines.append(f"【等待用户确认】{pending.get('title') or pending.get('question', '')}")
    return "\n".join(lines)


def _one_line(text: str, limit: int = 160) -> str:
    s = " ".join(str(text or "").split())
    return s[:limit] + ("…" if len(s) > limit else "")


def build_final_answer(board: dict) -> str:
    """服务端按白板生成逐项最终回答。"""
    tasks = board.get("tasks") or []
    total = len(tasks)
    ok = sum(1 for t in tasks if t.get("status") == STATUS_COMPLETED)
    failed = sum(1 for t in tasks if t.get("status") == STATUS_FAILED)
    blocked = sum(1 for t in tasks if t.get("status") == STATUS_BLOCKED)
    if total and ok == total:
        header = f"全部 {total} 个任务已完成："
    elif failed or blocked:
        header = (f"任务执行结果：共 {total} 项，成功 {ok} 项，"
                  f"失败 {failed} 项，阻塞 {blocked} 项。")
    else:
        header = f"任务执行结果：共 {total} 项，成功 {ok} 项。"
    lines = [header]
    for t in tasks:
        n = t.get("ordinal", 0) + 1
        prefix = _STATUS_PREFIX.get(t.get("status"), "[未知]")
        title = t.get("title") or f"任务 {n}"
        if t.get("status") == STATUS_COMPLETED:
            # 回答型任务的 result 就是交付内容，保留原文与换行、不截断；
            # 动作型任务的结果只是完成情况摘要，压成一行并限长。
            if t.get("expects") == EXPECTS_ANSWER:
                body = str(t.get("result") or "").strip() or "已完成"
            else:
                body = _one_line(t.get("result") or "已完成", 300)
        elif t.get("status") == STATUS_FAILED:
            body = _one_line(t.get("error") or "执行失败", 300)
        elif t.get("status") == STATUS_BLOCKED:
            body = _one_line(t.get("error") or "依赖任务未成功完成，未执行", 300)
        elif t.get("status") == STATUS_IN_PROGRESS:
            body = "本轮结束时仍在执行，结果未确认"
        else:
            body = "未执行"
        lines.append(f"{prefix} {n}. {title}：{body}")
    return "\n".join(lines)
