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
"""语音阅读配置字段（AC-6 / AC-20）与配置接口联动测试。"""

import json

import pytest

from sources.core import app_config


@pytest.fixture()
def config_module(tmp_path, monkeypatch):
    """把配置文件重定向到临时目录并重置缓存，保证用例间隔离。"""
    for var in ("DASHSCOPE_API_KEY", "TAVILY_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(app_config, "CONFIG_FILE", tmp_path / "Workspace" / "config.json")
    monkeypatch.setattr(app_config, "_config", None)
    return app_config


def test_defaults_include_tts_fields(config_module):
    d = config_module.DEFAULTS
    assert d["tts_engine"] == "edge"
    assert d["tts_voice"] == "zh-CN-XiaoxiaoNeural"
    assert d["tts_rate"] == 0
    assert d["tts_volume"] == 100
    assert d["tts_dashscope_api_key"] == ""


def test_invalid_engine_falls_back_to_edge(config_module):
    cfg = config_module.save_config({"tts_engine": "gpt"})
    assert cfg["tts_engine"] == "edge"


def test_voice_falls_back_to_engine_default(config_module):
    cfg = config_module.save_config({"tts_engine": "qwen", "tts_voice": "no-such-voice"})
    assert cfg["tts_voice"] == "Cherry"
    cfg = config_module.save_config({"tts_engine": "edge", "tts_voice": "no-such-voice"})
    assert cfg["tts_voice"] == "zh-CN-XiaoxiaoNeural"


@pytest.mark.parametrize("raw, expected", [(-999, -50), (999, 100), ("abc", 0), ("30", 30)])
def test_rate_is_clamped(config_module, raw, expected):
    assert config_module.save_config({"tts_rate": raw})["tts_rate"] == expected


@pytest.mark.parametrize("raw, expected", [(-5, 0), (105, 100), ("abc", 100), ("40", 40)])
def test_volume_is_clamped(config_module, raw, expected):
    assert config_module.save_config({"tts_volume": raw})["tts_volume"] == expected


def test_tts_key_is_saved_and_shared(config_module):
    """apply_api_key 把同一个 key 写入全部 DashScope 字段，含 TTS 专用 Key。"""
    old = config_module.load_config()
    config_module.save_config({k: "sk-test" for k in (
        "llm_dashscope_api_key", "embedding_dashscope_api_key",
        "vision_dashscope_api_key", "image_dashscope_api_key",
        "video_dashscope_api_key", "tts_dashscope_api_key")})
    cfg = config_module.load_config()
    assert cfg["tts_dashscope_api_key"] == "sk-test"
    assert old["tts_engine"] == "edge"


def test_persisted_tts_fields_roundtrip(config_module):
    config_module.CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
    config_module.CONFIG_FILE.write_text(json.dumps({
        "tts_engine": "qwen", "tts_voice": "Cherry", "tts_rate": 20,
        "tts_volume": 60, "tts_dashscope_api_key": "sk-x",
    }, ensure_ascii=False), encoding="utf-8")
    cfg = config_module.load_config(force=True)
    assert cfg["tts_engine"] == "qwen"
    assert cfg["tts_voice"] == "Cherry"
    assert cfg["tts_rate"] == 20
    assert cfg["tts_volume"] == 60
    assert cfg["tts_dashscope_api_key"] == "sk-x"


def test_api_config_exposes_tts_fields():
    from pathlib import Path
    src = (Path(__file__).resolve().parents[2] / "sources" / "webui" / "api_config.py"
           ).read_text(encoding="utf-8")
    assert '"tts_dashscope_api_key": cfg.get("tts_dashscope_api_key", ""),' in src
    assert '"tts_engine": cfg.get("tts_engine", "edge"),' in src
    assert '"tts_dashscope_api_key": key,' in src
    assert 'if tts_engine == "qwen" and not tts_key:' in src
