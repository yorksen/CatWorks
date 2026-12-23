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
"""MTV 段间首帧硬衔接（AddGuide.image 锚定上一段尾帧）测试。

覆盖 guide_image 能力：模板元数据解析与校验、能力探测（元数据优先 / 占位符回退）、
注入 / 断开连线 / 剪枝 / 不支持降级，以及提示词 [[不衔接]] 标记的识别。
"""

import json
from pathlib import Path

from sources.imggen import comfy_templates as ct
from sources.video import comfy_client
from sources.video import tools

_TEMPLATE_DIR = (Path(__file__).resolve().parents[2]
                 / "sources" / "comfy_templates")


def _builtin(name):
    data = json.loads((_TEMPLATE_DIR / f"{name}.json").read_text(encoding="utf-8"))
    tpl = ct._wrap(data, name, "builtin")
    assert tpl is not None
    return tpl


def _guide_graph():
    """最小可剪枝图：SaveVideo → AddGuide → guide LoadImage。"""
    return {
        "guide": {"class_type": "LoadImage",
                  "inputs": {"image": "{{GUIDE_IMAGE}}"}},
        "addguide": {"class_type": "MiniMaxH3AddGuide",
                     "inputs": {"image": ["guide", 0]}},
        "save": {"class_type": "SaveVideo",
                 "inputs": {"images": ["addguide", 0]}},
    }


# ---------- 模板能力声明 ----------

def test_mtv_template_declares_guide_image():
    tpl = _builtin("minimax_h3_video_mtv_ref2v")
    gi = tpl.get("guide_image")
    assert gi is not None
    assert gi["placeholder"] == "{{GUIDE_IMAGE}}"
    load_id = gi["load_node"]
    assert load_id in tpl["graph"]
    assert tpl["graph"][load_id]["inputs"]["image"] == "{{GUIDE_IMAGE}}"
    addguide = next(n for n in tpl["graph"].values()
                    if n.get("class_type") == "MiniMaxH3AddGuide")
    assert addguide["inputs"]["image"] == [load_id, 0]


def test_non_mtv_templates_have_no_guide_image():
    for name in ("minimax_h3_video_t2v", "minimax_h3_video_fl2v",
                 "minimax_h3_video_ref2v"):
        tpl = _builtin(name)
        assert "guide_image" not in tpl
        assert comfy_client._detect_guide_image(tpl["graph"], tpl) is None


# ---------- 能力探测 ----------

def test_detect_guide_image_uses_metadata():
    tpl = _builtin("minimax_h3_video_mtv_ref2v")
    load_id, placeholder = comfy_client._detect_guide_image(tpl["graph"], tpl)
    assert load_id == tpl["guide_image"]["load_node"]
    assert placeholder == "{{GUIDE_IMAGE}}"


def test_detect_guide_image_fallback_scans_placeholder():
    graph = {"1": {"class_type": "LoadImage",
                   "inputs": {"image": "{{GUIDE_IMAGE}}"}},
             "2": {"class_type": "SaveVideo", "inputs": {}}}
    assert comfy_client._detect_guide_image(graph, {}) == \
        ("1", "{{GUIDE_IMAGE}}")


def test_detect_guide_image_returns_none_when_absent():
    graph = {"1": {"class_type": "LoadImage", "inputs": {"image": "a.png"}},
             "2": {"class_type": "SaveVideo", "inputs": {}}}
    assert comfy_client._detect_guide_image(graph, {}) is None


# ---------- 元数据校验 ----------

def test_normalize_guide_image_valid():
    out = ct._normalize_guide_image(
        {"load_node": "1", "placeholder": "{{GUIDE_IMAGE}}"})
    assert out == {"load_node": "1", "input": "image",
                   "placeholder": "{{GUIDE_IMAGE}}"}


def test_normalize_guide_image_default_input():
    out = ct._normalize_guide_image({"load_node": "9"})
    assert out["input"] == "image"
    assert out["placeholder"] == "{{GUIDE_IMAGE}}"


def test_normalize_guide_image_invalid_returns_none():
    assert ct._normalize_guide_image(None) is None
    assert ct._normalize_guide_image("not a dict") is None
    assert ct._normalize_guide_image({"load_node": ""}) is None
    assert ct._normalize_guide_image(
        {"load_node": "1", "placeholder": "bad"}) is None


# ---------- 注入 / 断开 / 剪枝 / 降级 ----------

def test_apply_guide_image_injects_when_provided():
    graph = _guide_graph()
    template = {"guide_image": {"load_node": "guide",
                                "placeholder": "{{GUIDE_IMAGE}}"}}
    values, notes = {}, []
    ok = comfy_client._apply_guide_image(
        graph, template, "tail.png", lambda p: "uploaded_tail.png",
        values, notes)
    assert ok is True
    assert values["{{GUIDE_IMAGE}}"] == "uploaded_tail.png"
    assert not notes
    assert graph["addguide"]["inputs"]["image"] == ["guide", 0]


def test_apply_guide_image_omitted_disconnects_and_prunes():
    graph = _guide_graph()
    template = {"guide_image": {"load_node": "guide",
                                "placeholder": "{{GUIDE_IMAGE}}"}}
    values, notes = {}, []
    ok = comfy_client._apply_guide_image(
        graph, template, "", lambda p: "x.png", values, notes)
    assert ok is True
    assert "{{GUIDE_IMAGE}}" not in values
    assert "image" not in graph["addguide"]["inputs"]
    assert not notes
    comfy_client._prune_graph(graph)
    assert "guide" not in graph          # 孤立节点被剪
    assert "addguide" in graph           # 仍被 save 引用，保留
    assert "save" in graph


def test_apply_guide_image_unsupported_degrades():
    graph = {"save": {"class_type": "SaveVideo", "inputs": {}}}
    values, notes = {}, []
    ok = comfy_client._apply_guide_image(
        graph, {}, "tail.png", lambda p: "x.png", values, notes)
    assert ok is False
    assert notes and "不支持" in notes[0]
    assert "{{GUIDE_IMAGE}}" not in values


# ---------- 不衔接标记识别 ----------

def test_strip_no_link_tag_hits_chinese():
    text, hit = tools._strip_no_link_tag("[[不衔接]]本段是全新场景")
    assert hit is True
    assert "[[不衔接]]" not in text
    assert "全新场景" in text


def test_strip_no_link_tag_hits_full():
    text, hit = tools._strip_no_link_tag("[[不衔接上一段]]切镜")
    assert hit is True
    assert "[[不衔接上一段]]" not in text


def test_strip_no_link_tag_hits_english():
    text, hit = tools._strip_no_link_tag("开头 [[no_link]] 切镜")
    assert hit is True
    assert "[[no_link]]" not in text


def test_strip_no_link_tag_cleanup_whitespace():
    text, hit = tools._strip_no_link_tag("a [[不衔接]] b")
    assert hit is True
    assert text == "a b"


def test_strip_no_link_tag_no_hit_passthrough():
    text, hit = tools._strip_no_link_tag("正常衔接上一段")
    assert hit is False
    assert text == "正常衔接上一段"
