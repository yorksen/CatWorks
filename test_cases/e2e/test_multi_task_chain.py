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
"""e2e：多任务监督执行链路（AC-1、AC-6 至 AC-14、AC-20）。

走真实 /api/ask/stream 路由、任务白板落盘与任务查询接口；
仅把模型接入、ReAct agent 替换为确定性替身。
"""

import io
import json
from types import SimpleNamespace
from urllib.parse import urlparse

from sources.tasks import board as bd
from sources.tasks import controller as task_controller_mod
from sources.webui.api_ask import AskApiMixin
from sources.webui.api_tasks import TasksApiMixin


def _model_event(content=""):
    msg = SimpleNamespace(type="ai", content=content, tool_calls=None,
                          invalid_tool_calls=[], usage_metadata=None,
                          response_metadata={})
    return {"event": "on_chat_model_end", "data": {"output": msg}, "name": "model"}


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
        for route in (self._route_post_ask,):
            if route(path, body):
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


def test_多任务监督执行全链路(e2e_ws, monkeypatch):
    from sources.agents import react_agent as ra
    from sources.webui import sessions as sessions_mod

    monkeypatch.setattr(bd, "SESSION_FILES_DIR", e2e_ws.session_files)
    sid = "e2e_task_sid"
    # 禁止后台自动命名线程在 fixture 撤销路径后写入真实 Workspace
    monkeypatch.setattr(sessions_mod, "_auto_name_session", lambda *a, **k: None)
    sessions_mod.create_session(sid=sid)

    plan = {"mode": "task_run", "usage": None, "tasks": [
        {"title": "回答问题一", "instruction": "回答一", "source_spans": ["问题一"],
         "expects": "answer"},
        {"title": "回答问题二", "instruction": "回答二", "source_spans": ["问题二"],
         "expects": "answer"},
    ]}

    async def fake_intake(_query, _history=None):
        return dict(plan)

    agent = _ScriptedAgent([
        (lambda: [_model_event("答案一")]),
        (lambda: [_model_event("答案二")]),
    ])
    monkeypatch.setattr(ra, "task_intake", fake_intake)
    monkeypatch.setattr(
        ra, "get_agent",
        lambda web_search=False, mode="auto", level="off", extra_body=None,
        task_mode=False: agent)
    monkeypatch.setattr(ra, "_llm_identity", lambda: ("local", "test-model"))
    monkeypatch.setattr(ra, "_initial_extra_body", lambda level, model, provider: {})

    h = _Handler()
    h.post("/api/ask/stream", {"query": "问题一，问题二", "session_id": sid})
    events = _parse_sse(h.wfile.getvalue())
    types = [e["type"] for e in events]
    assert "task_run_snapshot" in types
    assert "task_run_reset" in types
    assert types[-1] == "done"
    done = events[-1]
    assert done["task_run_status"] == "completed"
    run_id = done["task_run_id"]
    assert run_id

    # 全部任务成功完成后任务列表自动清空：active 返回 null
    path = bd.board_path(sid, run_id)
    assert path.is_file()
    h2 = _Handler()
    h2.get(f"/api/tasks/active?session_id={sid}")
    obj, status = h2.responses[-1]
    assert status == 200
    assert obj["task_run"] is None

    # 白板仍按 run_id 可查，保留历史运行记录
    h3 = _Handler()
    h3.get(f"/api/tasks/runs/{run_id}?session_id={sid}")
    obj, status = h3.responses[-1]
    assert status == 200
    run = obj["task_run"]
    assert run["status"] == "completed"
    assert [t["status"] for t in run["tasks"]] == ["completed", "completed"]
    assert run["tasks"][0]["result"] == "答案一"
    assert run["tasks"][1]["result"] == "答案二"

    final = [e for e in events if e["type"] == "finalize_answer"][-1]["text"]
    assert "全部 2 个任务已完成" in final
    assert "答案一" in final and "答案二" in final


def test_任务模式动作任务证据不足则失败(e2e_ws, monkeypatch):
    from sources.agents import react_agent as ra
    from sources.webui import sessions as sessions_mod

    monkeypatch.setattr(bd, "SESSION_FILES_DIR", e2e_ws.session_files)
    sid = "e2e_task_sid2"
    monkeypatch.setattr(sessions_mod, "_auto_name_session", lambda *a, **k: None)
    sessions_mod.create_session(sid=sid)

    async def fake_intake(_query, _history=None):
        return {"mode": "task_run", "usage": None, "tasks": [
            {"title": "写文件", "instruction": "写 a.md", "source_spans": ["写文件"],
             "expects": "action", "targets": ["out/a.md"]},
        ]}

    agent = _ScriptedAgent([
        (lambda: [_model_event("")]),
        (lambda: [_model_event("")]),
    ])
    monkeypatch.setattr(ra, "task_intake", fake_intake)
    monkeypatch.setattr(
        ra, "get_agent",
        lambda web_search=False, mode="auto", level="off", extra_body=None,
        task_mode=False: agent)
    monkeypatch.setattr(ra, "_llm_identity", lambda: ("local", "test-model"))
    monkeypatch.setattr(ra, "_initial_extra_body", lambda level, model, provider: {})

    h = _Handler()
    h.post("/api/ask/stream", {"query": "写文件", "session_id": sid})
    events = _parse_sse(h.wfile.getvalue())
    done = events[-1]
    assert done["task_run_status"] == "completed_with_errors"
    final = [e for e in events if e["type"] == "finalize_answer"][-1]["text"]
    assert "[失败]" in final
