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
"""clip_video / clip_audio 约束截取测试（sources/mediaops/tools.py）。

覆盖《视频编辑与视频延长》AC-21~AC-27、AC-29、AC-40：
- max_duration / max_size_mb 为 0 时向后兼容；
- 时长上限截断、大小上限等比缩短重截、两者组合；
- 无法满足大小上限时报错并清理半成品；
- 负参数拒绝；
- metadata.clip 新字段与 extract_video_audio 不受影响；
- 工具说明包含为 wan3.0 备料的示例。

ffmpeg 一律用替身，测试不依赖本机真实音视频文件。
"""

import pytest

CONFIG = {"provider": "dashscope", "model": "wan3.0-video",
          "api_key": "sk-test", "timeout": 1800, "audio_split_seconds": 0}
MB = 1024 * 1024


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


def _seed(session_files, name="videos/src.mp4", payload=b"\x00" * 1024):
    p = session_files / "s1" / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(payload)
    return p


def _fake_clip(monkeypatch, tools, *, bytes_per_second=500000):
    """替身：按请求时长写入对应字节数，用于大小上限循环。"""
    calls = []

    def fake(src, out_path, start_second, duration, on_percent=None):
        calls.append(round(duration, 3))
        out_path.parent.mkdir(parents=True, exist_ok=True)
        size = max(1, int(duration * bytes_per_second))
        with open(out_path, "wb") as f:
            f.truncate(size)
        return out_path, None

    monkeypatch.setattr(tools, "clip_local_video", fake)
    monkeypatch.setattr(tools, "clip_local_media", fake)
    monkeypatch.setattr(tools, "extract_local_video_audio", fake)
    monkeypatch.setattr(tools.ffmpeg, "probe_duration",
                        lambda p: round(p.stat().st_size / bytes_per_second, 3))
    return calls


# ---- 向后兼容 ----

def test_zero_limits_keep_old_behavior(env, monkeypatch):
    """AC-21：两参数为 0 时正文与 metadata 原有字段不变。"""
    tools, ctx, _, session_files = env
    _seed(session_files)
    calls = _fake_clip(monkeypatch, tools)
    out = tools.clip_video.invoke({"source": "videos/src.mp4",
                                   "start_second": 0, "duration": 10})
    assert not out.startswith("错误"), out
    assert "已按时长上限" not in out and "已按大小上限" not in out
    assert calls == [10.0]
    clip = ctx._metadata_list()[0]["clip"]
    assert clip["trimmed_by_duration"] is False
    assert clip["trimmed_by_size"] is False
    assert clip["max_duration"] == 0 and clip["max_size_mb"] == 0
    assert clip["requested_duration"] == 10
    for key in ("path", "storage", "source", "start_second", "duration",
                "size_bytes"):
        assert key in clip


# ---- 时长上限 ----

def test_max_duration_trims(env, monkeypatch):
    """AC-22：duration=30 + max_duration=15 → 实际 15 秒并标注。"""
    tools, ctx, _, session_files = env
    _seed(session_files)
    calls = _fake_clip(monkeypatch, tools)
    out = tools.clip_video.invoke({"source": "videos/src.mp4", "start_second": 0,
                                   "duration": 30, "max_duration": 15})
    assert not out.startswith("错误"), out
    assert calls == [15.0]
    assert "已按时长上限从 30 秒缩到 15 秒" in out
    clip = ctx._metadata_list()[0]["clip"]
    assert clip["trimmed_by_duration"] is True
    assert clip["trimmed_by_size"] is False
    assert clip["requested_duration"] == 30
    assert clip["max_duration"] == 15


# ---- 大小上限 ----

def test_max_size_shrinks_duration(env, monkeypatch):
    """AC-23：超限时等比缩短时长重截，最终文件 ≤ 上限并标注。"""
    tools, ctx, _, session_files = env
    _seed(session_files)
    calls = _fake_clip(monkeypatch, tools)  # 500KB/s
    out = tools.clip_video.invoke({"source": "videos/src.mp4", "start_second": 0,
                                   "duration": 10, "max_size_mb": 2})
    assert not out.startswith("错误"), out
    assert len(calls) == 2 and calls[0] == 10.0 and calls[1] < 5
    assert "已按大小上限缩短" in out and "2 MB" in out
    clip = ctx._metadata_list()[0]["clip"]
    assert clip["trimmed_by_size"] is True
    assert clip["size_bytes"] <= 2 * MB
    assert clip["path"].endswith(".mp4")


def test_max_size_impossible_cleans_up(env, monkeypatch):
    """AC-24：上限极小时报错并删除半成品，文案含三项处置建议。"""
    tools, ctx, _, session_files = env
    _seed(session_files)
    _fake_clip(monkeypatch, tools)
    out = tools.clip_video.invoke({"source": "videos/src.mp4", "start_second": 0,
                                   "duration": 10, "max_size_mb": 0.01})
    assert out.startswith("错误") and "无法在" in out
    for needle in ("max_size_mb", "缩短 duration", "更低码率", "分辨率"):
        assert needle in out
    assert not list((session_files / "s1" / "clips").glob("*"))
    assert ctx._metadata_list() == []


def test_both_limits_apply(env, monkeypatch):
    """AC-25：同时传两个上限时产物同时满足，正文含两条说明。"""
    tools, ctx, _, session_files = env
    _seed(session_files)
    calls = _fake_clip(monkeypatch, tools)
    out = tools.clip_video.invoke({"source": "videos/src.mp4", "start_second": 0,
                                   "duration": 30, "max_duration": 15,
                                   "max_size_mb": 2})
    assert not out.startswith("错误"), out
    assert "已按时长上限" in out and "已按大小上限" in out
    assert len(calls) >= 2 and calls[0] == 15.0
    clip = ctx._metadata_list()[0]["clip"]
    assert clip["trimmed_by_duration"] is True and clip["trimmed_by_size"] is True
    assert clip["size_bytes"] <= 2 * MB


def test_negative_limits_rejected(env, monkeypatch):
    """AC-26：负数参数直接拒绝，不截取、不落文件。"""
    tools, ctx, _, session_files = env
    _seed(session_files)
    _seed(session_files, name="audio/src.mp3")
    calls = _fake_clip(monkeypatch, tools)
    out = tools.clip_video.invoke({"source": "videos/src.mp4", "start_second": 0,
                                   "duration": 5, "max_duration": -1})
    assert out.startswith("错误") and "max_duration" in out
    out = tools.clip_audio.invoke({"source": "audio/src.mp3", "start_second": 0,
                                   "duration": 5, "max_size_mb": -1})
    assert out.startswith("错误") and "max_size_mb" in out
    assert calls == []
    assert ctx._metadata_list() == []


# ---- clip_audio 与 extract_video_audio ----

def test_clip_audio_constraints_align(env, monkeypatch):
    """AC-40：clip_audio 的时长 / 大小上限行为与 clip_video 一致。"""
    tools, ctx, _, session_files = env
    _seed(session_files, name="audio/src.mp3")
    calls = _fake_clip(monkeypatch, tools)
    out = tools.clip_audio.invoke({"source": "audio/src.mp3", "start_second": 0,
                                   "duration": 10, "max_duration": 8,
                                   "max_size_mb": 2})
    assert not out.startswith("错误"), out
    assert calls[0] == 8.0
    assert "已按时长上限" in out and "已按大小上限" in out
    clip = ctx._metadata_list()[0]["clip"]
    assert clip["trimmed_by_duration"] is True and clip["trimmed_by_size"] is True


def test_extract_video_audio_metadata_unchanged(env, monkeypatch):
    """AC-27/AC-40：extract_video_audio 不暴露新参数、metadata 不新增字段。"""
    tools, ctx, _, session_files = env
    _seed(session_files)
    _fake_clip(monkeypatch, tools)
    monkeypatch.setattr(tools.ffmpeg, "probe_video_info", lambda p: {
        "duration": 30.0, "video_streams": 1, "audio_streams": 1})
    monkeypatch.setattr(tools.ffmpeg, "probe_audio_info", lambda p: {
        "duration": 5.0, "audio_streams": 1})
    assert "max_duration" not in tools.extract_video_audio.args
    assert "max_size_mb" not in tools.extract_video_audio.args
    out = tools.extract_video_audio.invoke({"source": "videos/src.mp4",
                                            "start_second": 0, "duration": 5})
    assert not out.startswith("错误"), out
    clip = ctx._metadata_list()[0]["clip"]
    for key in ("requested_duration", "max_duration", "max_size_mb",
                "trimmed_by_duration", "trimmed_by_size"):
        assert key not in clip


# ---- 文案引导 ----

def test_docstrings_mention_wan30_prep_examples():
    """AC-29/AC-40：两个工具的说明都包含为 wan3.0 备料的示例。"""
    from sources.mediaops import tools

    assert "max_duration=15" in tools.clip_video.description
    assert "max_size_mb=100" in tools.clip_video.description
    assert "max_duration=15" in tools.clip_audio.description
    assert "max_size_mb=15" in tools.clip_audio.description
