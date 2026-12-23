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
"""generate_video 本地音频参考测试。

覆盖《参考音频分段成片与 OSS 媒体托管》AC-3c、AC-20~AC-24：
- 本地音频时长/大小校验，超限提示先 split_audio；
- 未配置 OSS 时明确报错；
- 提交前上传、任务成功/失败后立即删除 OSS 对象；
- 公网 URL 行为不变（不触发上传/删除）；
- name 参数覆盖产物主名（临时与资产模式均生效）。
"""

import pytest

CONFIG = {"provider": "dashscope", "model": "wan3.0-video",
          "api_key": "sk-test", "timeout": 1800, "audio_split_seconds": 0}
MP4_BYTES = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 64


@pytest.fixture()
def env(tmp_path, monkeypatch):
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
    monkeypatch.setattr(app_core, "get_video_config", lambda: dict(CONFIG))
    yield tools, ctx, assets, session_files
    ctx._set_assets_root(None)
    ctx._set_session_id(None)
    ctx._reset_file_ops_ctx()
    ctx._reset_metadata_ctx()
    ctx._set_reference_images(None)


def _install_gen(monkeypatch, tools, gen_exc=None):
    calls = []
    durations = []

    def fake_gen(prompt, *, model, profile, api_key, duration, resolution, ratio,
                 first_frame=None, last_frame=None, references=None,
                 audio_url="", timeout=1800, submit_timeout=600, on_progress=None,
                 sid=None):
        calls.append(audio_url)
        durations.append(duration)
        if gen_exc is not None:
            raise gen_exc
        return {"task_id": "t1", "video_url": "https://example.com/a.mp4", "elapsed": 5}

    def fake_download(url, root, target, on_chunk=None):
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(MP4_BYTES)
        return target, len(MP4_BYTES), None

    monkeypatch.setattr(tools.client, "generate_video", fake_gen)
    monkeypatch.setattr(tools.video_io, "download_to_target", fake_download)
    return calls, durations


def _seed_audio(session_files, name="slice.wav", seconds=15):
    p = session_files / "s1" / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"RIFF" + b"\x00" * 32)
    return p


def _install_probe(monkeypatch, tools, seconds):
    monkeypatch.setattr(tools.media_ffmpeg, "probe_duration", lambda p: seconds)


def test_local_audio_requires_oss(env, monkeypatch):
    tools, _, _, session_files = env
    _seed_audio(session_files)
    _install_probe(monkeypatch, tools, 10)
    # 显式模拟「未配置 OSS」，避免依赖本机真实配置（否则会真的走上传）
    monkeypatch.setattr(tools.oss_client, "load_oss_config",
                        lambda: {"access_key_id": "", "access_key_secret": "",
                                 "bucket": "", "endpoint": ""})
    out = tools.generate_video.invoke({"prompt": "猫", "audio_url": "slice.wav"})
    assert out.startswith("错误") and "OSS 媒体托管" in out


def test_local_audio_over_limit_asks_split(env, monkeypatch):
    tools, _, _, session_files = env
    _seed_audio(session_files)
    _install_probe(monkeypatch, tools, 16)
    out = tools.generate_video.invoke({"prompt": "猫", "audio_url": "slice.wav"})
    assert out.startswith("错误") and "split_audio" in out


def test_local_audio_upload_and_delete_on_success(env, monkeypatch):
    tools, ctx, _, session_files = env
    _seed_audio(session_files)
    _install_probe(monkeypatch, tools, 10)
    deleted = []
    uploaded = []

    def fake_upload(path, sid="", key_prefix=""):
        uploaded.append(str(path))
        return "https://oss.example.com/audio/a.wav", "audio/a.wav", None

    monkeypatch.setattr(tools.oss_client, "load_oss_config",
                        lambda: {"access_key_id": "ak", "access_key_secret": "sk",
                                 "bucket": "b", "endpoint": "e"})
    monkeypatch.setattr(tools.oss_client, "missing_fields", lambda cfg: [])
    monkeypatch.setattr(tools.oss_client, "upload_local", fake_upload)
    monkeypatch.setattr(tools.oss_client, "delete_object",
                        lambda key: (deleted.append(key) or (True, None)))
    calls, durations = _install_gen(monkeypatch, tools)
    out = tools.generate_video.invoke({"prompt": "猫", "audio_url": "slice.wav"})
    assert not out.startswith("错误")
    assert uploaded and calls == ["https://oss.example.com/audio/a.wav"]
    assert deleted == ["audio/a.wav"]


def test_local_audio_delete_even_if_generation_fails(env, monkeypatch):
    tools, _, _, session_files = env
    _seed_audio(session_files)
    _install_probe(monkeypatch, tools, 10)
    deleted = []
    monkeypatch.setattr(tools.oss_client, "load_oss_config",
                        lambda: {"access_key_id": "ak", "access_key_secret": "sk",
                                 "bucket": "b", "endpoint": "e"})
    monkeypatch.setattr(tools.oss_client, "missing_fields", lambda cfg: [])
    monkeypatch.setattr(tools.oss_client, "upload_local",
                        lambda *a, **k: ("https://oss.example.com/a.wav", "audio/a.wav", None))
    monkeypatch.setattr(tools.oss_client, "delete_object",
                        lambda key: (deleted.append(key) or (True, None)))

    _install_gen(monkeypatch, tools, gen_exc=tools.client.VideoGenError("失败"))
    out = tools.generate_video.invoke({"prompt": "猫", "audio_url": "slice.wav"})
    assert out.startswith("错误")
    assert deleted == ["audio/a.wav"]


def test_public_audio_url_no_upload(env, monkeypatch):
    tools, _, _, _ = env
    upload_calls = []
    monkeypatch.setattr(tools.oss_client, "upload_local",
                        lambda *a, **k: (upload_calls.append(1) or ("", "", "x")))
    calls, durations = _install_gen(monkeypatch, tools)
    out = tools.generate_video.invoke({
        "prompt": "猫", "audio_url": "https://example.com/a.mp3"})
    assert not out.startswith("错误")
    assert calls == ["https://example.com/a.mp3"]
    assert upload_calls == []


def test_local_audio_duration_cannot_exceed_clip_length(env, monkeypatch):
    """18 秒总时长不得塞给 15 秒切片一次生成，必须提示分段后合并。"""
    tools, _, _, session_files = env
    _seed_audio(session_files, seconds=15)
    _install_probe(monkeypatch, tools, 15)
    monkeypatch.setattr(tools.oss_client, "load_oss_config",
                        lambda: {"access_key_id": "ak", "access_key_secret": "sk",
                                 "bucket": "b", "endpoint": "e"})
    monkeypatch.setattr(tools.oss_client, "missing_fields", lambda cfg: [])
    uploads = []
    monkeypatch.setattr(tools.oss_client, "upload_local",
                        lambda *a, **k: (uploads.append(1) or ("", "", "x")))
    calls, durations = _install_gen(monkeypatch, tools)

    out = tools.generate_video.invoke({
        "prompt": "猫", "audio_url": "slice.wav", "duration": 18})

    assert out.startswith("错误") and "merge_videos" in out and "seg_NNN" in out
    assert calls == [] and uploads == []


def test_local_audio_duration_defaults_to_clip_length(env, monkeypatch):
    """未显式传 duration 时按切片实际时长生成，避免默认 5 秒造成成片时长错位。"""
    tools, _, _, session_files = env
    _seed_audio(session_files, seconds=15)
    _install_probe(monkeypatch, tools, 15)
    monkeypatch.setattr(tools.oss_client, "load_oss_config",
                        lambda: {"access_key_id": "ak", "access_key_secret": "sk",
                                 "bucket": "b", "endpoint": "e"})
    monkeypatch.setattr(tools.oss_client, "missing_fields", lambda cfg: [])
    monkeypatch.setattr(tools.oss_client, "upload_local",
                        lambda *a, **k: ("https://oss.example.com/a.wav", "audio/a.wav", None))
    monkeypatch.setattr(tools.oss_client, "delete_object", lambda key: (True, None))
    calls, durations = _install_gen(monkeypatch, tools)

    out = tools.generate_video.invoke({"prompt": "猫", "audio_url": "slice.wav"})

    assert not out.startswith("错误")
    assert durations == [15]


def test_name_param_removed_keeps_auto_name(env, monkeypatch):
    """AC-25（改）：不再提供 name 参数，临时产物沿用自动命名。"""
    tools, ctx, _, session_files = env
    _install_gen(monkeypatch, tools)
    assert "name" not in tools.generate_video.args
    out = tools.generate_video.invoke({"prompt": "猫", "name": "主题_seg_001"})
    assert not out.startswith("错误")
    files = list((session_files / "s1" / "videos").glob("*.mp4"))
    assert files and files[0].name.startswith("猫-")
    assert ctx._metadata_list()[0]["videos"][0]["path"].startswith("videos/猫-")


def test_path_extension_decides_asset_filename(env, monkeypatch):
    """AC-25（改）：资产模式下 path 末段带扩展名即按该文件名落盘。"""
    tools, ctx, assets, _ = env
    _install_gen(monkeypatch, tools)
    out = tools.generate_video.invoke({
        "prompt": "猫", "path": "视频片段/主题_seg_001.mp4"})
    assert not out.startswith("错误")
    assert (assets / "视频片段" / "主题_seg_001.mp4").is_file()
    assert ctx._file_ops_list()[0]["path"] == "视频片段/主题_seg_001.mp4"


def test_silent_strips_audio_after_download(env, monkeypatch):
    """DashScope 接入：silent=true 时落盘后用 ffmpeg 去音轨。"""
    tools, ctx, _, _ = env
    _install_gen(monkeypatch, tools)
    removed = []

    def fake_remove_audio(src, out_path):
        removed.append(src)
        out_path.write_bytes(MP4_BYTES)

    monkeypatch.setattr(tools.media_ffmpeg, "remove_audio", fake_remove_audio)
    out = tools.generate_video.invoke({"prompt": "无声空镜", "silent": True})
    assert not out.startswith("错误")
    assert "静音" in out
    assert removed
    meta = ctx._metadata_list()[0]
    assert meta["videos"][0]["silent"] is True


def test_silent_with_audio_rejected(env):
    """silent=true 不能同时传参考音频：工具层直接拦截，不发起生成。"""
    tools, _, _, _ = env
    out = tools.generate_video.invoke({
        "prompt": "猫", "audio_url": "https://example.com/a.mp3", "silent": True})
    assert "静音模式" in out
