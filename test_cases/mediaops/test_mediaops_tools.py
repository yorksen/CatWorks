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
"""媒体操作工具测试：编号规则、切分长度解析、切分/提帧/排序/合并。

覆盖《参考音频分段成片与 OSS 媒体托管》AC-3、AC-3b、AC-3c、AC-5~AC-9、
AC-11、AC-12、AC-15~AC-19：
- 自然排序与 seg_NNN 编号；
- 切分长度「显式 > 设置页 > 跟随模型」优先级与超限报错；
- 临时/资产两种来源的切片目录与 file_ops；
- 排序工具返回可照抄清单、失败项不返回顺序；
- 合并工具不信任传入顺序、默认临时、按需资产、metadata.storage；
- 首尾帧提取默认临时、落盘资产；
- 从视频提取音频：默认 mp3 临时产出、按 path 后缀落盘、metadata.audios 下发。

ffmpeg 一律用替身，测试不依赖本机真实音视频文件。
"""

import pytest

from test_cases.conftest import build_png_bytes

CONFIG = {"provider": "dashscope", "model": "wan3.0-video",
          "api_key": "sk-test", "timeout": 1800, "audio_split_seconds": 0}
MP4_BYTES = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 64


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
    monkeypatch.setattr(app_core, "get_video_config", lambda: dict(CONFIG))
    yield tools, ctx, assets, session_files
    ctx._set_assets_root(None)
    ctx._set_session_id(None)
    ctx._reset_file_ops_ctx()
    ctx._reset_metadata_ctx()
    ctx._set_reference_images(None)


def _fake_split(monkeypatch, tools, count=3):
    """替身：mock clip_media（split_local_audio 现在循环调它）+ mock resolve_split_seconds 让分段数与 count 匹配。"""
    seg_seconds = 3.0  # 每段 3 秒，总时长 = count * seg_seconds
    total_dur = seg_seconds * count

    def fake_clip(src, out_path, start_second, duration, audio_codec=""):
        out_path = out_path if hasattr(out_path, "write_bytes") else __import__("pathlib").Path(out_path)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(b"RIFF" + b"\x00" * 20)
        return out_path

    def fake_probe(path):
        # 源音频返回总时长；切片返回 segment 时长
        if path.suffix.lower() == ".wav" and "seg_" in path.name:
            return seg_seconds
        return total_dur

    def fake_resolve(explicit):
        return (seg_seconds, None)

    monkeypatch.setattr(tools.ffmpeg, "clip_media", fake_clip)
    monkeypatch.setattr(tools.ffmpeg, "probe_duration", fake_probe)
    monkeypatch.setattr(tools, "resolve_split_seconds", fake_resolve)


# ---- 编号与自然排序 ----

def test_natural_sort_and_seg_naming():
    from sources.mediaops import naming

    assert naming.natural_sort(["seg_10.wav", "seg_2.wav", "seg_001.wav"]) == \
        ["seg_001.wav", "seg_2.wav", "seg_10.wav"]
    assert naming.seg_filename(1) == "seg_001.wav"
    assert naming.seg_filename(1000) == "seg_1000.wav"
    assert naming.merged_name("舞剑_seg_001.mp4") == "舞剑_合并.mp4"
    assert naming.merged_name("主题-3.mp4") == "主题_合并.mp4"


# ---- 切分长度解析 ----

def test_split_seconds_follow_model(env):
    tools, _, _, _ = env
    assert tools.resolve_split_seconds(0) == (15, None)


def test_split_seconds_manual_and_limit(env, monkeypatch):
    tools, _, _, _ = env
    from sources.core import app_core
    monkeypatch.setattr(app_core, "get_video_config",
                        lambda: dict(CONFIG, audio_split_seconds=10))
    assert tools.resolve_split_seconds(0) == (10, None)
    assert tools.resolve_split_seconds(5) == (5, None)
    seconds, err = tools.resolve_split_seconds(20)
    assert seconds == 0 and "上限 15 秒" in err


def test_split_seconds_unsupported_model(env, monkeypatch):
    tools, _, _, _ = env
    from sources.core import app_core
    monkeypatch.setattr(app_core, "get_video_config",
                        lambda: dict(CONFIG, model="wan2.7-video"))
    seconds, err = tools.resolve_split_seconds(0)
    assert seconds == 0 and "不支持参考音频" in err


def test_split_seconds_config_over_limit(env, monkeypatch):
    tools, _, _, _ = env
    from sources.core import app_core
    monkeypatch.setattr(app_core, "get_video_config",
                        lambda: dict(CONFIG, model="wan2.7-video",
                                     audio_split_seconds=15))
    seconds, err = tools.resolve_split_seconds(0)
    assert seconds == 0 and "不支持参考音频" in err


# ---- 切分工具 ----

def test_split_temp_audio_outputs_numbered_segments(env, monkeypatch):
    tools, ctx, assets, session_files = env
    audio = session_files / "s1" / "music.mp3"
    audio.parent.mkdir(parents=True)
    audio.write_bytes(b"ID3")
    _fake_split(monkeypatch, tools, 3)
    out = tools.split_audio.invoke({"source": "music.mp3"})
    assert out.startswith("已切分音频")
    assert "会话临时目录" in out and "未写入资产" in out
    assert "seg_001.wav" in out and "seg_003.wav" in out
    assert "1. " in out and "3. " in out
    d = session_files / "s1" / "audio_split" / "music"
    assert [p.name for p in sorted(d.glob("seg_*.wav"))] == \
        ["seg_001.wav", "seg_002.wav", "seg_003.wav"]
    assert ctx._file_ops_list() == []


def test_split_asset_audio_defaults_to_temp_without_landing(env, monkeypatch):
    """资产音频默认也切到会话临时目录，不得静默写入资产（用户说「不落盘」时尤其如此）。"""
    tools, ctx, assets, session_files = env
    src = assets / "music" / "theme.mp3"
    src.parent.mkdir(parents=True)
    src.write_bytes(b"ID3")
    _fake_split(monkeypatch, tools, 2)
    out = tools.split_audio.invoke({"source": "music/theme.mp3"})
    assert "会话临时目录" in out and "未写入资产" in out
    assert "audio_split/music/theme/seg_001.wav" in out
    assert (session_files / "s1" / "audio_split" / "music" / "theme" / "seg_002.wav").is_file()
    assert not (assets / "music" / "theme_splits").exists()
    assert ctx._file_ops_list() == []


def test_split_asset_audio_path_writes_asset_and_flags(env, monkeypatch):
    tools, ctx, assets, _ = env
    src = assets / "music" / "theme.mp3"
    src.parent.mkdir(parents=True)
    src.write_bytes(b"ID3")
    _fake_split(monkeypatch, tools, 2)
    out = tools.split_audio.invoke({"source": "music/theme.mp3",
                                    "path": "music/theme_splits"})
    assert "资产目录 music/theme_splits" in out and "已落盘" in out
    assert (assets / "music" / "theme_splits" / "seg_002.wav").is_file()
    ops = ctx._file_ops_list()
    assert ops and ops[0]["path"] == "music/theme_splits"


def test_split_rejects_non_audio(env):
    tools, _, assets, _ = env
    f = assets / "a.md"
    f.write_text("x", encoding="utf-8")
    out = tools.split_audio.invoke({"source": "a.md"})
    assert out.startswith("错误") and "wav" in out


# ---- 排序工具 ----

def test_sort_media_reorders_mixed(env):
    tools, _, assets, _ = env
    for rel in ("v/主题_seg_010.mp4", "v/主题_seg_002.mp4", "a/seg_001.wav"):
        p = assets / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"x")
    out = tools.sort_media.invoke({"sources": [
        "v/主题_seg_010.mp4", "a/seg_001.wav", "v/主题_seg_002.mp4"]})
    assert "已重排" in out
    assert out.index("a/seg_001.wav") < out.index("v/主题_seg_002.mp4")
    assert out.index("v/主题_seg_002.mp4") < out.index("v/主题_seg_010.mp4")


def test_sort_media_failure_stops_order(env):
    tools, _, assets, _ = env
    p = assets / "v" / "seg_001.mp4"
    p.parent.mkdir(parents=True)
    p.write_bytes(b"x")
    out = tools.sort_media.invoke({"sources": ["v/seg_001.mp4", "v/missing.mp4"]})
    assert out.startswith("错误") and "missing.mp4" in out
    assert "排序结果" not in out


# ---- 合并工具 ----

def _fake_merge(monkeypatch):
    calls = []

    def fake_merge(paths, out_path, on_percent=None):
        calls.append([p.name for p in paths])
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(MP4_BYTES)
        return False, None

    return fake_merge, calls


def test_merge_defaults_temp_and_sorts(env, monkeypatch):
    tools, ctx, assets, session_files = env
    for name in ("主题_seg_002.mp4", "主题_seg_001.mp4"):
        p = session_files / "s1" / "videos" / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(MP4_BYTES)
    fake, calls = _fake_merge(monkeypatch)
    monkeypatch.setattr(tools, "merge_local_videos", fake)
    monkeypatch.setattr(tools.ffmpeg, "probe_duration", lambda p: 6.0)
    out = tools.merge_videos.invoke({"sources": [
        "videos/主题_seg_002.mp4", "videos/主题_seg_001.mp4"]})
    assert "已合并视频（临时）" in out
    assert calls and calls[0] == ["主题_seg_001.mp4", "主题_seg_002.mp4"]
    assert "已按编号重排" in out
    assert "无损拼接" in out and "未重编码" in out
    meta = ctx._metadata_list()[0]
    assert meta["videos"][0]["storage"] == "temp"
    assert meta["videos"][0]["path"].startswith("videos/合并-")
    assert ctx._file_ops_list() == []


def test_merge_reports_reencoded_when_streams_differ(env, monkeypatch):
    tools, ctx, assets, session_files = env
    for name in ("混合_seg_001.mp4", "混合_seg_002.mp4"):
        p = session_files / "s1" / "videos" / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(MP4_BYTES)

    def fake_merge(paths, out_path, on_percent=None):
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(MP4_BYTES)
        return True, None

    monkeypatch.setattr(tools, "merge_local_videos", fake_merge)
    monkeypatch.setattr(tools.ffmpeg, "probe_duration", lambda p: 6.0)
    out = tools.merge_videos.invoke({"sources": [
        "videos/混合_seg_001.mp4", "videos/混合_seg_002.mp4"]})
    assert "已重编码" in out and "未重编码" not in out


def test_merge_videos_reports_progress(env, monkeypatch):
    """AC-39：合并期间在视频进度注册表登记 merge_videos 与百分比，结束后清空。"""
    tools, ctx, assets, session_files = env
    for name in ("进度_seg_001.mp4", "进度_seg_002.mp4"):
        p = session_files / "s1" / "videos" / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(MP4_BYTES)
    from sources.video import progress
    seen = {}

    def fake_merge(paths, out_path, on_percent=None):
        on_percent(40.0)
        seen.update(progress.snapshot("s1"))
        on_percent(90.0)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(MP4_BYTES)
        return False, None

    monkeypatch.setattr(tools, "merge_local_videos", fake_merge)
    monkeypatch.setattr(tools.ffmpeg, "probe_duration", lambda p: 6.0)
    out = tools.merge_videos.invoke({"sources": [
        "videos/进度_seg_001.mp4", "videos/进度_seg_002.mp4"]})
    assert "已合并视频" in out
    assert seen["tool"] == "merge_videos" and seen["stage"] == "encoding"
    assert 39.0 <= seen["percent"] <= 40.0
    assert progress.snapshot("s1") == {"active": False}


def test_clip_video_reports_progress(env, monkeypatch):
    """AC-40：视频截取是重编码长任务，截取期间上报百分比，结束后清空。"""
    tools, ctx, assets, session_files = env
    p = session_files / "s1" / "videos" / "截取进度.mp4"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(MP4_BYTES)
    from sources.video import progress
    seen = {}

    def fake_clip(src, out_path, start_second, duration, on_percent=None):
        on_percent(30.0)
        seen.update(progress.snapshot("s1"))
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(MP4_BYTES)
        return out_path, None

    monkeypatch.setattr(tools, "clip_local_video", fake_clip)
    monkeypatch.setattr(tools.ffmpeg, "probe_duration", lambda p: 2.0)
    out = tools.clip_video.invoke({
        "source": "videos/截取进度.mp4", "start_second": 0, "duration": 2})
    assert "已截取视频片段" in out
    assert seen["tool"] == "clip_video" and seen["stage"] == "encoding"
    assert 29.0 <= seen["percent"] <= 30.0
    assert progress.snapshot("s1") == {"active": False}


def test_merge_asset_path_flags_file_ops(env, monkeypatch):
    tools, ctx, assets, _ = env
    for name in ("舞剑_seg_001.mp4", "舞剑_seg_002.mp4"):
        p = assets / "videos" / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(MP4_BYTES)
    fake, calls = _fake_merge(monkeypatch)
    monkeypatch.setattr(tools, "merge_local_videos", fake)
    monkeypatch.setattr(tools.ffmpeg, "probe_duration", lambda p: 6.0)
    out = tools.merge_videos.invoke({
        "sources": ["videos/舞剑_seg_002.mp4", "videos/舞剑_seg_001.mp4"],
        "path": "videos/合并结果/"})
    assert "已保存到资产" in out
    meta = ctx._metadata_list()[0]
    assert meta["videos"][0]["storage"] == "asset"
    ops = ctx._file_ops_list()
    assert ops and ops[0]["tool"] == "merge_videos"


def test_merge_rejects_single_or_non_video(env):
    tools, _, assets, _ = env
    p = assets / "a.wav"
    p.write_bytes(b"x")
    out = tools.merge_videos.invoke({"sources": ["a.wav"]})
    assert out.startswith("错误") and "至少提供 2 个" in out


# ---- 首尾帧提取 ----

def test_extract_frames_temp_metadata(env, monkeypatch):
    tools, ctx, assets, session_files = env
    video = assets / "videos" / "主题_seg_001.mp4"
    video.parent.mkdir(parents=True)
    video.write_bytes(MP4_BYTES)

    def fake_frame(src, out_png, which="first", at_seconds=None, frame_index=None):
        out_png.parent.mkdir(parents=True, exist_ok=True)
        out_png.write_bytes(build_png_bytes(8, 8))
        return out_png

    monkeypatch.setattr(tools.ffmpeg, "extract_frame", fake_frame)
    monkeypatch.setattr(tools.ffmpeg, "probe_video_info",
                        lambda p: {"duration": 10.0, "width": 1920, "height": 1080,
                                   "fps": 30.0, "bitrate_kbps": 2000,
                                   "total_frames_estimated": 300})
    out = tools.extract_video_frames.invoke({"source": "videos/主题_seg_001.mp4"})
    assert out.startswith("已提取视频帧")
    assert "视频时长 10.0 秒" in out
    frames = session_files / "s1" / "images" / "frames"
    assert (frames / "主题_seg_001_first.png").is_file()
    assert (frames / "主题_seg_001_last.png").is_file()
    meta = ctx._metadata_list()[0]
    assert {i["storage"] for i in meta["images"]} == {"temp"}


def test_extract_frames_asset_flags(env, monkeypatch):
    tools, ctx, assets, _ = env
    video = assets / "videos" / "主题_seg_001.mp4"
    video.parent.mkdir(parents=True)
    video.write_bytes(MP4_BYTES)

    def fake_frame(src, out_png, which="first", at_seconds=None, frame_index=None):
        out_png.parent.mkdir(parents=True, exist_ok=True)
        out_png.write_bytes(build_png_bytes(8, 8))
        return out_png

    monkeypatch.setattr(tools.ffmpeg, "extract_frame", fake_frame)
    monkeypatch.setattr(tools.ffmpeg, "probe_video_info",
                        lambda p: {"duration": 10.0, "width": 1920, "height": 1080,
                                   "fps": 30.0, "bitrate_kbps": 2000,
                                   "total_frames_estimated": 300})
    out = tools.extract_video_frames.invoke({
        "source": "videos/主题_seg_001.mp4", "which": "first", "path": "frames/"})
    assert "已保存" not in out  # 落盘提示不出现，但输出在资产
    meta = ctx._metadata_list()[0]
    assert meta["images"][0]["storage"] == "asset"
    # 传目录时按规则自动命名（含时间戳），以工具返回的相对路径为准
    assert (assets / meta["images"][0]["path"]).is_file()


# ---- at:/frame: 抽帧与越界 ----

def _patch_frame_and_info(monkeypatch, tools, info=None):
    info = info or {"duration": 10.0, "width": 1920, "height": 1080,
                    "fps": 30.0, "bitrate_kbps": 2000, "total_frames_estimated": 300}
    calls = []

    def fake_frame(src, out_png, which="first", at_seconds=None, frame_index=None):
        calls.append({"at_seconds": at_seconds, "frame_index": frame_index, "which": which})
        out_png.parent.mkdir(parents=True, exist_ok=True)
        out_png.write_bytes(build_png_bytes(8, 8))
        return out_png

    monkeypatch.setattr(tools.ffmpeg, "extract_frame", fake_frame)
    monkeypatch.setattr(tools.ffmpeg, "probe_video_info", lambda p: dict(info))
    return calls


def test_extract_at_seconds_passes_param_and_naming(env, monkeypatch):
    tools, ctx, assets, session_files = env
    video = assets / "videos" / "clip.mp4"
    video.parent.mkdir(parents=True)
    video.write_bytes(MP4_BYTES)
    calls = _patch_frame_and_info(monkeypatch, tools)
    out = tools.extract_video_frames.invoke({
        "source": "videos/clip.mp4", "which": "at:2.5"})
    assert out.startswith("已提取视频帧")
    assert "2.5 秒处帧" in out
    assert calls and calls[0]["at_seconds"] == 2.5 and calls[0]["frame_index"] is None
    assert (session_files / "s1" / "images" / "frames" / "clip_at_2.5s.png").is_file()


def test_extract_frame_index_passes_param(env, monkeypatch):
    tools, ctx, assets, session_files = env
    video = assets / "videos" / "clip.mp4"
    video.parent.mkdir(parents=True)
    video.write_bytes(MP4_BYTES)
    calls = _patch_frame_and_info(monkeypatch, tools)
    out = tools.extract_video_frames.invoke({
        "source": "videos/clip.mp4", "which": "frame:10"})
    assert "第 10 帧" in out
    assert calls and calls[0]["frame_index"] == 10 and calls[0]["at_seconds"] is None
    assert (session_files / "s1" / "images" / "frames" / "clip_frame_10.png").is_file()


def test_extract_at_out_of_range(env, monkeypatch):
    tools, _, assets, _ = env
    video = assets / "videos" / "clip.mp4"
    video.parent.mkdir(parents=True)
    video.write_bytes(MP4_BYTES)
    calls = _patch_frame_and_info(monkeypatch, tools)
    out = tools.extract_video_frames.invoke({
        "source": "videos/clip.mp4", "which": "at:30"})
    assert out.startswith("错误") and "视频时长仅 10.0 秒" in out
    assert calls == []  # 越界不调用 extract_frame


def test_extract_frame_out_of_range(env, monkeypatch):
    tools, _, assets, _ = env
    video = assets / "videos" / "clip.mp4"
    video.parent.mkdir(parents=True)
    video.write_bytes(MP4_BYTES)
    calls = _patch_frame_and_info(monkeypatch, tools)
    out = tools.extract_video_frames.invoke({
        "source": "videos/clip.mp4", "which": "frame:999"})
    assert out.startswith("错误") and "约 300 帧" in out
    assert calls == []


def test_extract_invalid_which(env, monkeypatch):
    tools, _, assets, _ = env
    video = assets / "videos" / "clip.mp4"
    video.parent.mkdir(parents=True)
    video.write_bytes(MP4_BYTES)
    calls = _patch_frame_and_info(monkeypatch, tools)
    for bad in ("middle", "at:abc", "frame:x", "at:-1", "frame:-2"):
        out = tools.extract_video_frames.invoke({
            "source": "videos/clip.mp4", "which": bad})
        assert out.startswith("错误"), bad
    assert calls == []


# ---- get_video_info ----

def test_get_video_info_returns_fields(env, monkeypatch):
    tools, _, assets, _ = env
    video = assets / "videos" / "clip.mp4"
    video.parent.mkdir(parents=True)
    video.write_bytes(MP4_BYTES)
    monkeypatch.setattr(tools.ffmpeg, "probe_video_info",
                        lambda p: {"duration": 12.34, "width": 1920, "height": 1080,
                                   "fps": 29.97, "bitrate_kbps": 4500,
                                   "total_frames_estimated": 370})
    out = tools.get_video_info.invoke({"source": "videos/clip.mp4"})
    assert out.startswith("视频信息")
    assert "时长：12.34 秒" in out
    assert "分辨率：1920x1080" in out
    assert "帧率：29.97 fps" in out
    assert "码率：4500 kbps" in out
    assert "估算总帧数：370" in out


def test_get_video_info_rejects_non_video(env):
    tools, _, assets, _ = env
    f = assets / "a.txt"
    f.write_text("x", encoding="utf-8")
    out = tools.get_video_info.invoke({"source": "a.txt"})
    assert out.startswith("错误")


# ---- get_audio_info ----

def test_probe_audio_info_parses_stream_line(monkeypatch):
    """音频元信息复用 ffmpeg -i 的 stderr 解析，不依赖 ffprobe。"""
    from sources.mediaops import ffmpeg

    out = ("  Duration: 00:01:02.50, start: 0.000000, bitrate: 320 kb/s\n"
           "  Stream #0:0: Audio: mp3, 44100 Hz, stereo, fltp, 320 kb/s\n")
    monkeypatch.setattr(ffmpeg, "_run", lambda args, timeout=60: (1, out))
    info = ffmpeg.probe_audio_info("x.mp3")
    assert info["duration"] == 62.5
    assert info["codec"] == "mp3"
    assert info["sample_rate"] == 44100
    assert info["channel_layout"] == "stereo"
    assert info["channels"] == 2
    assert info["bitrate_kbps"] == 320


def test_get_audio_info_returns_fields(env, monkeypatch):
    tools, _, assets, _ = env
    audio = assets / "music" / "theme.mp3"
    audio.parent.mkdir(parents=True)
    audio.write_bytes(b"ID3" + b"\x00" * 2048)
    monkeypatch.setattr(tools.ffmpeg, "probe_audio_info",
                        lambda p: {"duration": 62.5, "codec": "mp3",
                                   "sample_rate": 44100, "channel_layout": "stereo",
                                   "channels": 2, "bitrate_kbps": 320})
    out = tools.get_audio_info.invoke({"source": "music/theme.mp3"})
    assert out.startswith("音频信息")
    assert "时长：62.5 秒" in out
    assert "编码：mp3" in out
    assert "采样率：44100 Hz" in out
    assert "声道：stereo（2 声道）" in out
    assert "码率：320 kbps" in out
    assert "文件大小：" in out


def test_get_audio_info_rejects_non_audio(env):
    tools, _, assets, _ = env
    f = assets / "a.txt"
    f.write_text("x", encoding="utf-8")
    out = tools.get_audio_info.invoke({"source": "a.txt"})
    assert out.startswith("错误")


def test_get_audio_info_resolves_uploaded_attachment_by_name(env, monkeypatch):
    """聊天上传的音频只显示原名，实际落盘为 <stem>.<hash8><ext>，按显示名也能查到。"""
    tools, _, _, session_files = env
    audio = session_files / "s1" / "03_芝华华_Chi_Hua_Hua.1a2b3c4d.mp3"
    audio.parent.mkdir(parents=True)
    audio.write_bytes(b"ID3")
    monkeypatch.setattr(tools.ffmpeg, "probe_audio_info",
                        lambda p: {"duration": 120.0, "codec": "mp3",
                                   "sample_rate": 44100, "channel_layout": "stereo",
                                   "channels": 2, "bitrate_kbps": 320})
    out = tools.get_audio_info.invoke({"source": "03 芝华华 Chi Hua Hua.mp3"})
    assert out.startswith("音频信息")
    assert "时长：120.0 秒" in out


def test_get_video_info_resolves_temp_subdir_by_basename(env, monkeypatch):
    """会话临时视频在 videos/ 子目录，LLM 只传文件名时也要能解析。"""
    tools, _, _, session_files = env
    video = session_files / "s1" / "videos" / "合并-20261115-140732.mp4"
    video.parent.mkdir(parents=True)
    video.write_bytes(MP4_BYTES)
    monkeypatch.setattr(tools.ffmpeg, "probe_video_info",
                        lambda p: {"duration": 8.0, "width": 1280, "height": 720,
                                   "fps": 30.0, "bitrate_kbps": 2000,
                                   "total_frames_estimated": 240})
    out = tools.get_video_info.invoke({"source": "合并-20261115-140732.mp4"})
    assert out.startswith("视频信息")
    assert "分辨率：1280x720" in out


def test_media_info_ambiguous_name_asks_for_full_path(env):
    tools, _, _, session_files = env
    for rel in ("videos/同名.mp4", "clips/同名.mp4"):
        p = session_files / "s1" / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(MP4_BYTES)
    out = tools.get_video_info.invoke({"source": "同名.mp4"})
    assert out.startswith("错误") and "匹配到多个文件" in out
    assert "videos/同名.mp4" in out and "clips/同名.mp4" in out


# ---- clip_audio / clip_video ----

def _patch_clip(monkeypatch, tools):
    """替身：分别记录音频/视频截取的入参，避免依赖真实 ffmpeg。"""
    from pathlib import Path

    calls = {"audio": [], "video": []}

    def _make(kind, payload):
        def fake(src, out_path, start_second, duration, on_percent=None):
            calls[kind].append((Path(src).name, float(start_second), float(duration)))
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_bytes(payload)
            return out_path, None
        return fake

    monkeypatch.setattr(tools, "clip_local_media", _make("audio", b"RIFF" + b"\x00" * 20))
    monkeypatch.setattr(tools, "clip_local_video", _make("video", MP4_BYTES))
    monkeypatch.setattr(tools.ffmpeg, "probe_duration", lambda p: 2.0)
    return calls


def test_clip_audio_temp_passes_params_and_metadata(env, monkeypatch):
    tools, ctx, assets, session_files = env
    audio = assets / "audio" / "bgm.mp3"
    audio.parent.mkdir(parents=True)
    audio.write_bytes(b"ID3" + b"\x00" * 16)
    calls = _patch_clip(monkeypatch, tools)
    out = tools.clip_audio.invoke({
        "source": "audio/bgm.mp3", "start_second": 3.2, "duration": 5.0})
    assert "已截取音频片段（临时）" in out
    assert calls["audio"] == [("bgm.mp3", 3.2, 5.0)]
    assert calls["video"] == []
    clip_file = next((session_files / "s1" / "clips").glob("bgm_*.mp3"))
    assert clip_file.is_file()
    meta = ctx._metadata_list()[0]
    assert meta["tool"] == "clip_audio"
    assert meta["clip"]["storage"] == "temp"
    assert meta["clip"]["start_second"] == 3.2
    assert "videos" not in meta
    # 音频截取结果下发音频卡片，聊天窗口才能直接播放
    auds = meta["audios"]
    assert len(auds) == 1
    assert auds[0]["storage"] == "temp"
    assert auds[0]["path"].endswith(".mp3")
    assert auds[0]["duration"] == 2.0
    assert ctx._file_ops_list() == []


def test_clip_audio_asset_path_flags_file_ops(env, monkeypatch):
    tools, ctx, assets, _ = env
    audio = assets / "audio" / "bgm.mp3"
    audio.parent.mkdir(parents=True)
    audio.write_bytes(b"ID3" + b"\x00" * 16)
    _patch_clip(monkeypatch, tools)
    out = tools.clip_audio.invoke({
        "source": "audio/bgm.mp3", "start_second": 0, "duration": 4,
        "path": "clips/"})
    assert "已保存到资产" in out
    meta = ctx._metadata_list()[0]
    assert meta["clip"]["storage"] == "asset"
    assert meta["clip"]["path"].startswith("clips/")
    ops = ctx._file_ops_list()
    assert ops and ops[0]["tool"] == "clip_audio"


def test_clip_audio_rejects_video_source(env):
    tools, _, assets, _ = env
    v = assets / "videos" / "clip.mp4"
    v.parent.mkdir(parents=True)
    v.write_bytes(MP4_BYTES)
    out = tools.clip_audio.invoke({
        "source": "videos/clip.mp4", "start_second": 0, "duration": 1})
    assert out.startswith("错误")


def test_clip_video_temp_passes_params_and_note(env, monkeypatch):
    tools, ctx, assets, session_files = env
    video = assets / "videos" / "clip.mp4"
    video.parent.mkdir(parents=True)
    video.write_bytes(MP4_BYTES)
    calls = _patch_clip(monkeypatch, tools)
    out = tools.clip_video.invoke({
        "source": "videos/clip.mp4", "start_second": 1.5, "duration": 2.0})
    assert "已截取视频片段（临时）" in out
    assert "精度：起始按帧对齐" in out and "音频轨已保留" in out
    assert calls["video"] == [("clip.mp4", 1.5, 2.0)]
    assert calls["audio"] == []
    clip_file = next((session_files / "s1" / "clips").glob("clip_*.mp4"))
    assert clip_file.is_file()
    meta = ctx._metadata_list()[0]
    assert meta["tool"] == "clip_video"
    assert meta["clip"]["storage"] == "temp"
    # 视频截取结果下发视频卡片，聊天窗口才能直接播放
    vids = meta["videos"]
    assert len(vids) == 1
    assert vids[0]["storage"] == "temp"
    assert vids[0]["path"].endswith(".mp4")
    assert vids[0]["duration"] == 2.0


def test_clip_metadata_forwarded_to_frontend():
    """clip_video / clip_audio 必须在 _MEDIA_TOOL_NAMES 中，metadata 才会随 tool_result 下发。"""
    from sources.agents import react_agent
    assert "clip_video" in react_agent._MEDIA_TOOL_NAMES
    assert "clip_audio" in react_agent._MEDIA_TOOL_NAMES


def test_clip_video_asset_path_flags_file_ops(env, monkeypatch):
    tools, ctx, assets, _ = env
    video = assets / "videos" / "clip.mp4"
    video.parent.mkdir(parents=True)
    video.write_bytes(MP4_BYTES)
    _patch_clip(monkeypatch, tools)
    out = tools.clip_video.invoke({
        "source": "videos/clip.mp4", "start_second": 0.5, "duration": 1.5,
        "path": "clips/裁切/"})
    assert "已保存到资产" in out
    meta = ctx._metadata_list()[0]
    assert meta["clip"]["path"].endswith(".mp4")
    ops = ctx._file_ops_list()
    assert ops and ops[0]["tool"] == "clip_video"


def test_clip_video_rejects_audio_source(env):
    tools, _, assets, _ = env
    a = assets / "audio" / "bgm.mp3"
    a.parent.mkdir(parents=True)
    a.write_bytes(b"ID3" + b"\x00" * 16)
    out = tools.clip_video.invoke({
        "source": "audio/bgm.mp3", "start_second": 0, "duration": 1})
    assert out.startswith("错误")


def test_clip_invalid_time_args(env, monkeypatch):
    tools, _, assets, _ = env
    v = assets / "videos" / "clip.mp4"
    v.parent.mkdir(parents=True)
    v.write_bytes(MP4_BYTES)
    calls = _patch_clip(monkeypatch, tools)
    for start, dur in ((-1, 1), (0, 0), (0, -2)):
        out = tools.clip_video.invoke({
            "source": "videos/clip.mp4", "start_second": start, "duration": dur})
        assert out.startswith("错误"), (start, dur)
    assert calls["video"] == []


# ---- extract_video_audio（从视频提取音频）----

def _patch_extract(monkeypatch, tools, payload=b"ID3" + b"\x00" * 20):
    """替身：记录视频音频提取的入参，避免依赖真实 ffmpeg。"""
    from pathlib import Path

    calls = []

    def fake(src, out_path, start_second, duration, on_percent=None):
        calls.append((Path(src).name, float(start_second), float(duration)))
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(payload)
        return out_path, None

    monkeypatch.setattr(tools, "extract_local_video_audio", fake)
    monkeypatch.setattr(tools.ffmpeg, "probe_duration", lambda p: 2.5)
    monkeypatch.setattr(tools.ffmpeg, "probe_video_info", lambda p: {
        "duration": 10.0, "video_streams": 1, "audio_streams": 1})
    monkeypatch.setattr(tools.ffmpeg, "probe_audio_info", lambda p: {
        "duration": 2.5, "audio_streams": 1})
    return calls


def test_extract_video_audio_temp_defaults_mp3(env, monkeypatch):
    tools, ctx, assets, session_files = env
    video = assets / "videos" / "clip.mp4"
    video.parent.mkdir(parents=True)
    video.write_bytes(MP4_BYTES)
    calls = _patch_extract(monkeypatch, tools)
    out = tools.extract_video_audio.invoke({
        "source": "videos/clip.mp4", "start_second": 2.5, "duration": 3})
    assert "已提取音频片段（会话临时）" in out
    assert "已丢弃视频轨" in out
    assert calls == [("clip.mp4", 2.5, 3.0)]
    clip_file = next((session_files / "s1" / "clips").glob("clip_*.mp3"))
    assert clip_file.is_file()
    meta = ctx._metadata_list()[0]
    assert meta["tool"] == "extract_video_audio"
    assert meta["clip"]["storage"] == "temp"
    assert meta["clip"]["start_second"] == 2.5
    assert "videos" not in meta
    auds = meta["audios"]
    assert len(auds) == 1 and auds[0]["path"].endswith(".mp3")
    assert auds[0]["storage"] == "temp" and auds[0]["duration"] == 2.5
    assert ctx._file_ops_list() == []


def test_extract_video_audio_asset_wav_keeps_suffix(env, monkeypatch):
    tools, ctx, assets, _ = env
    video = assets / "videos" / "clip.mp4"
    video.parent.mkdir(parents=True)
    video.write_bytes(MP4_BYTES)
    _patch_extract(monkeypatch, tools, b"RIFF" + b"\x00" * 20)
    out = tools.extract_video_audio.invoke({
        "source": "videos/clip.mp4", "start_second": 1, "duration": 2,
        "path": "audio/提取.wav"})
    assert "已保存到资产" in out
    assert (assets / "audio" / "提取.wav").is_file()
    meta = ctx._metadata_list()[0]
    assert meta["clip"]["storage"] == "asset"
    assert meta["clip"]["path"] == "audio/提取.wav"
    ops = ctx._file_ops_list()
    assert ops and ops[0]["tool"] == "extract_video_audio"


def test_extract_video_audio_non_audio_suffix_falls_back_to_mp3(env, monkeypatch):
    tools, ctx, assets, _ = env
    video = assets / "videos" / "clip.mp4"
    video.parent.mkdir(parents=True)
    video.write_bytes(MP4_BYTES)
    _patch_extract(monkeypatch, tools)
    out = tools.extract_video_audio.invoke({
        "source": "videos/clip.mp4", "start_second": 0, "duration": 1,
        "path": "audio/提取.mp4"})
    assert "已保存到资产" in out
    assert (assets / "audio" / "提取.mp3").is_file()
    assert ctx._metadata_list()[0]["clip"]["path"] == "audio/提取.mp3"


def test_extract_video_audio_rejects_audio_source(env):
    tools, _, assets, _ = env
    a = assets / "audio" / "bgm.mp3"
    a.parent.mkdir(parents=True)
    a.write_bytes(b"ID3" + b"\x00" * 16)
    out = tools.extract_video_audio.invoke({
        "source": "audio/bgm.mp3", "start_second": 0, "duration": 1})
    assert out.startswith("错误")


def test_extract_video_audio_invalid_time_args(env, monkeypatch):
    tools, _, assets, _ = env
    v = assets / "videos" / "clip.mp4"
    v.parent.mkdir(parents=True)
    v.write_bytes(MP4_BYTES)
    calls = _patch_extract(monkeypatch, tools)
    # (0, 0) 现在是合法的整轨提取，不再属于非法参数。
    for start, dur in ((-1, 1), (0, -2), (0, float("nan")), (0, float("inf"))):
        out = tools.extract_video_audio.invoke({
            "source": "videos/clip.mp4", "start_second": start, "duration": dur})
        assert out.startswith("错误"), (start, dur)
    assert calls == []


def test_extract_video_audio_metadata_forwarded():
    """extract_video_audio 必须在 _MEDIA_TOOL_NAMES 中，音频卡片才会下发前端。"""
    from sources.agents import react_agent
    assert "extract_video_audio" in react_agent._MEDIA_TOOL_NAMES


# ---- ffmpeg.extract_audio 参数与降级 ----

def test_extract_audio_mp3_transcodes(monkeypatch, tmp_path):
    from sources.mediaops import ffmpeg

    src = tmp_path / "v.mp4"
    src.write_bytes(MP4_BYTES)
    out = tmp_path / "a.mp3"
    calls = []

    def fake_run(args, timeout=600):
        calls.append(list(args))
        out.write_bytes(b"ID3" + b"\x00" * 8)
        return 0, ""

    monkeypatch.setattr(ffmpeg, "_run", fake_run)
    assert ffmpeg.extract_audio(src, out, 1.5, 2.0) == out
    joined = " ".join(calls[0])
    assert "-map 0:a:0" in joined and "-vn" in joined
    assert "1.500" in joined and "2.000" in joined
    assert "libmp3lame" in joined


def test_extract_audio_m4a_copy_then_aac_fallback(monkeypatch, tmp_path):
    from sources.mediaops import ffmpeg

    src = tmp_path / "v.mp4"
    src.write_bytes(MP4_BYTES)
    out = tmp_path / "a.m4a"
    calls = []

    def fake_run(args, timeout=600):
        calls.append(list(args))
        if len(calls) == 1:
            return 1, "Could not write header for output file"
        out.write_bytes(b"\x00" * 8)
        return 0, ""

    monkeypatch.setattr(ffmpeg, "_run", fake_run)
    assert ffmpeg.extract_audio(src, out, 0, 2.0) == out
    first, second = calls
    assert first[first.index("-c:a") + 1] == "copy"
    assert second[second.index("-c:a") + 1] == "aac"


def test_extract_audio_aac_always_transcodes(monkeypatch, tmp_path):
    """ADTS 裸流复制后时长会被错误估算，必须走转码而不是 copy。"""
    from sources.mediaops import ffmpeg

    src = tmp_path / "v.mp4"
    src.write_bytes(MP4_BYTES)
    out = tmp_path / "a.aac"
    calls = []

    def fake_run(args, timeout=600):
        calls.append(list(args))
        out.write_bytes(b"\x00" * 8)
        return 0, ""

    monkeypatch.setattr(ffmpeg, "_run", fake_run)
    assert ffmpeg.extract_audio(src, out, 0, 2.0) == out
    assert len(calls) == 1
    assert calls[0][calls[0].index("-c:a") + 1] == "aac"


def test_extract_audio_without_audio_track(monkeypatch, tmp_path):
    from sources.mediaops import ffmpeg

    src = tmp_path / "v.mp4"
    src.write_bytes(MP4_BYTES)
    monkeypatch.setattr(
        ffmpeg, "_run",
        lambda args, timeout=600: (1, "Stream map '0:a:0' matches no streams."))
    with pytest.raises(ffmpeg.FFmpegError) as ei:
        ffmpeg.extract_audio(src, tmp_path / "a.mp3", 0, 1.0)
    assert "没有音频轨" in str(ei.value)


# ---- 配置归一 ----

def test_config_coerce_audio_split_and_oss():
    from sources.core import app_config

    out = app_config._coerce(dict(app_config.DEFAULTS,
                                  audio_split_seconds=7,
                                  oss_endpoint="https://oss-cn-beijing.aliyuncs.com/"))
    assert out["audio_split_seconds"] == 0        # 非法档位归一为跟随模型
    assert out["oss_endpoint"] == "oss-cn-beijing.aliyuncs.com"
    out = app_config._coerce(dict(app_config.DEFAULTS, audio_split_seconds=10))
    assert out["audio_split_seconds"] == 10
    # Bucket/Endpoint 留空回退默认值（北京节点 + cat-workshop-media），
    # 是否启用 OSS 由 AK/SK 是否配置决定
    out = app_config._coerce(dict(app_config.DEFAULTS,
                                  oss_bucket="", oss_endpoint="",
                                  oss_access_key_id="", oss_access_key_secret=""))
    assert out["oss_bucket"] == "cat-workshop-media"
    assert out["oss_endpoint"] == "oss-cn-beijing.aliyuncs.com"
    assert app_config.DEFAULTS["oss_bucket"] == "cat-workshop-media"
    assert app_config.DEFAULTS["oss_endpoint"] == "oss-cn-beijing.aliyuncs.com"


def test_profile_audio_max_seconds():
    from sources.video import capabilities

    assert capabilities.profile_for("wan3.0-video").audio_max_seconds == 15
    assert capabilities.profile_for("wan2.7-video").audio_max_seconds == 0
    assert capabilities.profile_for("brand-new-model").audio_max_seconds == 0
