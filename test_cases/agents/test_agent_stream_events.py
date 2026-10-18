"""react_agent 问答与流式输出测试（specs/问答与流式输出.md react_agent 侧）。

覆盖验收标准：
- run_query 同步返回 {answer, tool_calls, metadata}，答案取最后一条非工具消息，
  tool_calls 收集自各消息的 tool_calls，metadata 为本轮收集的检索元数据；
- recursion_limit 取自设置页 agent_max_rounds：合法档位（25~100）原样传入，
  非法值（越界/非数字/空）回退默认 30；run_query/stream_query 均将其传入 config；
- stream_query 按 thinking_token → tool_call/tool_result → finalize_answer → done
  顺序构造 SSE 事件；
- tool_call 事件的输入摘要规则（query / path+content 字符数 / new_name 箭头 /
  非 dict 截断）；
- tool_result 事件仅三个检索工具附带 metadata，非检索工具 metadata 为 None；
  工具输出统一转文本并按 2000 字符截断；
- finalize_answer 携带完整答案全文；
- error 事件：agent 流中途抛异常时下发一条 error 事件，且仍以下发 done 收尾；
- done 事件携带本轮 metadata 与 file_ops 标记；
- agent_context 本轮 metadata / file_ops 记录：每轮问答开始时重置、
  工具执行时追加、按请求隔离；
- 非法 mode 回退为 auto。

所有 LangChain agent 创建与 LLM 调用均通过假 agent 隔离，不发生真实网络访问。
"""

import asyncio
import json
from types import SimpleNamespace

import pytest
from langgraph.errors import GraphRecursionError

from sources.agents import react_agent as ra
from sources.core import app_config


# ---- 测试替身与工具函数

class _FakeInvokeAgent:
    """假同步 agent：invoke 返回预设结果 / 抛预设异常，并记录传入的 config。"""

    def __init__(self, result=None, exc=None, side_effect=None):
        self.result = result
        self.exc = exc
        self.side_effect = side_effect
        self.config = None

    def invoke(self, payload, config=None):
        self.config = config
        if self.exc is not None:
            raise self.exc
        if self.side_effect is not None:
            self.side_effect()
        return self.result


class _FakeStreamAgent:
    """假流式 agent：astream_events 回放预设的异步事件序列，并记录传入的 config。"""

    def __init__(self, stream_fn):
        self._stream_fn = stream_fn
        self.config = None

    def astream_events(self, payload, version=None, config=None):
        self.config = config
        return self._stream_fn()


def _msg(type_, content="", tool_calls=None):
    """构造消息替身（SimpleNamespace 具备 tool_calls/additional_kwargs 之外的属性访问）。"""
    return SimpleNamespace(type=type_, content=content, tool_calls=tool_calls)


def _patch_config(monkeypatch, **overrides):
    """按用例覆盖 app_config.get 的个别键，其余键回退默认值。"""

    def fake_get(key):
        return overrides.get(key, app_config.DEFAULTS.get(key))

    monkeypatch.setattr(app_config, "get", fake_get)


def _run_stream(agent, **kwargs):
    """以假流式 agent 执行 stream_query 并收集全部事件。"""

    async def _collect():
        return [ev async for ev in ra.stream_query("问题", **kwargs)]

    return asyncio.run(_collect())


@pytest.fixture(autouse=True)
def _clean_ctx():
    """每个用例前后复位请求级上下文，保证隔离。"""
    ra._reset_metadata_ctx()
    ra._reset_file_ops_ctx()
    ra._set_assets_root(None)
    ra._set_session_id(None)
    yield
    ra._reset_metadata_ctx()
    ra._reset_file_ops_ctx()
    ra._set_assets_root(None)
    ra._set_session_id(None)


# ---- recursion_limit 取值

@pytest.mark.parametrize("value,expected", [
    (25, 25), (30, 30), (55, 55), (100, 100),   # 合法档位（25~100）原样采用
    (10, 30), (200, 30),                         # 越界回退默认 30
    ("abc", 30), (None, 30), ("", 30),           # 非法值回退默认 30
])
def test_recursion_limit_value(monkeypatch, value, expected):
    _patch_config(monkeypatch, agent_max_rounds=value)
    assert ra._recursion_limit() == expected


def test_run_query_passes_recursion_limit(monkeypatch):
    """run_query 把设置页轮数作为 recursion_limit 传入 agent.invoke。"""
    _patch_config(monkeypatch, agent_max_rounds=45)
    agent = _FakeInvokeAgent(result={"messages": [_msg("ai", "答案")]})
    monkeypatch.setattr(ra, "get_agent", lambda web_search=False, mode="auto": agent)
    ra.run_query("问题")
    assert agent.config == {"recursion_limit": 45}


def test_stream_query_passes_recursion_limit(monkeypatch):
    """stream_query 把设置页轮数作为 recursion_limit 传入 astream_events。"""
    _patch_config(monkeypatch, agent_max_rounds=80)

    async def _events():
        yield {"event": "on_chat_model_end",
               "data": {"output": SimpleNamespace(tool_calls=[], content="答案")}}

    agent = _FakeStreamAgent(_events)
    monkeypatch.setattr(ra, "get_agent", lambda web_search=False, mode="auto": agent)
    _run_stream(agent)
    assert agent.config == {"recursion_limit": 80}


# ---- run_query 同步问答

def test_run_query_returns_answer_tool_calls_metadata(monkeypatch):
    """同步问答：答案取最后一条非工具消息，tool_calls 收集全部调用名。"""
    messages = [
        _msg("human", "问题"),
        _msg("ai", "", tool_calls=[{"name": "vector_retrieve"}]),
        _msg("tool", "检索结果"),
        _msg("ai", "最终答案"),
    ]

    def _side():
        ra._append_metadata({"tool": "vector_retrieve", "query": "问题"})

    agent = _FakeInvokeAgent(result={"messages": messages}, side_effect=_side)
    monkeypatch.setattr(ra, "get_agent", lambda web_search=False, mode="auto": agent)
    out = ra.run_query("问题")
    assert out["answer"] == "最终答案"
    assert out["tool_calls"] == ["vector_retrieve"]
    assert out["metadata"] == [{"tool": "vector_retrieve", "query": "问题"}]


def test_run_query_empty_answer_fallback(monkeypatch):
    """无有效回答消息时答案为兜底文案。"""
    agent = _FakeInvokeAgent(result={"messages": [_msg("tool", "只有工具输出")]})
    monkeypatch.setattr(ra, "get_agent", lambda web_search=False, mode="auto": agent)
    assert ra.run_query("问题")["answer"] == "（未能生成回答）"


def test_run_query_resets_turn_metadata_and_file_ops(monkeypatch):
    """每轮问答开始时重置本轮 metadata 与文件操作记录（不串上一轮）。"""
    ra._append_metadata({"tool": "上一轮的残留"})
    ra._flag_file_ops()

    def _side():
        ra._append_metadata({"tool": "本轮"})

    agent = _FakeInvokeAgent(result={"messages": [_msg("ai", "答案")]}, side_effect=_side)
    monkeypatch.setattr(ra, "get_agent", lambda web_search=False, mode="auto": agent)
    out = ra.run_query("问题")
    assert out["metadata"] == [{"tool": "本轮"}]
    assert ra._file_ops_flagged() is False  # 本轮未发生文件操作，标记已被重置


@pytest.mark.parametrize("entry", ["run_query", "stream_query"])
def test_invalid_mode_falls_back_to_auto(monkeypatch, entry):
    """非法 mode 回退为 auto（get_agent 收到的模式为 auto）。"""
    seen = {}

    def fake_get_agent(web_search=False, mode="auto"):
        seen["mode"] = mode
        if entry == "run_query":
            return _FakeInvokeAgent(result={"messages": [_msg("ai", "答案")]})

        async def _events():
            yield {"event": "on_chat_model_end",
                   "data": {"output": SimpleNamespace(tool_calls=[], content="答案")}}

        return _FakeStreamAgent(_events)

    monkeypatch.setattr(ra, "get_agent", fake_get_agent)
    if entry == "run_query":
        ra.run_query("问题", mode="bogus")
    else:
        _run_stream(None, mode="bogus")
    assert seen["mode"] == "auto"


# ---- stream_query 事件序列

def test_stream_full_event_sequence(monkeypatch):
    """事件顺序：thinking_token → tool_call → tool_result → finalize_answer → done。"""
    meta = {"tool": "vector_retrieve", "query": "梅西"}

    async def _events():
        yield {"event": "on_chat_model_start", "data": {}}
        yield {"event": "on_chat_model_stream",
               "data": {"chunk": SimpleNamespace(content="思考中")}}
        # 带 tool_calls 的 LLM 消息：仍为推理，不发 finalize_answer
        yield {"event": "on_chat_model_end",
               "data": {"output": SimpleNamespace(
                   tool_calls=[{"name": "vector_retrieve"}], content="")}}
        yield {"event": "on_tool_start", "name": "vector_retrieve",
               "data": {"input": {"query": "梅西"}}}
        ra._append_metadata(meta)  # 模拟检索工具执行时收集元数据
        yield {"event": "on_tool_end", "name": "vector_retrieve",
               "data": {"output": SimpleNamespace(content="检索结果文本")}}
        yield {"event": "on_chat_model_start", "data": {}}
        # 不带 tool_calls 的 LLM 消息：最终回答
        yield {"event": "on_chat_model_end",
               "data": {"output": SimpleNamespace(tool_calls=[], content="最终答案")}}

    agent = _FakeStreamAgent(_events)
    monkeypatch.setattr(ra, "get_agent", lambda web_search=False, mode="auto": agent)
    events = _run_stream(agent)

    assert [e["type"] for e in events] == [
        "thinking_token", "tool_call", "tool_result", "finalize_answer", "done"]

    assert events[0] == {"type": "thinking_token", "text": "思考中"}
    assert events[1] == {"type": "tool_call", "tool": "vector_retrieve", "input": "梅西"}
    # 检索工具的 tool_result 附带本轮元数据
    assert events[2]["type"] == "tool_result"
    assert events[2]["tool"] == "vector_retrieve"
    assert events[2]["metadata"] == meta
    assert events[2]["output"] == "检索结果文本"
    # finalize_answer 携带完整答案全文
    assert events[3] == {"type": "finalize_answer", "text": "最终答案"}
    # done 携带本轮 metadata 与 file_ops
    assert events[4] == {"type": "done", "metadata": [meta], "file_ops": False}


def test_stream_tool_result_metadata_only_for_retrieval_tools(monkeypatch):
    """tool_result 仅三个检索工具附带 metadata；非检索工具 metadata 为 None。"""

    async def _events():
        ra._append_metadata({"tool": "vector_retrieve", "query": "q"})
        yield {"event": "on_tool_end", "name": "vector_retrieve",
               "data": {"output": SimpleNamespace(content="r")}}
        yield {"event": "on_tool_end", "name": "get_current_datetime",
               "data": {"output": SimpleNamespace(content="2026-10-18 12:00:00 星期日")}}

    agent = _FakeStreamAgent(_events)
    monkeypatch.setattr(ra, "get_agent", lambda web_search=False, mode="auto": agent)
    events = _run_stream(agent)
    results = [e for e in events if e["type"] == "tool_result"]
    assert results[0]["metadata"] == {"tool": "vector_retrieve", "query": "q"}
    assert results[1]["metadata"] is None


def test_stream_tool_call_input_summary(monkeypatch):
    """tool_call 输入摘要：query / path+内容字符数 / new_name 箭头 / 非 dict 截断。"""

    async def _events():
        yield {"event": "on_tool_start", "name": "vector_retrieve",
               "data": {"input": {"query": "查一下"}}}
        yield {"event": "on_tool_start", "name": "write_file_content",
               "data": {"input": {"path": "a.md", "content": "甲乙丙"}}}
        yield {"event": "on_tool_start", "name": "rename_file",
               "data": {"input": {"path": "a.md", "new_name": "b.md"}}}
        yield {"event": "on_tool_start", "name": "odd_tool",
               "data": {"input": "x" * 150}}

    agent = _FakeStreamAgent(_events)
    monkeypatch.setattr(ra, "get_agent", lambda web_search=False, mode="auto": agent)
    inputs = [e["input"] for e in _run_stream(agent) if e["type"] == "tool_call"]
    assert inputs[0] == "查一下"
    assert inputs[1] == "a.md（3 字符）"
    assert inputs[2] == "a.md → b.md"
    assert inputs[3] == "x" * 100  # 非 dict 输入截断至 100 字符


def test_stream_tool_result_output_truncated_and_blocks_joined(monkeypatch):
    """tool_result 输出统一转文本并按 2000 字符截断；结构化 content blocks 拼接。"""

    async def _events():
        yield {"event": "on_tool_end", "name": "read_file",
               "data": {"output": SimpleNamespace(content="长" * 2500)}}
        yield {"event": "on_tool_end", "name": "t2",
               "data": {"output": SimpleNamespace(
                   content=[{"text": "部分一"}, "部分二", {"other": 1}])}}

    agent = _FakeStreamAgent(_events)
    monkeypatch.setattr(ra, "get_agent", lambda web_search=False, mode="auto": agent)
    results = [e for e in _run_stream(agent) if e["type"] == "tool_result"]
    assert results[0]["output"].startswith("长" * 100)
    assert results[0]["output"].endswith("…（内容已截断）")
    assert "长" * 2001 not in results[0]["output"]
    assert results[1]["output"] == "部分一部分二"


def test_stream_error_event_then_done(monkeypatch):
    """agent 流中途抛异常：下发 error 事件（类型: 消息），问答不中断，仍以下发 done 收尾。"""

    async def _events():
        yield {"event": "on_chat_model_stream",
               "data": {"chunk": SimpleNamespace(content="半截思考")}}
        raise ValueError("爆炸")

    agent = _FakeStreamAgent(_events)
    monkeypatch.setattr(ra, "get_agent", lambda web_search=False, mode="auto": agent)
    events = _run_stream(agent)
    assert [e["type"] for e in events] == ["thinking_token", "error", "done"]
    assert events[1]["message"] == "ValueError: 爆炸"
    assert events[2]["type"] == "done"


def test_stream_done_carries_file_ops_flag(monkeypatch):
    """本轮发生过文件操作时 done 的 file_ops 为真；未发生时为假（含上轮残留重置）。"""

    async def _events_with_op():
        ra._flag_file_ops()  # 模拟本轮文件操作工具执行成功
        yield {"event": "on_chat_model_end",
               "data": {"output": SimpleNamespace(tool_calls=[], content="答案")}}

    agent = _FakeStreamAgent(_events_with_op)
    monkeypatch.setattr(ra, "get_agent", lambda web_search=False, mode="auto": agent)
    done = [e for e in _run_stream(agent) if e["type"] == "done"][0]
    assert done["file_ops"] is True

    # 上轮遗留的标记在新一轮开始时被重置
    ra._flag_file_ops()

    async def _events_no_op():
        yield {"event": "on_chat_model_end",
               "data": {"output": SimpleNamespace(tool_calls=[], content="答案")}}

    agent2 = _FakeStreamAgent(_events_no_op)
    monkeypatch.setattr(ra, "get_agent", lambda web_search=False, mode="auto": agent2)
    done2 = [e for e in _run_stream(agent2) if e["type"] == "done"][0]
    assert done2["file_ops"] is False


# ---- spec 期望但实现未达成的行为（疑似 bug，xfail 标记）

@pytest.mark.xfail(reason="spec与实现不符：spec 要求达到 recursion_limit 时答案末尾追加"
                          "「已达到 React 智能体的最大执行轮次」提示，stream_query 目前"
                          "只把 GraphRecursionError 作为 error 事件下发",
                   strict=False)
def test_stream_recursion_limit_hint_appended(monkeypatch):
    """spec §5：达到最大执行轮次时答案末尾应出现提示文案。"""

    async def _events():
        yield {"event": "on_chat_model_stream",
               "data": {"chunk": SimpleNamespace(content="思考中")}}
        raise GraphRecursionError("Recursion limit of 30 reached")

    agent = _FakeStreamAgent(_events)
    monkeypatch.setattr(ra, "get_agent", lambda web_search=False, mode="auto": agent)
    events = _run_stream(agent)
    texts = [e.get("text", "") for e in events if e["type"] == "finalize_answer"]
    assert any("最大执行轮次" in t for t in texts)


@pytest.mark.xfail(reason="spec与实现不符：spec 要求达到 recursion_limit 时答案末尾追加"
                          "「最大执行轮次」提示，run_query 目前直接抛出 GraphRecursionError",
                   strict=False)
def test_run_query_recursion_limit_hint_appended(monkeypatch):
    agent = _FakeInvokeAgent(exc=GraphRecursionError("Recursion limit of 30 reached"))
    monkeypatch.setattr(ra, "get_agent", lambda web_search=False, mode="auto": agent)
    out = ra.run_query("问题")
    assert "最大执行轮次" in out["answer"]


@pytest.mark.xfail(reason="spec与实现不符：spec（问答与流式输出 §3、大模型资产文件操作工具 "
                          "验收标准）要求 done 事件携带「本轮文件操作列表」且与实际变更一致，"
                          "实现仅返回布尔标记 file_ops",
                   strict=False)
def test_done_file_ops_is_operation_list(monkeypatch):
    async def _events():
        ra._flag_file_ops()  # 模拟本轮发生过文件操作
        yield {"event": "on_chat_model_end",
               "data": {"output": SimpleNamespace(tool_calls=[], content="答案")}}

    agent = _FakeStreamAgent(_events)
    monkeypatch.setattr(ra, "get_agent", lambda web_search=False, mode="auto": agent)
    done = [e for e in _run_stream(agent) if e["type"] == "done"][0]
    assert isinstance(done["file_ops"], list)


@pytest.mark.xfail(reason="spec与实现不符：spec（问答与流式输出 §3）要求 done 事件携带 "
                          "token 用量 metadata，实现未采集任何 token 用量信息",
                   strict=False)
def test_done_contains_token_usage(monkeypatch):
    async def _events():
        yield {"event": "on_chat_model_end",
               "data": {"output": SimpleNamespace(tool_calls=[], content="答案")}}

    agent = _FakeStreamAgent(_events)
    monkeypatch.setattr(ra, "get_agent", lambda web_search=False, mode="auto": agent)
    done = [e for e in _run_stream(agent) if e["type"] == "done"][0]
    payload = json.dumps(done, ensure_ascii=False).lower()
    assert "token" in payload or "usage" in payload


# ---- agent_context 本轮记录

def test_agent_context_metadata_reset_and_copy():
    """metadata：每轮重置；_metadata_list 返回副本，外部修改不影响内部状态。"""
    from sources.agents import agent_context as ac

    ac._reset_metadata_ctx()
    ac._append_metadata({"a": 1})
    lst = ac._metadata_list()
    lst.append({"b": 2})
    assert ac._metadata_list() == [{"a": 1}]
    ac._reset_metadata_ctx()
    assert ac._metadata_list() == []


def test_agent_context_file_ops_flag_cycle():
    """file_ops 标记：重置 → 置位 → 再重置的完整周期。"""
    from sources.agents import agent_context as ac

    ac._reset_file_ops_ctx()
    assert ac._file_ops_flagged() is False
    ac._flag_file_ops()
    assert ac._file_ops_flagged() is True
    ac._reset_file_ops_ctx()
    assert ac._file_ops_flagged() is False


def test_agent_context_assets_root_and_session_id(tmp_path):
    """assets_root / session_id 的设置与读取。"""
    from sources.agents import agent_context as ac

    ac._set_assets_root(tmp_path)
    ac._set_session_id("s1")
    assert ac._get_assets_root() == tmp_path
    assert ac._get_session_id() == "s1"
    ac._set_assets_root(None)
    ac._set_session_id(None)
    assert ac._get_assets_root() is None
    assert ac._get_session_id() is None
