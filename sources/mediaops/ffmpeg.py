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
"""ffmpeg.py — ffmpeg/ffprobe 子进程封装（切分、提帧、合并、时长探测）

职责单一：所有音视频编解码操作都通过 imageio-ffmpeg 自带的静态二进制执行，
不要求用户额外安装 ffmpeg；本模块只负责命令拼装、错误归一与半成品清理。
"""

import re
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

_DURATION_RE = re.compile(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)")
_BITRATE_RE = re.compile(r"bitrate:\s*(\d+)\s*kb/s")
# 分辨率：紧跟像素格式之后，前面必有逗号（如「…, yuv420p, 320x240 [SAR…」）；
# 用前置逗号排除流索引 [0x1]、fourcc 0x31637661 等含 x 的伪匹配。
_RESOLUTION_RE = re.compile(r",\s*(\d+)x(\d+)")
_FPS_RE = re.compile(r"(\d+(?:\.\d+)?)\s*fps")
# 音频流：编码名（去掉括号里的 fourcc 说明）、采样率、声道布局（紧跟 Hz 之后）
_AUDIO_CODEC_RE = re.compile(r"Audio:\s*([^,]+)")
_SAMPLE_RATE_RE = re.compile(r"(\d+)\s*Hz")
_CHANNEL_LAYOUT_RE = re.compile(r"\d+\s*Hz,\s*([^,]+)")
# 视频流：编码名、像素格式（fourcc 之后、分辨率之前的 token）、时间基 tbn；
# 用于判断多段 concat -c copy 是否兼容（采样率/声道/分辨率/帧率/像素格式/时间基任一不一致都会让
# -c copy 静默产出在拼接处解码失败的损坏文件，必须主动检出后跳过重编码）。
_VIDEO_CODEC_RE = re.compile(r"Video:\s*([a-zA-Z0-9_]+)")
_PIX_FMT_RE = re.compile(r"0x[0-9a-fA-F]+\),\s*([a-zA-Z0-9_]+)")
_TBN_RE = re.compile(r"(\d+)\s*tbn")

# 常见声道布局 → 声道数；未知布局只显示名称，不猜数量
_CHANNEL_COUNTS = {"mono": 1, "stereo": 2, "quad": 4, "5.1": 6, "7.1": 8}


class FFmpegError(RuntimeError):
    """ffmpeg 执行失败（消息为中文可读原因）。"""


def ffmpeg_exe():
    """返回 imageio-ffmpeg 自带的 ffmpeg 可执行文件路径。"""
    try:
        import imageio_ffmpeg
    except Exception as e:
        raise FFmpegError(f"缺少 imageio-ffmpeg 依赖，无法处理音视频：{type(e).__name__}: {e}")
    try:
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception as e:
        raise FFmpegError(f"未找到可用的 ffmpeg 二进制：{type(e).__name__}: {e}")


def _subprocess_kwargs():
    kwargs = {}
    if sys.platform == "win32":
        # 打包后的桌面应用不弹黑色控制台窗口
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return kwargs


# 运行中的 ffmpeg 子进程注册表：id(proc) → {"proc": Popen, "owner": 会话 ID}。
# owner 取自 agent_context 的当前会话，用于用户停止时按会话精确终止，
# 避免误杀其他会话正在跑的 ffmpeg。
_PROCS_LOCK = threading.Lock()
_PROCS = {}
# 被外部取消的进程 id：_run 收尾时据此抛出「已被用户停止」，与普通失败区分
_CANCELLED = set()


def _current_owner():
    """当前工具调用所属会话 ID；非问答上下文（资产接口等）返回 None。"""
    try:
        from sources.agents.agent_context import _get_session_id
        return _get_session_id()
    except Exception:
        return None


def _kill_procs(keys):
    """终止指定进程并返回成功终止数量；单个进程异常不影响其余。"""
    n = 0
    for k in keys:
        with _PROCS_LOCK:
            entry = _PROCS.get(k)
        if not entry:
            continue
        try:
            entry["proc"].kill()
            n += 1
        except Exception:
            pass
    return n


def cancel_session(sid):
    """终止会话 sid 正在运行的 ffmpeg 子进程，返回终止数量。幂等。

    owner 未知（None，例如在后台线程启动、拿不到会话上下文）的进程也一并终止：
    宁可多停，也不留后台 ffmpeg 继续占用 CPU。
    """
    if not sid:
        return 0
    with _PROCS_LOCK:
        keys = [k for k, v in _PROCS.items()
                if v.get("owner") in (sid, None)]
        _CANCELLED.update(keys)
    return _kill_procs(keys)


def cancel_all():
    """终止所有运行中的 ffmpeg（会话未知时的兜底），返回终止数量。"""
    with _PROCS_LOCK:
        keys = list(_PROCS)
        _CANCELLED.update(keys)
    return _kill_procs(keys)


def _run(args, timeout=600):
    """执行 ffmpeg，返回 (returncode, stdout+stderr)。

    用 Popen 保留进程句柄并登记到 _PROCS：前端「停止」时可通过 cancel_session
    真正终止后台 ffmpeg（subprocess.run 拿不到句柄，停止后进程仍会继续跑）。
    超时或被取消时先杀进程再收尾，避免孤儿进程继续占用 CPU。
    """
    cmd = [ffmpeg_exe(), "-nostdin", "-hide_banner"] + list(args)
    try:
        proc = subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            **(_subprocess_kwargs()))
    except FileNotFoundError as e:
        raise FFmpegError(f"无法启动 ffmpeg：{e}")
    key = id(proc)
    with _PROCS_LOCK:
        _PROCS[key] = {"proc": proc, "owner": _current_owner()}
    cancelled = False
    try:
        try:
            out, _ = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            try:
                proc.communicate(timeout=5)
            except Exception:
                pass
            raise FFmpegError("ffmpeg 处理超时。")
    finally:
        with _PROCS_LOCK:
            _PROCS.pop(key, None)
            cancelled = key in _CANCELLED
            _CANCELLED.discard(key)
    if cancelled:
        raise FFmpegError("ffmpeg 执行已被用户停止。")
    return proc.returncode, (out or b"").decode("utf-8", errors="replace")


def _last_error_line(text):
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    return lines[-1] if lines else "未知错误"


def _unlink_quietly(path):
    try:
        Path(path).unlink()
    except OSError:
        pass


def probe_video_info(path):
    """读取视频元信息：时长、分辨率、帧率、码率、估算总帧数。

    基于 ffmpeg -i 的 stderr 解析（imageio-ffmpeg 不带 ffprobe）。
    解析失败的字段返回 None；总帧数 = round(时长 × 帧率)，无法计算时为 None。
    时长缺失时抛 FFmpegError（其余字段缺失不抛错，逐项返回 None）。
    """
    code, out = _run(["-i", str(path)], timeout=60)
    info = {"duration": None, "width": None, "height": None,
            "fps": None, "bitrate_kbps": None, "total_frames_estimated": None,
            "video_streams": 0, "audio_streams": 0}

    match = _DURATION_RE.search(out)
    if match:
        hours, minutes, seconds = match.groups()
        info["duration"] = int(hours) * 3600 + int(minutes) * 60 + float(seconds)

    bm = _BITRATE_RE.search(out)
    if bm:
        info["bitrate_kbps"] = int(bm.group(1))

    # 只统计真实 Stream 行，避免把容器标题或附带的描述文字误算为流
    stream_lines = [line for line in out.splitlines() if "Stream" in line]
    video_lines = [line for line in stream_lines if "Video:" in line]
    info["video_streams"] = len(video_lines)
    info["audio_streams"] = sum("Audio:" in line for line in stream_lines)

    # 找到视频流行再在其中解析分辨率与帧率，避免误匹配音频流或其他 x 分隔符
    video_line = video_lines[0] if video_lines else None
    if video_line:
        rm = _RESOLUTION_RE.search(video_line)
        if rm:
            info["width"] = int(rm.group(1))
            info["height"] = int(rm.group(2))
        fm = _FPS_RE.search(video_line)
        if fm:
            info["fps"] = float(fm.group(1))

    if info["duration"] is not None and info["fps"] is not None:
        info["total_frames_estimated"] = round(info["duration"] * info["fps"])

    if info["duration"] is None:
        raise FFmpegError(f"无法读取视频信息：{_last_error_line(out)}")
    return info


def probe_audio_info(path):
    """读取音频元信息：时长、编码、采样率、声道布局与声道数、码率。

    与 probe_video_info 同源（解析 ffmpeg -i 的 stderr，imageio-ffmpeg 不带 ffprobe）。
    解析失败的字段返回 None；时长缺失时抛 FFmpegError。
    """
    code, out = _run(["-i", str(path)], timeout=60)
    info = {"duration": None, "codec": None, "sample_rate": None,
            "channel_layout": None, "channels": None, "bitrate_kbps": None,
            "audio_streams": 0}

    match = _DURATION_RE.search(out)
    if match:
        hours, minutes, seconds = match.groups()
        info["duration"] = int(hours) * 3600 + int(minutes) * 60 + float(seconds)

    bm = _BITRATE_RE.search(out)
    if bm:
        info["bitrate_kbps"] = int(bm.group(1))

    # 定位音频流行再解析，避免误匹配视频流的帧率/分辨率
    audio_lines = [line for line in out.splitlines()
                   if "Stream" in line and "Audio:" in line]
    info["audio_streams"] = len(audio_lines)
    audio_line = audio_lines[0] if audio_lines else None
    if audio_line:
        cm = _AUDIO_CODEC_RE.search(audio_line)
        if cm:
            info["codec"] = re.sub(r"\s*\(.*", "", cm.group(1)).strip()
        sm = _SAMPLE_RATE_RE.search(audio_line)
        if sm:
            info["sample_rate"] = int(sm.group(1))
        lm = _CHANNEL_LAYOUT_RE.search(audio_line)
        if lm:
            layout = lm.group(1).strip()
            info["channel_layout"] = layout
            info["channels"] = _CHANNEL_COUNTS.get(layout.split("(")[0])

    if info["duration"] is None:
        raise FFmpegError(f"无法读取音频信息：{_last_error_line(out)}")
    return info


def probe_stream_signature(path):
    """运行一次 ffmpeg -i，返回用于判断多段 concat -c copy 兼容性的流签名。

    返回 (video_sig, audio_sig)：
      - video_sig = (codec, width, height, fps, pix_fmt, tbn)，无视频流时为 None
      - audio_sig = (codec, sample_rate, channels)，无音轨时为 None
    各片段签名完全一致（含 None 对称，如全部无音轨）才允许走 -c copy 无损拼接；
    任一字段不一致（最常见为音频采样率不同）都必须跳过重编码，否则 -c copy 会
    静默产出在拼接处解码失败、播放卡住的损坏文件（如 AAC 44100Hz 与 32000Hz 混拼）。
    解析不到的字段置 None：None 与具体值不等即视为不一致，保守走重编码。
    探测失败（无视频流等）抛 FFmpegError，由调用方决定降级策略。
    """
    code, out = _run(["-i", str(path)], timeout=60)
    stream_lines = [ln for ln in out.splitlines() if "Stream" in ln]
    video_lines = [ln for ln in stream_lines if "Video:" in ln]
    audio_lines = [ln for ln in stream_lines if "Audio:" in ln]

    video_sig = None
    if video_lines:
        vln = video_lines[0]
        cm = _VIDEO_CODEC_RE.search(vln)
        rm = _RESOLUTION_RE.search(vln)
        fm = _FPS_RE.search(vln)
        pm = _PIX_FMT_RE.search(vln)
        tm = _TBN_RE.search(vln)
        video_sig = (
            cm.group(1) if cm else None,
            int(rm.group(1)) if rm else None,
            int(rm.group(2)) if rm else None,
            float(fm.group(1)) if fm else None,
            pm.group(1) if pm else None,
            int(tm.group(1)) if tm else None,
        )
    if video_sig is None:
        raise FFmpegError(f"无法读取视频流信息：{_last_error_line(out)}")

    audio_sig = None
    if audio_lines:
        aln = audio_lines[0]
        cm = _AUDIO_CODEC_RE.search(aln)
        codec = re.sub(r"\s*\(.*", "", cm.group(1)).strip() if cm else None
        sm = _SAMPLE_RATE_RE.search(aln)
        lm = _CHANNEL_LAYOUT_RE.search(aln)
        channels = (_CHANNEL_COUNTS.get(lm.group(1).strip().split("(")[0])
                    if lm else None)
        audio_sig = (
            codec,
            int(sm.group(1)) if sm else None,
            channels,
        )
    return video_sig, audio_sig


def probe_duration(path):
    """读取媒体时长（秒）；读取失败抛 FFmpegError。"""
    info = probe_video_info(path)
    total = info["duration"]
    if total <= 0:
        raise FFmpegError("媒体时长为 0 或无法解码。")
    return total


def extract_frame(src, out_png, which="first", at_seconds=None, frame_index=None):
    """提取视频帧为 PNG；失败时删除半成品并抛 FFmpegError。

    优先级：at_seconds > frame_index > which(last/first)。
    - at_seconds：提取指定秒数的帧，先用 -ss 前置快速定位，失败回退 -ss 后置精确模式；
    - frame_index：提取指定序号（0-based）的帧，走 select=eq(n\\,N)；
    - which="last"：从末尾前 0.2 秒取最后一帧（兼容绝大多数容器）；
    - which="first"（默认）：取第一帧。
    """
    out_png = Path(out_png)
    out_png.parent.mkdir(parents=True, exist_ok=True)

    if at_seconds is not None:
        t = float(at_seconds)
        # 快速模式：-ss 放 -i 前，索引层定位快但起点可能有误差
        args = ["-y", "-ss", f"{t:.3f}", "-i", str(src), "-frames:v", "1", str(out_png)]
        code, out = _run(args, timeout=300)
        if code != 0 or not out_png.is_file():
            try:
                out_png.unlink()
            except OSError:
                pass
            # 回退精确模式：-ss 放 -i 后，逐帧解码到指定时间
            args = ["-y", "-i", str(src), "-ss", f"{t:.3f}", "-frames:v", "1", str(out_png)]
            code, out = _run(args, timeout=300)
        label = f"at:{t}s 帧"
    elif frame_index is not None:
        n = int(frame_index)
        args = ["-y", "-i", str(src), "-vf", f"select=eq(n\\,{n})",
                "-frames:v", "1", str(out_png)]
        code, out = _run(args, timeout=300)
        label = f"frame:{n} 帧"
    elif which == "last":
        # 从末尾前 0.2 秒开始取最后一帧，兼容绝大多数容器
        args = ["-y", "-sseof", "-0.2", "-i", str(src), "-frames:v", "1", str(out_png)]
        code, out = _run(args, timeout=300)
        label = "尾帧"
    else:
        args = ["-y", "-i", str(src), "-frames:v", "1", str(out_png)]
        code, out = _run(args, timeout=300)
        label = "首帧"

    if code != 0 or not out_png.is_file():
        try:
            out_png.unlink()
        except OSError:
            pass
        raise FFmpegError(f"视频{label}提取失败：{_last_error_line(out)}")
    return out_png


def _write_concat_list(paths, list_file):
    lines = []
    for p in paths:
        # concat demuxer 使用单引号包裹路径；路径内的单引号需转义
        text = Path(p).resolve().as_posix().replace("'", "'\\''")
        lines.append(f"file '{text}'")
    Path(list_file).write_text("\n".join(lines) + "\n", encoding="utf-8")


def _clip_time_range(start_second, duration):
    """校验并归一截取时间参数，返回 (start, dur)；非法抛 FFmpegError。"""
    try:
        start = float(start_second)
        dur = float(duration)
    except (TypeError, ValueError) as e:
        raise FFmpegError(f"起始时间或时长必须是数字秒：{e}")
    if start < 0:
        raise FFmpegError(f"起始时间不能为负数：{start_second}")
    if dur <= 0:
        raise FFmpegError(f"截取时长必须大于 0：{duration}")
    return start, dur


def clip_media(src, out_path, start_second, duration, audio_codec=""):
    """用流复制（-c copy）从媒体中截取指定时间段，速度快且无损。

    适合音频截取（音频帧粒度小，吸附误差约 20ms 可忽略）。视频请改用
    clip_video：流复制只能吸附到关键帧，视频起点与时长会明显偏离请求值。

    Args:
        src: 输入音视频路径
        out_path: 输出路径（后缀决定封装格式）
        start_second: 起始秒数（含）；可以是整数或小数
        duration: 截取时长（秒）；必须 > 0
        audio_codec: 可选。留空（默认）= 无损复制原音频流；
            传 "pcm_s16le" / "aac" 等则强制重编码音频轨

    Returns:
        输出文件 Path

    Raises:
        FFmpegError: 参数非法或 ffmpeg 执行失败；失败时清理半成品
    """
    start, dur = _clip_time_range(start_second, duration)

    src = Path(src)
    out_path = Path(out_path)
    if not src.is_file():
        raise FFmpegError(f"源文件不存在：{src}")
    out_path.parent.mkdir(parents=True, exist_ok=True)

    # -ss 放在 -i 之前让 ffmpeg 在索引层定位，速度快但输出会有起点误差；
    # 对参考音频截取这个误差可忽略（通常 < 0.1s），优先用快速模式
    args = ["-y", "-ss", f"{start:.3f}", "-i", str(src), "-t", f"{dur:.3f}"]
    if audio_codec:
        # 指定音频编码：视频轨 copy，音频轨重编码
        args += ["-c:v", "copy", "-c:a", audio_codec]
    else:
        args += ["-c", "copy"]
    args += ["-avoid_negative_ts", "make_zero", str(out_path)]
    code, out = _run(args, timeout=300)
    if code != 0 or not out_path.is_file():
        try:
            out_path.unlink()
        except OSError:
            pass
        raise FFmpegError(f"媒体截取失败：{_last_error_line(out)}")
    return out_path


def clip_video(src, out_path, start_second, duration, total_frames=0,
               on_percent=None):
    """精确截取视频片段：起点与时长按帧对齐，保留音频轨。

    视频轨重编码（libx264 veryfast crf20 yuv420p），因此可以从任意时间点起切，
    不会被关键帧吸附；音频轨优先无损复制，容器/编码不兼容时自动降级 aac。
    重编码耗时随片段长度线性增长，on_percent 非空时按已编码帧数回报百分比。

    Args:
        src: 输入视频路径
        out_path: 输出路径（mp4 / m4v）
        start_second: 起始秒数（含）；支持小数
        duration: 截取时长（秒）；必须 > 0
        total_frames: 片段总帧数；0 表示按源帧率与 duration 自动推算
        on_percent: 进度回调（0~99）

    Returns:
        输出文件 Path

    Raises:
        FFmpegError: 参数非法或 ffmpeg 执行失败；失败时清理半成品
    """
    start, dur = _clip_time_range(start_second, duration)

    src = Path(src)
    out_path = Path(out_path)
    if not src.is_file():
        raise FFmpegError(f"源文件不存在：{src}")
    out_path.parent.mkdir(parents=True, exist_ok=True)

    # 进度分母：截取时长换算的帧数，探测失败就不报百分比（只保留耗时行）
    if on_percent and total_frames <= 0:
        try:
            fps = float(probe_video_info(src).get("fps") or 0)
            if fps > 0:
                total_frames = max(1, int(round(dur * fps)))
        except FFmpegError:
            total_frames = 0

    # -ss 放在 -i 之前仍能精确起切：重编码时 accurate_seek 默认开启，
    # 会从关键帧解码并丢弃到目标位置。加 1e-6 秒避免请求恰好落在帧边界
    # 时因浮点取整退到前一帧。
    base = ["-y", "-ss", f"{start + 1e-6:.6f}", "-i", str(src), "-t", f"{dur:.3f}",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
            "-pix_fmt", "yuv420p", "-movflags", "+faststart"]
    # 音频先尝试无损复制（源常为 aac）；与容器不兼容时降级重编码
    attempts = (("copy",), ("aac", "-b:a", "192k"))
    last_error = ""
    for attempt in attempts:
        args = base + ["-c:a", *attempt, str(out_path)]
        try:
            code, out = _run_with_progress(
                args, total_frames=total_frames, on_percent=on_percent,
                timeout=1800)
        except FFmpegError:
            _unlink_quietly(out_path)
            raise
        if code == 0 and out_path.is_file():
            return out_path
        last_error = _last_error_line(out)
        _unlink_quietly(out_path)
    raise FFmpegError(f"视频截取失败：{last_error}")


# 输出后缀 → 音频编码参数（仅 -c:a 之后的参数；仅在无法无损复制或必须转码时使用）
_AUDIO_ENCODE_ARGS = {
    ".wav": ["pcm_s16le"],
    ".mp3": ["libmp3lame", "-b:a", "192k"],
}


def extract_audio(src, out_path, start_second, duration):
    """从视频中提取指定时间段的音频（丢弃视频轨），输出为独立音频文件。

    m4a 容器与源音频编码兼容时优先 `-c:a copy` 无损复制，不兼容自动降级 AAC 192k；
    wav 统一转 PCM，mp3 转 libmp3lame 192k，aac 统一转 AAC 192k。`-ss` 放在 `-i` 之前由索引层定位，
    音频帧粒度小，起点误差可忽略。

    Args:
        src: 输入视频路径
        out_path: 输出音频路径（后缀决定编码：.wav / .mp3 / .m4a / .aac）
        start_second: 起始秒数（含）；支持小数
        duration: 截取时长（秒）；0 表示从起点提取到结尾，正数表示指定长度

    Returns:
        输出文件 Path

    Raises:
        FFmpegError: 参数非法、视频无音频轨或 ffmpeg 执行失败；失败时清理半成品
    """
    try:
        start = float(start_second)
        dur = float(duration)
    except (TypeError, ValueError) as e:
        raise FFmpegError(f"起始时间或时长必须是数字秒：{e}")
    if start < 0:
        raise FFmpegError(f"起始时间不能为负数：{start_second}")
    if dur < 0:
        raise FFmpegError(f"提取时长不能为负数：{duration}")

    src = Path(src)
    out_path = Path(out_path)
    if not src.is_file():
        raise FFmpegError(f"源文件不存在：{src}")
    out_path.parent.mkdir(parents=True, exist_ok=True)

    suffix = out_path.suffix.lower()
    # 不加 -avoid_negative_ts make_zero：与「-ss 前置 + 流复制」同时使用时会把
    # 输出时长撑长（实测请求 1.5s 产出 2.51s），前置定位本身已重置时间戳
    base = ["-y", "-ss", f"{start:.3f}", "-i", str(src)]
    if dur > 0:
        base += ["-t", f"{dur:.3f}"]
    base += ["-map", "0:a:0", "-vn"]
    # 只有 m4a 容器能从流复制中读出正确时长；.aac（ADTS 裸流）复制后时长会被
    # 错误估算（实测 1.5s 读成 2.51s），统一转码
    if suffix == ".m4a":
        attempts = [["copy"], ["aac", "-b:a", "192k"]]
    else:
        attempts = [_AUDIO_ENCODE_ARGS.get(suffix, ["aac", "-b:a", "192k"])]

    last_error = ""
    for attempt in attempts:
        args = base + ["-c:a", *attempt, str(out_path)]
        code, out = _run(args, timeout=1800)
        if code == 0 and out_path.is_file():
            return out_path
        last_error = _last_error_line(out)
        try:
            out_path.unlink()
        except OSError:
            pass
        if "matches no streams" in out or "does not contain any stream" in out:
            raise FFmpegError("该视频没有音频轨，无法提取音频。")
    raise FFmpegError(f"音频提取失败：{last_error}")


def remove_audio(src, out_path):
    """无损复制第一条视频流并移除全部音轨，输出 MP4；失败不留半成品。"""
    src = Path(src)
    out_path = Path(out_path)
    if not src.is_file():
        raise FFmpegError(f"源视频不存在：{src}")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    args = ["-y", "-i", str(src), "-map", "0:v:0", "-an",
            "-c:v", "copy", "-movflags", "+faststart", str(out_path)]
    code, out = _run(args, timeout=1800)
    if code != 0 or not out_path.is_file():
        try:
            out_path.unlink()
        except OSError:
            pass
        raise FFmpegError(f"视频消音失败：{_last_error_line(out)}")
    return out_path


def replace_audio(src, audio_src, out_path):
    """复制源视频画面并用指定音频替换全部旧音轨，输出 MP4。

    新音频统一转 AAC 192k；音频较短时用 apad 在末尾补静音，再以源视频实际
    时长限制输出。音频较长时自然在视频结尾截断，不循环、不裁短画面。
    """
    src = Path(src)
    audio_src = Path(audio_src)
    out_path = Path(out_path)
    if not src.is_file():
        raise FFmpegError(f"源视频不存在：{src}")
    if not audio_src.is_file():
        raise FFmpegError(f"源音频不存在：{audio_src}")

    # 在创建输出目录/文件前完成双方可解码性校验。
    video_info = probe_video_info(src)
    if not video_info.get("video_streams"):
        raise FFmpegError("源文件没有视频流，无法替换音轨。")
    video_duration = float(video_info.get("duration") or 0)
    if video_duration <= 0:
        raise FFmpegError("源视频时长为 0 或无法解码。")
    audio_info = probe_audio_info(audio_src)
    if not audio_info.get("audio_streams"):
        raise FFmpegError("指定文件没有音频流，无法替换视频音轨。")
    if float(audio_info.get("duration") or 0) <= 0:
        raise FFmpegError("源音频时长为 0 或无法解码。")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    args = ["-y", "-i", str(src), "-i", str(audio_src),
            "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy",
            "-af", "apad", "-c:a", "aac", "-b:a", "192k",
            "-t", f"{video_duration:.3f}", "-movflags", "+faststart", str(out_path)]
    code, out = _run(args, timeout=1800)
    if code != 0 or not out_path.is_file():
        try:
            out_path.unlink()
        except OSError:
            pass
        raise FFmpegError(f"视频音轨替换失败：{_last_error_line(out)}")
    return out_path


def merge_videos(paths, out_path, on_percent=None):
    """按给定顺序合并视频；流参数完全一致时 -c copy 无损拼接，否则统一重编码。

    合并前先用 probe_stream_signature 比对各片段的视频/音频流参数：只有全部一致
    （含无音轨对称，如所有片段都没有音轨）才走 -c copy。采样率、声道、分辨率、
    帧率、像素格式、时间基任一不一致时，-c copy 虽可能退出码为 0，却会在拼接处
    留下解码失败的损坏流，导致播放器在拼接点卡住（如 AAC 44100Hz 与 32000Hz 混
    拼），因此必须主动跳过重编码；copy 尝试本身失败时同样降级重编码。重编码强制
    统一音频为 AAC 44100Hz 立体声，保证拼接处参数连续、成片可正常播放。
    on_percent 非空时按已处理帧数回报百分比（copy 与重编码两条路径都汇报）。
    返回 True 表示发生了重编码；失败抛 FFmpegError（不留半成品）。
    """
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    # 进度分母：各片段估算帧数之和（探测失败则该片段不计入，进度会偏快但仍单调）
    total_frames = 0
    if on_percent:
        for p in paths:
            try:
                total_frames += int(probe_video_info(p).get("total_frames_estimated") or 0)
            except FFmpegError:
                pass

    # 探测所有片段的流签名，判断能否安全 -c copy；任一探测失败就保守走重编码，
    # 由 ffmpeg 在重编码阶段给出最终的可读错误
    can_copy = False
    try:
        sigs = [probe_stream_signature(p) for p in paths]
        can_copy = len(sigs) > 1 and all(s == sigs[0] for s in sigs)
    except FFmpegError:
        can_copy = False

    with tempfile.TemporaryDirectory(prefix="mediaops_merge_") as tmp:
        list_file = Path(tmp) / "concat.txt"
        _write_concat_list(paths, list_file)
        base = ["-y", "-f", "concat", "-safe", "0", "-i", str(list_file)]
        copy_out = ""
        try:
            if can_copy:
                code, copy_out = _run_with_progress(
                    base + ["-c", "copy", str(out_path)],
                    total_frames=total_frames, on_percent=on_percent, timeout=1800)
                if code == 0 and out_path.is_file():
                    return False
                _unlink_quietly(out_path)
            # 统一重编码：视频 libx264 yuv420p，音频强制 AAC 44100Hz 立体声，
            # 消除各片段参数差异，保证拼接处解码连续、成片可正常播放
            code2, out2 = _run_with_progress(
                base + ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
                        "-c:a", "aac", "-b:a", "192k", "-ar", "44100", "-ac", "2",
                        "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(out_path)],
                total_frames=total_frames, on_percent=on_percent, timeout=3600)
        except FFmpegError:
            _unlink_quietly(out_path)
            raise
        if code2 != 0 or not out_path.is_file():
            _unlink_quietly(out_path)
            detail = _last_error_line(out2) if code2 != 0 else _last_error_line(copy_out)
            raise FFmpegError(f"视频合并失败：{detail}")
        return True


# ---------------------------------------------------------------------------
# 调色：图片 / 视频共用 color.py 生成的滤镜链
# ---------------------------------------------------------------------------

# 视频调色输出容器：H.264 只能装进 mp4 / mov / mkv（webm 容器不接受 H.264）
_GRADE_VIDEO_MUXERS = {".mp4": "mp4", ".mov": "mov", ".mkv": "matroska"}


def _run_with_progress(args, total_frames=0, on_percent=None, timeout=1800):
    """执行 ffmpeg 并按已处理帧数回报百分比。

    与 _run 的差异：额外加 -progress pipe:1，把进度行从 stdout 读出来换算百分比，
    其余（进程登记、取消、超时、错误归一）与 _run 完全一致，保证用户终止任务时
    仍能按会话精确终止该 ffmpeg。on_percent 只在 0~99 区间回报，100 由调用方在
    校验产物通过后自行上报，避免「进度 100% 但产物无效」。
    """
    cmd = [ffmpeg_exe(), "-nostdin", "-hide_banner", "-loglevel", "error",
           "-progress", "pipe:1", "-nostats"] + list(args)
    try:
        proc = subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            **(_subprocess_kwargs()))
    except FileNotFoundError as e:
        raise FFmpegError(f"无法启动 ffmpeg：{e}")
    key = id(proc)
    with _PROCS_LOCK:
        _PROCS[key] = {"proc": proc, "owner": _current_owner()}
    err_lines = []

    def _drain_stderr():
        try:
            err_lines.extend((proc.stderr.read() or b"").decode(
                "utf-8", errors="replace").splitlines())
        except Exception:
            pass

    stderr_reader = threading.Thread(target=_drain_stderr, daemon=True)
    stderr_reader.start()
    cancelled = False
    timed_out = False
    deadline = time.monotonic() + max(1, timeout)
    last_pct = -1.0
    try:
        try:
            for raw in proc.stdout:
                line = raw.decode("utf-8", errors="replace").strip()
                if line.startswith("frame=") and total_frames > 0 and on_percent:
                    try:
                        frames = int(line.split("=", 1)[1])
                    except ValueError:
                        frames = None
                    if frames is not None:
                        pct = max(0.0, min(99.0, frames * 100.0 / total_frames))
                        if pct >= last_pct:
                            last_pct = pct
                            try:
                                on_percent(pct)
                            except Exception:
                                pass
                if time.monotonic() > deadline:
                    timed_out = True
                    proc.kill()
                    break
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
        finally:
            with _PROCS_LOCK:
                _PROCS.pop(key, None)
                cancelled = key in _CANCELLED
                _CANCELLED.discard(key)
            stderr_reader.join(timeout=5)
    finally:
        try:
            if proc.stdout:
                proc.stdout.close()
        except Exception:
            pass
    if timed_out:
        raise FFmpegError("ffmpeg 处理超时。")
    if cancelled:
        raise FFmpegError("ffmpeg 执行已被用户停止。")
    return proc.returncode, "\n".join(err_lines)


def _image_encode_args(suffix, quality, keep_alpha):
    """图片调色输出的编码参数：按扩展名选编码器，quality 仅对 JPG / WEBP 生效。"""
    if suffix == ".jpg":
        # mjpeg 的 qscale 2~31（值越小画质越高），quality 1~100 线性映射过去
        qscale = max(2, min(31, int(round(31 - float(quality) * 0.29))))
        return ["-c:v", "mjpeg", "-q:v", str(qscale), "-pix_fmt", "yuvj420p"]
    if suffix == ".webp":
        return ["-c:v", "libwebp", "-quality", str(int(quality)),
                "-pix_fmt", "bgra" if keep_alpha else "yuv420p"]
    # PNG：无损，quality 忽略
    return ["-c:v", "png", "-pred", "mixed",
            "-pix_fmt", "rgba" if keep_alpha else "rgb24"]


def grade_image(src, out_path, filters, suffix, quality=95, keep_alpha=True,
                timeout=300):
    """对单张图片调色并写出新文件（原子替换由调用方负责）。

    滤镜链统一在 RGBA / RGB 空间执行，与视频同预设观感一致，输出尺寸与源一致。
    """
    pix = "rgba" if keep_alpha else "rgb24"
    vf = f"format={pix},{filters},format={pix}"
    args = (["-y", "-i", str(src), "-frames:v", "1", "-vf", vf]
            + _image_encode_args(suffix, quality, keep_alpha)
            + ["-f", "image2", str(out_path)])
    code, out = _run(args, timeout=timeout)
    if code != 0 or not Path(out_path).is_file():
        raise FFmpegError(f"图片调色失败：{_last_error_line(out)}")


def scale_video(src, out_path, out_width, out_height, crf=12,
                total_frames=0, on_percent=None, timeout=3600):
    """把视频按目标尺寸放大/重采样并写出新文件（原子替换由调用方负责）。

    放大不产生新细节，画质只取决于重采样精度与编码损失：lanczos 配合
    accurate_rnd + full_chroma_int + bitexact 减少色度抽样与舍入误差，
    libx264 CRF 12 + preset slow 与超分模板一致；显式写 bt709 三件套与
    -video_track_timescale 12288，使产物流签名与超分产物逐项对齐，
    便于 merge_videos 走 -c copy 无损拼接。音轨 -c:a copy 原样透传。
    """
    vf = (f"scale={int(out_width)}:{int(out_height)}:"
          "flags=lanczos+accurate_rnd+full_chroma_int+bitexact")
    args = ["-y", "-i", str(src), "-map", "0:v:0", "-map", "0:a:0?",
            "-c:a", "copy", "-vf", vf]
    args += [
        "-c:v", "libx264", "-preset", "slow", "-crf", str(int(crf)),
        "-pix_fmt", "yuv420p",
        "-color_primaries", "bt709", "-color_trc", "bt709",
        "-colorspace", "bt709",
        "-video_track_timescale", "12288",
        "-movflags", "+faststart",
        "-f", "mp4", str(out_path),
    ]
    code, out = _run_with_progress(args, total_frames=total_frames,
                                   on_percent=on_percent, timeout=timeout)
    if code != 0 or not Path(out_path).is_file():
        raise FFmpegError(f"视频改分辨率失败：{_last_error_line(out)}")


def grade_video(src, out_path, filters, suffix, crf=12, keep_audio=True,
                total_frames=0, on_percent=None, timeout=7200):
    """对整段视频调色并写出新文件（原子替换由调用方负责）。

    视频在 RGB 空间调色后再转回 yuv420p，显式写入 bt709 色彩标签；
    keep_audio 为真时音轨 -c:a copy 原样透传，保证编码/采样率/声道与源一致。
    """
    muxer = _GRADE_VIDEO_MUXERS.get(suffix, "mp4")
    args = ["-y", "-i", str(src), "-map", "0:v:0"]
    args += ["-map", "0:a:0?", "-c:a", "copy"] if keep_audio else ["-an"]
    # 预设保持 medium：veryfast 虽快约 2.2 倍，但用户更看重画质，明确要求
    # 用回 medium（逐帧决策更充分）。调色耗时集中在逐像素 RGB 滤镜与 x264 决策
    # 搜索，分块并行实测无收益（单进程已吃满 CPU 核心），故不引入并行。
    args += [
        "-vf", f"format=rgb24,{filters},format=yuv420p",
        "-c:v", "libx264", "-preset", "medium", "-crf", str(int(crf)),
        "-pix_fmt", "yuv420p",
        "-color_primaries", "bt709", "-color_trc", "bt709",
        "-colorspace", "bt709",
    ]
    if muxer in ("mp4", "mov"):
        args += ["-movflags", "+faststart"]
    args += ["-f", muxer, str(out_path)]
    code, out = _run_with_progress(args, total_frames=total_frames,
                                   on_percent=on_percent, timeout=timeout)
    if code != 0 or not Path(out_path).is_file():
        raise FFmpegError(f"视频调色失败：{_last_error_line(out)}")
