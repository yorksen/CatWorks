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
"""test_image_describer.py — 视觉模型图片描述服务测试

覆盖 specs/文档解析与格式转换.md 的验收标准：
- 图片描述失败按指数退避重试 3 次后降级（返回带星号说明），不阻断转换
- 相同图片二次重建命中 .image_desc_cache.json 缓存，不重复调用视觉模型
- 失败结果不写缓存（下次仍会重试）
- DashScope 云端 / 本地 OpenAI 兼容两种提供方路由
- 未配置密钥/地址时的降级文案

所有模型调用均 mock（MultiModalConversation / 假 openai 模块），全程离线；
重试退避的 sleep 被打桩，不真实等待。
"""

import json
import sys
import types
from types import SimpleNamespace

import pytest

from sources.core import app_core
from sources.docproc import image_describer
from sources.docproc.image_describer import ImageDescriber, call_with_retry


# ---- call_with_retry 指数退避 ----

class TestCallWithRetry:
    def test_success_on_first_try_without_sleep(self, monkeypatch):
        monkeypatch.setattr(image_describer.time, "sleep",
                            lambda s: pytest.fail("成功时不应退避"))
        assert call_with_retry(lambda: "ok") == "ok"

    def test_retries_with_exponential_backoff(self, monkeypatch):
        sleeps = []
        monkeypatch.setattr(image_describer.time, "sleep", sleeps.append)
        attempts = []

        def flaky():
            attempts.append(1)
            if len(attempts) < 3:
                raise TimeoutError("超时")
            return "ok"

        assert call_with_retry(flaky, retries=3, base_delay=5) == "ok"
        assert sleeps == [5, 10]                     # 5*2^0, 5*2^1 指数退避
        assert len(attempts) == 3

    def test_raises_last_error_after_3_failures(self, monkeypatch):
        sleeps = []
        monkeypatch.setattr(image_describer.time, "sleep", sleeps.append)

        def always_fail():
            raise ValueError("持续失败")

        with pytest.raises(ValueError, match="持续失败"):
            call_with_retry(always_fail, retries=3, base_delay=5)
        assert sleeps == [5, 10]                     # 3 次尝试 = 2 次退避


# ---- describe：缓存 / 降级 / 提供方路由 ----

@pytest.fixture()
def describer(tmp_path, monkeypatch):
    """临时缓存文件的 ImageDescriber；默认 DashScope 提供方并清空全局 key。"""
    monkeypatch.setattr(image_describer.dashscope, "api_key", None)
    d = ImageDescriber(tmp_path / ".image_desc_cache.json")
    return d


def _dashscope_config(**over):
    cfg = {"provider": "dashscope", "model": "qwen3-vl-plus",
           "api_key": "test-key", "base_url": ""}
    cfg.update(over)
    return cfg


def _dashscope_ok(text):
    return SimpleNamespace(
        status_code=200,
        output=SimpleNamespace(choices=[
            SimpleNamespace(message=SimpleNamespace(content=[{"text": text}]))]))


class TestDescribe:
    def test_dashscope_success_writes_cache(self, tmp_path, monkeypatch, describer):
        monkeypatch.setattr(app_core, "get_vision_config",
                            lambda: _dashscope_config())
        calls = []
        monkeypatch.setattr(image_describer.MultiModalConversation, "call",
                            lambda **kw: (calls.append(kw), _dashscope_ok(" 一只猫 "))[1])
        img = tmp_path / "a.png"
        img.write_bytes(b"\x89PNG-fake")

        assert describer.describe(img, b"\x89PNG-fake") == "一只猫"   # strip
        assert len(calls) == 1
        # 缓存落盘，文件名与 spec 一致
        cache_file = tmp_path / ".image_desc_cache.json"
        assert cache_file.is_file()
        assert len(json.loads(cache_file.read_text(encoding="utf-8"))) == 1

    def test_dashscope_sends_base64_data_url(self, tmp_path, monkeypatch, describer):
        """云端视觉模型无法读本地路径：图片必须以 data URL 内联上传。"""
        monkeypatch.setattr(app_core, "get_vision_config",
                            lambda: _dashscope_config())
        calls = []
        monkeypatch.setattr(image_describer.MultiModalConversation, "call",
                            lambda **kw: (calls.append(kw), _dashscope_ok("一只猫"))[1])
        img = tmp_path / "b.jpg"
        img.write_bytes(b"fake-jpeg")

        assert describer.describe(img, b"fake-jpeg") == "一只猫"
        image_arg = calls[0]["messages"][0]["content"][0]["image"]
        assert image_arg.startswith("data:image/jpeg;base64,")
        assert "file://" not in image_arg

    def test_second_describe_hits_cache_without_model_call(
            self, tmp_path, monkeypatch, describer):
        """相同图片二次重建命中缓存，不重复调用视觉模型。"""
        monkeypatch.setattr(app_core, "get_vision_config",
                            lambda: _dashscope_config())
        calls = []
        monkeypatch.setattr(image_describer.MultiModalConversation, "call",
                            lambda **kw: (calls.append(1), _dashscope_ok("描述"))[1])
        blob = b"same-image-bytes"
        img = tmp_path / "a.png"
        img.write_bytes(blob)

        assert describer.describe(img, blob) == "描述"
        # 换一个新实例模拟二次重建（缓存从磁盘重载）
        reloaded = ImageDescriber(tmp_path / ".image_desc_cache.json")
        assert reloaded.describe(img, blob) == "描述"
        assert len(calls) == 1                                # 全程只调一次

    def test_non_200_response_degrades_and_not_cached(
            self, tmp_path, monkeypatch, describer):
        monkeypatch.setattr(app_core, "get_vision_config",
                            lambda: _dashscope_config())
        resp = SimpleNamespace(status_code=429, code="Throttling", message="限流")
        monkeypatch.setattr(image_describer.MultiModalConversation, "call",
                            lambda **kw: resp)
        out = describer.describe(tmp_path / "a.png", b"blob")
        assert out.startswith("*（") and "限流" in out          # 带星号降级说明
        assert not (tmp_path / ".image_desc_cache.json").exists()  # 失败不写缓存

    def test_exception_retries_then_degrades(self, tmp_path, monkeypatch, describer):
        monkeypatch.setattr(app_core, "get_vision_config",
                            lambda: _dashscope_config())
        monkeypatch.setattr(image_describer.time, "sleep", lambda s: None)
        calls = []

        def boom(**kw):
            calls.append(1)
            raise TimeoutError("网络超时")

        monkeypatch.setattr(image_describer.MultiModalConversation, "call", boom)
        out = describer.describe(tmp_path / "a.png", b"blob")
        assert "图片描述生成失败" in out and "TimeoutError" in out
        assert len(calls) == 3                              # 重试 3 次后降级

    def test_failure_not_cached_and_retried_next_time(
            self, tmp_path, monkeypatch, describer):
        monkeypatch.setattr(app_core, "get_vision_config",
                            lambda: _dashscope_config())
        monkeypatch.setattr(image_describer.time, "sleep", lambda s: None)
        # 前 3 次失败（首轮重试耗尽），之后成功
        state = {"n": 0}

        def flaky(**kw):
            state["n"] += 1
            if state["n"] <= 3:
                raise TimeoutError("x")
            return _dashscope_ok("恢复")

        monkeypatch.setattr(image_describer.MultiModalConversation, "call", flaky)
        first = describer.describe(tmp_path / "a.png", b"blob")
        assert "失败" in first
        second = describer.describe(tmp_path / "a.png", b"blob")
        assert second == "恢复"                              # 失败未缓存，重试成功
        assert state["n"] == 4

    def test_missing_api_key_degrades(self, tmp_path, monkeypatch, describer):
        monkeypatch.setattr(app_core, "get_vision_config",
                            lambda: _dashscope_config(api_key=""))
        monkeypatch.setattr(image_describer.MultiModalConversation, "call",
                            lambda **kw: pytest.fail("无密钥不应调用模型"))
        out = describer.describe(tmp_path / "a.png", b"blob")
        assert "未设置 DASHSCOPE_API_KEY" in out

    def test_local_provider_uses_openai_compatible_api(
            self, tmp_path, monkeypatch, describer):
        """本地部署走 OpenAI 兼容 vision 接口（base64 dataURL）。"""
        monkeypatch.setattr(app_core, "get_vision_config", lambda: {
            "provider": "local", "model": "local-vl",
            "api_key": "k", "base_url": "http://127.0.0.1:8000/v1"})
        captured = {}

        class FakeClient:
            def __init__(self, base_url, api_key, timeout):
                captured["base_url"] = base_url

            class chat:
                class completions:
                    @staticmethod
                    def create(model, messages, max_tokens, temperature=None):
                        captured["model"] = model
                        captured["temperature"] = temperature
                        captured["content"] = messages[0]["content"]
                        return SimpleNamespace(choices=[
                            SimpleNamespace(message=SimpleNamespace(content=" 本地描述 "))])

        fake_openai = types.SimpleNamespace(OpenAI=FakeClient)
        monkeypatch.setitem(sys.modules, "openai", fake_openai)
        img = tmp_path / "pic.png"
        img.write_bytes(b"\x89PNG-bytes")
        out = describer.describe(img, b"\x89PNG-bytes")
        assert out == "本地描述"
        assert captured["base_url"] == "http://127.0.0.1:8000/v1"
        assert captured["model"] == "local-vl"
        # 图片以 base64 dataURL 形式上传
        assert captured["content"][0]["image_url"]["url"].startswith(
            "data:image/png;base64,")

    def test_local_provider_without_base_url_degrades(
            self, tmp_path, monkeypatch, describer):
        monkeypatch.setattr(app_core, "get_vision_config", lambda: {
            "provider": "local", "model": "m", "api_key": "", "base_url": ""})
        out = describer.describe(tmp_path / "a.png", b"blob")
        assert "未设置本地视觉模型接口地址" in out


# ---- 单例工厂 ----

class TestSingleton:
    def test_get_image_describer_returns_same_instance(self, monkeypatch, tmp_path):
        from sources.core import paths
        monkeypatch.setattr(paths, "BASE", tmp_path)
        monkeypatch.setattr(image_describer, "_image_describer", None)
        d1 = image_describer.get_image_describer()
        d2 = image_describer.get_image_describer()
        assert d1 is d2
        assert d1.cache_path.name == ".image_desc_cache.json"
