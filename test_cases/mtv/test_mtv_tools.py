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
"""MTV 工具层测试：parse_lrc / prepare_mtv_segments 工具、必填音频校验、
MTV 模板 graph 结构（AddGuide 锚定 + 音轨直通）。

覆盖 MTV 方案 AC-4 ~ AC-8、AC-10。ffmpeg / ComfyUI 传输层一律用替身。
"""

import json
from pathlib import Path

import pytest

from sources.imggen import comfy_templates as ct
from sources.video import comfy_client

_TEMPLATE_DIR = (Path(__file__).resolve().parents[2]
                 / "sources" / "comfy_templates")
_MP4 = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 64
_LRC = """\
[ti:猜不透]
[ar:丁当]
[00:00.00]作词 : 黄婷
[00:27.47]猜不透
[00:31.57]你最近时好时坏的沉默
[00:38.64]我也不想去追问太多
"""


def _builtin(name):
    data = json.loads((_TEMPLATE_DIR / f"{name}.json").read_text(encoding="utf-8"))
    return ct._wrap(data, name, "builtin")


COMFY_CONFIG = {
    "provider": "comfyui", "model": "", "api_key": "",
    "timeout": 1800, "submit_timeout": 60,
    "comfy_base_url": "http://127.0.0.1:8188",
    "comfy_template_t2v": "minimax_h3_video_t2v",
    "comfy_template_fl2v": "minimax_h3_video_fl2v",
    "comfy_template_ref2v": "minimax_h3_video_ref2v",
}


@pytest.fixture()
def env(tmp_path, monkeypatch):
    from sources.agents import agent_context as ctx
    from sources.core import app_core, asset_paths
    from sources.video import tools, video_io

    assets = tmp_path / "assets"
    assets.mkdir()
    session_files = tmp_path / "SessionFiles"
    session_files.mkdir()
    ctx._set_assets_root(assets)
    ctx._set_session_id("s1")
    ctx._reset_file_ops_ctx()
    ctx._reset_metadata_ctx()
    ctx._set_reference_images(None)
    monkeypatch.setattr(asset_paths, "SESSION_FILES_DIR", session_files)
    monkeypatch.setattr(app_core, "get_video_config", lambda: dict(COMFY_CONFIG))

    templates = {
        "minimax_h3_video_t2v": _builtin("minimax_h3_video_t2v"),
        "minimax_h3_video_fl2v": _builtin("minimax_h3_video_fl2v"),
        "minimax_h3_video_ref2v": _builtin("minimax_h3_video_ref2v"),
        "minimax_h3_video_mtv_ref2v": _builtin("minimax_h3_video_mtv_ref2v"),
    }
    monkeypatch.setattr(ct, "get_template", lambda tid: templates.get(tid))

    calls = []

    def fake_generate(prompt, **kwargs):
        calls.append({"prompt": prompt, **kwargs})
        return {"video_url": "http://127.0.0.1:8188/view?a.mp4", "elapsed": 9,
                "frames": 124, "fps": 24, "seed": 42, "width": 864,
                "height": 480, "provider": "comfyui",
                "template": kwargs["template"]["id"], "audio_note": False,
                "notes": []}

    def fake_download(url, root, target, on_chunk=None):
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(_MP4)
        return target, len(_MP4), None

    monkeypatch.setattr(comfy_client, "generate_video", fake_generate)
    monkeypatch.setattr(video_io, "download_to_target", fake_download)
    monkeypatch.setattr(tools, "_resolve_image_files",
                        lambda refs, root, registry, temp_root:
                        ([f"/tmp/{i}.png" for i, _ in enumerate(refs)], None))
    monkeypatch.setattr(tools, "_resolve_comfy_audios",
                        lambda refs, temp_root: (["/tmp/a.wav"] * len(refs),
                                                 2.0 * len(refs), None))
    yield tools, ctx, calls, assets, session_files
    ctx._set_assets_root(None)
    ctx._set_session_id(None)
    ctx._reset_file_ops_ctx()
    ctx._reset_metadata_ctx()
    ctx._set_reference_images(None)


# ---------- parse_lrc 工具 ----------

def test_parse_lrc_tool_reads_and_reports(env, tmp_path):
    from sources.mtv import tools as mtv_tools
    _tools, _ctx, _calls, _assets, session_files = env
    lrc_file = session_files / "s1" / "song.md"
    lrc_file.parent.mkdir(parents=True)
    lrc_file.write_text(_LRC, encoding="utf-8-sig")
    out = mtv_tools.parse_lrc.invoke({"source": "song.md"})
    assert "猜不透" in out
    assert "共 3 行" in out  # 过滤掉作词行
    assert "作词" not in out.split("行级时间")[0]
    assert "```json" in out


def test_parse_lrc_tool_applies_offset(env, tmp_path):
    from sources.mtv import tools as mtv_tools
    _tools, _ctx, _c, _a, session_files = env
    lrc_file = session_files / "s1" / "song.md"
    lrc_file.parent.mkdir(parents=True)
    lrc_file.write_text(_LRC, encoding="utf-8-sig")
    out = mtv_tools.parse_lrc.invoke({"source": "song.md", "offset": 2.0})
    # 首句 27.47 + 2 = 29.47
    assert "29.47" in out


def test_parse_lrc_rejects_lrc_suffix(env, tmp_path):
    """接口层只接受 .md；.lrc 直接提示改后缀，避免维护多格式。"""
    from sources.mtv import tools as mtv_tools
    _tools, _ctx, _c, _a, session_files = env
    lrc_file = session_files / "s1" / "song.lrc"
    lrc_file.parent.mkdir(parents=True)
    lrc_file.write_text(_LRC, encoding="utf-8-sig")
    out = mtv_tools.parse_lrc.invoke({"source": "song.lrc"})
    assert "仅支持 .md" in out
    assert "改为 .md" in out


# ---------- prepare_mtv_segments 工具 ----------

def _install_ffmpeg(monkeypatch, tools, total_dur=50.0):
    from sources.mtv import tools as mtv_tools

    def fake_clip(src, out_path, start_second, duration, audio_codec=""):
        p = Path(out_path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"RIFF" + b"\x00" * 16)
        return p

    def fake_probe(path):
        return total_dur

    monkeypatch.setattr(mtv_tools.ffmpeg, "clip_media", fake_clip)
    monkeypatch.setattr(mtv_tools.ffmpeg, "probe_duration", fake_probe)


def test_prepare_segments_writes_json_and_slices(env, monkeypatch, tmp_path):
    tools, ctx, _c, assets, session_files = env
    from sources.mtv import tools as mtv_tools

    audio = assets / "music.mp3"
    audio.write_bytes(b"ID3")
    lrc_file = session_files / "s1" / "歌词.md"
    lrc_file.parent.mkdir(parents=True)
    lrc_file.write_text(_LRC, encoding="utf-8-sig")
    _install_ffmpeg(monkeypatch, tools, total_dur=50.0)

    out = mtv_tools.prepare_mtv_segments.invoke(
        {"source": "music.mp3", "lrc": "歌词.md"})
    assert "已按 LRC 分段" in out
    assert "会话临时目录" in out
    assert "未使用人声分离，口型效果可能打折" in out
    # 找到 segments.json
    seg_files = list(session_files.rglob("segments.json"))
    assert seg_files
    payload = json.loads(seg_files[0].read_text(encoding="utf-8"))
    assert payload["source"] == "music.mp3"
    assert payload["vocal_source"] == ""
    segs = payload["segments"]
    assert segs
    # 所有段都有同号 wav 切片；模板留给设置页/用户选择，清单不硬编码 ID
    for s in segs:
        assert s["vocal_path"].endswith(f"{s['segment_id']}.wav")
        if not s["is_instrumental"]:
            assert s["original_path"] == ""
    # 段号升序连续
    ids = [s["segment_id"] for s in segs]
    assert ids == [f"seg_{i:03d}" for i in range(1, len(ids) + 1)]
    # 无缝覆盖 [0, total]
    assert abs(segs[0]["start"]) < 1e-6
    assert abs(segs[-1]["end"] - 50.0) < 1e-6
    for a, b in zip(segs, segs[1:]):
        assert abs(b["start"] - a["end"]) < 0.01


def test_prepare_segments_with_vocal_source_keeps_original(env, monkeypatch):
    _tools, _ctx, _c, assets, session_files = env
    from sources.mtv import tools as mtv_tools

    (assets / "music.mp3").write_bytes(b"ID3")
    (assets / "vocals.wav").write_bytes(b"RIFF")
    (assets / "歌词.md").write_text(_LRC, encoding="utf-8-sig")
    _install_ffmpeg(monkeypatch, _tools)
    out = mtv_tools.prepare_mtv_segments.invoke(
        {"source": "music.mp3", "lrc": "歌词.md", "vocal_source": "vocals.wav"})
    assert "音源：隔离人声" in out
    seg_file = next(session_files.rglob("segments.json"))
    payload = json.loads(seg_file.read_text(encoding="utf-8"))
    assert payload["source"] == "music.mp3"
    assert payload["vocal_source"] == "vocals.wav"
    singing = [s for s in payload["segments"] if not s["is_instrumental"]]
    assert singing
    for seg in singing:
        assert seg["original_path"].endswith(f"{seg['segment_id']}_original.wav")
    for seg in payload["segments"]:
        if seg["is_instrumental"]:
            assert seg["original_path"] == ""
            assert seg["vocal_path"].endswith(f"{seg['segment_id']}.wav")


def test_prepare_segments_asset_path_flags_file_ops(env, monkeypatch):
    tools, ctx, _c, assets, _sf = env
    from sources.mtv import tools as mtv_tools

    audio = assets / "music.mp3"
    audio.write_bytes(b"ID3")
    lrc_file = assets / "歌词.md"
    lrc_file.write_text(_LRC, encoding="utf-8-sig")
    _install_ffmpeg(monkeypatch, tools)

    out = mtv_tools.prepare_mtv_segments.invoke(
        {"source": "music.mp3", "lrc": "歌词.md", "path": "mtv/caiButou"})
    assert "已落盘" in out
    assert (assets / "mtv" / "caiButou" / "分段清单" / "segments.json").is_file()
    assert (assets / "mtv" / "caiButou" / "音频片段").is_dir()
    assert ctx._file_ops_list()  # 计入资产操作


def test_prepare_segments_dot_path_outputs_to_asset_root(env, monkeypatch):
    """path="." 表示资产根：清单在根目录，切片在 音频片段/。"""
    _tools, _ctx, _c, assets, _sf = env
    from sources.mtv import tools as mtv_tools

    (assets / "music.mp3").write_bytes(b"ID3")
    (assets / "歌词.md").write_text(_LRC, encoding="utf-8-sig")
    _install_ffmpeg(monkeypatch, _tools)

    out = mtv_tools.prepare_mtv_segments.invoke(
        {"source": "music.mp3", "lrc": "歌词.md", "path": "."})
    assert "已落盘" in out
    assert (assets / "分段清单" / "segments.json").is_file()
    assert (assets / "音频片段").is_dir()
    assert list((assets / "音频片段").glob("seg_*.wav"))
    assert not (assets / "音频片段" / "segments.json").exists()


def test_prepare_segments_rejects_over_max(env, monkeypatch):
    tools, _ctx, _c, assets, _sf = env
    from sources.mtv import tools as mtv_tools

    audio = assets / "music.mp3"
    audio.write_bytes(b"ID3")
    lrc_file = assets / "歌词.md"
    lrc_file.write_text(_LRC, encoding="utf-8-sig")
    _install_ffmpeg(monkeypatch, tools)
    out = mtv_tools.prepare_mtv_segments.invoke(
        {"source": "music.mp3", "lrc": "歌词.md", "max_seconds": 20})
    assert "不能超过 15 秒" in out


def test_prepare_segments_empty_lyrics_rejected(env, monkeypatch):
    tools, _ctx, _c, assets, _sf = env
    from sources.mtv import tools as mtv_tools

    audio = assets / "music.mp3"
    audio.write_bytes(b"ID3")
    bad_lrc = assets / "empty.md"
    bad_lrc.write_text("[ti:x]\n[ar:y]\n[00:00.00]作词 : a\n", encoding="utf-8")
    _install_ffmpeg(monkeypatch, tools)
    out = mtv_tools.prepare_mtv_segments.invoke(
        {"source": "music.mp3", "lrc": "empty.md"})
    assert "没有解析到任何演唱行" in out


# ---------- 必填音频校验 ----------

def test_mtv_template_from_settings_routes_correctly(env, monkeypatch):
    """设置页选中 MTV 模板时，工具用该模板出片并透传音频、给出音轨直通提示。"""
    from sources.core import app_core

    tools, _ctx, calls, _a, _sf = env
    cfg = dict(COMFY_CONFIG)
    cfg["comfy_template_ref2v"] = "minimax_h3_video_mtv_ref2v"
    monkeypatch.setattr(app_core, "get_video_config", lambda: cfg)
    out = tools.generate_video_references.invoke({
        "prompt": "角色对口型唱歌", "references": ["a.png"],
        "audio_url": "a.wav", "duration": 5})
    assert "已生成视频" in out
    assert calls[0]["template"]["id"] == "minimax_h3_video_mtv_ref2v"
    assert calls[0]["audios"] == ["/tmp/a.wav"]
    # MTV 模板 → 音轨直通提示
    assert "音轨直通" in out


def test_default_ref2v_without_audio_still_works(env):
    """非 MTV 模板（无 required）不传音频不应被拦截。"""
    tools, _ctx, calls, _a, _sf = env
    out = tools.generate_video_references.invoke({
        "prompt": "间奏 B-roll", "references": ["a.png"], "duration": 5})
    assert "已生成视频" in out
    assert calls[0]["template"]["id"] == "minimax_h3_video_ref2v"
    assert calls[0]["audios"] == []


def test_default_mtv_ref2v_without_audio_no_errors(env, monkeypatch):
    """默认模板是 MTV 时，不传音频也应正常提交（MTV 模板已允许无音频）。"""
    from sources.core import app_core

    tools, _ctx, calls, _a, _sf = env
    cfg = dict(COMFY_CONFIG)
    cfg["comfy_template_ref2v"] = "minimax_h3_video_mtv_ref2v"
    monkeypatch.setattr(app_core, "get_video_config", lambda: cfg)
    out = tools.generate_video_references.invoke({
        "prompt": "间奏 B-roll", "references": ["a.png"], "duration": 9})
    assert "必须" not in out
    assert len(calls) == 1
    assert calls[0]["audios"] == []


def test_generate_references_silent_passes_flag(env, monkeypatch):
    """用户要求静音时：silent=true 透传到客户端，且不传音频。"""
    from sources.core import app_core

    tools, _ctx, calls, _a, _sf = env
    cfg = dict(COMFY_CONFIG)
    cfg["comfy_template_ref2v"] = "minimax_h3_video_mtv_ref2v"
    monkeypatch.setattr(app_core, "get_video_config", lambda: cfg)
    out = tools.generate_video_references.invoke({
        "prompt": "纯视觉空镜", "references": ["a.png"], "duration": 5,
        "silent": True})
    assert "已生成视频" in out
    assert "静音" in out
    assert calls[0]["silent"] is True
    assert calls[0]["audios"] == []


def test_generate_references_silent_with_audio_rejected(env):
    """silent=true 不能同时传参考音频，工具层直接拦截且不调用客户端。"""
    tools, _ctx, calls, _a, _sf = env
    out = tools.generate_video_references.invoke({
        "prompt": "x", "references": ["a.png"], "audio_url": "a.wav",
        "duration": 5, "silent": True})
    assert "静音模式" in out
    assert not calls


# ---------- MTV 模板 graph 结构（AddGuide + 音轨直通） ----------

class _DummyReporter:
    def __init__(self, on_update):
        self.on_update = on_update

    def emit(self, **fields):
        self.on_update(fields)

    def run(self, *args, **kwargs):
        return None


@pytest.fixture()
def patch_transport(monkeypatch):
    state = {"graph": None}
    monkeypatch.setattr(comfy_client._ci, "_upload_image",
                        lambda base, path: "up.png")
    monkeypatch.setattr(comfy_client, "_upload_audio",
                        lambda base, path: "a.wav")
    monkeypatch.setattr(comfy_client._ci, "_connect_ws", lambda base, cid: None)
    monkeypatch.setattr(comfy_client._ci, "_ProgressReporter", _DummyReporter)
    monkeypatch.setattr(comfy_client._ci, "_submit",
                        lambda base, graph, cid: (state.__setitem__("graph", graph), "pid-1")[1])
    monkeypatch.setattr(comfy_client._ci, "_poll",
                        lambda base, pid, deadline, on_tick=None, cancel_token=None, **kw:
                        {"outputs": {"92": {"images": [
                            {"filename": "out.mp4", "subfolder": "video",
                             "type": "output"}]}}})
    return state


def test_mtv_template_graph_has_addguide_and_passthrough(patch_transport):
    tpl = _builtin("minimax_h3_video_mtv_ref2v")
    # MTV 模板保留 lock 语义标记（音轨直通能力），但不再强制 required
    assert tpl["audio"].get("lock") is True
    assert tpl["audio"].get("max") == 1

    comfy_client.generate_video(
        "唱歌", base_url="http://127.0.0.1:8188", template=tpl,
        references=["C:/tmp/a.png"], audios=["C:/tmp/a.wav"], duration=5,
        resolution="480P", ratio="16:9", sid="s1")
    graph = patch_transport["graph"]
    # AddGuide 节点存在，且接到 126 BasicGuider
    assert "201" in graph
    assert graph["201"]["class_type"] == "MiniMaxH3AddGuide"
    assert graph["201"]["inputs"]["audio"] == ["200", 0]
    assert graph["201"]["inputs"]["frame_idx"] == 0
    assert graph["126"]["inputs"]["conditioning"] == ["201", 0]
    # CreateVideo 音轨直通输入音频（不再走 VAEDecodeAudio）
    assert graph["130"]["inputs"]["audio"] == ["200", 0]


def test_mtv_template_without_audio_disconnects_loadaudio(patch_transport):
    """MTV 模板不传音频时：条件引导链断连 + CreateVideo.audio 保留模型生音轨。"""
    tpl = _builtin("minimax_h3_video_mtv_ref2v")
    comfy_client.generate_video(
        "唱歌", base_url="http://127.0.0.1:8188", template=tpl,
        references=["C:/tmp/a.png"], duration=5,
        resolution="480P", ratio="16:9", sid="s1")
    graph = patch_transport["graph"]
    # AddGuide (201) 因 image / audio 双锚定都空，已被整体旁路删除
    assert "201" not in graph
    # BasicGuider (126) 的 conditioning 应直接接 ReferenceToVideo (136)
    assert graph["126"]["inputs"]["conditioning"] == ["136", 0]
    # CreateVideo.audio **保留**接 VAEDecodeAudio(121)，让模型原生生成环境音
    assert "audio" in graph["130"]["inputs"]
    assert graph["130"]["inputs"]["audio"] == ["121", 0]
    # VAEDecodeAudio(121) 必须存在且接采样器输出
    assert "121" in graph
    assert graph["121"]["class_type"] == "VAEDecodeAudio"
    assert graph["121"]["inputs"]["samples"] == ["125", 0]
    # MiniMaxH3ReferenceToVideo 的 ref_audios.ref_audio_0 槽位应被移除
    assert not any(str(k).startswith("ref_audios.ref_audio_")
                   for k in graph["136"]["inputs"])
    # LoadAudio (200) 应被 _prune_graph 剪掉（条件引导链已全断）
    assert "200" not in graph
    # 无未替换占位符
    assert "{{" not in json.dumps(graph, ensure_ascii=False)


def test_mtv_template_client_allows_missing_audio(patch_transport):
    """comfy_client 层：MTV 模板不再强制要求音频，不传也能正常生成。"""
    tpl = _builtin("minimax_h3_video_mtv_ref2v")
    # 不传音频，graph 中 LoadAudio 相关连线应被断开，不抛错
    comfy_client.generate_video(
        "唱歌", base_url="http://127.0.0.1:8188", template=tpl,
        references=["C:/tmp/a.png"], duration=5,
        resolution="480P", ratio="16:9", sid="s1")
    graph = patch_transport["graph"]
    assert "200" not in graph  # LoadAudio 已被剪枝


def test_mtv_template_silent_removes_audio_track(patch_transport):
    """MTV 模板 silent=true：CreateVideo 无音频输入，成片完全无音轨。"""
    tpl = _builtin("minimax_h3_video_mtv_ref2v")
    result = comfy_client.generate_video(
        "纯视觉空镜", base_url="http://127.0.0.1:8188", template=tpl,
        references=["C:/tmp/a.png"], duration=5, silent=True, sid="s1")
    graph = patch_transport["graph"]
    # CreateVideo 不再接任何音频（既无 LoadAudio 直通，也无 VAEDecodeAudio）
    assert "audio" not in graph["130"]["inputs"]
    # 模型生音频链与用户音频链都被剪掉
    assert "121" not in graph
    assert "200" not in graph
    # AddGuide 无 image / audio 锚定被旁路
    assert "201" not in graph
    assert graph["126"]["inputs"]["conditioning"] == ["136", 0]
    assert result["silent"] is True
    assert "{{" not in json.dumps(graph, ensure_ascii=False)
