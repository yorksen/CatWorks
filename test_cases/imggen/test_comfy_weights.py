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
"""ComfyUI 模版权重解析与持久化缓存测试。"""

import errno
import json
from pathlib import Path

import pytest

from sources.imggen import comfy_weights as cw

ROOT = Path(__file__).resolve().parents[2]


def test_extract_weights_maps_paths_and_deduplicates():
    graph = {
        "1": {
            "class_type": "UNETLoader",
            "inputs": {"unet_name": r"video\model.safetensors"},
        },
        "2": {
            "class_type": "CLIPLoader",
            "inputs": {"clip_name": "qwen.safetensors"},
        },
        "3": {
            "class_type": "CLIPLoader",
            "inputs": {"clip_name": "qwen.safetensors"},
        },
        "4": {
            "class_type": "VAELoader",
            "inputs": {"vae_name": "vae.safetensors"},
        },
        "5": {
            "class_type": "LoraLoaderModelOnly",
            "inputs": {"lora_name": "turbo/fast.safetensors"},
        },
        "6": {
            "class_type": "UNETLoader",
            "inputs": {"unet_name": "{{MODEL}}"},
        },
        "7": {
            "class_type": "UNETLoader",
            "inputs": {"unet_name": ["8", 0]},
        },
        "8": {
            "class_type": "UNETLoader",
            "inputs": {"unet_name": "../outside.safetensors"},
        },
        "9": {
            "class_type": "UNETLoader",
            "inputs": {"unet_name": r"C:\models\absolute.safetensors"},
        },
        "10": {
            "class_type": "CLIPLoader",
            "inputs": {"clip_name": ""},
        },
    }

    assert cw.extract_weights(graph) == [
        {
            "filename": "model.safetensors",
            "install_path": "ComfyUI/models/diffusion_models/video/",
        },
        {
            "filename": "qwen.safetensors",
            "install_path": "ComfyUI/models/text_encoders/",
        },
        {
            "filename": "vae.safetensors",
            "install_path": "ComfyUI/models/vae/",
        },
        {
            "filename": "fast.safetensors",
            "install_path": "ComfyUI/models/loras/turbo/",
        },
    ]


@pytest.mark.parametrize(
    ("class_type", "input_name", "directory"),
    [
        ("DualCLIPLoader", "clip_name2", "text_encoders"),
        ("TripleCLIPLoader", "clip_name3", "text_encoders"),
        ("QuadrupleCLIPLoader", "clip_name4", "text_encoders"),
        ("LoraLoader", "lora_name", "loras"),
        ("CheckpointLoaderSimple", "ckpt_name", "checkpoints"),
        ("ControlNetLoader", "control_net_name", "controlnet"),
        ("CLIPVisionLoader", "clip_name", "clip_vision"),
        ("StyleModelLoader", "style_model_name", "style_models"),
        ("UpscaleModelLoader", "model_name", "upscale_models"),
        ("HypernetworkLoader", "hypernetwork_name", "hypernetworks"),
        ("GLIGENLoader", "gligen_name", "gligen"),
        ("AudioEncoderLoader", "audio_encoder_name", "audio_encoders"),
    ],
)
def test_extract_weights_covers_common_loaders(class_type, input_name, directory):
    graph = {"1": {"class_type": class_type, "inputs": {input_name: "weight.safetensors"}}}
    assert cw.extract_weights(graph) == [{
        "filename": "weight.safetensors",
        "install_path": f"ComfyUI/models/{directory}/",
    }]


@pytest.mark.parametrize(
    ("filename", "required_files"),
    [
        (
            "minimax_h3_image_t2i.json",
            {
                "minimax_h3_image_pruned_int8_convrot.safetensors",
                "qwen3vl_32b_minimax_h3_int8_convrot.safetensors",
                "qwen3.5_9b_w4a8_gptq.safetensors",
                "minimax_h3_image_vae_fp16.safetensors",
            },
        ),
        (
            "minimax_h3_video_t2v_turbo.json",
            {
                "minimax_h3_fl2va_pruned_int8_convrot.safetensors",
                "qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors",
                "minimax_h3_video_vae_fp16.safetensors",
                "minimax_h3_audio_vae_fp32.safetensors",
                "minimax_h3_fl2v_turbo_8step_v1.0_comfyui_bf16.safetensors",
            },
        ),
    ],
)
def test_real_builtin_templates_expose_all_weights(filename, required_files):
    template = json.loads((ROOT / "sources" / "comfy_templates" / filename).read_text("utf-8"))
    weights = cw.extract_weights(template["graph"])
    assert required_files <= {item["filename"] for item in weights}
    assert all(item["install_path"].startswith("ComfyUI/models/") for item in weights)


def _template():
    return {
        "id": "demo",
        "name": "演示模版",
        "media": "image",
        "graph": {
            "1": {"class_type": "VAELoader", "inputs": {"vae_name": "demo-vae.safetensors"}}
        },
    }


def test_load_weights_reuses_persistent_cache(tmp_path, monkeypatch):
    calls = 0
    original = cw.extract_weights

    def counted(graph):
        nonlocal calls
        calls += 1
        return original(graph)

    monkeypatch.setattr(cw, "extract_weights", counted)
    first, err = cw.load_weights(_template(), tmp_path)
    assert err is None
    assert first["template_name"] == "演示模版"
    assert first["weights"][0]["filename"] == "demo-vae.safetensors"
    assert (tmp_path / "demo.json").is_file()

    second, err = cw.load_weights(_template(), tmp_path)
    assert err is None
    assert second == first
    assert calls == 1


def test_load_weights_rebuilds_corrupt_cache(tmp_path):
    cache_dir = tmp_path / ".weights"
    cache_dir.mkdir()
    cache_file = cache_dir / "demo.json"
    cache_file.write_text("{broken", encoding="utf-8")

    result, err = cw.load_weights(_template(), cache_dir)
    assert err is None
    assert result["weights"][0]["filename"] == "demo-vae.safetensors"
    saved = json.loads(cache_file.read_text(encoding="utf-8"))
    assert saved["version"] == 1
    assert saved["weights"] == result["weights"]


def test_load_weights_reports_disk_full_and_removes_part(tmp_path, monkeypatch):
    def full_disk(src, dst):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(cw.os, "replace", full_disk)
    result, err = cw.load_weights(_template(), tmp_path)
    assert result is None
    assert "磁盘空间不足" in err
    assert not (tmp_path / "demo.json").exists()
    assert list(tmp_path.glob("*.part")) == []
