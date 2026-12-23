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
"""视频生成核心模块测试：能力画像、规格归一、进度注册表、下载校验。

覆盖《视频生成》AC-21~AC-25、AC-30~AC-33、AC-35、AC-68 中不依赖 @tool 的部分：
- 模型画像匹配与未知模型保守策略；
- 时长/分辨率/画幅就近降级规则；
- 进度注册表按会话隔离、结束清理与过期回收；
- MP4 魔数校验、大小格式化、下载失败删除半成品。

网络访问一律替身，不产生真实请求。
"""

import sys
import types

import pytest

from sources.video import capabilities, progress, video_io


# ---- 能力画像 ----

def test_profile_wan30_supports_frames_and_audio():
    p = capabilities.profile_for("wan3.0-video")
    assert {"t2v", "first_frame", "last_frame", "reference", "audio"} <= p.tasks
    assert p.ref_images_max == 10 and p.audio_input is True
    assert (p.duration_min, p.duration_max) == (2, 15)
    assert p.resolutions == ("720P", "1080P")


def test_profile_wan27_i2v_has_no_last_frame():
    """AC-19：wan2.7 系列画像不含 last_frame（尾帧由工具侧判定为能力不足）。"""
    p = capabilities.profile_for("wan2.7-i2v")
    assert "last_frame" not in p.tasks
    assert p.ref_images_max == 0 and p.audio_input is False


def test_unknown_model_is_conservative():
    """AC-32：未识别模型只允许文生视频与首帧，不开放尾帧/音频/参考图。"""
    p = capabilities.profile_for("some-future-video-model")
    assert p.tasks == frozenset({"t2v", "first_frame"})
    assert p.ref_images_max == 0 and p.audio_input is False


# ---- 规格降级 ----

def test_nearest_duration_steps():
    """AC-30：wan3.0 传 20 秒 → 15 秒；wan2.2 传 7 秒 → 5 秒；均返回降级说明。"""
    p30 = capabilities.profile_for("wan3.0-video")
    assert capabilities.nearest_duration(p30, 20) == (15, "时长 20 秒不受支持，已改为 15 秒")
    p22 = capabilities.profile_for("wan2.2-t2v")
    assert capabilities.nearest_duration(p22, 7)[0] == 5
    assert capabilities.nearest_duration(p22, 7)[1]
    assert capabilities.nearest_duration(p22, 0) == (0, None)


def test_nearest_resolution_never_upgrades():
    """AC-31：不支持的分辨率降为不高于请求值的最高档，不擅自提升。"""
    p22 = capabilities.profile_for("wan2.2-t2v")
    assert capabilities.nearest_resolution(p22, "1080P")[0] == "720P"
    assert capabilities.nearest_resolution(p22, "480P") == ("480P", None)
    p30 = capabilities.profile_for("wan3.0-video")
    assert capabilities.nearest_resolution(p30, "4K")[0] == "1080P"


def test_nearest_ratio_falls_back_to_first():
    p = capabilities.profile_for("wan3.0-video")
    assert capabilities.nearest_ratio(p, "21:9")[0] == "16:9"
    assert capabilities.nearest_ratio(p, "") == ("", None)


# ---- 进度注册表 ----

@pytest.fixture()
def clean_progress():
    progress._JOBS.clear()
    yield
    progress._JOBS.clear()


def test_progress_lifecycle(clean_progress):
    job = progress.begin("s1", "generate_video", "wan3.0-video")
    snap = progress.snapshot("s1")
    assert snap["active"] is True and snap["stage"] == "submitting"
    assert "job_id" not in snap
    progress.update(job, stage="polling", task_status="RUNNING", elapsed=92)
    snap = progress.snapshot("s1")
    assert snap["stage"] == "polling" and snap["task_status"] == "RUNNING"
    progress.update(job, download_received=1024, download_total=4096)
    assert progress.snapshot("s1")["download_total"] == 4096
    progress.finish(job)
    assert progress.snapshot("s1") == {"active": False}


def test_progress_isolated_by_session(clean_progress):
    """AC-62：A/B 会话各自持有任务，互不串写。"""
    job_a = progress.begin("a", "generate_video", "wan3.0-video")
    job_b = progress.begin("b", "generate_video", "wan2.7-t2v")
    progress.update(job_a, stage="polling", elapsed=5)
    progress.update(job_b, stage="downloading", download_received=100)
    assert progress.snapshot("a")["stage"] == "polling"
    assert progress.snapshot("b")["stage"] == "downloading"
    assert progress.snapshot("c") == {"active": False}
    progress.finish(job_a)
    assert progress.snapshot("b")["active"] is True


def test_progress_ignores_unknown_job(clean_progress):
    job = progress.begin("s1", "generate_video", "m")
    progress.update("other-job", stage="polling")
    assert progress.snapshot("s1")["stage"] == "submitting"
    progress.finish("other-job")
    assert progress.snapshot("s1")["active"] is True


def test_progress_expires_stale_job(clean_progress, monkeypatch):
    job = progress.begin("s1", "generate_video", "m")
    snap = progress.snapshot("s1")
    assert snap["active"]
    monkeypatch.setitem(progress._JOBS["s1"], "updated_at", 0)
    assert progress.snapshot("s1") == {"active": False}


def test_progress_elapsed_advances_in_read(clean_progress, monkeypatch):
    """elapsed 应在 snapshot() 时按 began_at 实时推进，避免 DashScope 轮询沉默期间前端秒数卡住。"""
    import time
    job = progress.begin("s1", "generate_video", "m")
    # 工具端长时间不调用 update（模拟 10 秒轮询间隔内的沉默期）
    snap1 = progress.snapshot("s1")
    began = progress._JOBS["s1"]["began_at"]
    monkeypatch.setattr(time, "time", lambda: began + 7)
    snap2 = progress.snapshot("s1")
    monkeypatch.setattr(time, "time", lambda: began + 23)
    snap3 = progress.snapshot("s1")
    # elapsed 应按墙钟递增，不受工具端回调间隔影响
    assert snap1["elapsed"] <= snap2["elapsed"] < snap3["elapsed"]
    assert snap3["elapsed"] == 23
    # 工具端主动传入更小或更旧的 elapsed 也不会让秒数回退
    progress.update(job, stage="polling", task_status="RUNNING", elapsed=5)
    monkeypatch.setattr(time, "time", lambda: began + 30)
    snap4 = progress.snapshot("s1")
    assert snap4["elapsed"] == 30  # 取 max(5, 30)


# ---- 下载与文件校验 ----

def test_is_mp4_and_human_size():
    """AC-13：第 4~8 字节为 ftyp 才算 MP4。"""
    assert video_io.is_mp4(b"\x00\x00\x00\x18ftypmp42")
    assert not video_io.is_mp4(b"\x00\x00\x00\x18moov")
    assert not video_io.is_mp4(b"")
    assert video_io.human_size(18 * 1024 * 1024).startswith("18.0MB")
    assert video_io.human_size(2 * 1024 * 1024 * 1024).endswith("GB")


class _FakeResp:
    def __init__(self, chunks, total=None):
        self._chunks = list(chunks)
        self.headers = {"Content-Length": str(total)} if total is not None else {}

    def raise_for_status(self):
        pass

    def iter_content(self, chunk_size=1024):
        for c in self._chunks:
            yield c


def _patch_requests(monkeypatch, resp):
    fake = types.SimpleNamespace(get=lambda *a, **k: resp)
    monkeypatch.setitem(sys.modules, "requests", fake)
    return fake


def test_download_success_reports_progress(tmp_path, monkeypatch):
    data = b"\x00\x00\x00\x18ftypmp42" + b"x" * 64
    resp = _FakeResp([data[:16], data[16:]], total=len(data))
    _patch_requests(monkeypatch, resp)
    target = tmp_path / "out" / "video.mp4"
    target.parent.mkdir(parents=True)
    seen = []
    final, size, err = video_io.download_to_target(
        "https://example.com/a.mp4", tmp_path, target,
        on_chunk=lambda r, t: seen.append((r, t)))
    assert err is None and final.exists()
    assert size == len(data)
    assert seen and seen[-1][0] == len(data) and seen[-1][1] == len(data)


def test_download_rejects_non_mp4_and_removes_partial(tmp_path, monkeypatch):
    """AC-13/AC-68：非 MP4 内容中止，半成品被删除。"""
    resp = _FakeResp([b"not-a-video"])
    _patch_requests(monkeypatch, resp)
    target = tmp_path / "video.mp4"
    final, size, err = video_io.download_to_target("https://example.com/a.mp4", tmp_path, target)
    assert err and "MP4" in err
    assert not target.exists()


def test_download_rejects_declared_oversize(tmp_path, monkeypatch):
    """AC-25：声明大小超过 1GB 时不落盘。"""
    resp = _FakeResp([b"\x00\x00\x00\x18ftypmp42"], total=video_io.MAX_VIDEO_BYTES + 1)
    _patch_requests(monkeypatch, resp)
    target = tmp_path / "video.mp4"
    final, size, err = video_io.download_to_target("https://example.com/a.mp4", tmp_path, target)
    assert err and "1.00GB" in err
    assert not target.exists()


def test_download_network_error_reports_and_cleans(tmp_path, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("boom")
    fake = types.SimpleNamespace(get=boom)
    monkeypatch.setitem(sys.modules, "requests", fake)
    target = tmp_path / "video.mp4"
    final, size, err = video_io.download_to_target("https://example.com/a.mp4", tmp_path, target)
    assert err and "下载失败" in err
    assert not target.exists()
