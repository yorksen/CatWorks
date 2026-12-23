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
"""音频/视频资产的落盘、回读、Range 播放、引用解析与视频进度接口测试。

覆盖《视频生成》AC-43~AC-49、AC-55~AC-57、AC-62：
- save/load_session_ext_media：平铺 key 与 videos/ 嵌套 key、会话隔离、非媒体与越界拒绝；
- GET /api/session_ext_media：单段 Range 206 + Accept-Ranges，下载带 Content-Disposition；
- resolve_ref_docs：media-ext / media-asset 只给说明与路径，不按文本读取；
- GET /api/video/progress：按 sid 返回注册表快照，无任务返回 active=false。
"""

from io import BytesIO
from pathlib import Path
import json

import pytest

import sources.webui.api_files as api_files_mod
import sources.webui.api_misc as api_misc_mod
import sources.webui.api_ask as api_ask_mod
import sources.webui.api_pages as api_pages_mod
import sources.webui.api_assets as api_assets_mod
from sources.video import progress
from sources.webui import uploads

MP4 = b"\x00\x00\x00\x18ftypmp42" + b"\x01\x02\x03\x04" * 4
MP3 = b"ID3\x03\x00\x00\x00\x00\x00\x00" + b"\x00" * 8


@pytest.fixture()
def session_env(tmp_path, monkeypatch):
    monkeypatch.setattr(uploads, "SESSION_FILES_DIR", tmp_path / "SessionFiles")

    class Handler(api_files_mod.FilesApiMixin, api_ask_mod.AskApiMixin):
        def __init__(self, path="/"):
            self.path = path
            self.headers = {}
            self.responses = []
            self.wfile = BytesIO()
            self.status = None
            self.headers_sent = {}

        def _send_json(self, obj, status=200):
            self.responses.append((obj, status))

        def send_response(self, status):
            self.status = status

        def send_header(self, key, value):
            self.headers_sent[key] = value

        def end_headers(self):
            pass

        def write(self, data):
            self.wfile.write(data)

    yield uploads, Handler
    progress._JOBS.clear()


# ---- 落盘与回读 ----

def test_save_and_load_flat_media(session_env):
    """AC-43/AC-44：音频附件按内容哈希落盘，可按 sid+key 回读。"""
    uploads_mod, _ = session_env
    key = uploads_mod.save_session_ext_media("s1", "voice.mp3", MP3)
    assert key and key.endswith(".mp3")
    p = uploads_mod.load_session_ext_media("s1", key)
    assert p is not None and p.is_file() and p.read_bytes() == MP3


def test_save_and_load_nested_video_key(session_env):
    """AC-44：临时视频以 videos/<name>.mp4 嵌套 key 回读。"""
    uploads_mod, _ = session_env
    base = uploads_mod.session_ext_dir("s1")
    nested = base / "videos"
    nested.mkdir(parents=True)
    (nested / "视频-1.mp4").write_bytes(MP4)
    p = uploads_mod.load_session_ext_media("s1", "videos/视频-1.mp4")
    assert p is not None and p.read_bytes() == MP4


@pytest.mark.parametrize("key", [
    "videos/../secret.mp4", "../secret.mp4", "/abs/a.mp4",
    "notes.md", "a.exe", "video.tar.gz",
])
def test_load_media_rejects_illegal_or_non_media(session_env, key):
    """AC-45：越界路径与非媒体后缀一律拒绝，绝不按文本读取。"""
    uploads_mod, _ = session_env
    assert uploads_mod.load_session_ext_media("s1", key) is None


def test_media_isolated_by_session(session_env):
    uploads_mod, _ = session_env
    key = uploads_mod.save_session_ext_media("s1", "a.mp4", MP4)
    assert uploads_mod.load_session_ext_media("s2", key) is None


# ---- Range 播放与下载 ----

def _media_get(Handler, qs, headers=None):
    h = Handler(f"/api/session_ext_media?{qs}")
    h.headers = headers or {}
    assert h._route_get_files("/api/session_ext_media") is True
    return h


def test_media_full_response_headers(session_env):
    """AC-56：无 Range 时整文件 200，带 Accept-Ranges 与媒体 MIME。"""
    uploads_mod, Handler = session_env
    key = uploads_mod.save_session_ext_media("s1", "a.mp4", MP4)
    h = _media_get(Handler, f"sid=s1&key={key}")
    assert h.status == 200
    assert h.headers_sent["Content-Type"] == "video/mp4"
    assert h.headers_sent["Accept-Ranges"] == "bytes"
    assert h.headers_sent["Content-Length"] == str(len(MP4))
    assert h.wfile.getvalue() == MP4


def test_media_range_returns_206(session_env):
    """AC-55：单段 Range 返回 206 与正确的 Content-Range。"""
    uploads_mod, Handler = session_env
    key = uploads_mod.save_session_ext_media("s1", "a.mp4", MP4)
    h = _media_get(Handler, f"sid=s1&key={key}", {"Range": "bytes=0-7"})
    assert h.status == 206
    assert h.headers_sent["Content-Range"] == f"bytes 0-7/{len(MP4)}"
    assert h.headers_sent["Content-Length"] == "8"
    assert h.wfile.getvalue() == MP4[:8]


def test_media_suffix_range(session_env):
    """AC-55：bytes=-4 取末尾 4 字节。"""
    uploads_mod, Handler = session_env
    key = uploads_mod.save_session_ext_media("s1", "a.mp4", MP4)
    h = _media_get(Handler, f"sid=s1&key={key}", {"Range": "bytes=-4"})
    assert h.status == 206
    assert h.wfile.getvalue() == MP4[-4:]


def test_media_download_disposition(session_env):
    """AC-57：download=1 时带 UTF-8 文件名附件头。"""
    uploads_mod, Handler = session_env
    key = uploads_mod.save_session_ext_media("s1", "猫.mp4", MP4)
    h = _media_get(Handler, f"sid=s1&key={key}&download=1")
    assert h.status == 200
    disp = h.headers_sent["Content-Disposition"]
    assert disp.startswith("attachment; filename*=UTF-8''")
    assert "%E7%8C%AB" in disp


def test_media_missing_returns_404(session_env):
    uploads_mod, Handler = session_env
    h = _media_get(Handler, "sid=s1&key=videos/gone.mp4")
    assert h.responses[-1][1] == 404


class _PageHandler(api_pages_mod.PageApiMixin):
    def __init__(self, range_header=""):
        self.headers = {"Range": range_header} if range_header else {}
        self.wfile = BytesIO()
        self.status = None
        self.headers_sent = {}

    def send_response(self, status):
        self.status = status

    def send_header(self, key, value):
        self.headers_sent[key] = value

    def end_headers(self):
        pass

    def write(self, data):
        self.wfile.write(data)


def test_asset_media_direct_serving(tmp_path):
    """AC-56：资产视频静态直出 200，MIME 与缓存头正确。"""
    f = tmp_path / "a.mp4"
    f.write_bytes(MP4)
    h = _PageHandler()
    h._serve_asset_media(f)
    assert h.status == 200
    assert h.headers_sent["Content-Type"] == "video/mp4"
    assert h.headers_sent["Accept-Ranges"] == "bytes"
    assert h.wfile.getvalue() == MP4


def test_asset_media_range(tmp_path):
    """AC-55：资产视频同样支持 Range，播放器可拖动。"""
    f = tmp_path / "a.mp4"
    f.write_bytes(MP4)
    h = _PageHandler("bytes=8-15")
    h._serve_asset_media(f)
    assert h.status == 206
    assert h.headers_sent["Content-Range"] == f"bytes 8-15/{len(MP4)}"
    assert h.wfile.getvalue() == MP4[8:16]


# ---- 引用解析 ----

def test_resolve_ref_media_ext(session_env):
    """AC-47：临时视频引用只返回路径与一行说明，不产出正文。"""
    uploads_mod, _ = session_env
    key = uploads_mod.save_session_ext_media("s1", "a.mp4", MP4)
    out = uploads_mod.resolve_ref_docs(
        "s1", [{"name": "a.mp4", "ref": True, "kind": "ext", "key": key}])
    assert out[0]["kind"] == "media-ext" and out[0]["media"] == "video"
    assert out[0]["media_path"].endswith(".mp4")
    assert "无法解析其内容" in out[0]["text"]
    # 说明里必须给出可用的引用方式，避免 LLM 猜路径后误报「找不到文件」
    assert "source" in out[0]["text"] and key in out[0]["text"]


def test_resolve_ref_media_asset(session_env, tmp_path):
    uploads_mod, _ = session_env
    root = tmp_path / "assets"
    (root / "clips").mkdir(parents=True)
    (root / "clips" / "a.mp3").write_bytes(MP3)
    out = uploads_mod.resolve_ref_docs(
        "s1", [{"name": "clips/a.mp3", "ref": True, "kind": "asset"}],
        assets_root=str(root))
    assert out[0]["kind"] == "media-asset" and out[0]["media"] == "audio"
    assert "无法解析其内容" in out[0]["text"]
    assert "source" in out[0]["text"] and "clips/a.mp3" in out[0]["text"]


def test_resolve_ref_media_asset_missing(session_env, tmp_path):
    uploads_mod, _ = session_env
    out = uploads_mod.resolve_ref_docs(
        "s1", [{"name": "gone.mp4", "ref": True, "kind": "asset"}],
        assets_root=str(tmp_path / "none"))
    assert "不存在" in out[0]["text"]


# ---- 视频进度接口 ----

class _MiscHandler(api_misc_mod.MiscApiMixin):
    def __init__(self, path="/"):
        self.path = path
        self.responses = []

    def _send_json(self, obj, status=200):
        self.responses.append((obj, status))

    def send_response(self, code):
        pass

    def send_header(self, key, value):
        pass

    def end_headers(self):
        pass


def test_video_progress_inactive():
    """AC-62：无任务 / 未知会话返回 active=false。"""
    h = _MiscHandler("/api/video/progress?sid=s-none")
    h._route_get_misc("/api/video/progress")
    assert h.responses[-1][0] == {"active": False}


def test_video_progress_active_snapshot():
    job = progress.begin("s1", "generate_video", "wan3.0-video")
    progress.update(job, stage="polling", task_status="RUNNING", elapsed=42)
    h = _MiscHandler("/api/video/progress?sid=s1")
    h._route_get_misc("/api/video/progress")
    snap = h.responses[-1][0]
    assert snap["active"] is True and snap["stage"] == "polling"
    assert snap["elapsed"] == 42
    progress.finish(job)
    h2 = _MiscHandler("/api/video/progress?sid=s1")
    h2._route_get_misc("/api/video/progress")
    assert h2.responses[-1][0] == {"active": False}


def test_video_progress_key_namespace_isolated():
    """AC-42：key 参数读独立命名空间，资产面板合并进度不覆盖聊天里的任务。"""
    chat = progress.begin("s1", "grade_video", "ffmpeg")
    progress.update(chat, stage="encoding", percent=55)
    asset = progress.begin("s1#assets", "merge_videos", "ffmpeg")
    progress.update(asset, stage="encoding", percent=12)
    h = _MiscHandler("/api/video/progress?key=s1%23assets")
    h._route_get_misc("/api/video/progress")
    snap = h.responses[-1][0]
    assert snap["active"] is True and snap["tool"] == "merge_videos"
    assert snap["stage"] == "encoding" and snap["percent"] == 12
    # 聊天侧按 sid 读取，仍是原任务
    h2 = _MiscHandler("/api/video/progress?sid=s1")
    h2._route_get_misc("/api/video/progress")
    assert h2.responses[-1][0]["tool"] == "grade_video"
    progress.finish(chat)
    progress.finish(asset)


# ---- 资产面板合并视频进度 ----

def test_assets_merge_publishes_progress(tmp_path, monkeypatch):
    """AC-42：合并登记 "<sid>#assets" 进度、百分比夹取到 99、结束即清空。"""
    root = tmp_path / "assets"
    root.mkdir()
    for name in ("01.mp4", "02.mp4"):
        (root / name).write_bytes(MP4)
    monkeypatch.setattr(api_assets_mod, "_assets_root", lambda sid: root)
    seen = []

    def fake_merge(paths, out_path, on_percent=None):
        assert on_percent is not None
        on_percent(40.0)
        seen.append(progress.snapshot("s1#assets"))
        on_percent(150.0)  # 越界值夹到 99，避免进度条溢出
        seen.append(progress.snapshot("s1#assets"))
        Path(out_path).write_bytes(MP4)
        return False, None

    monkeypatch.setattr(api_assets_mod, "merge_local_videos", fake_merge)

    class Handler(api_assets_mod.AssetsApiMixin):
        def __init__(self):
            self.responses = []

        def _send_json(self, obj, status=200):
            self.responses.append((obj, status))

    body = json.dumps({"sid": "s1", "paths": ["01.mp4", "02.mp4"]}).encode()
    h = Handler()
    assert h._route_media_batch("/api/assets/merge_videos", body) is True
    assert seen[0]["active"] is True and seen[0]["tool"] == "merge_videos"
    assert seen[0]["stage"] == "encoding" and seen[0]["percent"] == 40.0
    assert seen[1]["percent"] == 99.0
    assert progress.snapshot("s1#assets") == {"active": False}
    assert h.responses[-1][0]["ok"] is True
    progress._JOBS.clear()
