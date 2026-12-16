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
# upscale_video：把用户设置作为块长覆盖传入
# ---------------------------------------------------------------------------

def test_upscale_video_forwards_chunk_override(monkeypatch):
    """upscale_video 把 frames_per_chunk 原样交给 _temporal_plan。"""
    calls = []
    monkeypatch.setattr(upscale._ci, "_base_url", lambda url: "http://comfy")
    monkeypatch.setattr(upscale, "_upload_video", lambda *a, **k: "src.mp4")

    def spy(template, target, frames_override=None):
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

    def spy(template, target, frames_override=None):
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
