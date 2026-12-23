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
"""webui.api_editor 接口契约测试。

用最小 Handler 替身（仅 self.path 与 _send_json）直接调用
``EditorApiMixin._route_get_editor`` / ``_route_post_editor``，
并 monkeypatch 资产目录解析函数，隔离真实会话存储。

覆盖：路由分发、session_id 校验、open/editing/dirty/save/close/discard 契约、
路径越界与会话不存在、返回结构（pending/external/current/dirty_paths）。
"""

import json

import pytest


@pytest.fixture()
def api_env(monkeypatch, tmp_path, editor_state_module):
    """返回 (api_editor 模块, 资产根目录, Handler 替身类)。"""
    import sources.webui.api_editor as mod

    root = tmp_path / "assets"
    root.mkdir()

    def fake_assets_root(sid):
        return root if sid == "s1" else None      # 其余会话视为不存在

    def fake_safe_assets_path(r, rel):
        rel = (rel or "").strip().strip("/")
        target = (r / rel).resolve()
        try:
            target.relative_to(r.resolve())
        except ValueError:
            return None
        return target

    monkeypatch.setattr(mod, "_assets_root", fake_assets_root)
    monkeypatch.setattr(mod, "_safe_assets_path", fake_safe_assets_path)

    class Handler(mod.EditorApiMixin):
        def __init__(self, path="/"):
            self.path = path
            self.responses = []

        def _send_json(self, obj, status=200):
            self.responses.append((obj, status))

    return mod, root, Handler


def _post(h, action, payload):
    """调用 POST 路由；payload 为 dict（自动编码）或 bytes。"""
    body = payload if isinstance(payload, bytes) else json.dumps(payload).encode("utf-8")
    return h._route_post_editor("/api/editor/" + action, body)


# ---------------------------------------------------------------- GET

def test_get_poll_requires_session_id(api_env):
    _, _, Handler = api_env
    h = Handler("/api/editor/poll")
    assert h._route_get_editor("/api/editor/poll") is True
    obj, status = h.responses[-1]
    assert status == 400 and obj["ok"] is False


def test_get_poll_returns_full_state(api_env):
    mod, root, Handler = api_env
    es = mod.editor_state.EditorState
    f = root / "a.md"
    f.write_text("x", encoding="utf-8")
    es.set_current("s1", "a.md", "a.md", True, f)
    es.mark_dirty("s1", "a.md", "编辑", f)
    es.set_pending("s1", "a.md", "编辑")

    h = Handler("/api/editor/poll?session_id=s1")
    assert h._route_get_editor("/api/editor/poll") is True
    obj, status = h.responses[-1]

    assert status == 200 and obj["ok"] is True
    assert obj["current"] == {
        "path": "a.md", "filename": "a.md", "editing": True, "dirty": True,
    }
    assert obj["pending"] == {"path": "a.md", "content": "编辑"}
    assert obj["dirty_paths"] == ["a.md"]
    assert obj["dirty_sessions"] == ["s1"]
    assert obj["external"] == {"path": "a.md", "changed": False, "editing": True}


def test_get_poll_pops_pending_once(api_env):
    mod, _, Handler = api_env
    es = mod.editor_state.EditorState
    es.set_pending("s1", "a.md", "内容")

    h1 = Handler("/api/editor/poll?session_id=s1")
    h1._route_get_editor("/api/editor/poll")
    assert h1.responses[-1][0]["pending"] == {"path": "a.md", "content": "内容"}

    h2 = Handler("/api/editor/poll?session_id=s1")
    h2._route_get_editor("/api/editor/poll")
    assert h2.responses[-1][0]["pending"] is None


def test_get_dirty_sessions(api_env):
    mod, root, Handler = api_env
    mod.editor_state.EditorState.mark_dirty("s9", "z.md", "c", root / "z.md")

    h = Handler("/api/editor/dirty_sessions")
    assert h._route_get_editor("/api/editor/dirty_sessions") is True
    obj, status = h.responses[-1]
    assert status == 200 and obj == {"ok": True, "sessions": ["s9"]}


def test_get_unknown_path_is_not_handled(api_env):
    _, _, Handler = api_env
    h = Handler("/api/other")
    assert h._route_get_editor("/api/other") is False
    assert h.responses == []


# ---------------------------------------------------------------- POST: open

def test_post_open_registers_file(api_env):
    mod, root, Handler = api_env
    es = mod.editor_state.EditorState
    (root / "a.md").write_text("disk", encoding="utf-8")

    h = Handler()
    assert _post(h, "open", {"session_id": "s1", "path": "a.md"}) is True
    obj, status = h.responses[-1]
    assert status == 200 and obj == {"ok": True, "dirty": False, "content": None}
    cur = es.get_current("s1")
    assert cur["path"] == "a.md" and cur["editing"] is False


def test_post_open_returns_dirty_content(api_env):
    mod, root, Handler = api_env
    es = mod.editor_state.EditorState
    (root / "a.md").write_text("disk", encoding="utf-8")
    es.mark_dirty("s1", "a.md", "内存版", root / "a.md")

    h = Handler()
    _post(h, "open", {"session_id": "s1", "path": "a.md"})
    obj, _ = h.responses[-1]
    assert obj["dirty"] is True and obj["content"] == "内存版"


def test_post_open_unknown_session(api_env):
    _, _, Handler = api_env
    h = Handler()
    _post(h, "open", {"session_id": "nope", "path": "a.md"})
    obj, status = h.responses[-1]
    assert status == 404 and obj["ok"] is False


def test_post_open_illegal_path(api_env):
    _, _, Handler = api_env
    h = Handler()
    _post(h, "open", {"session_id": "s1", "path": "../evil.md"})
    obj, status = h.responses[-1]
    assert status == 400 and obj["ok"] is False


# ---------------------------------------------------------------- POST: editing / dirty

def test_post_editing_toggles_flag(api_env):
    mod, root, Handler = api_env
    es = mod.editor_state.EditorState
    es.set_current("s1", "a.md", "a.md", False, root / "a.md")

    h = Handler()
    assert _post(h, "editing", {"session_id": "s1", "editing": True}) is True
    assert h.responses[-1] == ({"ok": True}, 200)
    assert es.get_current("s1")["editing"] is True


def test_post_dirty_reports_content_and_version(api_env):
    mod, root, Handler = api_env
    es = mod.editor_state.EditorState
    (root / "a.md").write_text("d", encoding="utf-8")

    h = Handler()
    assert _post(h, "dirty", {"session_id": "s1", "path": "a.md", "content": "改"}) is True
    obj, status = h.responses[-1]
    assert status == 200 and obj == {"ok": True, "version": 1}
    assert es.get_dirty("s1", "a.md") == "改"


def test_post_dirty_bad_params(api_env):
    _, _, Handler = api_env
    h = Handler()
    _post(h, "dirty", {"session_id": "s1", "path": "a.md"})      # 缺 content
    assert h.responses[-1][1] == 400


def test_post_dirty_illegal_path(api_env):
    _, _, Handler = api_env
    h = Handler()
    _post(h, "dirty", {"session_id": "s1", "path": "../x.md", "content": "c"})
    assert h.responses[-1][1] == 400


# ---------------------------------------------------------------- POST: save / close / discard

def test_post_save_writes_disk(api_env):
    mod, root, Handler = api_env
    es = mod.editor_state.EditorState
    f = root / "a.md"
    f.write_text("old", encoding="utf-8")
    es.set_current("s1", "a.md", "a.md", True, f)
    es.mark_dirty("s1", "a.md", "new", f)

    h = Handler()
    _post(h, "save", {"session_id": "s1", "path": "a.md", "content": "editbox"})
    obj, status = h.responses[-1]
    assert status == 200 and obj["ok"] is True and obj["saved"] is True
    assert f.read_text(encoding="utf-8") == "editbox"
    assert es.get_dirty("s1", "a.md") is None


def test_post_save_without_dirty(api_env):
    mod, root, Handler = api_env
    es = mod.editor_state.EditorState
    es.set_current("s1", "a.md", "a.md", True, root / "a.md")

    h = Handler()
    _post(h, "save", {"session_id": "s1", "path": "a.md"})
    obj, status = h.responses[-1]
    assert status == 200 and obj["ok"] is True and obj["saved"] is False


def test_post_save_reverted_content_clears_dirty(api_env):
    """改了又改回原样：dirty 已上报（星号已亮），完成时内容与磁盘一致，
    后端不写盘但必须清除标记；随后 poll 不得再出现 dirty_paths（spec §3.8）。"""
    mod, root, Handler = api_env
    es = mod.editor_state.EditorState
    f = root / "a.md"
    f.write_text("原文", encoding="utf-8")

    h = Handler()
    _post(h, "open", {"session_id": "s1", "path": "a.md"})
    _post(h, "editing", {"session_id": "s1", "editing": True})
    _post(h, "dirty", {"session_id": "s1", "path": "a.md", "content": "中间改动"})
    _post(h, "dirty", {"session_id": "s1", "path": "a.md", "content": "原文"})
    mtime_before = f.stat().st_mtime_ns

    _post(h, "save", {"session_id": "s1", "path": "a.md", "content": "原文"})
    obj, status = h.responses[-1]
    assert status == 200 and obj["ok"] is True
    assert obj["saved"] is False and obj.get("unchanged") is True
    assert f.stat().st_mtime_ns == mtime_before           # 没有真正写盘

    poller = Handler("/api/editor/poll?session_id=s1")
    poller._route_get_editor("/api/editor/poll")
    poll = poller.responses[-1][0]
    assert poll["dirty_paths"] == []
    assert poll["dirty_sessions"] == []
    assert poll["current"]["dirty"] is False


def test_post_save_missing_session_id(api_env):
    _, _, Handler = api_env
    h = Handler()
    _post(h, "save", {})
    assert h.responses[-1][1] == 400


def test_post_save_bad_content_type(api_env):
    _, _, Handler = api_env
    h = Handler()
    _post(h, "save", {"session_id": "s1", "path": "a.md", "content": 123})
    assert h.responses[-1][1] == 400


def test_post_close_keeps_dirty(api_env):
    mod, root, Handler = api_env
    es = mod.editor_state.EditorState
    es.set_current("s1", "a.md", "a.md", True, root / "a.md")
    es.mark_dirty("s1", "a.md", "x", root / "a.md")

    h = Handler()
    assert _post(h, "close", {"session_id": "s1"}) is True
    assert h.responses[-1] == ({"ok": True}, 200)
    assert es.get_current("s1") is None
    assert es.get_dirty("s1", "a.md") == "x"              # 关闭不丢未保存内容


def test_post_discard_clears_dirty_and_pending(api_env):
    mod, root, Handler = api_env
    es = mod.editor_state.EditorState
    es.mark_dirty("s1", "a.md", "x", root / "a.md")
    es.set_pending("s1", "a.md", "x")

    h = Handler()
    assert _post(h, "discard", {"session_id": "s1", "path": "a.md"}) is True
    assert h.responses[-1] == ({"ok": True}, 200)
    assert es.get_dirty("s1", "a.md") is None
    assert es.pop_pending("s1") is None


# ---------------------------------------------------------------- spec §3.12 删除关闭信号

def test_get_poll_returns_closed_signal_once(api_env):
    """当前打开文件被删除：poll 返回一次性 closed 信号，第二次为 None。"""
    mod, root, Handler = api_env
    es = mod.editor_state.EditorState
    f = root / "a.md"
    f.write_text("x", encoding="utf-8")
    es.set_current("s1", "a.md", "a.md", True, f)
    es.on_deleted("s1", "a.md", False)

    h = Handler("/api/editor/poll?session_id=s1")
    h._route_get_editor("/api/editor/poll")
    obj, _ = h.responses[-1]
    assert obj["closed"] == {"path": "a.md", "is_dir": False}
    assert obj["current"] is None

    h2 = Handler("/api/editor/poll?session_id=s1")
    h2._route_get_editor("/api/editor/poll")
    obj2, _ = h2.responses[-1]
    assert obj2["closed"] is None


# ---------------------------------------------------------------- POST: 分发与容错

def test_post_unknown_action_is_not_handled(api_env):
    _, _, Handler = api_env
    h = Handler()
    assert _post(h, "whatever", {"session_id": "s1"}) is False
    assert h.responses == []


def test_post_non_editor_path_is_not_handled(api_env):
    _, _, Handler = api_env
    h = Handler()
    assert h._route_post_editor("/api/sessions", b"{}") is False
    assert h.responses == []


def test_post_body_not_json_yields_400(api_env):
    _, _, Handler = api_env
    h = Handler()
    assert h._route_post_editor("/api/editor/open", b"not-json") is True
    assert h.responses[-1][1] == 400


# ---------------------------------------------------------------- spec §3.4 内存保持链路

def test_post_close_then_reopen_returns_dirty(api_env):
    """关闭面板后重新打开，open 必须回传此前未保存内容（§3.4）。"""
    mod, root, Handler = api_env
    es = mod.editor_state.EditorState
    f = root / "a.md"
    f.write_text("disk", encoding="utf-8")

    h = Handler()
    _post(h, "open", {"session_id": "s1", "path": "a.md"})
    _post(h, "dirty", {"session_id": "s1", "path": "a.md", "content": "未保存"})
    _post(h, "close", {"session_id": "s1"})
    assert es.get_current("s1") is None

    _post(h, "open", {"session_id": "s1", "path": "a.md"})
    obj, status = h.responses[-1]
    assert status == 200 and obj["dirty"] is True and obj["content"] == "未保存"


def test_post_open_switching_files_keeps_each_dirty(api_env):
    """同会话在两个文件间切换，各自未保存内容都能被 open 取回。"""
    mod, root, Handler = api_env
    es = mod.editor_state.EditorState
    (root / "a.md").write_text("a", encoding="utf-8")
    (root / "b.md").write_text("b", encoding="utf-8")

    h = Handler()
    _post(h, "open", {"session_id": "s1", "path": "a.md"})
    _post(h, "dirty", {"session_id": "s1", "path": "a.md", "content": "A*"})
    _post(h, "open", {"session_id": "s1", "path": "b.md"})
    _post(h, "dirty", {"session_id": "s1", "path": "b.md", "content": "B*"})

    assert es.dirty_paths("s1") == ["a.md", "b.md"]

    _post(h, "open", {"session_id": "s1", "path": "a.md"})
    assert h.responses[-1][0]["content"] == "A*"
    _post(h, "open", {"session_id": "s1", "path": "b.md"})
    assert h.responses[-1][0]["content"] == "B*"


def test_post_open_nested_path_registers(api_env):
    """子目录中的资产文件可正常打开（相对路径原样保留）。"""
    mod, root, Handler = api_env
    es = mod.editor_state.EditorState
    nested = root / "docs"
    nested.mkdir()
    (nested / "c.md").write_text("c", encoding="utf-8")

    h = Handler()
    _post(h, "open", {"session_id": "s1", "path": "docs/c.md"})
    obj, status = h.responses[-1]
    assert status == 200 and obj["ok"] is True
    assert es.get_current("s1")["path"] == "docs/c.md"


def test_post_open_empty_path_rejected(api_env):
    """空路径不得假成功（返回 ok 却未注册当前文件）。"""
    mod, _, Handler = api_env
    es = mod.editor_state.EditorState

    h = Handler()
    _post(h, "open", {"session_id": "s1", "path": "   "})
    obj, status = h.responses[-1]
    assert status == 400 and obj["ok"] is False
    assert es.get_current("s1") is None


# ---------------------------------------------------------------- spec §3.8 会话级未保存

def test_post_discard_removes_session_from_dirty_sessions(api_env):
    """放弃最后一个未保存文件后，会话从未保存会话列表消失。"""
    mod, root, Handler = api_env
    (root / "a.md").write_text("x", encoding="utf-8")

    h = Handler()
    _post(h, "dirty", {"session_id": "s1", "path": "a.md", "content": "x*"})

    poller = Handler("/api/editor/dirty_sessions")
    poller._route_get_editor("/api/editor/dirty_sessions")
    assert poller.responses[-1][0]["sessions"] == ["s1"]

    _post(h, "discard", {"session_id": "s1", "path": "a.md"})
    poller2 = Handler("/api/editor/dirty_sessions")
    poller2._route_get_editor("/api/editor/dirty_sessions")
    assert poller2.responses[-1][0]["sessions"] == []


# ---------------------------------------------------------------- spec §3.7 / §3.10 轮询隔离

def test_poll_is_session_scoped(api_env):
    """pending / dirty_paths / current 严格按会话隔离，互不串扰。"""
    mod, root, Handler = api_env
    es = mod.editor_state.EditorState
    fa = root / "a.md"
    fa.write_text("a", encoding="utf-8")
    es.set_current("s1", "a.md", "a.md", True, fa)
    es.set_pending("s1", "a.md", "给 s1 的更新")
    es.mark_dirty("s1", "a.md", "给 s1 的更新", fa)

    h2 = Handler("/api/editor/poll?session_id=s2")
    h2._route_get_editor("/api/editor/poll")
    obj = h2.responses[-1][0]
    assert obj["pending"] is None
    assert obj["current"] is None
    assert obj["dirty_paths"] == []
    assert obj["dirty_sessions"] == ["s1"]        # 全局列表可见 s1，但本会话集合为空

    h1 = Handler("/api/editor/poll?session_id=s1")
    h1._route_get_editor("/api/editor/poll")
    obj1 = h1.responses[-1][0]
    assert obj1["pending"]["content"] == "给 s1 的更新"
    assert obj1["dirty_paths"] == ["a.md"]


def test_poll_reports_external_disk_change(api_env):
    """路由层端到端：磁盘被改写后 poll 的 external.changed=True（非编辑态）。"""
    import os
    import time
    mod, root, Handler = api_env
    f = root / "a.md"
    f.write_text("v1", encoding="utf-8")

    h = Handler()
    _post(h, "open", {"session_id": "s1", "path": "a.md"})

    poller = Handler("/api/editor/poll?session_id=s1")
    poller._route_get_editor("/api/editor/poll")
    assert poller.responses[-1][0]["external"]["changed"] is False

    f.write_text("v2", encoding="utf-8")
    future = time.time() + 10
    os.utime(f, (future, future))

    poller2 = Handler("/api/editor/poll?session_id=s1")
    poller2._route_get_editor("/api/editor/poll")
    ext = poller2.responses[-1][0]["external"]
    assert ext == {"path": "a.md", "changed": True, "editing": False}


def test_post_editing_without_current_file_is_ignored(api_env):
    """无打开文件时切换编辑态不报错（静默无操作），不产生脏状态。"""
    mod, _, Handler = api_env
    h = Handler()
    assert _post(h, "editing", {"session_id": "s1", "editing": True}) is True
    assert h.responses[-1] == ({"ok": True}, 200)
    assert mod.editor_state.EditorState.get_current("s1") is None


# ---------------------------------------------------------------- spec §3.12 删除目录信号

def test_get_poll_returns_closed_signal_for_directory(api_env):
    """删除包含已打开文件的目录时，closed 信号携带 is_dir=True。"""
    mod, root, Handler = api_env
    es = mod.editor_state.EditorState
    d = root / "docs"
    d.mkdir()
    f = d / "a.md"
    f.write_text("x", encoding="utf-8")
    es.set_current("s1", "docs/a.md", "a.md", True, f)
    es.on_deleted("s1", "docs", True)

    h = Handler("/api/editor/poll?session_id=s1")
    h._route_get_editor("/api/editor/poll")
    obj, _ = h.responses[-1]
    # closed 信号中的 path 是当前打开的文件路径（而非被删除的目录路径）
    assert obj["closed"] == {"path": "docs/a.md", "is_dir": True}
    assert obj["current"] is None


# ---------------------------------------------------------------- spec §3.8 保存全部 save_all

def test_post_save_all_saves_all_sessions(api_env):
    """save_all 跨会话保存所有未保存内容，返回各文件结果。"""
    mod, root, Handler = api_env
    es = mod.editor_state.EditorState
    (root / "a.md").write_text("a", encoding="utf-8")
    (root / "b.md").write_text("b", encoding="utf-8")
    es.mark_dirty("s1", "a.md", "新A", root / "a.md")
    es.mark_dirty("s2", "b.md", "新B", root / "b.md")

    h = Handler()
    assert _post(h, "save_all", {}) is True
    obj, status = h.responses[-1]
    assert status == 200
    assert obj["ok"] is True
    assert (root / "a.md").read_text(encoding="utf-8") == "新A"
    assert (root / "b.md").read_text(encoding="utf-8") == "新B"
    assert es.dirty_sessions() == []


def test_post_save_all_failure_returns_500(api_env, monkeypatch):
    """save_all 中任一文件写盘失败时返回 500 与失败列表。"""
    mod, root, Handler = api_env
    es = mod.editor_state.EditorState
    f = root / "a.md"
    f.write_text("a", encoding="utf-8")
    es.mark_dirty("s1", "a.md", "新A", f)

    def fail_save(*args, **kwargs):
        return {"ok": False, "failed": [{"path": "a.md", "error": "disk full"}]}
    monkeypatch.setattr(mod.editor_state, "save_all", fail_save)

    h = Handler()
    _post(h, "save_all", {})
    obj, status = h.responses[-1]
    assert status == 500
    assert obj["ok"] is False


# ---------------------------------------------------------------- spec §3.4 purge_session

def test_post_close_then_purge_session_clears_editor_state(api_env):
    """删除会话后 purge_session 清除该会话全部编辑器状态。"""
    mod, root, Handler = api_env
    es = mod.editor_state.EditorState
    (root / "a.md").write_text("a", encoding="utf-8")
    es.set_current("s1", "a.md", "a.md", True, root / "a.md")
    es.mark_dirty("s1", "a.md", "未保存", root / "a.md")
    es.set_pending("s1", "a.md", "未保存")

    es.purge_session("s1")
    assert es.get_current("s1") is None
    assert es.get_dirty("s1", "a.md") is None
    assert es.pop_pending("s1") is None
    assert es.dirty_sessions() == []
