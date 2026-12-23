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
"""视频改分辨率工具（resize_video）测试。

覆盖 specs/done/视频改分辨率工具.md 的 AC-1~AC-16、AC-18~AC-22：
- 工具注册、签名与「AI 超分 vs 改分辨率」的描述消歧；
- 按短边计算目标尺寸、档位校验、拒绝缩小；
- 输入解析与错误文案（远程地址 / 缺失文件 / 非视频 / 超 1GB）；
- 默认命名 <源主名>-放大<档位>.mp4、资产落盘、重名追加序号、不覆盖源；
- 产物校验失败（分辨率 / 时长 / 音轨）不落盘、编码失败清理半成品、磁盘满中文提示；
- 编码参数（lanczos + CRF 12 + bt709 + timescale 12288 + -c:a copy）与 upscale 不变性；
- 真实 ffmpeg 端到端：480P→720P 尺寸、帧率、时长、音轨透传、流签名与无损拼接。

除最后两个端到端用例外，ffmpeg 一律用替身，测试不依赖本机素材或 GPU。
"""

import errno
from pathlib import Path

import pytest

SRC_INFO = {"duration": 2.0, "width": 864, "height": 480, "fps": 24.0,
            "bitrate_kbps": 900, "total_frames_estimated": 48,
            "video_streams": 1, "audio_streams": 1}
OUT_INFO = {"duration": 2.0, "width": 1944, "height": 1080, "fps": 24.0,
            "bitrate_kbps": 9000, "total_frames_estimated": 48,
            "video_streams": 1, "audio_streams": 1}
VIDEO_SIG = ("h264", 864, 480, 24.0, "yuv420p", 12288)
AUDIO_SIG = ("aac", 44100, 2)
MP4_BYTES = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 64


@pytest.fixture()
def env(tmp_path, monkeypatch):
    """注入会话 ID、临时目录、资产根与视频配置，并清理请求级上下文。"""
    from sources.agents import agent_context as ctx
    from sources.core import app_core, asset_paths
    from sources.video import tools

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
    monkeypatch.setattr(app_core, "get_video_config", lambda: {
        "provider": "comfyui", "api_key": "sk-test",
        "comfy_base_url": "http://127.0.0.1:8188",
        "comfy_template_upscale": "seedvr2_video_upscale"})
    yield tools, ctx, assets, session_files
    ctx._set_assets_root(None)
    ctx._set_session_id(None)
    ctx._reset_file_ops_ctx()
    ctx._reset_metadata_ctx()
    ctx._set_reference_images(None)


def _write_src(session_files, rel="videos/clip.mp4"):
    p = session_files / "s1" / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(MP4_BYTES)
    return p


def _fake_ffmpeg(monkeypatch, tools, calls, *, out_info=None,
                 src_info=None, encode_exc=None, out_audio=AUDIO_SIG):
    """替身：探测按 .part 区分源/产物；放大只写占位字节，不跑真实编码。"""
    ff = tools.media_ffmpeg

    def fake_probe(path):
        if str(path).endswith(".part"):
            return dict(out_info or OUT_INFO)
        return dict(src_info or SRC_INFO)

    def fake_scale(src, out, out_width, out_height, crf=12,
                   total_frames=0, on_percent=None, timeout=3600):
        calls.append({"src": Path(src), "out": Path(out),
                      "width": out_width, "height": out_height})
        if encode_exc is not None:
            raise encode_exc
        Path(out).write_bytes(MP4_BYTES)
        if on_percent:
            on_percent(50)
            on_percent(100)

    def fake_signature(path):
        if str(path).endswith(".part"):
            return VIDEO_SIG, out_audio
        return VIDEO_SIG, AUDIO_SIG

    monkeypatch.setattr(ff, "probe_video_info", fake_probe)
    monkeypatch.setattr(ff, "scale_video", fake_scale)
    monkeypatch.setattr(ff, "probe_stream_signature", fake_signature)
    return calls


def _session_files_of(session_files):
    root = session_files / "s1"
    return sorted(p for p in root.rglob("*") if p.is_file())


# ---------------------------------------------------------------------------
# 注册、签名与描述消歧（AC-1、AC-13、AC-14）
# ---------------------------------------------------------------------------

def test_tool_registered_with_upscale_signature():
    """AC-1：resize_video 已注册，签名与 upscale_video 一致且不含 name 参数。"""
    from sources.video import VIDEO_TOOLS, resize_video

    assert "resize_video" in {t.name for t in VIDEO_TOOLS}
    assert set(resize_video.args) == {"source_video", "resolution", "path"}
    assert resize_video.args["resolution"]["default"] == "720P"
    assert resize_video.args["path"]["default"] == ""


def test_description_distinguishes_ai_upscale():
    """AC-14：描述首句说明只放大尺寸，并给出与 upscale_video 的选择依据。"""
    from sources.video import resize_video

    doc = resize_video.description
    assert "视频改分辨率" in doc
    assert "不做 AI 超分" in doc
    assert "upscale_video" in doc
    for word in ("放大", "改分辨率", "超分", "提升画质"):
        assert word in doc


def test_upscale_tool_untouched():
    """AC-13：超分工具的参数与注册不受本次改动影响。"""
    from sources.video import VIDEO_TOOLS, upscale_video

    assert set(upscale_video.args) == {"source_video", "resolution", "path"}
    assert "upscale_video" in {t.name for t in VIDEO_TOOLS}


# ---------------------------------------------------------------------------
# 尺寸计算（AC-2、AC-3、AC-4）
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("width,height,target,expected", [
    (864, 480, "720P", (1296, 720)),
    (1296, 720, "1080P", (1944, 1080)),
    (854, 480, "720P", (1280, 720)),
    (720, 1280, "1080P", (1080, 1920)),
    (480, 856, "720P", (720, 1284)),
])
def test_plan_resize_matches_short_edge(width, height, target, expected):
    """AC-3：按短边对齐档位、长边按比例缩放并偶数对齐，画幅保持不变。"""
    from sources.video import resize

    out_w, out_h, err = resize.plan_resize(width, height, target)
    assert err is None
    assert (out_w, out_h) == expected
    assert out_w % 2 == 0 and out_h % 2 == 0
    assert min(out_w, out_h) == (720 if target == "720P" else 1080)


def test_plan_resize_rejects_unknown_target():
    """AC-2：档位只支持 720P / 1080P。"""
    from sources.video import resize

    for bad in ("4K", "2K", "1080", "", None):
        out_w, out_h, err = resize.plan_resize(864, 480, bad)
        assert (out_w, out_h) == (0, 0)
        assert "目标分辨率仅支持 720P / 1080P" in err


def test_plan_resize_refuses_to_shrink():
    """AC-4：源短边已达到或超过目标时不缩小，直接报错。"""
    from sources.video import resize

    for width, height, target in ((1280, 720, "720P"), (1920, 1080, "1080P"),
                                  (2160, 3840, "1080P")):
        _, _, err = resize.plan_resize(width, height, target)
        assert "本工具不做缩小" in err and "不低于目标档位" in err


# ---------------------------------------------------------------------------
# 输入校验与错误文案（AC-2、AC-10）
# ---------------------------------------------------------------------------

def test_tool_rejects_bad_resolution(env, monkeypatch):
    tools, ctx, assets, session_files = env
    _write_src(session_files)
    _fake_ffmpeg(monkeypatch, tools, [])

    out = tools.resize_video.invoke({"source_video": "videos/clip.mp4",
                                     "resolution": "4k"})
    assert out == "错误：目标分辨率仅支持 720P / 1080P。"
    assert ctx._metadata_list() == []


def test_tool_rejects_remote_url(env, monkeypatch):
    tools, *_ = env
    for url in ("https://example.com/a.mp4", "oss://bucket/a.mp4",
                "file:///tmp/a.mp4"):
        out = tools.resize_video.invoke({"source_video": url})
        assert "不支持公网 URL" in out


def test_tool_rejects_missing_source(env):
    tools, ctx, *_ = env
    out = tools.resize_video.invoke({"source_video": "videos/nope.mp4"})
    assert out.startswith("错误") and "源视频" in out
    assert ctx._metadata_list() == []


def test_tool_rejects_non_video(env, monkeypatch):
    tools, ctx, assets, session_files = env
    _write_src(session_files, "videos/bad.mp4")
    ff = tools.media_ffmpeg

    def boom(_path):
        raise ff.FFmpegError("moov atom not found")

    monkeypatch.setattr(ff, "probe_video_info", boom)
    out = tools.resize_video.invoke({"source_video": "videos/bad.mp4"})
    assert "无法读取源视频信息" in out and "moov atom" in out
    # 探测错误的「无法读取视频信息：」前缀不得与工具自己的前缀重复堆叠
    assert out.count("无法读取") == 1
    assert ctx._metadata_list() == []


def test_tool_rejects_oversize_input(env, monkeypatch):
    tools, ctx, assets, session_files = env
    _write_src(session_files)
    monkeypatch.setattr(tools.resize, "MAX_INPUT_BYTES", 8)
    out = tools.resize_video.invoke({"source_video": "videos/clip.mp4"})
    assert "超过 1GB" in out and "clip_video" in out
    assert ctx._metadata_list() == []


def test_tool_refuses_when_target_already_reached(env, monkeypatch):
    tools, ctx, assets, session_files = env
    _write_src(session_files)
    _fake_ffmpeg(monkeypatch, tools, [],
                 src_info={"duration": 2.0, "width": 1920, "height": 1080,
                           "fps": 24.0, "video_streams": 1, "audio_streams": 1})
    out = tools.resize_video.invoke({"source_video": "videos/clip.mp4",
                                     "resolution": "1080P"})
    assert "不做缩小" in out
    assert _session_files_of(session_files) == [session_files / "s1" / "videos" / "clip.mp4"]


# ---------------------------------------------------------------------------
# 落盘、命名与 metadata（AC-8、AC-9）
# ---------------------------------------------------------------------------

def test_default_writes_session_temp(env, monkeypatch):
    tools, ctx, assets, session_files = env
    calls = _fake_ffmpeg(monkeypatch, tools, [])
    _write_src(session_files)

    out = tools.resize_video.invoke({"source_video": "videos/clip.mp4",
                                     "resolution": "1080P"})
    assert out.startswith("已完成视频改分辨率（临时）")
    target = session_files / "s1" / "videos" / "clip-放大1080P.mp4"
    assert target.is_file()
    assert calls[0]["width"] == 1944 and calls[0]["height"] == 1080
    meta = ctx._metadata_list()[0]["videos"][0]
    assert meta["path"] == "videos/clip-放大1080P.mp4"
    assert meta["storage"] == "temp" and meta["resized"] is True
    assert (meta["width"], meta["height"]) == (1944, 1080)
    assert ctx._file_ops_list() == []
    assert not list((assets).rglob("*.mp4"))


def test_explicit_path_writes_assets_without_temp_copy(env, monkeypatch):
    tools, ctx, assets, session_files = env
    _fake_ffmpeg(monkeypatch, tools, [])
    _write_src(session_files)

    out = tools.resize_video.invoke({
        "source_video": "videos/clip.mp4", "resolution": "1080P",
        "path": "放大视频片段/1080P/成片.mp4"})
    assert out.startswith("已完成视频改分辨率（资产）")
    assert (assets / "放大视频片段" / "1080P" / "成片.mp4").is_file()
    assert not (session_files / "s1" / "videos" / "成片.mp4").exists()
    meta = ctx._metadata_list()[0]["videos"][0]
    assert meta["path"] == "放大视频片段/1080P/成片.mp4"
    assert meta["storage"] == "asset"
    assert ctx._file_ops_list()[0]["tool"] == "resize_video"


def test_duplicate_name_appends_serial(env, monkeypatch):
    tools, ctx, assets, session_files = env
    _fake_ffmpeg(monkeypatch, tools, [])
    _write_src(session_files)
    existing = assets / "放大视频片段" / "成片.mp4"
    existing.parent.mkdir(parents=True)
    existing.write_bytes(b"keep-me")

    out = tools.resize_video.invoke({
        "source_video": "videos/clip.mp4", "resolution": "1080P",
        "path": "放大视频片段/成片.mp4"})
    assert (assets / "放大视频片段" / "成片 (1).mp4").is_file()
    assert existing.read_bytes() == b"keep-me"
    assert "成片 (1).mp4" in out


# ---------------------------------------------------------------------------
# 产物校验与失败清理（AC-6、AC-7、AC-11、AC-12）
# ---------------------------------------------------------------------------

def test_verify_rejects_wrong_resolution(env, monkeypatch):
    tools, ctx, assets, session_files = env
    bad = dict(OUT_INFO, width=1920)
    _fake_ffmpeg(monkeypatch, tools, [], out_info=bad)
    _write_src(session_files)

    out = tools.resize_video.invoke({"source_video": "videos/clip.mp4",
                                     "resolution": "1080P"})
    assert "放大结果校验未通过" in out
    assert [p.name for p in (session_files / "s1" / "videos").iterdir()] == ["clip.mp4"]
    assert ctx._metadata_list() == []


def test_verify_rejects_duration_drift(env, monkeypatch):
    tools, *_ = env
    _fake_ffmpeg(monkeypatch, tools, [], out_info=dict(OUT_INFO, duration=6.0))
    _write_src(env[3])
    out = tools.resize_video.invoke({"source_video": "videos/clip.mp4",
                                     "resolution": "1080P"})
    assert "时长校验未通过" in out


def test_verify_requires_audio_passthrough(env, monkeypatch):
    tools, *_ = env
    _fake_ffmpeg(monkeypatch, tools, [], out_audio=("aac", 48000, 2))
    _write_src(env[3])
    out = tools.resize_video.invoke({"source_video": "videos/clip.mp4",
                                     "resolution": "1080P"})
    assert "音轨校验未通过" in out


def test_verify_skips_audio_when_source_silent(env, monkeypatch):
    tools, ctx, assets, session_files = env
    silent = dict(SRC_INFO, audio_streams=0)
    _fake_ffmpeg(monkeypatch, tools, [], src_info=silent,
                 out_info=dict(OUT_INFO, audio_streams=0), out_audio=None)
    _write_src(session_files)

    out = tools.resize_video.invoke({"source_video": "videos/clip.mp4",
                                     "resolution": "1080P"})
    assert out.startswith("已完成")
    assert ctx._metadata_list()[0]["videos"][0]["has_audio"] is False
    assert "无音轨" in out


def test_encode_failure_cleans_part_file(env, monkeypatch):
    tools, ctx, assets, session_files = env
    ff = tools.media_ffmpeg
    _fake_ffmpeg(monkeypatch, tools, [], encode_exc=ff.FFmpegError("Conversion failed!"))
    _write_src(session_files)

    out = tools.resize_video.invoke({"source_video": "videos/clip.mp4"})
    assert "Conversion failed!" in out
    leftovers = [p.name for p in (session_files / "s1" / "videos").iterdir()]
    assert leftovers == ["clip.mp4"]
    assert ctx._metadata_list() == []


def test_disk_full_maps_to_chinese_error(env, monkeypatch):
    tools, *_ = env
    _fake_ffmpeg(monkeypatch, tools, [],
                 encode_exc=OSError(errno.ENOSPC, "No space left on device"))
    _write_src(env[3])
    out = tools.resize_video.invoke({"source_video": "videos/clip.mp4"})
    assert "磁盘空间不足" in out and "源文件未受影响" in out


# ---------------------------------------------------------------------------
# 编码参数（AC-19）
# ---------------------------------------------------------------------------

def test_scale_video_uses_quality_first_args(tmp_path, monkeypatch):
    """AC-19：lanczos 高精度 + CRF 12 + slow + yuv420p + bt709 + tbn 12288 + 音轨透传。"""
    from sources.mediaops import ffmpeg

    captured = []

    def fake_run(args, total_frames=0, on_percent=None, timeout=0):
        captured.append(args)
        Path(args[-1]).write_bytes(b"x")
        return 0, ""

    monkeypatch.setattr(ffmpeg, "_run_with_progress", fake_run)
    out = tmp_path / "o.mp4"
    ffmpeg.scale_video(tmp_path / "i.mp4", out, 1944, 1080, total_frames=48)

    text = " ".join(captured[0])
    assert "scale=1944:1080:flags=lanczos+accurate_rnd+full_chroma_int+bitexact" in text
    for needle in ("-c:v libx264", "-preset slow", "-crf 12", "-pix_fmt yuv420p",
                   "-color_primaries bt709", "-color_trc bt709",
                   "-colorspace bt709", "-video_track_timescale 12288",
                   "-map 0:a:0?", "-c:a copy", "-movflags +faststart", "-f mp4"):
        assert needle in text


# ---------------------------------------------------------------------------
# 真实 ffmpeg 端到端（AC-6、AC-7、AC-20、AC-21、AC-22）
# ---------------------------------------------------------------------------

def _make_video(path, *, size="96x64", rate=10, duration=1, audio=True):
    import subprocess

    from sources.mediaops import ffmpeg

    path.parent.mkdir(parents=True, exist_ok=True)
    args = [ffmpeg.ffmpeg_exe(), "-y", "-f", "lavfi",
            "-i", f"testsrc2=s={size}:r={rate}:d={duration}"]
    if audio:
        args += ["-f", "lavfi", "-i",
                 f"sine=frequency=440:sample_rate=44100:duration={duration}",
                 "-c:a", "aac", "-ac", "2", "-shortest"]
    args += ["-c:v", "libx264", "-pix_fmt", "yuv420p", str(path)]
    subprocess.run(args, check=True, capture_output=True)


def test_real_ffmpeg_resize_keeps_audio_and_stream_signature(env):
    """AC-6/7/21：真实放大保留音轨、帧率、时长，流签名与超分产物对齐。"""
    from sources.mediaops import ffmpeg

    tools, ctx, assets, session_files = env
    src = session_files / "s1" / "videos" / "clip.mp4"
    _make_video(src)
    before = src.read_bytes()

    out = tools.resize_video.invoke({"source_video": "videos/clip.mp4",
                                     "resolution": "720P"})
    assert out.startswith("已完成视频改分辨率（临时）"), out
    target = session_files / "s1" / "videos" / "clip-放大720P.mp4"
    info = ffmpeg.probe_video_info(target)
    assert (info["width"], info["height"]) == (1080, 720)
    assert info["fps"] == pytest.approx(10.0, abs=0.05)
    assert info["duration"] == pytest.approx(1.0, abs=0.25)
    assert info["audio_streams"] == 1
    video_sig, audio_sig = ffmpeg.probe_stream_signature(target)
    assert video_sig == ("h264", 1080, 720, 10.0, "yuv420p", 12288)
    assert audio_sig == ("aac", 44100, 2)
    assert src.read_bytes() == before


def test_real_ffmpeg_products_merge_with_stream_copy(env, tmp_path):
    """AC-20/22：同档位产物流签名一致，merge_videos 判定为可 -c copy 无损拼接。"""
    import shutil

    from sources.mediaops import ffmpeg

    tools, ctx, assets, session_files = env
    src = session_files / "s1" / "videos" / "clip.mp4"
    _make_video(src)
    assert tools.resize_video.invoke({"source_video": "videos/clip.mp4",
                                      "resolution": "720P"}).startswith("已完成")
    first = session_files / "s1" / "videos" / "clip-放大720P.mp4"
    twin = tmp_path / "twin.mp4"
    shutil.copyfile(first, twin)

    merged = tmp_path / "merged.mp4"
    reencoded = ffmpeg.merge_videos([first, twin], merged)
    assert reencoded is False
    assert ffmpeg.probe_video_info(merged)["duration"] == pytest.approx(2.0, abs=0.3)


# ---------------------------------------------------------------------------
# 提示词、关于页与 Agent 注册（AC-15、AC-16、AC-18）
# ---------------------------------------------------------------------------

def test_prompt_and_guide_mention_resize():
    """AC-16：系统提示词与视频指南都说明改分辨率能力及其与超分的区别。"""
    from sources.core.prompt_enhancers import get_video_ops_guide
    from sources.core.prompts import SYSTEM_PROMPT_VIDEO

    assert "resize_video" in SYSTEM_PROMPT_VIDEO
    assert "视频改分辨率" in SYSTEM_PROMPT_VIDEO
    guide = get_video_ops_guide()
    assert "resize_video" in guide and "视频改分辨率" in guide


def test_about_page_lists_resize_tool():
    """AC-15：关于页工具列表显示中文名，不暴露英文工具名。"""
    from sources.core.paths import STATIC_DIR

    settings = (STATIC_DIR / "settings.js").read_text(encoding="utf-8")
    core = (STATIC_DIR / "app-core.js").read_text(encoding="utf-8")
    assert "name: 'resize_video'" in settings
    assert "resize_video: '视频改分辨率'" in core


def test_agent_registers_resize_tool():
    """AC-18：工具名注册到媒体组与视频产物域，metadata 才能下发视频卡片。"""
    from sources.agents import react_agent

    assert "resize_video" in react_agent._MEDIA_TOOL_NAMES
    assert react_agent._WRITE_TOOL_DOMAINS["resize_video"] == "video"


def test_frontend_shows_resize_progress_row():
    """AC-23：放大是本地 ffmpeg 长任务，前端必须轮询进度并显示百分比与中文耗时行。"""
    from sources.core.paths import STATIC_DIR

    js = (STATIC_DIR / "app-core.js").read_text(encoding="utf-8")
    assert "'resize_video', 'clip_video', 'merge_videos']" in js
    assert "else if (VIDEO_PROGRESS_TOOL_NAMES.has(ev.tool))" in js
    assert "const isVideoTool = VIDEO_PROGRESS_TOOL_NAMES.has(ev.tool);" in js
    assert "正在放大视频" in js
    assert "resize_video: '视频改分辨率'" in js
