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
