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
"""editor_state.save_all（退出前「保存全部」）测试。

可靠性要求（spec §1.8）：
- 全部会话的所有未保存文件逐个写盘，全部成功才 ok=True；
- 写盘失败的文件保留未保存标记（remaining > 0），ok=False 且 failed 列出；
- 内容与磁盘一致的文件不写盘但清除未保存标记（unchanged）；
- 保存期间新上报的未保存内容会被后续轮次覆盖保存。
"""

import pytest


def _dirty_file(es, tmp_path, sid, rel, content, disk_text="旧内容"):
    abs_path = tmp_path / sid
    abs_path.mkdir(parents=True, exist_ok=True)
    f = abs_path / rel
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(disk_text, encoding="utf-8")
    es.EditorState.mark_dirty(sid, rel, content, f)
    return f


def test_save_all_writes_every_session_file(editor_state_module, tmp_path):
    es = editor_state_module
    fa = _dirty_file(es, tmp_path, "s1", "a.md", "A新内容")
    fb = _dirty_file(es, tmp_path, "s2", "dir/b.md", "B新内容")

    res = es.EditorState.save_all()

    assert res["ok"] is True
    assert res["saved"] == 2
    assert res["remaining"] == 0
    assert res["failed"] == []
    assert fa.read_text(encoding="utf-8") == "A新内容"
    assert fb.read_text(encoding="utf-8") == "B新内容"
    # 未保存标记已清除
    assert es.EditorState.has_any_dirty() is False


def test_save_all_unchanged_when_disk_matches(editor_state_module, tmp_path):
    es = editor_state_module
    _dirty_file(es, tmp_path, "s1", "a.md", "相同内容", disk_text="相同内容")

    res = es.EditorState.save_all()

    assert res["ok"] is True
    assert res["saved"] == 0
    assert res["unchanged"] == 1
    assert es.EditorState.has_any_dirty() is False


def test_save_all_failure_keeps_dirty_and_reports(editor_state_module, tmp_path):
    es = editor_state_module
    # 好文件：可正常写盘
    fa = _dirty_file(es, tmp_path, "s1", "a.md", "A新内容")
    # 坏文件：父路径被同名文件占用 → 无法建目录，写盘失败
    blocker = tmp_path / "gone"
    blocker.write_text("", encoding="utf-8")
    gone = blocker / "b.md"
    es.EditorState.mark_dirty("s2", "b.md", "B新内容", gone)

    res = es.EditorState.save_all()

    assert res["ok"] is False
    assert res["saved"] == 1
    assert res["remaining"] == 1
    assert len(res["failed"]) == 1
    assert res["failed"][0]["session_id"] == "s2"
    assert res["failed"][0]["path"] == "b.md"
    assert fa.read_text(encoding="utf-8") == "A新内容"
    # 失败文件的未保存内容仍在内存中（可重试）
    assert es.EditorState.get_dirty("s2", "b.md") == "B新内容"


def test_save_all_empty_is_ok(editor_state_module):
    res = editor_state_module.EditorState.save_all()
    assert res == {"ok": True, "saved": 0, "unchanged": 0,
                   "failed": [], "remaining": 0}


def test_save_all_picks_up_dirty_added_during_run(editor_state_module, tmp_path, monkeypatch):
    """保存循环进行中新上报的脏条目，下一轮必须被覆盖保存。"""
    es = editor_state_module
    _dirty_file(es, tmp_path, "s1", "a.md", "A新内容")
    late = tmp_path / "s2" / "late.md"
    late.parent.mkdir(parents=True, exist_ok=True)
    late.write_text("旧", encoding="utf-8")

    orig_save = es.EditorState.save.__func__
    injected = []

    def save_then_inject(cls, session_id, path=None, content=None, expect_version=None):
        res = orig_save(cls, session_id, path, content, expect_version)
        if not injected:
            injected.append(1)
            es.EditorState.mark_dirty("s2", "late.md", "迟到内容", late)
        return res

    monkeypatch.setattr(es.EditorState, "save",
                        classmethod(save_then_inject))

    res = es.EditorState.save_all()

    assert res["ok"] is True
    assert res["saved"] == 2
    assert late.read_text(encoding="utf-8") == "迟到内容"
    assert es.EditorState.has_any_dirty() is False


# ---------------------------------------------------------------- HTTP 接口
def test_api_save_all_route(editor_state_module, tmp_path):
    """POST /api/editor/save_all：无需 session_id，跨会话存档。"""
    es = editor_state_module
    f = _dirty_file(es, tmp_path, "s9", "x.md", "X新内容")

    from sources.webui.api_editor import EditorApiMixin

    sent = {}

    class FakeHandler(EditorApiMixin):
        path = "/api/editor/save_all"

        def _send_json(self, obj, status=200):
            sent["obj"] = obj
            sent["status"] = status

    handled = FakeHandler()._route_post_editor("/api/editor/save_all", b"{}")

    assert handled is True
    assert sent["status"] == 200
    assert sent["obj"]["ok"] is True
    assert sent["obj"]["saved"] == 1
    assert f.read_text(encoding="utf-8") == "X新内容"


def test_api_save_all_route_failure_status(editor_state_module, tmp_path):
    """存在写盘失败时返回 500，且 ok=False。"""
    es = editor_state_module
    blocker = tmp_path / "gone"
    blocker.write_text("", encoding="utf-8")
    gone = blocker / "b.md"
    es.EditorState.mark_dirty("s2", "b.md", "B新内容", gone)

    from sources.webui.api_editor import EditorApiMixin

    sent = {}

    class FakeHandler(EditorApiMixin):
        path = "/api/editor/save_all"

        def _send_json(self, obj, status=200):
            sent["obj"] = obj
            sent["status"] = status

    handled = FakeHandler()._route_post_editor("/api/editor/save_all", b"{}")

    assert handled is True
    assert sent["status"] == 500
    assert sent["obj"]["ok"] is False
    assert sent["obj"]["remaining"] == 1


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
