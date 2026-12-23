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
"""comfy_client.py — ComfyUI 视频生成协议适配

职责单一：把「上传首尾帧 / 参考图 / 参考音频 → 注入模板 → 提交 → 进度 →
产出视频地址」封装成与 DashScope 一致的同步语义，供 video/tools.py 按 provider
分派调用。HTTP / WebSocket 传输复用 sources/imggen/comfy_client.py，避免重复实现。

约定：
  - 每次请求深拷贝模板 graph，按实际输入裁剪未使用的节点与连线，绝不修改磁盘模板；
  - 参考素材直接上传到 ComfyUI input 目录，不依赖 OSS；
  - 失败抛 VideoComfyError（继承 VideoGenError），由工具层统一转中文文案。
"""

import copy
import math
import random
import threading
import time
import uuid
from pathlib import Path
from urllib.parse import urlencode

from sources.imggen import comfy_client as _ci
from sources.media import cancel as _media_cancel
from sources.video.client import VideoGenError

# 系统预置分辨率档位与像素映射（用户模板未声明时回退全集）
_RESOLUTION_MEGAPIXELS = {"480P": 0.41, "720P": 0.92, "1080P": 2.07}
_RESOLUTION_PIXELS = {
    "480P": {"16:9": (854, 480), "9:16": (480, 854), "1:1": (480, 480)},
    "720P": {"16:9": (1280, 720), "9:16": (720, 1280), "1:1": (720, 720)},
    "1080P": {"16:9": (1920, 1080), "9:16": (1080, 1920), "1:1": (1080, 1080)},
}
_RATIO_LABELS = {
    "16:9": "16:9 (Widescreen)",
    "9:16": "9:16 (Portrait Widescreen)",
    "1:1": "1:1 (Square)",
}
_SYSTEM_RESOLUTIONS = ("480P", "720P", "1080P")
_SYSTEM_RATIOS = ("16:9", "9:16", "1:1")
_AUDIO_SUFFIXES = (".wav", ".mp3")
_AUDIO_MAX_BYTES = 15 * 1024 * 1024
_VIDEO_SUFFIXES = (".mp4", ".webm", ".mov", ".mkv", ".gif")
# 优先从这些节点取视频产物，避免误取 LoadVideo 的输入预览
_VIDEO_OUTPUT_CLASSES = ("SaveVideo", "VHS_VideoCombine", "SaveVideoWebp")


ComfyError = _ci.ComfyError


class VideoComfyError(VideoGenError):
    """ComfyUI 视频生成失败（中文信息，可直接返回给模型/用户）。"""


def test_connection(base_url):
    """视频 ComfyUI 连通性测试，返回 (是否成功, 中文消息)。"""
    return _ci.test_connection(base_url)


def _limits(template):
    limits = template.get("limits") if isinstance(template, dict) else None
    return limits if isinstance(limits, dict) else {}


def _reference_capacity(template):
    """返回 (参考图上限, 不支持时的中文原因)。"""
    if "reference" in template:
        ref = template.get("reference")
        if ref is None:
            return 0, "当前模板不支持参考图"
        if isinstance(ref, dict) and isinstance(ref.get("max"), int):
            return max(0, int(ref["max"])), None
    slots = _ci._connected_slots(template.get("graph") or {})
    limit = max(slots) if slots else 0
    return limit, (None if limit else "当前模板不支持参考图")


def _audio_capacity(template):
    """返回 (参考音频上限, 不支持时的中文原因)。"""
    audio = template.get("audio") if isinstance(template, dict) else None
    if isinstance(audio, dict) and isinstance(audio.get("max"), int):
        return max(0, int(audio["max"])), None
    if audio is None:
        return 0, "当前模板不支持参考音频"
    return 0, "当前模板未声明参考音频能力"


def _upload_audio(base, path):
    """上传单段参考音频到 ComfyUI input 目录，返回 LoadAudio 可用文件名。"""
    p = Path(path)
    suffix = p.suffix.lower()
    if suffix not in _AUDIO_SUFFIXES:
        raise VideoComfyError("参考音频仅支持 wav / mp3")
    try:
        data = p.read_bytes()
    except OSError:
        raise VideoComfyError("参考音频读取失败")
    if len(data) > _AUDIO_MAX_BYTES:
        raise VideoComfyError("参考音频超过 15MB，请改用更短的片段")
    mime = "audio/wav" if suffix == ".wav" else "audio/mpeg"
    files = {"image": (p.name, data, mime)}
    resp = _ci._request(
        "POST", f"{base}/upload/image",
        files=files, data={"type": "input", "overwrite": "true"},
        timeout=(10, 60),
    )
    if resp.status_code >= 400:
        raise VideoComfyError(f"参考音频上传失败（HTTP {resp.status_code}）")
    try:
        info = resp.json()
    except ValueError:
        raise VideoComfyError("参考音频上传失败（返回内容无法解析）")
    name = str(info.get("name") or p.name)
    subfolder = str(info.get("subfolder") or "").strip("/")
    return f"{subfolder}/{name}" if subfolder else name


def _resolve_frames(template, duration, cover_seconds=0):
    """把秒数换算为帧数，并按模板 min/max/step 对齐；返回 (帧数, 错误)。

    cover_seconds > 0 时表示必须完整覆盖的音频秒数：先做就近对齐，再按步进
    向上补足帧数，避免对齐把视频压得比音频短导致音轨被截断。
    """
    limits = _limits(template)
    fps = int(limits.get("fps") or 24)
    min_frames = limits.get("min_frames")
    max_frames = limits.get("max_frames")
    step = int(limits.get("frame_step") or 0) or 1
    defaults = template.get("defaults") or {}

    if not duration:
        value = defaults.get("FRAMES")
        try:
            frames = int(value)
        except (TypeError, ValueError):
            frames = int(min_frames or fps * 5)
    else:
        try:
            seconds = float(duration)
        except (TypeError, ValueError):
            return 0, "视频时长必须为数字秒数"
        if min_frames and max_frames:
            min_seconds = float(min_frames) / fps
            max_seconds = float(max_frames) / fps
            if seconds < min_seconds - 0.5:
                return 0, (f"当前模板支持 {min_seconds:g}~{max_seconds:g} 秒，"
                           f"请求 {seconds:g} 秒过短")
            if seconds > max_seconds + 0.5:
                return 0, (f"当前模板支持 {min_seconds:g}~{max_seconds:g} 秒，"
                           f"请求 {seconds:g} 秒过长")
        frames = int(round(seconds * fps))

    if min_frames:
        frames = max(int(min_frames), frames)
    if step > 1 and min_frames:
        base = int(min_frames)
        frames = base + int(round((frames - base) / step)) * step
    if max_frames:
        frames = min(int(max_frames), frames)
        if step > 1 and min_frames:
            frames = int(min_frames) + int((frames - int(min_frames)) / step) * step
    if cover_seconds and fps:
        # 参考音频必须被完整覆盖：对齐结果不足时向上补足到音频所需帧数
        try:
            need = int(math.ceil(float(cover_seconds) * fps - 1e-6))
        except (TypeError, ValueError):
            return 0, "参考音频时长必须为数字秒数"
        if max_frames and need > int(max_frames):
            return 0, (f"参考音频 {float(cover_seconds):g} 秒超过当前模板最长可覆盖时长 "
                       f"{int(max_frames) / fps:g} 秒，请缩短音频或拆段生成")
        if frames < need:
            if step > 1 and min_frames:
                base = int(min_frames)
                frames = base + int(math.ceil((need - base) / step)) * step
            else:
                frames = need
            if max_frames:
                frames = min(int(max_frames), frames)
    return int(frames), None


def _resolution_values(template, resolution, ratio):
    """解析分辨率档位与画幅，返回 (占位符取值, 提示文案, 错误)。

    回退优先级：
      1. 用户显式传入的 resolution / ratio
      2. template.defaults 里声明的 ASPECT_RATIO / MEGAPIXELS / WIDTH / HEIGHT
      3. 系统硬编码兜底（16:9 / 720P）
    """
    defaults = template.get("defaults") or {}
    limits = _limits(template)
    resolutions = limits.get("resolutions") or list(_SYSTEM_RESOLUTIONS)
    ratios = limits.get("ratios") or list(_SYSTEM_RATIOS)
    values = {}
    notes = []

    if resolution:
        resolution = str(resolution).strip().upper()
        if resolution not in resolutions:
            return None, None, (f"当前模板支持的分辨率：{'、'.join(resolutions)}"
                                f"（请求 {resolution}）")
        values["{{MEGAPIXELS}}"] = _RESOLUTION_MEGAPIXELS[resolution]
    if ratio:
        ratio = str(ratio).strip()
        for short, label in _RATIO_LABELS.items():
            if ratio == label:
                ratio = short
                break
        if ratio not in ratios:
            return None, None, (f"当前模板支持的画幅：{'、'.join(ratios)}"
                                f"（请求 {ratio}）")
        values["{{ASPECT_RATIO}}"] = _RATIO_LABELS[ratio]
        if resolution:
            width, height = _RESOLUTION_PIXELS[resolution][ratio]
            values["{{WIDTH}}"] = width
            values["{{HEIGHT}}"] = height

    if resolution and not ratio:
        # 优先从 template.defaults 取 ASPECT_RATIO，再硬编码兜底
        default_label = defaults.get("ASPECT_RATIO")
        default_ratio = None
        if isinstance(default_label, str):
            for short, label in _RATIO_LABELS.items():
                if label == default_label or default_label == short:
                    default_ratio = short
                    break
        if default_ratio is None:
            default_ratio = "16:9" if "16:9" in ratios else ratios[0]
        values["{{ASPECT_RATIO}}"] = _RATIO_LABELS.get(default_ratio, default_ratio)
        width, height = _RESOLUTION_PIXELS[resolution][default_ratio]
        values["{{WIDTH}}"] = width
        values["{{HEIGHT}}"] = height
    if ratio and not resolution:
        # 优先从 template.defaults.MEGAPIXELS 反推分辨率档位，再硬编码兜底
        megapix = defaults.get("MEGAPIXELS")
        default_res = None
        if megapix is not None:
            try:
                mp_float = float(megapix)
                for tag, val in _RESOLUTION_MEGAPIXELS.items():
                    if abs(val - mp_float) < 0.01:
                        default_res = tag
                        break
            except (TypeError, ValueError):
                pass
        if default_res is None:
            pool = limits.get("resolutions") or []
            default_res = "720P" if "720P" in pool else (pool[0] if pool else "720P")
        values["{{MEGAPIXELS}}"] = _RESOLUTION_MEGAPIXELS[default_res]
        width, height = _RESOLUTION_PIXELS[default_res][ratio]
        values["{{WIDTH}}"] = width
        values["{{HEIGHT}}"] = height

    if not resolution and not ratio:
        # 两个都没传：从 template.defaults 回退所有能取的值
        default_ratio_label = defaults.get("ASPECT_RATIO")
        default_megapixels = defaults.get("MEGAPIXELS")
        fallback_ratio = None
        fallback_resolution = None

        if isinstance(default_ratio_label, str):
            values["{{ASPECT_RATIO}}"] = default_ratio_label
            for short, label in _RATIO_LABELS.items():
                if label == default_ratio_label or default_ratio_label == short:
                    fallback_ratio = short
                    break
        if default_megapixels is not None:
            try:
                values["{{MEGAPIXELS}}"] = float(default_megapixels)
                mp_float = float(default_megapixels)
                for tag, val in _RESOLUTION_MEGAPIXELS.items():
                    if abs(val - mp_float) < 0.01:
                        fallback_resolution = tag
                        break
            except (TypeError, ValueError):
                pass

        if fallback_ratio and fallback_resolution:
            width, height = _RESOLUTION_PIXELS[fallback_resolution][fallback_ratio]
            values["{{WIDTH}}"] = width
            values["{{HEIGHT}}"] = height
        else:
            dw = defaults.get("WIDTH")
            dh = defaults.get("HEIGHT")
            if dw is not None and dh is not None:
                try:
                    values["{{WIDTH}}"] = int(dw)
                    values["{{HEIGHT}}"] = int(dh)
                except (TypeError, ValueError):
                    pass

    if not values:
        placeholders = _ci._collect_placeholders(template.get("graph") or {})
        exposed = placeholders & {"{{ASPECT_RATIO}}", "{{MEGAPIXELS}}",
                                  "{{WIDTH}}", "{{HEIGHT}}"}
        if not exposed:
            notes.append("该模板未暴露分辨率参数")
    return values, notes, None


def _unique_id(graph, base):
    candidate = base
    pos = 2
    while candidate in graph:
        candidate = f"{base}_{pos}"
        pos += 1
    return candidate


def _clone_branch(graph, descriptor, value_key, filename, prefix, index, index_base):
    """克隆参考素材分支（load + chain），把链尾接到条件节点。"""
    branch = descriptor.get("branch") if isinstance(descriptor, dict) else None
    if not isinstance(branch, dict):
        return False
    load_id = str(branch.get("load") or "")
    chain = [str(x) for x in (branch.get("chain") or [])]
    if not load_id or load_id not in graph:
        return False
    mapping = {load_id: _unique_id(graph, f"ref_{index_base + index}_load")}
    for pos, node_id in enumerate(chain, 1):
        if node_id in graph:
            mapping[node_id] = _unique_id(graph, f"ref_{index_base + index}_node{pos}")
    cloned = {}
    for old_id, new_id in mapping.items():
        cloned[new_id] = _ci._rewire_refs(copy.deepcopy(graph[old_id]), mapping)
    cloned[mapping[load_id]].setdefault("inputs", {})[value_key] = filename
    tail = mapping.get(chain[-1]) if chain else mapping[load_id]
    graph.update(cloned)
    cond = str(descriptor.get("conditioning_node") or "")
    if cond and cond in graph:
        graph[cond].setdefault("inputs", {})[f"{prefix}{index_base + index}"] = [tail, 0]
    return True


def _detect_guide_image(graph, template):
    """探测模板是否支持首帧衔接（AddGuide.image 锚定上一段尾帧）。

    优先用 guide_image 元数据，回退扫描 graph 中值为占位符的 LoadImage
    （兼容用户上传的自定义模板）。返回 (load_node_id, placeholder) 或 None。
    """
    descriptor = template.get("guide_image") if isinstance(template, dict) else None
    if isinstance(descriptor, dict):
        load_id = str(descriptor.get("load_node") or "")
        placeholder = str(descriptor.get("placeholder") or "{{GUIDE_IMAGE}}")
        if load_id and load_id in graph:
            return load_id, placeholder
    for nid, node in graph.items():
        if not isinstance(node, dict):
            continue
        if str(node.get("class_type")) != "LoadImage":
            continue
        img = str((node.get("inputs") or {}).get("image") or "")
        if img.startswith("{{") and img.endswith("}}") and "GUIDE" in img:
            return str(nid), img
    return None


def _apply_guide_image(graph, template, first_guide_image, upload_image,
                       values, notes):
    """把上一段尾帧锚定到 AddGuide.image（MTV 段间硬衔接）。

    - 模板支持且传了尾帧：上传图片，把占位符写入 values 供 _substitute 替换；
    - 模板支持但未传尾帧：断开所有指向 guide LoadImage 的连线，孤立节点由
      _prune_graph 清理（首段或标记不衔接时走这里）；
    - 模板不支持但传了尾帧：降级标注，不报错。
    返回 True 表示模板支持 guide_image 能力。
    """
    guide = _detect_guide_image(graph, template)
    if not guide:
        if first_guide_image:
            notes.append("当前模板不支持首帧锚定（AddGuide.image），"
                         "段间衔接依赖参考图软约束")
        return False
    load_id, placeholder = guide
    if first_guide_image:
        values[placeholder] = upload_image(first_guide_image)
    else:
        for node in graph.values():
            if not isinstance(node, dict):
                continue
            inputs = node.get("inputs")
            if not isinstance(inputs, dict):
                continue
            for key in list(inputs):
                val = inputs[key]
                if (isinstance(val, list) and len(val) == 2
                        and str(val[0]) == load_id):
                    inputs.pop(key, None)
    return True


def _apply_media(graph, template, key, names, value_key, prefix, default_suffix):
    """注入参考素材：第一个替换模板占位，其余克隆分支；返回是否成功。"""
    descriptor = template.get(key)
    if isinstance(descriptor, dict) and isinstance(descriptor.get("branch"), dict):
        branch = descriptor["branch"]
        load_id = str(branch.get("load") or "")
        if load_id and load_id in graph:
            graph[load_id].setdefault("inputs", {})[value_key] = names[0]
        index_base = int(descriptor.get("index_base") or 0)
        for index, name in enumerate(names[1:], 1):
            _clone_branch(graph, descriptor, value_key, name,
                          prefix, index, index_base)
        return True
    # 未声明分支：按占位符替换（{{REF_IMAGE_N}} / {{REF_AUDIO_N}}）
    for index, name in enumerate(names, 1):
        _ci._substitute_inplace(graph, "{{%s_%d}}" % (default_suffix, index), name)
    return bool(names)


def _find_create_video_nodes(graph):
    return [nid for nid, node in graph.items()
            if isinstance(node, dict)
            and str(node.get("class_type") or "") == "CreateVideo"]


def _wire_create_video_audio_to_load(graph, template):
    """有音频时把 CreateVideo.audio 从模型生成分支改接 LoadAudio 直通。

    MTV 模板默认 CreateVideo.audio = VAEDecodeAudio(121)（模型原生生成），
    有音频时改接 LoadAudio 让用户传入的音频直通成片音轨。
    """
    audio_branch = (template.get("audio") or {}).get("branch") or {}
    load_id = str(audio_branch.get("load") or "")
    if not load_id or load_id not in graph:
        return
    for nid in _find_create_video_nodes(graph):
        graph[nid].setdefault("inputs", {})["audio"] = [load_id, 0]


def _strip_audio_track(graph):
    """静音模式：移除所有视频合成/保存节点的 audio 输入，使成片完全没有音轨。

    内置模板用 CreateVideo，用户上传的自定义工作流可能用 VHS_VideoCombine、
    SaveWEBM 或其他 VideoCombine 系节点，因此按「视频输出节点」特征统一处理：
      - 已知合成/保存类（CreateVideo / VHS_VideoCombine / SaveVideo / SaveWEBM 等）；
      - 类名含 VideoCombine（覆盖各类第三方合并节点）；
      - 类名以 Save 开头且不是 SaveAudio（覆盖自定义视频保存节点）。
    这些节点的 audio 都是可选输入；移除后既不会直通用户音频，也不会走
    VAEDecodeAudio 的模型生音轨，孤立的音频解码/加载节点随后被剪枝。
    """
    strip_classes = {"CreateVideo", "VHS_VideoCombine", "VideoCombine",
                     "SaveVideo", "SaveVideoWebp", "SaveWEBM", "SaveWebM",
                     "SaveWEBP", "SaveAnimatedWEBP"}
    for node in graph.values():
        if not isinstance(node, dict):
            continue
        cls = str(node.get("class_type") or "")
        is_video_out = (cls in strip_classes
                        or "VideoCombine" in cls
                        or (cls.startswith("Save") and "Audio" not in cls))
        if not is_video_out:
            continue
        inputs = node.get("inputs")
        if isinstance(inputs, dict):
            # 第三方节点可能把音轨输入叫 audio_input / audio_track 等，
            # 统一清理所有 audio* 输入；audio_vae 是编码器而非音轨，保留。
            for key in [k for k in inputs
                        if (str(k) == "audio" or str(k).startswith("audio_"))
                        and not str(k).endswith("vae")]:
                inputs.pop(key, None)


def _disconnect_load_audio_conditioning(graph, template):
    """无音频时只断开条件引导链，保留 CreateVideo.audio 接模型生音频。

    断开：AddGuide.audio / AddGuide.audio_vae / conditioning 节点的
    ref_audios.ref_audio_* 槽位。这些是"引导模型音频锚定"的连线，
    无音频时必须断掉。CreateVideo.audio 不动，保留模板默认接
    VAEDecodeAudio(121)，让模型原生生成环境音。
    """
    # 收集所有 LoadAudio 类型节点 + metadata 声明的 load 节点
    load_audio_ids = {
        str(nid) for nid, node in graph.items()
        if isinstance(node, dict)
        and str(node.get("class_type") or "") == "LoadAudio"
    }
    audio_branch = (template.get("audio") or {}).get("branch") or {}
    branch_load = str(audio_branch.get("load") or "")
    if branch_load and branch_load in graph:
        load_audio_ids.add(branch_load)
    if not load_audio_ids:
        return
    # 只断开条件引导链：AddGuide / ReferenceToVideo 上指向 LoadAudio 的连线
    # CreateVideo.audio 不动（保持接 VAEDecodeAudio）
    for nid, node in graph.items():
        if not isinstance(node, dict):
            continue
        ct = str(node.get("class_type") or "")
        if ct not in ("MiniMaxH3AddGuide",):
            # 只处理 AddGuide；ReferenceToVideo 的 ref_audios 槽位下面单独清
            continue
        inputs = node.get("inputs") or {}
        for key in list(inputs):
            value = inputs[key]
            if (isinstance(value, list) and len(value) == 2
                    and isinstance(value[0], str) and value[0] in load_audio_ids):
                # 只断 audio / audio_vae，不动 positive / latent / vae / image / frame_idx
                if key in ("audio", "audio_vae"):
                    inputs.pop(key, None)
    # 清理 conditioning 节点（MiniMaxH3ReferenceToVideo）的 ref_audios.ref_audio_* 槽位
    descriptor = template.get("audio")
    cond_id = str((descriptor or {}).get("conditioning_node") or "")
    if cond_id and cond_id in graph:
        inputs = graph[cond_id].setdefault("inputs", {})
        for key in [k for k in inputs
                    if str(k).startswith("ref_audios.ref_audio_")]:
            inputs.pop(key, None)


def _prune_graph(graph):
    """只保留从输出节点可达的节点，移除未使用的加载/中间节点。"""
    outputs = [nid for nid, node in graph.items()
               if isinstance(node, dict)
               and str(node.get("class_type", "")).startswith(("Save", "Preview"))]
    if not outputs:
        return
    keep = set()
    stack = list(outputs)
    while stack:
        nid = stack.pop()
        if nid in keep or nid not in graph:
            continue
        keep.add(nid)
        inputs = graph[nid].get("inputs") or {}
        for value in inputs.values():
            if (isinstance(value, list) and len(value) == 2
                    and isinstance(value[0], str) and value[0] in graph):
                stack.append(value[0])
    for nid in list(graph):
        if nid not in keep:
            graph.pop(nid, None)


def _video_output_nodes(entry) -> set:
    """从 history 的提交图中找出 SaveVideo 类产物节点 ID。

    ComfyUI 的 LoadVideo 也会在 outputs 留下输入文件预览；若按字典顺序盲取，
    会下载到原视频而不是超分/生成产物，因此需要先筛出真正的产物节点。
    """
    prompt = entry.get("prompt") if isinstance(entry, dict) else None
    graph = (prompt[2] if isinstance(prompt, (list, tuple)) and len(prompt) > 2
             else None)
    if not isinstance(graph, dict):
        return set()
    return {str(nid) for nid, node in graph.items()
            if isinstance(node, dict)
            and node.get("class_type") in _VIDEO_OUTPUT_CLASSES}


def _find_video_url(base, entry):
    """从 history.outputs 中找视频产物，优先取 SaveVideo 节点的结果。"""
    outputs = entry.get("outputs") if isinstance(entry, dict) else None
    preferred = _video_output_nodes(entry)
    ordered = sorted((outputs or {}).items(),
                     key=lambda kv: 0 if str(kv[0]) in preferred else 1)
    for _, node_output in ordered:
        if not isinstance(node_output, dict):
            continue
        for key in ("videos", "gifs", "files", "images"):
            items = node_output.get(key)
            if not isinstance(items, list):
                continue
            for item in items:
                if not isinstance(item, dict):
                    continue
                filename = str(item.get("filename") or "")
                if Path(filename).suffix.lower() not in _VIDEO_SUFFIXES:
                    continue
                query = urlencode({
                    "filename": filename,
                    "subfolder": item.get("subfolder") or "",
                    "type": item.get("type") or "output",
                })
                return f"{base}/view?{query}"
    raise VideoComfyError("ComfyUI 未返回视频（请确认模板包含 SaveVideo 节点）")


def _prompt_with_ref_tags(prompt, ref_count, audio_count):
    """ref2v 提示词没有任何参考标签时，自动前置 <Picture N>/<Audio N>。"""
    lower = (prompt or "").lower()
    if "<picture" in lower or "<audio" in lower:
        return prompt
    tags = [f"<Picture {i}>" for i in range(1, ref_count + 1)]
    tags += [f"<Audio {i}>" for i in range(1, audio_count + 1)]
    if not tags:
        return prompt
    return " ".join(tags) + " " + (prompt or "")


def generate_video(prompt, *, base_url, template, duration=0, resolution="", ratio="",
                   first_frame=None, last_frame=None, references=None, audios=None,
                   first_guide_image=None, cover_seconds=0, silent=False,
                   seed=None, timeout=1800, submit_timeout=60,
                   on_progress=None, sid=None) -> dict:
    """按视频模板生成视频，返回含 video_url 与生成元数据的字典。

    template 为 comfy_templates 解析出的视频模板（media=video）。
    失败抛 VideoComfyError（继承 VideoGenError），由 tools 层统一转文案。
    """
    base = _ci._base_url(base_url)
    if not isinstance(template, dict) or not isinstance(template.get("graph"), dict):
        raise VideoComfyError("未找到可用的视频模板")
    graph = copy.deepcopy(template["graph"])
    task = str(template.get("task") or "")
    refs = [str(r) for r in (references or []) if r]
    audio_files = [str(a) for a in (audios or []) if a]
    if silent and audio_files:
        raise VideoComfyError("静音模式不能同时传入参考音频")
    if silent:
        audio_files = []

    if task == "ref2v":
        limit, unsupported = _reference_capacity(template)
        if unsupported:
            raise VideoComfyError(unsupported)
        if not refs:
            raise VideoComfyError("参考图生视频至少需要 1 张参考图")
        if len(refs) > limit:
            raise VideoComfyError(f"当前模板最多支持 {limit} 张参考图")
        audio_limit, audio_unsupported = _audio_capacity(template)
        if audio_files:
            if audio_unsupported:
                raise VideoComfyError(audio_unsupported)
            if len(audio_files) > audio_limit:
                raise VideoComfyError(f"当前模板最多支持 {audio_limit} 段参考音频")
    elif task == "fl2v":
        if not first_frame and not last_frame:
            raise VideoComfyError("首帧和尾帧至少提供一个")
    elif task == "t2v":
        if first_frame or last_frame or refs or audio_files:
            raise VideoComfyError("文生视频模板不接受图片或音频输入")

    frames, err = _resolve_frames(template, duration, cover_seconds=cover_seconds)
    if err:
        raise VideoComfyError(err)
    res_values, notes, err = _resolution_values(template, resolution, ratio)
    if err:
        raise VideoComfyError(err)

    if seed is None:
        seed = random.randint(0, 2 ** 63 - 1)
    try:
        seed = int(seed) % (2 ** 63)
    except (TypeError, ValueError):
        seed = random.randint(0, 2 ** 63 - 1)

    values = {
        "{{PROMPT}}": prompt or "",
        "{{SEED}}": seed,
        "{{FRAMES}}": frames,
        "{{BATCH}}": 1,
        "{{NEGATIVE}}": "",
    }
    values.update(res_values)

    image_names = [_ci._upload_image(base, path) for path in refs] if refs else []
    audio_names = [_upload_audio(base, path) for path in audio_files] if audio_files else []

    # 首尾帧：按实际输入注入文件名；未提供的删除对应连线，最后统一剪枝
    if task == "fl2v":
        frames_cfg = template.get("frames") if isinstance(template.get("frames"), dict) else {}
        cond_id = str(frames_cfg.get("conditioning_node") or "")
        if not cond_id:
            for nid, node in graph.items():
                inputs = node.get("inputs") if isinstance(node, dict) else None
                if isinstance(inputs, dict) and ("first_frame" in inputs or "last_frame" in inputs):
                    cond_id = str(nid)
                    break
        for kind, load_key, input_key, name in (
                ("first", "first_load", "first_frame", first_frame),
                ("last", "last_load", "last_frame", last_frame)):
            load_id = str(frames_cfg.get(load_key) or "")
            if name:
                if load_id and load_id in graph:
                    graph[load_id].setdefault("inputs", {})["image"] = (
                        _ci._upload_image(base, name))
            elif cond_id and cond_id in graph:
                graph[cond_id].setdefault("inputs", {}).pop(
                    frames_cfg.get(f"{kind}_input") or input_key, None)

    # 参考图 / 参考音频
    if task == "ref2v":
        if image_names:
            _apply_media(graph, template, "reference", image_names,
                         "image", "ref_images.ref_image_", "REF_IMAGE")
            ref_desc = template.get("reference") or {}
            cond_id = str(ref_desc.get("conditioning_node") or "")
            base_index = int(ref_desc.get("index_base") or 0)
            if cond_id and cond_id in graph:
                inputs = graph[cond_id].setdefault("inputs", {})
                prefix = str(ref_desc.get("input_prefix") or "ref_images.ref_image_")
                limit_index = base_index + len(image_names)
                for key in [k for k in inputs if str(k).startswith(prefix)]:
                    try:
                        index = int(str(key)[len(prefix):])
                    except ValueError:
                        continue
                    if index >= limit_index:
                        inputs.pop(key, None)
        if audio_names:
            _apply_media(graph, template, "audio", audio_names,
                         "audio", "ref_audios.ref_audio_", "REF_AUDIO")
            # 模板默认 CreateVideo.audio 接 VAEDecodeAudio（模型原生生成），
            # 有音频时改接 LoadAudio 输出，让用户传入的音频直通成片音轨。
            _wire_create_video_audio_to_load(graph, template)
        else:
            # 无参考音频：
            #   1) 断开 AddGuide / ReferenceToVideo 上指向 LoadAudio 的条件引导连线
            #      （让模型只靠视觉引导生视频）；
            #   2) CreateVideo.audio 保持模板默认接 VAEDecodeAudio，让模型按提示词
            #      原生生成环境音/音效；
            #   3) 清理 LoadAudio 占位占位符，让 _prune_graph 剪掉孤立节点。
            _disconnect_load_audio_conditioning(graph, template)
        prompt = _prompt_with_ref_tags(prompt, len(image_names), len(audio_names))
        values["{{PROMPT}}"] = prompt

    # 首帧衔接：把上一段尾帧锚定到 AddGuide.image（MTV 段间硬衔接）。
    _apply_guide_image(graph, template, first_guide_image,
                       lambda p: _ci._upload_image(base, p), values, notes)

    # 如果 AddGuide 还在 graph 但它的所有锚定输入（image / audio / audio_vae）
    # 都已经被上方"无音频断连"和"无 guide_image 断连"清掉了，ComfyUI 的
    # MiniMaxH3AddGuide 会直接报错 "needs an image or an audio to anchor"。
    # 此时旁路掉 AddGuide：让下游 BasicGuider 直接接 ReferenceToVideo 的
    # cond 输出，然后删掉 AddGuide 节点，后续 _prune_graph 清理孤立节点。
    for nid, node in list(graph.items()):
        if not isinstance(node, dict):
            continue
        if str(node.get("class_type") or "") != "MiniMaxH3AddGuide":
            continue
        inputs = node.get("inputs") or {}
        has_image = bool(inputs.get("image"))
        has_audio = bool(inputs.get("audio"))
        # 只检查 image / audio 两个真正的锚定输入；audio_vae 是辅助 VAE
        # 加载节点，不参与锚定判断。两个锚定都空时才需要旁路 AddGuide。
        if has_image or has_audio:
            continue  # 至少有一个锚定，保留 AddGuide
        # 取 AddGuide 的 positive 输入源（即 ReferenceToVideo 的 cond 输出）
        positive_src = inputs.get("positive")
        if isinstance(positive_src, list) and len(positive_src) == 2:
            src_id = str(positive_src[0])
            # 把所有下游节点中指向 AddGuide cond 输出（slot 0）的连线，
            # 改写为直接指向 positive_src 的 cond 输出（slot 0）
            for other in graph.values():
                if not isinstance(other, dict):
                    continue
                oinputs = other.get("inputs") or {}
                for key, val in list(oinputs.items()):
                    if (isinstance(val, list) and len(val) == 2
                            and str(val[0]) == nid and int(val[1]) == 0):
                        oinputs[key] = [src_id, 0]
        # 删掉 AddGuide，后续 _prune_graph 会清理孤立的 LoadAudio /
        # LoadImage(guide) / AudioVAE 等不再被引用的节点
        del graph[nid]
        notes.append(
            "AddGuide 无锚定输入（未传音频且无首帧衔接），已旁路并移除。")

    # 静音模式：所有任务（t2v / fl2v / ref2v）统一移除 CreateVideo 的音频输入，
    # 让成片完全无音轨（既无用户音频直通，也无模型生成的环境音）。
    if silent:
        _strip_audio_track(graph)
        notes.append("已按要求生成完全静音的成片（无音轨）。")

    graph = _ci._substitute(graph, values)
    _prune_graph(graph)

    client_id = str(uuid.uuid4())
    cancel_token = _media_cancel.register(
        sid, "video", "comfyui",
        lambda: _ci.interrupt(base, client_id))

    def emit(fields):
        if not on_progress:
            return
        try:
            on_progress(stage=fields.get("stage"), percent=fields.get("percent"))
        except TypeError:
            try:
                on_progress(stage=fields.get("stage"))
            except Exception:
                pass
        except Exception:
            pass

    began = time.monotonic()
    try:
        reporter = _ci._ProgressReporter(emit)
        reporter.emit(stage="queued", percent=None)
        ws = _ci._connect_ws(base, client_id)
        try:
            prompt_id = _ci._submit(base, graph, client_id)
        except Exception:
            if ws is not None:
                try:
                    ws.close()
                except Exception:
                    pass
            raise
        stop_event = threading.Event()
        thread = threading.Thread(
            target=reporter.run,
            args=(base, client_id, prompt_id, stop_event, ws),
            daemon=True, name="comfy-video-ws")
        thread.start()
        try:
            entry = _ci._poll(
                base, prompt_id, time.monotonic() + max(1, int(timeout)),
                on_tick=lambda: _ci._poll_fallback_running(base, prompt_id, reporter),
                cancel_token=cancel_token,
                cancel_message="视频生成已取消（用户删除了该任务）",
                timeout_message=(
                    "视频生成超时（可能仍在排队或生成），请稍后重试或调大"
                    "「视频生成最大等待时间」"))
        finally:
            stop_event.set()
        reporter.emit(stage="done", percent=100)
        video_url = _find_video_url(base, entry)
        width = height = 0
        if res_values.get("{{WIDTH}}") and res_values.get("{{HEIGHT}}"):
            width, height = res_values["{{WIDTH}}"], res_values["{{HEIGHT}}"]
        return {
            "video_url": video_url,
            "elapsed": int(time.monotonic() - began),
            "frames": frames,
            "fps": int(_limits(template).get("fps") or 24),
            "seed": seed,
            "width": width,
            "height": height,
            "provider": "comfyui",
            "template": template.get("id") or "",
            "audio_note": bool(audio_names),
            "silent": bool(silent),
            "notes": notes,
        }
    finally:
        _media_cancel.unregister(sid, "video", cancel_token)
