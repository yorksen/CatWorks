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
"""语音阅读音色清单（静态部分）。

本模块不导入配置模块，供 app_config 的校验逻辑与各引擎共用。
"""

# 引擎取值
TTS_ENGINES = ("edge", "qwen", "system")

# Edge 在线语音：常用中文音色（id 为 edge-tts 的 ShortName）
EDGE_VOICES = (
    ("zh-CN-XiaoxiaoNeural", "晓晓（女声·普通话）"),
    ("zh-CN-XiaoyiNeural", "晓伊（女声·普通话）"),
    ("zh-CN-YunxiNeural", "云希（男声·普通话）"),
    ("zh-CN-YunjianNeural", "云健（男声·普通话）"),
    ("zh-CN-YunyangNeural", "云扬（男声·普通话）"),
    ("zh-CN-liaoning-XiaobeiNeural", "晓北（女声·东北话）"),
    ("zh-TW-HsiaoChenNeural", "曉臻（女声·台湾）"),
    ("zh-HK-HiuMaanNeural", "曉曼（女声·粤语）"),
)

# qwen3-tts-flash：DashScope 内置音色
QWEN_VOICES = (
    ("Cherry", "芊悦（女声）"),
    ("Serena", "苏瑶（女声）"),
    ("Ethan", "晨煦（男声）"),
    ("Chelsie", "千雪（女声）"),
    ("Dylan", "晓东（男声·北京）"),
)

# 系统内置语音兜底项：枚举失败时至少保证一项
SYSTEM_FALLBACK_VOICES = {
    "darwin": (("Tingting", "Tingting（女声·普通话）"),),
    "win32": (("Microsoft Huihui Desktop", "Microsoft Huihui Desktop（女声·普通话）"),),
}
SYSTEM_FALLBACK_VOICES_DEFAULT = SYSTEM_FALLBACK_VOICES["darwin"]


def default_voice(engine: str, platform: str = "") -> str:
    """返回指定引擎的默认音色 id。"""
    if engine == "qwen":
        return "Cherry"
    if engine == "system":
        fallback = SYSTEM_FALLBACK_VOICES.get(platform, SYSTEM_FALLBACK_VOICES_DEFAULT)
        return fallback[0][0]
    return "zh-CN-XiaoxiaoNeural"


def static_voices(engine: str) -> list:
    """返回 Edge / qwen 的静态音色清单（[{"id","label"}]）。"""
    if engine == "edge":
        return [{"id": i, "label": l} for i, l in EDGE_VOICES]
    if engine == "qwen":
        return [{"id": i, "label": l} for i, l in QWEN_VOICES]
    return []


def voice_ids(engine: str) -> tuple:
    """返回可用于校验的音色 id（system 为内置兜底项）。"""
    if engine == "edge":
        return tuple(i for i, _ in EDGE_VOICES)
    if engine == "qwen":
        return tuple(i for i, _ in QWEN_VOICES)
    return tuple(i for i, _ in SYSTEM_FALLBACK_VOICES_DEFAULT)
