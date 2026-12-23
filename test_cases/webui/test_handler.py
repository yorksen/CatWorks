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
"""webui.handler 路由组装测试。

验证 do_GET / do_POST / do_DELETE 按顺序分发到各 Mixin；
已匹配的路由不再继续传递，未匹配的路径最终进入 404。
"""

import io
import json

import pytest

from sources.webui import handler, sessions, uploads


@pytest.fixture(autouse=True)
def _isolate_sessions(tmp_path, monkeypatch):
    """路由分发测试会真实创建会话，必须隔离落盘位置，避免污染真实 Workspace。"""
    monkeypatch.setattr(sessions, "_SESSIONS_FILE", tmp_path / "sessions.json")
    monkeypatch.setattr(sessions, "ASSETS_DIR", tmp_path / "Wiki" / "assets")
    monkeypatch.setattr(sessions, "SESSION_LOGS_DIR", tmp_path / "session_logs")
    monkeypatch.setattr(uploads, "SESSION_FILES_DIR", tmp_path / "SessionFiles")


class FakeHandler(handler.Handler):
    """避免真实网络/socket，仅保留路由分发逻辑。"""

    def __init__(self, path="/", method="GET", body=b""):
        self.path = path
        self.command = method
        self.headers = {"Content-Length": str(len(body))}
        self.rfile = io.BytesIO(body)
        self.wfile = io.BytesIO()
        self.status = None
        self.headers_sent = []

    def send_response(self, code):
        self.status = code

    def send_header(self, key, value):
        self.headers_sent.append((key, value))

    def end_headers(self):
        pass

    def log_message(self, format, *args):
        pass


# ---- do_GET 分发 ----

def test_do_get_routes_to_pages():
    """GET / 由 PageApiMixin 处理（返回 200 HTML）。"""
    h = FakeHandler("/", "GET")
    h.do_GET()
    assert h.status == 200
    assert ("Content-Type", "text/html; charset=utf-8") in h.headers_sent


def test_do_get_routes_to_sessions():
    """GET /api/sessions 由 SessionsApiMixin 处理。"""
    h = FakeHandler("/api/sessions", "GET")
    h.do_GET()
    assert h.status == 200
    data = json.loads(h.wfile.getvalue().decode("utf-8"))
    assert "sessions" in data


def test_do_get_routes_to_config():
    """GET /api/config 由 ConfigApiMixin 处理。"""
    h = FakeHandler("/api/config", "GET")
    h.do_GET()
    assert h.status == 200
    data = json.loads(h.wfile.getvalue().decode("utf-8"))
    assert "config" in data


def test_do_get_routes_to_editor():
    """GET /api/editor/dirty_sessions 由 EditorApiMixin 处理。"""
    h = FakeHandler("/api/editor/dirty_sessions", "GET")
    h.do_GET()
    assert h.status == 200
    data = json.loads(h.wfile.getvalue().decode("utf-8"))
    assert data["ok"] is True


def test_do_get_unknown_returns_404():
    """未匹配 GET 路径最终由 MiscApiMixin 返回 404。"""
    h = FakeHandler("/api/nonexistent", "GET")
    h.do_GET()
    assert h.status == 404


# ---- do_POST 分发 ----

def test_do_post_routes_to_sessions():
    """POST /api/sessions 由 SessionsApiMixin 处理。"""
    h = FakeHandler("/api/sessions", "POST", json.dumps({"name": "测试"}).encode("utf-8"))
    h.do_POST()
    assert h.status == 200
    data = json.loads(h.wfile.getvalue().decode("utf-8"))
    assert data["ok"] is True
    assert data["session"]["name"] == "测试"


def test_do_post_routes_to_config():
    """POST /api/config 由 ConfigApiMixin 处理。"""
    body = json.dumps({"chunk_size": 500}).encode("utf-8")
    h = FakeHandler("/api/config", "POST", body)
    h.do_POST()
    assert h.status == 200
    data = json.loads(h.wfile.getvalue().decode("utf-8"))
    assert data["ok"] is True


def test_do_post_routes_to_editor():
    """POST /api/editor/close 由 EditorApiMixin 处理。"""
    body = json.dumps({"session_id": "s1"}).encode("utf-8")
    h = FakeHandler("/api/editor/close", "POST", body)
    h.do_POST()
    assert h.status == 200
    data = json.loads(h.wfile.getvalue().decode("utf-8"))
    assert data["ok"] is True


def test_do_post_unknown_returns_404():
    """未匹配 POST 路径最终由 MiscApiMixin 返回 404。"""
    h = FakeHandler("/api/nonexistent", "POST", b"{}")
    h.do_POST()
    assert h.status == 404


# ---- do_DELETE 分发 ----

def test_do_delete_routes_to_history():
    """DELETE /api/history/0 由 SessionsApiMixin 处理。"""
    h = FakeHandler("/api/history/0", "DELETE")
    h.do_DELETE()
    assert h.status == 200
    data = json.loads(h.wfile.getvalue().decode("utf-8"))
    assert "history" in data


def test_do_delete_unknown_returns_404():
    """未匹配 DELETE 路径返回 404。"""
    h = FakeHandler("/api/nonexistent", "DELETE")
    h.do_DELETE()
    assert h.status == 404


# ---- 全局异常兜底 ----

def test_do_post_route_exception_returns_500_json(monkeypatch):
    """路由方法抛异常时，do_POST 返回 500 JSON 而非断开连接（防 Failed to fetch）。"""
    def boom(self, path, body):
        raise RuntimeError("模拟路由内部崩溃")
    monkeypatch.setattr(handler.Handler, "_route_post_misc", boom)
    h = FakeHandler("/api/rebuild/stop", "POST", b"{}")
    h.do_POST()
    assert h.status == 500
    data = json.loads(h.wfile.getvalue().decode("utf-8"))
    assert data["ok"] is False
    assert "error" in data


def test_do_get_route_exception_returns_500_json(monkeypatch):
    """GET 路由抛异常时同样返回 500 JSON。"""
    def boom(self, path):
        raise RuntimeError("模拟 GET 路由崩溃")
    monkeypatch.setattr(handler.Handler, "_route_get_config", boom)
    h = FakeHandler("/api/config", "GET")
    h.do_GET()
    assert h.status == 500
    data = json.loads(h.wfile.getvalue().decode("utf-8"))
    assert data["ok"] is False
