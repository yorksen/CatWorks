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
"""resize.py — 视频改分辨率（纯插值放大）

职责单一：把「按目标档位计算输出尺寸 → lanczos 高精度放大 → 音轨透传 →
产物校验」封装成同步语义，供 video/tools.py 的 resize_video 工具调用。

与 upscale.py 的区别：本模块不接任何 AI 模型、不依赖 ComfyUI，只做尺寸重采样。
放大本身不产生新细节，因此画质取决于重采样精度与编码损失，命令拼装复用
sources/mediaops/ffmpeg.py 的 scale_video（lanczos + CRF 12 + bt709 + tbn 12288），
保证产物与超分产物流签名一致，可与超分片段无损拼接。

约定：只处理本地视频文件，不接受公网 URL；失败抛 ResizeError（中文文案）。
"""

from pathlib import Path

from sources.mediaops import ffmpeg as media_ffmpeg

# 输入格式与超分工具保持一致
VIDEO_SUFFIXES = (".mp4", ".mov", ".webm", ".mkv")
# 与 video_io.MAX_VIDEO_BYTES / upscale.MAX_INPUT_BYTES 保持一致：单文件 1GB
MAX_INPUT_BYTES = 1024 * 1024 * 1024
# 目标档位与超分工具完全对齐：只支持 720P / 1080P
TARGETS = ("720P", "1080P")
_TARGET_SHORT_EDGE = {"720P": 720, "1080P": 1080}
# 时长校验容差：允许约 1 帧误差（24fps 约 0.042 秒）再留抖动量
DURATION_TOLERANCE = 0.25
# 帧率校验容差（容器里的 r_frame_rate 可能是 24000/1001 这类非整数）
FPS_TOLERANCE = 0.05


class ResizeError(RuntimeError):
    """视频改分辨率失败（中文信息，可直接返回给模型/用户）。"""


def _round_even(value):
    """四舍五入到最近的偶数，保证编码器可接受的宽高。"""
    return int(round(float(value) / 2.0) * 2)


def plan_resize(width, height, target):
    """按目标档位计算输出尺寸，返回 (宽, 高, 错误文案)。

    - 720P = 短边 720，1080P = 短边 1080，竖屏按宽度（短边）计算；
    - 长边按短边比例缩放并偶数对齐，保持原画幅，不强行拉伸成 1920x1080；
    - 源短边已达到或超过目标档位时报错：本工具只放大，不做缩小。
    """
    name = str(target or "").strip().upper()
    if name not in _TARGET_SHORT_EDGE:
        return 0, 0, "错误：目标分辨率仅支持 720P / 1080P。"
    try:
        w, h = int(width), int(height)
    except (TypeError, ValueError):
        return 0, 0, "错误：无法读取视频分辨率。"
    if w <= 0 or h <= 0:
        return 0, 0, "错误：无法读取视频分辨率。"
    short, long_side = min(w, h), max(w, h)
    target_short = _TARGET_SHORT_EDGE[name]
    if short >= target_short:
        return 0, 0, (f"错误：源视频短边已是 {short}，不低于目标档位 {name}，"
                      "本工具不做缩小。")
    target_long = max(2, _round_even(target_short * long_side / short))
    if w <= h:
        return target_short, target_long, None
    return target_long, target_short, None


def resize_video(source_path, out_path, *, out_width, out_height,
                 total_frames=0, on_percent=None, timeout=3600):
    """把源视频放大到指定尺寸并写到 out_path（半成品清理由调用方负责）。"""
    try:
        media_ffmpeg.scale_video(
            source_path, out_path, out_width, out_height,
            total_frames=total_frames, on_percent=on_percent, timeout=timeout)
    except media_ffmpeg.FFmpegError as e:
        raise ResizeError(str(e)) from e


def verify_output(source_path, out_path, source_info, expected_width,
                  expected_height):
    """校验放大产物，返回 (产物信息 dict, 错误文案)。

    校验项与验收标准一一对应：分辨率必须与预期完全一致、帧率与时长不能偏离源、
    源有音轨时产物音轨必须是原样透传（编码 / 采样率 / 声道一致）。
    """
    try:
        info = media_ffmpeg.probe_video_info(out_path)
    except media_ffmpeg.FFmpegError as e:
        return None, f"错误：放大结果无法读取：{e}"
    out_w, out_h = info.get("width"), info.get("height")
    if (out_w, out_h) != (expected_width, expected_height):
        return None, (f"错误：放大结果校验未通过（期望 {expected_width}x"
                      f"{expected_height}，实际 {out_w}x{out_h}）。")

    src_seconds = float(source_info.get("duration") or 0)
    out_seconds = float(info.get("duration") or 0)
    if src_seconds > 0 and abs(out_seconds - src_seconds) > DURATION_TOLERANCE:
        return None, (f"错误：放大结果时长校验未通过（源 {src_seconds:.2f} 秒，"
                      f"产物 {out_seconds:.2f} 秒）。")

    src_fps = source_info.get("fps")
    out_fps = info.get("fps")
    if src_fps and out_fps and abs(float(out_fps) - float(src_fps)) > FPS_TOLERANCE:
        return None, (f"错误：放大结果帧率校验未通过（源 {src_fps:g}fps，"
                      f"产物 {out_fps:g}fps）。")

    has_audio = bool(source_info.get("audio_streams"))
    if has_audio:
        try:
            _, src_audio = media_ffmpeg.probe_stream_signature(source_path)
            _, out_audio = media_ffmpeg.probe_stream_signature(out_path)
        except media_ffmpeg.FFmpegError as e:
            return None, f"错误：放大结果音轨校验失败：{e}"
        if out_audio is None or out_audio != src_audio:
            return None, "错误：放大结果音轨校验未通过（应为源音轨原样透传）。"

    return {
        "width": out_w,
        "height": out_h,
        "duration": out_seconds,
        "fps": out_fps,
        "has_audio": has_audio,
    }, None


def output_size_bytes(out_path):
    """产物大小（字节）；读取失败返回 0，不影响结果返回。"""
    try:
        return Path(out_path).stat().st_size
    except OSError:
        return 0
