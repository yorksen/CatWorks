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
"""视频音轨编辑工具测试（specs/done/视频音轨编辑工具与MTV音频一致性.md）。

覆盖整轨/到结尾/片段提取、消音、替换、时长分支、路径安全、同名避让、
元数据与失败清理。ffmpeg 均用替身；会话、资产与产物全部隔离到 tmp_path。
"""

from pathlib import Path

import pytest

MP4_BYTES = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 64
AUDIO_BYTES = b"ID3" + b"\x00" * 32


@pytest.fixture()
def env(tmp_path, monkeypatch):
    from sources.agents import agent_context as ctx
    from sources.core import asset_paths
    from sources.mediaops import tools

    assets = tmp_path / "assets"
    session_files = tmp_path / "SessionFiles"
    assets.mkdir()
    session_files.mkdir()
    ctx._set_assets_root(assets)
    ctx._set_session_id("audio-edit-test")
    ctx._set_reference_images(None)
    ctx._reset_file_ops_ctx()
    ctx._reset_metadata_ctx()
    monkeypatch.setattr(asset_paths, "SESSION_FILES_DIR", session_files)
    yield tools, ctx, assets, session_files
    ctx._set_assets_root(None)
    ctx._set_session_id(None)
    ctx._set_reference_images(None)
    ctx._reset_file_ops_ctx()
    ctx._reset_metadata_ctx()


def _video_info(duration=8.5, audio_streams=1):
    return {
        "duration": duration, "width": 320, "height": 240, "fps": 24.0,
        "bitrate_kbps": 1000, "total_frames_estimated": round(duration * 24),
        "video_streams": 1, "audio_streams": audio_streams,
    }


def _seed(path, payload=MP4_BYTES):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload)
    return path


def test_audio_edit_tools_are_registered_as_local_media():
    from sources.agents import react_agent as ra
    from sources.mediaops import tools

    names = {t.name for t in tools.MEDIA_TOOLS}
    expected = {"extract_video_audio", "remove_video_audio", "replace_video_audio"}
    assert expected <= names
    assert expected <= ra._MEDIA_TOOL_NAMES
    assert not ({"remove_video_audio", "replace_video_audio"} & ra._VIDEO_TOOL_NAMES)
    assert ra._WRITE_TOOL_DOMAINS["remove_video_audio"] == "media"
    assert ra._WRITE_TOOL_DOMAINS["replace_video_audio"] == "media"
    assert ra._TOOL_ARTIFACT_DOMAINS["remove_video_audio"] == frozenset({"video"})
    assert ra._TOOL_ARTIFACT_DOMAINS["replace_video_audio"] == frozenset({"video"})
    assert "audio_source" in ra._MEDIA_LOG_FIELDS


@pytest.mark.parametrize("bad_ref", [
    "https://example.com/v.mp4", "oss://bucket/v.mp4", "file:///tmp/v.mp4",
    "/absolute/v.mp4", "C:/absolute/v.mp4", "../v.mp4", "videos\\v.mp4",
])
def test_source_path_safety_rejects_before_ffmpeg(env, monkeypatch, bad_ref):
    tools, ctx, _, _ = env
    monkeypatch.setattr(tools.ffmpeg, "probe_video_info",
                        lambda p: pytest.fail("非法路径不应执行 ffprobe/ffmpeg"))
    out = tools.remove_video_audio.invoke({"source": bad_ref})
    assert out.startswith("错误：")
    assert ctx._metadata_list() == [] and ctx._file_ops_list() == []


def test_ambiguous_attachment_name_requires_full_path(env, monkeypatch):
    tools, _, _, session_files = env
    for rel in ("videos/同名.mp4", "clips/同名.mp4"):
        _seed(session_files / "audio-edit-test" / rel)
    monkeypatch.setattr(tools.ffmpeg, "probe_video_info",
                        lambda p: pytest.fail("重名输入不应继续探测"))
    out = tools.remove_video_audio.invoke({"source": "同名.mp4"})
    assert "匹配到多个文件" in out and "完整相对路径" in out


@pytest.mark.parametrize("start,duration,actual,expected_text", [
    (0, 0, 8.5, "整条音轨"),
    (2, 0, 6.5, "2.0s–音轨结尾"),
    (6, 5, 2.5, "请求时长 5.0s，实际 2.5s"),
])
def test_extract_whole_to_end_and_overrun_use_actual_duration(
        env, monkeypatch, start, duration, actual, expected_text):
    tools, ctx, assets, session_files = env
    src = _seed(assets / "videos" / "mv.mp4")
    original = src.read_bytes()
    calls = []

    def fake_extract(source, out_path, start_second, dur, on_percent=None):
        calls.append((Path(source), Path(out_path), start_second, dur))
        Path(out_path).parent.mkdir(parents=True, exist_ok=True)
        Path(out_path).write_bytes(AUDIO_BYTES)
        return Path(out_path), None

    monkeypatch.setattr(tools, "extract_local_video_audio", fake_extract)
    monkeypatch.setattr(tools.ffmpeg, "probe_video_info", lambda p: _video_info())
    monkeypatch.setattr(tools.ffmpeg, "probe_audio_info", lambda p: {
        "duration": actual, "audio_streams": 1})
    out = tools.extract_video_audio.invoke({
        "source": "videos/mv.mp4", "start_second": start, "duration": duration})
    assert not out.startswith("错误"), out
    assert expected_text in out and "会话临时" in out
    assert calls[0][0] == src and calls[0][2:] == (float(start), float(duration))
    assert calls[0][1].parent == session_files / "audio-edit-test" / "clips"
    assert "_音轨_" in calls[0][1].name and calls[0][1].suffix == ".mp3"
    meta = ctx._metadata_list()[0]
    assert meta["tool"] == "extract_video_audio"
    assert meta["clip"]["duration"] == actual
    assert meta["clip"]["start_second"] == start
    assert meta["audios"][0]["duration"] == actual
    assert meta["audios"][0]["size_bytes"] == len(AUDIO_BYTES)
    assert meta["audios"][0]["storage"] == "temp"
    assert src.read_bytes() == original and ctx._file_ops_list() == []


def test_extract_rejects_no_audio_and_out_of_range_without_output(env, monkeypatch):
    tools, ctx, assets, session_files = env
    _seed(assets / "videos" / "silent.mp4")
    monkeypatch.setattr(tools.ffmpeg, "probe_video_info",
                        lambda p: _video_info(duration=8.5, audio_streams=0))
    monkeypatch.setattr(tools, "extract_local_video_audio",
                        lambda *args: pytest.fail("无音轨不应调用提取"))
    out = tools.extract_video_audio.invoke({"source": "videos/silent.mp4"})
    assert "没有音频轨" in out

    monkeypatch.setattr(tools.ffmpeg, "probe_video_info", lambda p: _video_info())
    out = tools.extract_video_audio.invoke({
        "source": "videos/silent.mp4", "start_second": 8.5, "duration": 0})
    assert "超出可解码范围" in out and "8.5" in out
    assert not (session_files / "audio-edit-test" / "clips").exists()
    assert ctx._metadata_list() == [] and ctx._file_ops_list() == []


def test_extract_invalid_asset_output_is_cleaned_without_file_ops(env, monkeypatch):
    tools, ctx, assets, _ = env
    _seed(assets / "videos" / "mv.mp4")

    def fake_extract(source, out_path, start_second, duration, on_percent=None):
        Path(out_path).parent.mkdir(parents=True, exist_ok=True)
        Path(out_path).write_bytes(AUDIO_BYTES)
        return Path(out_path), None

    monkeypatch.setattr(tools, "extract_local_video_audio", fake_extract)
    monkeypatch.setattr(tools.ffmpeg, "probe_video_info", lambda p: _video_info())
    monkeypatch.setattr(tools.ffmpeg, "probe_audio_info", lambda p: {
        "duration": 0, "audio_streams": 0})
    out = tools.extract_video_audio.invoke({
        "source": "videos/mv.mp4", "path": "audio/bad.mp3"})
    assert out.startswith("错误：提取结果校验失败")
    assert not (assets / "audio" / "bad.mp3").exists()
    assert ctx._metadata_list() == [] and ctx._file_ops_list() == []


def test_remove_audio_removes_all_tracks_and_preserves_video(env, monkeypatch):
    tools, ctx, assets, session_files = env
    src = _seed(assets / "videos" / "multi.mp4")
    original = src.read_bytes()
    calls = []

    def fake_remove(source, out_path):
        calls.append((Path(source), Path(out_path)))
        Path(out_path).parent.mkdir(parents=True, exist_ok=True)
        Path(out_path).write_bytes(MP4_BYTES + b"silent")
        return Path(out_path)

    def fake_probe(path):
        return _video_info(audio_streams=2 if Path(path) == src else 0)

    monkeypatch.setattr(tools.ffmpeg, "remove_audio", fake_remove)
    monkeypatch.setattr(tools.ffmpeg, "probe_video_info", fake_probe)
    out = tools.remove_video_audio.invoke({"source": "videos/multi.mp4"})
    assert out.startswith("已消除视频音轨（会话临时）")
    assert "实际时长：8.5 秒" in out and "文件大小：" in out
    card = ctx._metadata_list()[0]["videos"][0]
    assert card["source"] == "videos/multi.mp4" and card["prompt"] == "消除音轨"
    assert card["storage"] == "temp" and card["duration"] == 8.5
    assert calls[0][1].parent == session_files / "audio-edit-test" / "clips"
    assert "_无声_" in calls[0][1].name
    assert src.read_bytes() == original and ctx._file_ops_list() == []


def test_remove_audio_noop_on_silent_source(env, monkeypatch):
    tools, ctx, assets, session_files = env
    _seed(assets / "videos" / "silent.mp4")
    monkeypatch.setattr(tools.ffmpeg, "probe_video_info",
                        lambda p: _video_info(audio_streams=0))
    monkeypatch.setattr(tools.ffmpeg, "remove_audio",
                        lambda *args: pytest.fail("无声源不应复制"))
    out = tools.remove_video_audio.invoke({"source": "videos/silent.mp4"})
    assert out == "无操作：源视频没有音轨，无需消除。"
    assert not (session_files / "audio-edit-test" / "clips").exists()
    assert ctx._metadata_list() == [] and ctx._file_ops_list() == []


def test_remove_audio_asset_path_same_as_source_is_renamed(env, monkeypatch):
    tools, ctx, assets, _ = env
    src = _seed(assets / "videos" / "source.mp4")
    original = src.read_bytes()

    def fake_remove(source, out_path):
        Path(out_path).parent.mkdir(parents=True, exist_ok=True)
        Path(out_path).write_bytes(MP4_BYTES + b"new")
        return Path(out_path)

    monkeypatch.setattr(tools.ffmpeg, "remove_audio", fake_remove)
    monkeypatch.setattr(tools.ffmpeg, "probe_video_info",
                        lambda p: _video_info(audio_streams=1 if Path(p) == src else 0))
    out = tools.remove_video_audio.invoke({
        "source": "videos/source.mp4", "path": "videos/source.mp4"})
    assert "已保存到资产" in out
    output = assets / "videos" / "source (1).mp4"
    assert output.is_file() and src.read_bytes() == original
    card = ctx._metadata_list()[0]["videos"][0]
    assert card["path"] == "videos/source (1).mp4" and card["storage"] == "asset"
    assert ctx._file_ops_list() == [{
        "tool": "remove_video_audio", "path": "videos/source (1).mp4"}]


@pytest.mark.parametrize("audio_duration,source_audio_streams,expected", [
    (10.0, 1, "原音频超长，已截到视频时长"),
    (3.0, 0, "原音频较短，末尾已补静音"),
    (8.5, 1, "原音频与视频等长，无需截断或补静音"),
])
def test_replace_audio_duration_branches_and_mixed_storage(
        env, monkeypatch, audio_duration, source_audio_streams, expected):
    tools, ctx, assets, session_files = env
    video = _seed(session_files / "audio-edit-test" / "videos" / "mv_seg_001.mp4")
    audio = _seed(assets / "music" / "seg_001.wav", AUDIO_BYTES)
    video_before, audio_before = video.read_bytes(), audio.read_bytes()
    calls = []

    def fake_replace(source, audio_source, out_path):
        calls.append((Path(source), Path(audio_source), Path(out_path)))
        Path(out_path).parent.mkdir(parents=True, exist_ok=True)
        Path(out_path).write_bytes(MP4_BYTES + b"replaced")
        return Path(out_path)

    monkeypatch.setattr(tools.ffmpeg, "replace_audio", fake_replace)
    monkeypatch.setattr(tools.ffmpeg, "probe_video_info", lambda p: _video_info(
        audio_streams=source_audio_streams if Path(p) == video else 1))
    monkeypatch.setattr(tools.ffmpeg, "probe_audio_info", lambda p: {
        "duration": audio_duration, "audio_streams": 1})
    out = tools.replace_video_audio.invoke({
        "source": "videos/mv_seg_001.mp4", "audio_source": "music/seg_001.wav"})
    assert out.startswith("已替换视频音轨（会话临时）")
    assert expected in out and "源音频：music/seg_001.wav" in out
    assert calls[0][:2] == (video, audio)
    assert calls[0][2].parent == session_files / "audio-edit-test" / "clips"
    assert "_替换音轨_" in calls[0][2].name
    card = ctx._metadata_list()[0]["videos"][0]
    assert card["source"] == "videos/mv_seg_001.mp4"
    assert card["audio_source"] == "music/seg_001.wav"
    assert card["source_duration"] == 8.5
    assert card["audio_duration"] == audio_duration
    assert card["duration"] == 8.5 and card["duration_handling"] == expected
    assert card["prompt"] == "替换音轨" and card["storage"] == "temp"
    assert video.read_bytes() == video_before and audio.read_bytes() == audio_before
    assert ctx._file_ops_list() == []


def test_replace_audio_asset_output_normalizes_suffix_and_avoids_existing(env, monkeypatch):
    tools, ctx, assets, session_files = env
    video = _seed(session_files / "audio-edit-test" / "videos" / "mv.mp4")
    _seed(assets / "music" / "bgm.mp3", AUDIO_BYTES)
    existing = _seed(assets / "edited" / "final.mp4", b"keep-me")

    def fake_replace(source, audio_source, out_path):
        Path(out_path).parent.mkdir(parents=True, exist_ok=True)
        Path(out_path).write_bytes(MP4_BYTES + b"new")
        return Path(out_path)

    monkeypatch.setattr(tools.ffmpeg, "replace_audio", fake_replace)
    monkeypatch.setattr(tools.ffmpeg, "probe_video_info", lambda p: _video_info(
        audio_streams=1))
    monkeypatch.setattr(tools.ffmpeg, "probe_audio_info", lambda p: {
        "duration": 8.5, "audio_streams": 1})
    out = tools.replace_video_audio.invoke({
        "source": "videos/mv.mp4", "audio_source": "music/bgm.mp3",
        "path": "edited/final.m4v"})
    assert "已保存到资产" in out
    assert existing.read_bytes() == b"keep-me"
    output = assets / "edited" / "final (1).mp4"
    assert output.is_file()
    assert ctx._metadata_list()[0]["videos"][0]["path"] == "edited/final (1).mp4"
    assert ctx._file_ops_list()[0]["path"] == "edited/final (1).mp4"


def test_replace_rejects_invalid_audio_before_creating_output(env, monkeypatch):
    tools, ctx, assets, session_files = env
    _seed(session_files / "audio-edit-test" / "videos" / "mv.mp4")
    _seed(assets / "music" / "bad.mp3", b"broken")
    monkeypatch.setattr(tools.ffmpeg, "probe_video_info", lambda p: _video_info())
    monkeypatch.setattr(tools.ffmpeg, "probe_audio_info", lambda p: {
        "duration": 0, "audio_streams": 0})
    monkeypatch.setattr(tools.ffmpeg, "replace_audio",
                        lambda *args: pytest.fail("无效音频不应执行替换"))
    out = tools.replace_video_audio.invoke({
        "source": "videos/mv.mp4", "audio_source": "music/bad.mp3"})
    assert out.startswith("错误：指定文件没有音频流")
    assert not (session_files / "audio-edit-test" / "clips").exists()
    assert ctx._metadata_list() == [] and ctx._file_ops_list() == []


def test_replace_invalid_output_is_cleaned_without_success_metadata(env, monkeypatch):
    tools, ctx, assets, session_files = env
    _seed(session_files / "audio-edit-test" / "videos" / "mv.mp4")
    _seed(assets / "music" / "bgm.mp3", AUDIO_BYTES)

    def fake_replace(source, audio_source, out_path):
        Path(out_path).parent.mkdir(parents=True, exist_ok=True)
        Path(out_path).write_bytes(MP4_BYTES)
        return Path(out_path)

    monkeypatch.setattr(tools.ffmpeg, "replace_audio", fake_replace)
    monkeypatch.setattr(tools.ffmpeg, "probe_video_info", lambda p: _video_info(
        audio_streams=1) if Path(p).suffix == ".mp4" and Path(p).name == "mv.mp4"
        else _video_info(duration=9.0, audio_streams=0))
    monkeypatch.setattr(tools.ffmpeg, "probe_audio_info", lambda p: {
        "duration": 8.5, "audio_streams": 1})
    out = tools.replace_video_audio.invoke({
        "source": "videos/mv.mp4", "audio_source": "music/bgm.mp3",
        "path": "edited/bad.mp4"})
    assert out.startswith("错误：替换结果校验失败")
    assert not (assets / "edited" / "bad.mp4").exists()
    assert ctx._metadata_list() == [] and ctx._file_ops_list() == []


def test_ffmpeg_extract_zero_duration_omits_t(monkeypatch, tmp_path):
    from sources.mediaops import ffmpeg

    src = _seed(tmp_path / "v.mp4")
    out = tmp_path / "a.mp3"
    calls = []

    def fake_run(args, timeout=600):
        calls.append(list(args))
        out.write_bytes(AUDIO_BYTES)
        return 0, ""

    monkeypatch.setattr(ffmpeg, "_run", fake_run)
    assert ffmpeg.extract_audio(src, out, 0, 0) == out
    assert "-t" not in calls[0]
    assert calls[0][calls[0].index("-map") + 1] == "0:a:0"


def test_ffmpeg_remove_audio_uses_stream_copy(monkeypatch, tmp_path):
    from sources.mediaops import ffmpeg

    src = _seed(tmp_path / "v.mp4")
    out = tmp_path / "silent.mp4"
    calls = []

    def fake_run(args, timeout=600):
        calls.append(list(args))
        out.write_bytes(MP4_BYTES)
        return 0, ""

    monkeypatch.setattr(ffmpeg, "_run", fake_run)
    assert ffmpeg.remove_audio(src, out) == out
    joined = " ".join(calls[0])
    assert "-map 0:v:0 -an -c:v copy" in joined
    assert "-movflags +faststart" in joined


def test_ffmpeg_replace_audio_pads_and_limits_to_video_duration(monkeypatch, tmp_path):
    from sources.mediaops import ffmpeg

    src = _seed(tmp_path / "v.mp4")
    audio = _seed(tmp_path / "a.wav", AUDIO_BYTES)
    out = tmp_path / "replaced.mp4"
    calls = []
    monkeypatch.setattr(ffmpeg, "probe_video_info", lambda p: _video_info(duration=6.25))
    monkeypatch.setattr(ffmpeg, "probe_audio_info", lambda p: {
        "duration": 3.0, "audio_streams": 1})

    def fake_run(args, timeout=600):
        calls.append(list(args))
        out.write_bytes(MP4_BYTES)
        return 0, ""

    monkeypatch.setattr(ffmpeg, "_run", fake_run)
    assert ffmpeg.replace_audio(src, audio, out) == out
    args = calls[0]
    joined = " ".join(args)
    assert "-map 0:v:0 -map 1:a:0" in joined
    assert "-c:v copy -af apad -c:a aac -b:a 192k -t 6.250" in joined
    assert "-shortest" not in args and "-movflags +faststart" in joined


@pytest.mark.parametrize("operation", ["remove", "replace"])
def test_ffmpeg_audio_edit_failure_cleans_partial_output(monkeypatch, tmp_path, operation):
    from sources.mediaops import ffmpeg

    src = _seed(tmp_path / "v.mp4")
    audio = _seed(tmp_path / "a.wav", AUDIO_BYTES)
    out = tmp_path / "partial.mp4"
    monkeypatch.setattr(ffmpeg, "probe_video_info", lambda p: _video_info())
    monkeypatch.setattr(ffmpeg, "probe_audio_info", lambda p: {
        "duration": 3.0, "audio_streams": 1})

    def fake_run(args, timeout=600):
        out.write_bytes(b"partial")
        return 1, "muxer failed"

    monkeypatch.setattr(ffmpeg, "_run", fake_run)
    with pytest.raises(ffmpeg.FFmpegError):
        if operation == "remove":
            ffmpeg.remove_audio(src, out)
        else:
            ffmpeg.replace_audio(src, audio, out)
    assert not out.exists()
