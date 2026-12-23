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
"""视频超分核心逻辑与 upscale_video 工具测试。

覆盖 AC-4~AC-6、AC-9~AC-20：
- plan_scale 的目标短边、偶数对齐、倍数上限与拒绝场景；
- 工具层的前置校验（会话 / 协议 / 后缀 / 分辨率 / 大小 / 时长 / 无需超分）；
- 默认目标、默认临时输出、资产输出、同名命名、下载失败、超分失败；
- metadata 与正文关键词、输出规格偏差提示。

upscale.upscale_video、video_io.download_to_target、ffmpeg 探测一律用替身。
"""

from pathlib import Path

import pytest

from sources.video import upscale

CONFIG = {
    "provider": "dashscope", "model": "wan3.0-video", "api_key": "sk-test",
    "timeout": 1800, "comfy_base_url": "http://127.0.0.1:8188",
    "comfy_template_upscale": "seedvr2_video_upscale",
    "upscale_gen_timeout": 3600, "upscale_submit_timeout": 60,
}
MP4_BYTES = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 64
_TEMPLATE_DIR = (Path(__file__).resolve().parents[2]
                 / "sources" / "comfy_templates")


# ---------- plan_scale ----------

@pytest.mark.parametrize("width,height,target,factor,out_w,out_h", [
    (854, 480, "720P", 1.4988, 1280, 720),
    (864, 480, "1080P", 2.25, 1944, 1080),
    (480, 854, "720P", 1.4988, 720, 1280),
    (480, 480, "720P", 1.5, 720, 720),
])
def test_plan_scale_geometry(width, height, target, factor, out_w, out_h):
    got_factor, got_w, got_h, err = upscale.plan_scale(width, height, target)
    assert err is None
    assert got_factor == pytest.approx(factor, abs=1e-4)
    assert (got_w, got_h) == (out_w, out_h)


def test_plan_scale_accepts_lowercase_and_spaces():
    factor, out_w, out_h, err = upscale.plan_scale(854, 480, " 720p ")
    assert err is None
    assert factor == pytest.approx(1.4988, abs=1e-4)
    assert (out_w, out_h) == (1280, 720)


@pytest.mark.parametrize("args,needle", [
    ((854, 480, "4K"), "720P / 1080P"),
    ((1280, 720, "720P"), "无需超分"),
    ((1920, 1080, "1080P"), "无需超分"),
    ((320, 180, "1080P"), "超过当前模板上限"),
    ((0, 480, "720P"), "无法读取视频分辨率"),
    (("bad", 480, "720P"), "无法读取视频分辨率"),
])
def test_plan_scale_rejections(args, needle):
    _, _, _, err = upscale.plan_scale(*args)
    assert err and needle in err


def test_plan_scale_honours_template_limit():
    factor, _, _, err = upscale.plan_scale(320, 180, "1080P", max_factor=8.0)
    assert err is None and factor == pytest.approx(6.0, abs=1e-4)


# ---------- 工具前置校验 ----------

@pytest.fixture()
def env(tmp_path, monkeypatch):
    """注入会话、临时目录、资产根、视频配置与隔离的模板目录。"""
    from sources.agents import agent_context as ctx
    from sources.core import app_core, asset_paths
    from sources.imggen import comfy_templates as ct
    from sources.video import tools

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
    monkeypatch.setattr(app_core, "get_video_config", lambda: dict(CONFIG))
    monkeypatch.setattr(ct, "SEED_DIR", _TEMPLATE_DIR)
    monkeypatch.setattr(ct, "USER_DIR", tmp_path / "templates")
    yield tools, ctx, assets, session_files
    ctx._set_assets_root(None)
    ctx._set_session_id(None)
    ctx._reset_file_ops_ctx()
    ctx._reset_metadata_ctx()
    ctx._set_reference_images(None)


def _seed_video(session_files, name="videos/source.mp4", size=1024):
    p = session_files / "s1" / name
    p.parent.mkdir(parents=True, exist_ok=True)
    if size > 10 * 1024 * 1024:
        with open(p, "wb") as f:
            f.truncate(size)
    else:
        p.write_bytes(MP4_BYTES + b"\x00" * max(0, size - len(MP4_BYTES)))
    return p


def _install_probe(monkeypatch, tools, *, seconds=5.0, fps=24,
                   width=854, height=480, out_width=1280, out_height=720,
                   out_seconds=None):
    """第一次探测返回源规格，第二次返回输出规格。"""
    state = {"n": 0}

    def fake_probe(path):
        state["n"] += 1
        if state["n"] == 1:
            return {"duration": seconds, "width": width, "height": height,
                    "fps": fps, "bitrate_kbps": 1000,
                    "total_frames_estimated": round(seconds * fps)}
        return {"duration": out_seconds if out_seconds is not None else seconds,
                "width": out_width, "height": out_height, "fps": fps,
                "bitrate_kbps": 1000,
                "total_frames_estimated": round(seconds * fps)}

    monkeypatch.setattr(tools.media_ffmpeg, "probe_video_info", fake_probe)


def _install(monkeypatch, tools, *, up_exc=None, download_exc=None):
    calls = []

    def fake_upscale(src, *, base_url, template, target, width, height,
                      timeout=3600, submit_timeout=60, frames_per_chunk=None,
                      total_frames=None, on_progress=None, sid=None):
        calls.append({"src": str(src), "base_url": base_url,
                      "template": template.get("id"), "target": target,
                      "width": width, "height": height,
                      "timeout": timeout, "submit_timeout": submit_timeout,
                      "frames_per_chunk": frames_per_chunk,
                      "total_frames": total_frames,
                      "sid": sid})
        if up_exc is not None:
            raise up_exc
        if on_progress:
            on_progress(stage="queued", percent=None)
        return {"video_url": "http://127.0.0.1:8188/view?filename=o.mp4",
                "elapsed": 120, "factor": 1.4988, "width": 1280, "height": 720,
                "target": target, "seed": 42,
                "template": template.get("id"), "provider": "comfyui"}

    def fake_download(url, root, target, on_chunk=None):
        if download_exc is not None:
            return None, 0, download_exc
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(MP4_BYTES)
        if on_chunk:
            on_chunk(len(MP4_BYTES), len(MP4_BYTES))
        return target, len(MP4_BYTES), None

    monkeypatch.setattr(tools.upscale, "upscale_video", fake_upscale)
    monkeypatch.setattr(tools.video_io, "download_to_target", fake_download)
    return calls


def test_missing_comfy_address(env, monkeypatch):
    tools = env[0]
    monkeypatch.setattr(tools.app_core, "get_video_config",
                        lambda: dict(CONFIG, comfy_base_url=""))
    out = tools.upscale_video.invoke({"source_video": "videos/source.mp4"})
    assert out.startswith("错误") and "ComfyUI 地址" in out


def test_missing_template(env, monkeypatch):
    tools = env[0]
    monkeypatch.setattr(tools.comfy_templates, "get_template", lambda tid: None)
    out = tools.upscale_video.invoke({"source_video": "videos/source.mp4"})
    assert out.startswith("错误") and "超分" in out and "模板" in out


@pytest.mark.parametrize("source,needle", [
    ("https://example.com/a.mp4", "不支持公网 URL"),
    ("oss://bucket/a.mp4", "不支持公网 URL"),
    ("file:///C:/a.mp4", "不支持公网 URL"),
])
def test_remote_sources_rejected(env, source, needle):
    out = env[0].upscale_video.invoke({"source_video": source})
    assert out.startswith("错误") and needle in out


def test_missing_source(env):
    out = env[0].upscale_video.invoke({"source_video": "  "})
    assert out.startswith("错误") and "请提供" in out


def test_unsupported_suffix(env):
    out = env[0].upscale_video.invoke({"source_video": "videos/a.avi"})
    assert out.startswith("错误") and "mp4 / mov / webm / mkv" in out


def test_invalid_resolution(env):
    out = env[0].upscale_video.invoke({
        "source_video": "videos/source.mp4", "resolution": "4K"})
    assert out.startswith("错误") and "720P / 1080P" in out


def test_source_too_long(env, monkeypatch):
    tools = env[0]
    _seed_video(env[3])
    _install_probe(monkeypatch, tools, seconds=61.0)
    calls = _install(monkeypatch, tools)
    out = tools.upscale_video.invoke({"source_video": "videos/source.mp4"})
    assert out.startswith("错误") and "60 秒" in out
    assert "clip_video" in out and "merge_videos" in out
    assert calls == []


def test_source_too_large(env, monkeypatch):
    tools = env[0]
    _seed_video(env[3], size=upscale.MAX_INPUT_BYTES + 1)
    calls = _install(monkeypatch, tools)
    out = tools.upscale_video.invoke({"source_video": "videos/source.mp4"})
    assert out.startswith("错误") and "1GB" in out and "clip_video" in out
    assert calls == []


def test_source_already_target(env, monkeypatch):
    tools = env[0]
    _seed_video(env[3])
    _install_probe(monkeypatch, tools, width=1280, height=720)
    calls = _install(monkeypatch, tools)
    out = tools.upscale_video.invoke({"source_video": "videos/source.mp4"})
    assert out.startswith("错误") and "无需超分" in out
    assert calls == []


def test_factor_over_template_limit(env, monkeypatch):
    tools = env[0]
    _seed_video(env[3])
    _install_probe(monkeypatch, tools, width=320, height=180)
    calls = _install(monkeypatch, tools)
    out = tools.upscale_video.invoke({
        "source_video": "videos/source.mp4", "resolution": "1080P"})
    assert out.startswith("错误") and "超过当前模板上限" in out
    assert calls == []


# ---------- 成功路径 ----------

def test_success_temp_and_metadata(env, monkeypatch):
    """AC-4/AC-13/AC-20：默认写会话临时目录，正文与 metadata 完整。"""
    tools, ctx, _, session_files = env
    _seed_video(session_files)
    _install_probe(monkeypatch, tools)
    calls = _install(monkeypatch, tools)
    out = tools.upscale_video.invoke({"source_video": "videos/source.mp4"})
    assert not out.startswith("错误"), out
    assert "已完成视频超分（临时）" in out
    assert "目标 720P" in out and "1280x720" in out
    assert "种子 42" in out and "seedvr2_video_upscale" in out
    assert "随会话清理" in out
    assert calls[0]["target"] == "720P"
    assert calls[0]["sid"] == "s1"
    assert calls[0]["timeout"] == 3600 and calls[0]["submit_timeout"] == 60
    # 源总帧数估计值必须透传给协议层，用于尾块自适应（超分时间分块可配置 AC-15）
    assert calls[0]["total_frames"] and calls[0]["total_frames"] > 0
    meta = ctx._metadata_list()[0]
    assert meta["tool"] == "upscale_video"
    video = meta["videos"][0]
    assert video["storage"] == "temp" and video["upscaled"] is True
    assert video["target_resolution"] == "720P"
    assert (video["width"], video["height"]) == (1280, 720)
    assert video["source"] == "videos/source.mp4"
    assert ctx._file_ops_list() == []
    assert (session_files / "s1" / video["path"]).exists()


def test_resolution_case_insensitive_and_default(env, monkeypatch):
    tools, _, _, session_files = env
    _seed_video(session_files)
    _install_probe(monkeypatch, tools, width=864, height=480,
                   out_width=1944, out_height=1080)
    calls = _install(monkeypatch, tools)
    out = tools.upscale_video.invoke({
        "source_video": "videos/source.mp4", "resolution": "1080p"})
    assert not out.startswith("错误"), out
    assert calls[0]["target"] == "1080P"

    # 空串按模板默认 720P
    calls.clear()
    _install_probe(monkeypatch, tools)
    out = tools.upscale_video.invoke({
        "source_video": "videos/source.mp4", "resolution": ""})
    assert not out.startswith("错误"), out
    assert calls[0]["target"] == "720P"


def test_attachment_display_name(env, monkeypatch):
    """AC-6：只传附件显示名也能唯一匹配会话临时视频。"""
    tools, _, _, session_files = env
    _seed_video(session_files)
    _install_probe(monkeypatch, tools)
    calls = _install(monkeypatch, tools)
    out = tools.upscale_video.invoke({"source_video": "source.mp4"})
    assert not out.startswith("错误"), out
    assert calls and calls[0]["src"].endswith("source.mp4")


def test_asset_output_and_name(env, monkeypatch):
    """AC-19：传 path 带扩展名即按该文件名写资产，登记 file_ops。"""
    tools, ctx, assets, session_files = env
    _seed_video(session_files)
    _install_probe(monkeypatch, tools)
    _install(monkeypatch, tools)
    out = tools.upscale_video.invoke({
        "source_video": "videos/source.mp4",
        "path": "clips/成品.mp4"})
    assert not out.startswith("错误"), out
    assert "已完成视频超分（资产）" in out
    assert (assets / "clips" / "成品.mp4").exists()
    assert ctx._file_ops_list()[0]["path"] == "clips/成品.mp4"
    assert ctx._metadata_list()[0]["videos"][0]["storage"] == "asset"


def test_download_failure(env, monkeypatch):
    tools, ctx, _, session_files = env
    _seed_video(session_files)
    _install_probe(monkeypatch, tools)
    _install(monkeypatch, tools, download_exc="错误：下载超分视频失败")
    out = tools.upscale_video.invoke({"source_video": "videos/source.mp4"})
    assert out.startswith("错误") and "下载超分视频失败" in out
    assert ctx._metadata_list() == []


def test_upscale_failure(env, monkeypatch):
    tools, ctx, _, session_files = env
    _seed_video(session_files)
    _install_probe(monkeypatch, tools)
    _install(monkeypatch, tools, up_exc=tools.upscale.UpscaleError("显存不足"))
    out = tools.upscale_video.invoke({"source_video": "videos/source.mp4"})
    assert out.startswith("错误") and "显存不足" in out
    assert ctx._metadata_list() == []


def test_output_spec_warning(env, monkeypatch):
    """AC-18：输出短边偏差与时长偏差超过阈值时给出提示。"""
    tools, _, _, session_files = env
    _seed_video(session_files)
    _install_probe(monkeypatch, tools, seconds=5.0, out_seconds=6.0,
                   out_width=1280, out_height=700)
    _install(monkeypatch, tools)
    out = tools.upscale_video.invoke({"source_video": "videos/source.mp4"})
    assert "提示：实际短边" in out
    assert "输出时长" in out
