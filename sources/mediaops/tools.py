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
"""tools.py — 媒体操作 @tool：切分、截取、音轨编辑、抽帧、信息查询、排序与合并

职责单一：把「本地音频 → 编号切片 → 逐段参考生成 → 按编号合并」链路以及与
视频片段处理相关的工具集中一处；实际编解码与路径规则分别复用
sources/mediaops/ffmpeg.py 与 naming.py，避免与 Web 端右键菜单重复实现。

所有路径都由 asset_paths.session_temp_root 与当前会话资产根实时解析，
不保存任何模块级「当前会话」状态。
"""

from datetime import datetime
import math
import os
from pathlib import Path

from langchain_core.tools import tool

from sources.agents.agent_context import (
    _append_metadata,
    _flag_file_ops,
    _get_assets_root,
    _get_session_id,
)
from sources.core import app_core, asset_paths, fs_atomic
from sources.mediaops import color, ffmpeg, naming
from sources.mediaops.resolve import (
    AUDIO_SUFFIXES,
    VIDEO_SUFFIXES,
    resolve_media_source,
)


# ===== 路径解析与生效切分长度 =====

def _session_root_or_error():
    return asset_paths.session_temp_root(_get_session_id())


def _asset_root_or_error():
    root = _get_assets_root()
    if root is None:
        return None, "错误：当前没有可用的会话资产目录。请先建立会话后再试。"
    try:
        return Path(root).resolve(), None
    except Exception:
        return None, "错误：当前没有可用的会话资产目录。请先建立会话后再试。"


def resolve_split_seconds(segment_seconds=0):
    """解析本次生效的切分长度（秒），返回 (秒数, 错误文案)。

    优先级：显式传参 > 设置页手动档位 > 跟随当前视频模型画像。
    最终长度必须 ≤ 当前模型画像 audio_max_seconds；画像不支持音频直接报错。
    """
    # 延迟导入，避免 mediaops 与 video 包在模块加载阶段形成循环依赖
    from sources.video import capabilities

    cfg = app_core.get_video_config()
    model = (cfg.get("model") or "").strip()
    if not model:
        return 0, "错误：尚未配置视频生成模型，请先在「设置 → 视频生成模型」中选择模型。"
    profile = capabilities.profile_for(model)
    limit = int(profile.audio_max_seconds or 0)
    if limit <= 0:
        return 0, (f"错误：当前视频模型 {model} 不支持参考音频，"
                   "请更换支持音频的模型后再切分。")
    try:
        explicit = int(segment_seconds or 0)
    except (TypeError, ValueError):
        return 0, "错误：segment_seconds 必须为整数秒。"
    if explicit:
        if not 1 <= explicit <= 60:
            return 0, "错误：切分长度需在 1~60 秒之间。"
        if explicit > limit:
            return 0, (f"错误：切分长度 {explicit} 秒超过当前模型 {model} 的音频上限 "
                       f"{limit} 秒，请改用不超过 {limit} 秒的长度或更换模型。")
        return explicit, None
    configured = int(cfg.get("audio_split_seconds") or 0)
    if configured:
        if configured > limit:
            return 0, (f"错误：设置页的切分长度 {configured} 秒超过当前模型 {model} "
                       f"的音频上限 {limit} 秒，请调整设置或更换模型。")
        return configured, None
    return limit, None


# ===== 切分（工具与右键菜单共用底层实现）=====

def _cleanup_segments(segments, out_dir):
    """删除本次产出的切片；目录空了才移除，避免误删同目录的其它文件。"""
    for p in segments:
        try:
            p.unlink()
        except OSError:
            pass
    try:
        Path(out_dir).rmdir()
    except OSError:
        pass


def split_local_audio(src, out_dir, segment_seconds):
    """把本地音频等长切到 out_dir（先清空旧 seg_*.wav 再重切），返回 (切片列表, 错误文案)。

    实现为循环调用 ffmpeg.clip_media（audio_codec="pcm_s16le" 统一输出 wav），
    是 ffmpeg 层音频截取原语 clip_media 的批量包装。
    """
    src = Path(src)
    out_dir = Path(out_dir)
    try:
        # 只清理旧的编号切片，不删除目录里的其它文件（path 可能指向已有资产目录）
        if out_dir.is_dir():
            for stale in out_dir.glob("seg_*.wav"):
                stale.unlink()
        out_dir.mkdir(parents=True, exist_ok=True)
    except Exception as e:
        return None, f"错误：清理旧切片失败：{type(e).__name__}: {e}"

    try:
        total = ffmpeg.probe_duration(src)
    except ffmpeg.FFmpegError as e:
        return None, f"错误：{e}"

    if total <= 0:
        _cleanup_segments([], out_dir)
        return None, "错误：音频时长为 0，无法切分。"

    segments = []
    start = 0.0
    idx = 1
    try:
        while start < total:
            dur = min(float(segment_seconds), total - start)
            out = out_dir / f"seg_{idx:03d}.wav"
            ffmpeg.clip_media(src, out, start, dur, audio_codec="pcm_s16le")
            segments.append(out)
            start += dur
            idx += 1
    except ffmpeg.FFmpegError as e:
        _cleanup_segments(segments, out_dir)
        return None, f"错误：{e}"
    except Exception as e:
        _cleanup_segments(segments, out_dir)
        return None, f"错误：音频切分失败：{type(e).__name__}: {e}"

    if not segments:
        _cleanup_segments([], out_dir)
        return None, "错误：音频切分后没有产出任何切片。"
    return segments, None


def _split_out_dir(media, path):
    """解析切片目录，返回 (目录, 归属根, storage, 错误文案)。

    - `path` 留空 → 会话临时目录 `audio_split/<源引用去后缀>/`，随会话清理，不写资产；
    - `path` 非空 → 视为资产相对目录，切片落到该目录并触发 file_ops。
    """
    if path:
        asset_root, err = _asset_root_or_error()
        if err:
            return None, None, None, err
        parts, err = asset_paths.normalize_rel(path)
        if err or not parts:
            return None, None, None, f"错误：切片目录不合法（{path}）。"
        out_dir = Path(asset_root).joinpath(*parts)
        try:
            out_dir.resolve().relative_to(Path(asset_root).resolve())
        except (ValueError, OSError):
            return None, None, None, f"错误：切片目录越界（{path}）。"
        return out_dir, Path(asset_root), "asset", None

    temp_root, err = _session_root_or_error()
    if err:
        return None, None, None, err
    parts, _ = asset_paths.normalize_rel(media["ref"])
    parts = list(parts or [media["path"].name])
    parts[-1] = Path(parts[-1]).stem
    return Path(temp_root) / "audio_split" / Path(*parts), Path(temp_root), "temp", None


def _segment_durations(segments):
    """读取每个切片时长；读取失败记 0，不阻塞清单返回。"""
    out = []
    for p in segments:
        try:
            out.append(round(ffmpeg.probe_duration(p), 2))
        except Exception:
            out.append(0.0)
    return out


@tool
def split_audio(source: str, segment_seconds: int = 0, path: str = "") -> str:
    """把本地音频按固定秒数切成编号子音频（seg_001.wav、seg_002.wav…）。

    参数：
      source          音频引用：会话临时音频 key（聊天上传）或资产相对路径
                      （如 "music/theme.mp3"）；支持 wav / mp3 / m4a / aac
      segment_seconds 切分长度（秒）；0/留空 = 按生效规则自动解析
                      （设置页「跟随模型」取当前视频模型音频上限，手动档位按设置值）
      path            可选，资产相对目录。留空（默认）= 切片写进会话临时目录
                      audio_split/<源引用去后缀>/，随会话清理、不写资产；
                      只有用户明确要求「落盘 / 保存到资产」时才传。

    输出统一转码为 wav，编号与源音频时间轴严格一一对应；同一目录重复切分
    只清理旧的 seg_*.wav，不动目录里的其它文件。返回正文按编号升序列出每个
    切片的 key/相对路径与时长，并明确标注存储位置（临时 / 资产），作为后续
    逐段参考生成的唯一顺序依据。
    """
    media, err = resolve_media_source(source, AUDIO_SUFFIXES, "音频")
    if err:
        return err
    seconds, err = resolve_split_seconds(segment_seconds)
    if err:
        return err
    out_dir, root, storage, err = _split_out_dir(media, path)
    if err:
        return err
    segments, err = split_local_audio(media["path"], out_dir, seconds)
    if err:
        return err
    total = 0.0
    try:
        total = round(ffmpeg.probe_duration(media["path"]), 2)
    except Exception:
        pass
    durations = _segment_durations(segments)
    dir_rel = asset_paths.rel_posix(root, out_dir)
    rels = [asset_paths.rel_posix(root, p) for p in segments]
    if storage == "asset":
        _flag_file_ops({"tool": "split_audio", "path": dir_rel})
    if storage == "asset":
        where = f"输出位置：资产目录 {dir_rel}（已落盘，计入资产）"
    else:
        where = (f"输出位置：会话临时目录 {dir_rel}（未写入资产，随会话清理；"
                 "需要长期保留请明确要求保存到资产）")
    lines = [
        f"已切分音频：{source}（共 {len(segments)} 段，切分长度 {seconds} 秒，源时长 {total} 秒）",
        where,
        "切片清单（按编号升序，逐段参考请严格按此顺序）：",
    ]
    start = 0.0
    for i, (rel, dur) in enumerate(zip(rels, durations), start=1):
        end = start + (dur or seconds)
        lines.append(f"  {i}. {rel}｜{round(start, 2)}s–{round(end, 2)}s")
        start = end
    lines.append("下一步：逐段把上列切片作为 generate_video 的 audio_url，"
                 "并按 seg 编号用 path=\"视频片段/<主题>_seg_NNN.mp4\" 指定输出文件名。")
    return "\n".join(lines)


# ===== 音频 / 视频截取 =====

def clip_local_media(src, out_path, start_second, duration, on_percent=None):
    """用流复制截取本地音频片段，返回 (输出 Path, 错误文案)。

    on_percent 仅为与视频截取共用调用签名而保留：音频截取走 -c copy，秒级完成，
    不上报进度。
    """
    try:
        out = ffmpeg.clip_media(src, out_path, start_second, duration)
        return out, None
    except ffmpeg.FFmpegError as e:
        return None, f"错误：{e}"
    except Exception as e:
        return None, f"错误：音频截取失败：{type(e).__name__}: {e}"


def clip_local_video(src, out_path, start_second, duration, on_percent=None):
    """精确截取本地视频片段（视频轨重编码），返回 (输出 Path, 错误文案)。"""
    try:
        out = ffmpeg.clip_video(src, out_path, start_second, duration,
                                on_percent=on_percent)
        return out, None
    except ffmpeg.FFmpegError as e:
        return None, f"错误：{e}"
    except Exception as e:
        return None, f"错误：视频截取失败：{type(e).__name__}: {e}"


def extract_local_video_audio(src, out_path, start_second, duration, on_percent=None):
    """从本地视频中提取音频片段，返回 (输出 Path, 错误文案)。

    on_percent 仅为与视频截取共用调用签名而保留：提取音频走 -c copy，秒级完成。
    """
    try:
        out = ffmpeg.extract_audio(src, out_path, start_second, duration)
        return out, None
    except ffmpeg.FFmpegError as e:
        return None, f"错误：{e}"
    except Exception as e:
        return None, f"错误：视频音频提取失败：{type(e).__name__}: {e}"


def _clip_size_error(max_size_mb):
    """大小上限无法满足时的统一错误文案。"""
    return (f"错误：无法在 {max_size_mb:g} MB 内截出可用片段（最短 0.5 秒仍超限）。"
            "可把 max_size_mb 调高后重试，或缩短 duration；"
            "本地裁剪只缩短时长、不降低码率与分辨率（音频为不降码率与采样率），"
            "若两项调整后仍不满足，请向用户说明需要提供更低码率 / 更低分辨率的源素材。")


def _clip_media_impl(source, start_second, duration, path, *, suffixes, kind,
                     tool_name, clip_fn, extra_note="", action="截取",
                     output_suffixes=None, default_output_suffix="",
                     max_duration=0, max_size_mb=0, constraints=False,
                     on_percent=None):
    """音频/视频截取共用流程：解析引用、校验参数、决定落点、截取、记元数据。

    output_suffixes 非空时表示「源类型与输出类型不同」（如从视频提取音频）：
    用户 path 的后缀命中该白名单就按此后缀输出，否则用 default_output_suffix；
    留空则沿用源文件后缀（截取音频仍是音频、截取视频仍是视频）。

    on_percent 非空时透传给 clip_fn，用于视频截取按已编码帧数上报百分比。

    constraints=True 时启用 max_duration / max_size_mb 约束截取：
    先按时长上限截断，再按大小上限等比缩短时长重截（最多 3 次），
    并在正文与 metadata.clip 中标注实际缩短情况。
    """
    media, err = resolve_media_source(source, suffixes, kind)
    if err:
        return err
    is_extract = tool_name == "extract_video_audio"
    try:
        start_s = float(start_second)
        dur = float(duration)
    except (TypeError, ValueError):
        return "错误：start_second 与 duration 必须是数字秒。"
    if not math.isfinite(start_s) or not math.isfinite(dur):
        return "错误：start_second 与 duration 必须是有限数字秒。"
    if start_s < 0:
        return f"错误：start_second 不能为负数，收到 {start_second}。"
    if dur < 0 or (dur == 0 and not is_extract):
        requirement = "大于或等于 0" if is_extract else "大于 0"
        return f"错误：duration 必须{requirement}，收到 {duration}。"

    if is_extract:
        # 在创建输出前先确认源视频、音轨与起点有效，避免产生空音频。
        try:
            source_info = ffmpeg.probe_video_info(media["path"])
        except ffmpeg.FFmpegError as e:
            return f"错误：{e}"
        if not source_info.get("video_streams"):
            return "错误：源文件没有视频流，无法提取视频音轨。"
        if not source_info.get("audio_streams"):
            return "错误：该视频没有音频轨，无法提取音频。"
        source_duration = float(source_info.get("duration") or 0)
        if start_s >= source_duration:
            return (f"错误：起始秒数 {start_s:g} 超出可解码范围，"
                    f"源视频实际时长为 {round(source_duration, 2)} 秒。")
    try:
        max_dur = float(max_duration or 0)
        max_mb = float(max_size_mb or 0)
    except (TypeError, ValueError):
        return "错误：max_duration 与 max_size_mb 必须是数字。"
    if max_dur < 0:
        return f"错误：max_duration 不能为负数，收到 {max_duration}。"
    if max_mb < 0:
        return f"错误：max_size_mb 不能为负数，收到 {max_size_mb}。"
    requested_dur = dur
    trimmed_by_duration = False
    trimmed_by_size = False
    if constraints and max_dur > 0 and dur > max_dur:
        dur = max_dur
        trimmed_by_duration = True

    fallback_suffix = ".mp3" if kind == "音频" else ".mp4"
    want_asset = bool((path or "").strip())

    def _output_suffix():
        if not output_suffixes:
            return media["path"].suffix or fallback_suffix
        given = Path((path or "").strip()).suffix.lower()
        return given if given in output_suffixes else default_output_suffix

    if want_asset:
        asset_root, err = _asset_root_or_error()
        if err:
            return err
        # 后缀跟随源文件（避免改封装格式引发额外转码）；提取音频时按输出格式白名单
        suffix = _output_suffix()
        default_prefix = f"{media['path'].stem}_音轨" if is_extract else "片段"
        target, err = asset_paths.resolve_output_target(
            asset_root, path, default_dir="clips", default_prefix=default_prefix,
            suffix=suffix, allowed_suffixes=output_suffixes or suffixes)
        if err:
            return err
        target = _unique_path(target)
    else:
        temp_root, err = _session_root_or_error()
        if err:
            return err
        suffix = _output_suffix()
        stem = media["path"].stem
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        operation = "音轨_" if is_extract else ""
        target = _unique_path(
            temp_root / "clips" / f"{stem}_{operation}{stamp}{suffix}")

    clipped, err = clip_fn(media["path"], target, start_s, dur, on_percent=on_percent)
    if err:
        return err

    try:
        size_bytes = clipped.stat().st_size
    except OSError:
        size_bytes = 0

    # 大小上限：按「上限字节 / 当前大小」等比缩短时长后重截，最多 3 次
    size_limit = int(max_mb * 1024 * 1024) if (constraints and max_mb > 0) else 0
    retries = 0
    while size_limit and size_bytes > size_limit:
        if retries >= 3:
            _unlink_quietly(clipped)
            return _clip_size_error(max_mb)
        new_dur = math.floor(dur * (size_limit / size_bytes) * 0.92 * 1000) / 1000
        if new_dur < 0.5:
            _unlink_quietly(clipped)
            return _clip_size_error(max_mb)
        dur = new_dur
        clipped, err = clip_fn(media["path"], target, start_s, dur,
                               on_percent=on_percent)
        if err:
            return err
        try:
            size_bytes = clipped.stat().st_size
        except OSError:
            size_bytes = 0
        trimmed_by_size = True
        retries += 1

    root = asset_root if want_asset else temp_root
    rel = asset_paths.rel_posix(root, clipped)
    try:
        if is_extract:
            audio_info = ffmpeg.probe_audio_info(clipped)
            if not audio_info.get("audio_streams"):
                raise ValueError("输出没有音频流")
            real_dur = round(float(audio_info.get("duration") or 0), 2)
            if real_dur <= 0:
                raise ValueError("输出音频时长为 0")
        else:
            real_dur = round(ffmpeg.probe_duration(clipped), 2)
    except Exception as e:
        if is_extract:
            _unlink_quietly(clipped)
            return f"错误：提取结果校验失败：{type(e).__name__}: {e}"
        real_dur = round(dur, 2)

    if want_asset:
        _flag_file_ops({"tool": tool_name, "path": rel})

    clip_meta = {
        "path": rel,
        "storage": "asset" if want_asset else "temp",
        "source": source,
        "start_second": round(start_s, 2),
        "duration": real_dur,
        "size_bytes": size_bytes,
    }
    if constraints:
        clip_meta.update({
            "requested_duration": round(requested_dur, 2),
            "max_duration": max_dur,
            "max_size_mb": max_mb,
            "trimmed_by_duration": trimmed_by_duration,
            "trimmed_by_size": trimmed_by_size,
        })
    meta = {"tool": tool_name, "clip": clip_meta}
    card = {
        "path": rel,
        "storage": "asset" if want_asset else "temp",
        "duration": real_dur,
        "size_bytes": size_bytes,
    }
    if kind == "视频":
        # 前端按 metadata.videos 渲染视频卡片
        meta["videos"] = [{**card, "prompt": "视频截取"}]
    else:
        # 前端按 metadata.audios 渲染音频卡片
        meta["audios"] = [dict(card)]
    _append_metadata(meta)

    if is_extract:
        heading = "已提取视频音轨" if start_s == 0 and dur == 0 else "已提取音频片段"
        if dur == 0:
            time_text = (f"{round(start_s, 2)}s–音轨结尾" if start_s else "整条音轨")
            time_text += f"（实际时长 {real_dur}s）"
        else:
            time_text = (f"{round(start_s, 2)}s–{round(start_s + real_dur, 2)}s"
                         f"（请求时长 {round(dur, 2)}s，实际 {real_dur}s）")
        lines = [
            f"{heading}（{'已保存到资产' if want_asset else '会话临时'}）：",
            f"  源：{source}",
            f"  时间段：{time_text}",
            f"  输出：{rel}",
            f"  文件大小：{size_bytes} 字节",
        ]
    else:
        lines = [
            f"已{action}{kind}片段（{'已保存到资产' if want_asset else '临时'}）：",
            f"  源：{source}",
            f"  时间段：{round(start_s, 2)}s–{round(start_s + dur, 2)}s（请求时长 {round(dur, 2)}s，实际 {real_dur}s）",
            f"  输出：{rel}",
        ]
    if trimmed_by_duration:
        lines.append(f"  已按时长上限从 {requested_dur:g} 秒缩到 {dur:g} 秒")
    if trimmed_by_size:
        lines.append(
            f"  已按大小上限缩短：请求 {requested_dur:g} 秒 → 实际 {real_dur:g} 秒"
            f"（上限 {max_mb:g} MB，实际 {size_bytes / 1048576:.2f} MB）")
    if extra_note:
        lines.append(f"  {extra_note}")
    if not want_asset:
        lines.append("提示：这是本次会话的临时结果，随会话清理；如需长期保存，请要求保存到资产目录。")
    return "\n".join(lines)


def _unlink_quietly(path):
    try:
        Path(path).unlink()
    except OSError:
        pass


@tool
def clip_audio(source: str, start_second: float, duration: float, path: str = "",
               max_duration: float = 0, max_size_mb: float = 0) -> str:
    """从音频中截取指定时间段（流复制，无损）。

    参数：
      source       音频引用：会话临时 key（如 "audio/my_bgm.mp3"）或资产相对路径；
                   支持 .wav / .mp3 / .m4a / .aac
      start_second 起始秒数（含）；支持小数秒（如 3.2），≥ 0
      duration     截取时长（秒）；必须 > 0
      path         可选。留空（默认）= 输出到会话临时目录 clips/；
                   用户明确要求落盘时传资产相对路径
      max_duration 可选时长上限（秒），0 = 不限制；实际截取时长 = min(duration, max_duration)
      max_size_mb  可选大小上限（MB），0 = 不限制；超出时等比缩短时长重截（最多 3 次）

    典型用途：
      - 参考音频场景中，用户告知「歌词从 3 秒开始」，用本工具先截出纯歌词片段，
        再把片段作为 generate_video 的 audio_url，可避免 wan3.0 在开头就跟着伴奏瞎唱。
      - 为 wan3.0 参考音频备料时，调用
        clip_audio(source, start_second=0, duration=15, max_duration=15, max_size_mb=15)。

    实现为 -c copy 无损复制原音频流，速度快且不损失音质；音频帧粒度小，
    截取误差约 20ms。大小上限只通过缩短时长实现，不降码率、不改采样率与声道。
    截取视频片段请用 clip_video。

    失败返回「错误：」开头的中文说明，不留半成品。
    """
    return _clip_media_impl(
        source, start_second, duration, path,
        suffixes=AUDIO_SUFFIXES, kind="音频", tool_name="clip_audio",
        clip_fn=clip_local_media,
        max_duration=max_duration, max_size_mb=max_size_mb, constraints=True)


@tool
def clip_video(source: str, start_second: float, duration: float, path: str = "",
               max_duration: float = 0, max_size_mb: float = 0) -> str:
    """从视频中截取指定时间段，起点与时长按帧对齐，保留音频轨。

    参数：
      source       视频引用：会话临时 key（如 "videos/xxx.mp4"）或资产相对路径；
                   支持 .mp4 / .m4v
      start_second 起始秒数（含）；支持小数秒（如 2.5），≥ 0
      duration     截取时长（秒）；必须 > 0
      path         可选。留空（默认）= 输出到会话临时目录 clips/；
                   用户明确要求落盘时传资产相对路径
      max_duration 可选时长上限（秒），0 = 不限制；实际截取时长 = min(duration, max_duration)
      max_size_mb  可选大小上限（MB），0 = 不限制；超出时按大小等比缩短时长重截（最多 3 次）

    视频轨会重编码（libx264 veryfast），因此能从任意时间点精确起切：起点误差
    不超过 1 帧（帧率越高越精确），时长按帧对齐；音频轨优先无损复制，格式
    不兼容时自动降级重编码，音画同步与原片一致。

    适用：为相邻片段准备衔接素材、截取某个镜头单独复用、裁掉片头片尾。
    为 wan3.0 视频编辑 / 延长准备素材（单段 ≤15 秒、≤100MB）时调用：
      clip_video(source, start_second=15, duration=15, max_duration=15, max_size_mb=100)
    大小上限只通过缩短时长实现，不降低码率与分辨率。

    失败返回「错误：」开头的中文说明，不留半成品。
    """
    # 延迟导入，避免 mediaops 与 video 包在模块加载阶段形成循环依赖
    from sources.video import progress as video_progress

    job = video_progress.begin(_get_session_id(), "clip_video", "ffmpeg")
    video_progress.update(job, stage="encoding", percent=0)
    # 音频轨 copy 失败会降级重截，帧数从 0 重新开始；百分比只取历史最大值，避免回退
    last = {"pct": 0.0}

    def _on_pct(pct):
        last["pct"] = max(last["pct"], float(pct))
        video_progress.update(job, percent=round(min(99.0, last["pct"]), 1))

    try:
        return _clip_media_impl(
            source, start_second, duration, path,
            suffixes=VIDEO_SUFFIXES, kind="视频", tool_name="clip_video",
            clip_fn=clip_local_video, on_percent=_on_pct,
            extra_note="精度：起始按帧对齐（误差 ≤ 1 帧），音频轨已保留。",
            max_duration=max_duration, max_size_mb=max_size_mb, constraints=True)
    finally:
        video_progress.finish(job)


@tool
def extract_video_audio(source: str, start_second: float = 0, duration: float = 0,
                        path: str = "") -> str:
    """从视频中提取整条或指定时间段的音频（丢弃画面），输出为独立音频文件。

    参数：
      source       视频引用：会话临时 key（如 "videos/xxx.mp4"）、聊天附件显示名
                   或资产相对路径；支持 .mp4 / .m4v
      start_second 起始秒数（含），默认 0；支持小数秒（如 2.5），≥ 0
      duration     提取时长（秒），默认 0 = 从起点一直提取到音轨结尾；
                   正数表示提取指定长度，请求超过结尾时在实际结尾停止
      path         可选。留空（默认）= 输出到会话临时目录 clips/；
                   用户明确要求保存时传资产相对路径，后缀决定格式：
                   .mp3（默认，192k）/ .wav（PCM 无损）/ .m4a / .aac
                   （m4a 与源编码兼容时优先无损复制）

    适用：从成片里取 BGM、台词或歌声片段，作为 generate_video 的参考音频，
    或单独留档；只需要画面片段请用 clip_video。
    失败返回「错误：」开头的中文说明，不留半成品。
    """
    return _clip_media_impl(
        source, start_second, duration, path,
        suffixes=VIDEO_SUFFIXES, kind="音频", tool_name="extract_video_audio",
        clip_fn=extract_local_video_audio, action="提取",
        output_suffixes=AUDIO_SUFFIXES, default_output_suffix=".mp3",
        extra_note="说明：已丢弃视频轨，仅保留音频；输出格式按路径后缀（.mp3 默认 / .wav / .m4a / .aac）。")


# ===== 本地视频音轨编辑 =====

def _video_audio_output(media, path, operation):
    """解析消音/替换的 MP4 输出位置，返回 (目标, 归属根, 存储类型, 错误)。"""
    want_asset = bool((path or "").strip())
    default_prefix = f"{media['path'].stem}_{operation}"
    if want_asset:
        root, err = _asset_root_or_error()
        if err:
            return None, None, None, err
        target, err = asset_paths.resolve_output_target(
            root, path, default_dir="clips", default_prefix=default_prefix,
            suffix=".mp4", allowed_suffixes=(".mp4",))
        if err:
            return None, None, None, err
        storage = "asset"
    else:
        root, err = _session_root_or_error()
        if err:
            return None, None, None, err
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        target = root / "clips" / f"{default_prefix}_{stamp}.mp4"
        storage = "temp"
    return _unique_path(target), root, storage, None


def _validate_audio_edit_result(output, source_info, expected_audio_streams):
    """校验音轨编辑产物的流、画面规格、时长与大小，返回 (视频信息, 字节数)。"""
    info = ffmpeg.probe_video_info(output)
    if info.get("video_streams") != 1:
        raise ValueError("输出应当只包含一条视频流")
    if info.get("audio_streams") != expected_audio_streams:
        raise ValueError(f"输出音轨数量应为 {expected_audio_streams}，"
                         f"实际为 {info.get('audio_streams') or 0}")
    duration = float(info.get("duration") or 0)
    source_duration = float(source_info.get("duration") or 0)
    if duration <= 0:
        raise ValueError("输出视频时长为 0")
    if abs(duration - source_duration) > 0.1:
        raise ValueError(f"输出时长 {duration:.3f} 秒与源视频 {source_duration:.3f} 秒不一致")
    for field, label in (("width", "宽度"), ("height", "高度"), ("fps", "帧率")):
        expected = source_info.get(field)
        actual = info.get(field)
        if expected is not None and (actual is None or not math.isclose(
                float(actual), float(expected), rel_tol=0, abs_tol=0.001)):
            raise ValueError(f"输出{label}与源视频不一致")
    size_bytes = Path(output).stat().st_size
    if size_bytes <= 0:
        raise ValueError("输出视频为空文件")
    return info, size_bytes


def _audio_edit_success(tool_name, source, output, root, storage, duration,
                        size_bytes, prompt, extra=None):
    """写入音轨编辑的视频卡片与资产刷新，并返回统一正文行。"""
    rel = asset_paths.rel_posix(root, output)
    card = {
        "path": rel,
        "storage": storage,
        "source": source,
        "duration": round(duration, 2),
        "size_bytes": size_bytes,
        "prompt": prompt,
    }
    if extra:
        card.update(extra)
    if storage == "asset":
        _flag_file_ops({"tool": tool_name, "path": rel})
    _append_metadata({"tool": tool_name, "videos": [card]})
    lines = [
        f"  源视频：{source}",
        f"  输出：{rel}",
        f"  实际时长：{round(duration, 2)} 秒",
        f"  文件大小：{size_bytes} 字节",
    ]
    if storage == "temp":
        lines.append("提示：这是本次会话的临时结果，随会话清理；如需长期保存，请要求保存到资产目录。")
    return rel, lines


@tool
def remove_video_audio(source: str, path: str = "") -> str:
    """另存一份不含任何音轨的 MP4 视频，源视频保持不变。

    参数：
      source  视频引用：会话临时 key、聊天附件显示名或资产相对路径；支持 .mp4 / .m4v
      path    可选。留空（默认）= 输出到会话临时目录 clips/；
              用户明确要求保存时传资产相对文件或目录，输出后缀统一归一为 .mp4

    视频流无损复制，不重编码，不改变分辨率、帧率、画幅或播放速度；源视频的全部
    音轨都会被移除。源视频原本没有音轨时返回「无操作」，不复制文件。
    失败返回「错误：」开头的中文说明，不留半成品。
    """
    media, err = resolve_media_source(source, VIDEO_SUFFIXES, "视频")
    if err:
        return err
    try:
        source_info = ffmpeg.probe_video_info(media["path"])
    except ffmpeg.FFmpegError as e:
        return f"错误：{e}"
    if not source_info.get("video_streams"):
        return "错误：源文件没有视频流，无法消除视频音轨。"
    if float(source_info.get("duration") or 0) <= 0:
        return "错误：源视频时长为 0 或无法解码。"
    if not source_info.get("audio_streams"):
        return "无操作：源视频没有音轨，无需消除。"

    target, root, storage, err = _video_audio_output(media, path, "无声")
    if err:
        return err
    try:
        output = ffmpeg.remove_audio(media["path"], target)
    except ffmpeg.FFmpegError as e:
        return f"错误：{e}"
    except Exception as e:
        _unlink_quietly(target)
        return f"错误：视频消音失败：{type(e).__name__}: {e}"
    try:
        output_info, size_bytes = _validate_audio_edit_result(output, source_info, 0)
    except Exception as e:
        _unlink_quietly(output)
        return f"错误：消音结果校验失败：{type(e).__name__}: {e}"

    where = "已保存到资产" if storage == "asset" else "会话临时"
    _, lines = _audio_edit_success(
        "remove_video_audio", source, output, root, storage,
        output_info["duration"], size_bytes, "消除音轨")
    return "\n".join([f"已消除视频音轨（{where}）："] + lines)


@tool
def replace_video_audio(source: str, audio_source: str, path: str = "") -> str:
    """保留源视频画面，用指定音频完整替换全部原有音轨，另存为 MP4。

    参数：
      source        视频引用：会话临时 key、聊天附件显示名或资产相对路径；支持 .mp4 / .m4v
      audio_source  音频引用：会话临时 key、聊天附件显示名或资产相对路径；
                    支持 .wav / .mp3 / .m4a / .aac
      path          可选。留空（默认）= 输出到会话临时目录 clips/；
                    用户明确要求保存时传资产相对文件或目录，输出后缀统一为 .mp4

    源视频有无音轨都可处理；视频流无损复制，新音频统一为 AAC 192k。音频长于视频
    时截到视频结尾，短于视频时只播放一次并在末尾补静音，不循环、不混音、不裁短画面。
    典型用途：MTV / MV 分段参考原音频生成后，对每段调用
    replace_video_audio(source=<该段生成视频>, audio_source=<同号原音频片段>)，
    写回同号原音轨，再排序合并，确保成片声音内容来自原音频。
    失败返回「错误：」开头的中文说明，不留半成品；源视频与源音频均不变。
    """
    media, err = resolve_media_source(source, VIDEO_SUFFIXES, "视频")
    if err:
        return err
    audio_media, err = resolve_media_source(audio_source, AUDIO_SUFFIXES, "音频")
    if err:
        return err
    try:
        source_info = ffmpeg.probe_video_info(media["path"])
        if not source_info.get("video_streams"):
            return "错误：源文件没有视频流，无法替换视频音轨。"
        source_duration = float(source_info.get("duration") or 0)
        if source_duration <= 0:
            return "错误：源视频时长为 0 或无法解码。"
        audio_info = ffmpeg.probe_audio_info(audio_media["path"])
        if not audio_info.get("audio_streams"):
            return "错误：指定文件没有音频流，无法替换视频音轨。"
        audio_duration = float(audio_info.get("duration") or 0)
        if audio_duration <= 0:
            return "错误：源音频时长为 0 或无法解码。"
    except ffmpeg.FFmpegError as e:
        return f"错误：{e}"

    target, root, storage, err = _video_audio_output(media, path, "替换音轨")
    if err:
        return err
    try:
        output = ffmpeg.replace_audio(media["path"], audio_media["path"], target)
    except ffmpeg.FFmpegError as e:
        return f"错误：{e}"
    except Exception as e:
        _unlink_quietly(target)
        return f"错误：视频音轨替换失败：{type(e).__name__}: {e}"
    try:
        output_info, size_bytes = _validate_audio_edit_result(output, source_info, 1)
    except Exception as e:
        _unlink_quietly(output)
        return f"错误：替换结果校验失败：{type(e).__name__}: {e}"

    if audio_duration > source_duration:
        handling = "原音频超长，已截到视频时长"
    elif audio_duration < source_duration:
        handling = "原音频较短，末尾已补静音"
    else:
        handling = "原音频与视频等长，无需截断或补静音"
    where = "已保存到资产" if storage == "asset" else "会话临时"
    _, lines = _audio_edit_success(
        "replace_video_audio", source, output, root, storage,
        output_info["duration"], size_bytes, "替换音轨",
        extra={
            "audio_source": audio_source,
            "source_duration": round(source_duration, 2),
            "audio_duration": round(audio_duration, 2),
            "duration_handling": handling,
        })
    lines.insert(1, f"  源音频：{audio_source}")
    lines.insert(4, f"  时长处理：{handling}")
    return "\n".join([f"已替换视频音轨（{where}）："] + lines)


# ===== 首尾帧提取 =====

def _unique_path(target):
    """返回不存在的目标路径；同名时追加 (1)(2)…"""
    return asset_paths.unique_path(target)


def _asset_frame_target(root, path, stem, suffix):
    default_prefix = f"{stem}_{suffix}"
    target, err = asset_paths.resolve_output_target(
        root, path, default_dir="images/frames", default_prefix=default_prefix,
        suffix=".png", allowed_suffixes=(".png",))
    return target, err


@tool
def extract_video_frames(source: str, which: str = "both", path: str = "") -> str:
    """提取视频帧为 PNG，用于相邻子视频衔接或按需查看画面。

    参数：
      source  视频引用：会话临时视频 key（videos/….mp4）或资产相对路径
      which   提取位置，取值：
                first             首帧
                last              尾帧
                both              首帧 + 尾帧（默认）
                at:<秒>           指定秒数处的帧（支持小数，如 at:2.5）
                frame:<N>         指定序号的帧（0-based，如 frame:0 即首帧）
      path    可选。留空 = 写入会话临时目录 images/frames/（随会话清理）；
              用户明确或可合理推断要求保存/留档时，传资产相对路径
              （传目录则目录内按 <视频stem>_<位置>.png 自动命名，同名避让）

    返回正文含视频时长，便于后续选择 at:<秒> 的合法范围；at/frame 越界会返回
    带实际时长/估算总帧数的错误，不留半成品。
    """
    media, err = resolve_media_source(source, VIDEO_SUFFIXES, "视频")
    if err:
        return err
    mode = (which or "both").strip().lower()
    at_seconds = None
    frame_index = None
    if mode in ("first", "last", "both"):
        pass
    elif mode.startswith("at:"):
        raw = mode[3:].strip()
        try:
            at_seconds = float(raw)
        except ValueError:
            return "错误：at: 后面必须是数字秒，如 at:2.5。"
        if at_seconds < 0:
            return f"错误：at: 秒数不能为负数，收到 {at_seconds}。"
    elif mode.startswith("frame:"):
        raw = mode[6:].strip()
        try:
            frame_index = int(raw)
        except ValueError:
            return "错误：frame: 后面必须是整数序号（0-based），如 frame:0。"
        if frame_index < 0:
            return f"错误：frame: 序号不能为负数，收到 {frame_index}。"
    else:
        return "错误：which 只能是 first / last / both / at:<秒> / frame:<N>。"

    # 读取时长（at/frame 越界校验也用）；解析失败直接报错
    try:
        info = ffmpeg.probe_video_info(media["path"])
    except ffmpeg.FFmpegError as e:
        return f"错误：{e}"
    duration = info["duration"]
    total_frames = info.get("total_frames_estimated")

    if at_seconds is not None and at_seconds > duration:
        return (f"错误：视频时长仅 {round(duration, 2)} 秒，"
                f"at:{at_seconds} 超出范围。")
    if frame_index is not None and total_frames is not None \
            and frame_index >= total_frames:
        return (f"错误：视频约 {total_frames} 帧，"
                f"frame:{frame_index} 超出范围（0-based）。")

    want_asset = bool((path or "").strip())
    asset_root = None
    if want_asset:
        asset_root, err = _asset_root_or_error()
        if err:
            return err
    else:
        temp_root, err = _session_root_or_error()
        if err:
            return err

    stem = media["path"].stem

    # 构造待提取项：(which, 文件名后缀, 中文标签, at_seconds, frame_index)
    if at_seconds is not None:
        suffix = f"at_{at_seconds:g}s"
        label = f"{at_seconds:g} 秒处帧"
        items = [(None, suffix, label, at_seconds, None)]
    elif frame_index is not None:
        suffix = f"frame_{frame_index}"
        label = f"第 {frame_index} 帧"
        items = [(None, suffix, label, None, frame_index)]
    elif mode == "both":
        items = [("first", "first", "首帧", None, None),
                 ("last", "last", "尾帧", None, None)]
    else:
        label = "首帧" if mode == "first" else "尾帧"
        items = [(mode, mode, label, None, None)]

    targets = []
    for which_val, suffix, _lbl, at_s, fi in items:
        if want_asset:
            target, err = _asset_frame_target(asset_root, path, stem, suffix)
            if err:
                return err
            target = _unique_path(target)
        else:
            target = temp_root / "images" / "frames" / f"{stem}_{suffix}.png"
        targets.append((which_val, target, at_s, fi))

    done = []
    try:
        for which_val, target, at_s, fi in targets:
            if not want_asset:
                try:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    if target.exists():
                        target.unlink()
                except OSError:
                    pass
            ffmpeg.extract_frame(media["path"], target, which=which_val or "first",
                                 at_seconds=at_s, frame_index=fi)
            done.append((target,))
    except ffmpeg.FFmpegError as e:
        for (p,) in done:
            try:
                p.unlink()
            except OSError:
                pass
        return f"错误：{e}"
    except Exception as e:
        for (p,) in done:
            try:
                p.unlink()
            except OSError:
                pass
        return f"错误：视频帧提取失败：{type(e).__name__}: {e}"

    images = []
    lines = [f"已提取视频帧：{source}（视频时长 {round(duration, 2)} 秒）"]
    for (target,), (_, _, label, _, _) in zip(done, items):
        if want_asset:
            rel = asset_paths.rel_posix(asset_root, target)
            storage = "asset"
            _flag_file_ops({"tool": "extract_video_frames", "path": rel})
        else:
            rel = asset_paths.rel_posix(temp_root, target)
            storage = "temp"
        try:
            size_bytes = target.stat().st_size
        except OSError:
            size_bytes = 0
        images.append({"path": rel, "storage": storage,
                       "prompt": f"{label}（{stem}）", "size_bytes": size_bytes})
        where = "资产" if want_asset else "会话临时"
        lines.append(f"  - {label}（{where}）：{rel}")
    if images:
        _append_metadata({"tool": "extract_video_frames", "images": images})
    if not want_asset:
        lines.append("提示：帧图片是本次会话的临时结果，需要长期保存请要求保存到资产目录。")
    return "\n".join(lines)


@tool
def get_video_info(source: str) -> str:
    """读取视频元信息：时长、分辨率、帧率、码率、估算总帧数。

    参数：
      source  视频引用：会话临时视频 key（videos/….mp4）、聊天附件显示名（如 合并-….mp4）
              或资产相对路径

    在抽帧（at:/frame:）或截取视频（clip_video）前调用，可了解视频时长以选择
    合法时间点、分辨率与帧率以判断画面规格。估算总帧数 = round(时长 × 帧率)，
    部分容器/编码无法解析帧率时该项不显示。
    """
    media, err = resolve_media_source(source, VIDEO_SUFFIXES, "视频")
    if err:
        return err
    try:
        info = ffmpeg.probe_video_info(media["path"])
    except ffmpeg.FFmpegError as e:
        return f"错误：{e}"

    lines = [f"视频信息：{source}"]
    lines.append(f"  时长：{round(info['duration'], 2)} 秒")
    if info["width"] and info["height"]:
        lines.append(f"  分辨率：{info['width']}x{info['height']}")
    if info["fps"]:
        lines.append(f"  帧率：{info['fps']} fps")
    if info["bitrate_kbps"]:
        lines.append(f"  码率：{info['bitrate_kbps']} kbps")
    if info["total_frames_estimated"]:
        lines.append(f"  估算总帧数：{info['total_frames_estimated']}"
                     f"（= 时长 × 帧率，仅供参考）")
    return "\n".join(lines)


@tool
def get_audio_info(source: str) -> str:
    """读取音频元信息：时长、编码格式、采样率、声道、码率、文件大小。

    参数：
      source  音频引用：会话临时音频 key（如 music.mp3）、聊天附件显示名
              （如 03 芝华华.mp3）或资产相对路径

    在切分（split_audio）或截取（clip_audio）前调用，可了解总时长以决定切分长度、
    编码与采样率以判断是否需要转码。时长无法读取时返回「错误：」。
    """
    media, err = resolve_media_source(source, AUDIO_SUFFIXES, "音频")
    if err:
        return err
    try:
        info = ffmpeg.probe_audio_info(media["path"])
    except ffmpeg.FFmpegError as e:
        return f"错误：{e}"

    lines = [f"音频信息：{source}"]
    lines.append(f"  时长：{round(info['duration'], 2)} 秒")
    if info["codec"]:
        lines.append(f"  编码：{info['codec']}")
    if info["sample_rate"]:
        lines.append(f"  采样率：{info['sample_rate']} Hz")
    if info["channel_layout"]:
        layout = info["channel_layout"]
        if info["channels"]:
            layout += f"（{info['channels']} 声道）"
        lines.append(f"  声道：{layout}")
    if info["bitrate_kbps"]:
        lines.append(f"  码率：{info['bitrate_kbps']} kbps")
    try:
        size = Path(media["path"]).stat().st_size
        size_text = (f"{size / 1048576:.2f} MB" if size >= 1048576
                     else f"{max(1, size // 1024)} KB")
        lines.append(f"  文件大小：{size_text}")
    except OSError:
        pass
    return "\n".join(lines)


# ===== 排序 =====

@tool
def sort_media(sources: list[str]) -> str:
    """按文件名编号升序排列音频/视频引用，返回可直接照抄的顺序清单。

    参数：
      sources  媒体引用列表（至少 2 项），每项为会话临时 key 或资产相对路径；
              允许音频、视频混合，也允许两种来源混合。

    逐个校验存在性与后缀白名单，任一不可读即返回「错误：」并列出失败项；
    校验通过后按自然排序（数字按数值比较，如 seg_2 < seg_010）重排。
    本工具只排序与校验，不移动、不复制、不删除任何文件。

    逐段引用子音频或合并子视频前必须先调用本工具，并以返回清单为准，
    不得自行推断顺序。
    """
    refs = [str(s or "").strip() for s in (sources or []) if str(s or "").strip()]
    if len(refs) < 2:
        return "错误：请至少提供 2 个音频或视频引用。"
    resolved, failed = [], []
    for ref in refs:
        media, err = resolve_media_source(ref, AUDIO_SUFFIXES + VIDEO_SUFFIXES, "媒体")
        if err:
            failed.append(f"{ref}（{err[len('错误：'):]}）")
        else:
            kind = "音频" if media["path"].suffix.lower() in AUDIO_SUFFIXES else "视频"
            resolved.append((ref, media["path"].name, kind))
    if failed:
        return "错误：以下引用无法读取，本次未返回顺序：\n" + "\n".join(
            f"  - {item}" for item in failed)
    order = sorted(resolved, key=lambda x: naming.natural_key(x[1]))
    result_refs = [x[0] for x in order]
    changed = result_refs != refs
    lines = [f"排序结果（共 {len(order)} 项，按文件名编号升序）："]
    for i, (ref, name, kind) in enumerate(order, start=1):
        lines.append(f"  {i}. {ref}（{kind}，{name}）")
    if changed:
        lines.append("已重排：传入顺序与编号顺序不同，请按上述结果使用。")
    lines.append("可直接按此顺序逐段引用，或按此顺序传入 merge_videos。")
    return "\n".join(lines)


# ===== 合并 =====

def merge_local_videos(paths, out_path, on_percent=None):
    """按给定顺序合并本地视频，返回 (是否重编码, 错误文案)。"""
    try:
        reencoded = ffmpeg.merge_videos(paths, out_path, on_percent=on_percent)
        return reencoded, None
    except ffmpeg.FFmpegError as e:
        return False, f"错误：{e}"
    except Exception as e:
        return False, f"错误：视频合并失败：{type(e).__name__}: {e}"


@tool
def merge_videos(sources: list[str], path: str = "") -> str:
    """按文件名编号升序把多个子视频合并为一个长视频。

    参数：
      sources  视频引用列表（至少 2 项），每项为会话临时视频 key 或资产相对路径；
               允许两种来源混合
      path     可选。留空（默认）= 只合并到会话临时目录，随会话清理；
               仅当用户明确或可合理推断要求保存/留档时，才传资产相对路径
               （传目录则目录内自动命名，同名避让）

    合并顺序不信任传入顺序：内部始终按文件名编号自然排序（数字按数值比较），
    并优先无损 copy，流参数不一致时自动降级重编码。源文件不因合并被删除。
    """
    refs = [str(s or "").strip() for s in (sources or []) if str(s or "").strip()]
    if len(refs) < 2:
        return "错误：请至少提供 2 个视频，无法合并。"
    resolved, failed = [], []
    for ref in refs:
        media, err = resolve_media_source(ref, VIDEO_SUFFIXES, "视频")
        if err:
            failed.append(f"{ref}（{err[len('错误：'):]}）")
        else:
            resolved.append((ref, media["path"]))
    if failed:
        return "错误：以下视频无法读取，本次未合并：\n" + "\n".join(
            f"  - {item}" for item in failed)
    order = sorted(resolved, key=lambda x: naming.natural_key(x[1].name))
    paths = [p for _, p in order]
    want_asset = bool((path or "").strip())
    if want_asset:
        asset_root, err = _asset_root_or_error()
        if err:
            return err
        target, err = asset_paths.resolve_output_target(
            asset_root, path, default_dir="", default_prefix="合并",
            suffix=".mp4", allowed_suffixes=VIDEO_SUFFIXES, families={".m4v": ".mp4"})
        if err:
            return err
        target = _unique_path(target)
    else:
        temp_root, err = _session_root_or_error()
        if err:
            return err
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        target = _unique_path(temp_root / "videos" / f"合并-{stamp}.mp4")

    # 合并可能重编码整片（长片可达数分钟），登记进度供前端显示百分比与耗时
    # 延迟导入，避免 mediaops 与 video 包在模块加载阶段形成循环依赖
    from sources.video import progress as video_progress

    job = video_progress.begin(_get_session_id(), "merge_videos", "ffmpeg")
    video_progress.update(job, stage="encoding", percent=0)
    # copy 尝试失败会降级重编码，帧数从 0 重新开始；百分比只取历史最大值，避免回退
    last = {"pct": 0.0}

    def _on_pct(pct):
        last["pct"] = max(last["pct"], float(pct))
        video_progress.update(job, percent=round(min(99.0, last["pct"]), 1))

    try:
        reencoded, err = merge_local_videos(paths, target, on_percent=_on_pct)
    finally:
        video_progress.finish(job)
    if err:
        return err
    try:
        duration = round(ffmpeg.probe_duration(target), 2)
    except Exception:
        duration = 0
    try:
        size_bytes = target.stat().st_size
    except OSError:
        size_bytes = 0
    root = asset_root if want_asset else temp_root
    rel = asset_paths.rel_posix(root, target)
    if want_asset:
        _flag_file_ops({"tool": "merge_videos", "path": rel})
    _append_metadata({
        "tool": "merge_videos",
        "videos": [{
            "path": rel,
            "storage": "asset" if want_asset else "temp",
            "prompt": "按编号合并",
            "duration": duration,
            "size_bytes": size_bytes,
        }],
    })
    changed = [ref for ref, _ in order] != refs
    lines = [
        f"已合并视频（{'已保存到资产' if want_asset else '临时'}）：{rel}"
        f"（{len(paths)} 段，时长 {duration} 秒）",
        "实际合并顺序（文件名编号升序）：",
    ]
    lines += [f"  {i}. {ref}" for i, (ref, _) in enumerate(order, start=1)]
    if changed:
        lines.append("已按编号重排：传入顺序与编号顺序不同。")
    if reencoded:
        lines.append("已重编码：源流参数不一致，无损拼接失败后已自动转码（H.264 + AAC）。")
    else:
        lines.append("无损拼接：各片段流参数完全一致，已用 -c copy 直接拼接，未重编码。")
    if not want_asset:
        lines.append("提示：这是本次会话的临时结果，随会话清理；如需长期保存，请要求保存到资产目录。")
    return "\n".join(lines)


# ===== 调色（图片 / 视频共用相机风格预设，见 color.py）=====

# 调色源支持的图片后缀；输出只支持 png / jpg / webp（.bmp 源统一输出 png）
IMAGE_GRADE_SUFFIXES = (".png", ".jpg", ".jpeg", ".webp", ".bmp")
IMAGE_OUTPUT_SUFFIXES = (".png", ".jpg", ".webp")
_IMAGE_FAMILIES = {".jpeg": ".jpg", ".bmp": ".png"}
# 调色源支持的视频后缀；webm 容器不接受 H.264，输出统一归一为 mp4 / mov / mkv
VIDEO_GRADE_SUFFIXES = (".mp4", ".mov", ".mkv", ".webm")
VIDEO_OUTPUT_SUFFIXES = (".mp4", ".mov", ".mkv")
_VIDEO_FAMILIES = {".m4v": ".mp4", ".webm": ".mp4"}
# 视频调色输入上限：与视频超分保持一致（1GB）
GRADE_MAX_BYTES = 1024 * 1024 * 1024


def _same_path(a, b):
    """判断两个路径是否指向同一文件（解析失败按不同处理）。"""
    try:
        return Path(a).resolve() == Path(b).resolve()
    except OSError:
        return False


def _grade_target(media, path, *, output_suffixes, families, fallback_suffix,
                  default_dir, strict_suffix):
    """解析调色产物落点，返回 (目标路径, storage, 输出后缀, 归属根, 错误文案)。

    - `path` 为空 → 会话临时目录 `videos/调色-<源stem>-<时间戳>.<ext>`；
    - `path` 非空 → 资产目录：末段带扩展名即完整文件名，否则视为目录并自动命名；
    - strict_suffix=True（图片）时 `path` 带不支持的后缀直接报错，
      否则（视频）静默归一为容器支持的格式。
    """
    raw = (path or "").strip()
    src = media["path"]
    src_ext = src.suffix.lower()
    src_suffix = families.get(src_ext, src_ext)
    if src_suffix not in output_suffixes:
        src_suffix = fallback_suffix
    if not raw:
        temp_root, err = _session_root_or_error()
        if err:
            return None, None, None, None, err
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        target = Path(temp_root) / "videos" / f"调色-{src.stem}-{stamp}{src_suffix}"
        return _unique_path(target), "temp", src_suffix, Path(temp_root), None
    asset_root, err = _asset_root_or_error()
    if err:
        return None, None, None, None, err
    raw_ext = Path(raw).suffix.lower()
    given = families.get(raw_ext, raw_ext)
    if strict_suffix and given and given not in output_suffixes:
        allowed = " / ".join(s.lstrip(".") for s in output_suffixes)
        return None, None, None, None, (
            f"错误：调色输出仅支持 {allowed} 格式（收到 {raw_ext}）。")
    suffix = given if given in output_suffixes else src_suffix
    # 末段无扩展名一律视为目录（如 path="调色"），由 resolve_output_target 自动命名
    dir_path = raw if raw.endswith("/") or raw_ext else raw + "/"
    target, err = asset_paths.resolve_output_target(
        asset_root, dir_path, default_dir=default_dir,
        default_prefix=f"调色-{src.stem}", default_stem=f"调色-{src.stem}",
        suffix=suffix, allowed_suffixes=output_suffixes, families=families)
    if err:
        return None, None, None, None, err
    if _same_path(target, src):
        return None, None, None, None, (
            "错误：调色输出路径与源文件相同，调色产物必须保存为新文件。")
    return _unique_path(target), "asset", suffix, Path(asset_root), None


def _grade_error(exc, label):
    """调色失败的统一中文提示：磁盘写满单独识别，源文件始终保持完好。"""
    if fs_atomic.is_disk_full(exc):
        return (f"错误：磁盘空间不足（disk_full），{label}产物未写入，"
                "源文件未受影响；请清理空间后重试。")
    if isinstance(exc, ffmpeg.FFmpegError):
        return f"错误：{label}失败：{exc}"
    return f"错误：{label}失败：{type(exc).__name__}: {exc}"


def _color_style_answer(kind, style):
    """查询工具的返回口径：中文名 + ID + 定位 + 修改入口，供命名与回答直接引用。"""
    return (f"当前{kind}调色风格：{style['label']}（{style['id']}）—— {style['description']}\n"
            f"修改入口：设置 → 图片视频生成 → 调色 → {kind}调色风格。")


@tool
def get_image_color_style() -> str:
    """查询设置页当前选中的「图片调色风格」，返回风格中文名、ID 与定位描述。

    grade_image 不接受风格参数，本工具用于在调色前确认当前风格；
    需要按风格命名调色产物（如 调色图片/主角_调色(哈苏).png）时，
    先调用本工具拿到风格中文名再拼文件名，不要凭记忆猜测。
    """
    style = color.resolve_style(app_core.get_image_config().get("color_style"))
    return _color_style_answer("图片", style)


@tool
def get_video_color_style() -> str:
    """查询设置页当前选中的「视频调色风格」，返回风格中文名、ID 与定位描述。

    grade_video 不接受风格参数，本工具用于在调色前确认当前风格；
    需要按风格命名调色产物（如 调色视频/片段_调色(蔡司).mp4）时，
    先调用本工具拿到风格中文名再拼文件名，不要凭记忆猜测。
    """
    style = color.resolve_style(app_core.get_video_config().get("color_style"))
    return _color_style_answer("视频", style)


@tool
def grade_image(source: str, path: str = "", quality: int = 95,
                keep_alpha: bool = True) -> str:
    """给图片按「设置页选定的相机风格」调色，产出新文件（不改动源文件）。

    风格由「设置 → 图片视频生成 → 调色 → 图片调色风格」决定，
    本工具不接受风格参数；用户要求换风格时，请让用户先在设置页改风格再重跑。

    参数：
      source      图片引用：会话临时文件或资产相对路径
                  （png / jpg / jpeg / webp / bmp）
      path        可选。留空 = 产物写入会话临时目录 videos/
                  调色-<源stem>-<时间戳>.<ext>（随会话清理）；
                  传资产相对路径 = 写入资产目录：末段带扩展名即完整文件名
                  （仅 png / jpg / webp），否则视为目录并自动命名
      quality     JPG / WEBP 质量 1~100（默认 95）；PNG 输出为无损、忽略该值
      keep_alpha  是否保留透明通道（默认 true，仅 PNG / WEBP 有意义）

    输出格式由目标文件名决定：不带扩展名时沿用源格式（.jpeg → .jpg、.bmp → .png）。
    源文件不会被覆盖：目标与源相同会直接报错，同名已存在时自动避让。
    """
    media, err = resolve_media_source(source, IMAGE_GRADE_SUFFIXES, "图片")
    if err:
        return err
    try:
        quality_val = int(quality)
    except (TypeError, ValueError):
        return "错误：quality 必须是 1~100 的整数。"
    if not 1 <= quality_val <= 100:
        return f"错误：quality 需在 1~100 之间，收到 {quality}。"

    # 延迟导入，避免 mediaops 与 imggen 在模块加载阶段互相牵扯
    from sources.imggen.image_io import probe_image_info

    src_info, info_err = probe_image_info(media["path"])
    if info_err:
        return f"错误：{info_err}"

    target, storage, suffix, root, err = _grade_target(
        media, path, output_suffixes=IMAGE_OUTPUT_SUFFIXES,
        families=_IMAGE_FAMILIES, fallback_suffix=".png", default_dir="images",
        strict_suffix=True)
    if err:
        return err

    style = color.resolve_style(app_core.get_image_config().get("color_style"))
    part = target.with_name(target.name + ".part")
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        ffmpeg.grade_image(media["path"], part, color.filter_chain(style), suffix,
                           quality=quality_val, keep_alpha=bool(keep_alpha))
        out_info, out_err = probe_image_info(part)
        if out_err:
            raise ValueError(out_err)
        if (out_info.get("width"), out_info.get("height")) != (
                src_info.get("width"), src_info.get("height")):
            raise ValueError("调色产物尺寸与源不一致")
        os.replace(part, target)
    except Exception as e:
        _unlink_quietly(part)
        return _grade_error(e, "图片调色")

    try:
        size_bytes = target.stat().st_size
    except OSError:
        size_bytes = 0
    rel = asset_paths.rel_posix(root, target)
    if storage == "asset":
        _flag_file_ops({"tool": "grade_image", "path": rel})
    _append_metadata({"tool": "grade_image", "images": [{
        "path": rel,
        "storage": storage,
        "prompt": f"调色（{style['label']}）",
        "size_bytes": size_bytes,
    }]})

    where = "已保存到资产" if storage == "asset" else "临时"
    lines = [
        f"已完成图片调色（{where}）：{rel}",
        f"  源：{source}",
        f"  风格：{style['label']}（{style['id']}）—— {style['description']}",
        (f"  输出：{out_info.get('width')}x{out_info.get('height')}"
         f"，{size_bytes} 字节，格式 {suffix.lstrip('.').upper()}"),
    ]
    if storage != "asset":
        lines.append("提示：这是本次会话的临时结果，随会话清理；"
                     "如需长期保存，请要求保存到资产目录。")
    return "\n".join(lines)


@tool
def grade_video(source: str, path: str = "", crf: int = 12,
                keep_audio: bool = True) -> str:
    """给整段视频按「设置页选定的相机风格」调色，产出新文件（不改动源文件）。

    风格由「设置 → 图片视频生成 → 调色 → 视频调色风格」决定，
    本工具不接受风格参数；用户要求换风格时，请让用户先在设置页改风格再重跑。

    参数：
      source      视频引用：会话临时视频 key（videos/…）、资产相对路径或聊天附件名
                  （mp4 / mov / mkv / webm）
      path        可选。留空 = 产物写入会话临时目录 videos/
                  调色-<源stem>-<时间戳>.mp4（随会话清理）；
                  传资产相对路径 = 写入资产目录：末段带扩展名即完整文件名，
                  否则视为目录并自动命名
      crf         输出画质 12~23（默认 12，与原超分产物一致；越小越清晰、体积越大）
      keep_audio  是否保留音轨（默认 true，音轨原样 -c:a copy 透传）

    调色为整段处理，不做分段；源文件不会被覆盖（目标与源相同直接报错，
    同名已存在自动避让）。单次输入上限 1GB，超长可先用 clip_video 分段。
    """
    media, err = resolve_media_source(source, VIDEO_GRADE_SUFFIXES, "视频")
    if err:
        return err
    src = media["path"]
    try:
        size_bytes = src.stat().st_size
    except OSError:
        return "错误：无法读取源视频文件。"
    if size_bytes > GRADE_MAX_BYTES:
        return "错误：源视频超过 1GB，请先用 clip_video 分段后再调色。"
    try:
        crf_val = int(crf)
    except (TypeError, ValueError):
        return "错误：crf 必须是 12~23 的整数。"
    if not 12 <= crf_val <= 23:
        return f"错误：crf 需在 12~23 之间，收到 {crf}。"

    try:
        info = ffmpeg.probe_video_info(src)
    except ffmpeg.FFmpegError as e:
        return f"错误：无法读取源视频信息：{e}"
    duration = float(info.get("duration") or 0)
    if duration <= 0:
        return "错误：无法读取视频时长。"
    total_frames = int(info.get("total_frames_estimated") or 0)

    target, storage, suffix, root, err = _grade_target(
        media, path, output_suffixes=VIDEO_OUTPUT_SUFFIXES,
        families=_VIDEO_FAMILIES, fallback_suffix=".mp4", default_dir="videos",
        strict_suffix=False)
    if err:
        return err

    keep_audio = bool(keep_audio)
    style = color.resolve_style(app_core.get_video_config().get("color_style"))
    # 延迟导入，避免 mediaops 与 video 包在模块加载阶段形成循环依赖
    from sources.video import progress as video_progress

    job = video_progress.begin(_get_session_id(), "grade_video",
                               f"ffmpeg:{style['id']}")
    video_progress.update(job, stage="encoding", percent=0)
    part = target.with_name(target.name + ".part")
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        ffmpeg.grade_video(
            src, part, color.filter_chain(style), suffix,
            crf=crf_val, keep_audio=keep_audio, total_frames=total_frames,
            on_percent=lambda pct: video_progress.update(
                job, percent=round(float(pct), 1)))
        out_info = ffmpeg.probe_video_info(part)
        out_duration = float(out_info.get("duration") or 0)
        if abs(out_duration - duration) > 0.2:
            raise ValueError(
                f"调色产物时长 {out_duration:.2f} 秒与源 {duration:.2f} 秒不一致")
        if keep_audio and info.get("audio_streams"):
            _, src_audio = ffmpeg.probe_stream_signature(src)
            _, out_audio = ffmpeg.probe_stream_signature(part)
            if src_audio is None or out_audio != src_audio:
                raise ValueError("调色产物音轨与源不一致（应为 -c:a copy 原样透传）")
        os.replace(part, target)
    except Exception as e:
        _unlink_quietly(part)
        video_progress.finish(job)
        return _grade_error(e, "视频调色")
    video_progress.finish(job)

    try:
        size_bytes = target.stat().st_size
    except OSError:
        size_bytes = 0
    rel = asset_paths.rel_posix(root, target)
    if storage == "asset":
        _flag_file_ops({"tool": "grade_video", "path": rel})
    width = out_info.get("width") or info.get("width")
    height = out_info.get("height") or info.get("height")
    fps = out_info.get("fps") or info.get("fps")
    _append_metadata({"tool": "grade_video", "videos": [{
        "path": rel,
        "storage": storage,
        "prompt": f"调色（{style['label']}）",
        "width": width,
        "height": height,
        "duration": round(out_duration, 2),
        "fps": fps,
        "size_bytes": size_bytes,
        "color_style": style["id"],
    }]})

    where = "已保存到资产" if storage == "asset" else "临时"
    lines = [
        f"已完成视频调色（{where}）：{rel}",
        f"  源：{source}",
        f"  风格：{style['label']}（{style['id']}）—— {style['description']}",
        (f"  输出：{width}x{height}，时长 {round(out_duration, 2)} 秒，"
         f"大小 {size_bytes} 字节，音轨{'保留' if keep_audio else '已去除'}"),
    ]
    if storage != "asset":
        lines.append("提示：这是本次会话的临时结果，随会话清理；"
                     "如需长期保存，请要求保存到资产目录。")
    return "\n".join(lines)


MEDIA_TOOLS = [split_audio, clip_audio, clip_video, extract_video_audio,
               remove_video_audio, replace_video_audio,
               extract_video_frames, get_video_info, get_audio_info,
               sort_media, merge_videos, grade_image, grade_video,
               get_image_color_style, get_video_color_style]
