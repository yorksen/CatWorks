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
"""ComfyUI 模板管理测试（specs/done/ComfyUI 生图接入.md §3）。

覆盖：内置播种、单目录读写、内置/用户身份、导入校验与 ID 冲突、
复制为我的模板、恢复内置模板、删除限制、按任务解析回退。
"""

import json

import pytest

from sources.imggen import comfy_templates as ct


def _graph(prompt="{{PROMPT}}"):
    return {"1": {"class_type": "PrimitiveStringMultiline",
                  "inputs": {"value": prompt}}}


def _tpl(tid, task="t2i", **extra):
    data = {"id": tid, "name": tid, "media": "image", "task": task,
            "defaults": {"WIDTH": 1024, "HEIGHT": 1024},
            "graph": _graph()}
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


def test_ensure_copies_missing_and_skips_identical(dirs):
    """缺失的内置模板直接播种；与种子一致的副本不动、不产生备份。"""
    seed, user = dirs
    _write(seed / "a.json", _tpl("a"))
    _write(seed / "b.json", _tpl("b"))
    user.mkdir()
    (user / "a.json").write_bytes((seed / "a.json").read_bytes())

    assert ct.ensure_builtin_templates() is True
    assert (user / "a.json").read_bytes() == (seed / "a.json").read_bytes()
    assert (user / "b.json").is_file()
    assert not (user / "backup").exists()


def test_ensure_upgrades_changed_builtin_with_backup(dirs):
    """应用升级后内置模板内容变化：旧副本备份到 backup/ 并覆盖为新版。

    回归：旧版 minimax_h3_video_mtv_ref2v 无 guide_image 能力，只播种缺失会让
    老工作区永久停留在旧模板，段间首帧锚定静默降级为参考图软约束。
    """
    seed, user = dirs
    _write(seed / "a.json", _tpl("a", guide_image={"load_node": "202"}))
    user.mkdir()
    (user / "a.json").write_text('{"custom": true}', encoding="utf-8")
    cache_dir = user / ".weights"
    cache_dir.mkdir()
    cache_file = cache_dir / "a.json"
    cache_file.write_text('{"stale": true}', encoding="utf-8")

    assert ct.ensure_builtin_templates() is True
    assert not cache_file.exists()
    # 已升级为新版（含 guide_image 能力）
    assert json.loads((user / "a.json").read_text(encoding="utf-8"))["guide_image"]
    # 旧副本完整保留在 backup/，且备份目录不进入模板列表
    assert (user / "backup" / "a.json").read_text(encoding="utf-8") == '{"custom": true}'
    assert {t["id"] for t in ct.list_templates()} == {"a"}
    # 幂等：再次运行内容一致，不再覆盖、刷新备份或清空有效缓存
    (user / "backup" / "a.json").write_text('{"keep": 1}', encoding="utf-8")
    cache_file.write_text('{"keep_cache": true}', encoding="utf-8")
    assert ct.ensure_builtin_templates() is True
    assert (user / "backup" / "a.json").read_text(encoding="utf-8") == '{"keep": 1}'
    assert cache_file.read_text(encoding="utf-8") == '{"keep_cache": true}'


def test_list_only_reads_user_dir_and_marks_source(dirs):
    seed, user = dirs
    _write(seed / "builtin_t2i.json", _tpl("builtin_t2i"))
    _write(user / "mine.json", _tpl("mine", "i2i"))
    # 播种源存在但用户目录也缺失的内置模板会被补齐
    out = ct.list_templates()
    assert {t["id"] for t in out} == {"builtin_t2i", "mine"}
    by_id = {t["id"]: t for t in out}
    assert by_id["builtin_t2i"]["source"] == "builtin"
    assert by_id["mine"]["source"] == "user"
    assert "graph" not in by_id["builtin_t2i"]
    assert [t["id"] for t in ct.list_templates(task="i2i")] == ["mine"]


def test_get_template_rejects_invalid_id(dirs):
    _, user = dirs
    _write(user / "ok.json", _tpl("ok"))
    assert ct.get_template("ok")["id"] == "ok"
    assert ct.get_template("../ok") is None
    assert ct.get_template("missing") is None


def test_import_raw_api_graph_and_id_conflict(dirs):
    _, user = dirs
    _write(user / "mine.json", _tpl("mine"))
    tpl, err = ct.import_template({
        "id": "mine", "name": "我的模板", "media": "image", "task": "i2i", "graph": _graph(),
    })
    assert err is None
    assert tpl["id"] == "mine-2"
    assert tpl["source"] == "user"
    assert (user / "mine-2.json").is_file()


def test_import_rejects_invalid_id(dirs):
    for bad in ("../escape", "has space", "x" * 65):
        _, err = ct.import_template({
            "id": bad, "name": "模板", "media": "image", "task": "t2i", "graph": _graph(),
        })
        assert "模板 ID" in err


def test_import_rejects_ui_format_and_bad_reference(dirs):
    _, err = ct.import_template({"graph": {"nodes": [], "links": []}})
    assert "UI 格式" in err
    _, err = ct.import_template({
        "name": "模板", "media": "image", "task": "t2i",
        "graph": _graph(), "reference": {"max": 0},
    })
    assert "1~100" in err
    _, err = ct.import_template({
        "name": "模板", "media": "image", "task": "t2i",
        "graph": _graph(), "reference": {"max": "x"},
    })
    assert "整数" in err


def test_import_keeps_reference_absent_vs_null(dirs):
    _, user = dirs
    tpl, err = ct.import_template({
        "id": "no_ref", "name": "无参考", "media": "image", "task": "t2i", "graph": _graph()})
    assert err is None and "reference" not in ct.get_template(tpl["id"])
    tpl, err = ct.import_template({
        "id": "null_ref", "name": "空参考", "media": "image", "task": "i2i",
        "graph": _graph(), "reference": None})
    assert err is None
    assert ct.get_template(tpl["id"])["reference"] is None


def test_import_requires_name_task_media(dirs):
    """name / task / media 必须来自模板文件本身，缺字段或非法取值一律拒绝且不落盘。"""
    _, user = dirs
    _, err = ct.import_template({"graph": _graph()})
    assert "name" in err
    _, err = ct.import_template({"name": "模板", "media": "image", "graph": _graph()})
    assert "task" in err
    _, err = ct.import_template({"name": "模板", "task": "t2i", "graph": _graph()})
    assert "media" in err
    _, err = ct.import_template({
        "name": "模板", "task": "t2v", "media": "image", "graph": _graph()})
    assert "t2i" in err and "i2i" in err
    _, err = ct.import_template({
        "name": "模板", "task": "t2i", "media": "video", "graph": _graph()})
    assert "t2v" in err and "fl2v" in err
    assert not (user.exists() and list(user.glob("*.json")))


def test_import_renames_conflicting_names(dirs):
    """名称与现有模板重复时追加 (1)、(2)……，保证列表可区分。"""
    _, user = dirs
    _write(user / "a.json", _tpl("a", name="同名模板"))
    tpl, err = ct.import_template({
        "name": "同名模板", "media": "image", "task": "t2i", "graph": _graph()})
    assert err is None and tpl["name"] == "同名模板(1)"
    tpl2, err = ct.import_template({
        "name": "同名模板", "media": "image", "task": "t2i", "graph": _graph()})
    assert err is None and tpl2["name"] == "同名模板(2)"
    assert len(list(user.glob("*.json"))) == 3


def test_convert_api_graph_t2i_fills_metadata():
    graph = {"1": {"class_type": "CLIPTextEncode", "inputs": {"text": "cat"}},
             "2": {"class_type": "SaveImage", "inputs": {"images": ["1", 0]}}}
    tpl, err = ct.convert_api_graph(graph, "my_flow.json")
    assert err is None
    assert tpl["name"] == "my_flow" and tpl["id"] == "my_flow"
    assert tpl["media"] == "image" and tpl["task"] == "t2i"
    assert tpl["reference"] is None
    assert tpl["graph"]["1"]["inputs"]["text"] == "{{PROMPT}}"
    assert tpl["limits"]["step"] == ct.PLACEHOLDER
    assert set(tpl["limits"]) == {"min_pixels", "max_pixels", "min_side",
                                  "max_side", "step"}


def test_convert_injects_standard_placeholders():
    graph = {
        "1": {"class_type": "CLIPTextEncode", "inputs": {"text": "a cat"}},
        "2": {"class_type": "CLIPTextEncode", "inputs": {"text": "blurry"}},
        "3": {"class_type": "EmptyLatentImage",
              "inputs": {"width": 1024, "height": 768, "batch_size": 1}},
        "4": {"class_type": "KSampler", "inputs": {"seed": 42, "positive": ["1", 0],
              "negative": ["2", 0], "latent_image": ["3", 0]}},
        "8": {"class_type": "ImageScale", "inputs": {"image": ["6", 0],
              "width": 512, "height": 512}},
        "9": {"class_type": "SaveImage", "inputs": {"images": ["8", 0]}},
    }
    tpl, err = ct.convert_api_graph(graph, "sd.json")
    assert err is None
    g = tpl["graph"]
    assert g["1"]["inputs"]["text"] == "{{PROMPT}}"
    assert g["2"]["inputs"]["text"] == "blurry"
    assert g["4"]["inputs"]["seed"] == "{{SEED}}"
    assert g["3"]["inputs"]["width"] == "{{WIDTH}}"
    assert g["3"]["inputs"]["height"] == "{{HEIGHT}}"
    assert g["8"]["inputs"]["width"] == "{{OUT_WIDTH}}"
    assert g["8"]["inputs"]["height"] == "{{OUT_HEIGHT}}"
    assert tpl["defaults"]["WIDTH"] == 1024
    assert tpl["defaults"]["OUT_WIDTH"] == 512
    assert graph["3"]["inputs"]["width"] == 1024  # 原图不被修改


def test_convert_injects_reference_placeholder():
    graph = {"45": {"class_type": "LoadImage", "inputs": {"image": "cat.png"}}}
    injected, _ = ct._inject_placeholders(graph, {"branch": {"load": "45"}})
    assert injected["45"]["inputs"]["image"] == "{{IMAGE_1}}"
    assert graph["45"]["inputs"]["image"] == "cat.png"


def test_convert_prompt_skips_system_prompt_node():
    """用户提示词应写入 user_prompt 节点，不能误写进 system_prompt。"""
    graph = {
        "1": {"class_type": "KSampler", "inputs": {"seed": 1, "positive": ["2", 0]}},
        "2": {"class_type": "MiniMaxH3ImageConditioning",
              "inputs": {"prompt": ["3", 0], "clip": ["9", 0], "vae": ["9", 0]}},
        "3": {"class_type": "StringReplace",
              "inputs": {"string": ["4", 0], "find": "{input text}",
                         "replace": ["5", 0]}},
        "4": {"class_type": "PrimitiveStringMultiline",
              "inputs": {"value": "long task instructions " * 30},
              "_meta": {"title": "Text (task_prompt)"}},
        "5": {"class_type": "PrimitiveStringMultiline",
              "inputs": {"value": "a cat"},
              "_meta": {"title": "Text (user_prompt)"}},
        "6": {"class_type": "TextGenerateV2",
              "inputs": {"prompt": ["3", 0], "system_prompt": ["7", 0]}},
        "7": {"class_type": "PrimitiveStringMultiline",
              "inputs": {"value": "sys"},
              "_meta": {"title": "Text (system_prompt)"}},
        "9": {"class_type": "CLIPLoader", "inputs": {"clip_name": "x"}},
    }
    tpl, err = ct.convert_api_graph(graph, "mini.json")
    assert err is None
    g = tpl["graph"]
    assert g["5"]["inputs"]["value"] == "{{PROMPT}}"
    assert g["7"]["inputs"]["value"] == "sys"
    assert g["4"]["inputs"]["value"].startswith("long task")


def test_convert_output_requires_placeholder_replacement(dirs):
    """转换导出件含占位值，未补全时导入被拒；补全后可正常导入。"""
    graph = {"1": {"class_type": "CLIPTextEncode", "inputs": {"text": "cat"}}}
    tpl, _ = ct.convert_api_graph(graph, "flow.json")
    _, err = ct.import_template(tpl)
    assert "待用户填写" in err
    tpl["defaults"] = {"WIDTH": 1280, "HEIGHT": 720}
    tpl["limits"] = {"min_pixels": 1000000, "step": 16}
    saved, err = ct.import_template(tpl)
    assert err is None and saved["name"] == "flow"


def test_convert_api_graph_infers_i2i_reference_branch():
    graph = {
        "10": {"class_type": "MiniMaxH3ImageConditioning",
               "inputs": {"images.image_1": ["12", 0], "images.image_2": ["13", 0]}},
        "12": {"class_type": "ImageScale", "inputs": {"image": ["11", 0]}},
        "13": {"class_type": "ImageScale", "inputs": {"image": ["14", 0]}},
        "11": {"class_type": "LoadImage", "inputs": {"image": "a.png"}},
        "14": {"class_type": "LoadImage", "inputs": {"image": "b.png"}},
    }
    tpl, err = ct.convert_api_graph(graph, "edit.json")
    assert err is None
    assert tpl["task"] == "i2i"
    ref = tpl["reference"]
    assert ref["conditioning_node"] == "10"
    assert ref["max"] == 2
    assert ref["branch"] == {"load": "11", "chain": ["12"]}


def test_convert_api_graph_rejects_invalid_input():
    _, err = ct.convert_api_graph(None)
    assert "不能为空" in err
    _, err = ct.convert_api_graph({"nodes": [], "links": []})
    assert "UI 格式" in err
    _, err = ct.convert_api_graph({"1": {"inputs": {}}})
    assert "class_type" in err


def test_reset_builtin_overwrites_only_builtin(dirs):
    seed, user = dirs
    _write(seed / "base.json", _tpl("base", name="官方名"))
    _write(user / "base.json", _tpl("base", name="被改过"))
    cache_file = user / ".weights" / "base.json"
    cache_file.parent.mkdir()
    cache_file.write_text('{"stale": true}', encoding="utf-8")
    tpl, err = ct.reset_builtin_template("base")
    assert err is None
    assert tpl["name"] == "官方名"
    assert not cache_file.exists()
    _write(user / "mine.json", _tpl("mine"))
    _, err = ct.reset_builtin_template("mine")
    assert "只有内置模板" in err


def test_delete_rules(dirs):
    seed, user = dirs
    _write(seed / "base.json", _tpl("base"))
    _write(user / "mine.json", _tpl("mine"))
    cache_file = user / ".weights" / "mine.json"
    cache_file.parent.mkdir()
    cache_file.write_text('{"stale": true}', encoding="utf-8")
    ok, msg = ct.delete_template("base")
    assert ok is False and "不可删除" in msg
    assert cache_file.exists()
    ok, _ = ct.delete_template("mine")
    assert ok is True
    assert not (user / "mine.json").exists()
    assert not cache_file.exists()
    ok, msg = ct.delete_template("missing")
    assert ok is False


def test_import_clears_stale_weight_cache(dirs):
    _, user = dirs
    cache_file = user / ".weights" / "stale.json"
    cache_file.parent.mkdir(parents=True)
    cache_file.write_text('{"stale": true}', encoding="utf-8")

    tpl, err = ct.import_template(_tpl("stale"))
    assert err is None
    assert tpl["id"] == "stale"
    assert not cache_file.exists()


def test_weight_cache_cleanup_failure_does_not_block_delete(dirs, monkeypatch, capsys):
    _, user = dirs
    _write(user / "mine.json", _tpl("mine"))
    cache_file = user / ".weights" / "mine.json"
    cache_file.parent.mkdir()
    cache_file.write_text('{"stale": true}', encoding="utf-8")

    def fail_cleanup(cache_dir, template_id):
        raise OSError("permission denied")

    monkeypatch.setattr(ct.comfy_weights, "invalidate_weights", fail_cleanup)
    ok, _ = ct.delete_template("mine")
    assert ok is True
    assert not (user / "mine.json").exists()
    assert cache_file.exists()
    assert "清理权重缓存失败" in capsys.readouterr().out


def test_manual_copy_uses_filename_as_id_and_is_deletable(dirs):
    """资源管理器拷贝安装：文件名即模板 ID，内部 id 与文件名冲突时以文件名为准。"""
    seed, user = dirs
    _write(seed / "base.json", _tpl("base"))
    # 用户把内置模板拷成 my_template.json，内部 id 仍是 base
    _write(user / "my_template.json", _tpl("base", name="我的手改图生图", task="i2i"))

    out = {t["id"]: t for t in ct.list_templates()}
    assert out["my_template"]["source"] == "user"
    assert out["my_template"]["name"] == "我的手改图生图"
    assert out["my_template"]["file"] == "my_template.json"
    # 按 ID 取到的是用户模板本身，不会被同名内置文件抢走
    assert ct.get_template("my_template")["name"] == "我的手改图生图"
    # 用户模板可以删除
    ok, _ = ct.delete_template("my_template")
    assert ok is True
    assert not (user / "my_template.json").exists()
    # 内置模板仍然不可删除
    ok, msg = ct.delete_template("base")
    assert ok is False and "不可删除" in msg


def test_manual_copy_with_invalid_filename_is_normalized(dirs):
    """文件名含中文/空格时归一为合法 ID，仍按用户模板可删除。"""
    _, user = dirs
    _write(user / "我的模板 - 副本.json", _tpl("whatever", name="我的模板"))

    out = ct.list_templates()
    assert len(out) == 1
    rid = out[0]["id"]
    assert ct.valid_id(rid)
    assert out[0]["source"] == "user"
    # ID 必须稳定：多次扫描结果一致，否则列表里的 ID 与删除请求对不上
    assert [t["id"] for t in ct.list_templates()] == [rid]
    ok, _ = ct.delete_template(rid)
    assert ok is True
    assert ct.list_templates() == []


def test_resolve_template_fallback(dirs):
    seed, _ = dirs
    _write(seed / "minimax_h3_image_t2i.json", _tpl("minimax_h3_image_t2i"))
    _write(seed / "minimax_h3_image_edit.json", _tpl("minimax_h3_image_edit", "i2i"))
    assert ct.resolve_template("t2i", "missing")["id"] == "minimax_h3_image_t2i"
    assert ct.resolve_template("i2i")["id"] == "minimax_h3_image_edit"
    assert ct.resolve_template("t2v") is None


def test_builtin_t2i_template_keeps_effective_resolution():
    """内置文生图模板必须落在 MiniMax-H3-Image 的有效像素区间内且不做降采样。

    回归：默认 1936x1088（2.1MP）低于官方有效区间（约 4~20MP），生成结果的人脸
    眼睛会糊成一团；随后 ImageScale 再压到 1280x720 进一步丢细节。
    """
    path = ct.SEED_DIR / "minimax_h3_image_t2i.json"
    tpl = json.loads(path.read_text(encoding="utf-8"))
    d, limits = tpl["defaults"], tpl["limits"]

    assert d["WIDTH"] * d["HEIGHT"] >= 4_000_000
    assert limits["min_pixels"] >= 4_000_000
    # 生成尺寸即输出尺寸，不再降采样
    assert (d["OUT_WIDTH"], d["OUT_HEIGHT"]) == (d["WIDTH"], d["HEIGHT"])
    for side in ("WIDTH", "HEIGHT"):
        assert d[side] % limits["step"] == 0
    # 尺寸必须走占位符，保证调用方 size 参数可控
    graph = tpl["graph"]
    cond = next(n for n in graph.values()
                if n["class_type"] == "MiniMaxH3ImageConditioning")
    assert cond["inputs"]["width"] == "{{WIDTH}}"
    assert cond["inputs"]["height"] == "{{HEIGHT}}"
