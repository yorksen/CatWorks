#!/usr/bin/env python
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
"""capabilities.py — 视频模型能力画像与规格归一

职责单一：把「模型名 → 支持哪些生成方式 / 参考素材上限 / 时长与分辨率范围」
集中于一张表；实测校准只改 _PROFILES，不改工具逻辑。

适配顺序：语义能力缺失 → 拒绝；仅规格超限 → 就近降级并告知；未知模型 → 保守画像；
任何情况下都不擅自切换用户配置的模型。
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class VideoProfile:
    tasks: frozenset          # {"t2v","first_frame","last_frame","reference","audio"} 子集
    ref_images_max: int       # 参考图上限；0 表示不支持
    audio_input: bool         # 是否支持音频参考
    duration_min: int         # 秒
    duration_max: int
    duration_step: int        # 档位步进；5 表示只接受 5/10/15…
    resolutions: tuple        # 按能力由低到高
    ratios: tuple             # 首帧/首尾帧模式不使用该值
    image_input: str          # "url_data" | "url"
    audio_max_seconds: int = 0  # 参考音频单段时长上限（秒）；0 表示不支持音频输入
    # 首帧/尾帧与参考音频是否互斥（wan3.0 服务端限制：media 中
    # first_frame 只能与 last_frame 共存，不能再带 reference_audio）
    keyframe_audio_exclusive: bool = False
    # 视频编辑 / 延长的输入视频限制；0 一律表示「不支持该能力 / 不限制」
    video_max_seconds: int = 0    # 输入视频单段最大时长（秒）
    video_max_bytes: int = 0      # 输入视频单文件最大字节数
    video_min_fps: int = 0        # 输入视频最低帧率
    video_max_edge: int = 0       # 输入视频单边最大像素
    video_max_aspect: int = 0     # 输入视频最大长宽比（整数分母，8 表示 ≤8:1）


_BASE_TASKS = frozenset({"t2v", "first_frame"})

_PROFILES = (
    # 模型名前缀 → 画像（首版内置，数值待实测校准）
    ("wan3.0-video", VideoProfile(
        tasks=frozenset({"t2v", "first_frame", "last_frame", "reference", "audio",
                         "video_edit", "video_extend"}),
        ref_images_max=10, audio_input=True,
        duration_min=2, duration_max=15, duration_step=1,
        resolutions=("720P", "1080P"),
        ratios=("16:9", "9:16", "1:1"),
        image_input="url_data",
        audio_max_seconds=15,
        keyframe_audio_exclusive=True,
        video_max_seconds=15,
        video_max_bytes=100 * 1024 * 1024,
        video_min_fps=16,
        video_max_edge=4096,
        video_max_aspect=8,
    )),
    ("wan2.7-", VideoProfile(
        tasks=_BASE_TASKS, ref_images_max=0, audio_input=False,
        duration_min=5, duration_max=10, duration_step=5,
        resolutions=("480P", "720P", "1080P"),
        ratios=("16:9", "9:16", "1:1"), image_input="url_data",
    )),
    ("wan2.6-", VideoProfile(
        tasks=_BASE_TASKS, ref_images_max=0, audio_input=False,
        duration_min=5, duration_max=10, duration_step=5,
        resolutions=("480P", "720P", "1080P"),
        ratios=("16:9", "9:16", "1:1"), image_input="url_data",
    )),
    ("wan2.5-", VideoProfile(
        tasks=_BASE_TASKS, ref_images_max=0, audio_input=False,
        duration_min=5, duration_max=10, duration_step=5,
        resolutions=("480P", "720P", "1080P"),
        ratios=("16:9", "9:16", "1:1"), image_input="url_data",
    )),
    ("wan2.2-", VideoProfile(
        tasks=_BASE_TASKS, ref_images_max=0, audio_input=False,
        duration_min=5, duration_max=5, duration_step=5,
        resolutions=("480P", "720P"),
        ratios=("16:9", "9:16", "1:1"), image_input="url_data",
    )),
    ("wan2.1-", VideoProfile(
        tasks=_BASE_TASKS, ref_images_max=0, audio_input=False,
        duration_min=5, duration_max=5, duration_step=5,
        resolutions=("480P", "720P"),
        ratios=("16:9", "9:16", "1:1"), image_input="url_data",
    )),
    ("happyhorse-", VideoProfile(
        tasks=frozenset({"t2v"}), ref_images_max=0, audio_input=False,
        duration_min=5, duration_max=5, duration_step=5,
        resolutions=("720P",),
        ratios=("16:9", "9:16", "1:1"), image_input="url_data",
    )),
)

# 未知模型的保守画像：只允许文生视频与首帧
_UNKNOWN_PROFILE = VideoProfile(
    tasks=frozenset({"t2v", "first_frame"}), ref_images_max=0, audio_input=False,
    duration_min=5, duration_max=5, duration_step=5,
    resolutions=("720P",),
    ratios=("16:9", "9:16", "1:1"), image_input="url_data",
)

# 名称含 kf2v 的模型显式支持首尾帧
_KF2V_TASKS = frozenset({"t2v", "first_frame", "last_frame"})


def profile_for(model):
    """按模型名前缀匹配画像；未命中返回未知模型保守画像。"""
    low = (model or "").lower()
    for prefix, profile in _PROFILES:
        if low.startswith(prefix):
            return profile
    return _UNKNOWN_PROFILE


def nearest_duration(profile, duration):
    """把时长归一为模型支持的最近档位，返回 (最终秒数, 降级说明或 None)。"""
    if not duration:
        return 0, None
    value = int(duration)
    low = profile.duration_min
    high = profile.duration_max
    step = max(1, profile.duration_step)
    # 先夹到范围，再按步进取最近档（步进相对 low 计算）
    value = max(low, min(high, value))
    offset = (value - low) % step
    if offset < step / 2:
        snapped = value - offset
    else:
        snapped = value + (step - offset)
        if snapped > high:
            snapped = high if (high - low) % step == 0 else low + ((high - low) // step) * step
    snapped = max(low, min(high, snapped))
    if snapped != int(duration):
        return snapped, f"时长 {duration} 秒不受支持，已改为 {snapped} 秒"
    return snapped, None


# 编辑 / 延长专用时长范围：下限固定 2 秒，上限受「输入时长 + 输出 ≤ 30 秒」约束
EDIT_DURATION_MIN = 2
EDIT_DURATION_MAX = 30


def max_edit_duration(source_seconds=0):
    """编辑 / 延长单次输出上限：min(30, 30 - 源视频时长)，且不低于 2 秒。"""
    rest = EDIT_DURATION_MAX - int(float(source_seconds or 0))
    return max(EDIT_DURATION_MIN, min(EDIT_DURATION_MAX, rest))


def nearest_edit_duration(duration, source_seconds=0):
    """把编辑 / 延长的输出时长限制在 [2, min(30, 30-源视频时长)]，返回 (秒数, 降级说明)。"""
    value = int(duration)
    low = EDIT_DURATION_MIN
    high = max_edit_duration(source_seconds)
    if value < low:
        return low, f"时长 {duration} 秒不受支持，已改为 {low} 秒"
    if value > high:
        source = round(float(source_seconds or 0), 2)
        return high, (f"时长 {duration} 秒超过编辑/延长上限（输入 {source} 秒 + "
                      f"输出不超过 {EDIT_DURATION_MAX} 秒），已改为 {high} 秒")
    return value, None


def nearest_resolution(profile, resolution):
    """分辨率取不高于请求值的最高支持档；无更低档时取最低档。"""
    text = (resolution or "").strip().upper()
    if not text:
        return "", None
    if text in profile.resolutions:
        return text, None
    lower = [r for r in profile.resolutions if _rank(r) <= _rank(text)]
    chosen = lower[-1] if lower else profile.resolutions[0]
    return chosen, f"分辨率 {text} 不受支持，已改为 {chosen}"


def nearest_ratio(profile, ratio):
    """不支持的画幅改用模型首个支持画幅。"""
    text = (ratio or "").strip()
    if not text:
        return "", None
    if text in profile.ratios:
        return text, None
    chosen = profile.ratios[0]
    return chosen, f"画幅 {text} 不受支持，已改为 {chosen}"


# 分辨率档位量化规则：数字越大越清晰，且"不高于请求值"按 P 数比较
_LEVEL = {"480P": 480, "720P": 720, "1080P": 1080, "2K": 1440, "4K": 2160}


def _rank(resolution):
    return _LEVEL.get(resolution, 0)
