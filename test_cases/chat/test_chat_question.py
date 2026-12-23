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
"""普通聊天（direct 模式）ask_user 与选项卡片事件测试。

覆盖：
- direct 模式注册聊天版 ask_user（任务模式只注册任务版，不重复）；
- 问题规整复用任务问题的分类规则（yes_no 固定选项 / choice 校验 / open 无选项）；
- 同一轮重复提问被拒绝，不覆盖已有问题；
- 流式链路：提问后本轮立即结束，事件顺序为 finalize_answer → chat_question → done，
  done 携带 awaiting_user，且不再继续执行其他工具；
- 未提问时 done 不带 awaiting_user，行为与改造前一致；
- 同步链路把问题与选项并入答案文本，避免空回答。
"""

import asyncio
from types import SimpleNamespace

import pytest

from sources.agents import agent_context as actx
from sources.agents import react_agent as ra
from sources.chat import clarify


@pytest.fixture(autouse=True)
def _clean_ctx():
    actx._reset_chat_question()
    actx._reset_metadata_ctx()
    actx._reset_file_ops_ctx()
    yield
    actx._reset_chat_question()
    actx._reset_metadata_ctx()
    actx._reset_file_ops_ctx()


class _FakeStreamAgent:
    def __init__(self, stream_fn):
        self._stream_fn = stream_fn

    def astream_events(self, payload, version=None, config=None):
        return self._stream_fn()


def _run_stream(**kwargs):
    async def _collect():
        return [ev async for ev in ra.stream_query("问题", **kwargs)]

    return asyncio.run(_collect())


# ---- 工具本体

def test_ask_user_sets_yes_no_options():
    out = clarify.ask_user.invoke(
        {"question_type": "yes_no", "question": "是否继续生成第二张图？"})
    assert "已向用户提出该问题" in out
    q = actx._get_chat_question()
    assert q["question_type"] == "yes_no"
    assert [o["label"] for o in q["options"]] == ["是", "否"]


def test_ask_user_choice_requires_options():
    out = clarify.ask_user.invoke(
        {"question_type": "choice", "question": "选哪个？", "options": ["只有一个"]})
    assert out.startswith("错误：")
    assert actx._get_chat_question() is None


def test_ask_user_choice_keeps_order():
    clarify.ask_user.invoke(
        {"question_type": "choice", "question": "猫是纯肉食动物（）",
         "options": ["对", "错"]})
    q = actx._get_chat_question()
    assert [o["label"] for o in q["options"]] == ["对", "错"]


def test_ask_user_open_has_no_options():
    clarify.ask_user.invoke(
        {"question_type": "open", "question": "你想了解哪方面？",
         "options": ["忽略我"]})
    q = actx._get_chat_question()
    assert q["question_type"] == "open"
    assert q["options"] == []


def test_ask_user_rejects_second_question_in_same_turn():
    clarify.ask_user.invoke(
        {"question_type": "yes_no", "question": "先问第一个"})
    out = clarify.ask_user.invoke(
        {"question_type": "yes_no", "question": "再问第二个"})
    assert out.startswith("错误：")
    assert actx._get_chat_question()["question"] == "先问第一个"


# ---- 流式链路

def test_stream_ask_user_emits_chat_question_and_stops(monkeypatch):
    def _events():
        async def gen():
            yield {"event": "on_chat_model_start", "data": {}}
            yield {"event": "on_chat_model_stream",
                   "data": {"chunk": SimpleNamespace(content="喵～题目来啦：")}}
            yield {"event": "on_chat_model_end",
                   "data": {"output": SimpleNamespace(
                       tool_calls=[{"name": "ask_user"}], content="")}}
            yield {"event": "on_tool_start", "name": "ask_user",
                   "data": {"input": {"question_type": "choice",
                                      "question": "判断题：猫是纯肉食动物。",
                                      "options": ["对", "错"]}}}
            clarify.ask_user.invoke(
                {"question_type": "choice",
                 "question": "判断题：猫是纯肉食动物。", "options": ["对", "错"]})
            yield {"event": "on_tool_end", "name": "ask_user",
                   "data": {"output": SimpleNamespace(content="已向用户提出该问题")}}
            # 提问后本轮应结束：后续工具事件不应再被消费
            yield {"event": "on_tool_start", "name": "read_file",
                   "data": {"input": {"path": "a.md"}}}
        return gen()

    agent = _FakeStreamAgent(_events)
    monkeypatch.setattr(
        ra, "get_agent",
        lambda web_search=False, mode="auto", level="off", extra_body=None: agent)
    events = _run_stream()
    types = [e["type"] for e in events]

    assert types == ["thinking_token", "tool_call", "tool_result",
                     "finalize_answer", "chat_question", "done"]
    assert events[3] == {"type": "finalize_answer", "text": "喵～题目来啦："}
    q = events[4]["question"]
    assert q["question_type"] == "choice"
    assert [o["label"] for o in q["options"]] == ["对", "错"]
    assert events[5]["awaiting_user"] is True


def test_stream_without_question_has_no_awaiting_user(monkeypatch):
    def _events():
        async def gen():
            yield {"event": "on_chat_model_end",
                   "data": {"output": SimpleNamespace(tool_calls=[], content="答案")}}
        return gen()

    agent = _FakeStreamAgent(_events)
    monkeypatch.setattr(
        ra, "get_agent",
        lambda web_search=False, mode="auto", level="off", extra_body=None: agent)
    events = _run_stream()
    assert [e["type"] for e in events] == ["finalize_answer", "done"]
    assert "awaiting_user" not in events[-1]


# ---- 同步链路

def test_run_query_merges_question_into_answer(monkeypatch):
    def _side_effect():
        clarify.ask_user.invoke(
            {"question_type": "choice", "question": "猫是纯肉食动物（）",
             "options": ["对", "错"]})

    class _FakeInvokeAgent:
        def invoke(self, payload, config=None):
            _side_effect()
            return {"messages": [SimpleNamespace(type="ai", content="")]}

    monkeypatch.setattr(
        ra, "get_agent",
        lambda web_search=False, mode="auto", level="off", extra_body=None:
        _FakeInvokeAgent())
    out = ra.run_query("出一道判断题")
    assert "猫是纯肉食动物" in out["answer"]
    assert "对 / 错" in out["answer"]
    # 同步链路收尾后清空上下文，避免影响同一线程的后续请求
    assert actx._get_chat_question() is None
