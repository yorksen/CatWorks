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
"""qwen3-tts-flash 引擎（sources.tts.qwen_engine）测试。

回归重点：DashScope 请求必须走 requests（自带证书链），不能走 urllib，
否则部分环境下会因找不到 CA 证书报 SSL: CERTIFICATE_VERIFY_FAILED。
"""

import base64
from pathlib import Path

import pytest

from sources.tts import TtsError, qwen_engine

ROOT = Path(__file__).resolve().parents[2]
SOURCE = (ROOT / "sources" / "tts" / "qwen_engine.py").read_text(encoding="utf-8")


class _Resp:
    def __init__(self, status=200, body=None, content=b""):
        self.status_code = status
        self._body = body if body is not None else {}
        self.content = content

    def json(self):
        return self._body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


@pytest.fixture()
def api_key(monkeypatch):
    monkeypatch.setattr(qwen_engine.app_config, "get", lambda key: "sk-test")


def test_request_layer_uses_requests():
    """HTTP 层使用 requests，不再使用 urllib。"""
    assert "import requests" in SOURCE
    assert "urllib.request" not in SOURCE
    assert "requests.post(API_URL" in SOURCE


def test_synthesize_downloads_audio_from_url(monkeypatch, api_key):
    """返回 output.audio.url 时下载音频字节。"""
    import requests

    seen = {}

    def fake_post(url, json=None, headers=None, timeout=None):
        seen.update(url=url, payload=json, headers=headers)
        return _Resp(200, {"output": {"audio": {"url": "https://example.com/a.wav"}}})

    def fake_get(url, timeout=None):
        seen["audio_url"] = url
        return _Resp(200, content=b"RIFF-audio")

    monkeypatch.setattr(requests, "post", fake_post)
    monkeypatch.setattr(requests, "get", fake_get)

    data = qwen_engine.synthesize("你好", "Cherry", 0)
    assert data == b"RIFF-audio"
    assert seen["url"] == qwen_engine.API_URL
    assert seen["payload"]["model"] == qwen_engine.MODEL
    assert seen["payload"]["input"] == {
        "text": "你好", "voice": "Cherry", "language_type": "Chinese"}
    assert seen["headers"]["Authorization"] == "Bearer sk-test"
    assert seen["audio_url"] == "https://example.com/a.wav"


def test_synthesize_decodes_base64_audio(monkeypatch, api_key):
    """返回 output.audio.data（base64）时直接解码，不再发起下载请求。"""
    import requests

    raw = b"RIFF-inline"
    monkeypatch.setattr(requests, "post", lambda *a, **k: _Resp(
        200, {"output": {"audio": {"data": base64.b64encode(raw).decode()}}}))

    def fail_get(*a, **k):
        raise AssertionError("不应发起音频下载请求")

    monkeypatch.setattr(requests, "get", fail_get)
    assert qwen_engine.synthesize("你好", "Cherry", 0) == raw


def test_synthesize_maps_auth_error(monkeypatch, api_key):
    """401/403 转换为可读的 Key 无权限提示。"""
    import requests

    monkeypatch.setattr(requests, "post", lambda *a, **k: _Resp(
        401, {"message": "Invalid API-key provided"}))
    with pytest.raises(TtsError) as exc:
        qwen_engine.synthesize("你好", "Cherry", 0)
    assert "拒绝了 TTS 请求" in str(exc.value)
    assert "Invalid API-key provided" in str(exc.value)


def test_synthesize_maps_business_error(monkeypatch, api_key):
    """DashScope 返回业务错误码时抛出中文提示。"""
    import requests

    monkeypatch.setattr(requests, "post", lambda *a, **k: _Resp(
        200, {"code": "InvalidParameter", "message": "voice not found"}))
    with pytest.raises(TtsError) as exc:
        qwen_engine.synthesize("你好", "Nope", 0)
    assert "voice not found" in str(exc.value)


def test_synthesize_reports_network_failure(monkeypatch, api_key):
    """网络异常时给出「网络连接失败」前缀，便于前端直接展示。"""
    import requests

    def boom(*a, **k):
        raise requests.exceptions.SSLError("certificate verify failed")

    monkeypatch.setattr(requests, "post", boom)
    with pytest.raises(TtsError) as exc:
        qwen_engine.synthesize("你好", "Cherry", 0)
    assert "网络连接失败" in str(exc.value)
    assert "SSLError" in str(exc.value)


def test_synthesize_requires_key(monkeypatch):
    """未配置专用 Key 时先给出配置指引，不发请求。"""
    monkeypatch.setattr(qwen_engine.app_config, "get", lambda key: "")
    with pytest.raises(TtsError) as exc:
        qwen_engine.synthesize("你好", "Cherry", 0)
    assert "DashScope API Key" in str(exc.value)


def test_result_is_valid_wav_header(monkeypatch, api_key):
    """返回内容原样透传（qwen 音色输出 WAV，由 service 指定 Content-Type）。"""
    import requests

    payload = {"output": {"audio": {"data": base64.b64encode(b"RIFF....WAVE").decode()}}}
    monkeypatch.setattr(requests, "post", lambda *a, **k: _Resp(200, payload))
    assert qwen_engine.synthesize("你好", "Cherry", 0).startswith(b"RIFF")
