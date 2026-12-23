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
"""任务完成通知调度与偏好边界测试（AC-4、AC-6 至 AC-15、AC-18、AC-19）。"""

import json
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from sources.webui import api_sessions
from sources.webui import completion_notifications as cn


class _Service:
    def __init__(self):
        self.calls = []
        self._lock = threading.Lock()

    def notify(self, title, body, key):
        with self._lock:
            self.calls.append({"title": title, "body": body, "key": key})
        return True

    def wait(self, count=1):
        event = threading.Event()
        deadline = threading.Timer(2.0, event.set)
        try:
            while len(self.calls) < count and not event.is_set():
                event.wait(0.01)
        finally:
            deadline.cancel()
        assert len(self.calls) >= count, self.calls


@pytest.fixture(autouse=True)
def _reset_service():
    cn.set_notification_service(None)
    with cn._service_lock:
        cn._sent_keys.clear()
    yield
    cn.set_notification_service(None)


def _done(**extra):
    return {"type": "done", **extra}


def _prefs(monkeypatch, states):
    monkeypatch.setattr(cn, "load_session_prefs", lambda sid: {
        "completionNotify": states.get(sid, False)})


def test_web_without_native_service_returns_tone_only(monkeypatch):
    """纯 Web 没有原生服务：读取会话偏好后只返回提示音，不发系统通知。"""
    _prefs(monkeypatch, {"sid": True})
    assert cn.dispatch_done("sid", _done(), "请求", [], "turn-web", []) == "success"
    assert cn.dispatch_done(
        "sid", _done(), "请求", [], "turn-web-err",
        [{"type": "error", "message": "失败"}]) == "failure"
    # 关闭通知的会话不提醒，Web 也不例外
    assert cn.dispatch_done("other", _done(), "请求", [], "turn-other", []) is None


def test_latest_session_preference_controls_running_tasks(monkeypatch):
    states = {"sid": False}
    _prefs(monkeypatch, states)
    service = _Service()
    cn.set_notification_service(service)

    # 发送时关闭、完成前仍关闭：不提醒；处理中开启后，后续终态提醒。
    assert cn.dispatch_done("sid", _done(), "任务一", [], "turn-off", []) is None
    states["sid"] = True
    assert cn.dispatch_done("sid", _done(), "任务一", [], "turn-on", []) == "success"
    service.wait()
    assert service.calls[0]["body"] == "任务简介：任务一"

    # 发送时开启不影响判断：完成前关闭后，本轮不再提醒。
    states["sid"] = False
    assert cn.dispatch_done("sid", _done(), "任务二", [], "turn-disabled", []) is None
    assert len(service.calls) == 1


def test_direct_success_error_and_turn_id_deduplication(monkeypatch):
    _prefs(monkeypatch, {"sid": True})
    service = _Service()
    cn.set_notification_service(service)

    assert cn.dispatch_done("sid", _done(), "相同请求", [], "turn-a", []) == "success"
    assert cn.dispatch_done("sid", _done(), "相同请求", [], "turn-a", []) is None
    assert cn.dispatch_done(
        "sid", _done(), "相同请求", [], "turn-b",
        [{"type": "error", "message": "失败"}, _done()]) == "failure"
    service.wait(2)
    assert [c["title"] for c in service.calls] == ["任务已完成", "任务处理失败"]
    assert [c["key"] for c in service.calls] == ["turn-a", "turn-b"]


@pytest.mark.parametrize("status,title,tone", [
    ("completed", "任务已完成", "success"),
    ("completed_with_errors", "任务已结束（部分完成）", "failure"),
    ("failed", "任务已结束（未完成）", "failure"),
    ("blocked", "任务已结束（未完成）", "failure"),
])
def test_task_run_terminal_titles_and_run_id_deduplication(
        monkeypatch, status, title, tone):
    _prefs(monkeypatch, {"sid": True})
    service = _Service()
    cn.set_notification_service(service)
    event = _done(task_run_id="run-terminal", task_run_status=status)
    assert cn.dispatch_done("sid", event, "原始请求", [], "new-turn", []) == tone
    assert cn.dispatch_done("sid", event, "确认答案", [], "another-turn", []) is None
    service.wait()
    assert service.calls[0] == {
        "title": title, "body": "任务简介：原始请求", "key": "run-terminal"}


@pytest.mark.parametrize("event,turn_id", [
    ({"type": "stopped"}, "turn-stop"),
    (_done(task_run_id="run-wait", task_run_status="waiting_for_user"), "turn-wait"),
    (_done(task_run_id="run-running", task_run_status="running"), "turn-running"),
    (_done(task_run_status="waiting_for_user"), "turn-direct-wait"),
    (_done(awaiting_user=True), "turn-direct-question"),
    (_done(), ""),
])
def test_non_terminal_or_missing_identity_does_not_notify(monkeypatch, event, turn_id):
    _prefs(monkeypatch, {"sid": True})
    service = _Service()
    cn.set_notification_service(service)
    assert cn.dispatch_done("sid", event, "请求", [], turn_id, []) is None
    assert service.calls == []


def test_sessions_use_their_own_preferences_concurrently(monkeypatch):
    _prefs(monkeypatch, {"A": True, "B": False, "C": True})
    service = _Service()
    cn.set_notification_service(service)

    def dispatch(sid):
        return cn.dispatch_done(
            sid, _done(task_run_id="run-" + sid, task_run_status="completed"),
            "相同文字", [], "turn-" + sid, [])

    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(dispatch, ["A", "B", "C"]))
    assert results == ["success", None, "success"]
    service.wait(2)
    assert {c["key"] for c in service.calls} == {"run-A", "run-C"}
    assert len(service.calls) == 2


def test_native_block_and_exception_are_isolated_from_done(monkeypatch):
    _prefs(monkeypatch, {"sid": True})
    started = threading.Event()
    release = threading.Event()
    finished = threading.Event()

    class BlockingService:
        def notify(self, title, body, key):
            started.set()
            release.wait(1)
            finished.set()
            raise RuntimeError("原生通知失败")

    cn.set_notification_service(BlockingService())
    assert cn.dispatch_done("sid", _done(), "请求", [], "turn-block", []) == "success"
    assert started.wait(1)
    assert not finished.is_set(), "原生通知不得在调度线程内同步等待"
    release.set()
    assert finished.wait(1)


@pytest.mark.parametrize("raw_request,attachments,expected", [
    ("  第一行\n\t第二行   第三行  ", None, "第一行 第二行 第三行"),
    ("字" * 80, None, "字" * 80),
    ("字" * 81, None, "字" * 79 + "…"),
    ("", [{"name": "a.md"}, "b.pdf", {"name": "c.txt"}, "d.png"],
     "处理附件：a.md、b.pdf、c.txt"),
    (" \n", [{"name": " "}, None], "未命名任务"),
])
def test_task_summary_rules(raw_request, attachments, expected):
    assert cn.build_task_summary(raw_request, attachments) == expected
    assert len(cn.build_task_summary(raw_request, attachments)) <= 80


class _PrefsHandler(api_sessions.SessionsApiMixin):
    def __init__(self):
        self.responses = []

    def _send_json(self, obj, status=200):
        self.responses.append((obj, status))


def test_background_pref_save_does_not_activate_old_session(monkeypatch):
    """后台会话（含异步授权期间切换会话）改偏好时，不把它改成重启后最后打开会话。"""
    activated = []
    monkeypatch.setattr(api_sessions, "save_last_session_id", activated.append)
    monkeypatch.setattr(api_sessions, "save_session_prefs",
                        lambda sid, prefs: {"completionNotify": prefs["completionNotify"]})
    h = _PrefsHandler()
    body = json.dumps({
        "sessionId": "A", "prefs": {"completionNotify": False}, "activate": False,
    }).encode("utf-8")
    assert h._route_post_sessions("/api/ui_prefs", body) is True
    assert activated == []
    assert h.responses[-1][0]["prefs"] == {"completionNotify": False}

    h._route_post_sessions(
        "/api/ui_prefs",
        json.dumps({"sessionId": "B", "prefs": {"completionNotify": True}}).encode("utf-8"))
    assert activated == ["B"]
