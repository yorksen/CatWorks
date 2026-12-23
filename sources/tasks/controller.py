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
"""controller.py — 监督执行循环、结束门禁与唯一任务工具 write_todos。"""

import contextvars
import difflib
import re

from langchain_core.tools import tool

from . import approval as apmod
from . import board as bd
from . import question as qmod

# 当前请求的活动控制器：write_todos 工具据此更新白板。
# 与 agent_context 一样用 contextvars，按请求隔离、多会话并发互不污染。
_active_controller = contextvars.ContextVar("task_controller", default=None)

PASS_SAFETY_LIMIT = 30
MAX_NO_PROGRESS = 2
# 同一 pass 内 write_todos 连续以相同错误被拒的上限：达到即结束本轮，避免死循环
MAX_IDENTICAL_REJECTS = 3

# 只读检索类工具即使列在写工具表中也不能作为任务完成证据
_READ_ONLY_EVIDENCE_TOOLS = {"search_images"}

# result 中出现这些词说明它只是在指代正文（如「方案已在上方给出」），不是答案本身
_POINTER_SUMMARY_MARKS = ("上方", "上面", "正文", "见上", "以上", "如下", "下面", "以下", "前面")


def set_active_controller(ctl):
    _active_controller.set(ctl)


def get_active_controller():
    return _active_controller.get()


def _result_failed(out: str) -> bool:
    s = (out or "").strip()
    if not s:
        return True
    head = s[:30]
    return (s.startswith("错误") or s.startswith("无操作")
            or s.startswith("未找到") or s.startswith("未搜索到")
            or "失败：" in head or "失败:" in head)


def _norm_path(text: str) -> str:
    return str(text or "").replace("\\", "/").strip().lower()


# 文件名主名末尾的括号装饰（风格、序号、版本、备注等）不改变产物身份：
# 白板 targets 在任务分解时通常只写主名，实际产物可能按当前 AGENTS.md 的命名约定
# 追加装饰（如 `a_调色(柯达).mp4`），同名自动避让也会加 ` (1)`。若按逐字覆盖强校验，
# 真实成功会被误判为未完成，驱动模型对同一产物反复重做。因此覆盖校验对
# `()`、`（）`、`[]`、`【】` 装饰一律不敏感，与具体命名约定无关；
# 词干本身不同（如 `片段.mp4` 对 `片段_调色.mp4`）仍不得判覆盖。
_PAREN_DECORATION_RE = re.compile(r"\s*[(（\[【][^)）\]】]*[)）\]】]")


def _base_covered(base: str, normalized_text: str) -> bool:
    """文件名覆盖：逐字命中，或仅差主名末尾的括号装饰（双向等价）。"""
    if base in normalized_text:
        return True
    stem, dot, ext = base.rpartition(".")
    if not dot:
        stem, ext = base, ""
    stem = _PAREN_DECORATION_RE.sub("", stem).strip()
    if not stem:
        return False
    pattern = (re.escape(stem) + r"(?:\s*[(（\[【][^)）\]】]*[)）\]】])*"
               + re.escape(dot + ext))
    return bool(re.search(pattern, normalized_text))


def _target_covered(target: str, texts: list) -> bool:
    """目标是否被证据文本覆盖；相对/绝对路径允许互为后缀。"""
    t = _norm_path(target)
    if not t:
        return True
    base = t.rsplit("/", 1)[-1]
    for text in texts:
        s = _norm_path(text)
        if not s:
            continue
        if t in s:
            return True
        if base and _base_covered(base, s):
            return True
    return False


# 具体目标：带路径分隔符，或以 .扩展名 结尾（如 out/a.md、小橘的窝.txt）。
# 只有这类目标才会被工具输出原样回显，因而能做逐字覆盖校验。
# 「资产目录」「资产文件」「内容」等抽象类别词不会出现在任何工具输出里，
# 强制逐字覆盖会让真实成功的写操作永远无法推进任务（run faef79c2 场景）。
_CONCRETE_TARGET_RE = re.compile(r"[\\/]|\.[A-Za-z0-9]{1,6}$")


def _looks_like_concrete_target(target: str) -> bool:
    """目标是否为具体路径/带扩展名文件名：只有这类目标才要求工具输出逐字覆盖。"""
    t = str(target or "").strip()
    return bool(t) and bool(_CONCRETE_TARGET_RE.search(t))


# 资产根的概念别名：模型分解 targets 时常把资产根当成路径前缀，写成「资产目录/新文件夹」
# 「会话资产目录/...」等。但资产根不是真实子目录，工具输出（如「已创建目录：小橘的窝」）
# 也从不原样回显该前缀，导致这类 target 对「逐字覆盖」永远不可满足，任务反复被拒后失败、
# 后续任务被阻塞（run 906e124f 场景）。覆盖校验前剥离开头的这类前缀，还原为资产根内的
# 真实相对路径后再判定具体/覆盖。
_ASSET_ROOT_PREFIXES = (
    "资产目录", "会话资产目录", "当前资产目录", "资产根目录", "根目录",
)


def _strip_asset_root_prefix(target: str) -> str:
    """剥离开头的资产根概念前缀（如「资产目录/新文件夹」→「新文件夹」）。

    恰好等于根别名本身（如「资产目录」）时返回空串，交由上层按「无具体目标」处理。
    """
    t = str(target or "").strip()
    norm = t.replace("\\", "/")
    for alias in _ASSET_ROOT_PREFIXES:
        if norm.startswith(alias + "/"):
            return t[len(alias):].lstrip("/\\")
        if norm == alias:
            return ""
    return t


@tool
def write_todos(todos: list) -> str:
    """更新任务白板。一次提交完整任务列表（所有 step_id 都必须出现），整表替换。

    todos 形如：
      [{"step_id":"s1","status":"completed","result":"已完成内容摘要"},
       {"step_id":"s2","status":"pending"}]
    只有当前执行中的任务可以变为 completed 或 failed；未来任务保持 pending。
    completed 必须提供非空 result，failed 必须提供非空 error。
    回答型任务的 result 必须是交付给用户的完整答案正文（保留换行），
    不能只写「已完成/已生成」等摘要，也不能复述任务要求。
    工具只更新白板，不交付最终答案。
    """
    ctl = get_active_controller()
    if ctl is None:
        return "错误：当前没有任务白板，write_todos 不可用"
    ok, msg = ctl.apply_todos(todos)
    return msg if ok else ("错误：" + msg)


@tool
def ask_user(question_type: str, question: str, options: list = None,
             allow_free_text: bool = True) -> str:
    """需要用户做决定时提出一个结构化确认问题，并暂停当前任务等待答复。

    question_type：
      - "yes_no"：是否继续/是否执行，固定「是 / 否」；
      - "choice"：在 2-6 个方案中选择，options 传方案文本数组；
      - "open"：需要用户补充文字，无可枚举选项。
    question：给用户看的完整问题，不超过 200 字。
    一次只允许一个待确认问题；调用后当前 pass 立即结束。
    不要用它询问可以通过工具或已有信息自行确认的事情。
    """
    ctl = get_active_controller()
    if ctl is None:
        return "错误：当前没有任务白板，ask_user 不可用"
    ok, msg = ctl.ask_question(question_type, question, options,
                               allow_free_text=allow_free_text)
    return msg if ok else ("错误：" + msg)


class TaskController:
    def __init__(self, board: dict, session_id, write_domains: dict = None,
                 approval_mode: str = None, approval_mode_provider=None,
                 resume_note: str = ""):
        bd.validate_board(board)
        self.board = board
        self.session_id = session_id
        self.write_domains = dict(write_domains or {})
        mode = approval_mode or board.get("approval_mode") or bd.APPROVAL_MANUAL
        self.approval_mode = mode if mode in bd.APPROVAL_MODES else bd.APPROVAL_MANUAL
        self._approval_mode_provider = approval_mode_provider
        self.resume_note = resume_note or ""
        self._pass_candidate = ""
        self._pass_error = ""
        self._pass_evidence_start = 0
        self._last_completed = None
        self.reject_exhausted = False
        self._reject_counts = {}
        self.accepted_this_pass = False
        self.question_asked = False
        self.pass_count = 0

    # ---------------------------------------------------------------- 持久化

    def _persist(self, bump=True):
        if bump:
            self.board["revision"] = int(self.board.get("revision") or 1) + 1
        try:
            bd.save_board(self.board, self.session_id)
        except Exception:
            # 落盘失败不阻断执行，下一次状态变化会再次尝试
            pass

    def snapshot(self):
        return bd.board_snapshot(self.board)

    @property
    def status(self):
        return self.board.get("status")

    def current(self):
        return bd.current_task(self.board)

    # ---------------------------------------------------------------- 待确认问题

    def _question_mode(self) -> str:
        """问题产生时读取当前审批模式：支持运行中切换只影响之后的问题。"""
        if callable(self._approval_mode_provider):
            try:
                mode = self._approval_mode_provider()
            except Exception:
                mode = None
            if mode in bd.APPROVAL_MODES:
                return mode
        return self.approval_mode

    def _fill_question_context(self, entry: dict) -> dict:
        cur = self.current()
        entry["step_id"] = cur["step_id"] if cur else ""
        entry["approval_mode"] = self._question_mode()
        risk, reason = apmod.prefilter_risk(
            entry.get("question", ""), cur, self.board.get("request") or "")
        entry["risk"] = risk
        entry["risk_reason"] = reason
        return entry

    def _set_pending(self, entry: dict):
        """写入待确认问题并进入等待状态（当前任务保持 in_progress）。"""
        self.board["pending_input"] = entry
        self.board["resume_cursor"] = {
            "pass_index": self.pass_count,
            "current_step_id": self.board.get("current_step_id"),
            "no_progress_count": int(self.board.get("no_progress_count") or 0),
        }
        self.board["status"] = bd.RUN_WAITING_FOR_USER
        self.question_asked = True
        self._persist()

    def ask_question(self, question_type: str, question: str, options=None,
                     allow_free_text: bool = True):
        """模型通过 ask_user 提出的问题；返回 (ok, message)。"""
        if self.board.get("pending_input"):
            return False, "已有待确认问题，请等待用户答复"
        cur = self.current()
        if cur is None:
            return False, "当前没有执行中的任务"
        entry, err = qmod.normalize_question(
            question_type, question, options, allow_free_text=allow_free_text)
        if err:
            return False, err
        entry["source"] = "tool"
        self._fill_question_context(entry)
        self._set_pending(entry)
        return True, "已向用户提出确认问题，当前 pass 结束；等待答复后继续。"

    def enter_waiting(self):
        """确保运行处于等待状态并落盘。"""
        if not self.board.get("pending_input"):
            return self.board.get("status")
        self.board["status"] = bd.RUN_WAITING_FOR_USER
        self.question_asked = True
        self._persist()
        return self.board["status"]

    def _resolve_pending(self, answer: dict, source: str) -> dict:
        q = dict(self.board.get("pending_input") or {})
        q["answer"] = dict(answer or {}, source=source,
                           decided_at=bd.now_ms())
        self.board["last_question"] = q
        self.board["pending_input"] = None
        self.board["resume_cursor"] = None
        self.board["status"] = bd.RUN_RUNNING
        self.question_asked = False
        self._persist()
        return q

    def accept_answer(self, option_id: str = "", text: str = "", source: str = "user"):
        """接收用户答复并恢复到运行状态；返回 (answer, error)。"""
        q = self.board.get("pending_input")
        if not isinstance(q, dict):
            return None, "当前没有待确认问题"
        answer, err = qmod.validate_answer(q, option_id, text)
        if err:
            return None, err
        q = self._resolve_pending(answer, source)
        brief = qmod.answer_brief(q, answer)
        label = "用户答复" if source == "user" else "用户选择"
        self.resume_note = f"【{label}】{brief}"
        return answer, ""

    def resolve_ai(self, decision: dict):
        """AI 审批裁决通过后清除等待并继续；返回 (ok, message)。"""
        q = self.board.get("pending_input")
        if not isinstance(q, dict):
            return False, "当前没有待确认问题"
        if decision.get("needs_human"):
            return False, decision.get("reason") or "该问题需要人工确认"
        answer = {
            "option_id": str(decision.get("option_id") or ""),
            "text": "",
            "answer": str(decision.get("answer") or ""),
        }
        q = dict(q)
        q["ai_decision"] = {
            "option_id": answer["option_id"],
            "answer": answer["answer"],
            "reason": str(decision.get("reason") or ""),
            "risk": decision.get("risk", q.get("risk", "normal")),
            "decided_at": bd.now_ms(),
        }
        self.board["pending_input"] = q
        q = self._resolve_pending(answer, "ai")
        self.resume_note = (f"【AI 审批选择】{answer['answer']}"
                            f"（理由：{decision.get('reason') or '按原请求继续'}）")
        return True, qmod.answer_brief(q, answer)

    # ---------------------------------------------------------------- 循环推进

    def start_pass(self):
        """开始一个 pass：必要时选出当前任务并置为 in_progress。

        返回当前任务 dict；没有可执行任务时返回 None。
        """
        self.accepted_this_pass = False
        self.question_asked = False
        self._pass_candidate = ""
        self._pass_error = ""
        self._last_completed = None
        self.reject_exhausted = False
        self._reject_counts = {}
        self.board["no_progress_count"] = int(self.board.get("no_progress_count") or 0)
        cur = self.current()
        if cur is not None:
            self._pass_evidence_start = len(cur.get("tool_evidence") or [])
            return cur
        # 先把依赖失败的 pending 任务标为 blocked，再选可执行任务
        changed = bd.mark_blocked_dependents(self.board)
        nxt = bd.next_executable(self.board)
        if nxt is None:
            if changed:
                self._persist()
            return None
        nxt["status"] = bd.STATUS_IN_PROGRESS
        nxt["updated_at"] = bd.now_ms()
        self.board["current_step_id"] = nxt["step_id"]
        self.board["no_progress_count"] = 0
        self._pass_evidence_start = len(nxt.get("tool_evidence") or [])
        self.pass_count += 1
        self._persist()
        return nxt

    def record_tool_evidence(self, name: str, output: str):
        """记录当前任务内真实成功的写工具证据。"""
        cur = self.current()
        if cur is None:
            return
        if name in _READ_ONLY_EVIDENCE_TOOLS:
            return
        domain = self.write_domains.get(name)
        if not domain:
            return
        out = "" if output is None else str(output)
        if _result_failed(out):
            return
        cur.setdefault("tool_evidence", []).append({
            "tool": name,
            "domain": domain,
            "text": out[:2000],
            "at": bd.now_ms(),
        })
        cur["updated_at"] = bd.now_ms()

    def note_pass(self, candidate: str, error: str = ""):
        """由 _stream_once 在一个 pass 结束时写入候选回答或异常。"""
        self._pass_candidate = candidate or ""
        self._pass_error = error or ""

    def finish_pass(self):
        """根据当前 pass 结果推进：返回 'advance' / 'continue' / 'failed' / 'error' / 'waiting'。"""
        if self._pass_error:
            return "error"
        if self.question_asked:
            # ask_user 调用后当前 pass 立即关闭，问题已写入 pending_input
            self.enter_waiting()
            return "waiting"
        if self.accepted_this_pass:
            self._absorb_pass_answer()
            return "advance"
        if self.reject_exhausted:
            # 同一错误连续被拒：不再继续无效重试。回答型任务若本轮已有正文，
            # 直接收编为结果；其余情况如实标记失败并继续后续独立任务。
            cur = self.current()
            if cur is not None:
                candidate = str(self._pass_candidate or "").strip()
                if cur.get("expects") == bd.EXPECTS_ANSWER and candidate:
                    self._complete_current(cur, candidate)
                    return "advance"
                self._fail_current(cur, "连续多次提交无效的任务更新，已停止重试")
                return "failed"
        cur = self.current()
        if cur is None:
            return "advance"
        # 答复型任务兜底：本 pass 以非空候选回答结束 → 收编为任务结果
        if cur.get("expects") == bd.EXPECTS_ANSWER and self._pass_candidate.strip():
            detected = qmod.detect_question(self._pass_candidate.strip())
            if detected:
                entry, err = qmod.normalize_question(
                    detected.get("question_type"), detected.get("question"),
                    detected.get("options"))
                if entry:
                    entry["source"] = "text"
                    self._fill_question_context(entry)
                    self._set_pending(entry)
                    return "waiting"
            self._complete_current(cur, self._pass_candidate.strip())
            return "advance"
        evidence = cur.get("tool_evidence") or []
        if cur.get("expects") == bd.EXPECTS_ACTION and len(evidence) > self._pass_evidence_start:
            # 动作任务产生了新的真实写证据：继续当前任务（由模型继续推进）
            self.board["no_progress_count"] = 0
            self._persist()
            return "continue"
        self.board["no_progress_count"] = int(self.board.get("no_progress_count") or 0) + 1
        if self.board["no_progress_count"] >= MAX_NO_PROGRESS:
            self._fail_current(cur, "连续两次未产生有效进展")
            return "failed"
        self._persist()
        return "continue"

    def _complete_current(self, task: dict, result: str):
        task["status"] = bd.STATUS_COMPLETED
        task["result"] = str(result or "").strip()
        task["error"] = ""
        task["updated_at"] = bd.now_ms()
        self.board["current_step_id"] = None
        self.board["no_progress_count"] = 0
        self._persist()

    def _fail_current(self, task: dict, reason: str):
        task["status"] = bd.STATUS_FAILED
        task["error"] = str(reason or "执行失败")
        task["updated_at"] = bd.now_ms()
        self.board["current_step_id"] = None
        self.board["no_progress_count"] = 0
        bd.mark_blocked_dependents(self.board)
        self._persist()

    # ---------------------------------------------------------------- write_todos

    def apply_todos(self, todos):
        """校验并应用一次 write_todos；返回 (ok, message)。

        同一错误连续出现多次说明模型已陷入无效重试，立即标记结束本轮，
        避免在一轮内反复调用 write_todos 直至步数上限。
        """
        ok, msg = self._apply_todos(todos)
        if ok:
            self._reject_counts = {}
            return ok, msg
        # 按错误类别计数（去掉动态内容），同一类错误反复出现即判定为无效重试
        sig = str(msg).split("：", 1)[0][:40]
        count = self._reject_counts.get(sig, 0) + 1
        self._reject_counts[sig] = count
        if count >= MAX_IDENTICAL_REJECTS:
            self.reject_exhausted = True
            return False, (msg + "\n【停止重试】同一错误已反复出现，本轮结束；"
                           "请不要再用相同方式调用 write_todos。")
        return ok, msg

    def _apply_todos(self, todos):
        """校验并应用一次 write_todos；返回 (ok, message)。"""
        if not isinstance(todos, list):
            return False, "todos 必须是数组"
        cur = self.current()
        board_tasks = self.board.get("tasks") or []
        board_ids = [t["step_id"] for t in board_tasks]
        incoming = {}
        for item in todos:
            if not isinstance(item, dict):
                return False, "todos 中的每一项都必须是对象"
            sid = str(item.get("step_id") or "").strip()
            if sid not in board_ids:
                # 模型常按白板序号写 "1" 而漏掉前缀：等价换算为 "s1"，
                # 否则会被整表拒绝，导致「完成写不进去 → 重做任务」。
                if "s" + sid in board_ids:
                    sid = "s" + sid
                else:
                    return False, (f"未知的 step_id：{sid}；"
                                   f"可用：{'、'.join(board_ids)}")
            if sid in incoming:
                return False, f"step_id 重复：{sid}"
            incoming[sid] = item
        if set(incoming) != set(board_ids):
            return False, "必须一次提交完整任务列表，step_id 集合需与白板完全一致"
        if cur is None:
            return False, "当前没有执行中的任务"

        # 只允许当前任务发生一次 completed / failed 转换
        transitions = []
        for t in board_tasks:
            item = incoming[t["step_id"]]
            st = item.get("status")
            if st not in (bd.STATUS_PENDING, bd.STATUS_IN_PROGRESS,
                          bd.STATUS_COMPLETED, bd.STATUS_FAILED):
                return False, "模型不得填写 blocked 状态"
            if t["step_id"] == cur["step_id"]:
                if st == bd.STATUS_PENDING:
                    return False, "当前任务不能回退为 pending"
                if st in (bd.STATUS_COMPLETED, bd.STATUS_FAILED):
                    transitions.append((t, item, st))
            else:
                if t.get("status") in (bd.STATUS_COMPLETED, bd.STATUS_FAILED, bd.STATUS_BLOCKED):
                    if st != t.get("status"):
                        return False, "已完成/失败/阻塞的任务不能修改状态"
                elif st != bd.STATUS_PENDING:
                    return False, f"未来任务 {t['step_id']} 只能保持 pending"
        if not transitions:
            return False, "未提交当前任务的完成或失败结果"
        if len(transitions) > 1:
            return False, "一次调用最多推进当前一项，不能批量完成"

        task, item, st = transitions[0]
        if st == bd.STATUS_COMPLETED:
            result = str(item.get("result") or "").strip()
            if not result:
                return False, "completed 必须提供非空 result"
            err = (self._answer_content_error(task, result)
                   or self._action_evidence_error(task))
            if err:
                return False, err
            task["status"] = bd.STATUS_COMPLETED
            task["result"] = result
            task["error"] = ""
            self._last_completed = task
        else:
            error = str(item.get("error") or "").strip()
            if not error:
                return False, "failed 必须提供非空 error"
            task["status"] = bd.STATUS_FAILED
            task["error"] = error
        task["updated_at"] = bd.now_ms()
        self.board["current_step_id"] = None
        self.board["no_progress_count"] = 0
        bd.mark_blocked_dependents(self.board)
        self.accepted_this_pass = True
        self._persist()
        return True, "已更新任务白板。\n" + self.tool_message()

    def _absorb_pass_answer(self):
        """回答型任务经 write_todos 完成时，用本 pass 正文中的完整答案覆盖摘要式 result。

        模型常在正文写出完整答案，却只在 result 里写「已在上面给出」这类指代摘要；
        前端收尾会清空过程正文、只展示 result，导致用户看不到答案。正文明显更完整时
        以正文为准。
        """
        task = self._last_completed
        if not task or task.get("status") != bd.STATUS_COMPLETED:
            return
        if task.get("expects") != bd.EXPECTS_ANSWER:
            return
        candidate = str(self._pass_candidate or "").strip()
        result = str(task.get("result") or "").strip()
        if not candidate or len(candidate) <= len(result):
            return
        pointer = any(k in result for k in _POINTER_SUMMARY_MARKS)
        if pointer or len(candidate) >= len(result) * 1.5:
            task["result"] = candidate
            task["updated_at"] = bd.now_ms()
            self._persist()

    def _answer_content_error(self, task: dict, result: str) -> str:
        """回答型任务的内容门禁：result 必须是真实交付内容，而非任务要求的复述。

        弱模型常把「已完成+任务要求」写进 result，导致最终回答只有一句复述、
        看不到任何答案；这里拒绝这类提交，迫使模型给出完整正文。
        """
        if task.get("expects") != bd.EXPECTS_ANSWER:
            return ""
        body = " ".join(str(result or "").split())
        if not body:
            return ""
        for ref in (task.get("title") or "", task.get("instruction") or ""):
            ref = " ".join(str(ref).split())
            if not ref:
                continue
            if body == ref:
                return ("回答型任务的 result 必须写交付给用户的完整答案，"
                        "不能复述任务要求")
            if len(body) <= len(ref) * 3 and difflib.SequenceMatcher(
                    None, body, ref).ratio() >= 0.8:
                return ("回答型任务的 result 只是复述任务要求，缺少实际答案；"
                        "请先在正文给出完整答案，再把完整答案原文写入 result")
        return ""

    def _action_evidence_error(self, task: dict) -> str:
        """动作任务完成前的真实写证据校验；返回错误串，通过返回空串。"""
        if task.get("expects") != bd.EXPECTS_ACTION:
            return ""
        evidence = task.get("tool_evidence") or []
        if not evidence:
            return "动作任务缺少真实的成功写工具结果，不能标记为 completed"
        texts = [e.get("text", "") for e in evidence]
        raw_targets = [t for t in (task.get("targets") or []) if str(t).strip()]
        # 逐字覆盖只对具体目标（路径/带扩展名文件）生效：这类目标会被工具输出原样回显，
        # 能可靠判断是否写到了正确位置。抽象类别目标（如「资产目录」「资产文件」）不会
        # 出现在任何工具输出里，强制校验会让真实成功的写操作永远无法完成任务，故对它们
        # 只以「证据存在 + 证据数达标」作为门禁。
        # 先剥离模型常误加的资产根概念前缀（「资产目录/新文件夹」→「新文件夹」）：该前缀
        # 不是真实子目录、工具也从不原样回显，不剥离会使逐字覆盖恒为失败、任务死锁。
        targets = [t for t in (_strip_asset_root_prefix(t) for t in raw_targets)
                   if str(t).strip()]
        concrete = [t for t in targets if _looks_like_concrete_target(t)]
        missing = [t for t in concrete if not _target_covered(t, texts)]
        if missing:
            # 附带已采集证据，让模型看到「实际写了什么 vs 目标要什么」，避免盲重试；
            # 错误前缀保持不变，不影响相同错误的死循环检测签名。
            ev_preview = "；".join(s for s in texts if s)[:120]
            return ("以下目标尚无成功写工具证据覆盖：" + "、".join(missing[:5])
                    + "\n当前已记录的写工具结果：" + (ev_preview or "（无）")
                    + "；请让实际创建的路径/文件名与目标一致（目标若以「资产目录/」"
                      "开头请去掉该前缀，资产根不是子目录）")
        expected = task.get("expected_writes")
        if not isinstance(expected, int) or expected <= 0:
            expected = len(targets) if targets else 1
        if len(evidence) < expected:
            return (f"成功写工具证据数量不足：需要至少 {expected} 条，"
                    f"当前 {len(evidence)} 条")
        return ""

    def tool_message(self) -> str:
        """工具返回的白板摘要与下一任务指令。"""
        parts = [bd.board_compact_text(self.board)]
        nxt = bd.next_executable(self.board)
        if nxt is not None:
            parts.append(f"【下一任务】第 {nxt['ordinal'] + 1} 项：{nxt['title']}\n"
                         f"【指令】{nxt['instruction']}")
        else:
            parts.append("【下一任务】无；所有可执行任务均已处理。")
        return "\n\n".join(parts)

    # ---------------------------------------------------------------- 收尾

    def finalize(self, status: str = None) -> str:
        """确定运行终态并落盘，返回状态。"""
        if status:
            self.board["status"] = status
        else:
            self.board["status"] = bd.compute_run_status(self.board)
        self.board["current_step_id"] = None
        self._persist()
        return self.board["status"]

    def stop(self):
        self.board["status"] = bd.RUN_STOPPED
        self.board["current_step_id"] = None
        self._persist()
        return self.board["status"]

    def interrupt_orphan(self):
        """进程退出/生成器异常关闭的兜底：running → stopped 并落盘。

        只在运行仍为 running 时生效；waiting_for_user 与已终态运行不动，
        避免把合法的「等待用户」暂停态误收尾。供 _stream_task_run 的 finally 调用。
        """
        if self.board.get("status") == bd.RUN_RUNNING:
            bd.interrupt_board(self.board)
            self._persist()

    def final_answer(self) -> str:
        return bd.build_final_answer(self.board)


# 任务模式新增的 Agent 工具；direct 模式不注册
TASK_TOOLS = [write_todos, ask_user]
