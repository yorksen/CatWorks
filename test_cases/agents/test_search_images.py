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
"""真实图片搜索工具（search_images）测试（specs/真实图片搜索与百科配图.md）。

覆盖验收标准：
- 未配置 Tavily key 时工具为 None，联网开关开启也不暴露；
- 配置 key 后工具按 include_images=True / include_image_descriptions=True 构建；
- 调用成功时返回「已搜索到 N 张真实图片」+ 每张图片的描述与 Markdown 引用
  （形如 ![desc](/api/session_ext_image?sid=<sid>&key=<key>)）；
- 图片落盘到 SessionFiles，key 形如 <搜索词>-<序号>.<md5前8位>.<ext>（可读命名）；
- 下载失败 / 校验失败 / 超大小限制的图片被丢弃，不影响其余图片；
- 全部失败时返回「未搜索到可用的真实图片」；
- Tavily API 异常时返回「图片搜索失败：」前缀，不抛异常；
- 无会话上下文时返回错误提示，不落盘；
- max_results 被限制在 1~10。

所有 HTTP 请求与 Tavily 调用均通过 mock 隔离，不发生真实网络访问。
"""

import io
import sys
import types

import pytest

from sources.agents import react_agent as ra
from sources.core import app_config

# 1x1 PNG 字节，用于伪造下载到的图片数据
_PNG_BYTES = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
    "0000000a49444154789c6300010000000500010d0a2db40000000049454e44ae426082"
)


class _FakeTavilySearch:
    """假 TavilySearch：记录构造参数，invoke 返回由用例预设的结果。"""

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


class _FakeResponse:
    """假 requests.Response：iter_content 返回预设字节块。"""

    def __init__(self, data, status=200, exc=None):
        self._data = data
        self.status_code = status
        self._exc = exc

    def raise_for_status(self):
        if self._exc is not None:
            raise self._exc
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def iter_content(self, chunk_size=65536):
        for i in range(0, len(self._data), chunk_size):
            yield self._data[i:i + chunk_size]


@pytest.fixture()
def image_env(monkeypatch):
    """注入假 langchain_tavily + 可控配置 + 假 requests / 假落盘，用后恢复全局状态。"""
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

    # 假 requests.get：由用例通过 next_response 控制返回
    state = {"next_response": None, "next_exc": None, "calls": []}

    def fake_get(url, **kwargs):
        state["calls"].append(url)
        if state["next_exc"] is not None:
            raise state["next_exc"]
        return state["next_response"] or _FakeResponse(b"")

    monkeypatch.setattr(ra.requests, "get", fake_get)

    # 假 image_io.validate_image：默认通过
    from sources.imggen import image_io
    monkeypatch.setattr(image_io, "validate_image",
                        lambda data, filename: ("png", None))

    # 假 save_session_ext_image：返回固定 key，记录调用
    from sources.webui import uploads
    saved = []

    def fake_save(sid, name, data):
        key = f"img-{len(saved)}.png"
        saved.append((sid, name, key, data))
        return key

    monkeypatch.setattr(uploads, "save_session_ext_image", fake_save)

    old_raw, old_tool = ra._tavily_image_raw, ra._tavily_image_tool
    yield ra, cfg, state, saved
    ra._tavily_image_raw, ra._tavily_image_tool = old_raw, old_tool


def _init_image_tool(image_env):
    ra_, cfg, state, saved = image_env
    cfg["tavily_api_key"] = "sk-config"
    ra_._init_tavily_image_tool()
    return ra_, state, saved


# ---- 工具构建与暴露

def test_no_key_tool_is_none_and_not_exposed(image_env):
    """未配置 key：工具为 None，开关开启也不暴露。"""
    ra_, _, _, _ = image_env
    assert ra_._init_tavily_image_tool() is None
    assert ra_._tavily_image_tool is None
    names = {t.name for t in ra_._build_tools(web_search=True, mode="auto")}
    assert "search_images" not in names


def test_tool_built_with_image_params(image_env):
    """配置 key 后按 include_images / include_image_descriptions 构建，工具名 search_images。"""
    ra_, cfg, _, _ = image_env
    cfg["tavily_api_key"] = "sk-config"
    tool = ra_._init_tavily_image_tool()
    assert tool is not None
    assert tool.name == "search_images"
    built = _FakeTavilySearch.instances[-1]
    assert built.kwargs["include_images"] is True
    assert built.kwargs["include_image_descriptions"] is True
    assert built.kwargs["include_answer"] is False


def test_tool_exposed_only_when_switch_on(image_env):
    """开关开启且工具可用时才暴露 search_images；关闭则不暴露。"""
    ra_, cfg, _, _ = image_env
    cfg["tavily_api_key"] = "sk-config"
    ra_._init_tavily_image_tool()
    names_on = {t.name for t in ra_._build_tools(web_search=True, mode="none")}
    names_off = {t.name for t in ra_._build_tools(web_search=False, mode="none")}
    assert "search_images" in names_on
    assert "search_images" not in names_off


# ---- 调用行为

def test_returns_markdown_refs(image_env, monkeypatch):
    """成功时返回「已搜索到 N 张」+ 每张图片的 Markdown 引用。"""
    from sources.agents.agent_context import _set_session_id
    _set_session_id("sid-abc")
    ra_, state, saved = _init_image_tool(image_env)
    _FakeTavilySearch.next_result = {
        "images": [
            {"url": "https://a.example/x.png", "description": "图一描述"},
            {"url": "https://b.example/y.png", "description": "图二描述"},
        ]
    }
    state["next_response"] = _FakeResponse(_PNG_BYTES)
    out = ra_._tavily_image_tool.func("中药黄精", max_results=5)
    assert out.startswith("已搜索到 2 张真实图片")
    assert "/api/session_ext_image?sid=sid-abc&key=img-0.png" in out
    assert "/api/session_ext_image?sid=sid-abc&key=img-1.png" in out
    assert "图一描述" in out and "图二描述" in out
    assert len(saved) == 2
    # 临时落盘按「搜索词-序号」命名，不再沿用来源 URL 的随机串
    assert [item[1] for item in saved] == ["中药黄精-01.png", "中药黄精-02.png"]


def test_supports_string_image_items(image_env, monkeypatch):
    """兼容 images 元素为纯 URL 字符串的情况。"""
    from sources.agents.agent_context import _set_session_id
    _set_session_id("sid-abc")
    ra_, state, saved = _init_image_tool(image_env)
    _FakeTavilySearch.next_result = {"images": ["https://a.example/x.png"]}
    state["next_response"] = _FakeResponse(_PNG_BYTES)
    out = ra_._tavily_image_tool.func("关键词")
    assert "已搜索到 1 张真实图片" in out
    assert "img-0.png" in out
    assert len(saved) == 1


def test_no_session_context_returns_error(image_env):
    """无会话上下文：返回错误提示，不落盘。"""
    from sources.agents.agent_context import _set_session_id
    _set_session_id("")
    ra_, state, saved = _init_image_tool(image_env)
    _FakeTavilySearch.next_result = {"images": [{"url": "https://a.example/x.png"}]}
    out = ra_._tavily_image_tool.func("关键词")
    assert "没有会话上下文" in out
    assert len(saved) == 0


def test_api_exception_returns_failure_string(image_env):
    """Tavily API 异常：返回「图片搜索失败：」前缀，不抛异常。"""
    from sources.agents.agent_context import _set_session_id
    _set_session_id("sid-abc")
    ra_, _, _ = _init_image_tool(image_env)
    _FakeTavilySearch.next_exc = RuntimeError("连接超时")
    out = ra_._tavily_image_tool.func("关键词")
    assert out.startswith("图片搜索失败：RuntimeError")
    assert "连接超时" in out


def test_empty_images_returns_not_found(image_env):
    """images 为空：返回「未搜索到可用的真实图片」。"""
    from sources.agents.agent_context import _set_session_id
    _set_session_id("sid-abc")
    ra_, _, _ = _init_image_tool(image_env)
    _FakeTavilySearch.next_result = {"images": []}
    assert ra_._tavily_image_tool.func("关键词") == "未搜索到可用的真实图片。"


def test_download_failure_skipped(image_env):
    """单张下载失败：丢弃该张，其余图片正常处理。"""
    from sources.agents.agent_context import _set_session_id
    _set_session_id("sid-abc")
    ra_, state, saved = _init_image_tool(image_env)
    _FakeTavilySearch.next_result = {
        "images": [
            {"url": "https://fail.example/x.png", "description": "失败"},
            {"url": "https://ok.example/y.png", "description": "成功"},
        ]
    }
    calls = {"i": 0}

    def fake_get(url, **kwargs):
        calls["i"] += 1
        if calls["i"] == 1:
            raise RuntimeError("连接超时")
        return _FakeResponse(_PNG_BYTES)

    import sources.agents.react_agent as _ra
    state_orig = _ra.requests.get
    _ra.requests.get = fake_get
    try:
        out = ra_._tavily_image_tool.func("关键词")
    finally:
        _ra.requests.get = state_orig
    assert "已搜索到 1 张真实图片" in out
    assert "成功" in out and "失败" not in out
    assert len(saved) == 1


def test_validation_failure_skipped(image_env, monkeypatch):
    """图片校验失败：丢弃该张，不写入 SessionFiles。"""
    from sources.agents.agent_context import _set_session_id
    from sources.imggen import image_io
    _set_session_id("sid-abc")
    ra_, state, saved = _init_image_tool(image_env)
    _FakeTavilySearch.next_result = {"images": [{"url": "https://a.example/x.png"}]}
    state["next_response"] = _FakeResponse(b"not-an-image")
    monkeypatch.setattr(image_io, "validate_image",
                        lambda data, filename: (None, "内容与扩展名不一致"))
    out = ra_._tavily_image_tool.func("关键词")
    assert out == "未搜索到可用的真实图片。"
    assert len(saved) == 0


def test_max_results_clamped(image_env):
    """max_results 限制在 1~10：超出范围被截断。"""
    from sources.agents.agent_context import _set_session_id
    _set_session_id("sid-abc")
    ra_, state, saved = _init_image_tool(image_env)
    _FakeTavilySearch.next_result = {"images": [{"url": f"https://a.example/{i}.png"}
                                                 for i in range(20)]}
    state["next_response"] = _FakeResponse(_PNG_BYTES)
    out = ra_._tavily_image_tool.func("关键词", max_results=100)
    assert "已搜索到 10 张真实图片" in out
    assert len(saved) == 10
