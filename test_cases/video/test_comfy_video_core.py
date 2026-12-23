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
"""ComfyUI 视频核心逻辑测试。

覆盖 AC-8、AC-9、AC-10、AC-11、AC-20、AC-34、AC-35、AC-38 相关的纯逻辑：
帧数对齐、分辨率映射、提示词标签、参考素材注入与未使用节点裁剪。
"""

import json
from pathlib import Path

import pytest

from sources.imggen import comfy_templates as ct
from sources.video import comfy_client

_TEMPLATE_DIR = (Path(__file__).resolve().parents[2]
                 / "sources" / "comfy_templates")


def _builtin(name):
    data = json.loads((_TEMPLATE_DIR / f"{name}.json").read_text(encoding="utf-8"))
    tpl = ct._wrap(data, name, "builtin")
    assert tpl is not None
    return tpl


def test_builtin_templates_are_valid():
    for name in ("minimax_h3_video_t2v", "minimax_h3_video_fl2v",
                 "minimax_h3_video_ref2v"):
        tpl = _builtin(name)
        assert tpl["media"] == "video"
        assert tpl["task"] == name.rsplit("_", 1)[1]
        assert tpl["limits"]["min_frames"] == 124
        assert tpl["limits"]["max_frames"] == 362
        assert tpl["limits"]["frame_step"] == 17
        assert "480P" in tpl["limits"]["resolutions"]
        assert "SaveVideo" in {n.get("class_type") for n in tpl["graph"].values()}
    ref = _builtin("minimax_h3_video_ref2v")
    assert ref["graph"]["127"]["inputs"]["unet_name"] == \
        "minimax_h3_ref2va_pruned_int8_convrot.safetensors"
    assert ref["audio"]["max"] == 3
    assert ref["reference"]["max"] == 9


def test_frames_alignment_builtin():
    tpl = _builtin("minimax_h3_video_t2v")
    assert comfy_client._resolve_frames(tpl, 5) == (124, None)
    assert comfy_client._resolve_frames(tpl, 15) == (362, None)
    frames, err = comfy_client._resolve_frames(tpl, 7)
    assert err is None
    assert frames == 175  # 124 + 3 * 17
    _, err = comfy_client._resolve_frames(tpl, 3)
    assert "秒" in err
    _, err = comfy_client._resolve_frames(tpl, 20)
    assert "秒" in err


def test_frames_alignment_user_limits():
    tpl = {"task": "t2v", "defaults": {}, "graph": {},
           "limits": {"min_frames": 100, "max_frames": 200,
                      "frame_step": 10, "fps": 10}}
    assert comfy_client._resolve_frames(tpl, 10) == (100, None)
    assert comfy_client._resolve_frames(tpl, 12) == (120, None)
    _, err = comfy_client._resolve_frames(tpl, 25)
    assert "秒" in err


def test_frames_alignment_covers_audio_seconds():
    """参考音频必须被完整覆盖：就近对齐压短时按帧步进向上补足。"""
    tpl = _builtin("minimax_h3_video_t2v")
    frames, err = comfy_client._resolve_frames(tpl, 6, cover_seconds=6.0)
    assert err is None
    assert frames >= 6 * 24          # 144 帧；就近对齐只有 141 帧
    frames, err = comfy_client._resolve_frames(tpl, 6, cover_seconds=6.93)
    assert err is None
    assert frames / 24 >= 6.93
    _, err = comfy_client._resolve_frames(tpl, 5, cover_seconds=16)
    assert "超过当前模板最长可覆盖时长" in err


def test_resolution_mapping_and_validation():
    tpl = _builtin("minimax_h3_video_fl2v")
    values, notes, err = comfy_client._resolution_values(tpl, "1080P", "9:16")
    assert err is None and not notes
    assert values["{{WIDTH}}"] == 1080 and values["{{HEIGHT}}"] == 1920
    assert values["{{ASPECT_RATIO}}"] == "9:16 (Portrait Widescreen)"
    assert values["{{MEGAPIXELS}}"] == 2.07

    values, notes, err = comfy_client._resolution_values(tpl, "480P", "16:9")
    assert err is None and not notes
    assert values["{{WIDTH}}"] == 854 and values["{{HEIGHT}}"] == 480
    assert values["{{MEGAPIXELS}}"] == 0.41

    _, _, err = comfy_client._resolution_values(tpl, "2K", "16:9")
    assert "分辨率" in err
    _, _, err = comfy_client._resolution_values(tpl, "720P", "4:3")
    assert "画幅" in err


def test_template_without_resolution_placeholder_notes():
    tpl = {"task": "t2v", "defaults": {}, "limits": {},
           "graph": {"1": {"class_type": "SaveVideo", "inputs": {}}}}
    values, notes, err = comfy_client._resolution_values(tpl, "", "")
    assert err is None and values == {}
    assert any("未暴露分辨率" in n for n in notes)


def test_both_omitted_falls_back_to_template_defaults():
    """resolution 和 ratio 都省略时，从 template.defaults 回退（修复前此场景返回空值）。"""
    tpl = {
        "task": "ref2v",
        "defaults": {"ASPECT_RATIO": "16:9 (Widescreen)", "MEGAPIXELS": 0.92},
        "limits": {"resolutions": ["480P", "720P", "1080P"],
                   "ratios": ["16:9", "9:16", "1:1"]},
        "graph": {"115": {"class_type": "ResolutionSelector",
                          "inputs": {"aspect_ratio": "{{ASPECT_RATIO}}",
                                     "megapixels": "{{MEGAPIXELS}}"}},
                  "92": {"class_type": "SaveVideo"}},
    }
    values, notes, err = comfy_client._resolution_values(tpl, "", "")
    assert err is None, f"双空不应报错，实际 {err}"
    assert values != {}, "values 不能为空——defaults 里有 ASPECT_RATIO 和 MEGAPIXELS"
    assert values["{{ASPECT_RATIO}}"] == "16:9 (Widescreen)"
    assert values["{{MEGAPIXELS}}"] == 0.92
    assert values.get("{{WIDTH}}") == 1280
    assert values.get("{{HEIGHT}}") == 720


def test_both_omitted_uses_default_width_height_when_no_selector():
    """模板只暴露 WIDTH/HEIGHT（非 ResolutionSelector）时，defaults.WIDTH/HEIGHT 也应回退。"""
    tpl = {
        "task": "t2v",
        "defaults": {"WIDTH": 1280, "HEIGHT": 720},
        "limits": {"resolutions": ["480P", "720P", "1080P"],
                   "ratios": ["16:9", "9:16", "1:1"]},
        "graph": {"136": {"class_type": "MiniMaxH3ImageToVideo",
                          "inputs": {"width": "{{WIDTH}}", "height": "{{HEIGHT}}"}},
                  "92": {"class_type": "SaveVideo"}},
    }
    values, notes, err = comfy_client._resolution_values(tpl, "", "")
    assert err is None
    assert values["{{WIDTH}}"] == 1280
    assert values["{{HEIGHT}}"] == 720


def test_resolution_only_prefers_defaults_ratio_over_hardcode():
    """只传 resolution 时，ratio 优先从 defaults.ASPECT_RATIO 取，再硬编码兜底。"""
    tpl = {
        "task": "ref2v",
        "defaults": {"ASPECT_RATIO": "9:16 (Portrait Widescreen)",
                     "MEGAPIXELS": 0.92},
        "limits": {"resolutions": ["480P", "720P", "1080P"],
                   "ratios": ["16:9", "9:16", "1:1"]},
        "graph": {},
    }
    values, notes, err = comfy_client._resolution_values(tpl, "720P", "")
    assert err is None
    # 应使用 defaults 里的 9:16，而不是硬编码 16:9
    assert values["{{ASPECT_RATIO}}"] == "9:16 (Portrait Widescreen)"
    assert values["{{WIDTH}}"] == 720
    assert values["{{HEIGHT}}"] == 1280


def test_ratio_only_prefers_defaults_megapixels_over_hardcode():
    """只传 ratio 时，resolution 优先从 defaults.MEGAPIXELS 反推，再硬编码兜底。"""
    tpl = {
        "task": "ref2v",
        "defaults": {"ASPECT_RATIO": "16:9 (Widescreen)",
                     "MEGAPIXELS": 2.07},  # 1080P
        "limits": {"resolutions": ["480P", "720P", "1080P"],
                   "ratios": ["16:9", "9:16", "1:1"]},
        "graph": {},
    }
    values, notes, err = comfy_client._resolution_values(tpl, "", "16:9")
    assert err is None
    # 应反推出 1080P（2.07 MP），而不是硬编码 720P（0.92 MP）
    assert values["{{MEGAPIXELS}}"] == 2.07
    assert values["{{WIDTH}}"] == 1920
    assert values["{{HEIGHT}}"] == 1080


def test_prompt_ref_tags():
    assert comfy_client._prompt_with_ref_tags("一只猫", 2, 1).startswith(
        "<Picture 1> <Picture 2> <Audio 1> 一只猫")
    text = "<Picture 3> 一只猫"
    assert comfy_client._prompt_with_ref_tags(text, 2, 0) == text
    text2 = "<Audio 1> 一只猫"
    assert comfy_client._prompt_with_ref_tags(text2, 2, 1) == text2


def _two_branch_graph():
    return {
        "save": {"class_type": "SaveVideo", "inputs": {"video": ["keep", 0]}},
        "keep": {"class_type": "CreateVideo", "inputs": {"images": ["load", 0]}},
        "load": {"class_type": "LoadImage", "inputs": {"image": "{{FIRST_FRAME}}"}},
        "dead": {"class_type": "LoadImage", "inputs": {"image": "{{LAST_FRAME}}"}},
    }


def test_prune_removes_unreachable_nodes():
    graph = _two_branch_graph()
    comfy_client._prune_graph(graph)
    assert set(graph) == {"save", "keep", "load"}


def test_apply_media_clones_audio_branches():
    graph = {
        "136": {"class_type": "MiniMaxH3ReferenceToVideo",
                "inputs": {"ref_audios.ref_audio_0": ["200", 0]}},
        "200": {"class_type": "LoadAudio", "inputs": {"audio": "{{REF_AUDIO_1}}"}},
    }
    tpl = {"audio": {"max": 3, "conditioning_node": "136",
                     "input_prefix": "ref_audios.ref_audio_",
                     "index_base": 0,
                     "branch": {"load": "200", "chain": []}}}
    assert comfy_client._apply_media(
        graph, tpl, "audio", ["a.wav", "b.mp3"], "audio",
        "ref_audios.ref_audio_", "REF_AUDIO")
    assert graph["200"]["inputs"]["audio"] == "a.wav"
    keys = [k for k in graph["136"]["inputs"] if k.startswith("ref_audios.")]
    assert len(keys) == 2


def test_find_video_url_and_missing_output():
    entry = {"outputs": {"92": {"images": [
        {"filename": "a.mp4", "subfolder": "video", "type": "output"}]}}}
    url = comfy_client._find_video_url("http://127.0.0.1:8188", entry)
    assert "/view?" in url and "a.mp4" in url
    with pytest.raises(comfy_client.VideoComfyError):
        comfy_client._find_video_url("http://127.0.0.1:8188", {"outputs": {}})


def test_find_video_url_prefers_save_node():
    """超分图里 LoadVideo 会留下输入预览，必须优先取 SaveVideo 的产物。"""
    entry = {
        "prompt": [0, "pid", {
            "73": {"class_type": "LoadVideo", "inputs": {}},
            "76": {"class_type": "SaveVideo", "inputs": {}},
        }],
        "outputs": {
            "73": {"images": [{"filename": "upload_480.mp4",
                               "subfolder": "", "type": "input"}]},
            "76": {"images": [{"filename": "upscaled_720.mp4",
                               "subfolder": "video", "type": "output"}]},
        },
    }
    url = comfy_client._find_video_url("http://127.0.0.1:8188", entry)
    assert "upscaled_720.mp4" in url and "upload_480.mp4" not in url
