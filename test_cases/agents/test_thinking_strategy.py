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
"""深度思考策略、能力自适应与 reasoning_content 透传测试。

覆盖：
  - thinking_strategy 按 provider/model 选择策略与「理想参数」输出
  - thinking_capability 运行时能力探测：参数被拒后剔除并落盘缓存、强度取值阶梯降档
  - react_agent 自适应重试包装（参数被拒后自动降级重试）
  - ChatOpenAI 子类回填 reasoning_content（langchain-openai 默认会丢弃该字段）
"""

import asyncio

import pytest
from langchain_core.messages import AIMessageChunk

from sources.agents import thinking_strategy as ts
from sources.agents import thinking_capability as tc


# ---- 策略选择 ----

def test_select_dashscope_by_provider():
    assert isinstance(ts.select_strategy("qwen-max", "dashscope"), ts.DashScopeStrategy)


def test_select_deepseek_local():
    assert isinstance(ts.select_strategy("deepseek-v4-pro", "local"), ts.DeepSeekStrategy)


def test_select_glm_local():
    assert isinstance(ts.select_strategy("glm-5.2", "local"), ts.GLMStrategy)


def test_select_local_unknown_uses_openai_compat():
    """OpenAI 兼容模式下未识别的模型走通用兜底策略，而非完全不下发参数。"""
    assert isinstance(ts.select_strategy("kimi-k3", "local"), ts.OpenAICompatStrategy)


def test_select_unknown_provider_falls_back_to_null():
    assert isinstance(ts.select_strategy("gpt-4o", "unknown"), ts.NullStrategy)


def test_select_minimax_before_dashscope():
    assert isinstance(ts.select_strategy("MiniMax/MiniMax-M3", "dashscope"),
                      ts.MiniMaxStrategy)


# ---- 各厂商「理想参数」（是否被接受由运行时能力探测决定，不做静态名单判断） ----

def test_dashscope_off_really_disables():
    """关闭档必须真实下发关闭参数，而非只隐藏展示。"""
    s = ts.select_strategy("deepseek-v4.1-flash", "dashscope")
    assert s.build_extra_body("off", "deepseek-v4.1-flash") == {"enable_thinking": False}


def test_dashscope_levels_send_enable_and_effort():
    s = ts.select_strategy("qwen3.8-max", "dashscope")
    for level, effort in (("low", "low"), ("high", "high"), ("max", "max")):
        body = s.build_extra_body(level, "qwen3.8-max")
        assert body["enable_thinking"] is True
        assert body["reasoning_effort"] == effort


def test_local_deepseek_uses_thinking_type():
    s = ts.select_strategy("deepseek-v4-pro", "local")
    body = s.build_extra_body("high", "deepseek-v4-pro")
    assert body["thinking"] == {"type": "enabled"}
    assert body["reasoning_effort"] == "high"


def test_local_deepseek_off_really_disables():
    s = ts.select_strategy("deepseek-v4-pro", "local")
    assert s.build_extra_body("off", "deepseek-v4-pro") == {"thinking": {"type": "disabled"}}


def test_local_glm_uses_thinking_type():
    s = ts.select_strategy("glm-5.2", "local")
    assert s.build_extra_body("max", "glm-5.2")["thinking"] == {"type": "enabled"}


def test_local_glm_off_really_disables():
    s = ts.select_strategy("glm-5.2", "local")
    assert s.build_extra_body("off", "glm-5.2") == {"thinking": {"type": "disabled"}}


def test_minimax_off_disables_thinking():
    s = ts.select_strategy("MiniMax/MiniMax-M3", "dashscope")
    body = s.build_extra_body("off", "MiniMax/MiniMax-M3")
    assert body["thinking"] == {"type": "disabled"}
    assert body["reasoning_split"] is True


def test_minimax_on_uses_adaptive():
    s = ts.select_strategy("MiniMax/MiniMax-M3", "dashscope")
    body = s.build_extra_body("high", "MiniMax/MiniMax-M3")
    assert body["thinking"] == {"type": "adaptive"}
    assert body["reasoning_effort"] == "high"


def test_openai_compat_sends_both_switch_families():
    """通用兜底同时下发两套开关参数，由接口拒绝不认识的那一个。"""
    s = ts.select_strategy("kimi-k3", "local")
    body = s.build_extra_body("high", "kimi-k3")
    assert body == {"enable_thinking": True, "thinking": {"type": "enabled"},
                    "reasoning_effort": "high"}
    off = s.build_extra_body("off", "kimi-k3")
    assert off == {"enable_thinking": False, "thinking": {"type": "disabled"}}


def test_openai_compat_drops_unknown_family_after_probe(caps):
    """接口只认 thinking 系时，探测会剔除 enable_thinking，并缓存。"""
    exc = _FakeParamError("Unrecognized request argument supplied: enable_thinking")
    body, retry = tc.plan_retry(
        exc, {"enable_thinking": True, "thinking": {"type": "enabled"},
              "reasoning_effort": "high"}, "local", "kimi-k3")
    assert retry is True
    assert body == {"thinking": {"type": "enabled"}, "reasoning_effort": "high"}
    assert tc.prune({"enable_thinking": True}, "local", "kimi-k3") == {}


def test_plan_retry_downgrades_effort_without_param_name(caps):
    """报错只给出了无效取值（未点名参数）时，也能按阶梯降档。"""
    exc = _FakeParamError("Invalid value: 'max'. Supported values are: low, medium, high")
    body, retry = tc.plan_retry(exc, {"reasoning_effort": "max"}, "local", "gpt-4o")
    assert retry is True
    assert body == {"reasoning_effort": "xhigh"}


def test_null_strategy_never_sends_params():
    s = ts.select_strategy("gpt-4o", "unknown")
    assert s.build_extra_body("max", "gpt-4o") == {}


def test_normalize_level():
    assert ts.normalize_level("max") == "max"
    assert ts.normalize_level("bad") == "off"
    assert ts.normalize_level(None) == "off"


# ---- 运行时能力探测（不依赖固定模型清单） ----

@pytest.fixture
def caps(tmp_path, monkeypatch):
    """把能力缓存隔离到临时文件，避免污染真实 Workspace。"""
    path = tmp_path / "thinking_caps.json"
    monkeypatch.setattr(tc, "CAPS_FILE", path)
    monkeypatch.setattr(tc, "_cache", None)
    yield path
    monkeypatch.setattr(tc, "_cache", None)


class _FakeResp:
    def __init__(self, text):
        self.text = text


class _FakeParamError(Exception):
    def __init__(self, text):
        super().__init__(text)
        self.response = _FakeResp(text)


def test_plan_retry_drops_rejected_param_and_caches(caps):
    """报错明确指向某参数时：去参重试，并把该参数记入缓存，后续请求直接省略。"""
    exc = _FakeParamError("InvalidParameter: enable_thinking is not supported")
    body, retry = tc.plan_retry(exc, {"enable_thinking": False},
                                "dashscope", "qwen-max")
    assert retry is True
    assert body == {}
    assert "enable_thinking" in tc.rejected_params("dashscope", "qwen-max")
    # 后续同模型请求不再下发该参数（无论开关档位）
    assert tc.prune({"enable_thinking": True}, "dashscope", "qwen-max") == {}
    assert caps.exists()


def test_plan_retry_downgrades_effort_value(caps):
    """参数名可用但取值超出范围：按强度阶梯降一级重试，并记住被拒取值。"""
    exc = _FakeParamError("Invalid value for reasoning_effort: max")
    body, retry = tc.plan_retry(
        exc, {"enable_thinking": True, "reasoning_effort": "max"},
        "dashscope", "qwen3.8-max")
    assert retry is True
    assert body == {"enable_thinking": True, "reasoning_effort": "xhigh"}
    assert "max" in tc.rejected_values("dashscope", "qwen3.8-max", "reasoning_effort")
    # 后续同模型请求再次选择「最高」档时，自动落到可用档
    assert tc.prune({"reasoning_effort": "max"}, "dashscope", "qwen3.8-max") == {
        "reasoning_effort": "xhigh"}


def test_plan_retry_ignores_non_param_errors(caps):
    """网络超时、鉴权失败等非参数类报错不触发降级重试。"""
    exc = _FakeParamError("Request timed out")
    body, retry = tc.plan_retry(exc, {"enable_thinking": True}, "dashscope", "qwen")
    assert retry is False
    assert body == {"enable_thinking": True}


def test_plan_retry_gives_up_without_params(caps):
    exc = _FakeParamError("InvalidParameter: reasoning_effort")
    body, retry = tc.plan_retry(exc, {}, "dashscope", "qwen")
    assert retry is False
    assert body == {}


# ---- react_agent 自适应重试包装 ----

def test_stream_query_adaptive_retries_after_param_rejection(monkeypatch):
    from sources.agents import react_agent as ra

    seen = []

    async def fake_once(query, **kwargs):
        seen.append(kwargs["extra_body"])
        if len(seen) == 1:
            raise ra._ParamRejection({}, RuntimeError("bad param"))
        yield {"type": "done", "metadata": [], "file_ops": [], "token_usage": {},
               "reasoning_content": ""}

    monkeypatch.setattr(ra, "_stream_once", fake_once)

    async def _collect():
        return [ev async for ev in ra.stream_query("问题", deep_think="high")]

    events = asyncio.run(_collect())
    assert len(seen) == 2
    assert seen[1] == {}
    assert events[-1]["type"] == "done"


# ---- reasoning_content 透传 ----

def _fake_chunk(reasoning):
    return {"choices": [{"index": 0, "delta": {"content": "", "reasoning_content": reasoning},
                         "finish_reason": None}]}


def test_reasoning_chunk_is_preserved_by_subclass():
    """ChatOpenAI 子类应把 reasoning_content 回填到 additional_kwargs。"""
    from sources.agents.react_agent import _ReasoningChatOpenAI
    m = _ReasoningChatOpenAI(model="deepseek-v4.1-flash", api_key="EMPTY",
                             base_url="http://localhost/v1")
    gc = m._convert_chunk_to_generation_chunk(_fake_chunk("思考片段"), AIMessageChunk, None)
    assert isinstance(gc.message, AIMessageChunk)
    assert gc.message.additional_kwargs["reasoning_content"] == "思考片段"


def test_plain_chat_openai_drops_reasoning_content():
    """回归哨兵：若上游 langchain-openai 开始原生支持，可移除子类并调整本用例。"""
    from langchain_openai import ChatOpenAI
    m = ChatOpenAI(model="deepseek-v4.1-flash", api_key="EMPTY",
                   base_url="http://localhost/v1")
    gc = m._convert_chunk_to_generation_chunk(_fake_chunk("思考片段"), AIMessageChunk, None)
    assert "reasoning_content" not in gc.message.additional_kwargs


def test_extract_reasoning_reads_additional_kwargs():
    s = ts.select_strategy("deepseek-v4.1-flash", "dashscope")
    chunk = AIMessageChunk(content="", additional_kwargs={"reasoning_content": "思考片段"})
    assert s.extract_reasoning(chunk) == "思考片段"


def test_extract_reasoning_returns_empty_when_absent():
    s = ts.select_strategy("deepseek-v4.1-flash", "dashscope")
    assert s.extract_reasoning(AIMessageChunk(content="正文")) == ""
