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
"""语音合成统一入口（sources.tts.service）测试。

覆盖验收标准 AC-18 / AC-20 中可自动化的部分：音色清单、引擎分发、
文本长度校验、参数限幅与系统音色兜底。
"""

import subprocess
from pathlib import Path

import pytest

from sources.tts import TtsError, service, system_engine


def test_list_voices_edge_and_qwen_are_static_lists():
    """Edge 与 qwen 返回内置静态清单，每项都有 id 与 label。"""
    edge = service.list_voices("edge")
    qwen = service.list_voices("qwen")
    assert edge and all(v["id"] and v["label"] for v in edge)
    assert {v["id"] for v in edge} >= {"zh-CN-XiaoxiaoNeural"}
    assert {v["id"] for v in qwen} >= {"Cherry"}


def test_list_voices_unknown_engine_raises():
    """未知引擎返回 400 对应的 ValueError。"""
    with pytest.raises(ValueError):
        service.list_voices("nope")


def test_system_voices_fall_back_when_enumeration_fails(monkeypatch):
    """系统音色枚举失败时仍至少返回一个兜底音色，不抛错。"""
    def boom(*args, **kwargs):
        raise RuntimeError("enumeration failed")
    monkeypatch.setattr(system_engine.subprocess, "run", boom)
    voices = system_engine.list_voices()
    assert voices and voices[0]["id"] and voices[0]["label"]


@pytest.mark.parametrize("engine", ["edge", "qwen", "system"])
def test_synthesize_rejects_empty_text(engine):
    with pytest.raises(ValueError):
        service.synthesize(engine, "   ", "voice", 0)


def test_synthesize_rejects_text_over_600_chars():
    with pytest.raises(ValueError):
        service.synthesize("edge", "字" * (service.MAX_TEXT_LENGTH + 1), "voice", 0)


def test_synthesize_rejects_unknown_engine():
    with pytest.raises(ValueError):
        service.synthesize("nope", "你好", "voice", 0)


def test_synthesize_dispatch_clamps_rate_and_fills_default_voice(monkeypatch):
    """Edge 分发到 MP3；语速限幅 -50~100；空音色回落引擎默认音色。"""
    seen = {}

    def fake_edge(text, voice, rate):
        seen.update(text=text, voice=voice, rate=rate)
        return b"mp3-bytes"

    monkeypatch.setattr(service.edge_engine, "synthesize", fake_edge)
    data, content_type = service.synthesize("edge", "  你好  ", "", 999)
    assert (data, content_type) == (b"mp3-bytes", "audio/mpeg")
    assert seen == {"text": "你好", "voice": "zh-CN-XiaoxiaoNeural", "rate": 100}

    data, content_type = service.synthesize("edge", "你好", "", -999)
    assert content_type == "audio/mpeg" and seen["rate"] == -50


def test_synthesize_qwen_requires_dashscope_key(monkeypatch):
    """qwen 引擎未配置 TTS 专用 Key 时给出可读中文提示。"""
    monkeypatch.setattr(service.qwen_engine.app_config, "get", lambda key: "")
    with pytest.raises(TtsError) as exc:
        service.synthesize("qwen", "你好", "Cherry", 0)
    assert "DashScope API Key" in str(exc.value)


def test_synthesize_system_returns_wav(monkeypatch):
    monkeypatch.setattr(service.system_engine, "synthesize",
                        lambda text, voice, rate: b"RIFF-data")
    data, content_type = service.synthesize("system", "你好", "", 0)
    assert (data, content_type) == (b"RIFF-data", "audio/wav")


@pytest.mark.skipif(not system_engine.IS_MAC, reason="仅在 macOS 验证 say 临时文件清理")
def test_mac_system_synthesis_cleans_temp_files(monkeypatch):
    """成功路径与临时文件清理：合成结束后文本与音频临时文件都删除。"""
    paths = {}

    def fake_run(cmd, **kwargs):
        out_path = cmd[cmd.index("-o") + 1]
        text_path = cmd[cmd.index("-f") + 1]
        Path(out_path).write_bytes(b"RIFF")
        paths["out"] = out_path
        paths["text"] = text_path
        return subprocess.CompletedProcess(cmd, 0, b"", b"")

    monkeypatch.setattr(system_engine.shutil, "which", lambda name: "/usr/bin/say")
    monkeypatch.setattr(system_engine.subprocess, "run", fake_run)
    data = system_engine.synthesize("你好", "Tingting", 0)
    assert data == b"RIFF"
    assert paths["out"] and not Path(paths["out"]).exists()
    assert paths["text"] and not Path(paths["text"]).exists()


@pytest.mark.skipif(not system_engine.IS_MAC, reason="仅在 macOS 验证 say 失败清理")
def test_mac_system_synthesis_cleans_temp_files_on_failure(monkeypatch):
    """失败路径同样清理临时文件，并抛出可读中文错误。"""
    paths = {}

    def fake_run(cmd, **kwargs):
        paths["out"] = cmd[cmd.index("-o") + 1]
        paths["text"] = cmd[cmd.index("-f") + 1]
        return subprocess.CompletedProcess(cmd, 1, b"", b"Voice not found")

    monkeypatch.setattr(system_engine.shutil, "which", lambda name: "/usr/bin/say")
    monkeypatch.setattr(system_engine.subprocess, "run", fake_run)
    with pytest.raises(TtsError) as exc:
        system_engine.synthesize("你好", "NoSuchVoice", 0)
    assert "Voice not found" in str(exc.value)
    assert not Path(paths["out"]).exists()
    assert not Path(paths["text"]).exists()
