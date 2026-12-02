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
