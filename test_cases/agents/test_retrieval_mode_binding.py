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
"""检索模式与工具绑定测试（specs/检索模式与工具绑定.md）。

覆盖验收标准：
- 选择 vector/hybrid/entity 模式时，模型可用工具中只出现对应的一个检索工具；
- none 模式（无知识库）下工具列表不含任何检索工具；auto 模式包含全部三个；
- 无论何种模式，get_current_datetime、mermaid_syntax、30 个文件操作工具（含局部编辑
  replace_text / insert_after / insert_before / replace_lines / patch_file）与图像/视频/
  媒体工具均可用；
- 未知模式回退为 auto；
- agent 缓存键包含 (web_search, mode)：同一组合复用已构建 agent，
  切换任一条件即重建（切换模式后首次问答使用新模式的工具集合）；
- 模式指令前缀：非 none 模式且无 pinned 附件上下文时注入 MODE_INSTRUCTION，
  有 pinned 附件时不注入；none/auto 不注入；
- 系统提示词联动：联网可用时追加联网指引、禁用知识库时使用无知识库版本、
  自定义提示词追加在内置提示词之后、Tavily 不可用时不追加联网指引。

实现入口：react_agent._MODE_ALLOWED_RETRIEVAL / _build_tools / get_agent /
_build_user_msg / _build_system_prompt。所有用例不触发真实 LLM 调用。
"""

import pytest

from sources.agents import react_agent as ra

# 33 个文件操作工具（specs/大模型资产文件操作工具.md 与 specs/附件与引用上下文.md 工具清单，
# 含局部编辑工具 replace_text / insert_after / insert_before / replace_lines / patch_file
# 与按行读取 read_lines / read_ext_lines、会话临时目录 list_session_files / delete_session_file）
_FILEOPS_TOOL_NAMES = {
    "file_ops_guide",
    "create_directory", "delete_directory", "rename_directory",
    "create_file", "delete_file", "write_file_content", "append_file_content", "rename_file",
    "replace_text", "insert_after", "insert_before", "replace_lines", "patch_file",
    "copy_file", "copy_directory", "move_file", "move_directory",
    "list_directory", "list_session_files", "delete_session_file",
    "read_file", "read_lines", "read_ext_file", "read_ext_lines", "read_kb_file",
    "count_file_chars", "count_ext_file_chars", "count_kb_file_chars",
    "get_current_asset_file", "list_unsaved_files", "save_asset_file",
    "save_current_edit_file",
}
# 与检索模式无关、任何模式下都必须暴露的工具
_IMAGE_TOOL_NAMES = {"image_gen_guide", "describe_image", "get_image_info", "generate_image",
                     "edit_image", "save_image_to_assets", "grade_image"}
_VIDEO_TOOL_NAMES = {"video_gen_guide", "generate_video", "generate_video_frames",
                     "generate_video_references", "edit_video", "extend_video",
                     "upscale_video", "save_video_to_assets", "grade_video"}
_MEDIA_TOOL_NAMES = {"split_audio", "clip_audio", "clip_video", "extract_video_audio",
                     "remove_video_audio", "replace_video_audio", "sort_media",
                     "extract_video_frames", "get_video_info", "get_audio_info",
                     "merge_videos", "resize_video",
                     "get_image_color_style", "get_video_color_style"}
_MTV_TOOL_NAMES = {"parse_lrc", "prepare_mtv_segments"}
_ALWAYS_TOOLS = ({"get_current_datetime", "mermaid_syntax", "ask_user"}
                 | _FILEOPS_TOOL_NAMES | _IMAGE_TOOL_NAMES | _VIDEO_TOOL_NAMES
                 | _MEDIA_TOOL_NAMES | _MTV_TOOL_NAMES)
_RETRIEVAL = {"entity_retrieve", "vector_retrieve", "hybrid_retrieve"}


@pytest.fixture(autouse=True)
def _memory_switch_off(monkeypatch):
    """本组用例只关注检索模式与工具绑定，与「长期记忆」总开关无关。

    显式关闭 memory_enabled，避免全局 config 打开时工具集多出 memory_recall。
    """
    original_get = ra.app_config.get

    def _get(key, default=None):
        if key == "memory_enabled":
            return False
        try:
            return original_get(key, default)
        except TypeError:
            # 其它用例可能注入只收 key 的假 get
            return original_get(key)

    monkeypatch.setattr(ra.app_config, "get", _get)


@pytest.fixture()
def agent_factory(monkeypatch):
    """记录 _build_agent 调用参数并以廉价对象冒充 agent，避免真实构建 LangChain agent。"""
    calls = []

    def _fake_build(web_search=False, mode="auto", level="off", extra_body=None):
        calls.append((web_search, mode, level))
        return object()

    monkeypatch.setattr(ra, "_build_agent", _fake_build)
    ra._agent_cache.clear()
    yield calls
    ra._agent_cache.clear()


def _tool_names(tools):
    return {t.name for t in tools}


# ---- 模式 -> 检索工具集合硬绑定

@pytest.mark.parametrize("mode,expected", [
    ("vector", {"vector_retrieve"}),
    ("hybrid", {"hybrid_retrieve"}),
    ("entity", {"entity_retrieve"}),
    ("none", set()),
    ("auto", {"entity_retrieve", "vector_retrieve", "hybrid_retrieve"}),
])
def test_mode_exposes_exact_retrieval_tools(mode, expected):
    """各模式暴露的检索工具与 spec 对照表严格一致。"""
    names = _tool_names(ra._build_tools(web_search=False, mode=mode))
    assert names & _RETRIEVAL == expected


def test_none_mode_has_no_retrieval_tool():
    """无知识库模式：一个检索工具都不暴露。"""
    names = _tool_names(ra._build_tools(web_search=False, mode="none"))
    assert names & _RETRIEVAL == set()


def test_auto_mode_has_all_retrieval_tools():
    """自动检索：三个检索工具全部暴露，由模型自行选择。"""
    names = _tool_names(ra._build_tools(web_search=False, mode="auto"))
    assert _RETRIEVAL <= names


@pytest.mark.parametrize("mode", ["none", "auto", "vector", "hybrid", "entity"])
def test_non_retrieval_tools_always_available(mode):
    """任何模式下时间/mermaid/文件操作/图像工具均可用。"""
    names = _tool_names(ra._build_tools(web_search=False, mode=mode))
    assert _ALWAYS_TOOLS <= names
    # 非检索工具恰好是这些，不多不少
    assert names - _RETRIEVAL == _ALWAYS_TOOLS


def test_unknown_mode_falls_back_to_auto_tools():
    """未知模式：_build_tools 按 auto 处理（暴露全部检索工具）。"""
    names = _tool_names(ra._build_tools(web_search=False, mode="bogus"))
    assert _RETRIEVAL <= names


# ---- agent 缓存键（web_search, mode）

def test_agent_cached_per_mode(agent_factory):
    """同一 (web_search, mode) 复用已构建 agent；切换模式即重建。"""
    a1 = ra.get_agent(web_search=False, mode="vector")
    a2 = ra.get_agent(web_search=False, mode="vector")
    a3 = ra.get_agent(web_search=False, mode="hybrid")
    assert a1 is a2
    assert a1 is not a3
    assert agent_factory == [(False, "vector", "off"), (False, "hybrid", "off")]


def test_agent_unknown_mode_falls_back_to_auto(agent_factory):
    """get_agent 收到未知模式时按 auto 档构建并缓存。"""
    ra.get_agent(web_search=False, mode="bogus")
    assert agent_factory == [(False, "auto", "off")]


def test_agent_cache_distinguishes_web_search(agent_factory, monkeypatch):
    """缓存键包含 web_search：开关切换后重建 agent。"""
    monkeypatch.setattr(ra, "_tavily_tool", object())  # 模拟 Tavily 可用
    off = ra.get_agent(web_search=False, mode="auto")
    on = ra.get_agent(web_search=True, mode="auto")
    on_again = ra.get_agent(web_search=True, mode="auto")
    assert off is not on
    assert on is on_again
    assert agent_factory == [(False, "auto", "off"), (True, "auto", "off")]


def test_agent_web_search_falls_back_when_tavily_unavailable(agent_factory, monkeypatch):
    """web_search=True 但 Tavily 工具不可用（未配置 key）时回退到无联网档。"""
    monkeypatch.setattr(ra, "_tavily_tool", None)
    ra.get_agent(web_search=True, mode="auto")
    assert agent_factory == [(False, "auto", "off")]


# ---- 模式指令前缀

def test_mode_instruction_injected_without_pinned():
    """非 none 模式且无 pinned 附件：系统提示前注入对应模式指令。"""
    msg = ra._build_user_msg("问题", "vector")
    assert msg.startswith("[" + ra.MODE_INSTRUCTION["vector"] + "]")
    assert "问题" in msg


def test_mode_instruction_suppressed_with_pinned():
    """存在 pinned 附件上下文时不注入模式指令。"""
    msg = ra._build_user_msg("问题", "vector",
                             pinned_context="--- 文档：a.md ---\n正文\n")
    assert ra.MODE_INSTRUCTION["vector"] not in msg
    assert "正文" in msg


@pytest.mark.parametrize("mode", ["none", "auto"])
def test_no_instruction_for_none_and_auto(mode):
    """none/auto 模式的指令为空，消息不带指令前缀。"""
    msg = ra._build_user_msg("问题", mode)
    assert not msg.startswith("[")


# ---- 系统提示词联动

def test_prompt_web_appended_when_tavily_available(monkeypatch):
    """开启联网且 Tavily 可用：使用包含联网指引的提示词（SYSTEM_PROMPT_WEB）。"""
    monkeypatch.setattr(ra, "_tavily_tool", object())
    p = ra._build_system_prompt(web_search=True, kb_enabled=True)
    assert "联网搜索能力（当前已开启）" in p
    assert "知识库检索的补充" in p


def test_prompt_web_none_when_kb_disabled(monkeypatch):
    """知识库不可用但开启联网：使用 SYSTEM_PROMPT_WEB_NONE。"""
    monkeypatch.setattr(ra, "_tavily_tool", object())
    p = ra._build_system_prompt(web_search=True, kb_enabled=False)
    assert "联网搜索能力（当前已开启，知识库已禁用）" in p
    assert "没有任何知识库检索工具" in p


def test_prompt_no_web_when_tavily_unavailable(monkeypatch):
    """Tavily 不可用（无 key）时即使开关开启也不追加联网指引。"""
    monkeypatch.setattr(ra, "_tavily_tool", None)
    p = ra._build_system_prompt(web_search=True, kb_enabled=True)
    assert "联网搜索能力" not in p


def test_prompt_kb_disabled_without_web(monkeypatch):
    """禁用知识库且未开联网：使用无知识库提示词，且不含联网指引。"""
    monkeypatch.setattr(ra, "_tavily_tool", None)
    p = ra._build_system_prompt(web_search=False, kb_enabled=False)
    assert "没有任何知识库检索工具" in p
    assert "联网搜索能力" not in p


def test_custom_prompt_appended_after_builtin(monkeypatch):
    """设置页自定义系统提示追加在内置提示词之后。"""
    from sources.core import app_config

    def fake_get(key):
        if key == "system_prompt":
            return "自定义规则文本"
        return app_config.DEFAULTS.get(key)

    monkeypatch.setattr(app_config, "get", fake_get)
    p = ra._build_system_prompt()
    assert "## 用户自定义系统提示词" in p
    assert p.endswith("自定义规则文本")
