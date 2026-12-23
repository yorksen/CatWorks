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
"""超分时间分块可配置测试（specs/done/超分时间分块可配置.md）。

覆盖：
- 720P / 1080P 内置定档与未知档位回退（AC-3、AC-4）；
- 取值优先级：模板 defaults.FRAMES_PER_CHUNK → 用户设置 → 内置定档（AC-5）；
- 非 4n+1 / 无法解析的值逐级回退，绝不把非法帧数交给 ComfyUI（AC-6）；
- temporal_overlap 恒为 1 且不受块长与模板影响（AC-7）；
- upscale_video 把用户设置作为块长覆盖传入时间分块（AC-8）；
- 配置项默认值、归一化与 choices 下发（AC-1、AC-2、AC-9）；
- 视频工具按目标档位取对应键（AC-8）。
"""

import pytest

from sources.video import upscale

_EMPTY_TEMPLATE = {"id": "t", "graph": {}, "defaults": {}}


# ---------------------------------------------------------------------------
# _temporal_plan：定档、优先级与回退
# ---------------------------------------------------------------------------

def test_builtin_frames_per_chunk_by_target():
    """未配置时按内置定档：720P=109、1080P=73；未知档位按 720P。"""
    assert upscale._temporal_plan(_EMPTY_TEMPLATE, "720P") == (109, 1)
    assert upscale._temporal_plan(_EMPTY_TEMPLATE, "1080P") == (73, 1)
    assert upscale._temporal_plan(_EMPTY_TEMPLATE, "1080p") == (73, 1)
    assert upscale._temporal_plan(_EMPTY_TEMPLATE, "") == (109, 1)
    assert upscale._temporal_plan(_EMPTY_TEMPLATE, None) == (109, 1)


def test_user_setting_applies_when_template_silent():
    """模板未声明 FRAMES_PER_CHUNK 时，用户设置的块长生效。"""
    assert upscale._temporal_plan(_EMPTY_TEMPLATE, "720P", 41) == (41, 1)
    assert upscale._temporal_plan(_EMPTY_TEMPLATE, "1080P", 25) == (25, 1)
    assert upscale._temporal_plan(_EMPTY_TEMPLATE, "1080P", 21) == (21, 1)


def test_template_declared_frames_per_chunk_wins():
    """自定义模板 defaults 显式声明时以模板为准，压过用户设置。"""
    template = {"defaults": {"FRAMES_PER_CHUNK": 57}}
    assert upscale._temporal_plan(template, "720P", 41) == (57, 1)
    assert upscale._temporal_plan(template, "1080P", 25) == (57, 1)


def test_invalid_template_value_falls_back_to_user_setting():
    """模板值不是 4n+1 或无法解析时，继续向用户设置回退。"""
    for bad in (22, 0, -3, "abc", None):
        template = {"defaults": {"FRAMES_PER_CHUNK": bad}}
        assert upscale._temporal_plan(template, "720P", 41) == (41, 1), bad


def test_invalid_user_value_falls_back_to_builtin():
    """用户设置非法时回退内置定档，避免非法帧数送进 ComfyUI。"""
    for bad in (22, 0, -5, "abc", 2.5):
        assert upscale._temporal_plan(_EMPTY_TEMPLATE, "720P", bad) == (109, 1), bad
        assert upscale._temporal_plan(_EMPTY_TEMPLATE, "1080P", bad) == (73, 1), bad


def test_template_and_user_both_invalid_uses_builtin():
    template = {"defaults": {"FRAMES_PER_CHUNK": 23}}
    assert upscale._temporal_plan(template, "1080P", 22) == (73, 1)


def test_temporal_overlap_stays_one():
    """块间重叠默认恒为 1，不随块长配置变化；模板显式声明时仍以模板为准。"""
    for target in ("720P", "1080P"):
        for override in (None, 21, 109):
            assert upscale._temporal_plan(_EMPTY_TEMPLATE, target, override)[1] == 1
    template = {"defaults": {"TEMPORAL_OVERLAP": 3, "FRAMES_PER_CHUNK": 41}}
    assert upscale._temporal_plan(template, "720P")[1] == 3


def test_temporal_plan_tolerates_bad_template_shape():
    """模板不是 dict / defaults 不是 dict 时不抛错，按内置定档。"""
    assert upscale._temporal_plan(None, "720P", 41) == (41, 1)
    assert upscale._temporal_plan({"defaults": []}, "1080P", None) == (73, 1)


# ---------------------------------------------------------------------------
# plan_chunk_frames：尾块自适应（AC-12 ~ AC-15）
# ---------------------------------------------------------------------------

def test_plan_chunk_keeps_cap_when_tail_is_healthy():
    """尾块本来就有足够帧数、或恰好整除时，保持定档不变。"""
    assert upscale.plan_chunk_frames(219, 73) == 73      # 73×3 整除
    assert upscale.plan_chunk_frames(1000, 73) == 73     # 尾块 51 帧
    assert upscale.plan_chunk_frames(146, 73) == 73      # 73×2
    assert upscale.plan_chunk_frames(220, 65) == 65      # 尾块 25 帧


def test_plan_chunk_fixes_degenerate_tail():
    """220 帧按 73 切会留下 1 帧尾块，应下调到 65（65/65/65/25）。"""
    assert upscale.plan_chunk_frames(220, 73) == 65
    # 720P：220 帧按 109 切留下 2 帧尾块，应下调到 97（97/97/26）
    assert upscale.plan_chunk_frames(220, 109) == 97


def test_plan_chunk_never_exceeds_cap_and_keeps_4n_plus_1():
    """任何片长下：块长不超过上限、恒为 4n+1、尾块不短于 21 帧（除非回退原值）。"""
    for cap in (73, 109, 41, 21):
        for total in range(1, 640):
            frames = upscale.plan_chunk_frames(total, cap)
            assert frames <= cap, (total, cap, frames)
            assert frames >= 1 and (frames - 1) % 4 == 0, (total, cap, frames)
            if total <= cap:
                assert frames == cap
                continue
            if frames != cap:  # 发生自适应时，尾块必须达到最短帧数
                chunks = -(-total // frames)
                tail = total - (chunks - 1) * frames
                assert tail >= 21, (total, cap, frames, tail)


def test_plan_chunk_prefers_unchanged_chunk_count():
    """同块数有解时不增加块数（显存与耗时都不变）。"""
    for total in (110, 147, 220, 221, 500, 999):
        cap = 73
        frames = upscale.plan_chunk_frames(total, cap)
        if frames != cap:
            assert -(-total // frames) == -(-total // cap), (total, frames)


def test_plan_chunk_handles_unknown_or_invalid_input():
    """总帧数未知、非法，或上限本身非法时保持原值，不抛错。"""
    assert upscale.plan_chunk_frames(None, 73) == 73
    assert upscale.plan_chunk_frames(0, 73) == 73
    assert upscale.plan_chunk_frames(-5, 73) == 73
    assert upscale.plan_chunk_frames("abc", 73) == 73
    assert upscale.plan_chunk_frames(500, 70) == 70    # 上限非 4n+1 时不动
    assert upscale.plan_chunk_frames(100, 21) == 21    # 上限已到下限
    assert upscale.plan_chunk_frames(30, 73) == 73     # 单块场景不变


def test_temporal_plan_applies_adaptive_when_total_known():
    """_temporal_plan 拿到总帧数后做尾块自适应；缺省时保持定档。"""
    assert upscale._temporal_plan(_EMPTY_TEMPLATE, "1080P", 73, 220) == (65, 1)
    assert upscale._temporal_plan(_EMPTY_TEMPLATE, "1080P", 73, 219) == (73, 1)
    assert upscale._temporal_plan(_EMPTY_TEMPLATE, "1080P", 73) == (73, 1)
    assert upscale._temporal_plan(_EMPTY_TEMPLATE, "720P", None, 220) == (97, 1)
    # 模板显式声明的块长同样只是上限，尾块自适应依然生效
    template = {"defaults": {"FRAMES_PER_CHUNK": 73}}
    assert upscale._temporal_plan(template, "1080P", None, 220) == (65, 1)


def test_upscale_video_forwards_total_frames(monkeypatch):
    """upscale_video 把 total_frames 交给 _temporal_plan 做尾块自适应。"""
    calls = []
    monkeypatch.setattr(upscale._ci, "_base_url", lambda url: "http://comfy")
    monkeypatch.setattr(upscale, "_upload_video", lambda *a, **k: "src.mp4")

    def spy(template, target, frames_override=None, total_frames=None):
        calls.append((target, frames_override, total_frames))
        raise upscale.UpscaleError("stop")

    monkeypatch.setattr(upscale, "_temporal_plan", spy)
    with pytest.raises(upscale.UpscaleError):
        upscale.upscale_video("a.mp4", base_url="http://comfy",
                              template={"id": "t", "graph": {}},
                              target="1080P", width=864, height=480,
                              frames_per_chunk=73, total_frames=220)
    assert calls == [("1080P", 73, 220)]


def test_upscale_tool_passes_estimated_total_frames():
    """工具层把探测到的总帧数估计值传入协议层。"""
    from sources.core.paths import PROJECT_ROOT

    src = (PROJECT_ROOT / "sources" / "video" / "tools.py").read_text(encoding="utf-8")
    assert 'total_frames=info.get("total_frames_estimated")' in src


# ---------------------------------------------------------------------------
# upscale_video：把用户设置作为块长覆盖传入
# ---------------------------------------------------------------------------

def test_upscale_video_forwards_chunk_override(monkeypatch):
    """upscale_video 把 frames_per_chunk 原样交给 _temporal_plan。"""
    calls = []
    monkeypatch.setattr(upscale._ci, "_base_url", lambda url: "http://comfy")
    monkeypatch.setattr(upscale, "_upload_video", lambda *a, **k: "src.mp4")

    def spy(template, target, frames_override=None, total_frames=None):
        calls.append((target, frames_override))
        raise upscale.UpscaleError("stop")

    monkeypatch.setattr(upscale, "_temporal_plan", spy)
    with pytest.raises(upscale.UpscaleError):
        upscale.upscale_video("a.mp4", base_url="http://comfy",
                              template={"id": "t", "graph": {}},
                              target="1080P", width=1280, height=720,
                              frames_per_chunk=73)
    assert calls == [("1080P", 73)]


def test_upscale_video_forwards_none_when_unset(monkeypatch):
    """不传块长时保持 None，由 _temporal_plan 走内置定档。"""
    calls = []
    monkeypatch.setattr(upscale._ci, "_base_url", lambda url: "http://comfy")
    monkeypatch.setattr(upscale, "_upload_video", lambda *a, **k: "src.mp4")

    def spy(template, target, frames_override=None, total_frames=None):
        calls.append((target, frames_override))
        raise upscale.UpscaleError("stop")

    monkeypatch.setattr(upscale, "_temporal_plan", spy)
    with pytest.raises(upscale.UpscaleError):
        upscale.upscale_video("a.mp4", base_url="http://comfy",
                              template={"id": "t", "graph": {}},
                              target="720P", width=640, height=360)
    assert calls == [("720P", None)]


# ---------------------------------------------------------------------------
# 配置项与链路
# ---------------------------------------------------------------------------

def test_chunk_choices_and_defaults():
    """候选值 21…109 步长 4，共 23 项；默认 109 / 73。"""
    from sources.core import app_config

    assert list(app_config.UPSCALE_CHUNK_CHOICES) == list(range(21, 110, 4))
    assert len(app_config.UPSCALE_CHUNK_CHOICES) == 23
    assert app_config.DEFAULTS["video_upscale_chunk_720p"] == 109
    assert app_config.DEFAULTS["video_upscale_chunk_1080p"] == 73
    for value in app_config.UPSCALE_CHUNK_CHOICES:
        assert (value - 1) % 4 == 0


def test_chunk_config_normalization():
    """合法值保留，非法值回退默认。"""
    from sources.core import app_config

    ok = app_config._coerce({"video_upscale_chunk_720p": 41,
                             "video_upscale_chunk_1080p": "25"})
    assert ok["video_upscale_chunk_720p"] == 41
    assert ok["video_upscale_chunk_1080p"] == 25
    for bad in (22, 0, 111, "abc"):
        out = app_config._coerce({"video_upscale_chunk_720p": bad,
                                  "video_upscale_chunk_1080p": bad})
        assert out["video_upscale_chunk_720p"] == 109, bad
        assert out["video_upscale_chunk_1080p"] == 73, bad


def test_video_config_exposes_chunk_settings(monkeypatch):
    """get_video_config 把两个块长键原样带给视频工具层。"""
    from sources.core import app_config, app_core

    monkeypatch.setattr(app_config, "load_config", lambda: {
        "video_provider": "comfyui",
        "video_upscale_chunk_720p": 41,
        "video_upscale_chunk_1080p": 25,
    })
    cfg = app_core.get_video_config()
    assert cfg["upscale_chunk_720p"] == 41
    assert cfg["upscale_chunk_1080p"] == 25


def test_video_config_chunk_defaults(monkeypatch):
    """配置缺键时回落到内置定档。"""
    from sources.core import app_config, app_core

    monkeypatch.setattr(app_config, "load_config", lambda: {"video_provider": "comfyui"})
    cfg = app_core.get_video_config()
    assert cfg["upscale_chunk_720p"] == 109
    assert cfg["upscale_chunk_1080p"] == 73


def test_upscale_tool_picks_chunk_by_target():
    """超分工具按目标档位分别读取 1080P / 720P 块长键。"""
    from sources.core.paths import PROJECT_ROOT

    src = (PROJECT_ROOT / "sources" / "video" / "tools.py").read_text(encoding="utf-8")
    assert '"upscale_chunk_1080p" if target == "1080P" else "upscale_chunk_720p"' in src
    assert "frames_per_chunk=" in src


def test_settings_ui_exposes_chunk_selects():
    """设置页「视频设置」卡片内有两个块长下拉框，候选 21…109 步长 4。"""
    from sources.core.paths import STATIC_DIR

    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    js = (STATIC_DIR / "settings.js").read_text(encoding="utf-8")
    for key in ("cfgVideoUpscaleChunk720p", "cfgVideoUpscaleChunk1080p"):
        assert f'id="{key}"' in html
    i_timeout = html.index('id="cfgVideoUpscaleSubmitTimeout"')
    assert i_timeout < html.index('id="cfgVideoUpscaleChunk720p"') \
        < html.index('id="cfgVideoUpscaleChunk1080p"')
    assert "Array.from({ length: 23 }, (_, i) => 21 + i * 4)" in js \
        or "Array.from({length:23},(_,i)=>21+i*4)" in js.replace(" ", "")
    assert "upscale_chunk_choices" in js
    # 默认值（720P=109、1080P=73）在下拉选项中需标注「(默认)」
    assert "UPSCALE_CHUNK_DEFAULT_720P = 109" in js
    assert "UPSCALE_CHUNK_DEFAULT_1080P = 73" in js
    assert "' (默认)'" in js or '" (默认)"' in js
    # 三处渲染入口（初始化 / 拉取配置 / 恢复默认）都按档位传入对应默认值闭包
    assert js.count("fmtChunkChoice(v, UPSCALE_CHUNK_DEFAULT_720P)") == 3
    assert js.count("fmtChunkChoice(v, UPSCALE_CHUNK_DEFAULT_1080P)") == 3
