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
"""系统内置语音引擎：macOS 用 say，Windows 用 PowerShell System.Speech。"""

import os
import shutil
import subprocess
import sys
import tempfile

from sources.tts import TtsError
from sources.tts.voices import SYSTEM_FALLBACK_VOICES, SYSTEM_FALLBACK_VOICES_DEFAULT

IS_MAC = sys.platform == "darwin"
IS_WIN = sys.platform.startswith("win")
# 合成超时（秒）
TIMEOUT_SECONDS = 60


def _fallback_voices() -> list:
    items = SYSTEM_FALLBACK_VOICES.get("win32" if IS_WIN else "darwin",
                                       SYSTEM_FALLBACK_VOICES_DEFAULT)
    return [{"id": i, "label": l} for i, l in items]


def default_voice() -> str:
    """当前平台的默认中文音色。"""
    return _fallback_voices()[0]["id"]


def _list_mac_voices() -> list:
    if not shutil.which("say"):
        return []
    proc = subprocess.run(["say", "-v", "?"], capture_output=True, timeout=10,
                          text=True, encoding="utf-8", errors="ignore")
    voices = []
    seen = set()
    for line in (proc.stdout or "").splitlines():
        head, _, comment = line.partition("#")
        parts = head.split()
        if len(parts) < 2:
            continue
        name, locale = parts[0], parts[1]
        if not locale.lower().startswith("zh_cn") or name in seen:
            continue
        seen.add(name)
        label = comment.strip() or name
        voices.append({"id": name, "label": f"{name}（{label}）"})
    return voices


def _list_win_voices() -> list:
    script = (
        "Add-Type -AssemblyName System.Speech;"
        "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer;"
        "$s.GetInstalledVoices() | ForEach-Object {"
        "$i = $_.VoiceInfo;"
        "if ($i.Culture.Name -like 'zh*') { \"$($i.Name)|$($i.Culture.Name)\" }"
        "};"
        "$s.Dispose()"
    )
    proc = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                          capture_output=True, timeout=15, text=True,
                          encoding="utf-8", errors="ignore")
    voices = []
    seen = set()
    for line in (proc.stdout or "").splitlines():
        name, _, culture = line.strip().partition("|")
        if not name or name in seen:
            continue
        seen.add(name)
        voices.append({"id": name, "label": f"{name}（{culture or '中文'}）"})
    return voices


def list_voices() -> list:
    """枚举本机中文音色，失败或为空时返回内置兜底项。"""
    try:
        if IS_MAC:
            voices = _list_mac_voices()
        elif IS_WIN:
            voices = _list_win_voices()
        else:
            voices = []
    except Exception:
        voices = []
    return voices or _fallback_voices()


def _mac_rate(rate: int) -> int:
    # 基准 180 词/分钟，按百分比换算并限幅 80~400
    return max(80, min(400, int(round(180 * (1 + rate / 100.0)))))


def _win_rate(rate: int) -> int:
    # SAPI 语速为 -10~10
    return max(-10, min(10, int(round(rate / 10.0))))


def _synthesize_mac(text: str, voice: str, rate: int) -> bytes:
    if not shutil.which("say"):
        raise TtsError("当前系统未提供 say 命令，无法使用系统内置语音")
    text_path = ""
    out_path = ""
    try:
        with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False,
                                         encoding="utf-8") as fh:
            fh.write(text)
            text_path = fh.name
        out_path = text_path + ".wav"
        proc = subprocess.run(
            ["say", "-v", voice, "-r", str(_mac_rate(rate)), "-o", out_path,
             "--data-format=LEI16@22050", "-f", text_path],
            capture_output=True, timeout=TIMEOUT_SECONDS,
        )
        if proc.returncode != 0:
            err = (proc.stderr or b"").decode("utf-8", "ignore").strip()
            raise TtsError(f"系统内置语音合成失败：{err or '未知原因'}")
        with open(out_path, "rb") as fh:
            data = fh.read()
        if not data:
            raise TtsError("系统内置语音合成失败：音频内容为空")
        return data
    except TtsError:
        raise
    except subprocess.TimeoutExpired:
        raise TtsError("系统内置语音合成超时")
    except Exception as exc:
        raise TtsError(f"系统内置语音合成失败：{exc}")
    finally:
        for path in (text_path, out_path):
            if path:
                try:
                    os.remove(path)
                except OSError:
                    pass


def _synthesize_win(text: str, voice: str, rate: int) -> bytes:
    tmpdir = tempfile.mkdtemp(prefix="cat_tts_")
    try:
        text_path = os.path.join(tmpdir, "text.txt")
        out_path = os.path.join(tmpdir, "out.wav")
        with open(text_path, "w", encoding="utf-8") as fh:
            fh.write(text)
        script = (
            "Add-Type -AssemblyName System.Speech;"
            "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer;"
            f"$s.Rate = {_win_rate(rate)};"
            "$s.SetOutputToWaveFile($env:TTS_OUT);"
            "$s.Speak([IO.File]::ReadAllText($env:TTS_TEXT, [Text.Encoding]::UTF8));"
            "$s.Dispose()"
        )
        env = dict(os.environ, TTS_TEXT=text_path, TTS_OUT=out_path)
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True, timeout=TIMEOUT_SECONDS, env=env,
            creationflags=flags,
        )
        if proc.returncode != 0:
            err = (proc.stderr or b"").decode("utf-8", "ignore").strip()
            raise TtsError(f"系统内置语音合成失败：{err or '未知原因'}")
        with open(out_path, "rb") as fh:
            data = fh.read()
        if not data:
            raise TtsError("系统内置语音合成失败：音频内容为空")
        return data
    except TtsError:
        raise
    except subprocess.TimeoutExpired:
        raise TtsError("系统内置语音合成超时")
    except Exception as exc:
        raise TtsError(f"系统内置语音合成失败：{exc}")
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def synthesize(text: str, voice: str, rate: int) -> bytes:
    """合成语音，返回 WAV 字节。失败抛出 TtsError（消息可直接展示）。"""
    voice = voice or default_voice()
    if IS_MAC:
        return _synthesize_mac(text, voice, rate)
    if IS_WIN:
        return _synthesize_win(text, voice, rate)
    raise TtsError("当前平台不支持系统内置语音")
