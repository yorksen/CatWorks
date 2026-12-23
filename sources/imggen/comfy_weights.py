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
"""ComfyUI 工作流权重依赖解析与持久化缓存。"""

import errno
import json
import os
from pathlib import Path
import tempfile

_CACHE_VERSION = 1

# class_type -> (inputs 字段, ComfyUI/models 下的标准目录)。
_LOADER_INPUTS = {
    "UNETLoader": (("unet_name", "diffusion_models"),),
    "UNETLoaderGGUF": (("unet_name", "diffusion_models"),),
    "DiffusionModelLoader": (("unet_name", "diffusion_models"),),
    "CLIPLoader": (("clip_name", "text_encoders"),),
    "CLIPLoaderGGUF": (("clip_name", "text_encoders"),),
    "DualCLIPLoader": (
        ("clip_name1", "text_encoders"),
        ("clip_name2", "text_encoders"),
    ),
    "DualCLIPLoaderGGUF": (
        ("clip_name1", "text_encoders"),
        ("clip_name2", "text_encoders"),
    ),
    "TripleCLIPLoader": (
        ("clip_name1", "text_encoders"),
        ("clip_name2", "text_encoders"),
        ("clip_name3", "text_encoders"),
    ),
    "QuadrupleCLIPLoader": (
        ("clip_name1", "text_encoders"),
        ("clip_name2", "text_encoders"),
        ("clip_name3", "text_encoders"),
        ("clip_name4", "text_encoders"),
    ),
    "VAELoader": (("vae_name", "vae"),),
    "LoraLoader": (("lora_name", "loras"),),
    "LoraLoaderModelOnly": (("lora_name", "loras"),),
    "CheckpointLoaderSimple": (("ckpt_name", "checkpoints"),),
    "ImageOnlyCheckpointLoader": (("ckpt_name", "checkpoints"),),
    "ControlNetLoader": (("control_net_name", "controlnet"),),
    "DiffControlNetLoader": (("control_net_name", "controlnet"),),
    "CLIPVisionLoader": (("clip_name", "clip_vision"),),
    "StyleModelLoader": (("style_model_name", "style_models"),),
    "UpscaleModelLoader": (("model_name", "upscale_models"),),
    "HypernetworkLoader": (("hypernetwork_name", "hypernetworks"),),
    "GLIGENLoader": (("gligen_name", "gligen"),),
    "ModelPatchLoader": (("name", "model_patches"),),
    "PhotoMakerLoader": (("photomaker_model_name", "photomaker"),),
    "AudioEncoderLoader": (("audio_encoder_name", "audio_encoders"),),
}


def _weight_location(raw_value, model_dir):
    if not isinstance(raw_value, str):
        return None
    value = raw_value.strip().replace("\\", "/")
    if not value or value.startswith("/") or "{{" in value or "}}" in value:
        return None
    parts = [part for part in value.split("/") if part and part != "."]
    if not parts or any(part == ".." or ":" in part for part in parts):
        return None
    filename = parts[-1]
    subdirectory = "/".join(parts[:-1])
    install_path = f"ComfyUI/models/{model_dir}/"
    if subdirectory:
        install_path += subdirectory + "/"
    return {"filename": filename, "install_path": install_path}


def extract_weights(graph):
    """按节点首次出现顺序返回去重后的权重文件名与安装目录。"""
    if not isinstance(graph, dict):
        return []
    weights = []
    seen = set()
    for node in graph.values():
        if not isinstance(node, dict):
            continue
        fields = _LOADER_INPUTS.get(node.get("class_type"), ())
        inputs = node.get("inputs")
        if not fields or not isinstance(inputs, dict):
            continue
        for input_name, model_dir in fields:
            item = _weight_location(inputs.get(input_name), model_dir)
            if item is None:
                continue
            key = (item["filename"], item["install_path"])
            if key in seen:
                continue
            seen.add(key)
            weights.append(item)
    return weights


def _cache_path(cache_dir, template_id):
    return Path(cache_dir) / f"{template_id}.json"


def _public_record(record):
    return {
        "template_id": record["template_id"],
        "template_name": record["template_name"],
        "media": record["media"],
        "weights": record["weights"],
    }


def _read_cache(path, template_id):
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return None
    if not isinstance(record, dict) or record.get("version") != _CACHE_VERSION:
        return None
    if record.get("template_id") != template_id:
        return None
    if not isinstance(record.get("template_name"), str):
        return None
    if not isinstance(record.get("media"), str):
        return None
    weights = record.get("weights")
    if not isinstance(weights, list):
        return None
    for item in weights:
        if not isinstance(item, dict):
            return None
        if not isinstance(item.get("filename"), str) or not item["filename"]:
            return None
        if not isinstance(item.get("install_path"), str) or not item["install_path"]:
            return None
    return _public_record(record)


def invalidate_weights(cache_dir, template_id):
    """删除指定模版的缓存；缓存尚不存在时视为成功。"""
    try:
        _cache_path(cache_dir, template_id).unlink()
    except FileNotFoundError:
        pass


def _write_cache(path, record):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=path.name + ".",
            suffix=".part",
            delete=False,
        ) as temporary:
            temporary_path = Path(temporary.name)
            json.dump(record, temporary, ensure_ascii=False, indent=2)
            temporary.write("\n")
            temporary.flush()
            os.fsync(temporary.fileno())
        os.replace(temporary_path, path)
    except OSError:
        if temporary_path is not None:
            try:
                temporary_path.unlink()
            except OSError:
                pass
        raise


def load_weights(template, cache_dir):
    """读取模版权重缓存；未命中或损坏时解析 graph 并原子重建。"""
    template_id = template.get("id")
    path = _cache_path(cache_dir, template_id)
    cached = _read_cache(path, template_id)
    if cached is not None:
        return cached, None

    record = {
        "version": _CACHE_VERSION,
        "template_id": template_id,
        "template_name": template.get("name", template_id),
        "media": template.get("media", ""),
        "weights": extract_weights(template.get("graph")),
    }
    try:
        _write_cache(path, record)
    except OSError as exc:
        if exc.errno == errno.ENOSPC:
            return None, "磁盘空间不足，无法保存权重信息缓存"
        return None, f"无法保存权重信息缓存：{exc}"
    return _public_record(record), None
