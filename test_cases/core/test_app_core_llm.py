#!/usr/bin/env python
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
"""test_app_core_llm.py — 辅助链路统一 LLM 路由（sources.core.app_core.call_llm）

覆盖 specs/索引库与向量库构建.md 的验收标准：
- 统一走 OpenAI 兼容端点（与问答链路同一模型/端点），不再走 DashScope 原生 SDK
  ——原生接口对仅在兼容端点开放的模型（deepseek 等）返回 400，会让术语抽取、
  翻译、标题生成等辅助链路静默失败（构建成功但零术语、零关联）。
- 推理型模型先消耗隐藏推理 token，请求上限不足时返回空正文；call_llm 需按倍率
  放大上限重试，最终拿到正文。

不访问网络：monkeypatch openai.OpenAI 为假客户端，记录每次请求的 max_tokens。
"""

import time

import openai
import pytest

from sources.core import app_core


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch):
    """重试中的 time.sleep 置空，避免拖慢用例。"""
    monkeypatch.setattr(time, "sleep", lambda *_a, **_kw: None)


class _FakeMessage:
    def __init__(self, content):
        self.content = content


class _FakeChoice:
    def __init__(self, content):
        self.message = _FakeMessage(content)


class _FakeResponse:
    def __init__(self, content):
        self.choices = [_FakeChoice(content)]


class _FakeClient:
    """按预设脚本依次返回正文；记录每次请求的 model / max_tokens。"""

    def __init__(self, script, calls, **_kw):
        # 共享同一个 script 列表：call_llm 每次重试都会新建客户端，脚本需跨实例推进
        self._script = script
        self._calls = calls

    class _Completions:
        def __init__(self, outer):
            self._outer = outer

        def create(self, **kw):
            self._outer._calls.append(kw)
            content = self._outer._script.pop(0)
            if isinstance(content, Exception):
                raise content
            return _FakeResponse(content)

    @property
    def chat(self):
        outer = self

        class _Chat:
            completions = _FakeClient._Completions(outer)

        return _Chat()


def _install(monkeypatch, script, calls):
    monkeypatch.setattr(openai, "OpenAI",
                        lambda **kw: _FakeClient(script, calls, **kw))


def test_returns_body_via_compatible_endpoint(monkeypatch):
    """正常返回正文；请求带上配置中的模型名。"""
    monkeypatch.setattr(app_core, "get_llm_config",
                        lambda: {"provider": "dashscope", "model": "deepseek-x",
                                 "base_url": "https://example.invalid/v1",
                                 "api_key": "k"})
    calls = []
    _install(monkeypatch, ["正文"], calls)

    assert app_core.call_llm([{"role": "user", "content": "x"}]) == "正文"
    assert calls[0]["model"] == "deepseek-x"


def test_escalates_token_budget_on_empty_body(monkeypatch):
    """推理预算耗尽（正文为空）时按倍率放大上限重试，最终返回正文。"""
    monkeypatch.setattr(app_core, "get_llm_config",
                        lambda: {"provider": "dashscope", "model": "m",
                                 "base_url": "https://example.invalid/v1",
                                 "api_key": "k"})
    calls = []
    _install(monkeypatch, ["", "", "正文"], calls)

    assert app_core.call_llm([{"role": "user", "content": "x"}], max_tokens=64) == "正文"
    budgets = [c["max_tokens"] for c in calls]
    assert budgets[0] >= app_core.MIN_LLM_TOKENS        # 小上限被抬到下限
    assert budgets[1] == budgets[0] * app_core.LLM_TOKEN_ESCALATE
    assert budgets[2] == budgets[1] * app_core.LLM_TOKEN_ESCALATE


def test_gives_up_after_max_attempts(monkeypatch):
    """持续空正文时用尽尝试次数后返回 None，不无限重试。"""
    monkeypatch.setattr(app_core, "get_llm_config",
                        lambda: {"provider": "dashscope", "model": "m",
                                 "base_url": "https://example.invalid/v1",
                                 "api_key": "k"})
    calls = []
    _install(monkeypatch, [""] * app_core.MAX_LLM_ATTEMPTS, calls)

    assert app_core.call_llm([{"role": "user", "content": "x"}]) is None
    assert len(calls) == app_core.MAX_LLM_ATTEMPTS


def test_retries_after_exception(monkeypatch):
    """调用抛异常时重试，后续成功仍返回正文。"""
    monkeypatch.setattr(app_core, "get_llm_config",
                        lambda: {"provider": "local", "model": "m",
                                 "base_url": "http://127.0.0.1:8000/v1",
                                 "api_key": ""})
    calls = []
    _install(monkeypatch, [RuntimeError("boom"), "正文"], calls)

    assert app_core.call_llm([{"role": "user", "content": "x"}]) == "正文"
    assert len(calls) == 2
