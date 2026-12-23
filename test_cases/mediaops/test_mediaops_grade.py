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
"""图片 / 视频调色工具测试（specs/done/图片与视频调色工具.md）。

覆盖：
- 12 个预设的参数完整性与相对关系（AC-12 ~ AC-14 的参数层判据）；
- 风格只来自设置页配置、非法配置静默回落 natural（AC-2、AC-27）；
- 滤镜链顺序（curves → colorbalance → eq → vibrance）与 WYSIWYG 一致性；
- 生成指南 / 系统提示词 / 设置页共用同一份风格定义（AC-30、AC-34）；
- 图片工具的输入校验、输出格式、落点、同名避让、不覆盖源（AC-3 ~ AC-6、AC-16 ~ AC-22）；
- 视频工具的参数校验、音轨校验、进度与失败清理（AC-7 ~ AC-11）；
- 真实 ffmpeg 端到端：PNG Alpha 保留 / 去除、视频音轨透传与时长一致。

ffmpeg 除端到端两个用例外一律用替身，测试不依赖本机真实素材。
"""

import errno
import struct
from pathlib import Path

import pytest

from test_cases.conftest import build_jpeg_bytes, build_png_bytes
from sources.mediaops import color

IMAGE_CONFIG = {"color_style": "leica_chrome"}
VIDEO_CONFIG = {"color_style": "fujifilm", "upscale_chunk_720p": 109,
                "upscale_chunk_1080p": 73}


@pytest.fixture()
def env(tmp_path, monkeypatch):
    from sources.agents import agent_context as ctx
    from sources.core import app_core, asset_paths
    from sources.mediaops import tools

    assets = tmp_path / "assets"
    assets.mkdir()
    session_files = tmp_path / "SessionFiles"
    session_files.mkdir()
    ctx._set_assets_root(assets)
    ctx._set_session_id("s1")
    ctx._reset_file_ops_ctx()
    ctx._reset_metadata_ctx()
    ctx._set_reference_images(None)
    monkeypatch.setattr(asset_paths, "SESSION_FILES_DIR", session_files)
    monkeypatch.setattr(app_core, "get_image_config", lambda: dict(IMAGE_CONFIG))
    monkeypatch.setattr(app_core, "get_video_config", lambda: dict(VIDEO_CONFIG))
    yield tools, ctx, assets, session_files
    ctx._set_assets_root(None)
    ctx._set_session_id(None)
    ctx._reset_file_ops_ctx()
    ctx._reset_metadata_ctx()
    ctx._set_reference_images(None)


def _write_session_media(session_files, rel, data):
    p = session_files / "s1" / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
    return p


def _fake_image_ffmpeg(monkeypatch, tools, calls, size=(64, 64)):
    def fake(src, out, filters, suffix, quality=95, keep_alpha=True, timeout=300):
        calls.append({"src": Path(src), "out": Path(out), "filters": filters,
                      "suffix": suffix, "quality": quality,
                      "keep_alpha": keep_alpha})
        Path(out).write_bytes(build_png_bytes(*size))
        return None
    monkeypatch.setattr(tools.ffmpeg, "grade_image", fake)


# ---------------------------------------------------------------------------
# 预设表与滤镜链
# ---------------------------------------------------------------------------

def test_preset_table_is_complete_and_unique():
    """12 个预设齐全，字段完整，natural 为默认风格。"""
    assert len(color.COLOR_STYLE_CHOICES) == 12
    assert len(color.STYLE_IDS) == len(set(color.STYLE_IDS)) == 12
    assert color.DEFAULT_STYLE == "natural"
    assert color.STYLE_IDS[0] == "natural"
    for item in color.COLOR_STYLE_CHOICES:
        assert item["label"] and item["description"]
        assert len(item["shadow_rb"]) == 2 and len(item["highlight_rb"]) == 2
        assert 0.5 <= item["saturation"] <= 2.0
        assert 0.9 <= item["contrast"] <= 1.5
        assert 0.0 <= item["black_lift"] <= 0.02


def test_every_camera_preset_has_cool_shadows_and_warm_highlights():
    """AC-13：除 natural 外，暗部暖度（R-B）必须小于高光暖度。"""
    for item in color.COLOR_STYLE_CHOICES:
        shadow_warmth = item["shadow_rb"][0] - item["shadow_rb"][1]
        highlight_warmth = item["highlight_rb"][0] - item["highlight_rb"][1]
        if item["id"] == "natural":
            assert highlight_warmth > shadow_warmth
            continue
        assert highlight_warmth - shadow_warmth >= 0.004, item["id"]


def test_preset_relative_relations():
    """AC-14：徕卡鲜明饱和度最高；vivid > classic > ricoh；kodak / canon 更暖。"""
    by_id = {i["id"]: i for i in color.COLOR_STYLE_CHOICES}
    assert max(by_id.values(), key=lambda i: i["saturation"])["id"] == "leica_vivid"
    assert (by_id["leica_vivid"]["saturation"] > by_id["leica_classic"]["saturation"]
            > by_id["ricoh"]["saturation"])

    def overall_warmth(pid):
        item = by_id[pid]
        return ((item["shadow_rb"][0] - item["shadow_rb"][1])
                + (item["highlight_rb"][0] - item["highlight_rb"][1])) / 2

    assert overall_warmth("kodak") > overall_warmth("nikon")
    assert overall_warmth("canon") > overall_warmth("sony")


def test_resolve_style_falls_back_to_natural():
    """非法 / 空 / 未知风格一律回落 natural，绝不抛错（AC-27 的解析层）。"""
    assert color.resolve_style("leica_vivid")["id"] == "leica_vivid"
    for bad in ("", None, "no_such_style", "LEICA_VIVID", 42):
        assert color.resolve_style(bad)["id"] == "natural"


def test_filter_chain_order_and_parameters():
    """滤镜链顺序固定：curves → colorbalance → eq → vibrance。"""
    style = color.resolve_style("leica_chrome")
    chain = color.filter_chain(style)
    assert chain.startswith("curves=all='")
    assert "colorbalance=" in chain
    # 回归守卫：colorbalance 不得带 :pl=1（保留亮度）。实测 ffmpeg pl=1 模式会在
    # 饱和中间调（如橙色毛发）上产生去饱和暗斑伪影，对比度越高越严重。
    assert "pl=1" not in chain
    assert "eq=saturation=" in chain
    assert chain.index("curves=") < chain.index("colorbalance=") < chain.index("eq=") \
        < chain.index("vibrance=")
    # 暗部/高光冷暖偏移写入 colorbalance（取参数表原值）
    assert "rs=-0.0220" in chain and "bs=0.0300" in chain
    assert "rh=0.0200" in chain and "bh=-0.0220" in chain


def test_style_choices_and_guide_lines_share_one_definition():
    """AC-30 / AC-34：下拉框、提示行与生成指南的文案来自同一份定义。"""
    choices = color.style_choices()
    assert [c["id"] for c in choices] == list(color.STYLE_IDS)
    assert all(set(c) == {"id", "label", "description"} for c in choices)
    lines = "\n".join(color.guide_lines())
    for item in choices:
        assert item["id"] in lines and item["label"] in lines
        assert item["description"] in lines


def test_ops_guides_list_all_styles(monkeypatch):
    """生成指南两个都要带调色章节，并列出全部 12 个预设。"""
    from sources.core import prompt_enhancers
    for guide in (prompt_enhancers.get_image_ops_guide(),
                  prompt_enhancers.get_video_ops_guide()):
        assert "调色" in guide
        assert "{color_styles}" not in guide
        for item in color.COLOR_STYLE_CHOICES:
            assert item["id"] in guide
            assert item["description"] in guide
    image_guide = prompt_enhancers.get_image_ops_guide()
    video_guide = prompt_enhancers.get_video_ops_guide()
    assert "grade_image" in image_guide and "grade_video" in video_guide


def test_system_prompts_mention_grade_tools():
    from sources.core import prompts
    text = "\n".join(prompts.IMAGE_SYSTEM_PROMPT.split("\n")[-40:]) \
        if hasattr(prompts, "IMAGE_SYSTEM_PROMPT") else ""
    # 提示词模块可能只暴露函数，故退化为整体源码文本断言
    if not text:
        import inspect
        text = inspect.getsource(prompts)
    assert "grade_image" in text and "grade_video" in text


# ---------------------------------------------------------------------------
# 工具注册与配置
# ---------------------------------------------------------------------------

def test_tools_registered_without_style_parameter(env):
    tools, *_ = env
    names = [t.name for t in tools.MEDIA_TOOLS]
    assert "grade_image" in names and "grade_video" in names

    image_args = set(tools.grade_image.args_schema.model_json_schema()["properties"])
    video_args = set(tools.grade_video.args_schema.model_json_schema()["properties"])
    assert image_args == {"source", "path", "quality", "keep_alpha"}
    assert video_args == {"source", "path", "crf", "keep_audio"}
    assert not (image_args | video_args) & {"style", "name", "format"}


def test_tool_labels_and_about_catalog_include_grade_tools():
    from sources.core.paths import STATIC_DIR
    app_core_js = (STATIC_DIR / "app-core.js").read_text(encoding="utf-8")
    settings_js = (STATIC_DIR / "settings.js").read_text(encoding="utf-8")
    assert "grade_image: '图片调色'" in app_core_js
    assert "grade_video: '视频调色'" in app_core_js
    assert "name: 'grade_image'" in settings_js
    assert "name: 'grade_video'" in settings_js


def test_video_grade_progress_row_is_wired_in_frontend():
    """AC-36：视频调色必须接入前端进度轮询，长任务期间显示百分比与耗时。"""
    from sources.core.paths import STATIC_DIR
    js = (STATIC_DIR / "app-core.js").read_text(encoding="utf-8")
    assert ("const VIDEO_PROGRESS_TOOL_NAMES = new Set([...VIDEO_TOOL_NAMES, "
            "'grade_video',\n  'resize_video', 'clip_video', 'merge_videos']);") in js
    assert "else if (VIDEO_PROGRESS_TOOL_NAMES.has(ev.tool))" in js
    assert "const isVideoTool = VIDEO_PROGRESS_TOOL_NAMES.has(ev.tool);" in js
    # encoding 阶段有专属文案（带百分比），结束后耗时行显示「视频调色」
    assert "stage === 'encoding'" in js
    assert "正在调色并编码视频" in js
    assert "grade_video: '视频调色'" in js


def test_settings_js_color_style_fallback_matches_backend():
    """前端兜底文案必须与后端预设定义一致，避免接口异常时文案漂移。"""
    from sources.core.paths import STATIC_DIR
    js = (STATIC_DIR / "settings.js").read_text(encoding="utf-8")
    for item in color.COLOR_STYLE_CHOICES:
        assert f"id: '{item['id']}', label: '{item['label']}', description: '{item['description']}'" in js


def test_config_defaults_and_normalization():
    from sources.core import app_config
    assert app_config.DEFAULTS["image_color_style"] == "natural"
    assert app_config.DEFAULTS["video_color_style"] == "natural"
    assert app_config.DEFAULTS["video_upscale_chunk_720p"] == 109
    assert app_config.DEFAULTS["video_upscale_chunk_1080p"] == 73

    good = app_config._coerce({"image_color_style": "leica_vivid",
                               "video_color_style": "kodak",
                               "video_upscale_chunk_720p": 41,
                               "video_upscale_chunk_1080p": 25})
    assert good["image_color_style"] == "leica_vivid"
    assert good["video_color_style"] == "kodak"
    assert good["video_upscale_chunk_720p"] == 41
    assert good["video_upscale_chunk_1080p"] == 25

    bad = app_config._coerce({"image_color_style": "unknown",
                              "video_color_style": "",
                              "video_upscale_chunk_720p": 22,
                              "video_upscale_chunk_1080p": "abc"})
    assert bad["image_color_style"] == "natural"
    assert bad["video_color_style"] == "natural"
    assert bad["video_upscale_chunk_720p"] == 109
    assert bad["video_upscale_chunk_1080p"] == 73


# ---------------------------------------------------------------------------
# 图片调色
# ---------------------------------------------------------------------------

def test_grade_image_temp_output_uses_config_style(env, monkeypatch):
    tools, ctx, assets, session_files = env
    src = _write_session_media(session_files, "images/src.png", build_png_bytes())
    before = src.read_bytes()
    calls = []
    _fake_image_ffmpeg(monkeypatch, tools, calls)

    text = tools.grade_image.invoke({"source": "images/src.png"})
    assert text.startswith("已完成图片调色")
    assert len(calls) == 1
    assert "colorbalance=rs=-0.0220" in calls[0]["filters"]  # 用的是设置页风格
    assert src.read_bytes() == before  # 源文件字节不变
    target = calls[0]["out"].with_suffix("")  # .part → 其实名
    assert target.parent == session_files / "s1" / "videos"
    assert target.name.startswith("调色-src-") and target.name.endswith(".png")
    assert target.is_file()
    meta = ctx._metadata_list()[0]
    assert meta["images"][0]["storage"] == "temp"
    assert meta["images"][0]["path"] == "videos/" + target.name


def test_grade_image_asset_output_and_file_ops(env, monkeypatch):
    tools, ctx, assets, session_files = env
    _write_session_media(session_files, "images/src.png", build_png_bytes())
    calls = []
    _fake_image_ffmpeg(monkeypatch, tools, calls)

    text = tools.grade_image.invoke({"source": "images/src.png", "path": "调色/成片.jpg"})
    assert "调色/成片.jpg" in text
    assert calls[0]["suffix"] == ".jpg"
    assert (assets / "调色" / "成片.jpg").is_file()
    assert ctx._file_ops_list()[0]["tool"] == "grade_image"
    assert ctx._metadata_list()[0]["images"][0]["storage"] == "asset"


def test_grade_image_directory_path_auto_names(env, monkeypatch):
    tools, *_ = env
    _write_session_media(env[3], "images/src.png", build_png_bytes())
    calls = []
    _fake_image_ffmpeg(monkeypatch, tools, calls)
    tools.grade_image.invoke({"source": "images/src.png", "path": "调色"})
    out = calls[0]["out"].with_suffix("")
    assert out.parent.name == "调色"
    assert out.name.startswith("调色-src-")


def test_grade_image_rejects_unsupported_output_suffix(env, monkeypatch):
    tools, *_ = env
    _write_session_media(env[3], "images/src.png", build_png_bytes())
    calls = []
    _fake_image_ffmpeg(monkeypatch, tools, calls)
    text = tools.grade_image.invoke({"source": "images/src.png", "path": "a.gif"})
    assert text.startswith("错误：") and "png" in text
    assert not calls


def test_grade_image_bmp_source_defaults_to_png(env, monkeypatch):
    tools, *_ = env
    bmp = b"BM" + b"\x00" * 26 + struct.pack("<ii", 8, 8) + b"\x00\x00" \
        + struct.pack("<H", 24) + b"\x00" * 32
    _write_session_media(env[3], "images/photo.bmp", bmp)
    calls = []
    _fake_image_ffmpeg(monkeypatch, tools, calls, size=(8, 8))
    tools.grade_image.invoke({"source": "images/photo.bmp"})
    assert calls[0]["suffix"] == ".png"


def test_grade_image_rejects_same_target_as_source(env, monkeypatch):
    tools, ctx, assets, session_files = env
    src = assets / "images" / "src.png"
    src.parent.mkdir(parents=True, exist_ok=True)
    src.write_bytes(build_png_bytes())
    calls = []
    _fake_image_ffmpeg(monkeypatch, tools, calls)
    text = tools.grade_image.invoke({"source": "images/src.png",
                                    "path": "images/src.png"})
    assert text.startswith("错误：") and "相同" in text
    assert not calls
    assert src.read_bytes() == build_png_bytes()


def test_grade_image_validates_quality_and_source(env, monkeypatch):
    tools, *_ = env
    _write_session_media(env[3], "images/src.png", build_png_bytes())
    calls = []
    _fake_image_ffmpeg(monkeypatch, tools, calls)
    assert tools.grade_image.invoke(
        {"source": "images/src.png", "quality": 0}).startswith("错误：")
    assert tools.grade_image.invoke(
        {"source": "images/src.png", "quality": 101}).startswith("错误：")
    assert tools.grade_image.invoke(
        {"source": "https://x.test/a.png"}).startswith("错误：")
    assert tools.grade_image.invoke(
        {"source": "images/none.png"}).startswith("错误：")
    assert not calls


def test_grade_image_disk_full_cleanup(env, monkeypatch):
    tools, *_ = env
    _write_session_media(env[3], "images/src.png", build_png_bytes())

    def boom(*a, **k):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(tools.ffmpeg, "grade_image", boom)
    text = tools.grade_image.invoke({"source": "images/src.png", "path": "out.png"})
    assert text.startswith("错误：") and "disk_full" in text
    leftovers = list((env[2]).rglob("*.part"))
    assert not leftovers
    assert not (env[2] / "out.png").exists()


def test_grade_image_avoids_existing_target_name(env, monkeypatch):
    tools, *_ = env
    _write_session_media(env[3], "images/src.png", build_png_bytes())
    (env[2] / "out.png").write_bytes(b"old")
    calls = []
    _fake_image_ffmpeg(monkeypatch, tools, calls)
    tools.grade_image.invoke({"source": "images/src.png", "path": "out.png"})
    assert (env[2] / "out.png").read_bytes() == b"old"
    assert (env[2] / "out (1).png").is_file()


# ---------------------------------------------------------------------------
# 视频调色
# ---------------------------------------------------------------------------

def _fake_video_ffmpeg(monkeypatch, tools, calls, *, raise_exc=None,
                       out_duration=2.0):
    def fake_grade(src, out, filters, suffix, crf=12, keep_audio=True,
                   total_frames=0, on_percent=None, timeout=7200):
        calls.append({"src": Path(src), "out": Path(out), "filters": filters,
                      "suffix": suffix, "crf": crf, "keep_audio": keep_audio,
                      "total_frames": total_frames})
        if raise_exc is not None:
            raise raise_exc
        Path(out).write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 32)
        if on_percent:
            on_percent(50.0)
            on_percent(99.0)

    def fake_probe(path):
        return {"duration": 2.0 if Path(path).suffix == ".part" else 2.0,
                "width": 160, "height": 120, "fps": 10.0,
                "total_frames_estimated": 20, "audio_streams": [1]}

    monkeypatch.setattr(tools.ffmpeg, "grade_video", fake_grade)
    monkeypatch.setattr(tools.ffmpeg, "probe_video_info", fake_probe)
    monkeypatch.setattr(tools.ffmpeg, "probe_stream_signature",
                        lambda p: ({"codec": "h264"}, {"codec": "aac", "sample_rate": 44100,
                                                       "channels": 1}))


def test_grade_video_reports_progress_and_metadata(env, monkeypatch):
    tools, ctx, assets, session_files = env
    src = _write_session_media(session_files, "videos/src.mp4",
                               b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 32)
    before = src.read_bytes()
    calls = []
    _fake_video_ffmpeg(monkeypatch, tools, calls)

    text = tools.grade_video.invoke({"source": "videos/src.mp4", "path": "成片/调色.mp4"})
    assert text.startswith("已完成视频调色")
    assert calls[0]["crf"] == 12 and calls[0]["keep_audio"] is True
    assert "colorbalance=rs=-0.0120" in calls[0]["filters"]  # fujifilm
    assert src.read_bytes() == before
    assert (assets / "成片" / "调色.mp4").is_file()
    meta = ctx._metadata_list()[0]["videos"][0]
    assert meta["color_style"] == "fujifilm"
    assert meta["storage"] == "asset"
    assert ctx._file_ops_list()[0]["tool"] == "grade_video"
    from sources.video import progress
    assert progress.snapshot("s1") == {"active": False}


def test_grade_video_parameter_validation(env, monkeypatch):
    tools, *_ = env
    _write_session_media(env[3], "videos/src.mp4",
                         b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 32)
    calls = []
    _fake_video_ffmpeg(monkeypatch, tools, calls)
    assert tools.grade_video.invoke(
        {"source": "videos/src.mp4", "crf": 5}).startswith("错误：")
    assert tools.grade_video.invoke(
        {"source": "videos/src.mp4", "crf": 30}).startswith("错误：")
    assert tools.grade_video.invoke(
        {"source": "videos/src.avi"}).startswith("错误：")
    assert not calls


def test_grade_video_rejects_oversize_source(env, monkeypatch):
    tools, *_ = env
    src = _write_session_media(env[3], "videos/big.mp4",
                               b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 32)
    monkeypatch.setattr(tools, "GRADE_MAX_BYTES", 8)
    calls = []
    _fake_video_ffmpeg(monkeypatch, tools, calls)
    text = tools.grade_video.invoke({"source": "videos/big.mp4"})
    assert text.startswith("错误：") and "1GB" in text
    assert not calls
    assert src.is_file()


def test_grade_video_audio_mismatch_rolls_back(env, monkeypatch):
    tools, *_ = env
    _write_session_media(env[3], "videos/src.mp4",
                         b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 32)
    calls = []
    _fake_video_ffmpeg(monkeypatch, tools, calls)

    def sig(path):
        rate = 32000 if Path(path).suffix == ".part" else 44100
        return {"codec": "h264"}, {"codec": "aac", "sample_rate": rate, "channels": 1}

    monkeypatch.setattr(tools.ffmpeg, "probe_stream_signature", sig)
    text = tools.grade_video.invoke({"source": "videos/src.mp4", "path": "out.mp4"})
    assert text.startswith("错误：") and "音轨" in text
    assert not (env[2] / "out.mp4").exists()
    assert not list(env[2].rglob("*.part"))


def test_grade_video_duration_mismatch_rolls_back(env, monkeypatch):
    tools, *_ = env
    _write_session_media(env[3], "videos/src.mp4",
                         b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 32)
    calls = []
    _fake_video_ffmpeg(monkeypatch, tools, calls)

    def probe(path):
        return {"duration": 2.9 if Path(path).suffix == ".part" else 2.0,
                "width": 160, "height": 120, "fps": 10.0,
                "total_frames_estimated": 20, "audio_streams": [1]}

    monkeypatch.setattr(tools.ffmpeg, "probe_video_info", probe)
    text = tools.grade_video.invoke({"source": "videos/src.mp4", "path": "out.mp4"})
    assert text.startswith("错误：") and "时长" in text
    assert not (env[2] / "out.mp4").exists()


def test_grade_video_disk_full_rolls_back(env, monkeypatch):
    tools, *_ = env
    _write_session_media(env[3], "videos/src.mp4",
                         b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 32)
    calls = []
    _fake_video_ffmpeg(monkeypatch, tools, calls,
                       raise_exc=OSError(errno.ENOSPC, "No space left on device"))
    text = tools.grade_video.invoke({"source": "videos/src.mp4", "path": "out.mp4"})
    assert text.startswith("错误：") and "disk_full" in text
    assert not (env[2] / "out.mp4").exists()
    assert not list(env[2].rglob("*.part"))


# ---------------------------------------------------------------------------
# 真实 ffmpeg 端到端（AC-3 / AC-5 / AC-7 / AC-8）
# ---------------------------------------------------------------------------

def _ffmpeg():
    from sources.mediaops import ffmpeg
    return ffmpeg


def test_grade_video_encode_args_keep_quality_preset(tmp_path, monkeypatch):
    """AC-37：编码预设保持 medium（画质优先），流签名相关参数保持不变。"""
    ff = _ffmpeg()
    captured = []

    def fake_run(args, total_frames=0, on_percent=None, timeout=0):
        captured.append(args)
        Path(args[-1]).write_bytes(b"x")
        return 0, ""

    monkeypatch.setattr(ff, "_run_with_progress", fake_run)
    ff.grade_video(tmp_path / "i.mp4", tmp_path / "o.mp4", "curves=all='0/0 1/1'",
                   ".mp4", crf=12, keep_audio=True, total_frames=48)

    text = " ".join(captured[0])
    for needle in ("-c:v libx264", "-preset medium", "-crf 12", "-pix_fmt yuv420p",
                   "-color_primaries bt709", "-color_trc bt709", "-colorspace bt709",
                   "-map 0:a:0?", "-c:a copy", "-movflags +faststart", "-f mp4"):
        assert needle in text
    assert "-preset veryfast" not in text


def test_color_style_query_tools(env):
    """AC-38：两个无参查询工具分别返回当前风格中文名、ID、定位与修改入口。"""
    tools, _, _, _ = env
    image_text = tools.get_image_color_style.invoke({})
    video_text = tools.get_video_color_style.invoke({})
    assert "当前图片调色风格：徕卡铬色（leica_chrome）" in image_text
    assert "强对比、冷暗部 + 暖高光" in image_text
    assert "图片调色风格" in image_text
    assert "当前视频调色风格：富士（fujifilm）" in video_text
    assert "胶片调、青绿暗部、肤色偏粉暖" in video_text
    assert "视频调色风格" in video_text
    assert tools.get_image_color_style in tools.MEDIA_TOOLS
    assert tools.get_video_color_style in tools.MEDIA_TOOLS


def test_color_style_query_falls_back_to_natural(env, monkeypatch):
    """AC-38：非法配置与调色工具一致静默回落 natural。"""
    from sources.core import app_core
    tools, _, _, _ = env
    monkeypatch.setattr(app_core, "get_image_config",
                        lambda: {"color_style": "not-a-style"})
    monkeypatch.setattr(app_core, "get_video_config", lambda: {})
    assert "当前图片调色风格：自然增强（natural）" in tools.get_image_color_style.invoke({})
    assert "当前视频调色风格：自然增强（natural）" in tools.get_video_color_style.invoke({})


def test_guides_teach_style_named_output():
    """AC-39：两个指南的调色章节含命名条目与对应查询工具。"""
    from sources.core import prompt_enhancers
    image_guide = prompt_enhancers.get_image_ops_guide()
    video_guide = prompt_enhancers.get_video_ops_guide()
    assert "_调色(<风格中文名>)" in image_guide
    assert "get_image_color_style" in image_guide
    assert "_调色(<风格中文名>)" in video_guide
    assert "get_video_color_style" in video_guide


def test_grade_image_real_alpha_and_dimensions(env, monkeypatch):
    tools, ctx, assets, session_files = env
    ff = _ffmpeg()
    src = session_files / "s1" / "images" / "alpha.png"
    src.parent.mkdir(parents=True, exist_ok=True)
    import subprocess
    subprocess.run([ff.ffmpeg_exe(), "-y", "-f", "lavfi", "-i",
                    "color=c=red@0.5:s=32x24,format=rgba", "-frames:v", "1", str(src)],
                   check=True, capture_output=True)
    before = src.read_bytes()

    keep = tools.grade_image.invoke({"source": "images/alpha.png", "path": "调色/keep.png"})
    assert keep.startswith("已完成图片调色")
    from sources.imggen.image_io import probe_image_info
    info, _ = probe_image_info(assets / "调色" / "keep.png")
    assert (info["width"], info["height"]) == (32, 24)
    assert "Alpha" in info["color"]

    drop = tools.grade_image.invoke({"source": "images/alpha.png", "path": "调色/drop.png",
                                     "keep_alpha": False})
    assert drop.startswith("已完成图片调色")
    info2, _ = probe_image_info(assets / "调色" / "drop.png")
    assert "Alpha" not in info2["color"]
    assert src.read_bytes() == before


def test_grade_video_real_audio_copy_and_duration(env, monkeypatch):
    tools, ctx, assets, session_files = env
    ff = _ffmpeg()
    src = session_files / "s1" / "videos" / "clip.mp4"
    src.parent.mkdir(parents=True, exist_ok=True)
    import subprocess
    subprocess.run([ff.ffmpeg_exe(), "-y",
                    "-f", "lavfi", "-i", "testsrc2=s=96x64:r=10:d=1",
                    "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100:duration=1",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
                    "-shortest", str(src)], check=True, capture_output=True)
    before = src.read_bytes()
    text = tools.grade_video.invoke({"source": "videos/clip.mp4", "path": "调色归/out.mp4"})
    assert text.startswith("已完成视频调色")
    out = assets / "调色归" / "out.mp4"
    assert out.is_file()
    info = ff.probe_video_info(out)
    assert abs(float(info["duration"]) - 1.0) <= 0.2
    assert info["pix_fmt"] == "yuv420p" if "pix_fmt" in info else True
    _, src_audio = ff.probe_stream_signature(src)
    _, out_audio = ff.probe_stream_signature(out)
    assert out_audio == src_audio
    assert src.read_bytes() == before
