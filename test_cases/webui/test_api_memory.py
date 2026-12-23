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
"""长期记忆固定路径接口、整理回退、清空与并发版本校验。"""

import json
import os

import pytest

from sources.core import memory_formatter, memory_store
from sources.webui import api_memory as mod


class Handler(mod.MemoryApiMixin):
    def __init__(self):
        self.responses = []

    def _send_json(self, obj, status=200):
        self.responses.append((obj, status))


@pytest.fixture()
def memory_api_env(tmp_path, monkeypatch):
    monkeypatch.setattr(memory_store, "MEMORY_DIR", tmp_path / "Memory")
    monkeypatch.setattr(
        memory_store, "SESSION_MEMORY_DIR", tmp_path / "Memory" / "sessions")
    return tmp_path


def _put(path, content, mtime=None, include_mtime=True):
    body = {"content": content}
    if include_mtime:
        body["mtime_ns"] = mtime
    h = Handler()
    assert h._route_put_memory(path, json.dumps(body).encode("utf-8")) is True
    return h.responses[-1]


def test_get_creates_skeleton_and_put_uses_formatted_text(memory_api_env, monkeypatch):
    h = Handler()
    assert h._route_get_memory("/api/memory/global") is True
    obj, status = h.responses[-1]
    assert status == 200 and obj["ok"] is True
    assert "# 全局记忆" in obj["content"]
    # mtime 以字符串返回：纳秒时间戳超出 JS 安全整数，走数字会丢精度导致保存永远 409。
    assert isinstance(obj["mtime_ns"], str)

    monkeypatch.setattr(
        memory_formatter, "format_memory", lambda text, scope: ("# 全局记忆\n- 整理后\n", True))
    obj, status = _put("/api/memory/global", "散文", obj["mtime_ns"])
    assert status == 200 and obj["formatted"] is True
    assert obj["content"] == "# 全局记忆\n- 整理后\n"
    assert memory_store.read_file("global", max_bytes=None) == obj["content"]


def test_put_falls_back_to_original_and_session_clear_keeps_empty_file(
        memory_api_env, monkeypatch):
    monkeypatch.setattr(
        memory_formatter, "format_memory", lambda text, scope: (text, False))
    original = "任意标题\n- 用户原文\n表格|内容\n"
    obj, status = _put("/api/memory/sessions/sid-1", original, None)
    assert status == 200 and obj["formatted"] is False
    assert obj["content"] == original

    h = Handler()
    assert h._route_post_memory("/api/memory/sessions/sid-1/clear", b"") is True
    cleared, status = h.responses[-1]
    assert status == 200 and cleared["content"] == ""
    path = memory_store.memory_path("session", "sid-1")
    assert path.is_file() and path.read_text(encoding="utf-8") == ""


def _stamp(path, mtime_ns):
    """把文件 mtime 显式改成指定值，并回读实际生效值。

    连续两次真实写入可能落在同一时间戳刻度（网络共享盘尤甚），版本号因此不变，
    靠真实时钟无法稳定构造“过期版本”与“整理期间被改写”两种冲突，故此处显式造值。
    """
    os.utime(path, ns=(mtime_ns, mtime_ns))
    return path.stat().st_mtime_ns


def test_put_rejects_stale_mtime_and_changes_during_format(memory_api_env, monkeypatch):
    path = memory_store.memory_path("global")
    day_ns = 24 * 3600 * 10**9

    memory_store.write_text("global", "newer")
    stale_ns = _stamp(path, 1_700_000_000 * 10**9)
    current_ns = _stamp(path, stale_ns + day_ns)
    assert stale_ns != current_ns

    obj, status = _put("/api/memory/global", "draft", stale_ns)
    assert status == 409
    assert memory_store.read_file("global", max_bytes=None) == "newer"

    later_ns = current_ns + day_ns

    def concurrent_format(text, scope):
        memory_store.write_text("global", "automatic write")
        _stamp(path, later_ns)
        return "formatted draft", True

    monkeypatch.setattr(memory_formatter, "format_memory", concurrent_format)
    obj, status = _put("/api/memory/global", "draft", current_ns)
    assert status == 409
    assert memory_store.read_file("global", max_bytes=None) == "automatic write"


def test_put_recreates_externally_deleted_file(memory_api_env, monkeypatch):
    memory_store.write_text("global", "old")
    old_mtime = memory_store.snapshot("global", max_bytes=None).mtime_ns
    memory_store.memory_path("global").unlink()
    monkeypatch.setattr(
        memory_formatter, "format_memory", lambda text, scope: (text, False))
    obj, status = _put("/api/memory/global", "recreated", old_mtime)
    assert status == 200
    assert memory_store.read_file("global", max_bytes=None) == "recreated"

    before = memory_store.snapshot("global", max_bytes=None).mtime_ns

    def delete_during_format(text, scope):
        memory_store.memory_path("global").unlink()
        return text + " after delete", True

    monkeypatch.setattr(memory_formatter, "format_memory", delete_during_format)
    obj, status = _put("/api/memory/global", "recreated", before)
    assert status == 200
    assert memory_store.read_file("global", max_bytes=None) == "recreated after delete"


def test_invalid_routes_and_payloads_never_resolve_arbitrary_paths(memory_api_env):
    h = Handler()
    for path in (
        "/api/memory/sessions/../global", "/api/memory/sessions/%2e%2e",
        "/api/memory/sessions/__nosession__", "/api/memory/other",
    ):
        assert h._route_get_memory(path) is False
        assert h._route_put_memory(path, b"{}") is False
    obj, status = _put("/api/memory/global", "x", "not-a-number")
    assert status == 400
    h = Handler()
    assert h._route_put_memory(
        "/api/memory/global", json.dumps({"content": 123}).encode("utf-8")) is True
    assert h.responses[-1][1] == 400


def test_clear_global_memory_keeps_empty_file(memory_api_env):
    memory_store.write_text("global", "- 用户不喜欢吃辣\n")
    h = Handler()
    assert h._route_post_memory("/api/memory/global/clear", b"") is True
    obj, status = h.responses[-1]
    assert status == 200 and obj["ok"] is True
    assert obj["scope"] == "global" and obj["content"] == ""
    assert isinstance(obj["mtime_ns"], str)
    path = memory_store.memory_path("global")
    assert path.is_file() and path.read_text(encoding="utf-8") == ""
