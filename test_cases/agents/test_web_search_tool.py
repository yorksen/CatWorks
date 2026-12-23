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
"""联网搜索工具（tavily_search）测试（specs/联网搜索.md）。

覆盖验收标准：
- 未配置任何 Tavily key 时，即使开启开关，模型工具列表中无 web_search
  （_init_tavily_tool 返回 None、_build_tools 不暴露）；
- 设置页 tavily_api_key 优先于环境变量 TAVILY_API_KEY；清空设置页 key 后回退到
  环境变量；
- 配置 key 后工具按 max_results=5 构建，可调用并返回「整体摘要 + 编号列表
  （标题/URL/内容摘要）」格式结果；
- 单条搜索结果内容截断至 800 字符；
- 无结果时返回明确的未找到提示；
- Tavily API 异常时返回「联网搜索失败：」前缀字符串，不抛异常打断 agent；
- 关闭开关后 agent 不再包含 web_search（agent 缓存键包含 web_search，切换即重建）；
- langchain_tavily 依赖缺失时优雅降级为工具不可用。

所有 HTTP 请求均通过假的 langchain_tavily 模块隔离，不发生真实网络访问。
"""

import sys
import types

import pytest

from sources.agents import react_agent as ra
from sources.core import app_config


class _FakeTavilySearch:
    """假 TavilySearch：记录构造参数，invoke 返回/抛出由用例预设的结果。"""

    instances = []
    next_result = None
    next_exc = None

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        type(self).instances.append(self)

    def invoke(self, payload):
        if type(self).next_exc is not None:
            raise type(self).next_exc
        return type(self).next_result


@pytest.fixture()
def tavily_env(monkeypatch):
    """注入假 langchain_tavily 模块 + 可控配置，用后恢复 react_agent 的 Tavily 全局状态。"""
    _FakeTavilySearch.instances = []
    _FakeTavilySearch.next_result = None
    _FakeTavilySearch.next_exc = None
    fake_mod = types.ModuleType("langchain_tavily")
    fake_mod.TavilySearch = _FakeTavilySearch
    monkeypatch.setitem(sys.modules, "langchain_tavily", fake_mod)
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)

    cfg = {}

    def fake_get(key):
        return cfg.get(key, app_config.DEFAULTS.get(key))

    monkeypatch.setattr(app_config, "get", fake_get)
    old_raw, old_tool = ra._tavily_raw, ra._tavily_tool
    yield ra, cfg
    ra._tavily_raw, ra._tavily_tool = old_raw, old_tool


# ---- API key 读取顺序

def test_config_key_takes_priority_over_env(tavily_env, monkeypatch):
    """设置页 key 优先于环境变量。"""
    ra_, cfg = tavily_env
    cfg["tavily_api_key"] = "sk-config"
    monkeypatch.setenv("TAVILY_API_KEY", "sk-env")
    assert ra_._tavily_api_key() == "sk-config"


def test_env_key_used_when_config_empty(tavily_env, monkeypatch):
    """清空设置页 key 后回退到环境变量。"""
    ra_, cfg = tavily_env
    cfg["tavily_api_key"] = ""
    monkeypatch.setenv("TAVILY_API_KEY", "sk-env")
    assert ra_._tavily_api_key() == "sk-env"


def test_no_key_anywhere_returns_empty(tavily_env):
    """两者皆无：key 为空串。"""
    ra_, _ = tavily_env
    assert ra_._tavily_api_key() == ""


# ---- 工具构建与暴露

def test_no_key_tool_is_none_and_not_exposed(tavily_env):
    """未配置任何 key：工具为 None，即使开关开启也不出现在工具列表中。"""
    ra_, _ = tavily_env
    assert ra_._init_tavily_tool() is None
    assert ra_._tavily_tool is None
    names = {t.name for t in ra_._build_tools(web_search=True, mode="auto")}
    assert "tavily_search" not in names


def test_tool_built_with_max_results_5(tavily_env):
    """配置 key 后按 max_results=5 构建 TavilySearch，工具名为 tavily_search。"""
    ra_, cfg = tavily_env
    cfg["tavily_api_key"] = "sk-config"
    tool = ra_._init_tavily_tool()
    assert tool is not None
    assert tool.name == "tavily_search"
    built = _FakeTavilySearch.instances[-1]
    assert built.kwargs["max_results"] == 5
    assert built.kwargs["tavily_api_key"] == "sk-config"


def test_tool_exposed_only_when_switch_on(tavily_env):
    """开关开启且工具可用时才暴露 web_search；关闭开关则不暴露。"""
    ra_, cfg = tavily_env
    cfg["tavily_api_key"] = "sk-config"
    ra_._init_tavily_tool()
    names_on = {t.name for t in ra_._build_tools(web_search=True, mode="none")}
    names_off = {t.name for t in ra_._build_tools(web_search=False, mode="none")}
    assert "tavily_search" in names_on
    assert "tavily_search" not in names_off


def test_dependency_missing_degrades_to_none(tavily_env, monkeypatch):
    """langchain_tavily 依赖缺失：工具降级为 None，不影响其余功能。"""
    ra_, cfg = tavily_env
    cfg["tavily_api_key"] = "sk-config"
    monkeypatch.setitem(sys.modules, "langchain_tavily", None)
    assert ra_._init_tavily_tool() is None
    assert ra_._tavily_tool is None


def test_agent_rebuilt_when_web_search_toggles(tavily_env, monkeypatch):
    """agent 缓存键包含 web_search：开关切换后重建 agent。"""
    ra_, cfg = tavily_env
    cfg["tavily_api_key"] = "sk-config"
    ra_._init_tavily_tool()
    calls = []

    def _fake_build(web_search=False, mode="auto", level="off", extra_body=None):
        calls.append((web_search, mode, level))
        return object()

    monkeypatch.setattr(ra_, "_build_agent", _fake_build)
    ra_._agent_cache.clear()
    try:
        on = ra_.get_agent(web_search=True, mode="auto")
        off = ra_.get_agent(web_search=False, mode="auto")
        on_again = ra_.get_agent(web_search=True, mode="auto")
        assert on is not off
        assert on is on_again
        assert calls == [(True, "auto", "off"), (False, "auto", "off")]
    finally:
        ra_._agent_cache.clear()


# ---- 结果格式化

def _init_tool(tavily_env):
    ra_, cfg = tavily_env
    cfg["tavily_api_key"] = "sk-config"
    ra_._init_tavily_tool()
    return ra_


def test_result_format_summary_and_numbered_list(tavily_env):
    """返回格式：整体摘要 + 编号列表（标题、URL、内容摘要）。"""
    ra_ = _init_tool(tavily_env)
    _FakeTavilySearch.next_result = {
        "answer": "综合摘要文本",
        "results": [
            {"title": "标题一", "content": "内容一", "url": "https://a.example"},
            {"title": "标题二", "content": "内容二", "url": "https://b.example"},
        ],
    }
    out = ra_._tavily_tool.func("搜索关键词")
    assert "【搜索摘要】综合摘要文本" in out
    assert "【搜索结果】" in out
    assert "1. 标题一" in out and "2. 标题二" in out
    assert "摘要：内容一" in out
    assert "链接：https://a.example" in out


def test_single_result_content_truncated_to_800(tavily_env):
    """单条搜索结果内容截断至 800 字符并带省略号。"""
    ra_ = _init_tool(tavily_env)
    _FakeTavilySearch.next_result = {
        "answer": "",
        "results": [{"title": "长文", "content": "长" * 1000, "url": ""}],
    }
    out = ra_._tavily_tool.func("关键词")
    assert "长" * 800 + "…" in out
    assert "长" * 801 not in out


def test_empty_result_returns_not_found_hint(tavily_env):
    """无结果时返回明确的未找到提示。"""
    ra_ = _init_tool(tavily_env)
    _FakeTavilySearch.next_result = {"answer": "", "results": []}
    assert ra_._tavily_tool.func("关键词") == "（未搜索到相关结果）"


def test_api_exception_returns_failure_string(tavily_env):
    """API 异常：返回「联网搜索失败：」前缀字符串，不抛异常打断 agent。"""
    ra_ = _init_tool(tavily_env)
    _FakeTavilySearch.next_exc = RuntimeError("连接超时")
    out = ra_._tavily_tool.func("关键词")
    assert out.startswith("联网搜索失败：RuntimeError")
    assert "连接超时" in out


def test_format_str_passthrough(tavily_env):
    """底层返回纯字符串时原样返回。"""
    ra_, _ = tavily_env
    assert ra_._format_tavily_result("纯文本结果") == "纯文本结果"


def test_format_non_dict_fallback_to_str(tavily_env):
    """底层返回非 dict 非 str 时退化为 str()。"""
    ra_, _ = tavily_env
    assert ra_._format_tavily_result(123) == "123"
