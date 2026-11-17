"""Edge 在线语音引擎（edge-tts）。"""

import asyncio

from sources.tts import TtsError
from sources.tts.voices import static_voices

# 单次合成超时（秒）
TIMEOUT_SECONDS = 60


def list_voices() -> list:
    """Edge 在线语音的静态中文音色清单。"""
    return static_voices("edge")


async def _collect(text: str, voice: str, rate: int) -> bytes:
    import edge_tts  # 延迟导入：未安装时不阻塞其他功能

    communicate = edge_tts.Communicate(text, voice, rate=f"{rate:+d}%")
    buf = bytearray()
    async for chunk in communicate.stream():
        if chunk.get("type") == "audio" and chunk.get("data"):
            buf.extend(chunk["data"])
    return bytes(buf)


def _run(coro):
    """在独立事件循环中执行协程（WebUI 为多线程模型，当前线程无运行中的循环）。"""
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def synthesize(text: str, voice: str, rate: int) -> bytes:
    """合成语音，返回 MP3 字节。失败抛出 TtsError（消息可直接展示）。"""
    try:
        data = _run(asyncio.wait_for(_collect(text, voice, rate), TIMEOUT_SECONDS))
    except asyncio.TimeoutError:
        raise TtsError("连接 Edge 语音服务超时，请检查网络后重试")
    except ImportError:
        raise TtsError("缺少 edge-tts 依赖，请重新安装应用")
    except Exception as exc:  # 第三方库异常类型不稳定，按文案归类
        msg = str(exc) or exc.__class__.__name__
        low = msg.lower()
        if "403" in low or "401" in low or "unauthorized" in low or "forbidden" in low:
            raise TtsError(f"Edge 语音服务拒绝访问：{msg}")
        if any(k in low for k in ("connection", "network", "timeout", "ssl", "dns",
                                  "getaddrinfo", "proxy", "resolve")):
            raise TtsError(f"网络连接失败：{msg}")
        raise TtsError(f"Edge 语音合成失败：{msg}")
    if not data:
        raise TtsError("Edge 语音合成失败：未返回音频")
    return data
