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
"""generate_video / video_gen_guide @tool 测试（sources/video/tools.py）。

覆盖《视频生成》AC-1~AC-12、AC-14、AC-15、AC-18~AC-21、AC-24~AC-30、
AC-32~AC-37、AC-40、AC-41：
- 配置 / 会话 / 提示词 / 路径的前置校验，失败不产生请求、不落盘；
- 默认写会话临时 videos/，显式 path 才写资产；
- 首尾帧、参考图、音频的互斥与能力守卫；
- 规格就近降级与「已降级」告知；
- metadata.videos 的 storage 标记与 file_ops 差异；
- 指南工具内容可指导调用。

client.generate_video 与 video_io.download_to_target 一律用替身。
"""

import pytest

from test_cases.conftest import build_png_bytes

CONFIG = {"provider": "dashscope", "model": "wan3.0-video",
          "api_key": "sk-test", "timeout": 1800}
MP4_BYTES = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 64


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
    yield tools, ctx, assets, session_files
    ctx._set_assets_root(None)
    ctx._set_session_id(None)
    ctx._reset_file_ops_ctx()
    ctx._reset_metadata_ctx()
    ctx._set_reference_images(None)


def _install(monkeypatch, tools, *, video_url="https://example.com/a.mp4",
             gen_exc=None, download_exc=None):
    """替身：记录生成调用参数；下载时真实写入一个 MP4 文件。"""
    calls = []

    def fake_gen(prompt, *, model, profile, api_key, duration, resolution, ratio,
                 first_frame=None, last_frame=None, references=None,
                 audio_url="", timeout=1800, submit_timeout=600, on_progress=None,
                 sid=None):
        calls.append({"prompt": prompt, "model": model, "api_key": api_key,
                      "duration": duration, "resolution": resolution, "ratio": ratio,
                      "first_frame": first_frame, "last_frame": last_frame,
                      "references": list(references or []), "audio_url": audio_url,
                      "timeout": timeout, "submit_timeout": submit_timeout})
        if gen_exc is not None:
            raise gen_exc
        return {"task_id": "t1", "video_url": video_url, "elapsed": 12}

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


# ---- 前置校验 ----

def test_missing_api_key(env, monkeypatch):
    monkeypatch.setattr(env[0].app_core, "get_video_config",
                        lambda: {"provider": "dashscope", "model": "wan3.0-video",
                                 "api_key": "", "timeout": 1800})
    out = env[0].generate_video.invoke({"prompt": "一只猫"})
    assert out.startswith("错误") and "API Key" in out


def test_missing_model(env, monkeypatch):
    monkeypatch.setattr(env[0].app_core, "get_video_config",
                        lambda: {"provider": "dashscope", "model": "", "api_key": "sk-test"})
    out = env[0].generate_video.invoke({"prompt": "一只猫"})
    assert out.startswith("错误") and "模型" in out


def test_missing_session(env, monkeypatch):
    from sources.agents import agent_context as ctx
    ctx._set_session_id(None)
    out = env[0].generate_video.invoke({"prompt": "一只猫"})
    assert out.startswith("错误") and "会话" in out


def test_empty_and_overlong_prompt(env):
    out = env[0].generate_video.invoke({"prompt": "   "})
    assert out.startswith("错误") and "不能为空" in out
    out = env[0].generate_video.invoke({"prompt": "x" * 5001})
    assert out.startswith("错误") and "过长" in out


def test_path_traversal_rejected(env):
    """AC-10：越界路径直接拒绝，不生成任何文件。"""
    out = env[0].generate_video.invoke({"prompt": "一只猫", "path": "../escape.mp4"})
    assert out.startswith("错误") and "越界" in out


def test_last_frame_unsupported_model(env, monkeypatch):
    """AC-19：wan2.7 不支持尾帧，错误提示更换模型。"""
    monkeypatch.setattr(env[0].app_core, "get_video_config",
                        lambda: dict(CONFIG, model="wan2.7-i2v"))
    out = env[0].generate_video_frames.invoke(
        {"prompt": "一只猫", "first_frame": "a.png", "last_frame": "b.png"})
    assert out.startswith("错误") and "不支持尾帧" in out


def test_frames_tool_rejects_references(env, monkeypatch):
    """AC-18b：generate_video_frames 内部拒绝 references（签名无该参数，此处
    用 direct call 覆盖 mode="frames" 运行时的 refs 非空校验路径）。"""
    from sources.video.tools import _run_video_generate
    monkeypatch.setattr(env[0], "_run_video_generate",
                        lambda *a, **kw: _run_video_generate(*a, **kw))
    # first_frame 由签名保证必填（@tool 参数），但 references 在 generate_video_frames 签名里
    # 没有。invoke 传 references 会被 LangChain 直接抛 ValidationError，
    # 所以用内部函数绕过签名层，测运行时互斥校验仍然生效。
    out = _run_video_generate(
        "frames", prompt="一只猫", path="", duration=0, resolution="", ratio="",
        audio_url="", first_frame="a.png", last_frame="", references=["b.png"])
    assert out.startswith("错误") and "不接受 references" in out


def test_references_tool_rejects_frames(env, monkeypatch):
    """generate_video_references 内部拒绝 first_frame/last_frame（签名无该参数）。"""
    from sources.video.tools import _run_video_generate
    out = _run_video_generate(
        "references", prompt="一只猫", path="", duration=0, resolution="", ratio="",
        audio_url="", first_frame="a.png", last_frame="", references=["b.png"])
    assert out.startswith("错误") and "不接受 first_frame" in out


def test_reference_image_limit(env):
    """AC-28：wan3.0 最多 10 张参考图（官方 API 上限）。"""
    out = env[0].generate_video_references.invoke(
        {"prompt": "一只猫", "references": [f"{i}.png" for i in range(11)]})
    assert out.startswith("错误") and "10 张参考图" in out


def test_guide_image_degrades_to_reference_on_dashscope(env, monkeypatch):
    """DashScope 不支持 AddGuide：first_guide_image 退化为参考图并计入 references。"""
    tools, ctx, assets, _ = env
    for key in ("a.png", "tail.png"):
        (assets / key).write_bytes(build_png_bytes(64, 64))
    ctx._set_reference_images(
        {"assets": {"a.png": str(assets / "a.png"),
                    "tail.png": str(assets / "tail.png")}})
    calls = _install(monkeypatch, tools)
    out = tools.generate_video_references.invoke({
        "prompt": "接续上一段", "references": ["a.png"],
        "first_guide_image": "tail.png"})
    assert calls, out
    assert len(calls[0]["references"]) == 2, out   # a.png + 退化的衔接帧
    assert calls[0]["first_frame"] is None
    assert "已降级" in out and "衔接帧" in out


def test_guide_image_counts_toward_limit_on_dashscope(env):
    """DashScope：衔接帧退化后计入参考图上限，超限报错。"""
    out = env[0].generate_video_references.invoke({
        "prompt": "x",
        "references": [f"{i}.png" for i in range(10)],
        "first_guide_image": "tail.png"})
    assert out.startswith("错误") and "10 张参考图" in out and "含衔接帧" in out


def test_references_unsupported_model(env, monkeypatch):
    monkeypatch.setattr(env[0].app_core, "get_video_config",
                        lambda: dict(CONFIG, model="wan2.7-t2v"))
    out = env[0].generate_video_references.invoke(
        {"prompt": "一只猫", "references": ["a.png"]})
    assert out.startswith("错误") and "不支持参考图" in out


def test_audio_requires_capable_model(env, monkeypatch):
    """AC-34：非音频模型拒绝参考音频。"""
    monkeypatch.setattr(env[0].app_core, "get_video_config",
                        lambda: dict(CONFIG, model="wan2.7-t2v"))
    out = env[0].generate_video.invoke({"prompt": "一只猫",
                                        "audio_url": "https://example.com/a.mp3"})
    assert out.startswith("错误") and "不支持参考音频" in out


@pytest.mark.parametrize("url,needle", [
    ("file:///tmp/a.mp3", "公网"),
    ("http://example.com/a.mp3", "公网"),
    ("https://example.com/a.m4a", "wav / mp3"),
    ("data:audio/mp3;base64,AA", "公网"),
])
def test_audio_url_guards(env, url, needle):
    """AC-35/AC-36：仅公网 https/oss 的 wav/mp3 可用。"""
    out = env[0].generate_video.invoke({"prompt": "一只猫", "audio_url": url})
    assert out.startswith("错误") and needle in out


# ---- 落盘行为 ----

def test_default_writes_session_temp(env, monkeypatch):
    """AC-8/AC-40：默认写入 <sid>/videos/，metadata storage=temp，不登记文件操作。"""
    tools, ctx, assets, session_files = env
    calls = _install(monkeypatch, tools)
    out = tools.generate_video.invoke({"prompt": "一只猫在草地上奔跑"})
    assert "临时" in out and "已生成视频" in out
    vids = ctx._metadata_list()[0]["videos"]
    assert vids[0]["storage"] == "temp"
    assert vids[0]["path"].startswith("videos/") and vids[0]["path"].endswith(".mp4")
    written = session_files / "s1" / vids[0]["path"]
    assert written.exists()
    assert ctx._file_ops_list() == []
    assert calls and calls[0]["model"] == "wan3.0-video"
    assert not (assets / "videos").exists()


def test_explicit_path_writes_assets(env, monkeypatch):
    """AC-9/AC-12：显式 path 才写资产，并登记 file_ops。"""
    tools, ctx, assets, session_files = env
    _install(monkeypatch, tools)
    out = tools.generate_video.invoke({"prompt": "一只猫", "path": "videos/cat.mp4"})
    assert "已保存到资产" in out
    vids = ctx._metadata_list()[0]["videos"]
    assert vids[0]["storage"] == "asset" and vids[0]["path"] == "videos/cat.mp4"
    assert (assets / "videos" / "cat.mp4").exists()
    ops = ctx._file_ops_list()
    assert ops and ops[0]["path"] == "videos/cat.mp4"


def test_asset_path_without_suffix_gets_mp4(env, monkeypatch):
    tools, ctx, assets, _ = env
    _install(monkeypatch, tools)
    out = tools.generate_video.invoke({"prompt": "一只猫", "path": "videos/cat"})
    assert out.startswith("已生成视频")
    assert (assets / "videos" / "cat.mp4").exists()


def test_directory_path_uses_default_name(env, monkeypatch):
    tools, ctx, assets, _ = env
    _install(monkeypatch, tools)
    tools.generate_video.invoke({"prompt": "一只猫", "path": "clips/"})
    names = [p.name for p in (assets / "clips").iterdir()]
    assert names and names[0].endswith(".mp4") and names[0].startswith("一只猫-")


def test_specs_degrade_and_tell_user(env, monkeypatch):
    """AC-30：20 秒 → 15 秒，并在结果中明确告知已降级。"""
    tools, ctx, _, _ = env
    calls = _install(monkeypatch, tools)
    out = tools.generate_video.invoke({"prompt": "一只猫", "duration": 20,
                                       "resolution": "4K"})
    assert calls[0]["duration"] == 15 and calls[0]["resolution"] == "1080P"
    assert "已降级" in out and "15 秒" in out


def test_first_frame_mode_ignores_ratio(env, monkeypatch):
    tools, ctx, assets, _ = env
    frame = assets / "frame.png"
    frame.write_bytes(build_png_bytes(64, 64))
    ctx._set_reference_images({"assets": {"frame.png": str(frame)}})
    calls = _install(monkeypatch, tools)
    out = tools.generate_video_frames.invoke(
        {"prompt": "让这张图动起来", "first_frame": "frame.png", "ratio": "9:16"})
    assert calls, out
    assert calls[0]["first_frame"] and calls[0]["ratio"] == ""
    assert "画幅由首帧决定" in out


def test_first_frame_with_audio_degrades_to_reference(env, monkeypatch):
    """AC-37b：首帧+音频互斥时自动降级为参考图+音频，并如实标注已降级。"""
    tools, ctx, assets, _ = env
    frame = assets / "frame.png"
    frame.write_bytes(build_png_bytes(64, 64))
    ctx._set_reference_images({"assets": {"frame.png": str(frame)}})
    calls = _install(monkeypatch, tools)
    out = tools.generate_video_frames.invoke({
        "prompt": "接续上一段并续上音乐", "first_frame": "frame.png",
        "audio_url": "https://example.com/a.mp3", "duration": 3})
    assert calls, out
    assert calls[0]["first_frame"] is None
    assert calls[0]["references"], out
    assert calls[0]["audio_url"] == "https://example.com/a.mp3"
    assert "已降级" in out and "首帧改为参考图" in out


def test_last_frame_dropped_when_audio_present(env, monkeypatch):
    """AC-37c：首尾帧+音频时尾帧无法在参考图模式表达，忽略并在正文如实说明。"""
    tools, ctx, assets, _ = env
    for key in ("a.png", "b.png"):
        (assets / key).write_bytes(build_png_bytes(64, 64))
    ctx._set_reference_images(
        {"assets": {"a.png": str(assets / "a.png"), "b.png": str(assets / "b.png")}})
    calls = _install(monkeypatch, tools)
    out = tools.generate_video_frames.invoke({
        "prompt": "续接", "first_frame": "a.png", "last_frame": "b.png",
        "audio_url": "https://example.com/a.mp3"})
    assert calls, out
    assert calls[0]["first_frame"] is None and calls[0]["last_frame"] is None
    assert len(calls[0]["references"]) == 1
    assert "已忽略尾帧" in out


def test_frame_in_session_temp_resolves_without_asset(env, monkeypatch):
    """提帧产物落在会话临时目录时，首帧引用仍需可解析（不依赖资产根）。"""
    tools, ctx, assets, session_files = env
    frame = session_files / "s1" / "images" / "frames" / "last.png"
    frame.parent.mkdir(parents=True, exist_ok=True)
    frame.write_bytes(build_png_bytes(64, 64))
    calls = _install(monkeypatch, tools)
    out = tools.generate_video_frames.invoke(
        {"prompt": "接续上一段", "first_frame": "images/frames/last.png"})
    assert calls, out
    assert calls[0]["first_frame"]
    assert not (assets / "images").exists()


def test_generation_failure_returns_error_and_no_metadata(env, monkeypatch):
    tools, ctx, _, _ = env
    _install(monkeypatch, tools, gen_exc=tools.client.VideoGenError("模型繁忙"))
    out = tools.generate_video.invoke({"prompt": "一只猫"})
    assert out.startswith("错误") and "模型繁忙" in out
    assert ctx._metadata_list() == []


def test_download_failure_returns_error_and_no_metadata(env, monkeypatch):
    tools, ctx, assets, session_files = env
    _install(monkeypatch, tools, download_exc="错误：视频下载失败：网络异常")
    out = tools.generate_video.invoke({"prompt": "一只猫"})
    assert out.startswith("错误") and "下载失败" in out
    assert ctx._metadata_list() == []
    assert not list((session_files / "s1").rglob("*.mp4"))


def test_guide_mentions_storage_and_audio_rules(env):
    text = env[0].video_gen_guide.invoke({})
    assert "videos/" in text and "临时" in text
    assert "wav" in text and "mp3" in text
    assert "save_video_to_assets" in text
    assert "生成方式选择" in text and "首帧" in text and "互斥" in text
    assert "已有材料优先" in text and "read_file" in text and "剧本" in text
    # ST-15：降级必须如实转述，不得按用户请求值描述结果
    assert "降级与如实汇报" in text and "已降级" in text and "不得" in text
    # ST-17/19/22：未提首帧时一律走参考图，多图不得拆成首帧+尾帧
    assert "判定口诀" in text and "references" in text
    assert "不要拆成「第一张当首帧、其余当参考图」" in text
    # AC-33b：单次时长不得超过音频片段长度，18s 须拆 15s+3s 再合并
    assert "单次生成时长绝对不得超过本次传入的 audio_url 片段长度" in text
    assert "15 秒和 3 秒" in text and "merge_videos" in text
    assert "clip_audio" in text and "clip_video" in text
    assert "extract_video_audio" in text


# ---- 事后落盘（save_video_to_assets） ----

def _make_temp_video(session_files, name="视频-1.mp4"):
    d = session_files / "s1" / "videos"
    d.mkdir(parents=True, exist_ok=True)
    f = d / name
    f.write_bytes(MP4_BYTES)
    return f


def test_save_video_copies_temp_to_assets(env):
    """AC-69：事后落盘只复制临时视频，不重新生成，也不删除临时文件。"""
    tools, ctx, assets, session_files = env
    src = _make_temp_video(session_files)
    out = tools.save_video_to_assets.invoke({"path": "videos/视频-1.mp4"})
    assert out.startswith("已保存到资产：")
    assert "videos/" in out and "来源临时视频" in out
    assert src.exists()
    written = assets / "videos" / "视频-1.mp4"
    assert written.exists() and written.read_bytes() == MP4_BYTES
    ops = ctx._file_ops_list()
    assert ops and ops[0]["path"] == "videos/视频-1.mp4"


def test_save_video_accepts_target_path_and_avoids_overwrite(env):
    """AC-69：可指定资产路径；同名不覆盖，自动追加 (1)。"""
    tools, ctx, assets, session_files = env
    _make_temp_video(session_files)
    tools.save_video_to_assets.invoke({"path": "videos/视频-1.mp4",
                                    "target_path": "clips/cat.mp4"})
    tools.save_video_to_assets.invoke({"path": "videos/视频-1.mp4",
                                    "target_path": "clips/cat.mp4"})
    assert (assets / "clips" / "cat.mp4").exists()
    assert (assets / "clips" / "cat (1).mp4").exists()


def test_save_video_default_target_is_assets_videos(env):
    tools, ctx, assets, session_files = env
    _make_temp_video(session_files)
    tools.save_video_to_assets.invoke({"path": "videos/视频-1.mp4"})
    names = [p.name for p in (assets / "videos").iterdir()]
    assert names == ["视频-1.mp4"]


def test_save_video_accepts_bare_filename(env):
    """只传文件名（如合并产物的显示名）也能保存临时视频。"""
    tools, ctx, assets, session_files = env
    _make_temp_video(session_files, "合并-20261115-140732.mp4")
    out = tools.save_video_to_assets.invoke({"path": "合并-20261115-140732.mp4"})
    assert out.startswith("已保存到资产：")
    assert (assets / "videos" / "合并-20261115-140732.mp4").exists()


def test_save_video_rejects_already_in_assets(env):
    """已在资产目录的视频不再重复落盘。"""
    tools, ctx, assets, _ = env
    p = assets / "videos" / "已有.mp4"
    p.parent.mkdir(parents=True)
    p.write_bytes(MP4_BYTES)
    out = tools.save_video_to_assets.invoke({"path": "videos/已有.mp4"})
    assert out.startswith("错误") and "已在资产目录" in out


@pytest.mark.parametrize("path,needle", [
    ("", "请提供"),
    ("../escape.mp4", "越界"),
    ("videos/gone.mp4", "不存在"),
    ("videos/a.mp3", "仅支持保存 MP4"),
])
def test_save_video_rejects_bad_source(env, path, needle):
    """AC-69：缺路径 / 越界 / 源不存在 / 非 MP4 都直接拒绝。"""
    out = env[0].save_video_to_assets.invoke({"path": path})
    assert out.startswith("错误") and needle in out
