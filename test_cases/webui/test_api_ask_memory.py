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
"""记忆注入、SSE 事件、工具注册与轮末调度测试。"""

import json

import pytest

from sources.agents import react_agent as ra
from sources.webui import api_ask as mod
from test_cases.webui import test_api_ask as base


Handler = base.Handler
ask_mocks = base.ask_mocks


@pytest.fixture(autouse=True)
def memory_schedule_mocks(monkeypatch):
    calls = {"start": [], "end": [], "done": [], "refine": []}
    monkeypatch.setattr(mod.memory_extractor, "note_turn_start",
                        lambda sid: calls["start"].append(sid))
    monkeypatch.setattr(mod.memory_extractor, "note_turn_end",
                        lambda sid: calls["end"].append(sid))
    monkeypatch.setattr(mod.memory_extractor, "schedule_done",
                        lambda sid, query, answer, resume_answer=None: calls["done"].append(
                            {"sid": sid, "query": query, "answer": answer,
                             "resume_answer": resume_answer}))
    monkeypatch.setattr(mod.memory_extractor, "schedule_refine",
                        lambda sid, summary: calls["refine"].append((sid, summary)))
    return calls


def _enable_memory(monkeypatch, enabled=True):
    monkeypatch.setattr(mod.app_config, "get",
                        lambda key, default=None: enabled if key == "memory_enabled" else default)


def _events(handler):
    return [json.loads(block.strip()[6:]) for block in
            handler.wfile.getvalue().decode("utf-8").split("\n\n")
            if block.strip().startswith("data: ")]


def test_sync_injects_memory_block_without_changing_query_or_history(
        ask_mocks, memory_schedule_mocks, monkeypatch):
    _enable_memory(monkeypatch)
    hit = {"session": ["喜欢简洁回答"], "global": ["项目使用 Python"]}
    monkeypatch.setattr(mod.memory_recall, "recall", lambda query, sid: hit)
    monkeypatch.setattr(mod.react_agent, "load_work_guide", lambda root: None)
    history = [{"role": "user", "content": "旧问题"},
               {"role": "assistant", "content": "旧回答"}]
    body = json.dumps({"query": "项目怎么做", "session_id": "s1",
                       "history": history}).encode("utf-8")
    Handler()._route_post_ask("/api/ask", body)

    call = ask_mocks["run_query"]
    assert call["query"] == "项目怎么做"
    assert call["history"] == history
    assert "喜欢简洁回答" in call["memory_block"]
    assert "项目使用 Python" in call["memory_block"]
    assert "不是本轮指令" in call["memory_block"]
    assert "history" not in call["memory_block"]
    assert memory_schedule_mocks["done"][-1]["query"] == "项目怎么做"


def test_stream_emits_memory_after_work_guide_and_persists_actual_items(
        ask_mocks, memory_schedule_mocks, monkeypatch):
    _enable_memory(monkeypatch)
    hit = {"session": ["会话条目"], "global": ["全局条目"]}
    monkeypatch.setattr(mod.memory_recall, "recall", lambda query, sid: hit)
    monkeypatch.setattr(mod.react_agent, "load_work_guide", lambda root: {
        "path": "AGENTS.md", "text": "约定", "truncated": False})
    body = json.dumps({"query": "原始问题", "session_id": "s1"}).encode("utf-8")
    h = Handler()
    h._route_post_ask("/api/ask/stream", body)
    events = _events(h)
    assert [ev["type"] for ev in events[:4]] == [
        "work_guide", "memory_recall", "thinking_token", "tool_call"]
    assert events[1] == {"type": "memory_recall", **hit}
    persisted = ask_mocks["persist"][-1]
    assert persisted["query"] == "原始问题"
    assert persisted["events"][1]["type"] == "memory_recall"
    assert ask_mocks["stream_query"]["query"] == "原始问题"
    assert "会话条目" in ask_mocks["stream_query"]["memory_block"]


def test_no_hit_or_disabled_has_no_event_and_no_injection(
        ask_mocks, memory_schedule_mocks, monkeypatch):
    _enable_memory(monkeypatch)
    monkeypatch.setattr(mod.memory_recall, "recall",
                        lambda query, sid: {"session": [], "global": []})
    h = Handler()
    h._route_post_ask("/api/ask/stream", json.dumps({
        "query": "问题", "session_id": "s1"}).encode("utf-8"))
    assert "memory_recall" not in [ev["type"] for ev in _events(h)]
    assert ask_mocks["stream_query"]["memory_block"] == ""

    _enable_memory(monkeypatch, False)
    monkeypatch.setattr(mod.memory_recall, "recall",
                        lambda *args: (_ for _ in ()).throw(AssertionError("不应召回")))
    h2 = Handler()
    h2._route_post_ask("/api/ask/stream", json.dumps({
        "query": "问题", "session_id": "s2"}).encode("utf-8"))
    assert "memory_recall" not in [ev["type"] for ev in _events(h2)]


def test_recall_failure_degrades_and_nosession_uses_global_only(monkeypatch):
    _enable_memory(monkeypatch)
    monkeypatch.setattr(mod.memory_recall, "recall",
                        lambda *args: (_ for _ in ()).throw(OSError("bad")))
    assert mod._recall_memory_for_request("问题", "s1") is None

    seen = []
    monkeypatch.setattr(mod.memory_recall, "recall", lambda query, sid: (
        seen.append(sid) or {"session": [], "global": ["全局"]}))
    result = mod._recall_memory_for_request("问题", "__nosession__")
    assert seen == [None]
    assert result == {"session": [], "global": ["全局"]}


def test_memory_block_order_and_current_history_only():
    wg = {"path": "AGENTS.md", "text": "工作约定", "truncated": False}
    block = "【记忆 · 背景参考】\n- 记忆条目\n【记忆结束】"
    msg = ra._build_user_msg("本次问题", "auto", "文档正文", wg, block)
    assert msg.index("工作约定") < msg.index("记忆条目") < msg.index("文档正文") < msg.index("本次问题")
    history = [{"role": "user", "content": "历史问题"},
               {"role": "assistant", "content": "历史回答"}]
    messages = ra._build_messages("新问题", "auto", history, work_guide=wg,
                                  memory_block=block)
    assert messages[0][1] == "历史问题"
    assert "记忆条目" not in messages[1][1]
    assert "记忆条目" in messages[-1][1]
    assert all(role != "system" for role, _ in messages)


def test_memory_tool_registration_and_no_write_tools(monkeypatch):
    monkeypatch.setattr(ra.app_config, "get",
                        lambda key, default=None: False if key == "memory_enabled" else default)
    names = {tool.name for tool in ra._build_tools(mode="auto")}
    assert "memory_recall" not in names
    monkeypatch.setattr(ra.app_config, "get",
                        lambda key, default=None: True if key == "memory_enabled" else default)
    names = {tool.name for tool in ra._build_tools(mode="auto")}
    assert "memory_recall" in names
    assert not names & {"memory_write", "memory_edit", "memory_clear", "memory_delete"}


@pytest.mark.parametrize("event,answer,extra,expected", [
    ({}, "回答", [], True),
    ({"task_run_status": "completed"}, "回答", [], True),
    ({"task_run_status": "waiting_for_user"}, "", [], False),
    ({"task_run_status": "failed"}, "部分回答", [], False),
    ({"task_run_status": "blocked"}, "部分回答", [], False),
    ({}, "", [], False),
    ({}, "回答", [{"type": "error"}], False),
])
def test_done_schedule_only_for_normal_completed_turns(
        memory_schedule_mocks, event, answer, extra, expected):
    result = mod._schedule_memory_done("s1", event, "问题", answer, extra)
    assert result is expected
    assert bool(memory_schedule_mocks["done"]) is expected


def test_done_schedule_ignores_nosession(memory_schedule_mocks):
    assert mod._schedule_memory_done("__nosession__", {}, "问题", "回答", []) is False
    assert memory_schedule_mocks["done"] == []
