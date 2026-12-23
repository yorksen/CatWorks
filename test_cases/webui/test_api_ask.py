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
"""webui.api_ask 接口契约测试。

覆盖 specs/问答与流式输出.md 的验收标准：
- /api/ask 同步返回结构
- /api/ask/stream SSE 事件序列（thinking_token→tool_call/tool_result→finalize_answer→done）
- done 事件携带 token metadata 与 file_ops
- 会话日志写入顺序
- 共享后台事件循环 _get_stream_loop
- session_id 不存在时自动补建会话（create_session）
- mode 省略时取会话保存的检索模式（ui_prefs）
"""

import asyncio
import io
import json
import threading

import pytest

from sources.webui import api_ask as mod


class Handler(mod.AskApiMixin):
    """最小 Handler 替身：仅提供 _send_json / send_response / send_header / end_headers / wfile。"""

    def __init__(self, path="/"):
        self.path = path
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


# ---- 通用 fixture ----

@pytest.fixture()
def ask_mocks(monkeypatch, tmp_path):
    """mock 掉 api_ask 对外部模块的依赖，并把会话/上传落盘隔离到临时目录，返回各 mock 对象。"""
    mod.completion_notifications.set_notification_service(None)
    # 完成通知偏好默认关闭：用例不读取真实工作区的会话库
    monkeypatch.setattr(mod.completion_notifications, "load_session_prefs",
                        lambda sid: {"completionNotify": False})

    from sources.webui import sessions, uploads
    monkeypatch.setattr(sessions, "_SESSIONS_FILE", tmp_path / "sessions.json")
    monkeypatch.setattr(sessions, "ASSETS_DIR", tmp_path / "Wiki" / "assets")
    monkeypatch.setattr(sessions, "SESSION_LOGS_DIR", tmp_path / "session_logs")
    monkeypatch.setattr(uploads, "SESSION_FILES_DIR", tmp_path / "SessionFiles")
    calls = {"run_query": None, "stream_query": None, "append_log": [], "persist": []}

    def fake_run_query(query, **kwargs):
        calls["run_query"] = {"query": query, **kwargs}
        return {"answer": "同步答案", "tool_calls": ["vector_retrieve"],
                "metadata": [{"tool": "vector_retrieve"}]}

    async def fake_stream_query(query, **kwargs):
        calls["stream_query"] = {"query": query, **kwargs}
        yield {"type": "thinking_token", "text": "思考中…"}
        yield {"type": "tool_call", "tool": "vector_retrieve", "input": "问题"}
        yield {"type": "tool_result", "tool": "vector_retrieve",
               "metadata": {"tool": "vector_retrieve", "recalled_docs": []},
               "output": "检索结果"}
        yield {"type": "finalize_answer", "text": "最终答案"}
        yield {"type": "done", "metadata": [{"tool": "vector_retrieve"}],
               "file_ops": True}

    def fake_append_log(sid, entry_type, **fields):
        calls["append_log"].append({"sid": sid, "type": entry_type, **fields})

    async def fake_task_intake(query, history=None):
        # 既有用例默认按 direct 路径执行，不发起真实模型接入调用
        return {"mode": "direct", "tasks": [], "usage": None}

    def fake_persist(sid, query, answer, events, attachments, reasoning_content="",
                     **kwargs):
        calls["persist"].append({"sid": sid, "query": query, "answer": answer,
                                 "events": events, "attachments": attachments,
                                 "reasoning_content": reasoning_content, **kwargs})

    monkeypatch.setattr(mod.react_agent, "run_query", fake_run_query)
    monkeypatch.setattr(mod.react_agent, "stream_query", fake_stream_query)
    monkeypatch.setattr(mod.react_agent, "task_intake", fake_task_intake)
    monkeypatch.setattr(mod, "append_session_log", fake_append_log)
    monkeypatch.setattr(mod, "_persist_session_messages", fake_persist)
    monkeypatch.setattr(mod.chat_history, "add_history", lambda q: None)
    monkeypatch.setattr(mod, "_assets_root", lambda sid: None)
    monkeypatch.setattr(mod, "store_session_docs", lambda sid, docs: None)
    monkeypatch.setattr(mod, "resolve_ref_docs", lambda sid, docs, root: docs)
    monkeypatch.setattr(mod, "_parse_pinned_files", lambda data: [])
    monkeypatch.setattr(mod, "_parse_external_docs", lambda data: data.get("external_docs", []))
    yield calls
    mod.completion_notifications.set_notification_service(None)


# ---- POST /api/ask 同步问答 ----

def test_post_ask_sync_returns_structure(ask_mocks):
    """/api/ask 同步返回 {answer, tool_calls, metadata}。"""
    h = Handler()
    body = json.dumps({"query": "什么是 RAG", "mode": "vector", "web_search": False}).encode("utf-8")
    assert h._route_post_ask("/api/ask", body) is True
    obj, status = h.responses[-1]
    assert status == 200
    assert obj["answer"] == "同步答案"
    assert obj["tool_calls"] == ["vector_retrieve"]
    assert obj["metadata"] == [{"tool": "vector_retrieve"}]
    # 确认 run_query 收到正确参数
    assert ask_mocks["run_query"]["query"] == "什么是 RAG"
    assert ask_mocks["run_query"]["mode"] == "vector"
    assert ask_mocks["run_query"]["web_search"] is False


def test_post_ask_sync_invalid_mode_falls_back(ask_mocks):
    """非法 mode 被归一为 auto。"""
    h = Handler()
    body = json.dumps({"query": "test", "mode": "invalid_mode"}).encode("utf-8")
    h._route_post_ask("/api/ask", body)
    assert ask_mocks["run_query"]["mode"] == "auto"


def test_post_ask_sync_invalid_json_falls_back(ask_mocks):
    """请求体非 JSON 时回退为默认值，不崩溃。"""
    h = Handler()
    h._route_post_ask("/api/ask", b"not-json")
    obj, status = h.responses[-1]
    assert status == 200
    assert obj["answer"] == "同步答案"
    assert ask_mocks["run_query"]["query"] == ""
    assert ask_mocks["run_query"]["mode"] == "auto"


def test_post_ask_sync_history_type_coercion(ask_mocks):
    """history 非列表时被重置为空列表。"""
    h = Handler()
    body = json.dumps({"query": "test", "history": "not-a-list"}).encode("utf-8")
    h._route_post_ask("/api/ask", body)
    assert ask_mocks["run_query"]["history"] == []


def test_post_ask_sync_exception_returns_error_message(ask_mocks, monkeypatch):
    """run_query 抛异常时返回错误提示，不抛出。"""
    def boom(query, **kwargs):
        raise RuntimeError("LLM 超时")
    monkeypatch.setattr(mod.react_agent, "run_query", boom)
    h = Handler()
    body = json.dumps({"query": "test"}).encode("utf-8")
    h._route_post_ask("/api/ask", body)
    obj, status = h.responses[-1]
    assert "问答失败" in obj["answer"]
    assert "RuntimeError" in obj["answer"]


# ---- POST /api/ask/stream 流式问答 ----

def test_post_ask_stream_sse_event_sequence(ask_mocks):
    """/api/ask/stream 按 thinking_token→tool_call→tool_result→finalize_answer→done 顺序下发。"""
    h = Handler()
    body = json.dumps({"query": "什么是 RAG", "session_id": "s1", "mode": "hybrid"}).encode("utf-8")
    assert h._route_post_ask("/api/ask/stream", body) is True
    assert h.status == 200
    assert ("Content-Type", "text/event-stream; charset=utf-8") in h.headers_sent
    # 流式响应无 Content-Length：必须声明关闭连接，客户端才能以 EOF 判定本轮结束
    assert ("Connection", "close") in h.headers_sent
    assert h.close_connection is True

    data = h.wfile.getvalue().decode("utf-8")
    events = []
    for block in data.split("\n\n"):
        block = block.strip()
        if block.startswith("data: "):
            events.append(json.loads(block[6:]))
    types = [e["type"] for e in events]
    assert types == ["thinking_token", "tool_call", "tool_result", "finalize_answer", "done"]
    # done 事件携带 metadata 与 file_ops
    assert events[-1]["metadata"] == [{"tool": "vector_retrieve"}]
    assert events[-1]["file_ops"] is True
    # 协作式取消回调透传给底层，供轮次在事件边界自行退出
    assert callable(ask_mocks["stream_query"]["should_stop"])


def test_post_ask_stream_emits_round_limit_notice(ask_mocks, monkeypatch):
    """对话轮数超限时先下发 notice 提示，回答照常完整输出、不被中断。"""
    notice = "当前对话轮数已超过设置的上限（50 轮），继续对话会影响生成质量。"
    monkeypatch.setattr(mod.react_agent, "round_limit_notice", lambda history: notice)
    h = Handler()
    body = json.dumps({"query": "继续", "session_id": "s1"}).encode("utf-8")
    h._route_post_ask("/api/ask/stream", body)
    data = h.wfile.getvalue().decode("utf-8")
    events = [json.loads(b.strip()[6:]) for b in data.split("\n\n")
              if b.strip().startswith("data: ")]
    assert events[0]["type"] == "notice"
    assert "上限（50 轮）" in events[0]["text"]
    # 提示不阻断执行：其后的完整事件序列仍照常下发
    assert [e["type"] for e in events[1:]] == [
        "thinking_token", "tool_call", "tool_result", "finalize_answer", "done"]
    # 会话日志记录提示，便于事后复盘
    assert "notice" in [c["type"] for c in ask_mocks["append_log"]]


def test_post_ask_sync_appends_round_limit_notice(ask_mocks, monkeypatch):
    """同步接口超限时在答案前附加提示，并返回 notice 字段。"""
    monkeypatch.setattr(mod.react_agent, "round_limit_notice", lambda history: "已超过上限提示")
    h = Handler()
    body = json.dumps({"query": "继续"}).encode("utf-8")
    h._route_post_ask("/api/ask", body)
    obj, _ = h.responses[-1]
    assert obj["notice"] == "已超过上限提示"
    assert obj["answer"].startswith("已超过上限提示")


def test_post_ask_stream_no_notice_within_limit(ask_mocks):
    """未超过对话轮数上限时不下发 notice 事件。"""
    h = Handler()
    body = json.dumps({"query": "首个问题", "session_id": "s1"}).encode("utf-8")
    h._route_post_ask("/api/ask/stream", body)
    data = h.wfile.getvalue().decode("utf-8")
    events = [json.loads(b.strip()[6:]) for b in data.split("\n\n")
              if b.strip().startswith("data: ")]
    assert "notice" not in [e["type"] for e in events]


def test_post_ask_stream_writes_session_log_in_order(ask_mocks):
    """会话日志按 user → tool_call → tool_result → answer 顺序追加。"""
    h = Handler()
    body = json.dumps({"query": "问题", "session_id": "s1"}).encode("utf-8")
    h._route_post_ask("/api/ask/stream", body)
    types = [c["type"] for c in ask_mocks["append_log"]]
    assert types == ["user", "tool_call", "tool_result", "answer"]
    # user 记录包含 query 文本
    assert ask_mocks["append_log"][0]["text"] == "问题"
    # answer 记录包含最终答案
    assert ask_mocks["append_log"][3]["text"] == "最终答案"


def test_post_ask_stream_persist_messages_called(ask_mocks):
    """done 事件前调用 _persist_session_messages 保存消息与事件。"""
    h = Handler()
    body = json.dumps({"query": "问题", "session_id": "s1"}).encode("utf-8")
    h._route_post_ask("/api/ask/stream", body)
    assert len(ask_mocks["persist"]) == 1
    p = ask_mocks["persist"][0]
    assert p["sid"] == "s1"
    assert p["query"] == "问题"
    assert p["answer"] == "最终答案"
    assert len(p["events"]) == 5


def test_post_ask_stream_chat_question_persists_question_text(ask_mocks, monkeypatch):
    """普通聊天只提问、没有正文时，用问题文本作为助手消息正文落盘。"""
    async def fake_stream_query(query, **kwargs):
        yield {"type": "chat_question", "question": {
            "question_type": "choice",
            "title": "判断题：猫是纯肉食动物",
            "summary": "判断题：猫是纯肉食动物。请选「对」或「错」",
            "question": "判断题：猫是纯肉食动物。请选「对」或「错」",
            "options": [{"id": "a", "label": "对"}, {"id": "b", "label": "错"}],
        }}
        yield {"type": "done", "metadata": [], "file_ops": [],
               "awaiting_user": True}

    monkeypatch.setattr(mod.react_agent, "stream_query", fake_stream_query)
    h = Handler()
    body = json.dumps({"query": "给我出一道判断题", "session_id": "s1"}).encode("utf-8")
    h._route_post_ask("/api/ask/stream", body)
    p = ask_mocks["persist"][0]
    assert p["answer"] == "判断题：猫是纯肉食动物。请选「对」或「错」"
    assert any(e.get("type") == "chat_question" for e in p["events"])
    # 提问事件随本轮事件持久化，刷新会话后仍能重放选项卡片
    assert p["events"][-1]["type"] == "done"


def test_post_ask_stream_persists_client_msg_ts(ask_mocks):
    """请求体 msg_ts 作为用户消息时间戳透传给持久化层，供聊天窗口时间分隔。"""
    client_ts = 1765430000123
    h = Handler()
    body = json.dumps({"query": "问题", "session_id": "s1",
                       "msg_ts": client_ts}).encode("utf-8")
    h._route_post_ask("/api/ask/stream", body)
    assert ask_mocks["persist"][0]["user_ts"] == client_ts


def test_post_ask_stream_no_session_no_log(ask_mocks):
    """无 session_id 时不写会话日志；_persist_session_messages 虽被调用但内部会静默返回。"""
    h = Handler()
    body = json.dumps({"query": "问题"}).encode("utf-8")
    h._route_post_ask("/api/ask/stream", body)
    assert ask_mocks["append_log"] == []
    # _persist_session_messages 仍被调用，但内部因 session_id 为 None 而直接返回
    assert len(ask_mocks["persist"]) == 1
    assert ask_mocks["persist"][0]["sid"] is None


def test_post_ask_stream_error_event_on_exception(ask_mocks, monkeypatch):
    """stream_query 抛异常时 SSE 流中发送 error 事件。"""
    async def boom(query, **kwargs):
        raise RuntimeError("LLM 失败")
        yield  # pragma: no cover
    monkeypatch.setattr(mod.react_agent, "stream_query", boom)
    h = Handler()
    body = json.dumps({"query": "问题", "session_id": "s1"}).encode("utf-8")
    h._route_post_ask("/api/ask/stream", body)
    data = h.wfile.getvalue().decode("utf-8")
    assert '"type": "error"' in data
    assert "RuntimeError" in data


def test_post_ask_stream_msg_attachments_recorded(ask_mocks):
    """消息附件名被记录到 user 日志中。"""
    h = Handler()
    body = json.dumps({
        "query": "问题",
        "session_id": "s1",
        "msg_attachments": [{"name": "a.md", "kind": "in"}, {"name": "b.md", "kind": "asset"}]
    }).encode("utf-8")
    h._route_post_ask("/api/ask/stream", body)
    assert ask_mocks["append_log"][0]["attachments"] == ["a.md", "b.md"]


# ---- AGENTS.md 工作指南 ----

def _work_guide():
    return {"path": "AGENTS.md", "text": "约定内容", "truncated": False}


def test_post_ask_stream_work_guide_event_first(ask_mocks, monkeypatch):
    """流式入口：work_guide 事件先于思考/工具/回答事件下发，并随会话持久化。"""
    wg = _work_guide()
    monkeypatch.setattr(mod.react_agent, "load_work_guide", lambda root: wg)
    monkeypatch.setattr(mod, "_assets_root", lambda sid: "/tmp/assets")
    h = Handler()
    body = json.dumps({"query": "问题", "session_id": "s1"}).encode("utf-8")
    h._route_post_ask("/api/ask/stream", body)
    events = _events(h)
    assert events[0] == {"type": "work_guide", "path": "AGENTS.md", "truncated": False}
    assert ask_mocks["stream_query"]["work_guide"] == wg
    assert ask_mocks["persist"][0]["events"][0]["type"] == "work_guide"


def test_post_ask_stream_reads_real_agents_md(ask_mocks, monkeypatch, tmp_path):
    """api_ask 真实读取资产目录根目录的 AGENTS.md 并传给 stream_query。"""
    (tmp_path / "AGENTS.md").write_text("先用表格回答。", encoding="utf-8")
    monkeypatch.setattr(mod.react_agent.app_config, "get",
                        lambda key: True if key == "agents_md_enabled" else None)
    monkeypatch.setattr(mod, "_assets_root", lambda sid: tmp_path)
    h = Handler()
    h._route_post_ask("/api/ask/stream",
                      json.dumps({"query": "问题", "session_id": "s1"}).encode("utf-8"))
    events = _events(h)
    assert events[0] == {"type": "work_guide", "path": "AGENTS.md", "truncated": False}
    wg = ask_mocks["stream_query"]["work_guide"]
    assert wg["path"] == "AGENTS.md"
    assert wg["text"] == "先用表格回答。"


def test_post_ask_sync_passes_work_guide(ask_mocks, monkeypatch):
    """同步入口同样读取并传入工作指南（不产生气泡事件）。"""
    wg = _work_guide()
    monkeypatch.setattr(mod.react_agent, "load_work_guide", lambda root: wg)
    monkeypatch.setattr(mod, "_assets_root", lambda sid: "/tmp/assets")
    h = Handler()
    h._route_post_ask("/api/ask",
                      json.dumps({"query": "问题", "session_id": "s1"}).encode("utf-8"))
    assert ask_mocks["run_query"]["work_guide"] == wg


def test_post_ask_stream_stop_keeps_work_guide_event(ask_mocks, monkeypatch):
    """停止轮次：已发出的 work_guide 事件仍随会话持久化，恢复后可见。"""
    wg = _work_guide()
    monkeypatch.setattr(mod.react_agent, "load_work_guide", lambda root: wg)
    monkeypatch.setattr(mod, "_assets_root", lambda sid: "/tmp/assets")

    async def fake_stream_query(query, **kwargs):
        yield {"type": "thinking_token", "text": "思考中…"}
        mod._ASK_TURNS["turn-wg"]["stop"].set()
        if kwargs["should_stop"]():
            return
        yield {"type": "done", "metadata": []}

    monkeypatch.setattr(mod.react_agent, "stream_query", fake_stream_query)
    h = Handler()
    body = json.dumps({"query": "问题", "session_id": "s1",
                       "turn_id": "turn-wg"}).encode("utf-8")
    h._route_post_ask("/api/ask/stream", body)
    assert [e["type"] for e in _events(h)] == ["work_guide", "thinking_token", "stopped"]
    p = ask_mocks["persist"][0]
    assert p["events"][0]["type"] == "work_guide"
    assert p["events"][-1] == {"type": "stopped", "manual": True}


# ---- 协作式取消（/api/ask/stream/cancel 与 stopped 事件） ----

def _events(h):
    data = h.wfile.getvalue().decode("utf-8")
    return [json.loads(b.strip()[6:]) for b in data.split("\n\n")
            if b.strip().startswith("data: ")]


def test_cancel_route_unknown_turn_is_ok():
    """取消接口幂等：turn_id 不存在或请求体非法时同样返回 ok。"""
    h = Handler()
    assert h._route_post_ask("/api/ask/stream/cancel",
                             json.dumps({"turn_id": "nope"}).encode("utf-8")) is True
    assert h.responses[-1] == ({"ok": True}, 200)
    assert h._route_post_ask("/api/ask/stream/cancel", b"not-json") is True
    assert h.responses[-1] == ({"ok": True}, 200)


def test_cancel_route_sets_registered_turn_event():
    """取消接口置位已注册轮次的停止标记，并记录停止原因（手动/强行插入）。"""
    evt = threading.Event()
    mod._ASK_TURNS["turn-x"] = {"stop": evt, "reason": "manual"}
    try:
        h = Handler()
        h._route_post_ask("/api/ask/stream/cancel",
                          json.dumps({"turn_id": "turn-x",
                                      "reason": "insert"}).encode("utf-8"))
        assert evt.is_set()
        assert mod._ASK_TURNS["turn-x"]["reason"] == "insert"
    finally:
        mod._ASK_TURNS.pop("turn-x", None)


def test_stream_stop_saves_partial_output_and_note(ask_mocks, monkeypatch):
    """手动停止：已获取的部分输出与终止提示一并写入会话，用户消息保留。"""
    async def fake_stream_query(query, **kwargs):
        yield {"type": "thinking_token", "text": "思考中…"}
        mod._ASK_TURNS["turn-abc"]["stop"].set()   # 模拟前端点击停止
        if kwargs["should_stop"]():
            return
        yield {"type": "done", "metadata": []}
    monkeypatch.setattr(mod.react_agent, "stream_query", fake_stream_query)
    h = Handler()
    body = json.dumps({"query": "问题", "session_id": "s1",
                       "turn_id": "turn-abc"}).encode("utf-8")
    h._route_post_ask("/api/ask/stream", body)
    assert [e["type"] for e in _events(h)] == ["thinking_token", "stopped"]
    assert len(ask_mocks["persist"]) == 1
    p = ask_mocks["persist"][0]
    assert p["sid"] == "s1" and p["query"] == "问题"
    # 部分输出 + 末尾终止提示一起入库，下一轮「继续」时模型能看到已输出到哪里
    assert p["answer"] == "思考中…\n\n输出被手动终止"
    assert p["events"][-1] == {"type": "stopped", "manual": True}
    assert p["auto_name"] is False
    assert "allow_empty_answer" not in p
    assert "turn-abc" not in mod._ASK_TURNS, "轮次结束后必须从注册表移除"


def test_stream_insert_stop_keeps_only_user_message(ask_mocks, monkeypatch):
    """强行插入顶替的轮次：维持原语义，不写半成品回答、只保留用户消息。"""
    async def fake_stream_query(query, **kwargs):
        yield {"type": "thinking_token", "text": "思考中…"}
        mod._ASK_TURNS["turn-ins"]["reason"] = "insert"
        mod._ASK_TURNS["turn-ins"]["stop"].set()
        if kwargs["should_stop"]():
            return
        yield {"type": "done", "metadata": []}
    monkeypatch.setattr(mod.react_agent, "stream_query", fake_stream_query)
    h = Handler()
    body = json.dumps({"query": "问题", "session_id": "s1",
                       "turn_id": "turn-ins"}).encode("utf-8")
    h._route_post_ask("/api/ask/stream", body)
    assert [e["type"] for e in _events(h)] == ["thinking_token", "stopped"]
    p = ask_mocks["persist"][0]
    assert p["answer"] == ""
    assert p["allow_empty_answer"] is True
    assert "turn-ins" not in mod._ASK_TURNS


def test_stream_late_cancel_does_not_override_done(ask_mocks, monkeypatch):
    """done 已产出后晚到的取消不再补发 stopped（避免覆盖已持久化结果）。"""
    async def fake_stream_query(query, **kwargs):
        yield {"type": "finalize_answer", "text": "最终答案"}
        yield {"type": "done", "metadata": []}
        mod._ASK_TURNS["turn-late"]["stop"].set()
    monkeypatch.setattr(mod.react_agent, "stream_query", fake_stream_query)
    h = Handler()
    body = json.dumps({"query": "问题", "session_id": "s1",
                       "turn_id": "turn-late"}).encode("utf-8")
    h._route_post_ask("/api/ask/stream", body)
    types = [e["type"] for e in _events(h)]
    assert types == ["finalize_answer", "done"]
    assert len(ask_mocks["persist"]) == 1


# ---- 共享后台事件循环 ----

def test_get_stream_loop_returns_same_running_loop():
    """_get_stream_loop 多次调用返回同一个正在运行的事件循环。"""
    # 重置全局变量以测试懒启动
    old = mod._stream_loop
    mod._stream_loop = None
    try:
        loop1 = mod._get_stream_loop()
        loop2 = mod._get_stream_loop()
        assert loop1 is loop2
        assert loop1.is_running()
        # 清理：停止并关闭循环（守护线程会随进程退出，但显式清理更干净）
        loop1.call_soon_threadsafe(loop1.stop)
    finally:
        mod._stream_loop = old


# ---- 会话自动补建与 mode 回退 ----

def test_session_id_missing_auto_created(ask_mocks):
    """session_id 不存在时自动补建（create_session），保证消息能持久化。"""
    h = Handler()
    body = json.dumps({"query": "问题", "session_id": "missing_sid"}).encode("utf-8")
    h._route_post_ask("/api/ask/stream", body)
    assert len(ask_mocks["persist"]) == 1
    # 关键断言：自动补建后 get_session 应返回会话对象，而非 None
    from sources.webui.sessions import get_session
    assert get_session("missing_sid") is not None


def test_mode_omitted_uses_session_saved_mode(ask_mocks, monkeypatch):
    """mode 省略时使用该会话自己保存的检索模式。"""
    # 模拟该会话保存的检索模式为 hybrid
    monkeypatch.setattr(mod, "load_session_prefs",
                        lambda sid: {"mode": "hybrid", "sessionId": sid})
    h = Handler()
    body = json.dumps({"query": "问题", "session_id": "s1"}).encode("utf-8")
    h._route_post_ask("/api/ask/stream", body)
    # stream_query 收到的 mode 应是该会话保存的 "hybrid"，而非 "auto"
    assert ask_mocks["stream_query"]["mode"] == "hybrid"


# ---- 媒体任务取消（删除气泡 / 停止本轮联动）----

def test_post_media_cancel_cancels_active_task():
    """/api/media/cancel 取消该会话活动的媒体任务并返回描述。"""
    from sources.media import cancel as media_cancel

    media_cancel.cancel("sRoute")  # 清场
    media_cancel.register("sRoute", "image", "comfyui", lambda: None)
    h = Handler()
    body = json.dumps({"sid": "sRoute"}).encode("utf-8")
    assert h._route_post_ask("/api/media/cancel", body) is True
    obj, status = h.responses[-1]
    assert status == 200 and obj["ok"] is True
    assert [t["kind"] for t in obj["cancelled"]] == ["image"]
    assert media_cancel.active("sRoute") == []


def test_post_media_cancel_stops_associated_turn():
    """/api/media/cancel 携带 turn_id 时同步停止本轮流式输出。"""
    ev = threading.Event()
    with mod._ask_turns_lock:
        mod._ASK_TURNS["turn-x"] = {"stop": ev, "reason": "manual", "sid": "sRoute"}
    try:
        h = Handler()
        body = json.dumps({"sid": "sRoute", "turn_id": "turn-x"}).encode("utf-8")
        h._route_post_ask("/api/media/cancel", body)
        assert ev.is_set()
    finally:
        with mod._ask_turns_lock:
            mod._ASK_TURNS.pop("turn-x", None)


def test_post_ask_stream_cancel_also_cancels_media():
    """点「停止」(/api/ask/stream/cancel) 时联动取消该会话正在跑的媒体任务。"""
    from sources.media import cancel as media_cancel

    ev = threading.Event()
    media_cancel.cancel("sStop")
    media_cancel.register("sStop", "video", "dashscope", lambda: None)
    with mod._ask_turns_lock:
        mod._ASK_TURNS["turn-y"] = {"stop": ev, "reason": "manual", "sid": "sStop"}
    try:
        h = Handler()
        body = json.dumps({"turn_id": "turn-y"}).encode("utf-8")
        h._route_post_ask("/api/ask/stream/cancel", body)
        assert ev.is_set()
        assert media_cancel.active("sStop") == []  # 停止本轮联动取消了媒体任务
    finally:
        with mod._ask_turns_lock:
            mod._ASK_TURNS.pop("turn-y", None)


# ---- 完成通知与 SSE 收尾隔离 ----

class _NotifyService:
    def __init__(self, error=None):
        self.calls = []
        self.called = threading.Event()
        self.error = error

    def notify(self, title, body, key):
        self.calls.append({"title": title, "body": body, "key": key})
        self.called.set()
        if self.error:
            raise self.error
        return True


def test_stream_done_dispatches_before_client_disconnect(ask_mocks, monkeypatch):
    """后端已产生真实 done 时，即使 SSE 写盘断线也仍按规则通知。"""
    dispatched = []
    monkeypatch.setattr(mod.completion_notifications, "dispatch_done",
                        lambda *args: dispatched.append(args))

    class DisconnectOnDone(io.BytesIO):
        def write(self, data):
            if b'"type": "done"' in data:
                raise BrokenPipeError("client disconnected")
            return super().write(data)

    h = Handler()
    h.wfile = DisconnectOnDone()
    body = json.dumps({
        "query": "原始问题", "session_id": "s1", "turn_id": "turn-disconnect",
        "msg_attachments": [{"name": "a.md", "kind": "ext"}],
    }, ensure_ascii=False).encode("utf-8")
    assert h._route_post_ask("/api/ask/stream", body) is True
    assert len(dispatched) == 1
    sid, event, query, attachments, turn_id, _events = dispatched[0]
    assert sid == "s1" and event["type"] == "done"
    assert query == "原始问题" and turn_id == "turn-disconnect"
    assert attachments == [{"name": "a.md", "kind": "ext"}]
    assert len(ask_mocks["persist"]) == 1
    from sources.webui import execution_lock
    assert execution_lock.is_locked("s1") is False


def test_native_notification_exception_preserves_sse_and_persistence(
        ask_mocks, monkeypatch):
    service = _NotifyService(error=RuntimeError("native unavailable"))
    monkeypatch.setattr(mod.completion_notifications, "load_session_prefs",
                        lambda sid: {"completionNotify": True})
    mod.completion_notifications.set_notification_service(service)
    h = Handler()
    body = json.dumps({"query": "问题", "session_id": "s1",
                       "turn_id": "turn-native-error"}).encode("utf-8")
    h._route_post_ask("/api/ask/stream", body)
    assert service.called.wait(1)
    assert _events(h)[-1]["type"] == "done"
    assert len(ask_mocks["persist"]) == 1
    assert service.calls[0]["body"] == "任务简介：问题"


def test_web_done_carries_tone_without_native_notification(ask_mocks, monkeypatch):
    """纯 Web 入口没有原生服务：done 事件带提示音类型，但不发系统通知。"""
    monkeypatch.setattr(mod.completion_notifications, "load_session_prefs",
                        lambda sid: {"completionNotify": True})
    h = Handler()
    h._route_post_ask("/api/ask/stream", json.dumps({
        "query": "问题", "session_id": "s1", "turn_id": "turn-web-tone",
    }).encode("utf-8"))
    assert h.responses == []                      # 未注册原生服务，无通知调用
    done = _events(h)[-1]
    assert done["type"] == "done"
    assert done["completion_notify"] == "success"


def test_waiting_task_run_done_does_not_notify(ask_mocks, monkeypatch):
    service = _NotifyService()
    monkeypatch.setattr(mod.completion_notifications, "load_session_prefs",
                        lambda sid: {"completionNotify": True})
    mod.completion_notifications.set_notification_service(service)

    async def waiting_stream(query, **kwargs):
        yield {"type": "done", "task_run_id": "run-wait-api",
               "task_run_status": "waiting_for_user"}

    monkeypatch.setattr(mod.react_agent, "stream_query", waiting_stream)
    h = Handler()
    h._route_post_ask("/api/ask/stream", json.dumps({
        "query": "等待确认", "session_id": "s1", "turn_id": "turn-wait-api",
    }).encode("utf-8"))
    assert _events(h)[-1]["task_run_status"] == "waiting_for_user"
    assert service.calls == []


def test_task_plan_carries_original_attachment_names(ask_mocks, monkeypatch):
    async def task_intake(query, history=None):
        return {"mode": "task_run", "usage": None, "tasks": [
            {"title": "处理", "instruction": "处理附件", "source_spans": ["附件"],
             "expects": "answer"}]}

    monkeypatch.setattr(mod.react_agent, "task_intake", task_intake)
    h = Handler()
    h._route_post_ask("/api/ask/stream", json.dumps({
        "query": "处理附件", "session_id": "s1",
        "msg_attachments": [{"name": "原始.pdf", "kind": "ext", "key": "secret"}],
    }, ensure_ascii=False).encode("utf-8"))
    plan = ask_mocks["stream_query"]["task_plan"]
    assert plan["request_attachments"] == [
        {"name": "原始.pdf", "kind": "ext", "key": "secret"}]
