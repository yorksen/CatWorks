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
"""语音合成统一入口：参数校验、引擎分发、音色列表聚合。"""

from sources.tts import TtsError
from sources.tts import edge_engine, qwen_engine, system_engine
from sources.tts.voices import TTS_ENGINES, default_voice, static_voices

# 单段合成文本上限（字符数）
MAX_TEXT_LENGTH = 600


def list_voices(engine: str) -> list:
    """返回指定引擎的音色清单。未知引擎抛 ValueError。"""
    if engine not in TTS_ENGINES:
        raise ValueError("未知的语音引擎")
    if engine == "system":
        return system_engine.list_voices()
    return static_voices(engine)


def synthesize(engine: str, text: str, voice: str = "", rate: int = 0):
    """合成语音，返回 (音频字节, Content-Type)。参数非法抛 ValueError，合成失败抛 TtsError。"""
    if engine not in TTS_ENGINES:
        raise ValueError("未知的语音引擎")
    text = str(text or "").strip()
    if not text:
        raise ValueError("文本不能为空")
    if len(text) > MAX_TEXT_LENGTH:
        raise ValueError(f"文本不能超过 {MAX_TEXT_LENGTH} 字")
    try:
        rate = int(rate)
    except (TypeError, ValueError):
        rate = 0
    rate = max(-50, min(100, rate))
    voice = str(voice or "").strip()
    if not voice:
        voice = system_engine.default_voice() if engine == "system" else default_voice(engine)
    if engine == "edge":
        return edge_engine.synthesize(text, voice, rate), "audio/mpeg"
    if engine == "qwen":
        return qwen_engine.synthesize(text, voice, rate), "audio/wav"
    return system_engine.synthesize(text, voice, rate), "audio/wav"


__all__ = ["MAX_TEXT_LENGTH", "TtsError", "list_voices", "synthesize"]
