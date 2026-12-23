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
"""视频提供方路由与 ComfyUI 工具分支测试。

覆盖 AC-1、AC-2、AC-4~AC-7、AC-12~AC-19、AC-32、AC-33 中工具层可见的行为：
provider 分派、首尾帧三种组合、参考图/音频上限、编辑/延长固定 DashScope。
"""

import json
from pathlib import Path

import pytest

from sources.imggen import comfy_templates as ct

_TEMPLATE_DIR = (Path(__file__).resolve().parents[2]
                 / "sources" / "comfy_templates")
_MP4 = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 64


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
    from sources.video import comfy_client, tools, video_io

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
    }
    monkeypatch.setattr(ct, "get_template", lambda tid: templates.get(tid))

    calls = []

    def fake_generate(prompt, **kwargs):
        calls.append({"prompt": prompt, **kwargs})
        return {"video_url": "http://127.0.0.1:8188/view?a.mp4", "elapsed": 9,
                "frames": 175, "fps": 24, "seed": 42, "width": 1280,
                "height": 720, "provider": "comfyui",
                "template": kwargs["template"]["id"], "audio_note": False,
                "notes": []}

    def fake_download(url, root, target, on_chunk=None):
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(_MP4)
        return target, len(_MP4), None

    monkeypatch.setattr(comfy_client, "generate_video", fake_generate)
    monkeypatch.setattr(video_io, "download_to_target", fake_download)
    monkeypatch.setattr(tools, "_resolve_image_files",
                        lambda refs, root, registry, temp_root: ([f"/tmp/{i}.png"
                                                                  for i, _ in enumerate(refs)], None))
    monkeypatch.setattr(tools, "_resolve_comfy_audios",
                        lambda refs, temp_root: (["/tmp/a.wav"] * len(refs),
                                                 2.0 * len(refs), None))
    yield tools, ctx, calls
    ctx._set_assets_root(None)
    ctx._set_session_id(None)
    ctx._reset_file_ops_ctx()
    ctx._reset_metadata_ctx()
    ctx._set_reference_images(None)


def test_frames_last_only_routes_to_comfy(env):
    tools, _ctx, calls = env
    out = tools.generate_video_frames.invoke(
        {"prompt": "镜头推进", "last_frame": "尾帧.png", "duration": 5})
    assert "已生成视频" in out
    assert calls[0]["first_frame"] is None
    assert calls[0]["last_frame"] == "/tmp/0.png"
    assert calls[0]["duration"] == 5


def test_frames_both_and_first_only(env):
    tools, _ctx, calls = env
    tools.generate_video_frames.invoke(
        {"prompt": "x", "first_frame": "a.png", "last_frame": "b.png"})
    assert calls[0]["first_frame"] == "/tmp/0.png"
    assert calls[0]["last_frame"] == "/tmp/1.png"
    tools.generate_video_frames.invoke({"prompt": "x", "first_frame": "a.png"})
    assert calls[1]["last_frame"] is None


def test_frames_require_at_least_one(env):
    tools, _ctx, calls = env
    out = tools.generate_video_frames.invoke({"prompt": "x"})
    assert "至少提供" in out
    assert not calls


def test_t2v_rejects_audio(env):
    tools, _ctx, calls = env
    out = tools.generate_video.invoke({"prompt": "x", "audio_url": "https://a.com/a.wav"})
    assert "不支持参考音频" in out
    assert not calls


def test_reference_image_limit(env):
    tools, _ctx, calls = env
    out = tools.generate_video_references.invoke(
        {"prompt": "x", "references": [f"{i}.png" for i in range(10)]})
    assert "最多支持 9 张" in out
    assert not calls


def test_reference_audio_limit(env):
    tools, _ctx, calls = env
    out = tools.generate_video_references.invoke(
        {"prompt": "x", "references": ["a.png"],
         "audio_urls": ["a", "b", "c", "d"]})
    assert "最多支持 3 段" in out
    assert not calls


def test_audio_urls_description_follows_template_limit():
    """audio_urls 上限以模板声明为准，内置 H3 模板为 1 段，多段只作条件引导。

    描述不能写死「最多 3 段」：内置模板声明 1 段，写死会诱导模型凑多段后被拒。
    """
    from sources.video import tools

    doc = tools.generate_video_references.description
    assert "最多 3 段" not in doc
    assert "以当前模板声明为准" in doc
    assert "内置 MiniMax H3 系列模板为 1 段" in doc
    assert "不会顺序拼进成片音轨" in doc


def test_guide_image_degrades_to_reference_when_unsupported(env):
    """非 MTV 模板不支持 AddGuide：衔接帧退化为参考图，不再单独传 first_guide_image。"""
    tools, _ctx, calls = env
    out = tools.generate_video_references.invoke({
        "prompt": "接续上一段", "references": ["a.png"],
        "first_guide_image": "tail.png"})
    assert "已生成视频" in out, out
    assert calls, out
    assert len(calls[0]["references"]) == 2, calls[0]   # a.png + 退化的衔接帧
    assert calls[0]["first_guide_image"] is None
    assert "衔接帧作为参考图" in out


def test_guide_image_counts_toward_reference_limit(env):
    """非 MTV 模板：衔接帧退化计入参考图上限（上限 9，9 图 + 衔接帧超限）。"""
    tools, _ctx, calls = env
    out = tools.generate_video_references.invoke({
        "prompt": "x",
        "references": [f"{i}.png" for i in range(9)],
        "first_guide_image": "tail.png"})
    assert out.startswith("错误") and "最多支持 9 张" in out
    assert "含衔接帧" in out
    assert not calls


def test_reference_metadata_contains_comfy_fields(env):
    tools, ctx, calls = env
    out = tools.generate_video_references.invoke(
        {"prompt": "x", "references": ["a.png"], "duration": 7,
         "resolution": "720P", "ratio": "16:9"})
    assert "已生成视频" in out
    meta = ctx._metadata_list()[0]
    item = meta["videos"][0]
    assert item["provider"] == "comfyui"
    assert item["template"] == "minimax_h3_video_ref2v"
    assert item["frames"] == 175
    assert item["seed"] == 42
    assert item["model"] == "ComfyUI"


def test_audio_longer_than_duration_extends_instead_of_error(env):
    """参考音频超过请求时长时自动延长视频，而不是整段失败。"""
    tools, _ctx, calls = env
    out = tools.generate_video_references.invoke(
        {"prompt": "x", "references": ["a.png"], "audio_url": "a.wav", "duration": 1})
    assert "已生成视频" in out, out
    assert calls[0]["duration"] == 2
    assert calls[0]["cover_seconds"] == 2.0
    assert "自动把视频延长" in out


def test_audio_without_duration_uses_audio_length(env):
    """未指定时长但传了参考音频时，按音频时长生成并提示。"""
    tools, _ctx, calls = env
    out = tools.generate_video_references.invoke(
        {"prompt": "x", "references": ["a.png"], "audio_url": "a.wav"})
    assert "已生成视频" in out, out
    assert calls[0]["duration"] == 2
    assert "未指定视频时长" in out


def test_audio_beyond_template_coverage_rejected(env, monkeypatch):
    """音频超过模板最长可覆盖时长时仍直接报错，不提交工作流。"""
    tools, _ctx, calls = env
    monkeypatch.setattr(tools, "_resolve_comfy_audios",
                        lambda refs, temp_root: (["/tmp/a.wav"], 20.0, None))
    out = tools.generate_video_references.invoke(
        {"prompt": "x", "references": ["a.png"], "audio_url": "a.wav"})
    assert out.startswith("错误") and "最长可覆盖" in out
    assert not calls


def test_generate_tools_duration_schema_accepts_decimal():
    """三个生视频工具的 duration 均为数字类型，允许精确到小数秒。"""
    from sources.video import tools
    for name in ("generate_video", "generate_video_frames", "generate_video_references"):
        schema = getattr(tools, name).args
        assert schema["duration"]["type"] == "number", name


def test_decimal_duration_is_passed_through_without_rounding(env, monkeypatch):
    """duration=6.93 原样传给生成层，不再被整数截断；音频等长时不触发自动延长。"""
    tools, _ctx, calls = env
    monkeypatch.setattr(tools, "_resolve_comfy_audios",
                        lambda refs, temp_root: (["/tmp/a.wav"], 6.93, None))
    out = tools.generate_video_references.invoke(
        {"prompt": "x", "references": ["a.png"], "audio_url": "seg_005.wav",
         "duration": 6.93})
    assert "已生成视频" in out, out
    assert calls[0]["duration"] == 6.93
    assert calls[0]["cover_seconds"] == 6.93
    assert "自动把视频延长" not in out


def test_t2v_decimal_duration_passthrough(env):
    """文生视频同样接受小数时长，且无音频时不要求覆盖。"""
    tools, _ctx, calls = env
    tools.generate_video.invoke({"prompt": "x", "duration": 6.93})
    assert calls[0]["duration"] == 6.93
    assert calls[0]["cover_seconds"] == 0


def test_edit_extend_under_comfy_rejected(env):
    tools, _ctx, calls = env
    out = tools.edit_video.invoke({"prompt": "x", "source_video": "/tmp/a.mp4"})
    assert "不支持视频编辑" in out
    out = tools.extend_video.invoke({"prompt": "x", "source_video": "/tmp/a.mp4"})
    assert "不支持视频延长" in out
    assert not calls


def test_comfy_config_requires_base_url(env, monkeypatch):
    from sources.core import app_core
    tools, _ctx, _calls = env
    cfg = dict(COMFY_CONFIG)
    cfg["comfy_base_url"] = ""
    monkeypatch.setattr(app_core, "get_video_config", lambda: dict(cfg))
    out = tools.generate_video.invoke({"prompt": "x"})
    assert "ComfyUI 地址" in out
