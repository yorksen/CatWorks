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
"""TTS 接口（/api/tts/voices、/api/tts/synthesize）路由测试（AC-18 / AC-20）。"""

import io
import json
from urllib.parse import urlparse

import pytest

from sources.tts import TtsError, service
from sources.webui.api_tts import TtsApiMixin


class _DummyHandler(TtsApiMixin):
    """模拟 BaseHTTPRequestHandler 的最小接口，记录响应。"""

    def __init__(self, path):
        self.path = path
        self.status = None
        self.headers = []
        self.body = b""
        self.json_body = None

    def _send_json(self, payload, status=200):
        self.status = status
        self.json_body = payload

    def send_response(self, status):
        self.status = status

    def send_header(self, key, value):
        self.headers.append((key, value))

    def end_headers(self):
        pass

    @property
    def wfile(self):
        return self

    def write(self, data):
        self.body += data


def test_get_voices_edge():
    h = _DummyHandler("/api/tts/voices?engine=edge")
    assert h._route_get_tts(urlparse(h.path).path) is True
    assert h.status == 200
    assert h.json_body["ok"] is True
    assert any(v["id"] == "zh-CN-XiaoxiaoNeural" for v in h.json_body["voices"])


def test_get_voices_unknown_engine_returns_400():
    h = _DummyHandler("/api/tts/voices?engine=nope")
    assert h._route_get_tts("/api/tts/voices") is True
    assert h.status == 400
    assert h.json_body["ok"] is False


def test_route_ignores_other_paths():
    h = _DummyHandler("/api/config")
    assert h._route_get_tts("/api/config") is False
    assert h._route_post_tts("/api/config", b"{}") is False


def _post(h, payload):
    return h._route_post_tts("/api/tts/synthesize", json.dumps(payload).encode("utf-8"))


def test_synthesize_empty_text_returns_400():
    h = _DummyHandler("/api/tts/synthesize")
    assert _post(h, {"engine": "edge", "text": "  ", "voice": "v", "rate": 0}) is True
    assert h.status == 400
    assert h.json_body["ok"] is False


def test_synthesize_too_long_returns_400():
    h = _DummyHandler("/api/tts/synthesize")
    _post(h, {"engine": "edge", "text": "字" * 601})
    assert h.status == 400


def test_synthesize_unknown_engine_returns_400():
    h = _DummyHandler("/api/tts/synthesize")
    _post(h, {"engine": "nope", "text": "你好"})
    assert h.status == 400


def test_synthesize_failure_returns_500(monkeypatch):
    def boom(*args, **kwargs):
        raise TtsError("网络连接失败：timeout")
    monkeypatch.setattr(service, "synthesize", boom)
    h = _DummyHandler("/api/tts/synthesize")
    _post(h, {"engine": "edge", "text": "你好"})
    assert h.status == 500
    assert h.json_body == {"ok": False, "error": "网络连接失败：timeout"}


def test_synthesize_success_streams_audio(monkeypatch):
    monkeypatch.setattr(service, "synthesize", lambda *a, **k: (b"ID3-data", "audio/mpeg"))
    h = _DummyHandler("/api/tts/synthesize")
    _post(h, {"engine": "edge", "text": "你好", "voice": "zh-CN-XiaoxiaoNeural", "rate": 0})
    assert h.status == 200
    assert ("Content-Type", "audio/mpeg") in h.headers
    assert ("Content-Length", "8") in h.headers
    assert ("Cache-Control", "no-store") in h.headers
    assert h.body == b"ID3-data"
