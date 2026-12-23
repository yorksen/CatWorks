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
"""DashScope 视频任务协议适配（sources/video/client.py）。

覆盖《视频生成》AC-15~AC-17、AC-20~AC-23、AC-26：
- wan3.0 使用 input.media（首帧/尾帧/参考图/音频），首帧模式下不发送 ratio；
- 非 wan3.0 使用顶层 first_frame_url / last_frame_url，不发送 media；
- 异步提交头、任务轮询、成功地址提取、失败与限流文案、超时提示。

requests 一律替身，time.sleep 置空，不产生真实网络请求与等待。
"""

import sys
import types

import pytest

from sources.video import capabilities, client


class _Resp:
    def __init__(self, status=200, payload=None, text=""):
        self.status_code = status
        self._payload = payload if payload is not None else {}
        self.text = text

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


def _install(monkeypatch, submit=None, polls=None):
    """安装 requests 替身：submit 返回首个响应，polls 依次返回轮询响应。"""
    calls = {"post": [], "get": []}
    submit = submit or _Resp(200, {"output": {"task_id": "task-1"}})
    polls = list(polls or [_Resp(200, {"output": {"task_status": "SUCCEEDED",
                                                   "video_url": "https://example.com/a.mp4"}})])

    def fake_post(url, json=None, headers=None, timeout=None):
        calls["post"].append({"url": url, "json": json, "headers": headers, "timeout": timeout})
        return submit

    def fake_get(url, headers=None, timeout=None):
        calls["get"].append({"url": url, "headers": headers, "timeout": timeout})
        return polls.pop(0) if polls else _Resp(200, {"output": {"task_status": "RUNNING"}})

    fake = types.SimpleNamespace(post=fake_post, get=fake_get)
    monkeypatch.setitem(sys.modules, "requests", fake)
    monkeypatch.setattr(client.time, "sleep", lambda *_: None)
    return calls


P30 = capabilities.profile_for("wan3.0-video")
P27 = capabilities.profile_for("wan2.7-i2v")


# ---- 载荷 ----

def test_build_payload_wan30_uses_media_and_skips_ratio_with_frame():
    """AC-15/AC-17/AC-20：wan3.0 用 media 数组，首帧模式不带 ratio。"""
    payload = client._build_payload(
        "一只猫", P30, "wan3.0-video", duration=5, resolution="720P", ratio="16:9",
        first_frame="data:image/jpeg;base64,AA", last_frame="data:image/jpeg;base64,BB",
        references=[], audio_url="https://example.com/a.mp3")
    assert "ratio" not in payload["parameters"]
    assert payload["parameters"]["duration"] == 5
    media = payload["input"]["media"]
    kinds = [m["type"] for m in media]
    assert kinds == ["first_frame", "last_frame", "reference_audio"]
    assert "first_frame_url" not in payload["input"]


def test_build_payload_wan30_keeps_ratio_in_t2v():
    payload = client._build_payload("一只猫", P30, "wan3.0-video", duration=5,
                                    resolution="720P", ratio="9:16",
                                    first_frame=None, last_frame=None,
                                    references=[], audio_url="")
    assert payload["parameters"]["ratio"] == "9:16"
    assert "media" not in payload["input"]


def test_build_payload_wan27_uses_top_level_fields():
    """AC-16：非 wan3.0 使用顶层 first_frame_url，不发送 media 与 ratio。"""
    payload = client._build_payload(
        "一只猫", P27, "wan2.7-i2v", duration=5, resolution="720P", ratio="16:9",
        first_frame="https://example.com/f.jpg", last_frame=None,
        references=[], audio_url="")
    assert payload["input"]["first_frame_url"] == "https://example.com/f.jpg"
    assert "media" not in payload["input"]
    assert "ratio" not in payload["parameters"]


# ---- 提交流程 ----

def test_submit_headers_and_success(monkeypatch):
    calls = _install(monkeypatch)
    out = client.generate_video("一只猫", model="wan3.0-video", profile=P30,
                                api_key="sk-test", timeout=1800)
    assert out["task_id"] == "task-1"
    assert out["video_url"] == "https://example.com/a.mp4"
    assert calls["post"][0]["headers"]["X-DashScope-Async"] == "enable"
    assert calls["post"][0]["headers"]["Authorization"] == "Bearer sk-test"
    assert calls["post"][0]["timeout"] == (600, 600)
    assert calls["get"][0]["url"].endswith("/tasks/task-1")
    assert calls["get"][0]["timeout"] == (60, 30)


def test_poll_pending_then_succeeded(monkeypatch):
    polls = [
        _Resp(200, {"output": {"task_status": "PENDING"}}),
        _Resp(200, {"output": {"task_status": "RUNNING"}}),
        _Resp(200, {"output": {"task_status": "SUCCEEDED",
                               "video_url": "https://example.com/b.mp4"}}),
    ]
    calls = _install(monkeypatch, polls=polls)
    stages = []
    out = client.generate_video("一只猫", model="wan3.0-video", profile=P30,
                                api_key="sk-test", timeout=1800,
                                on_progress=lambda **kw: stages.append(kw))
    assert out["video_url"] == "https://example.com/b.mp4"
    assert stages[0]["stage"] == "submitting"
    assert any(s.get("task_status") == "RUNNING" for s in stages)
    assert len(calls["get"]) == 3


def test_failed_task_reports_code_and_message(monkeypatch):
    """AC-22：FAILED 任务错误包含服务端 code 与 message。"""
    polls = [_Resp(200, {"output": {"task_status": "FAILED",
                                     "code": "DataInspectionFailed",
                                     "message": "输入内容不合规"}})]
    _install(monkeypatch, polls=polls)
    with pytest.raises(client.VideoGenError) as ei:
        client.generate_video("一只猫", model="wan3.0-video", profile=P30, api_key="sk-test")
    msg = str(ei.value)
    assert "FAILED" in msg and "DataInspectionFailed" in msg and "输入内容不合规" in msg


def test_submit_throttled_returns_chinese_hint(monkeypatch):
    """AC-26：429 返回中文限流提示。"""
    _install(monkeypatch, submit=_Resp(429, {"code": "Throttling", "message": "rate limit"}))
    with pytest.raises(client.VideoGenError) as ei:
        client.generate_video("一只猫", model="wan3.0-video", profile=P30, api_key="sk-test")
    assert "请求过于频繁" in str(ei.value)


def test_poll_network_failure_retries_once(monkeypatch):
    """AC-26：轮询网络异常重试 1 次后仍失败才报错。"""
    calls = {"n": 0}
    polls = [_Resp(200, {"output": {"task_status": "SUCCEEDED",
                                   "video_url": "https://example.com/c.mp4"}})]

    def raise_on_first(*a, **k):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("temporary")
        return polls.pop(0)

    fake = types.SimpleNamespace(post=lambda *a, **k: _Resp(200, {"output": {"task_id": "t"}}),
                                 get=raise_on_first)
    monkeypatch.setitem(sys.modules, "requests", fake)
    monkeypatch.setattr(client.time, "sleep", lambda *_: None)
    out = client.generate_video("一只猫", model="wan3.0-video", profile=P30, api_key="sk-test")
    assert out["video_url"] == "https://example.com/c.mp4"


def test_timeout_message_contains_minutes(monkeypatch):
    """AC-23：轮询超过最大等待时间，文案含分钟数并提示调大等待时间。"""
    clock = {"t": 0}

    def fake_time():
        clock["t"] += 61
        return clock["t"]

    fake = types.SimpleNamespace(
        post=lambda *a, **k: _Resp(200, {"output": {"task_id": "t"}}),
        get=lambda *a, **k: _Resp(200, {"output": {"task_status": "RUNNING"}}))
    monkeypatch.setitem(sys.modules, "requests", fake)
    monkeypatch.setattr(client.time, "time", fake_time)
    monkeypatch.setattr(client.time, "sleep", lambda *_: None)
    try:
        with pytest.raises(client.VideoGenError) as ei:
            client.generate_video("一只猫", model="wan3.0-video", profile=P30,
                                  api_key="sk-test", timeout=300)
        assert "5 分钟" in str(ei.value)
        assert "调大等待时间" in str(ei.value)
    finally:
        clock["t"] = 0


def test_extract_video_url_variants():
    assert client._extract_video_url({"video_url": "u1"}) == "u1"
    assert client._extract_video_url({"results": [{"url": "u2"}]}) == "u2"
    assert client._extract_video_url(
        {"choices": [{"message": {"content": [{"video_url": "u3"}]}}]}) == "u3"
    assert client._extract_video_url({}) == ""


# ---- 任务取消（删除气泡 / 停止本轮联动）----

def test_cancel_task_posts_cancel_url(monkeypatch):
    """cancel_task 请求 /tasks/{id}/cancel；空参静默不发。"""
    calls = {"post": []}

    def fake_post(url, **kw):
        calls["post"].append(url)
        return _Resp(200, {})

    monkeypatch.setitem(sys.modules, "requests",
                        types.SimpleNamespace(post=fake_post,
                                              get=lambda *a, **k: _Resp()))
    client.cancel_task("sk", "task-1")
    assert calls["post"] == [
        "https://dashscope.aliyuncs.com/api/v1/tasks/task-1/cancel"]
    client.cancel_task("", "x")
    client.cancel_task("sk", "")
    assert len(calls["post"]) == 1


def test_generate_video_exits_when_cancelled(monkeypatch):
    """轮询中被外部取消时：请求远程取消、抛 VideoGenError、注册表注销。"""
    calls = {"post": []}
    triggered = {"n": 0}

    def fake_post(url, json=None, headers=None, timeout=None):
        calls["post"].append(url)
        return _Resp(200, {"output": {"task_id": "task-1"}})

    def fake_get(url, headers=None, timeout=None):
        triggered["n"] += 1
        if triggered["n"] == 1:
            client._media_cancel.cancel("sVid")  # 模拟删气泡触发取消
        return _Resp(200, {"output": {"task_status": "PENDING"}})

    monkeypatch.setitem(sys.modules, "requests",
                        types.SimpleNamespace(post=fake_post, get=fake_get))
    monkeypatch.setattr(client.time, "sleep", lambda *_: None)
    client._media_cancel.cancel("sVid")  # 清场
    with pytest.raises(client.VideoGenError, match="已取消"):
        client.generate_video("猫", model="wan3.0-video", profile=P30,
                              api_key="sk", sid="sVid")
    cancel_urls = [u for u in calls["post"] if "/cancel" in u]
    assert cancel_urls and "task-1" in cancel_urls[0]
    assert client._media_cancel.active("sVid") == []
