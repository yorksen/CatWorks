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
"""react_agent 问答与流式输出测试（specs/问答与流式输出.md react_agent 侧）。

覆盖验收标准：
- run_query 同步返回 {answer, tool_calls, metadata}，答案取最后一条非工具消息，
  tool_calls 收集自各消息的 tool_calls，metadata 为本轮收集的检索元数据；
- 单轮执行步数安全上限为固定值（与设置页对话轮数解耦），run_query/stream_query
  均以该值作为 recursion_limit 传入；达到安全上限时答案末尾追加提示文案；
- 对话轮数按「一条用户消息算一轮」统计（工具调用不计），超过设置页的上限时
  round_limit_notice 返回提示文案，未超过返回空串；
- stream_query 按 thinking_token → tool_call/tool_result → finalize_answer → done
  顺序构造 SSE 事件；
- tool_call 事件的输入摘要规则（query / path+content 字符数 / new_name 箭头 /
  非 dict 截断）；
- tool_result 事件仅三个检索工具附带 metadata，非检索工具 metadata 为 None；
  工具输出统一转文本并按 2000 字符截断；
- finalize_answer 携带完整答案全文；
- error 事件：agent 流中途抛异常时下发一条 error 事件，且仍以下发 done 收尾；
- done 事件携带本轮 metadata、文件操作列表 file_ops 与 token 用量 token_usage；
- agent_context 本轮 metadata / file_ops 记录：每轮问答开始时重置、
  工具执行时追加、按请求隔离；
- 非法 mode 回退为 auto。

所有 LangChain agent 创建与 LLM 调用均通过假 agent 隔离，不发生真实网络访问。
"""

import asyncio
import json
import time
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


# ---- recursion_limit：固定安全上限，与设置页对话轮数解耦

def test_recursion_limit_is_fixed_safety_cap(monkeypatch):
    """recursion_limit 为固定安全上限，不再随设置页轮数变化。"""
    _patch_config(monkeypatch, agent_max_turns=25)
    assert ra._recursion_limit() == 200
    _patch_config(monkeypatch, agent_max_turns=100)
    assert ra._recursion_limit() == 200


def test_run_query_passes_recursion_limit(monkeypatch):
    """run_query 把固定安全上限作为 recursion_limit 传入 agent.invoke。"""
    agent = _FakeInvokeAgent(result={"messages": [_msg("ai", "答案")]})
    monkeypatch.setattr(ra, "get_agent", lambda web_search=False, mode="auto", level="off", extra_body=None: agent)
    ra.run_query("问题")
    assert agent.config == {"recursion_limit": 200}


def test_stream_query_passes_recursion_limit(monkeypatch):
    """stream_query 把固定安全上限作为 recursion_limit 传入 astream_events。"""

    async def _events():
        yield {"event": "on_chat_model_end",
               "data": {"output": SimpleNamespace(tool_calls=[], content="答案")}}

    agent = _FakeStreamAgent(_events)
    monkeypatch.setattr(ra, "get_agent", lambda web_search=False, mode="auto", level="off", extra_body=None: agent)
    _run_stream(agent)
    assert agent.config == {"recursion_limit": 200}


# ---- 对话轮数统计与超限提示

@pytest.mark.parametrize("history,expected", [
    ([], 1),
    ([{"role": "user", "content": "a"}], 2),
    ([{"role": "user", "content": "a"}, {"role": "assistant", "content": "b"}], 2),
    ([{"role": "user", "content": "a"}, {"role": "assistant", "content": "b"},
      {"role": "user", "content": "c"}], 3),
    ("bad", 1),
])
def test_conversation_round_count(history, expected):
    """一条用户消息算一轮（工具调用不计），含本轮提问。"""
    assert ra.conversation_round_count(history) == expected


def test_round_limit_notice_within_limit(monkeypatch):
    """未超过设置上限时不返回提示。"""
    _patch_config(monkeypatch, agent_max_turns=50)
    history = [{"role": "user", "content": "x"}] * 48   # 48 + 本轮 1 = 49 轮
    assert ra.round_limit_notice(history) == ""


def test_round_limit_notice_exceeded(monkeypatch):
    """超过设置上限时返回带上限值的提示文案，且不影响本轮执行。"""
    _patch_config(monkeypatch, agent_max_turns=50)
    history = [{"role": "user", "content": "x"}] * 50   # 50 + 本轮 1 = 51 轮
    notice = ra.round_limit_notice(history)
    assert "当前对话轮数已超过设置的上限（50 轮）" in notice
    assert "影响生成质量" in notice


def test_finalize_does_not_backup_chat_images(monkeypatch, tmp_path):
    """聊天正文里的临时图片引用不做资产备份（未落盘时资产目录不应出现图片）。"""
    calls = []
    monkeypatch.setattr(
        ra.tools_fileops, "_migrate_session_images_in_md",
        lambda *a, **k: calls.append(a) or ("", []),
    )
    answer = "![图](/api/session_ext_image?sid=s1&key=k.jpg)"

    async def _events():
        yield {"event": "on_chat_model_end",
               "data": {"output": SimpleNamespace(tool_calls=[], content=answer)}}

    agent = _FakeStreamAgent(_events)
    monkeypatch.setattr(ra, "get_agent", lambda web_search=False, mode="auto", level="off", extra_body=None: agent)
    events = _run_stream(agent, assets_root=tmp_path, session_id="s1")

    finals = [e for e in events if e["type"] == "finalize_answer"]
    assert finals == [{"type": "finalize_answer", "text": answer}]
    assert calls == []                       # 不再触发任何图片迁移/备份
    assert not (tmp_path / "images").exists()  # 资产目录未落任何预览图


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
    monkeypatch.setattr(ra, "get_agent", lambda web_search=False, mode="auto", level="off", extra_body=None: agent)
    out = ra.run_query("问题")
    assert out["answer"] == "最终答案"
    assert out["tool_calls"] == ["vector_retrieve"]
    assert out["metadata"] == [{"tool": "vector_retrieve", "query": "问题"}]


def test_run_query_empty_answer_fallback(monkeypatch):
    """无有效回答消息时答案为兜底文案。"""
    agent = _FakeInvokeAgent(result={"messages": [_msg("tool", "只有工具输出")]})
    monkeypatch.setattr(ra, "get_agent", lambda web_search=False, mode="auto", level="off", extra_body=None: agent)
    assert ra.run_query("问题")["answer"] == "（未能生成回答）"


def test_run_query_resets_turn_metadata_and_file_ops(monkeypatch):
    """每轮问答开始时重置本轮 metadata 与文件操作记录（不串上一轮）。"""
    ra._append_metadata({"tool": "上一轮的残留"})
    ra._flag_file_ops()

    def _side():
        ra._append_metadata({"tool": "本轮"})

    agent = _FakeInvokeAgent(result={"messages": [_msg("ai", "答案")]}, side_effect=_side)
    monkeypatch.setattr(ra, "get_agent", lambda web_search=False, mode="auto", level="off", extra_body=None: agent)
    out = ra.run_query("问题")
    assert out["metadata"] == [{"tool": "本轮"}]
    assert ra._file_ops_flagged() is False  # 本轮未发生文件操作，标记已被重置


@pytest.mark.parametrize("entry", ["run_query", "stream_query"])
def test_invalid_mode_falls_back_to_auto(monkeypatch, entry):
    """非法 mode 回退为 auto（get_agent 收到的模式为 auto）。"""
    seen = {}

    def fake_get_agent(web_search=False, mode="auto", level="off", extra_body=None):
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
    monkeypatch.setattr(ra, "get_agent", lambda web_search=False, mode="auto", level="off", extra_body=None: agent)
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
    # done 携带本轮 metadata、文件操作列表、token 用量与完整思考过程
    assert events[4] == {"type": "done", "metadata": [meta],
                         "file_ops": [], "token_usage": {},
                         "reasoning_content": ""}


def test_stream_tool_result_metadata_only_for_retrieval_tools(monkeypatch):
    """tool_result 仅三个检索工具附带 metadata；非检索工具 metadata 为 None。"""

    async def _events():
        ra._append_metadata({"tool": "vector_retrieve", "query": "q"})
        yield {"event": "on_tool_end", "name": "vector_retrieve",
               "data": {"output": SimpleNamespace(content="r")}}
        yield {"event": "on_tool_end", "name": "get_current_datetime",
               "data": {"output": SimpleNamespace(content="2026-10-18 12:00:00 星期日")}}

    agent = _FakeStreamAgent(_events)
    monkeypatch.setattr(ra, "get_agent", lambda web_search=False, mode="auto", level="off", extra_body=None: agent)
    events = _run_stream(agent)
    results = [e for e in events if e["type"] == "tool_result"]
    assert results[0]["metadata"] == {"tool": "vector_retrieve", "query": "q"}
    assert results[1]["metadata"] is None


def test_stream_tool_call_input_summary(monkeypatch):
    """tool_call 输入摘要：query / path+内容字符数 / name / offset / new_name 箭头 / 非 dict 截断。"""

    async def _events():
        yield {"event": "on_tool_start", "name": "vector_retrieve",
               "data": {"input": {"query": "查一下"}}}
        yield {"event": "on_tool_start", "name": "write_file_content",
               "data": {"input": {"path": "a.md", "content": "甲乙丙"}}}
        yield {"event": "on_tool_start", "name": "rename_file",
               "data": {"input": {"path": "a.md", "new_name": "b.md"}}}
        yield {"event": "on_tool_start", "name": "read_ext_file",
               "data": {"input": {"name": "报告（终稿）.docx", "limit": 8000}}}
        yield {"event": "on_tool_start", "name": "read_kb_file",
               "data": {"input": {"name": "标准.pdf", "offset": 8000}}}
        yield {"event": "on_tool_start", "name": "odd_tool",
               "data": {"input": "x" * 150}}
        yield {"event": "on_tool_start", "name": "generate_video",
               "data": {"input": {"prompt": "一只橘猫走过绿荫街道", "path": ""}}}
        yield {"event": "on_tool_start", "name": "generate_video",
               "data": {"input": {"prompt": "长" * 100}}}
        # 媒体工具：气泡仍用简短摘要，log_input 另存素材参数便于事后审计
        yield {"event": "on_tool_start", "name": "generate_video",
               "data": {"input": {"prompt": "首帧开场", "duration": 5,
                                  "ratio": "16:9", "first_frame": "img_red.png"}}}
        yield {"event": "on_tool_start", "name": "merge_videos",
               "data": {"input": {"sources": ["seg_002.mp4", "seg_001.mp4"]}}}
        # 识图类工具：参数名是 reference，气泡需显示识的是哪张图片
        yield {"event": "on_tool_start", "name": "describe_image",
               "data": {"input": {"reference": "images/cat.png", "question": "图里有什么"}}}
        yield {"event": "on_tool_start", "name": "get_image_info",
               "data": {"input": {"reference": "images/翘嘴鱼-侧视.png"}}}
        # 其它工具关键参数：图类型 / 复制目标 / 媒体源与输出 / 批量编辑处数 / 未知工具回退
        yield {"event": "on_tool_start", "name": "mermaid_syntax",
               "data": {"input": {"diagram_type": "flowchart"}}}
        yield {"event": "on_tool_start", "name": "copy_file",
               "data": {"input": {"path": "a.md", "target_dir": "docs"}}}
        yield {"event": "on_tool_start", "name": "split_audio",
               "data": {"input": {"source": "audio.mp3", "path": "seg_1.mp3",
                                  "segment_seconds": 60}}}
        yield {"event": "on_tool_start", "name": "patch_file",
               "data": {"input": {"path": "a.md",
                                  "diffs": [{"op": "replace"}, {"op": "delete"}]}}}
        yield {"event": "on_tool_start", "name": "unknown_tool",
               "data": {"input": {"foo": "bar"}}}

    agent = _FakeStreamAgent(_events)
    monkeypatch.setattr(ra, "get_agent", lambda web_search=False, mode="auto", level="off", extra_body=None: agent)
    events = [e for e in _run_stream(agent) if e["type"] == "tool_call"]
    inputs = [e["input"] for e in events]
    assert inputs[0] == "查一下"
    assert inputs[1] == "a.md（3 字符）"
    assert inputs[2] == "a.md → b.md"
    assert inputs[3] == "报告（终稿）.docx"          # 文件读取工具取 name（不再显示空串）
    assert inputs[4] == "标准.pdf offset=8000"        # 分页读取附起始偏移
    assert inputs[5] == "x" * 100  # 非 dict 输入截断至 100 字符
    assert "log_input" not in events[0]              # 非媒体工具不带明细字段

    # generate_video：无媒体参数时不带明细；有参数时明细含全部关键入参
    assert "log_input" not in events[6]
    assert "log_input" not in events[7]
    detail = events[8]["log_input"]
    assert inputs[8] == "首帧开场"                    # 前端气泡保持简短
    assert "duration=5" in detail and "ratio=16:9" in detail
    assert "first_frame=img_red.png" in detail
    # 图像 / 视频生成工具额外带 full_input 给前端可折叠详情块
    assert events[8]["full_input"]["prompt"] == "首帧开场"
    assert events[8]["full_input"]["duration"] == 5
    assert events[8]["full_input"]["ratio"] == "16:9"
    assert events[8]["full_input"]["first_frame"] == "img_red.png"
    # merge_videos：不是图像/视频生成工具，不带 full_input
    assert "full_input" not in events[9]
    # 非生成工具也不带 full_input
    assert "full_input" not in events[0]
    assert inputs[6] == "一只橘猫走过绿荫街道"          # 生成类工具回退取 prompt
    assert inputs[7] == "长" * 60                    # prompt 摘要截断至 60 字符
    # 识图类工具取 reference，气泡能看出识的是哪个图片文件
    assert inputs[10] == "images/cat.png"
    assert inputs[11] == "images/翘嘴鱼-侧视.png"
    # 其它工具的关键参数也要出现在气泡里
    assert inputs[9] == "素材 2 个：seg_002.mp4、seg_001.mp4"
    assert inputs[12] == "flowchart"                  # mermaid_syntax 取 diagram_type
    assert inputs[13] == "a.md → docs"                # 复制附目标目录
    assert inputs[14] == "audio.mp3 → seg_1.mp3"      # 媒体处理取 source 并附输出
    assert inputs[15] == "a.md 共 2 处修改"             # patch_file 附操作处数
    # patch_file 额外带 full_input：前端展开后可逐条查看 op 与具体改动
    assert events[15]["full_input"] == {
        "path": "a.md",
        "diffs": [{"op": "replace"}, {"op": "delete"}],
    }
    assert inputs[16] == "bar"                        # 未知工具回退首个短字符串参数


def test_stream_patch_file_full_input_json_and_optional(monkeypatch):
    """patch_file 的 full_input：JSON 文本可解析、只保留展示字段、无效输入不下发。"""

    async def _events():
        yield {"event": "on_tool_start", "name": "patch_file",
               "data": {"input": {"path": "b.md", "diffs":
                   '[{"op":"insert_after","anchor":"## 标题","content":"正文","extra":1}]'}}}
        yield {"event": "on_tool_start", "name": "patch_file",
               "data": {"input": {"path": "c.md", "diffs": "not-json"}}}
        yield {"event": "on_tool_start", "name": "patch_file",
               "data": {"input": {"path": "d.md", "diffs": []}}}

    agent = _FakeStreamAgent(_events)
    monkeypatch.setattr(ra, "get_agent", lambda web_search=False, mode="auto", level="off", extra_body=None: agent)
    events = [e for e in _run_stream(agent) if e["type"] == "tool_call"]
    assert events[0]["full_input"] == {
        "path": "b.md",
        "diffs": [{"op": "insert_after", "anchor": "## 标题", "content": "正文"}],
    }
    assert "full_input" not in events[1]
    assert "full_input" not in events[2]


def test_stream_video_references_full_input_includes_guide_image(monkeypatch):
    """generate_video_references 的 full_input 携带衔接帧 first_guide_image，供前端展开显示。"""

    async def _events():
        yield {"event": "on_tool_start", "name": "generate_video_references",
               "data": {"input": {"prompt": "延续上一段尾帧", "duration": 5,
                                  "references": ["人物设计/a.png"],
                                  "first_guide_image": "衔接帧/seg_001_last.png",
                                  "audio_url": "音频片段/seg_002.mp3"}}}
        # 未传衔接帧时 full_input 不含该键，前端不渲染空行
        yield {"event": "on_tool_start", "name": "generate_video_references",
               "data": {"input": {"prompt": "首段", "references": ["人物设计/a.png"]}}}

    agent = _FakeStreamAgent(_events)
    monkeypatch.setattr(ra, "get_agent", lambda web_search=False, mode="auto", level="off", extra_body=None: agent)
    events = [e for e in _run_stream(agent) if e["type"] == "tool_call"]
    full = events[0]["full_input"]
    assert full["first_guide_image"] == "衔接帧/seg_001_last.png"
    assert full["references"] == ["人物设计/a.png"]
    assert full["audio_url"] == "音频片段/seg_002.mp3"
    assert "first_guide_image" not in events[1]["full_input"]


def test_stream_tool_result_output_truncated_and_blocks_joined(monkeypatch):
    """tool_result 输出统一转文本并按 2000 字符截断；结构化 content blocks 拼接。"""

    async def _events():
        yield {"event": "on_tool_end", "name": "read_file",
               "data": {"output": SimpleNamespace(content="长" * 2500)}}
        yield {"event": "on_tool_end", "name": "t2",
               "data": {"output": SimpleNamespace(
                   content=[{"text": "部分一"}, "部分二", {"other": 1}])}}

    agent = _FakeStreamAgent(_events)
    monkeypatch.setattr(ra, "get_agent", lambda web_search=False, mode="auto", level="off", extra_body=None: agent)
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
    monkeypatch.setattr(ra, "get_agent", lambda web_search=False, mode="auto", level="off", extra_body=None: agent)
    events = _run_stream(agent)
    assert [e["type"] for e in events] == ["thinking_token", "error", "done"]
    assert events[1]["message"] == "ValueError: 爆炸"
    assert events[2]["type"] == "done"


# ---- 工具参数被截断的错误提示（spec 长文档读写不截断 AC-12）

def test_stream_invalid_tool_calls_emits_error_not_finalize(monkeypatch):
    """工具参数解析失败（疑似被截断）时下发 error 事件，不当作空回答 finalize。"""

    async def _events():
        yield {"event": "on_chat_model_end",
               "data": {"output": SimpleNamespace(
                   tool_calls=[], invalid_tool_calls=[{"name": "write_file_content"}],
                   content="")}}

    agent = _FakeStreamAgent(_events)
    monkeypatch.setattr(ra, "get_agent", lambda web_search=False, mode="auto", level="off", extra_body=None: agent)
    events = _run_stream(agent)
    types = [e["type"] for e in events]
    assert "error" in types
    assert "finalize_answer" not in types
    err = [e for e in events if e["type"] == "error"][0]
    assert "截断" in err["message"] and "append_file_content" in err["message"]


def test_stream_invalid_calls_reported_even_with_valid_calls(monkeypatch):
    """同一消息既有合法调用又有参数解析失败的调用：不能静默丢弃。

    回归：此前 `if calls` 先成立，invalid_tool_calls 被跳过，既不提示也未打标，
    前端把「不会执行」的 patch_file 渲染成普通摘要，用户误以为已修改文件。
    """

    async def _events():
        yield {"event": "on_chat_model_start", "data": {}}
        yield {"event": "on_chat_model_end",
               "data": {"output": SimpleNamespace(
                   tool_calls=[{"name": "insert_after"}],
                   invalid_tool_calls=[{"name": "patch_file"}],
                   content="")}}
        # 无效调用只有 on_tool_start，没有 on_tool_end
        yield {"event": "on_tool_start", "name": "patch_file",
               "data": {"input": {"path": "a.md"}}}
        yield {"event": "on_tool_start", "name": "insert_after",
               "data": {"input": {"path": "a.md", "anchor": "x", "content": "abc"}}}
        yield {"event": "on_tool_end", "name": "insert_after",
               "data": {"output": SimpleNamespace(content="已插入")}}
        yield {"event": "on_chat_model_end",
               "data": {"output": SimpleNamespace(tool_calls=[], content="完成")}}

    agent = _FakeStreamAgent(_events)
    monkeypatch.setattr(ra, "get_agent", lambda web_search=False, mode="auto", level="off", extra_body=None: agent)
    events = _run_stream(agent)
    types = [e["type"] for e in events]
    # 有合法调用时用灰色提示（notice）而非 error，避免覆盖后续正常回答
    assert "notice" in types
    assert "截断" in [e["text"] for e in events if e["type"] == "notice"][0]
    tool_calls = [e for e in events if e["type"] == "tool_call"]
    assert tool_calls[0].get("invalid") is True
    assert "invalid" not in tool_calls[1]
    # 仍有最终回答与 done
    assert types[-2:] == ["finalize_answer", "done"]


def test_run_query_invalid_tool_calls_surfaces_hint(monkeypatch):
    """run_query：无有效回答且存在 invalid_tool_calls 时，返回截断提示而非空回答。"""
    messages = [
        _msg("human", "问题"),
        SimpleNamespace(type="ai", content="", tool_calls=[],
                        invalid_tool_calls=[{"name": "write_file_content"}]),
    ]
    agent = _FakeInvokeAgent(result={"messages": messages})
    monkeypatch.setattr(ra, "get_agent", lambda web_search=False, mode="auto", level="off", extra_body=None: agent)
    out = ra.run_query("问题")
    assert "截断" in out["answer"] and "append_file_content" in out["answer"]


def test_run_query_valid_answer_not_overridden(monkeypatch):
    """存在正常回答时，即使消息中有 invalid_tool_calls 也不覆盖回答。"""
    messages = [
        _msg("ai", "", tool_calls=[{"name": "write_file_content"}]),
        SimpleNamespace(type="ai", content="最终答案", tool_calls=[],
                        invalid_tool_calls=[{"name": "write_file_content"}]),
    ]
    agent = _FakeInvokeAgent(result={"messages": messages})
    monkeypatch.setattr(ra, "get_agent", lambda web_search=False, mode="auto", level="off", extra_body=None: agent)
    assert ra.run_query("问题")["answer"] == "最终答案"


def test_stream_done_carries_file_ops_flag(monkeypatch):
    """本轮发生过文件操作时 done 的 file_ops 列表非空；未发生时为空（含上轮残留重置）。"""

    async def _events_with_op():
        ra._flag_file_ops()  # 模拟本轮文件操作工具执行成功
        yield {"event": "on_chat_model_end",
               "data": {"output": SimpleNamespace(tool_calls=[], content="答案")}}

    agent = _FakeStreamAgent(_events_with_op)
    monkeypatch.setattr(ra, "get_agent", lambda web_search=False, mode="auto", level="off", extra_body=None: agent)
    done = [e for e in _run_stream(agent) if e["type"] == "done"][0]
    assert isinstance(done["file_ops"], list) and len(done["file_ops"]) == 1

    # 上轮遗留的标记在新一轮开始时被重置
    ra._flag_file_ops()

    async def _events_no_op():
        yield {"event": "on_chat_model_end",
               "data": {"output": SimpleNamespace(tool_calls=[], content="答案")}}

    agent2 = _FakeStreamAgent(_events_no_op)
    monkeypatch.setattr(ra, "get_agent", lambda web_search=False, mode="auto", level="off", extra_body=None: agent2)
    done2 = [e for e in _run_stream(agent2) if e["type"] == "done"][0]
    assert done2["file_ops"] == []


# ---- recursion_limit 提示与 done 事件载荷（spec §3/§5）

def test_stream_recursion_limit_hint_appended(monkeypatch):
    """spec §5：达到单轮步数安全上限时答案末尾应出现提示文案。"""

    async def _events():
        yield {"event": "on_chat_model_stream",
               "data": {"chunk": SimpleNamespace(content="思考中")}}
        raise GraphRecursionError("Recursion limit of 200 reached")

    agent = _FakeStreamAgent(_events)
    monkeypatch.setattr(ra, "get_agent", lambda web_search=False, mode="auto", level="off", extra_body=None: agent)
    events = _run_stream(agent)
    texts = [e.get("text", "") for e in events if e["type"] == "finalize_answer"]
    assert any("安全上限" in t and "继续" in t for t in texts)


def test_run_query_recursion_limit_hint_appended(monkeypatch):
    """spec §5：run_query 达到单轮步数安全上限时答案末尾应出现提示文案。"""
    agent = _FakeInvokeAgent(exc=GraphRecursionError("Recursion limit of 200 reached"))
    monkeypatch.setattr(ra, "get_agent", lambda web_search=False, mode="auto", level="off", extra_body=None: agent)
    out = ra.run_query("问题")
    assert "安全上限" in out["answer"]


def test_done_file_ops_is_operation_list(monkeypatch):
    """spec §3：done 事件的 file_ops 为本轮文件操作列表（而非布尔标记）。"""
    async def _events():
        ra._flag_file_ops()  # 模拟本轮发生过文件操作
        yield {"event": "on_chat_model_end",
               "data": {"output": SimpleNamespace(tool_calls=[], content="答案")}}

    agent = _FakeStreamAgent(_events)
    monkeypatch.setattr(ra, "get_agent", lambda web_search=False, mode="auto", level="off", extra_body=None: agent)
    done = [e for e in _run_stream(agent) if e["type"] == "done"][0]
    assert isinstance(done["file_ops"], list)


def test_done_contains_token_usage(monkeypatch):
    """spec §3：done 事件携带 token 用量 metadata。"""
    async def _events():
        yield {"event": "on_chat_model_end",
               "data": {"output": SimpleNamespace(tool_calls=[], content="答案")}}

    agent = _FakeStreamAgent(_events)
    monkeypatch.setattr(ra, "get_agent", lambda web_search=False, mode="auto", level="off", extra_body=None: agent)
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


# ---- 图像工具 metadata 隔离（spec《图像生成与编辑工具》AC-23）

def test_image_tool_result_metadata_only_current_call(monkeypatch):
    """先成功生成、后一次失败：失败调用的 tool_result metadata 为 None。"""
    first_meta = {"tool": "generate_image",
                  "images": [{"path": "images/图片.png", "prompt": "猫", "size": ""}]}

    async def _events():
        yield {"event": "on_tool_start", "name": "generate_image", "run_id": "r1",
               "data": {"input": {"prompt": "猫"}}}
        ra._append_metadata(first_meta)
        yield {"event": "on_tool_end", "name": "generate_image", "run_id": "r1",
               "data": {"output": SimpleNamespace(content="已生成图片：images/图片.png")}}
        # 第二次失败：不追加元数据
        yield {"event": "on_tool_start", "name": "generate_image", "run_id": "r2",
               "data": {"input": {"prompt": "狗"}}}
        yield {"event": "on_tool_end", "name": "generate_image", "run_id": "r2",
               "data": {"output": SimpleNamespace(content="错误：图像生成失败")}}

    agent = _FakeStreamAgent(_events)
    monkeypatch.setattr(ra, "get_agent", lambda web_search=False, mode="auto", level="off", extra_body=None: agent)
    results = [e for e in _run_stream(agent) if e["type"] == "tool_result"]
    assert results[0]["metadata"] == first_meta
    assert results[1]["metadata"] is None
    assert results[1]["output"].startswith("错误")


# ---- 图像工具失败熔断（spec《图像生成与编辑工具》AC-38）

def test_image_fail_circuit_breaks_turn(monkeypatch):
    """图像工具连续失败 2 次：下发最终回答并终止本轮，后续事件不再处理。"""

    async def _events():
        for i in (1, 2):
            yield {"event": "on_tool_start", "name": "edit_image", "run_id": f"r{i}",
                   "data": {"input": {"prompt": f"第{i}次"}}}
            yield {"event": "on_tool_end", "name": "edit_image", "run_id": f"r{i}",
                   "data": {"output": SimpleNamespace(content="错误：网络异常：ReadTimeout")}}
        # 熔断后不应再被消费的后续事件
        yield {"event": "on_tool_start", "name": "edit_image", "run_id": "r3",
               "data": {"input": {"prompt": "第3次"}}}
        yield {"event": "on_chat_model_end",
               "data": {"output": SimpleNamespace(tool_calls=[], content="正常回答")}}

    agent = _FakeStreamAgent(_events)
    monkeypatch.setattr(ra, "get_agent", lambda web_search=False, mode="auto", level="off", extra_body=None: agent)
    events = _run_stream(agent)
    types = [e["type"] for e in events]
    assert types == ["tool_call", "tool_result", "tool_call", "tool_result",
                     "finalize_answer", "done"]
    fin = [e for e in events if e["type"] == "finalize_answer"][0]
    assert "已连续失败 2 次" in fin["text"] and "已终止" in fin["text"]
    assert "ReadTimeout" in fin["text"]


def test_image_single_failure_does_not_break(monkeypatch):
    """单次失败不熔断：模型可继续调用其他工具并正常收尾。"""

    async def _events():
        yield {"event": "on_tool_start", "name": "generate_image", "run_id": "r1",
               "data": {"input": {"prompt": "猫"}}}
        yield {"event": "on_tool_end", "name": "generate_image", "run_id": "r1",
               "data": {"output": SimpleNamespace(content="错误：网络异常")}}
        yield {"event": "on_chat_model_end",
               "data": {"output": SimpleNamespace(tool_calls=[], content="抱歉生成失败")}}

    agent = _FakeStreamAgent(_events)
    monkeypatch.setattr(ra, "get_agent", lambda web_search=False, mode="auto", level="off", extra_body=None: agent)
    events = _run_stream(agent)
    types = [e["type"] for e in events]
    fin = [e for e in events if e["type"] == "finalize_answer"][0]
    assert types == ["tool_call", "tool_result", "finalize_answer", "done"]
    assert fin["text"] == "抱歉生成失败"


def test_image_tool_result_carries_elapsed(monkeypatch):
    """图像工具 tool_result 携带 img_elapsed（秒，AC-40），非图像工具不带。"""

    async def _events():
        yield {"event": "on_tool_start", "name": "generate_image", "run_id": "r1",
               "data": {"input": {"prompt": "猫"}}}
        yield {"event": "on_tool_end", "name": "generate_image", "run_id": "r1",
               "data": {"output": SimpleNamespace(content="已生成图片：a.png")}}
        yield {"event": "on_tool_start", "name": "mermaid_syntax", "run_id": "r2",
               "data": {"input": {}}}
        yield {"event": "on_tool_end", "name": "mermaid_syntax", "run_id": "r2",
               "data": {"output": SimpleNamespace(content="语法说明")}}
        yield {"event": "on_chat_model_end",
               "data": {"output": SimpleNamespace(tool_calls=[], content="完成")}}

    agent = _FakeStreamAgent(_events)
    monkeypatch.setattr(ra, "get_agent", lambda web_search=False, mode="auto", level="off", extra_body=None: agent)
    results = [e for e in _run_stream(agent) if e["type"] == "tool_result"]
    assert len(results) == 2
    assert isinstance(results[0].get("img_elapsed"), int) and results[0]["img_elapsed"] >= 0
    assert "img_elapsed" not in results[1]


# ---- 停止信号：等待模型期间即时生效（_aiter_with_stop）

def test_stream_stop_interrupts_slow_model_wait(monkeypatch):
    """模型长时间不产出事件时，停止不必等到下一个事件即可结束本轮。

    本地部署模型一次请求可能几十秒没有任何事件（长提示词预处理/慢生成），
    旧实现只在事件边界检查停止，命中该窗口时停止完全失效。
    """
    flag = {"stop": False}
    pulled = {"n": 0}

    async def _events():
        pulled["n"] += 1
        await asyncio.sleep(30)          # 模拟长时间无事件
        yield {"event": "on_chat_model_end",
               "data": {"output": SimpleNamespace(tool_calls=[], content="迟到的回答")}}

    agent = _FakeStreamAgent(_events)
    monkeypatch.setattr(ra, "get_agent",
                        lambda web_search=False, mode="auto", level="off", extra_body=None: agent)

    async def _run():
        asyncio.get_running_loop().call_later(0.3, lambda: flag.update(stop=True))
        t0 = time.monotonic()
        events = [ev async for ev in ra.stream_query(
            "问题", should_stop=lambda: flag["stop"])]
        return events, time.monotonic() - t0

    events, elapsed = asyncio.run(_run())
    assert elapsed < 5
    assert pulled["n"] == 1
    # 取消后不再产出任何事件（含 done），由上层补发 stopped 收尾
    assert events == []


def test_stream_stop_before_start_no_model_call(monkeypatch):
    """进入流式前已置位停止信号：不消费任何事件、不产出 done。"""
    pulled = {"n": 0}

    async def _events():
        pulled["n"] += 1
        yield {"event": "on_chat_model_end",
               "data": {"output": SimpleNamespace(tool_calls=[], content="答案")}}

    agent = _FakeStreamAgent(_events)
    monkeypatch.setattr(ra, "get_agent",
                        lambda web_search=False, mode="auto", level="off", extra_body=None: agent)
    events = _run_stream(agent, should_stop=lambda: True)
    assert events == [] and pulled["n"] == 0


def test_stream_without_stop_keeps_events(monkeypatch):
    """未提供取消回调时行为不变：事件照常下发并以 done 收尾。"""
    async def _events():
        yield {"event": "on_chat_model_end",
               "data": {"output": SimpleNamespace(tool_calls=[], content="答案")}}

    agent = _FakeStreamAgent(_events)
    monkeypatch.setattr(ra, "get_agent",
                        lambda web_search=False, mode="auto", level="off", extra_body=None: agent)
    assert [e["type"] for e in _run_stream(agent)] == ["finalize_answer", "done"]

