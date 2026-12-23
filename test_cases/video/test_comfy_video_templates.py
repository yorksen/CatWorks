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
"""视频模板导入 / 转换 / 管理测试。

覆盖 AC-22~AC-26、AC-36~AC-40 中与模板元数据、导入校验、转换草稿相关的部分。
"""

import json

import pytest

from sources.imggen import comfy_templates as ct


def _graph(class_type="MiniMaxH3ImageToVideo", **inputs):
    return {"1": {"class_type": class_type, "inputs": inputs}}


def _video_tpl(tid, task="t2v", **extra):
    data = {
        "id": tid, "name": tid, "media": "video", "task": task,
        "defaults": {"FRAMES": 124, "SEED": 0},
        "limits": {"min_frames": 124, "max_frames": 362,
                   "frame_step": 17, "fps": 24},
        "graph": _graph(prompt="{{PROMPT}}", length="{{FRAMES}}"),
    }
    data.update(extra)
    return data


@pytest.fixture()
def dirs(tmp_path, monkeypatch):
    seed = tmp_path / "seed"
    user = tmp_path / "user"
    seed.mkdir()
    monkeypatch.setattr(ct, "SEED_DIR", seed)
    monkeypatch.setattr(ct, "USER_DIR", user)
    return seed, user


def _write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def test_import_video_template_requires_limits(dirs):
    data = _video_tpl("v1")
    data.pop("limits")
    _, err = ct.import_template(data)
    assert "min_frames" in err


def test_import_video_template_rejects_invalid_fps(dirs):
    data = _video_tpl("v1")
    data["limits"]["fps"] = "fast"
    _, err = ct.import_template(data)
    assert "fps" in err


def test_import_valid_video_template(dirs):
    tpl, err = ct.import_template(_video_tpl("v1"))
    assert err is None
    assert tpl["media"] == "video"
    assert tpl["limits"]["min_frames"] == 124
    assert ct.get_template("v1") is not None


def test_import_fl2v_requires_frames_descriptor(dirs):
    tpl, err = ct.import_template(_video_tpl("v1", task="fl2v"))
    assert "frames" in err
    data = _video_tpl("v2", task="fl2v")
    data["frames"] = {"conditioning_node": "1", "first_load": "10",
                      "last_load": "11", "first_input": "first_frame",
                      "last_input": "last_frame"}
    tpl, err = ct.import_template(data)
    assert err is None and tpl["frames"]["first_load"] == "10"


def test_convert_video_t2v_graph():
    graph = _graph(prompt="一只猫", width=1024, height=576, length=124)
    tpl, err = ct.convert_api_graph(graph, "my t2v.json", media="video")
    assert err is None
    assert tpl["task"] == "t2v" and tpl["media"] == "video"
    inputs = tpl["graph"]["1"]["inputs"]
    assert inputs["prompt"] == "{{PROMPT}}"
    assert inputs["length"] == "{{FRAMES}}"
    assert inputs["width"] == "{{WIDTH}}" and inputs["height"] == "{{HEIGHT}}"
    assert tpl["defaults"]["FRAMES"] == ct.PLACEHOLDER
    assert tpl["limits"]["min_frames"] == ct.PLACEHOLDER


def test_convert_video_fl2v_graph():
    graph = {
        "1": {"class_type": "MiniMaxH3ImageToVideo",
              "inputs": {"prompt": "hi", "length": 124,
                         "first_frame": ["10", 0], "last_frame": ["11", 0]}},
        "10": {"class_type": "LoadImage", "inputs": {"image": "a.png"}},
        "11": {"class_type": "LoadImage", "inputs": {"image": "b.png"}},
    }
    tpl, err = ct.convert_api_graph(graph, "frames.json", media="video")
    assert err is None and tpl["task"] == "fl2v"
    assert tpl["graph"]["10"]["inputs"]["image"] == "{{FIRST_FRAME}}"
    assert tpl["graph"]["11"]["inputs"]["image"] == "{{LAST_FRAME}}"
    assert tpl["frames"]["first_load"] == "10"
    assert tpl["frames"]["last_load"] == "11"


def test_convert_video_ref2v_graph():
    graph = {
        "1": {"class_type": "MiniMaxH3ReferenceToVideo",
              "inputs": {"prompt": ["40", 0], "length": 124,
                         "ref_images.ref_image_0": ["20", 0],
                         "ref_audios.ref_audio_0": ["30", 0]}},
        "20": {"class_type": "LoadImage", "inputs": {"image": "a.png"}},
        "30": {"class_type": "LoadAudio", "inputs": {"audio": "a.wav"}},
        "40": {"class_type": "PrimitiveStringMultiline", "inputs": {"value": "hi"}},
    }
    tpl, err = ct.convert_api_graph(graph, "ref.json", media="video")
    assert err is None and tpl["task"] == "ref2v"
    assert tpl["graph"]["20"]["inputs"]["image"] == "{{REF_IMAGE_1}}"
    assert tpl["graph"]["30"]["inputs"]["audio"] == "{{REF_AUDIO_1}}"
    assert tpl["graph"]["40"]["inputs"]["value"] == "{{PROMPT}}"
    assert tpl["reference"]["max"] == 1
    assert tpl["audio"]["max"] == 1


def test_convert_video_upscale_graph(dirs):
    """AC-33：超分工作流可转换为 upscale 模板，且转换结果可直接导入。"""
    graph = {
        "1": {"class_type": "LoadVideo", "inputs": {"file": "a.mp4"}},
        "2": {"class_type": "GetVideoComponents", "inputs": {"video": ["1", 0]}},
        "3": {"class_type": "ResizeImageMaskNode",
              "inputs": {"input": ["2", 0], "resize_type": "scale by multiplier",
                         "resize_type.multiplier": 2.0}},
        "4": {"class_type": "KSampler", "inputs": {"seed": 123, "latent_image": ["3", 0]}},
        "5": {"class_type": "SaveVideo",
              "inputs": {"filename_prefix": "out", "video": ["4", 0]}},
    }
    tpl, err = ct.convert_api_graph(graph, "my upscale.json", media="video")
    assert err is None
    assert tpl["task"] == "upscale" and tpl["media"] == "video"
    assert tpl["graph"]["1"]["inputs"]["file"] == "{{VIDEO}}"
    assert tpl["graph"]["3"]["inputs"]["resize_type.multiplier"] == "{{UPSCALE_FACTOR}}"
    assert tpl["graph"]["4"]["inputs"]["seed"] == "{{SEED}}"
    assert tpl["graph"]["5"]["inputs"]["filename_prefix"] == "{{OUTPUT_PREFIX}}"
    assert tpl["upscale"] == {"targets": ["720P", "1080P"],
                              "default": "720P", "max_factor": 4.0}
    saved, err = ct.import_template(tpl)
    assert err is None and saved["task"] == "upscale"


def test_convert_video_upscale_requires_save_video():
    """AC-33：缺 SaveVideo 的超分图转换失败并给出中文原因。"""
    graph = {"1": {"class_type": "LoadVideo", "inputs": {"file": "a.mp4"}}}
    _, err = ct.convert_api_graph(graph, "x.json", media="video")
    assert "SaveVideo" in err


def test_video_task_set_includes_upscale(dirs):
    """AC-2/AC-27：视频任务枚举包含 upscale；缺 upscale 元数据时拒绝导入。"""
    assert "upscale" in ct._TASKS_BY_MEDIA["video"]
    tpl, err = ct.import_template(_video_tpl("v1", task="upscale"))
    assert tpl is None
    assert "必须声明 upscale" in err


def test_convert_rejects_ui_format():
    _, err = ct.convert_api_graph({"nodes": [], "links": []}, "x.json", media="video")
    assert "API" in err


def test_video_and_image_convert_cache_are_separate_api():
    # 转换逻辑本身无共享状态；此处验证两种媒体产出不同 task 集合
    img, err = ct.convert_api_graph(
        {"1": {"class_type": "CLIPTextEncode",
               "inputs": {"text": "hi", "positive": ["2", 0]}},
         "2": {"class_type": "PrimitiveStringMultiline", "inputs": {"value": "hi"}}},
        "img.json")
    assert err is None and img["media"] == "image"
    vid, err = ct.convert_api_graph(
        _graph(prompt="hi", length=124), "vid.json", media="video")
    assert err is None and vid["media"] == "video"
