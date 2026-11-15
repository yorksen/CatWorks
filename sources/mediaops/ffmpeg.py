#!/usr/bin/env python
"""ffmpeg.py — ffmpeg/ffprobe 子进程封装（切分、提帧、合并、时长探测）

职责单一：所有音视频编解码操作都通过 imageio-ffmpeg 自带的静态二进制执行，
不要求用户额外安装 ffmpeg；本模块只负责命令拼装、错误归一与半成品清理。
"""

import re
import subprocess
import sys
import tempfile
from pathlib import Path

_DURATION_RE = re.compile(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)")
_BITRATE_RE = re.compile(r"bitrate:\s*(\d+)\s*kb/s")
# 分辨率：紧跟像素格式之后，前面必有逗号（如「…, yuv420p, 320x240 [SAR…」）；
# 用前置逗号排除流索引 [0x1]、fourcc 0x31637661 等含 x 的伪匹配。
_RESOLUTION_RE = re.compile(r",\s*(\d+)x(\d+)")
_FPS_RE = re.compile(r"(\d+(?:\.\d+)?)\s*fps")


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


def _run(args, timeout=600):
    """执行 ffmpeg，返回 (returncode, stdout+stderr)。"""
    try:
        proc = subprocess.run(
            [ffmpeg_exe(), "-nostdin", "-hide_banner"] + list(args),
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            timeout=timeout, **(_subprocess_kwargs())
        )
    except FileNotFoundError as e:
        raise FFmpegError(f"无法启动 ffmpeg：{e}")
    except subprocess.TimeoutExpired:
        raise FFmpegError("ffmpeg 处理超时。")
    return proc.returncode, (proc.stdout or b"").decode("utf-8", errors="replace")


def _last_error_line(text):
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    return lines[-1] if lines else "未知错误"


def probe_video_info(path):
    """读取视频元信息：时长、分辨率、帧率、码率、估算总帧数。

    基于 ffmpeg -i 的 stderr 解析（imageio-ffmpeg 不带 ffprobe）。
    解析失败的字段返回 None；总帧数 = round(时长 × 帧率)，无法计算时为 None。
    时长缺失时抛 FFmpegError（其余字段缺失不抛错，逐项返回 None）。
    """
    code, out = _run(["-i", str(path)], timeout=60)
    info = {"duration": None, "width": None, "height": None,
            "fps": None, "bitrate_kbps": None, "total_frames_estimated": None}

    match = _DURATION_RE.search(out)
    if match:
        hours, minutes, seconds = match.groups()
        info["duration"] = int(hours) * 3600 + int(minutes) * 60 + float(seconds)

    bm = _BITRATE_RE.search(out)
    if bm:
        info["bitrate_kbps"] = int(bm.group(1))

    # 找到视频流行再在其中解析分辨率与帧率，避免误匹配音频流或其他 x 分隔符
    video_line = None
    for line in out.splitlines():
        if "Video:" in line:
            video_line = line
            break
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


def clip_media(src, out_path, start_second, duration, audio_codec=""):
    """从媒体中截取指定时间段（音视频均支持）。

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
    try:
        start = float(start_second)
        dur = float(duration)
    except (TypeError, ValueError) as e:
        raise FFmpegError(f"起始时间或时长必须是数字秒：{e}")
    if start < 0:
        raise FFmpegError(f"起始时间不能为负数：{start_second}")
    if dur <= 0:
        raise FFmpegError(f"截取时长必须大于 0：{duration}")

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


def merge_videos(paths, out_path):
    """按给定顺序合并视频；优先无损 copy，失败自动降级重编码。

    返回 True 表示发生了重编码；失败抛 FFmpegError（不留半成品）。
    """
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="mediaops_merge_") as tmp:
        list_file = Path(tmp) / "concat.txt"
        _write_concat_list(paths, list_file)
        base = ["-y", "-f", "concat", "-safe", "0", "-i", str(list_file)]
        code, out = _run(base + ["-c", "copy", str(out_path)], timeout=1800)
        if code == 0 and out_path.is_file():
            return False
        try:
            out_path.unlink()
        except OSError:
            pass
        # 流参数不一致时 copy 会失败：改为统一重编码，保证至少能产出成片
        code2, out2 = _run(
            base + ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
                    "-c:a", "aac", "-pix_fmt", "yuv420p", str(out_path)],
            timeout=3600)
        if code2 != 0 or not out_path.is_file():
            try:
                out_path.unlink()
            except OSError:
                pass
            detail = _last_error_line(out2) if code2 != 0 else _last_error_line(out)
            raise FFmpegError(f"视频合并失败：{detail}")
        return True
