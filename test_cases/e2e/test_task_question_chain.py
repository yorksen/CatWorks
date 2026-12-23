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
"""e2e：任务确认问题与人工/AI 审批链路（AC-1 至 AC-10）。

真实走 /api/ask/stream、任务白板落盘、/api/tasks/active 与
/api/tasks/runs/{run_id}/answer；仅替换模型 agent 为确定性脚本替身。
"""

import io
import json
import threading
from types import SimpleNamespace
from urllib.parse import urlparse

import pytest

from sources.tasks import board as bd
from sources.tasks import controller as task_controller_mod
from sources.webui.api_ask import AskApiMixin
from sources.webui.api_tasks import TasksApiMixin


def _model_event(content=""):
    msg = SimpleNamespace(type="ai", content=content, tool_calls=None,
                          invalid_tool_calls=[], usage_metadata=None,
                          response_metadata={})
    return {"event": "on_chat_model_end", "data": {"output": msg}, "name": "model"}


def _tool_start(name, rid="r1"):
    return {"event": "on_tool_start", "name": name, "data": {"input": {}}, "run_id": rid}


def _tool_end(name, out, rid="r1"):
    return {"event": "on_tool_end", "name": name,
            "data": {"output": SimpleNamespace(content=out)}, "run_id": rid}


class _ScriptedAgent:
    def __init__(self, scripts):
        self.scripts = list(scripts)

    def astream_events(self, payload, version=None, config=None):
        script = self.scripts.pop(0)

        async def _gen():
            for ev in script():
                yield ev

        return _gen()


class _Handler(AskApiMixin, TasksApiMixin):
    def __init__(self):
        self.path = "/"
        self.headers = {"Content-Type": "application/json"}
        self.wfile = io.BytesIO()
        self.responses = []
        self.status = None
        self.headers_sent = []

    def _send_json(self, obj, status=200):
        self.responses.append((obj, status))

    def send_response(self, code):
        self.status = code

    def send_header(self, key, value):
        self.headers_sent.append((key, value))

    def end_headers(self):
        pass

    def post(self, path, payload):
        self.path = path
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        if self._route_post_ask(path, body):
            return self
        raise AssertionError("未命中 POST 路由")

    def get(self, path):
        self.path = path
        p = urlparse(path).path
        if self._route_get_tasks(p):
            return self
        raise AssertionError("未命中 GET 路由")


def _parse_sse(raw):
    events = []
    for block in raw.decode("utf-8").split("\n\n"):
        block = block.strip()
        if block.startswith("data: "):
            events.append(json.loads(block[6:]))
    return events


@pytest.fixture()
def completion_capture(monkeypatch):
    from sources.webui import completion_notifications as cn

    calls = []
    notified = threading.Event()

    class Service:
        def notify(self, title, body, key):
            calls.append({"title": title, "body": body, "key": key})
            notified.set()
            return True

    cn.set_notification_service(Service())
    monkeypatch.setattr(cn, "load_session_prefs",
                        lambda sid: {"completionNotify": True})
    yield calls, notified
    cn.set_notification_service(None)


def _ask_script(question="是否继续生成？", qtype="yes_no", options=None):
    def script():
        ctl = task_controller_mod.get_active_controller()
        ok, msg = ctl.ask_question(qtype, question, options)
        assert ok, msg
        return [_tool_start("ask_user"), _tool_end("ask_user", "已提出确认问题"),
                _model_event("")]
    return script


def _install_agent(monkeypatch, scripts):
    from sources.agents import react_agent as ra

    agent = _ScriptedAgent(scripts)
    monkeypatch.setattr(
        ra, "get_agent",
        lambda web_search=False, mode="auto", level="off", extra_body=None,
        task_mode=False: agent)
    monkeypatch.setattr(ra, "_llm_identity", lambda: ("local", "test-model"))
    monkeypatch.setattr(ra, "_initial_extra_body", lambda level, model, provider: {})
    return agent


def _plan(tasks):
    return {"mode": "task_run", "usage": None, "tasks": tasks}


def _answer(title, text):
    return {"title": title, "instruction": text, "source_spans": [text],
            "expects": "answer"}


def _prepare(monkeypatch, e2e_ws, sid):
    from sources.webui import sessions as sessions_mod
    monkeypatch.setattr(bd, "SESSION_FILES_DIR", e2e_ws.session_files)
    # 禁止后台自动命名线程在 fixture 撤销路径后写入真实 Workspace
    monkeypatch.setattr(sessions_mod, "_auto_name_session", lambda *a, **k: None)
    sessions_mod.create_session(sid=sid)


def test_人工审批等待后从当前任务恢复(e2e_ws, monkeypatch, completion_capture):
    from sources.agents import react_agent as ra

    sid = "e2e_q_manual"
    _prepare(monkeypatch, e2e_ws, sid)
    plan = _plan([_answer("问题一", "问题一"), _answer("问题二", "问题二")])

    async def fake_intake(_query, _history=None):
        return dict(plan)

    _install_agent(monkeypatch, [
        _ask_script("是否继续生成第二项？"),
        lambda: [_model_event("第一项结果")],
        lambda: [_model_event("第二项结果")],
    ])
    monkeypatch.setattr(ra, "task_intake", fake_intake)

    h = _Handler()
    h.post("/api/ask/stream", {
        "query": "问题一，问题二", "session_id": sid,
        "msg_attachments": [{"name": "原始附件.md", "kind": "ext"}],
    })
    events = _parse_sse(h.wfile.getvalue())
    done = events[-1]
    assert done["task_run_status"] == "waiting_for_user"
    assert done["task_question"]["question_type"] == "yes_no"
    notify_calls, notified = completion_capture
    assert notify_calls == []                         # 等待确认不是终态
    assert "completion_notify" not in done            # 前端不播放提示音
    run_id = done["task_run_id"]

    # 白板落盘；查询接口能恢复等待中的问题
    assert bd.board_path(sid, run_id).is_file()
    h2 = _Handler()
    h2.get(f"/api/tasks/active?session_id={sid}")
    run = h2.responses[-1][0]["task_run"]
    assert run["status"] == "waiting_for_user"
    assert run["pending_input"]["step_id"] == "s1"
    assert run["tasks"][0]["status"] == "in_progress"
    assert run["request_attachments"] == ["原始附件.md"]

    # 提交选项后恢复执行
    h3 = _Handler()
    h3.post(f"/api/tasks/runs/{run_id}/answer",
            {"session_id": sid, "option_id": "yes"})
    resumed = _parse_sse(h3.wfile.getvalue())
    types = [e["type"] for e in resumed]
    assert "task_question_resolved" in types
    assert resumed[-1]["type"] == "done", resumed[-1]
    assert resumed[-1]["task_run_status"] == "completed"
    assert resumed[-1]["completion_notify"] == "success"   # 前端播放成功提示音
    assert notified.wait(1)
    assert notify_calls == [{
        "title": "任务已完成", "body": "任务简介：问题一，问题二", "key": run_id}]

    saved = bd.load_board(sid, run_id)
    assert [t["status"] for t in saved["tasks"]] == ["completed", "completed"]
    assert saved["tasks"][0]["result"] == "第一项结果"
    assert saved["tasks"][1]["result"] == "第二项结果"
    assert saved["last_question"]["answer"]["answer"] == "是"

    # 已完成后再提交：409
    h4 = _Handler()
    h4.post(f"/api/tasks/runs/{run_id}/answer",
            {"session_id": sid, "option_id": "yes"})
    assert h4.responses[-1][1] == 409
    assert len(notify_calls) == 1                    # 同一 run 续跑与重复答复不重复通知


def test_跨会话回答返回404且无待确认时409(e2e_ws, monkeypatch):
    from sources.webui import sessions as sessions_mod

    sid = "e2e_q_owner"
    _prepare(monkeypatch, e2e_ws, sid)
    sessions_mod.create_session(sid="e2e_q_other")
    board = bd.create_board("run_x", sid, "请求", [_answer("问题", "问题")])
    board["status"] = bd.RUN_RUNNING
    bd.save_board(board, sid)

    h = _Handler()
    h.post("/api/tasks/runs/run_x/answer",
           {"session_id": "e2e_q_other", "option_id": "yes"})
    assert h.responses[-1][1] == 404

    h2 = _Handler()
    h2.post("/api/tasks/runs/run_x/answer",
            {"session_id": sid, "option_id": "yes"})
    assert h2.responses[-1][1] == 409


def test_ai审批普通问题自动继续(e2e_ws, monkeypatch):
    from sources.agents import react_agent as ra

    sid = "e2e_q_ai"
    _prepare(monkeypatch, e2e_ws, sid)
    plan = _plan([_answer("生成", "生成第二张图")])

    async def fake_intake(_query, _history=None):
        return dict(plan)

    _install_agent(monkeypatch, [
        _ask_script("是否继续生成第二张图？"),
        lambda: [_model_event("第二张图已生成")],
    ])
    monkeypatch.setattr(ra, "task_intake", fake_intake)

    h = _Handler()
    h.post("/api/ask/stream", {"query": "生成两张图", "session_id": sid,
                               "approval_mode": "ai"})
    events = _parse_sse(h.wfile.getvalue())
    done = events[-1]
    assert done["task_run_status"] == "completed"
    resolved = [e for e in events if e["type"] == "task_question_resolved"]
    assert resolved and resolved[0]["source"] == "ai"
    saved = bd.load_board(sid, done["task_run_id"])
    assert saved["last_question"]["ai_decision"]["option_id"] == "yes"


def test_ai审批关键问题阻塞等待人工(e2e_ws, monkeypatch):
    from sources.agents import react_agent as ra

    sid = "e2e_q_ai_critical"
    _prepare(monkeypatch, e2e_ws, sid)
    plan = _plan([_answer("清理", "删除目录")])

    async def fake_intake(_query, _history=None):
        return dict(plan)

    _install_agent(monkeypatch, [_ask_script("是否删除该目录？")])
    monkeypatch.setattr(ra, "task_intake", fake_intake)

    h = _Handler()
    h.post("/api/ask/stream", {"query": "删除目录", "session_id": sid,
                               "approval_mode": "ai"})
    events = _parse_sse(h.wfile.getvalue())
    done = events[-1]
    assert done["task_run_status"] == "waiting_for_user"
    assert done["task_question"]["risk"] == "critical"
    run_id = done["task_run_id"]

    # 让 AI 代答：关键问题被拒绝，保持等待
    h2 = _Handler()
    h2.post(f"/api/tasks/runs/{run_id}/answer",
            {"session_id": sid, "action": "ai"})
    obj, status = h2.responses[-1]
    assert status == 409
    assert obj["code"] == "needs_human"
    saved = bd.load_board(sid, run_id)
    assert saved["status"] == "waiting_for_user"
