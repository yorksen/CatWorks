#!/usr/bin/env python
"""tools.py — 视频生成 @tool 定义

职责单一：向 ReAct 智能体暴露 generate_video / video_gen_guide，并负责：
  - 按固定顺序做参数校验（命中即返回中文错误，不发起任何请求、不落盘）；
  - 按模型能力画像拒绝不支持的生成方式，对仅规格超限的参数就近降级并明确告知；
  - 默认把结果写入会话临时目录，仅当用户要求保存/留档时才写会话资产目录；
  - 通过 agent_context 的 file_ops / metadata 把视频路径回流给前端。

所有会话相关路径实时取自 contextvars 与 paths.SESSION_FILES_DIR，
不保存任何模块级「当前会话」状态，保证 A/B 会话并发互不影响。
"""

from pathlib import Path
import shutil
from urllib.parse import urlsplit

from langchain_core.tools import tool

from sources.agents.agent_context import (
    _append_metadata,
    _flag_file_ops,
    _get_assets_root,
    _get_reference_images,
    _get_session_id,
)
from sources.core import asset_paths, app_core, prompt_enhancers
from sources.imggen import image_io
from sources.media import media_io
from sources.mediaops import ffmpeg as media_ffmpeg
from sources.mediaops.resolve import resolve_media_source
from sources.osshost import client as oss_client
from sources.video import capabilities, client, progress, video_io

MAX_PROMPT_CHARS = 5000
# 视频参考图/首尾帧单张上限（wan3.0-video 官方 20MB，与图像编辑的 10MB 不同）
VIDEO_IMAGE_MAX_BYTES = 20 * 1024 * 1024
_MP4_SUFFIXES = (".mp4",)
_AUDIO_SCHEMES = ("https", "oss")
# 参考音频单段上限（wan3.0-video 官方：1~15 秒、≤15MB）
AUDIO_REF_MAX_BYTES = 15 * 1024 * 1024
_BAD_NAME_CHARS = str.maketrans({c: "_" for c in '\\/:*?"<>|'})


def _config_or_error():
    """读取视频配置；未配置时返回 (None, 错误文案)。视频 Key 不回退其他分组。"""
    cfg = app_core.get_video_config()
    if not cfg.get("api_key"):
        return None, ("错误：尚未配置视频生成的 DashScope API Key，"
                      "请在「设置 → 视频生成模型」中填写（不会复用大模型或图像分组的 Key）。")
    if not cfg.get("model"):
        return None, ("错误：尚未配置视频生成模型，"
                      "请在「设置 → 视频生成模型」中选择模型。")
    return cfg, None


def _check_prompt(prompt):
    text = (prompt or "").strip()
    if not text:
        return None, "错误：prompt 不能为空。"
    if len(text) > MAX_PROMPT_CHARS:
        return None, f"错误：prompt 过长（最多 {MAX_PROMPT_CHARS} 字符）。"
    return text, None


def _session_temp_root():
    """当前会话临时目录 SessionFiles/<sid>；缺少会话或创建失败返回 (None, 错误)。"""
    return asset_paths.session_temp_root(_get_session_id())


def _asset_root_or_error():
    root = _get_assets_root()
    if root is None:
        return None, "错误：当前没有可用的会话资产目录，无法保存视频。请先建立会话后再试。"
    try:
        return Path(root).resolve(), None
    except Exception:
        return None, "错误：当前没有可用的会话资产目录，无法保存视频。请先建立会话后再试。"


def _resolve_temp_target(root):
    """临时模式目标：<sid>/videos/视频-<YYYYMMDD-HHmmss>.mp4。"""
    return asset_paths.resolve_output_target(
        root, "",
        default_dir="videos", default_prefix="视频", suffix=".mp4",
        allowed_suffixes=_MP4_SUFFIXES, families={".m4v": ".mp4"},
    )


def _resolve_asset_target(root, path):
    """资产模式目标：按用户给出的资产相对路径解析。"""
    return asset_paths.resolve_output_target(
        root, path,
        default_dir="", default_prefix="视频", suffix=".mp4",
        allowed_suffixes=_MP4_SUFFIXES, families={".m4v": ".mp4"},
    )


def _supports_last_frame(model, profile):
    """首尾帧能力：画像显式开启，或模型名含 kf2v。"""
    return "last_frame" in profile.tasks or "kf2v" in (model or "").lower()


def _check_audio(url):
    """参考音频协议与后缀校验，返回 None 或错误文案。"""
    text = (url or "").strip()
    if not text:
        return None
    try:
        parts = urlsplit(text)
    except Exception:
        return "错误：参考音频地址不合法。"
    scheme = (parts.scheme or "").lower()
    if scheme not in _AUDIO_SCHEMES:
        return ("错误：参考音频仅支持公网 https:// 或 oss:// 地址；"
                "DashScope 不支持本地音频、data: 或 file:// 上传。")
    path = (parts.path or "").lower()
    if Path(path).suffix not in media_io.REF_AUDIO_SUFFIXES:
        return "错误：参考音频仅支持 wav / mp3。"
    return None


def _clean_output_name(name):
    """清洗产物主名：非法字符替换为 _，去空白，最长 60 字符。"""
    text = str(name or "").strip().translate(_BAD_NAME_CHARS).strip("._ ")
    return text[:60]


def _apply_output_name(target, name):
    """把用户指定的 name 应用到已解析的目标路径（保留目录与后缀）。"""
    clean = _clean_output_name(name)
    if not clean:
        return target
    return Path(target).parent / f"{clean}{Path(target).suffix or '.mp4'}"


def _is_public_audio(text):
    try:
        return (urlsplit(text).scheme or "").lower() in _AUDIO_SCHEMES
    except Exception:
        return False


def _prepare_audio_ref(audio_ref, profile):
    """解析参考音频，返回 (最终音频地址, OSS 对象键或 None, 错误文案)。

    - 公网 https/oss URL：原样返回（行为不变）；
    - 本地音频（会话临时 key 或资产相对路径）：校验时长/大小后上传 OSS，
      返回 2 小时签名 URL 与对象键（调用方在 finally 中删除）。
    """
    text = (audio_ref or "").strip()
    if not text:
        return "", None, None
    if not profile.audio_input:
        return "", None, None
    if _is_public_audio(text):
        return text, None, _check_audio(text)
    try:
        scheme = (urlsplit(text).scheme or "").lower()
    except Exception:
        scheme = ""
    if scheme:
        # 非 https/oss 的其他协议（file://、data: 等）保持原有拒绝提示
        return "", None, _check_audio(text)
    media, err = resolve_media_source(text, media_io.REF_AUDIO_SUFFIXES, "参考音频")
    if err:
        return "", None, err
    src = media["path"]
    try:
        size_bytes = src.stat().st_size
    except OSError:
        return "", None, "错误：无法读取参考音频文件。"
    if size_bytes > AUDIO_REF_MAX_BYTES:
        return "", None, "错误：参考音频文件超过 15MB，请改用更短的片段。"
    try:
        duration = media_ffmpeg.probe_duration(src)
    except media_ffmpeg.FFmpegError as e:
        return "", None, f"错误：无法读取参考音频时长：{e}"
    limit = int(profile.audio_max_seconds or 0)
    if limit and duration > limit + 0.05:
        return "", None, (f"错误：参考音频时长 {round(duration, 2)} 秒超过当前模型上限 "
                          f"{limit} 秒；请先调用 split_audio 切分，再逐段生成。")
    cfg = oss_client.load_oss_config()
    missing = oss_client.missing_fields(cfg)
    if missing:
        return "", None, (f"错误：参考本地音频需先配置 OSS 媒体托管"
                          f"（设置页 → 外部服务，缺少：{'、'.join(missing)}），"
                          "或改传公网音频 URL。")
    url, key, err = oss_client.upload_local(src, sid=_get_session_id())
    if err:
        return "", None, f"错误：参考音频上传 OSS 失败：{err}"
    return url, key, None


def _resolve_images(refs, root, registry):
    """把首帧/尾帧/参考图逐个解析为 data URI，返回 (列表, 错误文案)。"""
    uris = []
    for ref in refs:
        p, why = asset_paths.resolve_reference(ref, root, registry)
        if p is None:
            return None, (f"错误：{why}。\n"
                          + asset_paths.available_refs(root, registry,
                                                       image_io.IMAGE_INPUT_SUFFIXES, label="参考图"))
        kind, reason = image_io.validate_reference(p, max_bytes=VIDEO_IMAGE_MAX_BYTES)
        if reason:
            return None, f"错误：{reason}（{ref}）"
        try:
            uris.append(image_io.to_data_uri(p))
        except ValueError as e:
            return None, f"错误：{e}"
    return uris, None


@tool
def generate_video(prompt: str, path: str = "", duration: int = 0, resolution: str = "",
                   ratio: str = "", first_frame: str = "", last_frame: str = "",
                   references: list[str] = None, audio_url: str = "",
                   name: str = "") -> str:
    """视频生成：调用 DashScope 云端视频模型生成 MP4 视频。

    参数：
      prompt       视频描述（中文或英文均可，越具体越好）；不要超过 5000 字符
      path         可选。留空（默认）= 只生成到本次会话的临时目录，随会话清理；
                   仅当用户明确或可合理推断要求保存/留档/放进资产时，才传资产相对路径
                   （如 "videos/cat.mp4"；只传文件名时落在资产根；传目录则目录内自动命名）
      duration     视频时长（秒）；0 表示使用模型默认值
      resolution   480P / 720P / 1080P；留空由模型默认
      ratio        16:9 / 9:16 / 1:1；留空由模型默认；首帧模式该值被忽略
      first_frame  首帧图片：资产相对路径、外部拖入图片原名或落盘 key
      last_frame   尾帧图片，规则同 first_frame；必须与 first_frame 同时提供
      references   参考图列表（主体/风格参考）；与 first_frame 互斥
      audio_url    参考音频：公网 https:// 或 oss:// 的 wav / mp3（1~15 秒、≤15MB），
                   也接受会话临时音频 key 或资产相对路径（需先配置 OSS 媒体托管）
      name         可选。产物文件主名（不含目录与后缀）；分段成片时传
                   "<主题>_seg_NNN" 且编号与所参考的子音频完全同号

    视频生成通常需要数分钟到数十分钟，请勿重复调用。成功后返回存储位置与规格；
    失败返回以「错误：」开头的中文说明（失败不产生文件）。"""
    cfg, err = _config_or_error()
    if err:
        return err
    model = cfg["model"]
    temp_root, err = _session_temp_root()
    if err:
        return err
    want_asset = bool((path or "").strip())
    if want_asset:
        asset_root, err = _asset_root_or_error()
        if err:
            return err
        target, err = _resolve_asset_target(asset_root, path)
        if err:
            return err
    else:
        asset_root = None
        target, err = _resolve_temp_target(temp_root)
        if err:
            return err
    target = _apply_output_name(target, name)
    text, err = _check_prompt(prompt)
    if err:
        return err
    refs = [str(r).strip() for r in (references or []) if str(r).strip()]
    first = (first_frame or "").strip()
    last = (last_frame or "").strip()
    if first and refs:
        return "错误：首帧与参考图是两种不同的生成方式，不能同时提供。"
    if last and not first:
        return "错误：使用尾帧时必须同时提供首帧。"
    profile = capabilities.profile_for(model)
    if last and not _supports_last_frame(model, profile):
        return (f"错误：当前模型 {model} 不支持尾帧，可改用仅首帧，"
                "或更换支持首尾帧的模型（名称含 kf2v）。")
    if refs:
        if profile.ref_images_max <= 0:
            return f"错误：当前模型 {model} 不支持参考图，请改用首帧或更换模型。"
        if len(refs) > profile.ref_images_max:
            return (f"错误：模型 {model} 最多支持 {profile.ref_images_max} 张参考图"
                    f"（当前 {len(refs)} 张）。")
    audio = (audio_url or "").strip()
    if audio and not profile.audio_input:
        return f"错误：当前模型 {model} 不支持参考音频，请更换支持音频的模型。"
    # 规格归一：只做就近降级，不擅自换模型
    final_duration, degrade_duration = capabilities.nearest_duration(profile, duration)
    final_resolution, degrade_resolution = capabilities.nearest_resolution(profile, resolution)
    final_ratio, degrade_ratio = capabilities.nearest_ratio(profile, ratio)
    degradations = [d for d in (degrade_duration, degrade_resolution, degrade_ratio) if d]
    if ratio and (first or last):
        degradations.append("首帧模式下画幅由首帧决定，已忽略 ratio")
        final_ratio = ""
    # 参考图解析：资产根优先；临时模式下没有资产根时退化为临时目录（外部素材仍可用）
    registry = _get_reference_images() or {}
    ref_root = asset_root if asset_root is not None else (_get_assets_root() or temp_root)
    frames_and_refs = [r for r in (first, last) if r] + refs
    uris, err = _resolve_images(frames_and_refs, ref_root, registry)
    if err:
        return err
    first_uri = last_uri = ""
    idx = 0
    if first:
        first_uri = uris[idx]
        idx += 1
    if last:
        last_uri = uris[idx]
        idx += 1
    ref_uris = uris[idx:]

    job = progress.begin(_get_session_id(), "generate_video", model)

    def on_progress(stage=None, task_status=None, elapsed=None):
        progress.update(job, stage=stage, task_status=task_status, elapsed=elapsed)

    # 本地音频：仅在提交生成前上传 OSS，任务结束（成功/失败）立即删除对象
    oss_key = None
    try:
        audio, oss_key, err = _prepare_audio_ref(audio, profile)
        if err:
            return err
        try:
            result = client.generate_video(
                text, model=model, profile=profile, api_key=cfg["api_key"],
                duration=final_duration, resolution=final_resolution, ratio=final_ratio,
                first_frame=first_uri or None, last_frame=last_uri or None,
                references=ref_uris, audio_url=audio,
                timeout=cfg.get("timeout") or 1800, on_progress=on_progress)
        except client.VideoGenError as e:
            return f"错误：{e}"
        progress.update(job, stage="downloading", download_received=0, download_total=0)
        final, size_bytes, err = video_io.download_to_target(
            result["video_url"], asset_root or temp_root, target,
            on_chunk=lambda received, total: progress.update(
                job, download_received=received, download_total=total))
        if err:
            return err
        root = asset_root if want_asset else temp_root
        rel = asset_paths.rel_posix(root, final)
        if want_asset:
            _flag_file_ops({"tool": "generate_video", "path": rel})
        _append_metadata({
            "tool": "generate_video",
            "videos": [{
                "path": rel,
                "storage": "asset" if want_asset else "temp",
                "prompt": text,
                "duration": final_duration or 0,
                "resolution": final_resolution,
                "ratio": final_ratio,
                "size_bytes": size_bytes,
                "model": model,
                "elapsed": int(result.get("elapsed") or 0),
            }],
        })
        duration_text = f"{final_duration} 秒" if final_duration else "默认"
        res_text = final_resolution or "默认"
        ratio_text = final_ratio or "默认"
        where = "已保存到资产" if want_asset else "临时"
        head = (f"已生成视频（{where}）：{rel}（时长 {duration_text}，分辨率 {res_text}，"
                f"画幅 {ratio_text}，大小 {video_io.human_size(size_bytes)}，"
                f"模型 {model}，耗时 {int(result.get('elapsed') or 0)} 秒）")
        if degradations:
            head += "\n已降级：" + "；".join(degradations) + "。"
        if not want_asset:
            head += "\n提示：这是本次会话的临时结果，随会话清理；如需长期保存，请要求保存到资产目录。"
        return head
    finally:
        if oss_key:
            # 删除失败只记日志，不影响本次生成结果返回
            ok, why = oss_client.delete_object(oss_key)
            if not ok:
                print(f"[oss] 临时音频删除失败（{oss_key}）：{why}")
        progress.finish(job)


@tool
def save_video_to_assets(path: str, target_path: str = "") -> str:
    """把本次会话临时目录里的视频保存（复制）到资产目录，用于「落盘 / 留档 / 放进资产」。

    path：generate_video 返回的临时相对路径，如 videos/视频-20261104-212045.mp4。
    target_path：资产相对路径；留空时按 path 的同名相对位置写入资产（如 videos/同名.mp4）；
    传目录（如 "clips/"）则目录内沿用原文件名；后缀不符会按 .mp4 补齐；
    同名不覆盖，自动追加 (1)(2)。
    只复制、不删除临时文件，因此聊天里的临时视频仍可继续播放。
    """
    key = (path or "").strip()
    if not key:
        return "错误：请提供要保存的临时视频路径（如 videos/视频-….mp4）。"
    parts, err = asset_paths.normalize_rel(key)
    if err or not parts:
        return "错误：" + (err or "临时视频路径不合法。")
    if Path(parts[-1]).suffix.lower() not in _MP4_SUFFIXES:
        return ("错误：仅支持保存 MP4 视频（.mp4 / .m4v）；"
                "音频或其它文件不能通过本工具落盘。")
    temp_root, err = _session_temp_root()
    if err:
        return err
    src = temp_root.joinpath(*parts)
    if not src.is_file():
        return (f"错误：临时视频不存在：{key}。请确认路径来自 generate_video 的返回结果，"
                "且会话未被清理。")
    asset_root, err = _asset_root_or_error()
    if err:
        return err
    target, err = _resolve_asset_target(
        asset_root, (target_path or "").strip() or key)
    if err:
        return "错误：" + err
    fh, final, err = asset_paths.open_exclusive(asset_root, target)
    if err:
        return "错误：" + err
    ok = False
    try:
        with fh:
            with open(src, "rb") as f:
                shutil.copyfileobj(f, fh, 1024 * 1024)
        ok = True
    except Exception as e:
        return f"错误：保存视频到资产失败：{type(e).__name__}: {e}"
    finally:
        if not ok:
            try:
                final.unlink()
            except Exception:
                pass
    rel = asset_paths.rel_posix(asset_root, final)
    _flag_file_ops({"tool": "save_video_to_assets", "path": rel})
    return (f"已保存到资产：{rel}（来源临时视频 {key}，大小 "
            f"{video_io.human_size(src.stat().st_size)}）")


@tool
def video_gen_guide() -> str:
    """视频生成指南：在首次生成视频前先调用，了解参数格式、模型能力差异、存储规则与限制。"""
    return prompt_enhancers.get_video_ops_guide()


VIDEO_TOOLS = [video_gen_guide, generate_video, save_video_to_assets]
