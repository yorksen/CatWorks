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
"""mediaops.ffmpeg 底层函数的单元测试（mock ffmpeg._run，不依赖真实二进制）。"""

import pytest

from sources.mediaops import ffmpeg


# --------------------------------------------------------------------------- #
# probe_stream_signature
# --------------------------------------------------------------------------- #

PROBE_44100 = (
    "Input #0, mov,mp4,m4a,3gp,3g2,mj2, from 'a.mp4':\n"
    "  Duration: 00:00:05.00, start: 0.000000, bitrate: 1000 kb/s\n"
    "    Stream #0:0[0x1](und): Video: h264 (High) (avc1 / 0x31637661), "
    "yuv420p(tv, bt709/bt709/iec61966-2-1, progressive), 864x480, 866 kb/s, "
    "24 fps, 24 tbr, 12288 tbn (default)\n"
    "    Stream #0:1[0x2](und): Audio: aac (LC) (mp4a / 0x6134706D), "
    "44100 Hz, stereo, fltp, 128 kb/s (default)\n"
)

PROBE_32000 = PROBE_44100.replace("44100 Hz", "32000 Hz")

PROBE_NO_AUDIO = (
    "Input #0, mov,mp4,m4a,3gp,3g2,mj2, from 'silent.mp4':\n"
    "  Duration: 00:00:05.00, start: 0.000000, bitrate: 800 kb/s\n"
    "    Stream #0:0[0x1](und): Video: h264 (High) (avc1 / 0x31637661), "
    "yuv420p(tv, bt709/bt709/iec61966-2-1, progressive), 864x480, 866 kb/s, "
    "24 fps, 24 tbr, 12288 tbn (default)\n"
)

PROBE_NO_VIDEO = (
    "Input #0, mp3, from 'a.mp3':\n"
    "  Duration: 00:01:02.50, start: 0.000000, bitrate: 320 kb/s\n"
    "    Stream #0:0: Audio: mp3, 44100 Hz, stereo, fltp, 320 kb/s\n"
)


def test_probe_stream_signature_parses_video_and_audio(monkeypatch):
    monkeypatch.setattr(ffmpeg, "_run", lambda args, timeout=60: (1, PROBE_44100))
    video_sig, audio_sig = ffmpeg.probe_stream_signature("a.mp4")
    assert video_sig == ("h264", 864, 480, 24.0, "yuv420p", 12288)
    assert audio_sig == ("aac", 44100, 2)


def test_probe_stream_signature_distinguishes_sample_rate(monkeypatch):
    """采样率不同 → 签名不同，是本次修复要检出的核心差异。"""
    monkeypatch.setattr(ffmpeg, "_run", lambda args, timeout=60: (1, PROBE_44100))
    _, a = ffmpeg.probe_stream_signature("a.mp4")
    monkeypatch.setattr(ffmpeg, "_run", lambda args, timeout=60: (1, PROBE_32000))
    _, b = ffmpeg.probe_stream_signature("b.mp4")
    assert a != b
    assert a[1] == 44100 and b[1] == 32000


def test_probe_stream_signature_no_audio_track(monkeypatch):
    monkeypatch.setattr(ffmpeg, "_run", lambda args, timeout=60: (1, PROBE_NO_AUDIO))
    video_sig, audio_sig = ffmpeg.probe_stream_signature("silent.mp4")
    assert video_sig == ("h264", 864, 480, 24.0, "yuv420p", 12288)
    assert audio_sig is None


def test_probe_stream_signature_raises_without_video(monkeypatch):
    monkeypatch.setattr(ffmpeg, "_run", lambda args, timeout=60: (1, PROBE_NO_VIDEO))
    with pytest.raises(ffmpeg.FFmpegError):
        ffmpeg.probe_stream_signature("a.mp3")


# --------------------------------------------------------------------------- #
# merge_videos：流签名预检决定走 copy 还是重编码
# --------------------------------------------------------------------------- #

def _make_fake_run(monkeypatch, probes, copy_status=0, reencode_status=0):
    """构造 ffmpeg 执行替身：按路径返回探测文本，并模拟 copy / 重编码。

    probes: dict {路径: 探测输出文本}
    copy_status: -c copy 尝试的退出码（0 成功且写文件，非 0 失败）
    reencode_status: 重编码的退出码
    返回 calls 列表，记录每次调用的参数，便于断言。

    merge_videos 走 _run_with_progress（带进度回调），探测仍走 _run，两者共用替身。
    """
    calls = []

    def fake_run(args, total_frames=0, on_percent=None, timeout=0):
        calls.append(list(args))
        if len(args) == 2 and args[0] == "-i":
            # 探测调用
            return 1, probes.get(args[1], "")
        out_path = args[-1]
        if "-c" in args and "copy" in args:
            if copy_status == 0:
                with open(out_path, "wb") as f:
                    f.write(b"copied")
            return copy_status, "copy ok" if copy_status == 0 else "copy failed"
        # 重编码
        if reencode_status == 0:
            with open(out_path, "wb") as f:
                f.write(b"reencoded")
        return reencode_status, "reencode ok" if reencode_status == 0 else "reencode failed"

    monkeypatch.setattr(ffmpeg, "_run_with_progress", fake_run)
    monkeypatch.setattr(ffmpeg, "_run", lambda args, timeout=120: fake_run(args))
    return calls


def test_merge_videos_identical_signatures_uses_copy(tmp_path, monkeypatch):
    """流参数完全一致 → 走 -c copy，返回 False（未重编码）。"""
    a, b = tmp_path / "a.mp4", tmp_path / "b.mp4"
    out = tmp_path / "out.mp4"
    calls = _make_fake_run(monkeypatch, {str(a): PROBE_44100, str(b): PROBE_44100})

    reencoded = ffmpeg.merge_videos([a, b], out)

    assert reencoded is False
    copy_calls = [c for c in calls if "-c" in c and "copy" in c]
    reenc_calls = [c for c in calls if "libx264" in c]
    assert len(copy_calls) == 1
    assert reenc_calls == []
    assert out.is_file()


def test_merge_videos_sample_rate_mismatch_skips_copy(tmp_path, monkeypatch):
    """采样率不一致 → 跳过 -c copy，直接重编码，返回 True。

    这是本次修复的核心回归用例：44100Hz 与 32000Hz 混拼时，旧实现会用
    -c copy 静默产出在拼接处解码失败的损坏文件；修复后必须走重编码。
    """
    a, b = tmp_path / "a.mp4", tmp_path / "b.mp4"
    out = tmp_path / "out.mp4"
    calls = _make_fake_run(monkeypatch, {str(a): PROBE_44100, str(b): PROBE_32000})

    reencoded = ffmpeg.merge_videos([a, b], out)

    assert reencoded is True
    copy_calls = [c for c in calls if "-c" in c and "copy" in c]
    reenc_calls = [c for c in calls if "libx264" in c]
    assert copy_calls == [], "采样率不一致时不应尝试 -c copy"
    assert len(reenc_calls) == 1
    # 重编码必须强制统一音频参数，保证拼接处可播放
    reenc = reenc_calls[0]
    assert "-ar" in reenc and "44100" in reenc
    assert "-ac" in reenc and "2" in reenc
    assert out.is_file()


def test_merge_videos_mixed_audio_presence_triggers_reencode(tmp_path, monkeypatch):
    """一段有音轨、一段无音轨 → 签名不对称 → 重编码（不走 copy）。"""
    a, b = tmp_path / "a.mp4", tmp_path / "b.mp4"
    out = tmp_path / "out.mp4"
    calls = _make_fake_run(monkeypatch, {str(a): PROBE_44100, str(b): PROBE_NO_AUDIO})

    reencoded = ffmpeg.merge_videos([a, b], out)

    assert reencoded is True
    assert [c for c in calls if "-c" in c and "copy" in c] == []
    assert len([c for c in calls if "libx264" in c]) == 1


def test_merge_videos_copy_failure_falls_back_to_reencode(tmp_path, monkeypatch):
    """签名一致但 -c copy 自身失败 → 降级重编码，返回 True。"""
    a, b = tmp_path / "a.mp4", tmp_path / "b.mp4"
    out = tmp_path / "out.mp4"
    calls = _make_fake_run(
        monkeypatch, {str(a): PROBE_44100, str(b): PROBE_44100},
        copy_status=1, reencode_status=0)

    reencoded = ffmpeg.merge_videos([a, b], out)

    assert reencoded is True
    assert len([c for c in calls if "-c" in c and "copy" in c]) == 1
    assert len([c for c in calls if "libx264" in c]) == 1
    assert out.is_file()


def test_merge_videos_both_fail_raises_and_no_half_file(tmp_path, monkeypatch):
    """copy 与重编码都失败 → 抛 FFmpegError 且不留半成品。"""
    a, b = tmp_path / "a.mp4", tmp_path / "b.mp4"
    out = tmp_path / "out.mp4"
    _make_fake_run(
        monkeypatch, {str(a): PROBE_44100, str(b): PROBE_32000},
        copy_status=1, reencode_status=1)

    with pytest.raises(ffmpeg.FFmpegError):
        ffmpeg.merge_videos([a, b], out)
    assert not out.exists()


def test_merge_videos_all_silent_uses_copy(tmp_path, monkeypatch):
    """所有片段都无音轨（None 对称）→ 允许 -c copy。"""
    a, b = tmp_path / "a.mp4", tmp_path / "b.mp4"
    out = tmp_path / "out.mp4"
    calls = _make_fake_run(monkeypatch, {str(a): PROBE_NO_AUDIO, str(b): PROBE_NO_AUDIO})

    reencoded = ffmpeg.merge_videos([a, b], out)

    assert reencoded is False
    assert len([c for c in calls if "-c" in c and "copy" in c]) == 1
    assert [c for c in calls if "libx264" in c] == []


# --------------------------------------------------------------------------- #
# 进程注册与取消（用户停止后不得残留 ffmpeg 后台进程）
# --------------------------------------------------------------------------- #

class _FakeProc:
    def __init__(self, rc=0, out=b"ok", exc=None):
        self.returncode = rc
        self._out = out
        self._exc = exc
        self.killed = False

    def communicate(self, timeout=None):
        if self._exc is not None:
            raise self._exc
        return self._out, None

    def kill(self):
        self.killed = True


def test_run_registers_then_clears_process(monkeypatch):
    """_run 走 Popen 并在结束后清理注册表（否则停止按钮拿不到句柄）。"""
    monkeypatch.setattr(ffmpeg, "ffmpeg_exe", lambda: "ffmpeg")
    monkeypatch.setattr(ffmpeg, "_current_owner", lambda: "sX")
    proc = _FakeProc(rc=0, out=b"hello")
    monkeypatch.setattr(ffmpeg.subprocess, "Popen", lambda *a, **k: proc)

    rc, out = ffmpeg._run(["-version"])

    assert (rc, out) == (0, "hello")
    assert ffmpeg._PROCS == {}


def test_run_kills_process_on_timeout(monkeypatch):
    """超时必须先杀掉子进程，不能留下继续跑的 ffmpeg。"""
    monkeypatch.setattr(ffmpeg, "ffmpeg_exe", lambda: "ffmpeg")
    monkeypatch.setattr(ffmpeg, "_current_owner", lambda: None)
    proc = _FakeProc(exc=ffmpeg.subprocess.TimeoutExpired("ffmpeg", 1))
    monkeypatch.setattr(ffmpeg.subprocess, "Popen", lambda *a, **k: proc)

    with pytest.raises(ffmpeg.FFmpegError):
        ffmpeg._run(["-i", "x"], timeout=1)

    assert proc.killed
    assert ffmpeg._PROCS == {}


def test_cancel_session_kills_matching_and_unknown_owner():
    """按会话终止：命中本会话与 owner 未知的进程，不误杀其他会话。"""
    p_self, p_other, p_unknown = _FakeProc(), _FakeProc(), _FakeProc()
    with ffmpeg._PROCS_LOCK:
        ffmpeg._PROCS.update({
            1: {"proc": p_self, "owner": "sA"},
            2: {"proc": p_other, "owner": "sB"},
            3: {"proc": p_unknown, "owner": None},
        })
    try:
        n = ffmpeg.cancel_session("sA")
    finally:
        with ffmpeg._PROCS_LOCK:
            ffmpeg._PROCS.clear()
            ffmpeg._CANCELLED.clear()

    assert n == 2
    assert p_self.killed and p_unknown.killed
    assert not p_other.killed


def test_cancel_all_kills_every_process():
    p1, p2 = _FakeProc(), _FakeProc()
    with ffmpeg._PROCS_LOCK:
        ffmpeg._PROCS.update({
            1: {"proc": p1, "owner": "sA"},
            2: {"proc": p2, "owner": "sB"},
        })
    try:
        n = ffmpeg.cancel_all()
    finally:
        with ffmpeg._PROCS_LOCK:
            ffmpeg._PROCS.clear()
            ffmpeg._CANCELLED.clear()

    assert n == 2 and p1.killed and p2.killed
