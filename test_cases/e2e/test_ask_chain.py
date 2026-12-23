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
"""e2e 链路 1：问答全链路。

覆盖 spec：《问答与流式输出.md》《会话管理.md》。

链路：POST /api/sessions 创建会话（真实会话库 + 资产目录落盘）
→ POST /api/ask/stream（真实路由分发、SSE 编码、会话日志 JSONL、消息持久化、
   首条自动命名与资产目录联动；仅 mock react_agent.stream_query 为确定性事件序列）
→ 断言 SSE 事件顺序、session_logs/<sid>.jsonl 严格按
   user → tool_call/tool_result → answer 顺序落盘、会话消息含事件重建数据、
   提问历史写入、第二轮问答日志按序追加。
另含 POST /api/ask 同步链路（mock react_agent.run_query）。

注：spec 中「session_id 不存在时自动补建」「mode 省略时取会话保存的检索模式」
两条与实现不符，已由 test_cases/webui/test_api_ask.py 以 xfail 标注，此处不重复。
"""

import json

from sources.core import chat_history
from sources.webui import sessions as sessions_mod


# ---- 流式问答全链路 ----

def test_流式问答全链路(e2e_ws, helpers, agent_stub):
    # 1) 创建会话：接口返回字段 + 资产目录真实落盘
    h = helpers.post_json("/api/sessions", {"name": "e2e问答"})
    assert h.json["ok"] is True
    sid = h.json["session"]["id"]
    assets_dir = e2e_ws.assets / "e2e问答"
    assert assets_dir.is_dir()

    # 2) 流式提问：SSE 事件严格按序下发
    h = helpers.post_json("/api/ask/stream", {
        "query": "苹果手机芯片怎么样", "session_id": sid, "mode": "vector",
    })
    assert h.status == 200
    assert ("Content-Type", "text/event-stream; charset=utf-8") in h.headers_sent
    events = helpers.parse_sse(h.wfile.getvalue())
    assert [e["type"] for e in events] == [
        "thinking_token", "tool_call", "tool_result", "finalize_answer", "done"]
    assert events[-1]["metadata"] == [{"tool": "vector_retrieve"}]

    # webui 编排层把会话上下文透传给 agent（资产根目录 + 会话 ID）
    call = agent_stub["stream"][0]
    assert call["query"] == "苹果手机芯片怎么样"
    assert call["session_id"] == sid
    assert str(call["assets_root"]) == str(assets_dir)

    # 3) 会话日志 JSONL 真实落盘，严格 user → tool_call → tool_result → answer
    log_file = e2e_ws.session_logs / f"{sid}.jsonl"
    assert log_file.is_file()
    entries = sessions_mod.read_session_log(sid)
    assert [e["type"] for e in entries] == ["user", "tool_call", "tool_result", "answer"]
    assert entries[0]["text"] == "苹果手机芯片怎么样"
    assert entries[1]["tool"] == "vector_retrieve"
    assert entries[2]["result"] == "命中切片内容"
    assert entries[3]["text"] == "最终答案：这是确定性回答"
    # 每行均为独立合法 JSON（逐行解析不丢条目）
    raw_lines = [l for l in log_file.read_text(encoding="utf-8").splitlines() if l.strip()]
    assert len(raw_lines) == 4
    for line in raw_lines:
        assert json.loads(line)["ts"]

    # 4) 会话消息持久化：user + assistant（含本轮事件，供恢复时重建工具块）
    h = helpers.get_json(f"/api/sessions/{sid}")
    msgs = h.json["session"]["messages"]
    assert [m["role"] for m in msgs] == ["user", "assistant"]
    assert msgs[1]["content"] == "最终答案：这是确定性回答"
    assert [e["type"] for e in msgs[1]["events"]] == [
        "thinking_token", "tool_call", "tool_result", "finalize_answer", "done"]

    # 5) 首条问答触发自动命名（假 LLM 固定返回「智能标题」，后台线程执行），资产目录同步更名
    # 以会话名落库为准：rename_session 先改目录后写会话库，只看目录会读到旧名
    assert helpers.wait_until(
        lambda: helpers.get_json(f"/api/sessions/{sid}").json["session"]["name"] == "智能标题")
    assert not assets_dir.exists()
    assert (e2e_ws.assets / "智能标题").is_dir()
    h = helpers.get_json(f"/api/sessions/{sid}")
    assert h.json["session"]["name"] == "智能标题"

    # 6) 提问历史写入临时工作区
    assert "苹果手机芯片怎么样" in chat_history.load_history()
    h = helpers.get_json("/api/history")
    assert h.json["history"][0] == "苹果手机芯片怎么样"

    # 7) 第二轮问答：日志按序追加，消息累计 4 条
    h = helpers.post_json("/api/ask/stream", {
        "query": "续航呢", "session_id": sid, "mode": "vector",
    })
    entries = sessions_mod.read_session_log(sid)
    assert [e["type"] for e in entries] == [
        "user", "tool_call", "tool_result", "answer",
        "user", "tool_call", "tool_result", "answer"]
    h = helpers.get_json(f"/api/sessions/{sid}")
    assert len(h.json["session"]["messages"]) == 4


def test_同步问答全链路(e2e_ws, helpers, agent_stub):
    """POST /api/ask：同步返回结构 + 提问历史落盘。"""
    sid = helpers.post_json("/api/sessions", {}).json["session"]["id"]
    h = helpers.post_json("/api/ask", {
        "query": "什么是 RAG", "mode": "hybrid", "web_search": False})
    assert h.json["answer"] == "同步答案"
    assert h.json["tool_calls"] == ["vector_retrieve"]
    call = agent_stub["run"][0]
    assert call["mode"] == "hybrid" and call["web_search"] is False
    assert chat_history.load_history() == ["什么是 RAG"]


def test_流式问答异常时下发错误事件(e2e_ws, helpers, agent_stub, monkeypatch):
    """agent 流式执行抛异常：SSE 流尾部带 error 事件，连接不崩。"""
    from sources.agents import react_agent

    async def boom(query, **kwargs):
        raise RuntimeError("模型服务不可用")
        yield  # pragma: no cover

    monkeypatch.setattr(react_agent, "stream_query", boom)
    sid = helpers.post_json("/api/sessions", {}).json["session"]["id"]
    h = helpers.post_json("/api/ask/stream", {"query": "问题", "session_id": sid})
    events = helpers.parse_sse(h.wfile.getvalue())
    assert events[-1]["type"] == "error"
    assert "模型服务不可用" in events[-1]["message"]
    # 出错时 user 日志已记录、无 answer（spec：停止/出错也记录当时已有的部分）
    entries = sessions_mod.read_session_log(sid)
    assert [e["type"] for e in entries] == ["user"]
