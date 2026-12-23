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
"""视频超分配置与工具注册测试（AC-1、AC-3、AC-25、AC-26）。

覆盖：
- 新增三个配置键的默认值、合法值与非法回退；
- get_video_config 暴露超分模板与超时；
- 超分配置独立于 video_provider；
- upscale_video 已注册并出现在系统提示词 / 视频指南中。
"""

from sources.core import app_config, app_core


def test_convert_ui_lists_upscale_task():
    """AC-33：视频模板转换的任务类型下拉与上传回填都支持 upscale。"""
    from sources.core.paths import STATIC_DIR

    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    js = (STATIC_DIR / "settings.js").read_text(encoding="utf-8")
    assert '<option value="upscale">视频超分（upscale）</option>' in html
    assert "'t2v', 'fl2v', 'ref2v', 'upscale'" in js


def test_upscale_config_defaults():
    out = app_config._coerce({})
    assert out["video_comfy_template_upscale"] == "seedvr2_video_upscale"
    assert out["video_upscale_gen_timeout"] == 3600
    assert out["video_upscale_submit_timeout"] == 60


def test_upscale_config_accepts_valid_choices():
    out = app_config._coerce({
        "video_comfy_template_upscale": "my_upscale",
        "video_upscale_gen_timeout": 7200,
        "video_upscale_submit_timeout": 120,
    })
    assert out["video_comfy_template_upscale"] == "my_upscale"
    assert out["video_upscale_gen_timeout"] == 7200
    assert out["video_upscale_submit_timeout"] == 120


def test_upscale_config_invalid_falls_back():
    out = app_config._coerce({
        "video_comfy_template_upscale": "bad/id",
        "video_upscale_gen_timeout": "abc",
        "video_upscale_submit_timeout": 999,
    })
    assert out["video_comfy_template_upscale"] == "seedvr2_video_upscale"
    assert out["video_upscale_gen_timeout"] == 3600
    assert out["video_upscale_submit_timeout"] == 60


def test_video_config_exposes_upscale(monkeypatch):
    monkeypatch.setattr(app_config, "load_config", lambda: {
        "video_provider": "comfyui",
        "video_comfy_base_url": "http://127.0.0.1:8188",
        "video_comfy_template_upscale": "seedvr2_video_upscale",
        "video_upscale_gen_timeout": 3600,
        "video_upscale_submit_timeout": 60,
    })
    cfg = app_core.get_video_config()
    assert cfg["comfy_template_upscale"] == "seedvr2_video_upscale"
    assert cfg["upscale_gen_timeout"] == 3600
    assert cfg["upscale_submit_timeout"] == 60


def test_upscale_config_ignores_video_provider(monkeypatch):
    """AC-26：video_provider=dashscope 时仍返回 ComfyUI 超分地址与模板。"""
    monkeypatch.setattr(app_config, "load_config", lambda: {
        "video_provider": "dashscope",
        "video_model": "wan3.0-video",
        "video_comfy_base_url": "http://gpu:8188",
        "video_comfy_template_upscale": "my_upscale",
    })
    cfg = app_core.get_video_config()
    assert cfg["provider"] == "dashscope"
    assert cfg["comfy_base_url"] == "http://gpu:8188"
    assert cfg["comfy_template_upscale"] == "my_upscale"


def test_upscale_tool_registered():
    """AC-3：upscale_video 已加入 VIDEO_TOOLS 并从包内导出。"""
    from sources.video import VIDEO_TOOLS, upscale_video

    assert "upscale_video" in {t.name for t in VIDEO_TOOLS}
    assert upscale_video.name == "upscale_video"
    doc = upscale_video.description
    for needle in ("720P", "1080P", "clip_video", "merge_videos"):
        assert needle in doc


def test_prompts_and_guide_mention_upscale():
    """AC-3：系统提示词与视频指南都包含超分工具与场景。"""
    from sources.core.prompt_enhancers import get_video_ops_guide
    from sources.core.prompts import SYSTEM_PROMPT_VIDEO

    assert "upscale_video" in SYSTEM_PROMPT_VIDEO
    assert "已有视频" in SYSTEM_PROMPT_VIDEO
    guide = get_video_ops_guide()
    assert "upscale_video" in guide
    assert "视频超分" in guide


def test_upscale_tool_in_agent_video_tools():
    """AC-30：超分必须按视频工具透传 metadata 与耗时，否则前端误判失败。"""
    from sources.agents import react_agent

    assert "upscale_video" in react_agent._VIDEO_TOOL_NAMES
    assert react_agent._WRITE_TOOL_DOMAINS["upscale_video"] == "video"


def test_upscale_tool_call_summary_shows_target():
    """AC-30：工具气泡摘要必须带出目标档位，便于在聊天窗口直接确认。"""
    from sources.agents import react_agent

    text = react_agent._tool_input_summary({
        "source_video": "videos/a.mp4", "resolution": "1080P", "path": "out.mp4"})
    assert "videos/a.mp4" in text
    assert "1080P" in text
    assert "out.mp4" in text
