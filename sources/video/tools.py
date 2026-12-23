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
import math
import os
import shutil
import uuid
from urllib.parse import urlsplit

import requests
from langchain_core.tools import tool

from sources.agents.agent_context import (
    _append_metadata,
    _flag_file_ops,
    _get_assets_root,
    _get_reference_images,
    _get_session_id,
)
from sources.core import asset_paths, app_core, fs_atomic, prompt_enhancers
from sources.imggen import comfy_templates, image_io
from sources.media import media_io
from sources.mediaops import ffmpeg as media_ffmpeg
from sources.mediaops.resolve import resolve_media_source
from sources.osshost import client as oss_client
from sources.video import (
    capabilities,
    client,
    comfy_client,
    progress,
    resize,
    upscale,
    video_io,
)

MAX_PROMPT_CHARS = 5000
# 视频参考图/首尾帧单张上限（wan3.0-video 官方 20MB，与图像编辑的 10MB 不同）
VIDEO_IMAGE_MAX_BYTES = 20 * 1024 * 1024
_MP4_SUFFIXES = (".mp4",)
# 视频编辑 / 延长的输入视频格式（官方 mp4 / mov）
_EDIT_VIDEO_SUFFIXES = (".mp4", ".m4v", ".mov")
_EDIT_REF_IMAGES_MAX = 10
_AUDIO_SCHEMES = ("https", "oss")
# 参考音频单段上限（wan3.0-video 官方：1~15 秒、≤15MB）
AUDIO_REF_MAX_BYTES = 15 * 1024 * 1024
# 视频超分：单次输入上限 60 秒，超长先分段
MAX_UPSCALE_SECONDS = 60
# 超分输入不接受这些协议；本地路径 / 附件名走 resolve_media_source
_UPSCALE_REJECT_SCHEMES = ("http", "https", "oss", "data", "file", "ftp")


def _config_or_error():
    """读取视频配置；未配置时返回 (None, 错误文案)。视频 Key 不回退其他分组。"""
    cfg = app_core.get_video_config()
    if cfg.get("provider") == "comfyui":
        if not (cfg.get("comfy_base_url") or "").strip():
            return None, ("错误：尚未配置视频 ComfyUI 地址，"
                          "请在「设置 → 视频生成模型」中填写。")
        return cfg, None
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


def _resolve_temp_target(root, stem_hint=""):
    """临时模式目标：<sid>/videos/<提示词摘要>-<YYYYMMDD-HHmmss>.mp4。

    stem_hint 为提示词生成的语义主干，为空时回退「视频」。
    """
    return asset_paths.resolve_output_target(
        root, "",
        default_dir="videos", default_prefix="视频", suffix=".mp4",
        allowed_suffixes=_MP4_SUFFIXES, families={".m4v": ".mp4"},
        default_stem=stem_hint,
    )


def _resolve_asset_target(root, path, stem_hint=""):
    """资产模式目标：按用户给出的资产相对路径解析；传目录时按 stem_hint 自动命名。"""
    return asset_paths.resolve_output_target(
        root, path,
        default_dir="", default_prefix="视频", suffix=".mp4",
        allowed_suffixes=_MP4_SUFFIXES, families={".m4v": ".mp4"},
        default_stem=stem_hint,
    )


def _upscale_config_or_error():
    """读取视频 ComfyUI 配置；超分只依赖视频 ComfyUI 地址，不看 provider。"""
    cfg = app_core.get_video_config()
    if not (cfg.get("comfy_base_url") or "").strip():
        return None, ("错误：尚未配置视频 ComfyUI 地址，"
                      "请在「设置 → 视频生成模型」中填写。")
    return cfg, None


def _upscale_template(cfg):
    """解析超分模板：配置模板 → 内置默认；返回 (模板, 错误文案)。"""
    wanted = (cfg.get("comfy_template_upscale") or "").strip()
    candidates = [wanted, comfy_templates.DEFAULT_BY_TASK["upscale"]]
    for tid in candidates:
        if not tid:
            continue
        tpl = comfy_templates.get_template(tid)
        if tpl and tpl.get("media") == "video" and tpl.get("task") == "upscale":
            return tpl, None
    return None, ("错误：尚未找到可用的视频超分 ComfyUI 模板，"
                  "请在「设置 → 视频生成模型 → 视频工作流模板」中配置，"
                  "或恢复内置模板 seedvr2_video_upscale。")


def _upscale_targets(template):
    """模板声明的目标档位；缺失时回退 720P / 1080P。"""
    data = template.get("upscale") if isinstance(template, dict) else None
    raw = (data or {}).get("targets") or ["720P", "1080P"]
    targets = []
    for item in raw:
        value = str(item or "").strip().upper()
        if value in ("720P", "1080P") and value not in targets:
            targets.append(value)
    return targets or ["720P", "1080P"]


def _resolve_upscale_temp_target(root, stem_hint=""):
    """超分临时目标：<sid>/videos/超分-<源主名>-<时间戳>.mp4。"""
    return asset_paths.resolve_output_target(
        root, "",
        default_dir="videos", default_prefix="超分", suffix=".mp4",
        allowed_suffixes=_MP4_SUFFIXES, families={".m4v": ".mp4"},
        default_stem=stem_hint,
    )


def _resolve_upscale_asset_target(root, path, stem_hint=""):
    """超分资产目标：按用户资产相对路径解析；传目录时自动命名。"""
    return asset_paths.resolve_output_target(
        root, path,
        default_dir="", default_prefix="超分", suffix=".mp4",
        allowed_suffixes=_MP4_SUFFIXES, families={".m4v": ".mp4"},
        default_stem=stem_hint,
    )


def _resolve_resize_temp_target(root, stem_hint=""):
    """放大临时目标：<sid>/videos/<源主名>-放大<档位>.mp4（重名追加序号）。"""
    target, err = asset_paths.resolve_output_target(
        root, "",
        default_dir="videos", default_prefix="放大", suffix=".mp4",
        allowed_suffixes=_MP4_SUFFIXES, families={".m4v": ".mp4"},
        default_stem=stem_hint, append_stamp=False,
    )
    return (asset_paths.unique_path(target) if target else target), err


def _resolve_resize_asset_target(root, path, stem_hint=""):
    """放大资产目标：按用户资产相对路径解析；传目录时按默认命名规则生成。"""
    target, err = asset_paths.resolve_output_target(
        root, path,
        default_dir="", default_prefix="放大", suffix=".mp4",
        allowed_suffixes=_MP4_SUFFIXES, families={".m4v": ".mp4"},
        default_stem=stem_hint, append_stamp=False,
    )
    return (asset_paths.unique_path(target) if target else target), err


def _resize_default_target():
    """默认档位与超分工具一致：取超分模板 upscale.default，读不到时回退 720P。

    纯插值放大不依赖 ComfyUI，因此模板缺失或未配置时不能让工具失败，
    只把默认档位退回 720P（目标档位本身固定为 720P / 1080P）。
    """
    cfg, err = _upscale_config_or_error()
    if err:
        return "720P"
    template, err = _upscale_template(cfg)
    if err:
        return "720P"
    configured = str((template.get("upscale") or {}).get("default") or "").strip().upper()
    return configured if configured in resize.TARGETS else "720P"


def _resize_error(exc):
    """放大失败的统一中文提示：磁盘写满单独识别，源文件始终保持完好。"""
    if fs_atomic.is_disk_full(exc):
        return ("错误：磁盘空间不足（disk_full），放大产物未写入，源文件未受影响；"
                "请清理空间后重试。")
    if isinstance(exc, resize.ResizeError):
        message = str(exc)
        return message if message.startswith("错误：") else f"错误：{message}"
    return f"错误：视频改分辨率失败：{type(exc).__name__}: {exc}"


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


def _is_public_audio(text):
    try:
        return (urlsplit(text).scheme or "").lower() in _AUDIO_SCHEMES
    except Exception:
        return False


def _resolve_local_audio(ref):
    """解析本地参考音频，返回 (文件 Path, 实际时长秒, 错误文案)。

    公网 URL 或带其他协议前缀的引用不在本函数处理范围，由调用方分流。
    """
    media, err = resolve_media_source(ref, media_io.REF_AUDIO_SUFFIXES, "参考音频")
    if err:
        return None, 0.0, err
    src = media["path"]
    try:
        size_bytes = src.stat().st_size
    except OSError:
        return None, 0.0, "错误：无法读取参考音频文件。"
    if size_bytes > AUDIO_REF_MAX_BYTES:
        return None, 0.0, "错误：参考音频文件超过 15MB，请改用更短的片段。"
    try:
        duration = media_ffmpeg.probe_duration(src)
    except media_ffmpeg.FFmpegError as e:
        return None, 0.0, f"错误：无法读取参考音频时长：{e}"
    return src, duration, None


def _upload_audio_ref(src):
    """把已校验的本地音频上传 OSS，返回 (签名 URL, 对象键, 错误文案)。"""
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


def _write_temp_input(root, suffix, data):
    """把远程素材写入会话临时目录，供 ComfyUI 上传后删除。"""
    folder = Path(root) / "_comfy_inputs"
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{uuid.uuid4().hex}{suffix or ''}"
    target.write_bytes(data)
    return target


def _resolve_image_files(refs, root, registry, temp_root):
    """把首帧/尾帧/参考图解析为本地文件路径，返回 (路径列表, 错误文案)。"""
    files = []
    for ref in refs:
        text = str(ref or "").strip()
        if not text:
            continue
        if _is_https(text):
            try:
                data, kind = image_io.download_image(text, timeout=60)
            except ValueError as e:
                return None, f"错误：参考图下载失败：{e}（{text}）"
            except requests.RequestException as e:
                return None, f"错误：参考图下载失败：{type(e).__name__}（{text}）"
            suffix = image_io.kind_suffix(kind)
            if not suffix:
                return None, f"错误：参考图格式不受支持（{text}）。"
            files.append(str(_write_temp_input(temp_root, suffix, data)))
            continue
        p, why = asset_paths.resolve_reference(text, root, registry)
        if p is None:
            return None, (f"错误：{why}。\n"
                          + asset_paths.available_refs(root, registry,
                                                       image_io.IMAGE_INPUT_SUFFIXES,
                                                       label="参考图"))
        _kind, reason = image_io.validate_reference(p, max_bytes=VIDEO_IMAGE_MAX_BYTES)
        if reason:
            return None, f"错误：{reason}（{text}）"
        files.append(str(p))
    return files, None


def _resolve_comfy_audios(refs, temp_root):
    """解析 ComfyUI 参考音频为本地文件，返回 (文件列表, 总时长, 错误文案)。"""
    files, total = [], 0.0
    for ref in refs:
        text = str(ref or "").strip()
        if not text:
            continue
        try:
            scheme = (urlsplit(text).scheme or "").lower()
        except Exception:
            scheme = ""
        if scheme == "oss":
            return None, 0.0, ("错误：ComfyUI 不支持 oss:// 参考音频，"
                               "请改用本地音频或公网 https 链接。")
        if scheme and scheme != "https":
            return None, 0.0, ("错误：参考音频仅支持本地文件或公网 https 链接"
                               "（ComfyUI 不支持 data: / file:// / oss://）。")
        if scheme == "https":
            suffix = Path(urlsplit(text).path).suffix.lower()
            if suffix not in media_io.REF_AUDIO_SUFFIXES:
                return None, 0.0, "错误：参考音频仅支持 wav / mp3。"
            try:
                resp = requests.get(text, timeout=(10, 60))
                resp.raise_for_status()
            except requests.RequestException as e:
                return None, 0.0, f"错误：参考音频下载失败：{type(e).__name__}"
            data = resp.content or b""
            if len(data) > AUDIO_REF_MAX_BYTES:
                return None, 0.0, "错误：参考音频文件超过 15MB，请改用更短的片段。"
            path = _write_temp_input(temp_root, suffix, data)
        else:
            path, seconds, err = _resolve_local_audio(text)
            if err:
                return None, 0.0, err
            if seconds < 0.95 or seconds > 15.05:
                return None, 0.0, (f"错误：参考音频需为 1~15 秒"
                                   f"（{text} 实际 {round(seconds, 2)} 秒）。")
            files.append(str(path))
            total += float(seconds or 0)
            continue
        try:
            seconds = media_ffmpeg.probe_duration(path)
        except media_ffmpeg.FFmpegError as e:
            return None, 0.0, f"错误：无法读取参考音频时长：{e}"
        if seconds < 0.95 or seconds > 15.05:
            return None, 0.0, (f"错误：参考音频需为 1~15 秒"
                               f"（{text} 实际 {round(seconds, 2)} 秒）。")
        files.append(str(path))
        total += float(seconds or 0)
    return files, total, None


def _comfy_template(cfg, task):
    """按任务取当前配置的视频模板；缺失时返回 (None, 错误文案)。"""
    key = {"t2v": "comfy_template_t2v", "fl2v": "comfy_template_fl2v",
           "ref2v": "comfy_template_ref2v"}[task]
    tid = (cfg.get(key) or "").strip()
    tpl = comfy_templates.get_template(tid) if tid else None
    if not tpl or tpl.get("media") != "video" or tpl.get("task") != task:
        label = {"t2v": "文生视频", "fl2v": "首尾帧生视频",
                 "ref2v": "参考图生视频"}[task]
        return None, (f"错误：尚未选择可用的{label} ComfyUI 模板，"
                      "请在「设置 → 视频生成模型 → 视频工作流模板」中配置。")
    return tpl, None


def _run_comfy_generate(cfg, mode, text, first, last, refs, audios, duration,
                        resolution, ratio, target, temp_root, asset_root,
                        want_asset, tool_name, first_guide_image="", silent=False):
    """ComfyUI 视频生成分支：校验能力 → 上传素材 → 提交 → 落盘。"""
    task = {"text": "t2v", "frames": "fl2v", "references": "ref2v"}[mode]
    tpl, err = _comfy_template(cfg, task)
    if err:
        return err
    if task == "t2v" and audios:
        return "错误：ComfyUI 文生视频不支持参考音频。"
    if task == "fl2v" and not first and not last:
        return "错误：首帧和尾帧至少提供一个。"
    guide_degrades = False
    if task == "ref2v":
        # 模板不支持首帧锚定（AddGuide.image）时，衔接帧退化为参考图，并计入参考图上限
        guide_degrades = bool(
            first_guide_image and mode == "references"
            and not comfy_client._detect_guide_image(tpl.get("graph"), tpl))
        limit, unsupported = comfy_client._reference_capacity(tpl)
        if unsupported:
            return f"错误：{unsupported}"
        effective_refs = len(refs) + (1 if guide_degrades else 0)
        if effective_refs > limit:
            extra = "，含衔接帧退化" if guide_degrades else ""
            return (f"错误：当前视频模板最多支持 {limit} 张参考图"
                    f"（当前 {len(refs)} 张{extra}共 {effective_refs} 张）。")
        audio_meta = tpl.get("audio") or {}
        if audio_meta.get("required") and silent:
            return (f"错误：当前模板（{tpl.get('id') or ''}）要求必须传入参考音频，"
                    "无法生成静音成片。")
        if audio_meta.get("required") and not audios:
            return (f"错误：当前模板（{tpl.get('id') or ''}）要求必须传入参考音频。"
                    "请先 prepare_mtv_segments，再传本段同号切片"
                    "（audio_url=音频片段/seg_NNN.wav）；所有段（含间奏）均须传音频，"
                    "间奏段用原曲伴奏切片，不要留空、不要用整曲或其他段切片顶替。")
        if audios:
            audio_limit, audio_unsupported = comfy_client._audio_capacity(tpl)
            if audio_unsupported:
                return f"错误：{audio_unsupported}"
            if len(audios) > audio_limit:
                return f"错误：当前视频模板最多支持 {audio_limit} 段参考音频" \
                       f"（当前 {len(audios)} 段）。"
    try:
        req_duration = float(duration or 0)
    except (TypeError, ValueError):
        return "错误：duration 必须为数字秒数（可带小数，如 6.93）。"

    registry = _get_reference_images() or {}
    ref_root = asset_root if asset_root is not None else (_get_assets_root() or temp_root)
    image_refs = [r for r in (first, last) if r] + refs
    image_files, err = _resolve_image_files(image_refs, ref_root, registry, temp_root)
    if err:
        return err
    pos = 0
    first_file = last_file = None
    if first:
        first_file = image_files[pos]
        pos += 1
    if last:
        last_file = image_files[pos]
        pos += 1
    ref_files = image_files[pos:]

    guide_file = None
    guide_degrade_note = None
    if first_guide_image and mode == "references":
        guide_files, err = _resolve_image_files(
            [first_guide_image], ref_root, registry, temp_root)
        if err:
            return err
        guide_file = guide_files[0] if guide_files else None
        if guide_file and guide_degrades:
            # 退化为参考图：并入 references，不再走 AddGuide 锚定
            ref_files.append(guide_file)
            guide_file = None
            guide_degrade_note = ("当前模板不支持首帧锚定（AddGuide.image），"
                                  "已将衔接帧作为参考图传入（软约束）")

    audio_files, audio_seconds, err = _resolve_comfy_audios(audios, temp_root)
    if err:
        return err
    duration_note = ""
    if audio_files:
        limits = comfy_client._limits(tpl)
        fps = int(limits.get("fps") or 24)
        max_frames = limits.get("max_frames")
        audio_seconds = round(float(audio_seconds), 2)
        max_cover = (float(int(max_frames)) / fps) if max_frames and fps else 0.0
        if max_cover and audio_seconds > max_cover + 0.05:
            return (f"错误：参考音频总时长 {audio_seconds} 秒超过当前模板最长可覆盖的 "
                    f"{max_cover:.2f} 秒，无法保证音轨完整；请先用 split_audio 切分，"
                    "再逐段生成。")
        need = int(math.ceil(audio_seconds - 0.001))
        if req_duration <= 0:
            req_duration = need
            duration_note = f"未指定视频时长，已按参考音频 {audio_seconds} 秒生成"
        elif req_duration + 0.5 < audio_seconds:
            duration_note = (f"参考音频 {audio_seconds} 秒超过请求时长 {req_duration} 秒，"
                             f"已自动把视频延长到 {need} 秒并保证完整覆盖音频")
            req_duration = need

    job = progress.begin(_get_session_id(), tool_name, "ComfyUI")

    def on_progress(stage=None, task_status=None, elapsed=None, **extra):
        progress.update(job, stage=stage, task_status=task_status,
                        elapsed=elapsed, **extra)

    temp_inputs = []
    try:
        result = comfy_client.generate_video(
            text, base_url=cfg["comfy_base_url"], template=tpl,
            duration=req_duration, resolution=resolution, ratio=ratio,
            first_frame=first_file, last_frame=last_file,
            references=ref_files, audios=audio_files,
            first_guide_image=guide_file, silent=silent,
            cover_seconds=audio_seconds if audio_files else 0,
            timeout=cfg.get("timeout") or 1800,
            submit_timeout=cfg.get("submit_timeout") or 60,
            on_progress=on_progress, sid=_get_session_id())
    except (client.VideoGenError, comfy_client.ComfyError) as e:
        progress.finish(job)
        return f"错误：{e}"
    finally:
        temp_inputs = list(Path(temp_root, "_comfy_inputs").glob("*"))
        for p in temp_inputs:
            try:
                p.unlink()
            except OSError:
                pass

    progress.update(job, stage="downloading", download_received=0, download_total=0)
    final, size_bytes, err = video_io.download_to_target(
        result["video_url"], asset_root or temp_root, target,
        on_chunk=lambda received, total: progress.update(
            job, download_received=received, download_total=total))
    if err:
        progress.finish(job)
        return err

    root = asset_root if want_asset else temp_root
    rel = asset_paths.rel_posix(root, final)
    if want_asset:
        _flag_file_ops({"tool": tool_name, "path": rel})
    fps = int(result.get("fps") or 24)
    frames = int(result.get("frames") or 0)
    actual_seconds = round(frames / fps, 2) if frames and fps else 0
    audio_note = ""
    if silent:
        audio_note = "静音成片：已移除所有音轨，成片完全无声"
    elif audio_files:
        audio_meta = tpl.get("audio") or {}
        if audio_meta.get("lock"):
            audio_note = "音轨直通：成片音轨即输入音频（仅 AAC 转码，内容一致）"
        elif not audio_meta.get("audio_vae_node"):
            audio_note = "参考音频仅参与文本编码"
    _append_metadata({
        "tool": tool_name,
        "videos": [{
            "path": rel,
            "storage": "asset" if want_asset else "temp",
            "prompt": text,
            "duration": actual_seconds,
            "resolution": resolution,
            "ratio": ratio,
            "size_bytes": size_bytes,
            "model": "ComfyUI",
            "provider": "comfyui",
            "template": result.get("template") or tpl.get("id") or "",
            "frames": frames,
            "fps": fps,
            "seed": result.get("seed"),
            "audio_note": audio_note,
            "silent": bool(silent),
            "elapsed": int(result.get("elapsed") or 0),
        }],
    })
    duration_text = f"{actual_seconds:g} 秒" if actual_seconds else "未知"
    res_text = resolution or "默认"
    ratio_text = ratio or "默认"
    where = "已保存到资产" if want_asset else "临时"
    ref_text = f"，参考图 {len(ref_files)} 张" if ref_files else ""
    if silent:
        audio_text = "，静音（无音轨）"
    else:
        audio_text = f"，参考音频 {len(audio_files)} 段" if audio_files else ""
    head = (f"已生成视频（{where}）：{rel}（时长 {duration_text}，"
            f"{frames} 帧 / {fps}fps，分辨率 {res_text}，画幅 {ratio_text}，"
            f"大小 {video_io.human_size(size_bytes)}，模板 {result.get('template') or tpl.get('id')}，"
            f"种子 {result.get('seed')}，耗时 {int(result.get('elapsed') or 0)} 秒"
            f"{ref_text}{audio_text}）")
    notes = list(result.get("notes") or [])
    if guide_degrade_note:
        notes.append(guide_degrade_note)
    if duration_note:
        notes.append(duration_note)
    if audio_note:
        notes.append(audio_note)
    if notes:
        head += "\n提示：" + "；".join(notes) + "。"
    if not want_asset:
        head += "\n提示：这是本次会话的临时结果，随会话清理；如需长期保存，请要求保存到资产目录。"
    progress.finish(job)
    return head


@tool
def generate_video(prompt: str, path: str = "", duration: float = 0, resolution: str = "",
                   ratio: str = "", audio_url: str = "",
                   silent: bool = False) -> str:
    """文生视频：只根据提示词生成 MP4，不接受任何图片输入。

    若需要「从某张图开始 / 首尾帧」请改用 generate_video_frames；
    需要主体/风格参考图请改用 generate_video_references。

    参数：
      prompt       视频描述（镜头、动作、风格）
      path         留空 = 输出到会话临时目录；非空按资产相对路径落盘，末段带扩展名
                   即为完整文件名（如 "成片/主题_seg_001.mp4"）
      duration     可选，视频时长（秒），支持小数（如 6.93）；有参考音频时按精确
                   音频时长传入即可，工具会保证成片完整覆盖音频。
      silent       可选，为 true 时成片完全不带音轨（既无参考音频、也无模型生成
                   的环境音）；此时不得同时传 audio_url。
    """
    return _run_video_generate(
        mode="text", prompt=prompt, path=path, duration=duration,
        resolution=resolution, ratio=ratio, audio_url=audio_url,
        first_frame="", last_frame="", references=None, silent=silent)


@tool
def generate_video_frames(prompt: str, first_frame: str = "", last_frame: str = "",
                          path: str = "", duration: float = 0, resolution: str = "",
                          ratio: str = "", audio_url: str = "",
                          silent: bool = False) -> str:
    """首尾帧生视频：以一张（或两张）指定图片控制视频的开场/结束画面。

    参数：
      prompt       视频描述（镜头、动作、风格）
      first_frame  可选，首帧图片；资产相对路径、会话临时 key、外部拖入原名均可
      last_frame   可选，尾帧图片；首帧与尾帧至少提供一个。
                   ComfyUI 支持只首帧、只尾帧、首尾都给；DashScope 不支持只尾帧。
      path         留空 = 输出到会话临时目录；非空按资产相对路径落盘，末段带扩展名
                   即为完整文件名（如 "成片/主题_seg_001.mp4"）
      duration     可选，视频时长（秒），支持小数（如 6.93）；有参考音频时按精确
                   音频时长传入即可，工具会保证成片完整覆盖音频。
      silent       可选，为 true 时成片完全不带音轨；此时不得同时传 audio_url。

    与 generate_video_references 互斥：本工具里**不能**传参考图列表。
    """
    return _run_video_generate(
        mode="frames", prompt=prompt, path=path, duration=duration,
        resolution=resolution, ratio=ratio, audio_url=audio_url,
        first_frame=first_frame, last_frame=last_frame, references=None,
        silent=silent)


@tool
def generate_video_references(prompt: str, references: list,
                              path: str = "", duration: float = 0, resolution: str = "",
                              ratio: str = "", audio_url: str = "",
                              audio_urls: list = None,
                              first_guide_image: str = "",
                              silent: bool = False) -> str:
    """参考图生视频：提供一张或多张图片作为主体/风格参考，生成的视频整体向参考图靠拢。

    参数：
      prompt       视频描述（镜头、动作、风格）；请写明与参考图的关系，
                   例如「角色外观参考第 1 张图、服装参考第 2 张图」。
                   若本段明确不衔接上一段（切镜/全新场景），在 prompt 中写入
                   标记 [[不衔接]]，工具会忽略 first_guide_image 并从 prompt 剔除该标记。
      path         留空 = 输出到会话临时目录；非空按资产相对路径落盘，末段带扩展名
                   即为完整文件名（如 "成片/主题_seg_001.mp4"）
      references   必填，参考图列表；数量上限以当前模型/模板为准；传了
                   first_guide_image 且发生退化时，衔接帧也计入该上限。
      audio_urls   可选，多段参考音频列表（每段 1~15 秒、≤15MB、wav/mp3）；
                   与 audio_url 同时出现时合并，数量上限以当前模板声明为准
                   （内置 MiniMax H3 系列模板为 1 段），超出直接报错。
                   多段音频只作为条件引导，不会顺序拼进成片音轨——模板 audio.lock
                   为真时，直通成片的只有第一段音频。
                   使用哪个工作流模板由「设置 → 视频生成模型 → 视频工作流模板」
                   全局决定（MTV 请先在设置页选中 MTV 模板），本工具不接受模板覆盖。
      duration     可选，视频时长（秒），支持小数（如 6.93）；有参考音频时按精确
                   音频时长传入即可，工具会保证成片完整覆盖音频。
      first_guide_image 可选，上一段视频的最后一帧；用于 MTV 段间硬衔接——
                   通过 AddGuide.image 在第 0 帧锚定首帧，使本段开头衔接上一段结尾。
                   首段（没有上一段）留空即可；当前模板/模型不支持 AddGuide 锚定时，
                   自动退化为参考图软约束，且该衔接帧计入参考图数量上限（超限报错）。
      silent       可选，为 true 时成片完全不带音轨（既无参考音频口型锚定、也无模型
                   生成的环境音）；此时不得同时传 audio_url / audio_urls。
                   用户明确要求「静音 / 不要任何声音」时才传 true。

    与 generate_video_frames 互斥：本工具里**不能**传 first_frame / last_frame。
    只要用户没明确说「开场画面 / 从这张图开始」，即便是单张参考图也必须用本工具。
    """
    return _run_video_generate(
        mode="references", prompt=prompt, path=path, duration=duration,
        resolution=resolution, ratio=ratio, audio_url=audio_url,
        first_frame="", last_frame="", references=references,
        audio_urls=audio_urls, first_guide_image=first_guide_image,
        silent=silent)


_NO_LINK_TAGS = ("[[不衔接]]", "[[不衔接上一段]]", "[[no_link]]",
                 "[[NO_LINK]]", "[[NoLink]]")


def _strip_no_link_tag(text):
    """若提示词含「不衔接上一段」标记，返回 (清洗后文本, True)；否则 (原文, False)。"""
    hit = False
    for tag in _NO_LINK_TAGS:
        if tag in text:
            text = text.replace(tag, "")
            hit = True
    if hit:
        text = " ".join(text.split())
    return text, hit


def _run_video_generate(mode, prompt, path, duration, resolution, ratio,
                        audio_url, first_frame, last_frame, references,
                        audio_urls=None, first_guide_image="", silent=False):
    """三个公开视频生成工具共用的内部实现。mode: text | frames | references。"""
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
        target, err = _resolve_asset_target(asset_root, path, prompt)
        if err:
            return err
    else:
        asset_root = None
        target, err = _resolve_temp_target(temp_root, prompt)
        if err:
            return err
    text, err = _check_prompt(prompt)
    if err:
        return err
    # 不衔接标记：用户在 prompt 写 [[不衔接]] 等标记时，强制忽略 first_guide_image
    if first_guide_image:
        text, no_link = _strip_no_link_tag(text)
        if no_link:
            first_guide_image = ""
    first = (first_frame or "").strip()
    last = (last_frame or "").strip()
    refs = [str(r).strip() for r in (references or []) if str(r).strip()]
    audio_list = [str(a).strip() for a in (audio_urls or []) if str(a).strip()]
    if (audio_url or "").strip():
        audio_list.insert(0, (audio_url or "").strip())
    if silent and audio_list:
        return ("错误：静音模式（silent=true）不能同时传入参考音频；"
                "如需静音请留空 audio_url / audio_urls。")

    # 模式专属校验（工具签名已保证，但运行时再防一次）
    if mode == "text":
        if first or last or refs:
            return ("错误：文生视频不接受图片输入。"
                    "需要首尾帧请改用 generate_video_frames；"
                    "需要参考图请改用 generate_video_references。")
    elif mode == "frames":
        if not first and not last:
            return "错误：首帧和尾帧至少提供一个。"
        if refs:
            return "错误：generate_video_frames 不接受 references；请改用 generate_video_references。"
    elif mode == "references":
        if not refs:
            return "错误：generate_video_references 必须提供至少一张参考图。"
        if first or last:
            return "错误：generate_video_references 不接受 first_frame / last_frame；请改用 generate_video_frames。"

    tool_name = {
        "text": "generate_video",
        "frames": "generate_video_frames",
        "references": "generate_video_references",
    }[mode]

    if cfg.get("provider") == "comfyui":
        return _run_comfy_generate(
            cfg=cfg, mode=mode, text=text, first=first, last=last, refs=refs,
            audios=audio_list, duration=duration, resolution=resolution,
            ratio=ratio, target=target, temp_root=temp_root,
            asset_root=asset_root, want_asset=want_asset, tool_name=tool_name,
            first_guide_image=first_guide_image, silent=silent)

    if len(audio_list) > 1:
        return "错误：当前 DashScope 视频模型最多支持 1 段参考音频。"
    audio = audio_list[0] if audio_list else ""
    if mode == "frames" and last and not first:
        return ("错误：当前提供方不支持只给尾帧；请提供首帧，"
                "或在设置中切换视频提供方为 ComfyUI。")

    # DashScope 模型不支持首帧锚定（AddGuide.image）：衔接帧退化为参考图并计入参考图上限
    media_degradations = []
    guide_counted = False
    if first_guide_image and mode == "references":
        refs.append(first_guide_image)
        guide_counted = True
        media_degradations.append(
            "当前模型不支持首帧锚定，已将衔接帧作为参考图传入（软约束）")

    profile = capabilities.profile_for(model)
    if last and not _supports_last_frame(model, profile):
        return (f"错误：当前模型 {model} 不支持尾帧，可改用仅首帧，"
                "或更换支持首尾帧的模型（名称含 kf2v）。")
    if refs:
        if profile.ref_images_max <= 0:
            return f"错误：当前模型 {model} 不支持参考图，请改用首帧或更换模型。"
        if len(refs) > profile.ref_images_max:
            extra = "，含衔接帧" if guide_counted else ""
            return (f"错误：模型 {model} 最多支持 {profile.ref_images_max} 张参考图"
                    f"（当前 {len(refs)} 张{extra}）。")
    if audio and not profile.audio_input:
        return f"错误：当前模型 {model} 不支持参考音频，请更换支持音频的模型。"
    # 首帧/尾帧与参考音频互斥（wan3.0 服务端限制：first_frame 只能与 last_frame 共存）。
    # 此时自动降级为「参考图 + 参考音频」继续生成，并在正文如实标注，避免整段任务白等一次失败。
    if audio and (first or last) and profile.keyframe_audio_exclusive:
        if first:
            refs.insert(0, first)
            media_degradations.append("首帧不能与参考音频同时使用，已把首帧改为参考图")
        if last:
            media_degradations.append("尾帧不能在参考图模式使用，已忽略尾帧")
        first = last = ""
        if len(refs) > profile.ref_images_max:
            return (f"错误：模型 {model} 最多支持 {profile.ref_images_max} 张参考图"
                    f"（首帧转参考图后共 {len(refs)} 张）。")
    try:
        req_duration = float(duration or 0)
    except (TypeError, ValueError):
        return "错误：duration 必须为数字秒数（可带小数，如 6.93）。"
    local_audio = None
    if audio and not _is_public_audio(audio):
        try:
            scheme = (urlsplit(audio).scheme or "").lower()
        except Exception:
            scheme = ""
        if scheme:
            # file://、data: 等非公网协议保持原有拒绝提示
            err = _check_audio(audio)
            if err:
                return err
        else:
            # 本地音频：先探测实际时长，用于能力上限校验与时序对齐校验
            local_audio, local_seconds, err = _resolve_local_audio(audio)
            if err:
                return err
            limit = int(profile.audio_max_seconds or 0)
            if limit and local_seconds > limit + 0.05:
                return (f"错误：参考音频时长 {round(local_seconds, 2)} 秒超过当前模型上限 "
                        f"{limit} 秒；请先调用 split_audio 切分，再逐段生成。")
            if req_duration and req_duration > local_seconds + 0.5:
                return (f"错误：本次参考音频片段只有 {round(local_seconds, 2)} 秒，"
                        f"单次视频时长不能超过该片段长度（请求 {req_duration} 秒）。"
                        "要生成更长的总时长，请按 split_audio 切出的 seg_NNN 逐段生成："
                        "每段 duration 与对应子音频长度一致，全部生成完再用 merge_videos 合并；"
                        "禁止用一段音频一次性生成长于该音频的整段视频。")
            if not req_duration:
                # 未显式指定时长时按片段实际长度生成，保证逐段成片与音频时间轴对齐
                req_duration = max(1, int(round(local_seconds)))
            elif req_duration < local_seconds:
                # DashScope 只支持整数秒；视频短于音频会截断音轨，向上取整覆盖
                req_duration = int(math.ceil(local_seconds - 0.05))
    elif audio:
        err = _check_audio(audio)
        if err:
            return err
    # 规格归一：只做就近降级，不擅自换模型
    final_duration, degrade_duration = capabilities.nearest_duration(profile, req_duration)
    final_resolution, degrade_resolution = capabilities.nearest_resolution(profile, resolution)
    final_ratio, degrade_ratio = capabilities.nearest_ratio(profile, ratio)
    degradations = media_degradations + [d for d in (degrade_duration, degrade_resolution, degrade_ratio) if d]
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

    job = progress.begin(_get_session_id(), tool_name, model)

    def on_progress(stage=None, task_status=None, elapsed=None):
        progress.update(job, stage=stage, task_status=task_status, elapsed=elapsed)

    # 本地音频：仅在提交生成前上传 OSS，任务结束（成功/失败）立即删除对象
    oss_key = None
    try:
        if local_audio is not None:
            audio, oss_key, err = _upload_audio_ref(local_audio)
            if err:
                return err
        try:
            result = client.generate_video(
                text, model=model, profile=profile, api_key=cfg["api_key"],
                duration=final_duration, resolution=final_resolution, ratio=final_ratio,
                first_frame=first_uri or None, last_frame=last_uri or None,
                references=ref_uris, audio_url=audio,
                timeout=cfg.get("timeout") or 1800,
                submit_timeout=cfg.get("submit_timeout") or 600,
                on_progress=on_progress, sid=_get_session_id())
        except client.VideoGenError as e:
            return f"错误：{e}"
        progress.update(job, stage="downloading", download_received=0, download_total=0)
        final, size_bytes, err = video_io.download_to_target(
            result["video_url"], asset_root or temp_root, target,
            on_chunk=lambda received, total: progress.update(
                job, download_received=received, download_total=total))
        if err:
            return err
        if silent:
            # DashScope 侧无法在提交时关音频，落盘后统一用 ffmpeg 去音轨
            stripped = final.with_name(final.stem + "_silent" + final.suffix)
            try:
                media_ffmpeg.remove_audio(final, stripped)
                stripped.replace(final)
            except media_ffmpeg.FFmpegError as e:
                return f"错误：静音处理失败：{e}"
            size_bytes = final.stat().st_size
        root = asset_root if want_asset else temp_root
        rel = asset_paths.rel_posix(root, final)
        if want_asset:
            _flag_file_ops({"tool": tool_name, "path": rel})
        _append_metadata({
            "tool": tool_name,
            "videos": [{
                "path": rel,
                "storage": "asset" if want_asset else "temp",
                "prompt": text,
                "duration": final_duration or 0,
                "resolution": final_resolution,
                "ratio": final_ratio,
                "size_bytes": size_bytes,
                "model": model,
                "silent": bool(silent),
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
        if silent:
            head += "\n提示：已按要求生成完全静音的成片（无音轨）。"
        if degradations:
            head += "\n已降级：" + "；".join(degradations) + "。"
        if not want_asset:
            head += "\n提示：这是本次会话的临时结果，随会话清理；如需长期保存，请要求保存到资产目录。"
        return head
    finally:
        if oss_key:
            ok, why = oss_client.delete_object(oss_key)
            if not ok:
                print(f"[oss] 临时音频删除失败（{oss_key}）：{why}")
        progress.finish(job)


def _is_https(text):
    try:
        return (urlsplit(text).scheme or "").lower() == "https"
    except Exception:
        return False


def _url_suffix(text):
    try:
        return Path(urlsplit(text).path).suffix.lower()
    except Exception:
        return ""


def _resolve_edit_source(source):
    """解析编辑 / 延长的源视频，返回 (dict, 错误)。

    dict 字段：url（公网地址）、local（本地 Path 或 None）、ref（展示用引用）、
    seconds（本地时长）、size（本地字节数）、info（probe_video_info 结果）。
    公网 https URL 直接使用，不做本地探测与 OSS 上传。
    """
    text = str(source or "").strip()
    if not text:
        return None, ("错误：请提供要编辑的源视频（会话临时视频 key、资产相对路径、"
                      "聊天附件显示名或公网 https URL）。")
    if _is_https(text):
        if _url_suffix(text) not in _EDIT_VIDEO_SUFFIXES:
            return None, "错误：源视频仅支持 mp4 / mov 格式（.mp4 / .m4v / .mov）。"
        return {"url": text, "local": None, "ref": text,
                "seconds": 0.0, "size": 0, "info": None}, None
    raw_suffix = Path(text).suffix.lower()
    if raw_suffix and raw_suffix not in _EDIT_VIDEO_SUFFIXES:
        return None, "错误：源视频仅支持 mp4 / mov 格式（.mp4 / .m4v / .mov）。"
    media, err = resolve_media_source(text, _EDIT_VIDEO_SUFFIXES, "源视频")
    if err:
        return None, err
    path = media["path"]
    if path.suffix.lower() not in _EDIT_VIDEO_SUFFIXES:
        return None, "错误：源视频仅支持 mp4 / mov 格式（.mp4 / .m4v / .mov）。"
    try:
        size = path.stat().st_size
    except OSError:
        return None, "错误：无法读取源视频文件。"
    try:
        info = media_ffmpeg.probe_video_info(path)
    except media_ffmpeg.FFmpegError as e:
        return None, f"错误：{e}"
    return {"url": "", "local": path, "ref": media["ref"],
            "seconds": float(info.get("duration") or 0), "size": size, "info": info}, None


def _check_edit_video_spec(profile, src, tool_name):
    """按模型画像校验输入视频规格，返回错误文案或 None。"""
    seconds = src.get("seconds") or 0
    limit_seconds = int(profile.video_max_seconds or 0)
    if limit_seconds and seconds > limit_seconds + 0.05:
        return (f"错误：源视频 {round(seconds, 2)} 秒超过模型上限 {limit_seconds} 秒。"
                f"请先调用 get_video_info 确认规格，再用 clip_video 按 {limit_seconds} 秒一段"
                f"分段截取，逐段调用 {tool_name} 处理，用 merge_videos 合并为完整成片。")
    limit_bytes = int(profile.video_max_bytes or 0)
    if limit_bytes and src.get("size", 0) > limit_bytes:
        limit_mb = limit_bytes // (1024 * 1024)
        return (f"错误：源视频 {video_io.human_size(src['size'])} 超过模型上限 {limit_mb}MB。"
                f"请先调用 get_video_info 确认规格，再用 clip_video（建议 max_duration=15、"
                f"max_size_mb={limit_mb}）把源视频分段截取，逐段调用 {tool_name} 处理，"
                "用 merge_videos 合并为完整成片。")
    info = src.get("info") or {}
    fps = info.get("fps")
    min_fps = int(profile.video_min_fps or 0)
    if min_fps and fps and fps < min_fps:
        return (f"错误：源视频帧率 {fps} fps 低于模型要求的最低 {min_fps} fps，"
                "请先转码为更高帧率的素材后再试。")
    width, height = info.get("width"), info.get("height")
    max_edge = int(profile.video_max_edge or 0)
    max_aspect = int(profile.video_max_aspect or 0)
    if width and height:
        if max_edge and max(width, height) > max_edge:
            return (f"错误：源视频分辨率 {width}x{height} 单边超过模型上限 {max_edge} 像素，"
                    "请更换素材（本地裁剪不会改变分辨率）。")
        if max_aspect and max(width, height) > min(width, height) * max_aspect:
            return (f"错误：源视频画幅 {width}x{height} 超过模型允许的最大长宽比 "
                    f"{max_aspect}:1，请更换素材（本地裁剪不处理画幅）。")
    return None


def _resolve_edit_images(refs, root, registry):
    """解析编辑 / 延长的参考图，返回 (地址列表, 错误文案)。

    本地图片复用视频参考图的读取与 Base64 编码；公网 https 图片直接使用原地址。
    """
    uris = []
    for ref in refs:
        text = str(ref or "").strip()
        if not text:
            continue
        if _is_https(text):
            if _url_suffix(text) not in image_io.IMAGE_INPUT_SUFFIXES:
                return None, f"错误：参考图格式不受支持（{text}）。"
            uris.append(text)
            continue
        p, why = asset_paths.resolve_reference(text, root, registry)
        if p is None:
            return None, (f"错误：{why}。\n"
                          + asset_paths.available_refs(root, registry,
                                                       image_io.IMAGE_INPUT_SUFFIXES, label="参考图"))
        try:
            size = p.stat().st_size
        except OSError:
            return None, f"错误：无法读取参考图（{text}）。"
        if size > VIDEO_IMAGE_MAX_BYTES:
            return None, (f"错误：参考图 {text} 大小 {video_io.human_size(size)} "
                          "超过单张上限 20MB。")
        kind, reason = image_io.validate_reference(p, max_bytes=VIDEO_IMAGE_MAX_BYTES)
        if reason:
            return None, f"错误：{reason}（{text}）"
        try:
            uris.append(image_io.to_data_uri(p))
        except ValueError as e:
            return None, f"错误：{e}"
    return uris, None


def _upload_source_video(src):
    """把已校验的本地源视频上传 OSS，返回 (签名 URL, 对象键, 错误文案)。"""
    cfg = oss_client.load_oss_config()
    missing = oss_client.missing_fields(cfg)
    if missing:
        return "", None, (f"错误：本地源视频需先配置 OSS 媒体托管"
                          f"（设置页 → 外部服务，缺少：{'、'.join(missing)}），"
                          "或改传公网 https:// 视频 URL。")
    sid = _get_session_id()
    url, key, err = oss_client.upload_local(src, sid=sid, key_prefix=f"video/{sid}")
    if err:
        return "", None, f"错误：源视频上传 OSS 失败：{err}"
    return url, key, None


@tool
def edit_video(prompt: str, source_video: str, reference_images: list = None,
               path: str = "", duration: int = -1, resolution: str = "") -> str:
    """视频编辑：用自然语言指令修改已有视频，未被点名的部分保持不变。

    参数：
      prompt           编辑指令，必填；需明确改成什么（增 / 删 / 改元素、换风格 / 光线、改台词）
      source_video     必填，待编辑视频；支持会话临时视频 key、资产相对路径、
                       聊天附件显示名、公网 https URL；格式 mp4 / mov
      reference_images 可选参考图（0~10 张，单张 ≤20MB），用于替换主体、延续角色 / 服装 / 风格；
                       本地图片传会话临时 key / 资产路径 / 附件名，公网图片传 https URL。
                       提示词中源视频统一称「源视频」，参考图按顺序称「图1、图2…」，
                       例如「把源视频中的人物换成图1的角色」
      path             留空（默认）= 输出到会话临时目录；非空按资产相对路径落盘，
                       末段带扩展名即为完整文件名（如 "成片/主题_seg_001.mp4"）
      duration         输出时长秒数；-1 / 0 表示跟随源视频；显式值限制在
                       [2, min(30, 30-源视频时长)]，超出自动降级并告知
      resolution       输出分辨率；留空表示不指定，非空按支持档位就近归一

    画幅固定为 adaptive（保持原视频宽高比）。编辑结果默认临时，用户要求留档时用
    save_video_to_assets；不得用 generate_video* 重新生成冒充编辑。

    调用前必读：先调用 get_video_info(source_video) 预检时长、大小、帧率、分辨率；
    仅当满足模型限制（单段 ≤15 秒、≤100MB、≥16fps、单边 ≤4096、长宽比 ≤8:1）时才直接调用本工具。
    超限必须先分段：clip_video(source_video, start_second=k×15, duration=15,
    max_duration=15, max_size_mb=100) 逐段截取，再逐段调用本工具
    （同一 prompt、resolution 一致、path 传 "<目录>/<主题>_seg_NNN.mp4" 统一命名），最后用 sort_media 排序、
    merge_videos 合并；分段之间可能存在人物外观、光线、动作衔接不一致，必须在回答中如实说明。
    不得在已知超限时直接硬调本工具等报错，也不得用 generate_video* 冒充编辑结果。
    """
    return _run_video_edit(
        mode="edit", prompt=prompt, source_video=source_video,
        reference_images=reference_images, path=path, duration=duration,
        resolution=resolution)


@tool
def extend_video(prompt: str, source_video: str, reference_images: list = None,
                 path: str = "", duration: int = -1, resolution: str = "") -> str:
    """视频延长：在已有视频基础上向前 / 向后 / 双向延长。

    参数与校验规则与 edit_video 完全一致（reference_images 规则、默认临时与落盘规则相同），
    差异仅在于：
      - prompt 需表达延长意图（延长 / 延续 / 续写 / 向前 / 向后）；
      - 当前模型必须支持视频延长（wan3.0-video 系列）；
      - 返回正文以「已延长视频」开头。

    向后延长只需取原片尾段（≤15 秒）作为 source_video，成功后把「原片主体 + 延长结果」
    按顺序合并；向前延长取首段，合并顺序为「延长结果 + 原片主体」；双向延长分别处理首尾，
    再按「前置延长 + 原片主体 + 后置延长」合并。不得把整片逐段延长后拼接。
    分段时长、reference_images 与 resolution 必须逐段保持一致，否则跨段角色 / 风格会漂移。

    调用前必读：先调用 get_video_info(source_video) 预检时长、大小、帧率、分辨率；
    仅当满足模型限制（单段 ≤15 秒、≤100MB、≥16fps、单边 ≤4096、长宽比 ≤8:1）时才直接调用本工具。
    超限必须先分段：clip_video(source_video, start_second=k×15, duration=15,
    max_duration=15, max_size_mb=100) 逐段截取，再逐段调用本工具
    （同一 prompt、resolution 一致、path 传 "<目录>/<主题>_seg_NNN.mp4" 统一命名），最后用 sort_media 排序、
    merge_videos 合并；分段之间可能存在人物外观、光线、动作衔接不一致，必须在回答中如实说明。
    不得在已知超限时直接硬调本工具等报错，也不得用 generate_video* 冒充延长结果。
    """
    return _run_video_edit(
        mode="extend", prompt=prompt, source_video=source_video,
        reference_images=reference_images, path=path, duration=duration,
        resolution=resolution)


def _run_video_edit(mode, prompt, source_video, reference_images, path,
                    duration, resolution):
    """edit_video / extend_video 共用的内部实现。mode: edit | extend。"""
    tool_name = "edit_video" if mode == "edit" else "extend_video"
    action = "编辑" if mode == "edit" else "延长"
    cfg, err = _config_or_error()
    if err:
        return err
    if cfg.get("provider") == "comfyui":
        return (f"错误：当前视频提供方为 ComfyUI，不支持视频{action}；"
                "视频编辑/延长固定使用 DashScope，请在「设置 → 视频生成模型」"
                "中切换提供方后重试。")
    model = cfg["model"]
    temp_root, err = _session_temp_root()
    if err:
        return err
    want_asset = bool((path or "").strip())
    if want_asset:
        asset_root, err = _asset_root_or_error()
        if err:
            return err
        target, err = _resolve_asset_target(asset_root, path, prompt)
        if err:
            return err
    else:
        asset_root = None
        target, err = _resolve_temp_target(temp_root, prompt)
        if err:
            return err
    text, err = _check_prompt(prompt)
    if err:
        return err

    profile = capabilities.profile_for(model)
    if f"video_{mode}" not in profile.tasks:
        return (f"错误：当前模型 {model} 不支持视频{action}，"
                "请改用 wan3.0-video 系列模型。")

    src, err = _resolve_edit_source(source_video)
    if err:
        return err
    err = _check_edit_video_spec(profile, src, tool_name)
    if err:
        return err

    refs = [str(r).strip() for r in (reference_images or []) if str(r).strip()]
    if len(refs) > _EDIT_REF_IMAGES_MAX:
        return f"错误：参考图最多 {_EDIT_REF_IMAGES_MAX} 张（当前 {len(refs)} 张）。"
    registry = _get_reference_images() or {}
    ref_root = asset_root if asset_root is not None else (_get_assets_root() or temp_root)
    ref_uris, err = _resolve_edit_images(refs, ref_root, registry)
    if err:
        return err

    try:
        req_duration = int(duration if duration is not None else -1)
    except (TypeError, ValueError):
        return "错误：duration 必须为整数秒。"
    degradations = []
    if req_duration > 0:
        final_duration, degrade = capabilities.nearest_edit_duration(
            req_duration, src.get("seconds") or 0)
        if degrade:
            degradations.append(degrade)
    else:
        final_duration = -1
    final_resolution, degrade_resolution = capabilities.nearest_resolution(profile, resolution)
    if degrade_resolution:
        degradations.append(degrade_resolution)

    job = progress.begin(_get_session_id(), tool_name, model)

    def on_progress(stage=None, task_status=None, elapsed=None):
        progress.update(job, stage=stage, task_status=task_status, elapsed=elapsed)

    video_url = src["url"]
    oss_key = None
    try:
        if src["local"] is not None:
            video_url, oss_key, err = _upload_source_video(src["local"])
            if err:
                return err
        try:
            result = client.generate_video(
                text, model=model, profile=profile, api_key=cfg["api_key"],
                duration=final_duration, resolution=final_resolution, ratio="adaptive",
                references=ref_uris, source_video=video_url,
                timeout=cfg.get("timeout") or 1800,
                submit_timeout=cfg.get("submit_timeout") or 600,
                on_progress=on_progress, sid=_get_session_id())
        except client.VideoGenError as e:
            return f"错误：{e}"
        progress.update(job, stage="downloading", download_received=0, download_total=0)
        final, size_bytes, err = video_io.download_to_target(
            result["video_url"], asset_root or temp_root, target,
            on_chunk=lambda received, total: progress.update(
                job, download_received=received, download_total=total))
        if err:
            return err
        try:
            actual_seconds = round(media_ffmpeg.probe_duration(final), 2)
        except Exception:
            actual_seconds = 0
        root = asset_root if want_asset else temp_root
        rel = asset_paths.rel_posix(root, final)
        if want_asset:
            _flag_file_ops({"tool": tool_name, "path": rel})
        _append_metadata({
            "tool": tool_name,
            "videos": [{
                "path": rel,
                "storage": "asset" if want_asset else "temp",
                "prompt": text,
                "duration": actual_seconds,
                "resolution": final_resolution,
                "size_bytes": size_bytes,
                "model": model,
                "elapsed": int(result.get("elapsed") or 0),
            }],
        })
        elapsed = int(result.get("elapsed") or 0)
        duration_text = f"{actual_seconds:g} 秒" if actual_seconds else "未知"
        res_text = final_resolution or "默认"
        ref_text = f"，参考图 {len(ref_uris)} 张" if ref_uris else ""
        where = "已保存到资产" if want_asset else "临时"
        head = (f"已{action}视频（{where}）：{rel}"
                f"（源视频 {src['ref']}，时长 {duration_text}，分辨率 {res_text}，"
                f"画幅 自适应，大小 {video_io.human_size(size_bytes)}，"
                f"模型 {model}，耗时 {elapsed} 秒{ref_text}）")
        if degradations:
            head += "\n已降级：" + "；".join(degradations) + "。"
        if not want_asset:
            head += "\n提示：这是本次会话的临时结果，随会话清理；如需长期保存，请要求保存到资产目录。"
        return head
    finally:
        if oss_key:
            ok, why = oss_client.delete_object(oss_key)
            if not ok:
                print(f"[oss] 临时源视频删除失败（{oss_key}）：{why}")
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
        return ("错误：请提供要保存的临时视频路径（如 videos/一只猫-….mp4，"
                "可先用 list_session_files(\"videos\") 查看）。")
    parts, err = asset_paths.normalize_rel(key)
    if err or not parts:
        return err or "错误：临时视频路径不合法。"
    if Path(parts[-1]).suffix.lower() not in _MP4_SUFFIXES:
        return ("错误：仅支持保存 MP4 视频（.mp4 / .m4v）；"
                "音频或其它文件不能通过本工具落盘。")
    media, err = resolve_media_source(key, _MP4_SUFFIXES, "视频")
    if err:
        return (f"错误：临时视频不存在：{key}。请确认路径来自 generate_video 的返回结果，"
                "且会话未被清理。")
    if media["storage"] != "temp":
        return f"错误：视频已在资产目录「{media['ref']}」，无需再次保存。"
    # 统一用解析后的临时相对路径，兼容 LLM 只传文件名（如 合并-….mp4）
    key = media["ref"]
    src = media["path"]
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
def upscale_video(source_video: str, resolution: str = "720P",
                  path: str = "") -> str:
    """视频超分：把已有视频提升到 720P / 1080P（SeedVR2，ComfyUI）。

    只用于「已有视频提升分辨率」，不是重新生成、不是编辑、不是补帧：
      - source_video 支持会话临时视频 key（videos/…）、资产相对路径、聊天附件显示名；
        不支持 http(s)://、oss://、data:、file:// 等远程地址；
      - resolution 只接受 720P / 1080P，短边为目标值，保持原画幅；
      - 源短边已达到目标、或需要放大超过模板上限（默认 4 倍）时不执行；
      - 默认输出到会话临时目录，传 path 时写入资产目录（path 末段带扩展名即完整文件名）；
      - 单次输入上限 60 秒 / 1GB，超长先用 clip_video 分段，再逐段超分、merge_videos 合并。

    调用的前置建议：需要先知道源视频规格时可调用 get_video_info(source_video)；
    本工具内部会再次探测并校验，超限会直接返回中文提示。
    """
    cfg, err = _upscale_config_or_error()
    if err:
        return err
    template, err = _upscale_template(cfg)
    if err:
        return err
    targets = _upscale_targets(template)
    configured = (template.get("upscale") or {}).get("default")
    target = (str(resolution or "").strip().upper()
              or str(configured or targets[0]).strip().upper())
    if target not in targets:
        return f"错误：目标分辨率仅支持 {' / '.join(targets)}。"

    text = str(source_video or "").strip()
    if not text:
        return "错误：请提供要超分的源视频。"
    try:
        scheme = (urlsplit(text).scheme or "").lower()
    except Exception:
        scheme = ""
    if scheme in _UPSCALE_REJECT_SCHEMES or "://" in text:
        return ("错误：视频超分仅支持会话临时文件或资产目录中的本地视频，"
                "不支持公网 URL；请先把视频下载 / 上传到会话。")

    media, err = resolve_media_source(text, upscale.VIDEO_SUFFIXES, "源视频")
    if err:
        return err
    src = media["path"]
    try:
        size_bytes = src.stat().st_size
    except OSError:
        return "错误：无法读取源视频文件。"
    if size_bytes > upscale.MAX_INPUT_BYTES:
        return "错误：源视频超过 1GB，请先用 clip_video 分段后再超分。"

    try:
        info = media_ffmpeg.probe_video_info(src)
    except media_ffmpeg.FFmpegError as e:
        return f"错误：无法读取源视频信息：{e}"
    width, height = info.get("width"), info.get("height")
    seconds = info.get("duration")
    if not width or not height:
        return "错误：无法读取视频分辨率，请确认源文件包含视频流。"
    if not seconds or seconds <= 0:
        return "错误：无法读取视频时长。"
    if seconds > MAX_UPSCALE_SECONDS:
        return (f"错误：源视频时长 {seconds:.1f} 秒，超过单次超分上限 "
                f"{MAX_UPSCALE_SECONDS} 秒；请先用 clip_video 分段，"
                "逐段超分后再 merge_videos 合并。")

    max_factor = (template.get("upscale") or {}).get("max_factor", 4.0)
    factor, expected_w, expected_h, err = upscale.plan_scale(
        width, height, target, max_factor)
    if err:
        return err

    temp_root, err = _session_temp_root()
    if err:
        return err
    want_asset = bool((path or "").strip())
    if want_asset:
        asset_root, err = _asset_root_or_error()
        if err:
            return err
        target_path, err = _resolve_upscale_asset_target(
            asset_root, path, f"{src.stem}-超分")
    else:
        asset_root = None
        target_path, err = _resolve_upscale_temp_target(
            temp_root, f"{src.stem}-超分")
    if err:
        return err

    sid = _get_session_id()
    job = progress.begin(sid, "upscale_video", "seedvr2")

    def on_progress(stage=None, percent=None, **_):
        progress.update(job, stage=stage, percent=percent)

    try:
        result = upscale.upscale_video(
            src, base_url=cfg["comfy_base_url"], template=template,
            target=target, width=width, height=height,
            timeout=cfg.get("upscale_gen_timeout") or 3600,
            submit_timeout=cfg.get("upscale_submit_timeout") or 60,
            # 时间分块帧数按目标档位取用户设置（模板 defaults 显式声明时以模板为准）
            frames_per_chunk=cfg.get(
                "upscale_chunk_1080p" if target == "1080P" else "upscale_chunk_720p"),
            # 源总帧数（时长×帧率的估计值）用于尾块自适应，避免尾块仅个位数帧
            total_frames=info.get("total_frames_estimated"),
            on_progress=on_progress, sid=sid)
    except (client.VideoGenError, comfy_client.ComfyError) as e:
        progress.finish(job)
        return f"错误：{e}"

    progress.update(job, stage="downloading",
                    download_received=0, download_total=0)
    final, size_bytes, err = video_io.download_to_target(
        result["video_url"], asset_root or temp_root, target_path,
        on_chunk=lambda received, total: progress.update(
            job, download_received=received, download_total=total))
    if err:
        progress.finish(job)
        return err

    root = asset_root if want_asset else temp_root
    rel = asset_paths.rel_posix(root, final)
    if want_asset:
        _flag_file_ops({"tool": "upscale_video", "path": rel})

    try:
        out_info = media_ffmpeg.probe_video_info(final)
    except media_ffmpeg.FFmpegError:
        out_info = {}
    actual_w = out_info.get("width") or expected_w
    actual_h = out_info.get("height") or expected_h
    actual_seconds = out_info.get("duration") or seconds
    actual_fps = out_info.get("fps") or info.get("fps")
    warnings = []
    target_short = int(target[:-1])
    if min(actual_w, actual_h) and abs(min(actual_w, actual_h) - target_short) > 2:
        warnings.append(f"实际短边 {min(actual_w, actual_h)} 与目标 "
                        f"{target_short} 有偏差")
    if seconds and actual_seconds and abs(actual_seconds - seconds) > 0.2:
        warnings.append(f"输出时长 {actual_seconds:.1f} 秒与源 "
                        f"{seconds:.1f} 秒不一致")

    _append_metadata({
        "tool": "upscale_video",
        "videos": [{
            "path": rel,
            "storage": "asset" if want_asset else "temp",
            "source": media.get("ref") or text,
            "target_resolution": target,
            "width": actual_w,
            "height": actual_h,
            "duration": actual_seconds,
            "fps": actual_fps,
            "size_bytes": size_bytes,
            "elapsed": result.get("elapsed"),
            "factor": result.get("factor") or factor,
            "seed": result.get("seed"),
            "template": result.get("template"),
            "upscaled": True,
        }],
    })
    progress.finish(job)

    storage = "资产" if want_asset else "临时"
    fps_text = f"{actual_fps:g}fps" if isinstance(actual_fps, (int, float)) else ""
    lines = [
        f"已完成视频超分（{storage}）：{rel}",
        (f"（源 {media.get('ref') or text}，目标 {target}，"
         f"实际 {actual_w}x{actual_h}，时长 {actual_seconds:.1f} 秒"
         + (f"，{fps_text}" if fps_text else "")
         + f"，大小 {video_io.human_size(size_bytes)}，"
         f"耗时 {result.get('elapsed')} 秒，模板 {result.get('template')}，"
         f"种子 {result.get('seed')}）"),
    ]
    for item in warnings:
        lines.append(f"提示：{item}。")
    if not want_asset:
        lines.append("提示：这是本次会话的临时结果，随会话清理；"
                     "如需长期保存，请要求保存到资产目录。")
    return "\n".join(lines)


@tool
def resize_video(source_video: str, resolution: str = "720P",
                 path: str = "") -> str:
    """视频改分辨率：仅按目标档位放大画面尺寸（本地 ffmpeg 插值重采样，秒级完成）。

    不做 AI 超分、不增强画质、不重建细节、不锐化、不降噪、不补帧：
      - 用户说「超分 / 提升画质 / 增强细节 / 变清晰」→ 用 upscale_video（AI 超分）；
      - 用户说「放大 / 改分辨率 / 拉到 1080P / 只是把尺寸变大 / 不要 AI 处理」→ 用本工具；
      - 用户说「先超分到 720P 再放大到 1080P」→ 先 upscale_video，再用本工具放大；
      - source_video 支持会话临时视频 key（videos/…）、资产相对路径、聊天附件显示名；
        不支持 http(s)://、oss://、data:、file:// 等远程地址；
      - resolution 只接受 720P / 1080P，短边为目标值，保持原画幅；
      - 源短边已达到或超过目标档位时报错，本工具只放大、不做缩小；
      - 音轨原样透传（-c:a copy），帧率与时长与源一致；
      - 默认输出到会话临时目录，传 path 时写入资产目录（path 末段带扩展名即完整文件名）；
      - 单次输入上限 1GB，超长先用 clip_video 分段，逐段放大后再 merge_videos 合并。
    """
    text = str(source_video or "").strip()
    if not text:
        return "错误：请提供要放大的源视频。"
    target = str(resolution or "").strip().upper() or _resize_default_target()
    if target not in resize.TARGETS:
        return "错误：目标分辨率仅支持 720P / 1080P。"
    try:
        scheme = (urlsplit(text).scheme or "").lower()
    except Exception:
        scheme = ""
    if scheme in _UPSCALE_REJECT_SCHEMES or "://" in text:
        return ("错误：视频改分辨率仅支持会话临时文件或资产目录中的本地视频，"
                "不支持公网 URL；请先把视频下载 / 上传到会话。")

    media, err = resolve_media_source(text, resize.VIDEO_SUFFIXES, "源视频")
    if err:
        return err
    src = media["path"]
    try:
        size_bytes = src.stat().st_size
    except OSError:
        return "错误：无法读取源视频文件。"
    if size_bytes > resize.MAX_INPUT_BYTES:
        return "错误：源视频超过 1GB，请先用 clip_video 分段后再放大。"

    try:
        info = media_ffmpeg.probe_video_info(src)
    except media_ffmpeg.FFmpegError as e:
        detail = str(e).replace("无法读取视频信息：", "", 1)
        return f"错误：无法读取源视频信息：{detail}"
    width, height = info.get("width"), info.get("height")
    if not width or not height:
        return "错误：无法读取视频分辨率，请确认源文件包含视频流。"
    out_w, out_h, err = resize.plan_resize(width, height, target)
    if err:
        return err

    temp_root, err = _session_temp_root()
    if err:
        return err
    want_asset = bool((path or "").strip())
    stem_hint = f"{src.stem}-放大{target}"
    if want_asset:
        asset_root, err = _asset_root_or_error()
        if err:
            return err
        target_path, err = _resolve_resize_asset_target(asset_root, path, stem_hint)
    else:
        asset_root = None
        target_path, err = _resolve_resize_temp_target(temp_root, stem_hint)
    if err:
        return err

    sid = _get_session_id()
    job = progress.begin(sid, "resize_video", "ffmpeg")
    progress.update(job, stage="encoding", percent=0)
    # 写 .part 后校验再原子替换：校验不过或编码失败都不会留下半成品
    part = target_path.with_name(target_path.name + ".part")
    try:
        target_path.parent.mkdir(parents=True, exist_ok=True)
        resize.resize_video(
            src, part, out_width=out_w, out_height=out_h,
            total_frames=int(info.get("total_frames_estimated") or 0),
            on_percent=lambda pct: progress.update(
                job, percent=round(float(pct), 1)))
        out_info, verify_err = resize.verify_output(
            src, part, info, out_w, out_h)
        if verify_err:
            raise resize.ResizeError(verify_err)
        os.replace(part, target_path)
    except Exception as e:
        try:
            part.unlink()
        except OSError:
            pass
        progress.finish(job)
        return _resize_error(e)
    progress.finish(job)

    root = asset_root if want_asset else temp_root
    rel = asset_paths.rel_posix(root, target_path)
    if want_asset:
        _flag_file_ops({"tool": "resize_video", "path": rel})
    out_bytes = resize.output_size_bytes(target_path)
    _append_metadata({
        "tool": "resize_video",
        "videos": [{
            "path": rel,
            "storage": "asset" if want_asset else "temp",
            "source": media.get("ref") or text,
            "target_resolution": target,
            "width": out_info["width"],
            "height": out_info["height"],
            "duration": round(out_info["duration"], 2),
            "fps": out_info["fps"],
            "size_bytes": out_bytes,
            "has_audio": out_info["has_audio"],
            "resized": True,
        }],
    })

    storage = "资产" if want_asset else "临时"
    fps_text = f"{out_info['fps']:g}fps" if out_info["fps"] else ""
    audio_text = "音轨已原样保留" if out_info["has_audio"] else "源视频无音轨"
    lines = [
        f"已完成视频改分辨率（{storage}）：{rel}",
        (f"（源 {media.get('ref') or text}，目标 {target}，"
         f"{width}x{height} → {out_info['width']}x{out_info['height']}，"
         f"时长 {out_info['duration']:.1f} 秒"
         + (f"，{fps_text}" if fps_text else "")
         + f"，大小 {video_io.human_size(out_bytes)}，{audio_text}）"),
        "提示：本工具只做插值放大，不生成新细节；需要真实细节请用 upscale_video 超分。",
    ]
    if not want_asset:
        lines.append("提示：这是本次会话的临时结果，随会话清理；"
                     "如需长期保存，请要求保存到资产目录。")
    return "\n".join(lines)


@tool
def video_gen_guide() -> str:
    """视频生成指南：在首次生成视频前先调用，了解参数格式、模型能力差异、存储规则与限制。"""
    return prompt_enhancers.get_video_ops_guide()


VIDEO_TOOLS = [video_gen_guide, generate_video, generate_video_frames,
               generate_video_references, edit_video, extend_video,
               upscale_video, resize_video, save_video_to_assets]
