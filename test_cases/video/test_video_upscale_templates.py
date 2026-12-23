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
"""视频超分内置模板与导入校验测试（AC-1、AC-2、AC-15、AC-16、AC-27）。

覆盖：
- 内置 seedvr2_video_upscale 播种、任务标签与 upscale 元数据；
- 已存在的内置模板与种子一致时不动，内容变化时升级并备份旧副本到 backup/；
- 导入 task=upscale 模板时的 upscale / 占位符 / 节点 / 格式校验。
"""

import json
from pathlib import Path

import pytest

from sources.imggen import comfy_templates as ct

_TEMPLATE_DIR = (Path(__file__).resolve().parents[2]
                 / "sources" / "comfy_templates")


@pytest.fixture()
def dirs(tmp_path, monkeypatch):
    user = tmp_path / "user"
    monkeypatch.setattr(ct, "SEED_DIR", _TEMPLATE_DIR)
    monkeypatch.setattr(ct, "USER_DIR", user)
    return user


def _payload(**extra):
    data = {
        "id": "my_upscale", "name": "我的超分", "media": "video",
        "task": "upscale",
        "defaults": {"TEMPORAL_CHUNK": True},
        "limits": {"resolutions": ["720P", "1080P"]},
        "upscale": {"targets": ["720P", "1080P"], "default": "720P",
                    "max_factor": 4.0},
        "graph": {
            "1": {"class_type": "LoadVideo", "inputs": {"file": "{{VIDEO}}"}},
            "2": {"class_type": "SaveVideo", "inputs": {"video": ["1", 0]}},
        },
    }
    data.update(extra)
    return data


def test_builtin_upscale_seeded(dirs):
    """AC-1/AC-2：内置模板播种、可列出、元数据与节点齐全。"""
    assert ct.ensure_builtin_templates()
    assert (dirs / "seedvr2_video_upscale.json").is_file()
    items = ct.list_templates(media="video", task="upscale")
    assert [t["id"] for t in items] == ["seedvr2_video_upscale"]
    assert items[0]["source"] == "builtin"

    tpl = ct.get_template("seedvr2_video_upscale")
    assert tpl["task"] == "upscale" and tpl["media"] == "video"
    assert tpl["upscale"] == {"targets": ["720P", "1080P"],
                              "default": "720P", "max_factor": 4.0}
    assert tpl["defaults"]["TEMPORAL_CHUNK"] is True
    assert tpl["graph"]["73"]["inputs"]["file"] == "{{VIDEO}}"

    classes = {n["class_type"] for n in tpl["graph"].values()}
    for name in ("LoadVideo", "GetVideoComponents", "SeedVR2Preprocess",
                 "VAEEncode", "SeedVR2TemporalChunk",
                 "SeedVR2Conditioning", "KSampler", "SeedVR2TemporalMerge",
                 "VAEDecode", "SeedVR2PostProcessing", "CreateVideo",
                 "SaveVideo"):
        assert name in classes

    # VAE 不做分块（分块会在时间/空间接缝处产生残影与发虚）
    assert "VAEEncodeTiled" not in classes and "VAEDecodeTiled" not in classes
    # 时间分块改为手动块长 + 块间交叉淡化，并接上工具注入的占位符
    chunk = tpl["graph"]["66:99"]["inputs"]
    assert chunk["chunking_mode"] == "manual"
    assert chunk["chunking_mode.frames_per_chunk"] == "{{FRAMES_PER_CHUNK}}"
    assert chunk["temporal_overlap"] == "{{TEMPORAL_OVERLAP}}"
    # 校色用 lab：把色彩对齐原片但保留超分出的细节（wavelet 会把低频替换成插值原图，实测更软）
    assert tpl["graph"]["66:59"]["inputs"]["color_correction_method"] == "lab"
    # 主模型为 7B Sharp FP8：同条件下比 3B 少掉平坦区颗粒，又避开 INT8 量化路径的退化风险
    assert tpl["graph"]["66:52"]["inputs"]["unet_name"] == "seedvr2_7b_sharp_fp8_e4m3fn.safetensors"
    # 输出走 H.264 重编码 + 低 CRF，避免默认压缩吃掉超分细节
    # CRF 是 encoding 子选项下的必填项，键名必须是完整路径 format.codec.encoding.crf
    save = tpl["graph"]["76"]["inputs"]
    assert save["format"] == "mp4"
    assert save["format.codec"] == "h264"
    assert save["format.codec.encoding"] == "re-encode"
    assert save["format.codec.encoding.crf"] <= 14
    assert "format.codec.crf" not in save, "CRF 键必须是 format.codec.encoding.crf，否则提交报「Required input is missing」"


def test_builtin_upgraded_with_backup_when_changed(dirs):
    """内置模板随应用升级：旧副本备份到 backup/ 后覆盖为新版（不再原地保留旧版）。"""
    dirs.mkdir(parents=True, exist_ok=True)
    custom = dirs / "seedvr2_video_upscale.json"
    custom.write_text('{"name": "用户自定义"}', encoding="utf-8")
    ct.ensure_builtin_templates()
    assert json.loads(custom.read_text(encoding="utf-8"))["id"] == "seedvr2_video_upscale"
    backup = dirs / "backup" / "seedvr2_video_upscale.json"
    assert backup.read_text(encoding="utf-8") == '{"name": "用户自定义"}'


def test_upscale_task_registered():
    assert "upscale" in ct._TASKS_BY_MEDIA["video"]
    assert ct.DEFAULT_BY_TASK["upscale"] == "seedvr2_video_upscale"


def test_import_valid_upscale_template(dirs):
    tpl, err = ct.import_template(_payload())
    assert err is None, err
    assert tpl["task"] == "upscale" and tpl["media"] == "video"
    assert tpl["upscale"]["default"] == "720P"
    assert ct.get_template("my_upscale") is not None


def test_import_upscale_normalizes_targets(dirs):
    data = _payload(upscale={"targets": ["720p", "1080P", "720P"],
                             "default": "1080p", "max_factor": 3.5})
    tpl, err = ct.import_template(data)
    assert err is None, err
    assert tpl["upscale"] == {"targets": ["720P", "1080P"],
                              "default": "1080P", "max_factor": 3.5}


def test_import_upscale_requires_metadata(dirs):
    data = _payload()
    data.pop("upscale")
    _, err = ct.import_template(data)
    assert "必须声明 upscale" in err


@pytest.mark.parametrize("upscale,needle", [
    ({"targets": ["4K"], "default": "4K"}, "720P / 1080P"),
    ({"targets": [], "default": "720P"}, "不能为空"),
    ({"targets": ["720P"], "default": "1080P"}, "必须属于"),
    ({"targets": ["720P"], "max_factor": 9.0}, "1.01~8.0"),
    ({"targets": ["720P"], "max_factor": "fast"}, "必须是数字"),
    ("720P", "必须是对象"),
])
def test_import_upscale_rejects_bad_metadata(dirs, upscale, needle):
    _, err = ct.import_template(_payload(upscale=upscale))
    assert err and needle in err


def test_import_upscale_requires_video_placeholder(dirs):
    graph = _payload()["graph"]
    graph["1"]["inputs"]["file"] = "fixed.mp4"
    _, err = ct.import_template(_payload(graph=graph))
    assert "{{VIDEO}}" in err


@pytest.mark.parametrize("graph,needle", [
    ({"2": {"class_type": "SaveVideo", "inputs": {}}}, "LoadVideo"),
    ({"1": {"class_type": "LoadVideo", "inputs": {"file": "{{VIDEO}}"}}},
     "SaveVideo"),
])
def test_import_upscale_requires_video_nodes(dirs, graph, needle):
    _, err = ct.import_template(_payload(graph=graph))
    assert needle in err


def test_import_upscale_rejects_ui_format(dirs):
    _, err = ct.import_template({
        "name": "超分", "media": "video", "task": "upscale",
        "graph": {"nodes": [], "links": []},
    })
    assert "API" in err


def test_import_upscale_saved_file_is_api_graph(dirs):
    tpl, err = ct.import_template(_payload())
    assert err is None, err
    saved = json.loads((dirs / f"{tpl['id']}.json").read_text(encoding="utf-8"))
    assert saved["task"] == "upscale"
    assert saved["upscale"]["targets"] == ["720P", "1080P"]
