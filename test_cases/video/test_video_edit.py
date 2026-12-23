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
"""edit_video / extend_video @tool 测试（sources/video/tools.py）。

覆盖《视频编辑与视频延长》AC-1~AC-20、AC-36~AC-39：
- 能力画像、配置 / 提示词 / 格式的前置校验；
- 源视频时长 / 大小 / 帧率 / 分辨率 / 画幅的本地规格校验（失败不发请求、不传 OSS）；
- 公网 URL 直用、本地文件 OSS 上传与清理；
- duration / resolution 归一、请求体 media 顺序、metadata 与正文；
- 参考图数量 / 大小与提交顺序；
- 分段编辑引导文案存在于工具说明与视频指南。

client.generate_video、video_io.download_to_target、OSS 与 probe 一律用替身。
"""

import pytest

from test_cases.conftest import build_png_bytes

CONFIG = {"provider": "dashscope", "model": "wan3.0-video",
          "api_key": "sk-test", "timeout": 1800}
OSS_CFG = {"access_key_id": "ak", "access_key_secret": "sk",
           "bucket": "b", "endpoint": "e"}
MP4_BYTES = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 64
MB = 1024 * 1024


@pytest.fixture()
def env(tmp_path, monkeypatch):
    """注入会话 ID、临时目录、资产根与视频配置，并清理请求级上下文。"""
    from sources.agents import agent_context as ctx
    from sources.core import app_core, asset_paths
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
    # 默认模拟「已配置 OSS」，避免用例意外依赖本机真实配置
    monkeypatch.setattr(tools.oss_client, "load_oss_config", lambda: dict(OSS_CFG))
    monkeypatch.setattr(tools.oss_client, "missing_fields", lambda cfg: [])
    monkeypatch.setattr(tools.oss_client, "upload_local",
                        lambda *a, **k: ("https://oss.example.com/video/a.mp4",
                                         "video/s1/a.mp4", None))
    monkeypatch.setattr(tools.oss_client, "delete_object", lambda key: (True, None))
    yield tools, ctx, assets, session_files
    ctx._set_assets_root(None)
    ctx._set_session_id(None)
    ctx._reset_file_ops_ctx()
    ctx._reset_metadata_ctx()
    ctx._set_reference_images(None)


def _seed_video(session_files, name="videos/source.mp4", size=1024):
    p = session_files / "s1" / name
    p.parent.mkdir(parents=True, exist_ok=True)
    if size > 10 * MB:
        with open(p, "wb") as f:
            f.truncate(size)
    else:
        p.write_bytes(MP4_BYTES + b"\x00" * max(0, size - len(MP4_BYTES)))
    return p


def _install_probe(monkeypatch, tools, *, seconds=8.0, fps=30, width=1280,
                   height=720, out_seconds=None):
    monkeypatch.setattr(tools.media_ffmpeg, "probe_video_info", lambda p: {
        "duration": seconds, "width": width, "height": height,
        "fps": fps, "bitrate_kbps": 1000, "total_frames_estimated": 240})
    monkeypatch.setattr(tools.media_ffmpeg, "probe_duration",
                        lambda p: out_seconds if out_seconds is not None else seconds)


def _install(monkeypatch, tools, *, gen_exc=None, download_exc=None):
    calls = []

    def fake_gen(prompt, *, model, profile, api_key, duration, resolution, ratio,
                 first_frame=None, last_frame=None, references=None,
                 audio_url="", source_video=None, timeout=1800,
                 submit_timeout=600, on_progress=None, sid=None):
        calls.append({"prompt": prompt, "model": model, "duration": duration,
                      "resolution": resolution, "ratio": ratio,
                      "references": list(references or []),
                      "source_video": source_video})
        if gen_exc is not None:
            raise gen_exc
        return {"task_id": "t1", "video_url": "https://example.com/e.mp4",
                "elapsed": 96}

    def fake_download(url, root, target, on_chunk=None):
        if download_exc is not None:
            return None, 0, download_exc
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(MP4_BYTES)
        if on_chunk:
            on_chunk(len(MP4_BYTES), len(MP4_BYTES))
        return target, len(MP4_BYTES), None

    monkeypatch.setattr(tools.client, "generate_video", fake_gen)
    monkeypatch.setattr(tools.video_io, "download_to_target", fake_download)
    return calls


# ---- 能力画像 ----

def test_capabilities_include_edit_and_extend():
    """AC-1：wan3.0 两个模型都支持编辑 / 延长，其他模型不支持。"""
    from sources.video import capabilities

    for model in ("wan3.0-video", "wan3.0-video-prime"):
        p = capabilities.profile_for(model)
        assert {"video_edit", "video_extend"} <= p.tasks
        assert p.video_max_seconds == 15
        assert p.video_max_bytes == 100 * MB
        assert p.video_min_fps == 16
        assert p.video_max_edge == 4096
        assert p.video_max_aspect == 8
    for model in ("wan2.7-t2v", "wan2.2-animate-mix", "unknown-model"):
        p = capabilities.profile_for(model)
        assert "video_edit" not in p.tasks and "video_extend" not in p.tasks
        assert p.video_max_seconds == 0 and p.video_max_bytes == 0


@pytest.mark.parametrize("model,needle", [
    ("wan2.7-t2v", "不支持视频编辑"),
    ("wan2.7-i2v", "不支持视频延长"),
])
def test_unsupported_model(env, monkeypatch, model, needle):
    """AC-3：能力不支持时报错并提示改用 wan3.0，不发请求。"""
    tools, _, _, session_files = env
    _seed_video(session_files)
    _install_probe(monkeypatch, tools)
    monkeypatch.setattr(tools.app_core, "get_video_config",
                        lambda: dict(CONFIG, model=model))
    calls = _install(monkeypatch, tools)
    tool = tools.edit_video if "编辑" in needle else tools.extend_video
    out = tool.invoke({"prompt": "把背景换成海边", "source_video": "videos/source.mp4"})
    assert out.startswith("错误") and needle in out and "wan3.0-video" in out
    assert calls == []


# ---- 前置校验 ----

def test_missing_api_key(env, monkeypatch):
    """AC-2：未配置 Key 时与 generate_video 一致的配置错误。"""
    tools, _, _, session_files = env
    _seed_video(session_files)
    monkeypatch.setattr(tools.app_core, "get_video_config",
                        lambda: dict(CONFIG, api_key=""))
    out = tools.edit_video.invoke({"prompt": "换成海边",
                                   "source_video": "videos/source.mp4"})
    assert out.startswith("错误") and "API Key" in out


def test_prompt_guards(env):
    """AC-4：空提示词 / 超长提示词直接拒绝。"""
    tools, _, _, session_files = env
    _seed_video(session_files)
    out = tools.edit_video.invoke({"prompt": "  ", "source_video": "videos/source.mp4"})
    assert out.startswith("错误") and "不能为空" in out
    out = tools.edit_video.invoke({"prompt": "x" * 5001,
                                   "source_video": "videos/source.mp4"})
    assert out.startswith("错误") and "过长" in out


def test_unsupported_suffix(env):
    """AC-5：非 mp4 / mov 后缀直接拒绝。"""
    tools, _, _, _ = env
    out = tools.edit_video.invoke({"prompt": "换成海边",
                                   "source_video": "https://example.com/a.webm"})
    assert out.startswith("错误") and "仅支持 mp4 / mov" in out


def test_missing_source(env):
    tools, _, _, _ = env
    out = tools.edit_video.invoke({"prompt": "换成海边", "source_video": ""})
    assert out.startswith("错误") and "请提供" in out


# ---- 规格校验 ----

def test_source_too_large_gives_segment_guide(env, monkeypatch):
    """AC-6：>100MB 报错并给出预检 → 分段 → 编辑 → 合并指引。"""
    tools, _, _, session_files = env
    _seed_video(session_files, size=100 * MB + 1)
    _install_probe(monkeypatch, tools)
    calls = _install(monkeypatch, tools)
    uploads = []
    monkeypatch.setattr(tools.oss_client, "upload_local",
                        lambda *a, **k: (uploads.append(1) or ("", "", "x")))
    out = tools.edit_video.invoke({"prompt": "换成海边",
                                   "source_video": "videos/source.mp4"})
    assert out.startswith("错误") and "100MB" in out
    assert "get_video_info" in out and "clip_video" in out and "merge_videos" in out
    assert calls == [] and uploads == []


def test_source_too_long_gives_segment_guide(env, monkeypatch):
    """AC-7：>15 秒报错并给出每 15 秒一段的分段指引。"""
    tools, _, _, session_files = env
    _seed_video(session_files)
    _install_probe(monkeypatch, tools, seconds=20.0)
    calls = _install(monkeypatch, tools)
    out = tools.edit_video.invoke({"prompt": "换成海边",
                                   "source_video": "videos/source.mp4"})
    assert out.startswith("错误") and "15 秒" in out
    assert "clip_video" in out and "merge_videos" in out
    assert calls == []


@pytest.mark.parametrize("kwargs,needle", [
    ({"fps": 12}, "16 fps"),
    ({"width": 5000, "height": 720}, "4096"),
    ({"width": 4000, "height": 400}, "长宽比"),
])
def test_source_spec_rejections(env, monkeypatch, kwargs, needle):
    """AC-8：帧率 / 单边 / 长宽比超限分别报错并给出实际值。"""
    tools, _, _, session_files = env
    _seed_video(session_files)
    _install_probe(monkeypatch, tools, **kwargs)
    calls = _install(monkeypatch, tools)
    out = tools.edit_video.invoke({"prompt": "换成海边",
                                   "source_video": "videos/source.mp4"})
    assert out.startswith("错误") and needle in out
    assert calls == []


def test_local_source_requires_oss(env, monkeypatch):
    """AC-9：本地源视频未配置 OSS 时提示配置或改传公网 URL。"""
    tools, _, _, session_files = env
    _seed_video(session_files)
    _install_probe(monkeypatch, tools)
    monkeypatch.setattr(tools.oss_client, "load_oss_config",
                        lambda: {"access_key_id": "", "access_key_secret": "",
                                 "bucket": "", "endpoint": ""})
    monkeypatch.setattr(tools.oss_client, "missing_fields",
                        lambda cfg: ["access_key_id"])
    calls = _install(monkeypatch, tools)
    out = tools.edit_video.invoke({"prompt": "换成海边",
                                   "source_video": "videos/source.mp4"})
    assert out.startswith("错误") and "OSS" in out and "https://" in out
    assert calls == []


def test_public_url_skips_upload(env, monkeypatch):
    """AC-5/AC-11：公网 https 视频直接作为 reference_video，不上传 OSS。"""
    tools, _, _, _ = env
    uploads = []
    monkeypatch.setattr(tools.oss_client, "upload_local",
                        lambda *a, **k: (uploads.append(1) or ("", "", "x")))
    calls = _install(monkeypatch, tools)
    out = tools.edit_video.invoke({
        "prompt": "把人物换成图1的角色",
        "source_video": "https://cdn.example.com/源.mp4"})
    assert not out.startswith("错误"), out
    assert calls[0]["source_video"] == "https://cdn.example.com/源.mp4"
    assert uploads == []


def test_local_upload_and_delete(env, monkeypatch):
    """AC-10：本地源视频上传 OSS，任务结束后删除临时对象。"""
    tools, _, _, session_files = env
    _seed_video(session_files)
    _install_probe(monkeypatch, tools)
    deleted = []
    uploaded = []

    def fake_upload(path, sid="", key_prefix=""):
        uploaded.append(key_prefix)
        return "https://oss.example.com/video/a.mp4", "video/s1/a.mp4", None

    monkeypatch.setattr(tools.oss_client, "upload_local", fake_upload)
    monkeypatch.setattr(tools.oss_client, "delete_object",
                        lambda key: (deleted.append(key) or (True, None)))
    calls = _install(monkeypatch, tools)
    out = tools.edit_video.invoke({"prompt": "换成海边",
                                   "source_video": "videos/source.mp4"})
    assert not out.startswith("错误"), out
    assert uploaded == ["video/s1"]
    assert calls[0]["source_video"] == "https://oss.example.com/video/a.mp4"
    assert deleted == ["video/s1/a.mp4"]


# ---- 请求与结果 ----

def test_payload_fields_and_metadata(env, monkeypatch):
    """AC-12/AC-13/AC-17/AC-18：adaptive、duration=-1、正文与 metadata 字段。"""
    tools, ctx, _, session_files = env
    _seed_video(session_files)
    _install_probe(monkeypatch, tools, seconds=8.2, out_seconds=8.2)
    calls = _install(monkeypatch, tools)
    out = tools.edit_video.invoke({"prompt": "把背景换成海边",
                                   "source_video": "videos/source.mp4"})
    assert not out.startswith("错误"), out
    assert "已编辑视频（临时）" in out
    assert "源视频 videos/source.mp4" in out and "画幅 自适应" in out
    assert "8.2 秒" in out and "wan3.0-video" in out
    assert calls[0]["ratio"] == "adaptive"
    assert calls[0]["duration"] == -1
    assert calls[0]["references"] == []
    meta = ctx._metadata_list()[0]
    assert meta["tool"] == "edit_video"
    v = meta["videos"][0]
    assert v["storage"] == "temp" and v["prompt"] == "把背景换成海边"
    assert v["duration"] == 8.2 and v["model"] == "wan3.0-video"
    assert set(v) >= {"path", "storage", "prompt", "duration", "resolution",
                      "size_bytes", "model", "elapsed"}
    assert ctx._file_ops_list() == []


def test_extend_metadata_and_text(env, monkeypatch):
    """AC-18：extend_video 的 metadata.tool 与正文动作不同。"""
    tools, ctx, _, session_files = env
    _seed_video(session_files)
    _install_probe(monkeypatch, tools)
    _install(monkeypatch, tools)
    out = tools.extend_video.invoke({"prompt": "向后延长海边日落",
                                     "source_video": "videos/source.mp4"})
    assert not out.startswith("错误"), out
    assert out.startswith("已延长视频")
    assert ctx._metadata_list()[0]["tool"] == "extend_video"


def test_duration_special_range(env, monkeypatch):
    """AC-14：源视频 8 秒时请求 20 秒原样通过，不套用文生视频 15 秒上限。"""
    tools, _, _, session_files = env
    _seed_video(session_files)
    _install_probe(monkeypatch, tools, seconds=8.0)
    calls = _install(monkeypatch, tools)
    out = tools.edit_video.invoke({"prompt": "换成海边", "duration": 20,
                                   "source_video": "videos/source.mp4"})
    assert not out.startswith("错误"), out
    assert calls[0]["duration"] == 20
    assert "已降级" not in out


def test_duration_beyond_edit_range_degrades(env, monkeypatch):
    """AC-14：源视频 15 秒时上限 15 秒，请求 25 秒降级并标注。"""
    tools, _, _, session_files = env
    _seed_video(session_files)
    _install_probe(monkeypatch, tools, seconds=15.0)
    calls = _install(monkeypatch, tools)
    out = tools.edit_video.invoke({"prompt": "换成海边", "duration": 25,
                                   "resolution": "4K",
                                   "source_video": "videos/source.mp4"})
    assert not out.startswith("错误"), out
    assert calls[0]["duration"] == 15 and calls[0]["resolution"] == "1080P"
    assert "已降级" in out and "25 秒" in out


def test_asset_path_and_file_ops(env, monkeypatch):
    """AC-15/AC-16：默认临时，传 path 才写资产并登记 file_ops。"""
    tools, ctx, assets, session_files = env
    _seed_video(session_files)
    _install_probe(monkeypatch, tools)
    _install(monkeypatch, tools)
    out = tools.edit_video.invoke({"prompt": "换成海边",
                                   "source_video": "videos/source.mp4",
                                   "path": "videos/edited.mp4"})
    assert "已保存到资产" in out
    assert (assets / "videos" / "edited.mp4").exists()
    assert ctx._file_ops_list()[0]["path"] == "videos/edited.mp4"
    meta = ctx._metadata_list()[0]
    assert meta["videos"][0]["storage"] == "asset"


def test_generation_failure_deletes_oss_object(env, monkeypatch):
    """AC-20：生成失败返回错误、不落文件，OSS 临时对象已删除。"""
    tools, ctx, _, session_files = env
    _seed_video(session_files)
    _install_probe(monkeypatch, tools)
    deleted = []
    monkeypatch.setattr(tools.oss_client, "delete_object",
                        lambda key: (deleted.append(key) or (True, None)))
    _install(monkeypatch, tools, gen_exc=tools.client.VideoGenError("服务端失败"))
    out = tools.edit_video.invoke({"prompt": "换成海边",
                                   "source_video": "videos/source.mp4"})
    assert out.startswith("错误") and "服务端失败" in out
    assert deleted == ["video/s1/a.mp4"]
    assert ctx._metadata_list() == []
    leftovers = [p.name for p in (session_files / "s1" / "videos").iterdir()
                 if p.name != "source.mp4"]
    assert leftovers == []


def test_download_failure_returns_error(env, monkeypatch):
    tools, ctx, _, session_files = env
    _seed_video(session_files)
    _install_probe(monkeypatch, tools)
    _install(monkeypatch, tools, download_exc="错误：下载失败")
    out = tools.edit_video.invoke({"prompt": "换成海边",
                                   "source_video": "videos/source.mp4"})
    assert out.startswith("错误") and "下载失败" in out
    assert ctx._metadata_list() == []


# ---- 参考图 ----

def test_reference_images_order_and_metadata(env, monkeypatch):
    """AC-36/AC-37：参考图按传入顺序编码，并在正文标注张数。"""
    tools, ctx, assets, session_files = env
    _seed_video(session_files)
    (assets / "a.png").write_bytes(build_png_bytes(32, 32))
    (assets / "b.png").write_bytes(build_png_bytes(32, 32))
    _install_probe(monkeypatch, tools)
    calls = _install(monkeypatch, tools)
    out = tools.edit_video.invoke({
        "prompt": "把源视频中的人物换成图1的角色，服装参考图2",
        "source_video": "videos/source.mp4",
        "reference_images": ["a.png", "b.png"]})
    assert not out.startswith("错误"), out
    assert "参考图 2 张" in out
    refs = calls[0]["references"]
    assert len(refs) == 2 and all(r.startswith("data:image") for r in refs)
    assert calls[0]["source_video"].startswith("https://oss.example.com/")


def test_reference_images_too_many(env, monkeypatch):
    """AC-38：超过 10 张直接报错，不上传视频、不提交任务。"""
    tools, _, _, session_files = env
    _seed_video(session_files)
    _install_probe(monkeypatch, tools)
    uploads = []
    monkeypatch.setattr(tools.oss_client, "upload_local",
                        lambda *a, **k: (uploads.append(1) or ("", "", "x")))
    calls = _install(monkeypatch, tools)
    out = tools.edit_video.invoke({
        "prompt": "换成海边", "source_video": "videos/source.mp4",
        "reference_images": [f"https://example.com/{i}.png" for i in range(11)]})
    assert out.startswith("错误") and "最多 10 张" in out
    assert uploads == [] and calls == []


def test_reference_image_too_large(env, monkeypatch):
    """AC-38：单张 >20MB 报错并给出文件与大小，不提交任务。"""
    tools, _, assets, session_files = env
    _seed_video(session_files)
    big = assets / "big.png"
    with open(big, "wb") as f:
        f.truncate(20 * MB + 1)
    _install_probe(monkeypatch, tools)
    calls = _install(monkeypatch, tools)
    out = tools.edit_video.invoke({"prompt": "换成海边",
                                   "source_video": "https://example.com/a.mp4",
                                   "reference_images": ["big.png"]})
    assert out.startswith("错误") and "20MB" in out and "big.png" in out
    assert calls == []


def test_public_reference_image_url_passthrough(env, monkeypatch):
    """AC-36：公网参考图直接使用原地址，不编码、不下载。"""
    tools, _, _, _ = env
    calls = _install(monkeypatch, tools)
    out = tools.edit_video.invoke({
        "prompt": "把源视频中的人物换成图1的角色",
        "source_video": "https://example.com/a.mp4",
        "reference_images": ["https://example.com/role.png"]})
    assert not out.startswith("错误"), out
    assert calls[0]["references"] == ["https://example.com/role.png"]


# ---- 提示词前置引导 ----

def test_docstrings_and_guide_include_segment_flow():
    """AC-28/AC-30/AC-32/AC-39：工具说明与视频指南包含预检与分段流程。"""
    from sources.core.prompt_enhancers import get_video_ops_guide
    from sources.video import tools

    for tool in (tools.edit_video, tools.extend_video):
        doc = tool.description
        for needle in ("get_video_info", "clip_video", "merge_videos",
                       "sort_media", "分段"):
            assert needle in doc
    guide = get_video_ops_guide()
    for needle in ("edit_video", "extend_video", "max_duration",
                   "max_size_mb", "调用前预检", "前置延长", "后置延长"):
        assert needle in guide
