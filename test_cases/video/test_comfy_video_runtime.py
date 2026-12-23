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
"""ComfyUI 视频运行时测试：上传、graph 注入/裁剪、参考音频、结果解析。

用替身替换 ComfyUI 传输层，覆盖 AC-3~AC-6、AC-11、AC-14~AC-18、AC-28~AC-31
中不依赖真实服务器的行为。
"""

import json
import threading
from pathlib import Path

import pytest

from sources.imggen import comfy_templates as ct
from sources.video import comfy_client

_TEMPLATE_DIR = (Path(__file__).resolve().parents[2]
                 / "sources" / "comfy_templates")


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
    state = {"uploads": [], "graph": None, "audio_uploads": []}

    monkeypatch.setattr(comfy_client._ci, "_upload_image",
                        lambda base, path: state["uploads"].append(str(path)) or f"up_{len(state['uploads'])}.png")
    monkeypatch.setattr(comfy_client, "_upload_audio",
                        lambda base, path: state["audio_uploads"].append(str(path)) or f"a_{len(state['audio_uploads'])}.wav")
    monkeypatch.setattr(comfy_client._ci, "_connect_ws", lambda base, cid: None)
    monkeypatch.setattr(comfy_client._ci, "_ProgressReporter", _DummyReporter)

    def fake_submit(base, graph, client_id):
        state["graph"] = graph
        return "pid-1"

    def fake_poll(base, prompt_id, deadline, on_tick=None, cancel_token=None, **kwargs):
        return {"outputs": {"92": {"images": [
            {"filename": "out.mp4", "subfolder": "video", "type": "output"}]}}}

    monkeypatch.setattr(comfy_client._ci, "_submit", fake_submit)
    monkeypatch.setattr(comfy_client._ci, "_poll", fake_poll)
    return state


def test_t2v_submits_substituted_graph(patch_transport, tmp_path):
    tpl = _builtin("minimax_h3_video_t2v")
    result = comfy_client.generate_video(
        "一只猫在跑", base_url="http://127.0.0.1:8188", template=tpl,
        duration=5, resolution="1080P", ratio="9:16", seed=7, sid="s1")
    graph = patch_transport["graph"]
    cond = graph["105:104"]["inputs"]
    assert cond["prompt"] == "一只猫在跑"
    assert cond["length"] == 124
    assert graph["105:15"]["inputs"]["noise_seed"] == 7
    assert graph["115"]["inputs"]["aspect_ratio"] == "9:16 (Portrait Widescreen)"
    assert graph["115"]["inputs"]["megapixels"] == 2.07
    assert "{{" not in json.dumps(graph, ensure_ascii=False)
    assert result["video_url"].startswith("http://127.0.0.1:8188/view?")
    assert result["frames"] == 124 and result["seed"] == 7


def test_fl2v_last_only_removes_first_branch(patch_transport, tmp_path):
    tpl = _builtin("minimax_h3_video_fl2v")
    comfy_client.generate_video(
        "x", base_url="http://127.0.0.1:8188", template=tpl,
        last_frame="C:/tmp/last.png", duration=5, sid="s1")
    graph = patch_transport["graph"]
    cond = graph["105:104"]["inputs"]
    assert "first_frame" not in cond
    assert cond["last_frame"][0] == "200"
    assert "114" not in graph
    assert graph["200"]["inputs"]["image"] == "up_1.png"


def test_ref2v_uploads_audio_and_tags_prompt(patch_transport):
    tpl = _builtin("minimax_h3_video_ref2v")
    result = comfy_client.generate_video(
        "角色跳舞", base_url="http://127.0.0.1:8188", template=tpl,
        references=["C:/tmp/a.png"], audios=["C:/tmp/a.wav"],
        duration=5, sid="s1")
    graph = patch_transport["graph"]
    assert patch_transport["uploads"] == ["C:/tmp/a.png"]
    assert patch_transport["audio_uploads"] == ["C:/tmp/a.wav"]
    assert graph["138"]["inputs"]["value"].startswith("<Picture 1> <Audio 1>")
    assert graph["200"]["inputs"]["audio"] == "a_1.wav"
    assert graph["127"]["inputs"]["unet_name"].startswith("minimax_h3_ref2va")
    assert result["audio_note"] is True


def test_ref2v_without_audio_removes_audio_slot(patch_transport):
    tpl = _builtin("minimax_h3_video_ref2v")
    comfy_client.generate_video(
        "角色跳舞", base_url="http://127.0.0.1:8188", template=tpl,
        references=["C:/tmp/a.png"], duration=5, sid="s1")
    graph = patch_transport["graph"]
    keys = [k for k in graph["136"]["inputs"] if k.startswith("ref_audios.")]
    assert keys == []
    assert "200" not in graph


def test_t2v_silent_strips_audio_track(patch_transport):
    """silent=true：t2v 的 CreateVideo 不再接任何音频，成片完全无音轨。"""
    tpl = _builtin("minimax_h3_video_t2v")
    result = comfy_client.generate_video(
        "无声空镜", base_url="http://127.0.0.1:8188", template=tpl,
        duration=5, silent=True, sid="s1")
    graph = patch_transport["graph"]
    assert "audio" not in graph["105:91"]["inputs"]
    assert result["silent"] is True


def test_fl2v_silent_strips_audio_track(patch_transport):
    """silent=true：fl2v 同样移除 CreateVideo 音频输入。"""
    tpl = _builtin("minimax_h3_video_fl2v")
    comfy_client.generate_video(
        "无声首帧", base_url="http://127.0.0.1:8188", template=tpl,
        first_frame="C:/tmp/a.png", duration=5, silent=True, sid="s1")
    graph = patch_transport["graph"]
    assert "audio" not in graph["105:91"]["inputs"]


def test_silent_works_for_user_converted_template(patch_transport):
    """用户上传/转换的模板：合成节点换成 VideoCombine 系并带自定义音轨输入，静音同样生效。"""
    user_tpl = json.loads(json.dumps(_builtin("minimax_h3_video_t2v")))
    user_tpl["id"] = "user_custom_t2v"
    node = user_tpl["graph"]["105:91"]
    node["class_type"] = "MyVideoCombineExtended"
    node["inputs"]["audio_input"] = node["inputs"].pop("audio")
    comfy_client.generate_video(
        "x", base_url="http://127.0.0.1:8188", template=user_tpl,
        duration=5, silent=True, sid="s1")
    graph = patch_transport["graph"]
    assert "audio_input" not in graph["105:91"]["inputs"]


def test_ref2v_silent_strips_audio_track(patch_transport):
    """silent=true：ref2v 的 CreateVideo 不接模型生成音频，成片完全无音轨。"""
    tpl = _builtin("minimax_h3_video_ref2v")
    comfy_client.generate_video(
        "无声参考图", base_url="http://127.0.0.1:8188", template=tpl,
        references=["C:/tmp/a.png"], duration=5, silent=True, sid="s1")
    graph = patch_transport["graph"]
    assert "audio" not in graph["130"]["inputs"]


def test_silent_with_audio_raises(patch_transport):
    """silent=true 与参考音频互斥，同时传入直接报错不提交。"""
    tpl = _builtin("minimax_h3_video_ref2v")
    with pytest.raises(comfy_client.VideoComfyError):
        comfy_client.generate_video(
            "x", base_url="http://x", template=tpl,
            references=["C:/tmp/a.png"], audios=["C:/tmp/a.wav"],
            duration=5, silent=True)


def test_strip_audio_track_covers_other_video_combine_nodes():
    """静音裁剪覆盖 CreateVideo 之外的用户模板合成/保存节点。"""
    graph = {
        "1": {"class_type": "CreateVideo",
              "inputs": {"images": ["2", 0], "audio": ["9", 0]}},
        "2": {"class_type": "VHS_VideoCombine",
              "inputs": {"images": ["1", 0], "audio": ["9", 0]}},
        "3": {"class_type": "SaveWEBM",
              "inputs": {"images": ["1", 0], "audio": ["9", 0]}},
        "4": {"class_type": "MyVideoCombineExtended",
              "inputs": {"images": ["1", 0], "audio_input": ["9", 0]}},
        "5": {"class_type": "SaveMyVideo",
              "inputs": {"video": ["1", 0], "audio": ["9", 0]}},
        "6": {"class_type": "SaveAudio",
              "inputs": {"audio": ["9", 0]}},
        "9": {"class_type": "LoadAudio", "inputs": {"audio": "a.wav"}},
    }
    comfy_client._strip_audio_track(graph)
    for nid in ("1", "2", "3", "5"):
        assert "audio" not in graph[nid]["inputs"], nid
    assert "audio_input" not in graph["4"]["inputs"]
    # 纯音频保存节点不受影响
    assert graph["6"]["inputs"]["audio"] == ["9", 0]
    assert graph["9"]["inputs"]["audio"] == "a.wav"


def test_requires_reference_images_and_rejects_too_many(patch_transport):
    tpl = _builtin("minimax_h3_video_ref2v")
    with pytest.raises(comfy_client.VideoComfyError):
        comfy_client.generate_video("x", base_url="http://x", template=tpl,
                                    references=[], duration=5)
    with pytest.raises(comfy_client.VideoComfyError):
        comfy_client.generate_video("x", base_url="http://x", template=tpl,
                                    references=[f"{i}.png" for i in range(10)],
                                    duration=5)


def test_missing_output_raises(patch_transport, monkeypatch):
    tpl = _builtin("minimax_h3_video_t2v")
    monkeypatch.setattr(comfy_client._ci, "_poll",
                        lambda *a, **k: {"outputs": {}})
    with pytest.raises(comfy_client.VideoComfyError):
        comfy_client.generate_video("x", base_url="http://x", template=tpl,
                                    duration=5)


def test_poll_uses_video_specific_timeout_and_cancel_messages(monkeypatch):
    """视频轮询的取消 / 超时文案必须提示「视频」，不能复用生图措辞。"""
    monkeypatch.setattr(comfy_client._ci, "_terminate_prompt", lambda *a, **k: None)
    with pytest.raises(comfy_client._ci.ComfyError) as err:
        comfy_client._ci._poll(
            "http://x", "p", deadline=0,
            timeout_message="视频生成超时（测试）")
    assert "视频生成超时" in str(err.value)

    token = threading.Event()
    token.set()
    with pytest.raises(comfy_client._ci.ComfyError) as err:
        comfy_client._ci._poll(
            "http://x", "p", deadline=0, cancel_token=token,
            cancel_message="视频生成已取消（测试）")
    assert "视频生成已取消" in str(err.value)
