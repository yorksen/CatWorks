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
"""webui.api_misc 接口契约测试。

覆盖重建管理路由：
- GET /api/rebuild/status
- POST /api/rebuild
- POST /api/rebuild/stop（per-file 停止）
- POST /api/knowledge_base/clean（running_count 阻塞）
- 404 兜底
"""

import json

import pytest

from sources.webui import api_misc as mod


class Handler(mod.MiscApiMixin):
    def __init__(self, path="/"):
        self.path = path
        self.responses = []
        self.status = None
        self.headers_sent = []

    def _send_json(self, obj, status=200):
        self.responses.append((obj, status))

    def send_response(self, code):
        self.status = code

    def send_header(self, key, value):
        self.headers_sent.append((key, value))

    def end_headers(self):
        pass


@pytest.fixture()
def misc_mocks(monkeypatch):
    """mock doc_rebuilder / pipeline / doc_deleter。"""
    fake_status = {
        "running_count": 0, "total": 0, "queued": 0, "running": 0,
        "done": 0, "failed": 0, "stopped": 0, "files": {},
    }
    started = []
    stopped_calls = []

    def fake_get_status():
        return dict(fake_status)

    def fake_start_rebuild(files):
        started.append(files)
        return True, "已开始重建 0 个文件"

    def fake_request_stop(files=None):
        stopped_calls.append(files)
        if files is None:
            return {"stopped": ["a.md", "b.md"], "not_found": []}
        return {"stopped": list(files), "not_found": []}

    monkeypatch.setattr(mod.doc_rebuilder, "get_status", fake_get_status)
    monkeypatch.setattr(mod.doc_rebuilder, "start_rebuild", fake_start_rebuild)
    monkeypatch.setattr(mod.doc_rebuilder, "request_stop", fake_request_stop)
    return {"status": fake_status, "started": started, "stopped": stopped_calls}


# ---- GET /api/rebuild/status ----

def test_get_rebuild_status(misc_mocks):
    """GET /api/rebuild/status 返回当前状态快照（per-file + totals）。"""
    misc_mocks["status"]["running_count"] = 1
    misc_mocks["status"]["files"] = {
        "a.md": {"status": "running", "detail": "", "started_at": None, "finished_at": None},
    }
    h = Handler("/api/rebuild/status")
    assert h._route_get_misc("/api/rebuild/status") is True
    obj, status = h.responses[-1]
    assert status == 200
    assert obj["running_count"] == 1
    assert "a.md" in obj["files"]


def test_get_unknown_returns_404(misc_mocks):
    """未匹配 GET 路径返回 404。"""
    h = Handler("/api/other")
    assert h._route_get_misc("/api/other") is True
    assert h.status == 404


# ---- POST /api/rebuild ----

def test_post_rebuild(misc_mocks):
    """POST /api/rebuild 启动重建任务。"""
    h = Handler()
    body = json.dumps({"files": ["a.md", "b.md"]}).encode("utf-8")
    h._route_post_misc("/api/rebuild", body)
    obj, status = h.responses[-1]
    assert status == 200
    assert obj["ok"] is True
    assert misc_mocks["started"][0] == ["a.md", "b.md"]


def test_post_rebuild_invalid_body(misc_mocks):
    """请求体非 JSON 时按空列表处理。"""
    h = Handler()
    h._route_post_misc("/api/rebuild", b"bad-json")
    obj = h.responses[-1][0]
    assert obj["ok"] is True


# ---- POST /api/rebuild/stop（per-file 停止）----

def test_post_rebuild_stop_global(misc_mocks):
    """POST /api/rebuild/stop 无参数 → 全局停止。"""
    h = Handler()
    h._route_post_misc("/api/rebuild/stop", b"")
    obj = h.responses[-1][0]
    assert obj["ok"] is True
    assert obj["stopped"] == ["a.md", "b.md"]
    assert misc_mocks["stopped"][0] is None  # files=None → 全局


def test_post_rebuild_stop_targeted(misc_mocks):
    """POST /api/rebuild/stop 指定 files → 仅停止这些文件。"""
    h = Handler()
    body = json.dumps({"files": ["a.md"]}).encode("utf-8")
    h._route_post_misc("/api/rebuild/stop", body)
    obj = h.responses[-1][0]
    assert obj["stopped"] == ["a.md"]
    assert misc_mocks["stopped"][0] == ["a.md"]


# ---- POST /api/knowledge_base/clean ----

def test_post_kb_clean_success(misc_mocks, monkeypatch):
    """POST /api/knowledge_base/clean 成功返回删除文件数。"""
    monkeypatch.setattr(mod.doc_rebuilder, "get_status",
                        lambda: {"running_count": 0, "files": {}})
    monkeypatch.setattr(mod.pipeline, "clean_wiki", lambda assume_yes: True)
    monkeypatch.setattr(mod.doc_deleter, "_delete_lock", __import__('threading').Lock())
    monkeypatch.setattr(mod.doc_deleter, "_invalidate_runtime_caches", lambda: None)

    h = Handler()
    body = json.dumps({}).encode("utf-8")
    h._route_post_misc("/api/knowledge_base/clean", body)
    obj = h.responses[-1][0]
    assert obj["ok"] is True
    assert "已清空知识库" in obj["message"]


def test_post_kb_clean_running_rejected(misc_mocks, monkeypatch):
    """重建进行中时拒绝清空知识库请求（running_count > 0）。"""
    monkeypatch.setattr(mod.doc_rebuilder, "get_status",
                        lambda: {"running_count": 2, "files": {}})
    h = Handler()
    h._route_post_misc("/api/knowledge_base/clean", b"")
    obj, status = h.responses[-1]
    assert status == 409
    assert obj["ok"] is False


def test_post_kb_clean_failure(misc_mocks, monkeypatch):
    """clean_wiki 返回 False 时返回 500。"""
    monkeypatch.setattr(mod.doc_rebuilder, "get_status",
                        lambda: {"running_count": 0, "files": {}})
    monkeypatch.setattr(mod.pipeline, "clean_wiki", lambda assume_yes: False)
    monkeypatch.setattr(mod.doc_deleter, "_delete_lock", __import__('threading').Lock())
    monkeypatch.setattr(mod.doc_deleter, "_invalidate_runtime_caches", lambda: None)

    h = Handler()
    h._route_post_misc("/api/knowledge_base/clean", b"")
    obj, status = h.responses[-1]
    assert status == 500
    assert obj["ok"] is False


def test_post_kb_clean_exception(misc_mocks, monkeypatch):
    """clean_wiki 抛异常时返回 500 错误信息。"""
    monkeypatch.setattr(mod.doc_rebuilder, "get_status",
                        lambda: {"running_count": 0, "files": {}})
    monkeypatch.setattr(mod.pipeline, "clean_wiki",
                        lambda assume_yes: (_ for _ in ()).throw(RuntimeError("disk error")))
    monkeypatch.setattr(mod.doc_deleter, "_delete_lock", __import__('threading').Lock())
    monkeypatch.setattr(mod.doc_deleter, "_invalidate_runtime_caches", lambda: None)

    h = Handler()
    h._route_post_misc("/api/knowledge_base/clean", b"")
    obj, status = h.responses[-1]
    assert status == 500
    assert "disk error" in obj["error"]


def test_post_unknown_returns_404(misc_mocks):
    """未匹配 POST 路径返回 404。"""
    h = Handler()
    h._route_post_misc("/api/other", b"{}")
    assert h.status == 404


# ---- POST /api/system/reveal ----

import sys as _sys_mod

from pathlib import Path


def test_reveal_macos_single_dir_success(monkeypatch, tmp_path):
    """macOS：同一父目录下多个文件 → 一次 open -R 全部传入。"""
    root = tmp_path / "assets"; root.mkdir()
    sub = root / "docs"
    sub.mkdir(parents=True)
    f1 = sub / "a.md"; f1.write_text("x")
    f2 = sub / "b.md"; f2.write_text("y")

    monkeypatch.setattr(mod, "_assets_root", lambda sid: root)
    monkeypatch.setattr(_sys_mod, "platform", "darwin")
    calls = []
    monkeypatch.setattr(mod.subprocess, "run",
                        lambda args, **kw: calls.append(args))

    h = Handler()
    body = json.dumps({
        "sid": "s1",
        "paths": ["docs/a.md", "docs/b.md"],
    }).encode("utf-8")
    h._route_post_misc("/api/system/reveal", body)
    obj, status = h.responses[-1]
    assert status == 200
    assert obj["ok"] is True
    assert obj["groups"] == 1

    assert len(calls) == 1
    assert calls[0][:2] == ["open", "-R"]
    assert str(f1.resolve()) in calls[0]
    assert str(f2.resolve()) in calls[0]


def test_reveal_macos_cross_dirs_grouped(monkeypatch, tmp_path):
    """macOS：跨父目录 → 按父目录分组，每组一次 open -R。"""
    root = tmp_path / "assets"; root.mkdir()
    d1 = root / "docs"; d1.mkdir()
    d2 = root / "images"; d2.mkdir()
    f1 = d1 / "a.md"; f1.write_text("x")
    f2 = d2 / "img.png"; f2.write_text("y")

    monkeypatch.setattr(mod, "_assets_root", lambda sid: root)
    monkeypatch.setattr(_sys_mod, "platform", "darwin")
    calls = []
    monkeypatch.setattr(mod.subprocess, "run",
                        lambda args, **kw: calls.append(args))

    h = Handler()
    body = json.dumps({
        "sid": "s1",
        "paths": ["docs/a.md", "images/img.png"],
    }).encode("utf-8")
    h._route_post_misc("/api/system/reveal", body)
    obj = h.responses[-1][0]
    assert obj["ok"] is True
    assert obj["groups"] == 2

    assert len(calls) == 2
    for args in calls:
        assert args[:2] == ["open", "-R"]


def test_reveal_windows_grouped_once_per_parent(monkeypatch, tmp_path):
    """Windows：同一父目录多个文件 → 只开一次 explorer /select,（组内首个高亮）。"""
    root = tmp_path / "assets"; root.mkdir()
    sub = root / "docs"; sub.mkdir()
    f1 = sub / "a.md"; f1.write_text("x")
    f2 = sub / "b.md"; f2.write_text("y")

    monkeypatch.setattr(mod, "_assets_root", lambda sid: root)
    monkeypatch.setattr(_sys_mod, "platform", "win32")
    calls = []
    monkeypatch.setattr(mod.subprocess, "run",
                        lambda args, **kw: calls.append(args))

    h = Handler()
    body = json.dumps({
        "sid": "s1",
        "paths": ["docs/a.md", "docs/b.md"],
    }).encode("utf-8")
    h._route_post_misc("/api/system/reveal", body)
    obj = h.responses[-1][0]
    assert obj["ok"] is True
    assert obj["groups"] == 1

    assert len(calls) == 1
    assert calls[0][0] == "explorer"
    assert calls[0][1].startswith("/select,")
    # 组内仅首个（a.md）被 /select, 高亮
    assert "/select," + str(f1.resolve()) == calls[0][1]


def test_reveal_session_not_found(monkeypatch):
    """会话不存在 → 404。"""
    monkeypatch.setattr(mod, "_assets_root", lambda sid: None)

    h = Handler()
    body = json.dumps({"sid": "no-such", "paths": ["a.md"]}).encode("utf-8")
    h._route_post_misc("/api/system/reveal", body)
    obj, status = h.responses[-1]
    assert status == 404
    assert obj["ok"] is False


def test_reveal_missing_params():
    """参数不完整 → 400。"""
    h = Handler()
    # 无 sid
    h._route_post_misc("/api/system/reveal",
                       json.dumps({"paths": ["a.md"]}).encode("utf-8"))
    assert h.responses[-1][1] == 400

    h = Handler()
    # 无 paths
    h._route_post_misc("/api/system/reveal",
                       json.dumps({"sid": "s1", "paths": []}).encode("utf-8"))
    assert h.responses[-1][1] == 400


def test_reveal_no_valid_paths(monkeypatch, tmp_path):
    """全部路径越界或不存在 → 400。"""
    root = tmp_path / "assets"; root.mkdir()
    monkeypatch.setattr(mod, "_assets_root", lambda sid: root)

    h = Handler()
    body = json.dumps({
        "sid": "s1",
        "paths": ["../etc/passwd", "nonexistent.md"],
    }).encode("utf-8")
    h._route_post_misc("/api/system/reveal", body)
    obj, status = h.responses[-1]
    assert status == 400
    assert obj["ok"] is False
    assert "无有效路径" in obj["error"]


def test_reveal_invalid_body():
    """请求体非 JSON → 400。"""
    h = Handler()
    h._route_post_misc("/api/system/reveal", b"not-json")
    obj, status = h.responses[-1]
    assert status == 400
    assert "格式错误" in obj["error"]


def test_reveal_unsupported_platform(monkeypatch, tmp_path):
    """非 macOS/Windows 平台 → 400。"""
    root = tmp_path / "assets"; root.mkdir()
    f = root / "a.md"; f.write_text("x")
    monkeypatch.setattr(mod, "_assets_root", lambda sid: root)
    monkeypatch.setattr(_sys_mod, "platform", "linux")

    h = Handler()
    body = json.dumps({"sid": "s1", "paths": ["a.md"]}).encode("utf-8")
    h._route_post_misc("/api/system/reveal", body)
    obj, status = h.responses[-1]
    assert status == 400
    assert "不支持" in obj["error"]


# ---- POST /api/system/open_session_dir ----


def _setup_open_dir(monkeypatch, tmp_path, platform):
    """mock 会话存在性与会话临时目录，返回（临时目录, subprocess 调用记录）。"""
    temp = tmp_path / "SessionFiles" / "s1"
    temp.mkdir(parents=True)
    monkeypatch.setattr(mod, "session_exists", lambda sid: sid == "s1")
    monkeypatch.setattr(mod, "session_temp_root",
                        lambda sid: (temp, None) if sid == "s1" else (None, "错误：不可用"))
    monkeypatch.setattr(_sys_mod, "platform", platform)
    calls = []
    monkeypatch.setattr(mod.subprocess, "run",
                        lambda args, **kw: calls.append((args, kw)))
    return temp, calls


def test_open_session_dir_macos(monkeypatch, tmp_path):
    """macOS：open <会话临时目录>（打开目录本身，而非 reveal 选中）。"""
    temp, calls = _setup_open_dir(monkeypatch, tmp_path, "darwin")

    h = Handler()
    h._route_post_misc("/api/system/open_session_dir",
                       json.dumps({"sid": "s1"}).encode("utf-8"))
    obj, status = h.responses[-1]
    assert status == 200
    assert obj["ok"] is True

    assert len(calls) == 1
    assert calls[0][0] == ["open", str(temp)]
    assert "-R" not in calls[0][0]


def test_open_session_dir_windows(monkeypatch, tmp_path):
    """Windows：explorer <会话临时目录>，shell=True。"""
    temp, calls = _setup_open_dir(monkeypatch, tmp_path, "win32")

    h = Handler()
    h._route_post_misc("/api/system/open_session_dir",
                       json.dumps({"sid": "s1"}).encode("utf-8"))
    obj, status = h.responses[-1]
    assert status == 200
    assert obj["ok"] is True

    assert len(calls) == 1
    assert calls[0][0] == ["explorer", str(temp)]
    assert calls[0][1].get("shell") is True


def test_open_session_dir_missing_sid(monkeypatch, tmp_path):
    """缺少 sid → 400。"""
    _setup_open_dir(monkeypatch, tmp_path, "darwin")
    h = Handler()
    h._route_post_misc("/api/system/open_session_dir",
                       json.dumps({}).encode("utf-8"))
    obj, status = h.responses[-1]
    assert status == 400
    assert obj["ok"] is False


def test_open_session_dir_session_not_found(monkeypatch, tmp_path):
    """会话不存在 → 404，且不执行系统命令。"""
    _temp, calls = _setup_open_dir(monkeypatch, tmp_path, "darwin")
    h = Handler()
    h._route_post_misc("/api/system/open_session_dir",
                       json.dumps({"sid": "no-such"}).encode("utf-8"))
    obj, status = h.responses[-1]
    assert status == 404
    assert obj["ok"] is False
    assert calls == []


def test_open_session_dir_temp_unavailable(monkeypatch, tmp_path):
    """临时目录创建失败 → 400 并透出错误文案。"""
    _setup_open_dir(monkeypatch, tmp_path, "darwin")
    monkeypatch.setattr(mod, "session_temp_root", lambda sid: (None, "错误：创建失败"))
    h = Handler()
    h._route_post_misc("/api/system/open_session_dir",
                       json.dumps({"sid": "s1"}).encode("utf-8"))
    obj, status = h.responses[-1]
    assert status == 400
    assert "创建失败" in obj["error"]


def test_open_session_dir_unsupported_platform(monkeypatch, tmp_path):
    """非 macOS/Windows 平台 → 400。"""
    _setup_open_dir(monkeypatch, tmp_path, "linux")
    h = Handler()
    h._route_post_misc("/api/system/open_session_dir",
                       json.dumps({"sid": "s1"}).encode("utf-8"))
    obj, status = h.responses[-1]
    assert status == 400
    assert "不支持" in obj["error"]


def test_open_session_dir_invalid_body():
    """请求体非 JSON → 400。"""
    h = Handler()
    h._route_post_misc("/api/system/open_session_dir", b"not-json")
    obj, status = h.responses[-1]
    assert status == 400
    assert "格式错误" in obj["error"]


def test_reveal_target_is_directory(monkeypatch, tmp_path):
    """reveal 目标本身就是目录：Path.parent 正确参与分组 key，且目录本身参与 reveal。"""
    root = tmp_path / "assets"; root.mkdir()
    sub = root / "docs"; sub.mkdir()
    monkeypatch.setattr(mod, "_assets_root", lambda sid: root)
    monkeypatch.setattr(_sys_mod, "platform", "darwin")
    calls = []
    monkeypatch.setattr(mod.subprocess, "run",
                        lambda args, **kw: calls.append(args))

    h = Handler()
    # 直接 reveal 子目录 docs/ —— 其 parent 是 root
    body = json.dumps({"sid": "s1", "paths": ["docs"]}).encode("utf-8")
    h._route_post_misc("/api/system/reveal", body)
    obj = h.responses[-1][0]
    assert obj["ok"] is True
    assert obj["groups"] == 1

    # 分组 key 是 root（docs 的 parent）
    assert len(calls) == 1
    assert str(sub.resolve()) in calls[0]


def test_reveal_root_directory(monkeypatch, tmp_path):
    """reveal 根目录（rel=""）：open -R 传入根目录绝对路径。"""
    root = tmp_path / "assets"; root.mkdir()
    monkeypatch.setattr(mod, "_assets_root", lambda sid: root)
    monkeypatch.setattr(_sys_mod, "platform", "darwin")
    calls = []
    monkeypatch.setattr(mod.subprocess, "run",
                        lambda args, **kw: calls.append(args))

    h = Handler()
    # 空字符串 = 根目录
    body = json.dumps({"sid": "s1", "paths": [""]}).encode("utf-8")
    h._route_post_misc("/api/system/reveal", body)
    obj, status = h.responses[-1]
    assert status == 200
    assert obj["ok"] is True
    assert obj["groups"] == 1

    assert len(calls) == 1
    assert calls[0][:2] == ["open", "-R"]
    assert str(root.resolve()) in calls[0]
