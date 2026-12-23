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
"""四套 MiniMax H3 4 步 Turbo 内置视频模板测试。

覆盖 specs/done/ComfyUI生视频接入.md AC-44~AC-46：独立播种、
原模板不变、LoRA 双接线、三分辨率映射及新的内置模板种子目录。
"""

import copy
import json
from pathlib import Path

import pytest

from sources.imggen import comfy_templates as ct
from sources.video import comfy_client

_ROOT = Path(__file__).resolve().parents[2]
_TEMPLATE_DIR = _ROOT / "sources" / "comfy_templates"
_FL_LORA = "minimax_h3_fl2v_turbo_8step_v1.0_comfyui_bf16.safetensors"
_REF_LORA = "minimax_h3_ref2v_turbo_4step_v0.1_comfyui_bf16.safetensors"
_CASES = [
    pytest.param({
        "original": "minimax_h3_video_t2v",
        "turbo": "minimax_h3_video_t2v_turbo",
        "task": "t2v", "scheduler": "105:9", "guider": "105:16",
        "unet": "105:6", "lora_node": "106", "lora": _FL_LORA,
    }, id="t2v"),
    pytest.param({
        "original": "minimax_h3_video_fl2v",
        "turbo": "minimax_h3_video_fl2v_turbo",
        "task": "fl2v", "scheduler": "105:9", "guider": "105:16",
        "unet": "105:6", "lora_node": "106", "lora": _FL_LORA,
    }, id="fl2v"),
    pytest.param({
        "original": "minimax_h3_video_ref2v",
        "turbo": "minimax_h3_video_ref2v_turbo",
        "task": "ref2v", "scheduler": "124", "guider": "126",
        "unet": "127", "lora_node": "201", "lora": _REF_LORA,
    }, id="ref2v"),
    pytest.param({
        "original": "minimax_h3_video_mtv_ref2v",
        "turbo": "minimax_h3_video_mtv_ref2v_turbo",
        "task": "ref2v", "scheduler": "124", "guider": "126",
        "unet": "127", "lora_node": "203", "lora": _REF_LORA,
    }, id="mtv-ref2v"),
]


def _data(name):
    return json.loads((_TEMPLATE_DIR / f"{name}.json").read_text(encoding="utf-8"))


def _placeholders(graph):
    found = set()

    def walk(value):
        if isinstance(value, dict):
            for item in value.values():
                walk(item)
        elif isinstance(value, list):
            for item in value:
                walk(item)
        elif isinstance(value, str) and value.startswith("{{") and value.endswith("}}"):
            found.add(value)

    walk(graph)
    return found


def _assert_graph_references_resolve(graph):
    dangling = []
    for node_id, node in graph.items():
        stack = [node.get("inputs") or {}]
        while stack:
            value = stack.pop()
            if isinstance(value, dict):
                stack.extend(value.values())
            elif isinstance(value, list):
                if (len(value) == 2 and isinstance(value[0], str)
                        and isinstance(value[1], int)):
                    if value[0] not in graph:
                        dangling.append((node_id, value))
                else:
                    stack.extend(value)
    assert dangling == []


def test_four_turbo_templates_seed_alongside_originals(tmp_path, monkeypatch):
    user = tmp_path / "user"
    monkeypatch.setattr(ct, "SEED_DIR", _TEMPLATE_DIR)
    monkeypatch.setattr(ct, "USER_DIR", user)

    assert ct.ensure_builtin_templates() is True
    for parameter in _CASES:
        case = parameter.values[0]
        original = case["original"]
        turbo = case["turbo"]
        assert (user / f"{original}.json").is_file()
        assert (user / f"{turbo}.json").is_file()
        wrapped = ct._wrap(_data(turbo), turbo, "builtin")
        assert wrapped["source"] == "builtin"
        assert wrapped["media"] == "video"
        assert wrapped["task"] == case["task"]

    # 新增可选模板不得改变原有按任务解析的默认选择。
    assert ct.DEFAULT_BY_TASK["t2v"] == "minimax_h3_video_t2v"
    assert ct.DEFAULT_BY_TASK["fl2v"] == "minimax_h3_video_fl2v"
    assert ct.DEFAULT_BY_TASK["ref2v"] == "minimax_h3_video_ref2v"


@pytest.mark.parametrize("case", _CASES)
def test_turbo_is_original_plus_only_four_step_lora(case):
    original = _data(case["original"])
    turbo = _data(case["turbo"])

    assert turbo["id"] == case["turbo"]
    assert "4 步 Turbo" in turbo["name"]
    assert set(turbo) == set(original)
    for key, value in original.items():
        if key not in {"id", "name", "description", "graph"}:
            assert turbo[key] == value, key
    assert turbo["limits"]["resolutions"] == ["480P", "720P", "1080P"]
    assert _placeholders(turbo["graph"]) == _placeholders(original["graph"])

    scheduler = case["scheduler"]
    guider = case["guider"]
    unet = case["unet"]
    lora_node = case["lora_node"]

    # 原模板保持 20 步、裸 UNET、无 LoRA，不能被新增模板反向修改。
    original_loras = [node for node in original["graph"].values()
                      if node.get("class_type") == "LoraLoaderModelOnly"]
    assert original_loras == []
    assert original["graph"][scheduler]["inputs"]["steps"] == 20
    assert original["graph"][scheduler]["inputs"]["model"] == [unet, 0]
    assert original["graph"][guider]["inputs"]["model"] == [unet, 0]

    # 用原图构造允许的唯一差异，防止复制后误改其它节点或 MTV 能力。
    expected = copy.deepcopy(original["graph"])
    expected[scheduler]["inputs"]["steps"] = 4
    expected[scheduler]["inputs"]["model"] = [lora_node, 0]
    expected[scheduler]["_meta"] = turbo["graph"][scheduler]["_meta"]
    expected[guider]["inputs"]["model"] = [lora_node, 0]
    expected[lora_node] = copy.deepcopy(turbo["graph"][lora_node])
    assert turbo["graph"] == expected

    lora = turbo["graph"][lora_node]
    assert lora["class_type"] == "LoraLoaderModelOnly"
    assert lora["inputs"] == {
        "model": [unet, 0], "lora_name": case["lora"], "strength_model": 1.0,
    }
    _assert_graph_references_resolve(turbo["graph"])


@pytest.mark.parametrize("case", _CASES)
@pytest.mark.parametrize("resolution,width,height,megapixels", [
    ("480P", 854, 480, 0.41),
    ("720P", 1280, 720, 0.92),
    ("1080P", 1920, 1080, 2.07),
])
def test_turbo_resolution_mapping(case, resolution, width, height, megapixels):
    template = ct._wrap(_data(case["turbo"]), case["turbo"], "builtin")
    values, notes, err = comfy_client._resolution_values(template, resolution, "16:9")

    assert err is None
    assert notes == []
    assert values["{{WIDTH}}"] == width
    assert values["{{HEIGHT}}"] == height
    assert values["{{ASPECT_RATIO}}"] == "16:9 (Widescreen)"
    assert values["{{MEGAPIXELS}}"] == megapixels


def test_builtin_seed_and_packaging_use_sources_root():
    assert ct.SEED_DIR == ct.RESOURCE_DIR / "sources" / "comfy_templates"
    assert not (_ROOT / "sources" / "imggen" / "comfy_templates").exists()
    for filename in ("launcher.spec", "launcher_win.spec"):
        text = (_ROOT / filename).read_text(encoding="utf-8")
        assert '("sources/comfy_templates", "sources/comfy_templates")' in text
        assert "sources/imggen/comfy_templates" not in text
