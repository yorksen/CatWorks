#!/usr/bin/env python
"""tools.py — 媒体操作 @tool：切分音频、提取首尾帧、排序、合并视频

职责单一：把「本地音频 → 编号切片 → 逐段参考生成 → 按编号合并」链路中
与 LLM 交互的四个工具集中一处；实际编解码与路径规则分别复用
sources/mediaops/ffmpeg.py 与 naming.py，避免与 Web 端右键菜单重复实现。

所有路径都由 asset_paths.session_temp_root 与当前会话资产根实时解析，
不保存任何模块级「当前会话」状态。
"""

import shutil
from datetime import datetime
from pathlib import Path

from langchain_core.tools import tool

from sources.agents.agent_context import (
    _append_metadata,
    _flag_file_ops,
    _get_assets_root,
    _get_session_id,
)
from sources.core import app_core, asset_paths
from sources.mediaops import ffmpeg, naming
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

def split_local_audio(src, out_dir, segment_seconds):
    """把本地音频等长切到 out_dir（先清空重切），返回 (切片列表, 错误文案)。

    实现为循环调用 ffmpeg.clip_media（audio_codec="pcm_s16le" 统一输出 wav），
    是 ffmpeg 层唯一截取原语 clip_media 的批量包装。
    """
    src = Path(src)
    out_dir = Path(out_dir)
    try:
        if out_dir.exists():
            shutil.rmtree(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
    except Exception as e:
        return None, f"错误：清理旧切片目录失败：{type(e).__name__}: {e}"

    try:
        total = ffmpeg.probe_duration(src)
    except ffmpeg.FFmpegError as e:
        return None, f"错误：{e}"

    if total <= 0:
        try:
            shutil.rmtree(out_dir)
        except OSError:
            pass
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
        for p in segments:
            try:
                p.unlink()
            except OSError:
                pass
        try:
            shutil.rmtree(out_dir)
        except OSError:
            pass
        return None, f"错误：{e}"
    except Exception as e:
        for p in segments:
            try:
                p.unlink()
            except OSError:
                pass
        try:
            shutil.rmtree(out_dir)
        except OSError:
            pass
        return None, f"错误：音频切分失败：{type(e).__name__}: {e}"

    if not segments:
        try:
            shutil.rmtree(out_dir)
        except OSError:
            pass
        return None, "错误：音频切分后没有产出任何切片。"
    return segments, None


def _split_out_dir(media):
    """按来源解析切片目录：临时侧 audio_split/<源key无后缀>/，资产侧 <源stem>_splits/。"""
    suffix = media["path"].suffix
    if media["storage"] == "temp":
        parts, _ = asset_paths.normalize_rel(media["ref"])
        parts = parts or [media["path"].name]
        last = Path(parts[-1])
        return media["root"] / "audio_split" / Path(*parts[:-1]) / last.stem
    return media["path"].parent / f"{media['path'].stem}_splits"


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
def split_audio(source: str, segment_seconds: int = 0) -> str:
    """把本地音频按固定秒数切成编号子音频（seg_001.wav、seg_002.wav…）。

    参数：
      source          音频引用：会话临时音频 key（聊天上传）或资产相对路径
                      （如 "music/theme.mp3"）；支持 wav / mp3 / m4a / aac
      segment_seconds 切分长度（秒）；0/留空 = 按生效规则自动解析
                      （设置页「跟随模型」取当前视频模型音频上限，手动档位按设置值）

    输出统一转码为 wav，编号与源音频时间轴严格一一对应；同一源重复切分
    会先清空旧切片目录再重切。返回正文按编号升序列出每个切片的 key/相对
    路径与时长，作为后续逐段参考生成的唯一顺序依据。

    切片默认写入会话临时目录（资产音频写在其文件旁的 <源stem>_splits/）；
    均随会话/用户清理，不会自动落盘到资产。
    """
    media, err = resolve_media_source(source, AUDIO_SUFFIXES, "音频")
    if err:
        return err
    seconds, err = resolve_split_seconds(segment_seconds)
    if err:
        return err
    out_dir = _split_out_dir(media)
    segments, err = split_local_audio(media["path"], out_dir, seconds)
    if err:
        return err
    total = 0.0
    try:
        total = round(ffmpeg.probe_duration(media["path"]), 2)
    except Exception:
        pass
    durations = _segment_durations(segments)
    if media["storage"] == "asset":
        _flag_file_ops({"tool": "split_audio", "path": asset_paths.rel_posix(media["root"], out_dir)})
    rels = [asset_paths.rel_posix(media["root"], p) for p in segments]
    lines = [
        f"已切分音频：{source}（共 {len(segments)} 段，切分长度 {seconds} 秒，源时长 {total} 秒）",
        "切片清单（按编号升序，逐段参考请严格按此顺序）：",
    ]
    start = 0.0
    for i, (rel, dur) in enumerate(zip(rels, durations), start=1):
        end = start + (dur or seconds)
        lines.append(f"  {i}. {rel}｜{round(start, 2)}s–{round(end, 2)}s")
        start = end
    lines.append("下一步：逐段把上列切片作为 generate_video 的 audio_url，"
                 "并按 seg 编号为每段传 name=\"<主题>_seg_NNN\"。")
    return "\n".join(lines)


# ===== 音频截取 =====

def clip_local_media(src, out_path, start_second, duration):
    """截取本地媒体片段，返回 (输出 Path, 错误文案)。"""
    try:
        out = ffmpeg.clip_media(src, out_path, start_second, duration)
        return out, None
    except ffmpeg.FFmpegError as e:
        return None, f"错误：{e}"
    except Exception as e:
        return None, f"错误：媒体截取失败：{type(e).__name__}: {e}"


@tool
def clip_media(source: str, start_second: float, duration: float, path: str = "") -> str:
    """从音频或视频中截取指定时间段。

    参数：
      source       媒体引用：会话临时 key（音频如 "audio/my_bgm.mp3"、
                   视频如 "videos/xxx.mp4"）或资产相对路径；音视频都支持
      start_second 起始秒数（含）；支持小数秒（如 3.2），≥ 0
      duration     截取时长（秒）；必须 > 0，建议不要超过 15 秒（参考音频上限）
      path         可选。留空（默认）= 输出到会话临时目录 clips/；
                   用户明确要求落盘时传资产相对路径

    典型用途：参考音频场景中，用户告知「歌词从 3 秒开始」，用本工具先截出
    纯歌词片段，再把截出的片段作为 generate_video 的 audio_url，可避免 wan3.0
    在开头就跟着伴奏瞎唱。

    失败返回「错误：」开头的中文说明，不留半成品。
    """
    media, err = resolve_media_source(
        source, AUDIO_SUFFIXES + VIDEO_SUFFIXES, "媒体")
    if err:
        return err
    try:
        start_s = float(start_second)
        dur = float(duration)
    except (TypeError, ValueError):
        return "错误：start_second 与 duration 必须是数字秒。"
    if start_s < 0:
        return f"错误：start_second 不能为负数，收到 {start_second}。"
    if dur <= 0:
        return f"错误：duration 必须大于 0，收到 {duration}。"

    want_asset = bool((path or "").strip())
    if want_asset:
        asset_root, err = _asset_root_or_error()
        if err:
            return err
        # 后缀跟随源文件（避免改封装格式引发额外转码）
        suffix = media["path"].suffix or ".mp3"
        target, err = asset_paths.resolve_output_target(
            asset_root, path, default_dir="clips", default_prefix="片段",
            suffix=suffix, allowed_suffixes=AUDIO_SUFFIXES + VIDEO_SUFFIXES)
        if err:
            return err
        target = _unique_path(target)
    else:
        temp_root, err = _session_root_or_error()
        if err:
            return err
        suffix = media["path"].suffix or ".mp3"
        stem = media["path"].stem
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        target = _unique_path(
            temp_root / "clips" / f"{stem}_{stamp}{suffix}")

    clipped, err = clip_local_media(media["path"], target, start_s, dur)
    if err:
        return err

    try:
        size_bytes = clipped.stat().st_size
    except OSError:
        size_bytes = 0

    root = asset_root if want_asset else temp_root
    rel = asset_paths.rel_posix(root, clipped)
    if want_asset:
        _flag_file_ops({"tool": "clip_media", "path": rel})
    try:
        real_dur = round(ffmpeg.probe_duration(clipped), 2)
    except Exception:
        real_dur = round(dur, 2)

    _append_metadata({
        "tool": "clip_media",
        "clip": {
            "path": rel,
            "storage": "asset" if want_asset else "temp",
            "source": source,
            "start_second": round(start_s, 2),
            "duration": real_dur,
            "size_bytes": size_bytes,
        },
    })

    lines = [
        f"已截取媒体片段（{'已保存到资产' if want_asset else '临时'}）：",
        f"  源：{source}",
        f"  时间段：{round(start_s, 2)}s–{round(start_s + dur, 2)}s（请求时长 {round(dur, 2)}s，实际 {real_dur}s）",
        f"  输出：{rel}",
    ]
    if not want_asset:
        lines.append("提示：这是本次会话的临时结果，随会话清理；如需长期保存，请要求保存到资产目录。")
    return "\n".join(lines)


# ===== 首尾帧提取 =====

def _unique_path(target):
    """返回不存在的目标路径；同名时追加 (1)(2)…"""
    target = Path(target)
    parent, stem, suffix = target.parent, target.stem, target.suffix
    candidate = target
    for i in range(50):
        if i:
            candidate = parent / f"{stem} ({i}){suffix}"
        if not candidate.exists():
            return candidate
    return target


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
      source  视频引用：会话临时视频 key（videos/….mp4）或资产相对路径

    在抽帧（at:/frame:）或截取（clip_media）前调用，可了解视频时长以选择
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

def merge_local_videos(paths, out_path):
    """按给定顺序合并本地视频，返回 (是否重编码, 错误文案)。"""
    try:
        reencoded = ffmpeg.merge_videos(paths, out_path)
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

    reencoded, err = merge_local_videos(paths, target)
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
    if not want_asset:
        lines.append("提示：这是本次会话的临时结果，随会话清理；如需长期保存，请要求保存到资产目录。")
    return "\n".join(lines)


MEDIA_TOOLS = [split_audio, clip_media, extract_video_frames, get_video_info, sort_media, merge_videos]
