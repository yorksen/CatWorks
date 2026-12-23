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
"""阿里云 qwen3-tts-flash 引擎（DashScope 北京地域 HTTP，不依赖 DashScope SDK）。"""

import base64
import time

from sources.core import app_config
from sources.tts import TtsError
from sources.tts.voices import static_voices

API_URL = ("https://dashscope.aliyuncs.com/api/v1/services/aigc/"
           "multimodal-generation/generation")
MODEL = "qwen3-tts-flash"
# 总超时（取音频 URL + 下载音频）
TOTAL_TIMEOUT_SECONDS = 120


def list_voices() -> list:
    """qwen3-tts-flash 的内置音色清单。"""
    return static_voices("qwen")


def _remaining(start: float) -> int:
    left = TOTAL_TIMEOUT_SECONDS - (time.time() - start)
    if left <= 0:
        raise TtsError("qwen 语音合成超时，请稍后重试")
    return max(1, int(left))


def _headers(key: str) -> dict:
    return {
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
    }


def _error_detail(resp) -> str:
    """尽量从 DashScope 错误响应中取出可读 message。"""
    try:
        return str((resp.json() or {}).get("message") or "")
    except Exception:
        return ""


def synthesize(text: str, voice: str, rate: int) -> bytes:
    """合成语音，返回 WAV 字节。失败抛出 TtsError（消息可直接展示）。"""
    # 与其他 DashScope 调用保持一致：用 requests（自带证书校验链），
    # 避免部分环境下 urllib 找不到 CA 证书导致 SSL 校验失败。
    import requests

    key = str(app_config.get("tts_dashscope_api_key") or "").strip()
    if not key:
        raise TtsError("请先在「设置 → 语音阅读」中填写 DashScope API Key")
    start = time.time()
    payload = {
        "model": MODEL,
        "input": {
            "text": text,
            "voice": voice or "Cherry",
            "language_type": "Chinese",
        },
    }
    try:
        resp = requests.post(API_URL, json=payload, headers=_headers(key),
                             timeout=(10, _remaining(start)))
    except TtsError:
        raise
    except Exception as exc:
        raise TtsError(f"网络连接失败：{type(exc).__name__}: {exc}")

    if resp.status_code in (401, 403):
        raise TtsError(f"DashScope 拒绝了 TTS 请求：{_error_detail(resp) or 'API Key 无效或无权限'}")
    if resp.status_code >= 400:
        raise TtsError(f"qwen 语音合成失败：{_error_detail(resp) or f'HTTP {resp.status_code}'}")
    try:
        body = resp.json()
    except Exception:
        raise TtsError("qwen 语音合成失败：服务端返回不是合法 JSON")

    if isinstance(body, dict) and body.get("code"):
        raise TtsError(f"qwen 语音合成失败：{body.get('message') or body.get('code')}")
    audio = ((body or {}).get("output") or {}).get("audio") or {}
    data_b64 = audio.get("data") or ""
    if data_b64:
        try:
            return base64.b64decode(data_b64)
        except Exception:
            raise TtsError("qwen 语音合成失败：返回音频数据无法解析")
    audio_url = audio.get("url") or ""
    if not audio_url:
        raise TtsError("qwen 语音合成失败：未返回音频地址")
    try:
        audio_resp = requests.get(audio_url, timeout=(10, _remaining(start)))
        audio_resp.raise_for_status()
        data = audio_resp.content
    except Exception as exc:
        raise TtsError(f"下载合成音频失败：{type(exc).__name__}: {exc}")
    if not data:
        raise TtsError("qwen 语音合成失败：音频内容为空")
    return data
