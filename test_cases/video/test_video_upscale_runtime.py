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
"""ComfyUI 视频超分运行时测试（sources/video/upscale.py）。

覆盖 AC-15、AC-16、AC-21~AC-24：
- 上传源视频并注入全部占位符，磁盘模板不被修改；
- 时间分块开关跟随模板 defaults；
- 进度阶段、取消/超时文案、取消注册表清理；
- 传输层异常转 UpscaleError，缺少产物时报错。
"""

import copy
import json
from pathlib import Path

import pytest

from sources.imggen import comfy_templates as ct
from sources.media import cancel as media_cancel
from sources.video import upscale

_TEMPLATE_DIR = (Path(__file__).resolve().parents[2]
                 / "sources" / "comfy_templates")
_OUTPUT = {"outputs": {"76": {"videos": [
    {"filename": "o.mp4", "subfolder": "video", "type": "output"}]}}}


def _builtin(name):
    data = json.loads((_TEMPLATE_DIR / f"{name}.json").read_text(encoding="utf-8"))
    return ct._wrap(data, name, "builtin")


class _DummyReporter:
    def __init__(self, on_update):
        self.on_update = on_update

    def emit(self, **fields):
        self.on_update(fields)

    def run(self, *args, **kwargs):
        return None


@pytest.fixture()
def patch_transport(monkeypatch):
    state = {"uploads": [], "graph": None, "poll": None}

    def fake_upload(base, path, timeout=60):
        state["uploads"].append(str(path))
        return "up.mp4"

    def fake_submit(base, graph, client_id):
        state["graph"] = graph
        return "pid-1"

    def fake_poll(base, prompt_id, deadline, on_tick=None, cancel_token=None,
                  **kwargs):
        state["poll"] = kwargs
        return _OUTPUT

    monkeypatch.setattr(upscale, "_upload_video", fake_upload)
    monkeypatch.setattr(upscale._ci, "_connect_ws", lambda base, cid: None)
    monkeypatch.setattr(upscale._ci, "_ProgressReporter", _DummyReporter)
    monkeypatch.setattr(upscale._ci, "_submit", fake_submit)
    monkeypatch.setattr(upscale._ci, "_poll", fake_poll)
    yield state


def _run(tpl, **overrides):
    kwargs = dict(base_url="http://127.0.0.1:8188", template=tpl, target="720P",
                  width=854, height=480, sid="s1")
    kwargs.update(overrides)
    return upscale.upscale_video("C:/tmp/src.mp4", **kwargs)


def test_runtime_substitutes_all_placeholders(patch_transport):
    tpl = _builtin("seedvr2_video_upscale")
    before = json.dumps(tpl["graph"], ensure_ascii=False, sort_keys=True)
    result = _run(tpl)
    graph = patch_transport["graph"]

    assert patch_transport["uploads"] == ["C:/tmp/src.mp4"]
    assert graph["73"]["inputs"]["file"] == "up.mp4"
    assert graph["66:57"]["inputs"]["resize_type.multiplier"] == pytest.approx(
        1.4988, abs=1e-4)
    assert isinstance(graph["66:54"]["inputs"]["seed"], int)
    assert graph["66:105"]["inputs"]["value"] is True
    assert graph["66:99"]["inputs"]["chunking_mode"] == "manual"
    assert graph["66:99"]["inputs"]["chunking_mode.frames_per_chunk"] == 109
    assert graph["66:99"]["inputs"]["temporal_overlap"] == 1
    assert graph["76"]["inputs"]["filename_prefix"].startswith("video/upscaled_")
    assert "{{" not in json.dumps(graph, ensure_ascii=False)

    # 磁盘模板不被修改
    assert json.dumps(tpl["graph"], ensure_ascii=False, sort_keys=True) == before

    assert result["video_url"].startswith("http://127.0.0.1:8188/view?")
    assert (result["width"], result["height"]) == (1280, 720)
    assert result["factor"] == pytest.approx(1.4988, abs=1e-4)
    assert result["target"] == "720P"
    assert result["template"] == "seedvr2_video_upscale"
    assert result["provider"] == "comfyui"
    assert isinstance(result["elapsed"], int)


def test_runtime_temporal_chunk_follows_template(patch_transport):
    """AC-16：模板 defaults.TEMPORAL_CHUNK=false 时提交图走非分块分支。"""
    tpl = copy.deepcopy(_builtin("seedvr2_video_upscale"))
    tpl["defaults"]["TEMPORAL_CHUNK"] = False
    _run(tpl)
    assert patch_transport["graph"]["66:105"]["inputs"]["value"] is False


def test_runtime_temporal_plan_per_target(patch_transport):
    """AC-16：720P 用 109 帧块、1080P 用更短的 73 帧块（16G 显存实测定档）。

    1080P 109/101/93 帧必 OOM、85 帧一次成功一次 OOM（临界不可靠），故取 73 帧留余量；
    块间只留 1 个 latent 帧淡化：overlap 单位是 latent 帧（约 4 个像素帧），取 2 会让块内
    大比例帧参与跨块混合，运动画面出现重影。
    """
    patch_transport["graph"] = None
    _run(_builtin("seedvr2_video_upscale"), target="720P")
    assert patch_transport["graph"]["66:99"][
        "inputs"]["chunking_mode.frames_per_chunk"] == 109
    assert patch_transport["graph"]["66:99"]["inputs"]["temporal_overlap"] == 1

    _run(_builtin("seedvr2_video_upscale"), target="1080P")
    chunk = patch_transport["graph"]["66:99"]["inputs"]
    assert chunk["chunking_mode.frames_per_chunk"] == 73
    assert chunk["temporal_overlap"] == 1


def test_runtime_temporal_plan_follows_template_defaults(patch_transport):
    """AC-16：模板 defaults 显式给出分块参数时优先使用，非法块长回退 4n+1 默认值。"""
    tpl = copy.deepcopy(_builtin("seedvr2_video_upscale"))
    tpl["defaults"].update({"FRAMES_PER_CHUNK": 9, "TEMPORAL_OVERLAP": 1})
    _run(tpl)
    chunk = patch_transport["graph"]["66:99"]["inputs"]
    assert chunk["chunking_mode.frames_per_chunk"] == 9
    assert chunk["temporal_overlap"] == 1

    bad = copy.deepcopy(_builtin("seedvr2_video_upscale"))
    bad["defaults"].update({"FRAMES_PER_CHUNK": 10, "TEMPORAL_OVERLAP": -3})
    _run(bad)
    chunk = patch_transport["graph"]["66:99"]["inputs"]
    assert chunk["chunking_mode.frames_per_chunk"] == 109
    assert chunk["temporal_overlap"] == 0


def test_runtime_progress_and_specific_messages(patch_transport):
    """AC-21~AC-23：阶段与取消/超时文案都是超分语境，且结束后注销取消登记。"""
    stages = []
    _run(_builtin("seedvr2_video_upscale"),
         on_progress=lambda stage=None, percent=None, **_: stages.append(stage))
    assert "queued" in stages and "done" in stages
    poll = patch_transport["poll"]
    assert "视频超分" in poll["cancel_message"]
    assert "视频超分" in poll["timeout_message"]
    assert media_cancel.active("s1", "video") == []


def test_runtime_submit_error_wrapped(patch_transport, monkeypatch):
    def fake_submit(base, graph, client_id):
        raise upscale._ci.ComfyError("无法连接 ComfyUI")

    monkeypatch.setattr(upscale._ci, "_submit", fake_submit)
    with pytest.raises(upscale.UpscaleError) as err:
        _run(_builtin("seedvr2_video_upscale"))
    assert "无法连接 ComfyUI" in str(err.value)
    assert media_cancel.active("s1", "video") == []


def test_runtime_missing_output(patch_transport, monkeypatch):
    monkeypatch.setattr(upscale._ci, "_poll", lambda *a, **k: {"outputs": {}})
    with pytest.raises(upscale._video_comfy.VideoComfyError):
        _run(_builtin("seedvr2_video_upscale"))


def test_runtime_upload_error_propagates(patch_transport, monkeypatch):
    def fake_upload(base, path, timeout=60):
        raise upscale.UpscaleError("源视频读取失败")

    monkeypatch.setattr(upscale, "_upload_video", fake_upload)
    with pytest.raises(upscale.UpscaleError) as err:
        _run(_builtin("seedvr2_video_upscale"))
    assert "源视频读取失败" in str(err.value)
