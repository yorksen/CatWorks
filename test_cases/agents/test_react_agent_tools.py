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
"""文件操作/协同编辑工具（tools_fileops）测试。

协同编辑 @tool（get_current_asset_file / list_unsaved_files / write_file_content /
save_asset_file）
经 ``.func`` 直接调用其底层实现。会话与资产根目录通过 contextvars 注入，
用 monkeypatch 无关（直接调用 setter），并断言：

- 会话上下文缺失 / 无打开文件时的错误分支；
- 非编辑态写入即时落盘、不产生未保存、可被外部变更检测捕获；
- 编辑态写入仅进内存 + pending、不落盘、标记未保存；
- save_asset_file 按路径存档（有未保存内容才落盘，否则无操作）、清除未保存标记；
- 多会话严格隔离（不同会话各自文件互不串扰）；
- 路径越界防护；
- TOOLS 注册完整。
"""

import json
import os
import time

import pytest


@pytest.fixture()
def agent(editor_state_module, tmp_path):
    """注入资产根目录并复位 contextvars；用例结束后清理。"""
    from sources.agents import react_agent as ra
    from sources.agents import tools_fileops as tf

    ra._set_assets_root(tmp_path)
    ra._set_session_id(None)
    ra._reset_file_ops_ctx()
    yield ra, tf, tmp_path
    ra._set_assets_root(None)
    ra._set_session_id(None)
    ra._reset_file_ops_ctx()


@pytest.fixture(autouse=True)
def _no_real_trash(monkeypatch, tmp_path):
    """删除类用例不得把测试文件丢进真实系统回收站。

    默认模拟「回收站不可用」（工具走降级直接删除），并把审计日志写到临时目录；
    需要验证回收站可用分支的用例可在用例内再次 monkeypatch 覆盖。
    """
    from sources.core import delete_audit, recycle_bin

    def _unavailable(path):
        raise recycle_bin.TrashUnavailable("回收站组件不可用")

    monkeypatch.setattr(recycle_bin, "move_to_trash", _unavailable)
    monkeypatch.setattr(delete_audit, "LOG_PATH", tmp_path / "deletions.log")


def _make_file(tmp_path, name="a.md", text="old", past=False):
    f = tmp_path / name
    f.write_text(text, encoding="utf-8")
    if past:
        t = time.time() - 100
        os.utime(f, (t, t))
    return f


# ---------------------------------------------------------------- 工具注册

def test_tools_registered(agent):
    ra, tf, _ = agent
    names = {t.name for t in ra.TOOLS}
    assert {"get_current_asset_file", "list_unsaved_files", "save_asset_file",
            "save_current_edit_file", "write_file_content"} <= names


# ---------------------------------------------------------------- 会话上下文缺失

def test_get_current_without_session(agent):
    ra, tf, _ = agent
    out = json.loads(tf.get_current_asset_file.func())
    assert out["filename"] is None
    assert "会话" in out["reason"]


def test_save_without_session(agent):
    ra, tf, _ = agent
    assert "会话" in tf.save_asset_file.func("a.md")


# ---------------------------------------------------------------- 无打开文件

def test_get_current_without_open_file(agent):
    ra, tf, _ = agent
    ra._set_session_id("s1")
    assert json.loads(tf.get_current_asset_file.func()) == {"filename": None}


# ---------------------------------------------------------------- 非编辑态：即时落盘

def test_non_editing_write_writes_disk(agent):
    ra, tf, tmp_path = agent
    es = ra.editor_state.EditorState
    f = _make_file(tmp_path, text="old", past=True)
    es.set_current("s1", "a.md", "a.md", False, f)
    ra._set_session_id("s1")

    msg = tf.write_file_content.func("a.md", "新内容")
    assert "已写入文件" in msg
    assert f.read_text(encoding="utf-8") == "新内容"
    assert es.get_dirty("s1", "a.md") is None           # 非编辑态不产生未保存
    assert ra._file_ops_flagged() is True
    # 落盘后由外部变更检测驱动前端刷新（spec §3.7）
    assert es.check_external_change("s1")["changed"] is True


# ---------------------------------------------------------------- 编辑态：仅内存 + pending

def test_editing_update_is_memory_only(agent):
    ra, tf, tmp_path = agent
    es = ra.editor_state.EditorState
    f = _make_file(tmp_path, text="old")
    es.set_current("s1", "a.md", "a.md", True, f)
    ra._set_session_id("s1")

    msg = tf.write_file_content.func("a.md", "内存内容")
    assert "未保存" in msg
    assert f.read_text(encoding="utf-8") == "old"        # 未落盘
    assert es.get_dirty("s1", "a.md") == "内存内容"        # 标记未保存
    assert es.pop_pending("s1") == {"path": "a.md", "content": "内存内容"}

    cur = json.loads(tf.get_current_asset_file.func())
    assert cur == {"filename": "a.md", "path": "a.md", "editing": True, "dirty": True}


def test_editing_append_is_memory_only(agent):
    """编辑态下 append_file_content 只写内存：磁盘不变、标记未保存、pending 为累计内容。"""
    ra, tf, tmp_path = agent
    es = ra.editor_state.EditorState
    f = _make_file(tmp_path, text="old")
    es.set_current("s1", "a.md", "a.md", True, f)
    ra._set_session_id("s1")

    msg = tf.append_file_content.func("a.md", "追加")
    assert "已追加写入" in msg and "累计 5 字符" in msg
    assert "未保存，保存后落盘" in msg                    # 告知模型写入落点为内存
    assert f.read_text(encoding="utf-8") == "old"           # 未落盘
    assert es.get_dirty("s1", "a.md") == "old追加"           # 以磁盘内容为基准追加
    assert es.pop_pending("s1") == {"path": "a.md", "content": "old追加"}
    assert ra._file_ops_flagged() is True


# ---------------------------------------------------------------- 未保存内容（面板已关闭）

def test_dirty_write_without_open_panel_is_memory_only(agent):
    """普通模式关闭面板后仍未保存：LLM 写入须基于编辑缓存，不得直接改磁盘。"""
    ra, tf, tmp_path = agent
    es = ra.editor_state.EditorState
    f = _make_file(tmp_path, text="磁盘旧版")
    ra._set_session_id("s1")
    es.mark_dirty("s1", "a.md", "用户未保存版", f)
    assert es.get_current("s1") is None

    msg = tf.write_file_content.func("a.md", "LLM 修改版")
    assert "未保存" in msg
    assert f.read_text(encoding="utf-8") == "磁盘旧版"         # 未落盘
    assert es.get_dirty("s1", "a.md") == "LLM 修改版"          # 写入内存缓存
    assert es.pop_pending("s1") is None                       # 面板已关闭，无需 pending


def test_dirty_append_without_open_panel_uses_unsaved_base(agent):
    """面板关闭但存在未保存内容：追加以未保存内容为基准，而不是磁盘旧版。"""
    ra, tf, tmp_path = agent
    es = ra.editor_state.EditorState
    f = _make_file(tmp_path, text="磁盘旧版")
    ra._set_session_id("s1")
    es.mark_dirty("s1", "a.md", "用户未保存版", f)

    tf.append_file_content.func("a.md", "追加")
    assert f.read_text(encoding="utf-8") == "磁盘旧版"         # 未落盘
    assert es.get_dirty("s1", "a.md") == "用户未保存版追加"
    assert es.pop_pending("s1") is None


def test_read_file_prefers_unsaved_content(agent):
    """read_file 优先返回未保存内容，保证 LLM 基于编辑缓存修改；存档后回到磁盘内容。"""
    ra, tf, tmp_path = agent
    es = ra.editor_state.EditorState
    f = _make_file(tmp_path, text="磁盘旧版")
    ra._set_session_id("s1")
    es.mark_dirty("s1", "a.md", "未保存最新版", f)

    assert tf.read_file.func("a.md") == "未保存最新版"
    tf.save_asset_file.func("a.md")
    assert f.read_text(encoding="utf-8") == "未保存最新版"
    assert tf.read_file.func("a.md") == "未保存最新版"


# ---------------------------------------------------------------- 存档工具

def test_save_asset_file_writes_memory_to_disk(agent):
    ra, tf, tmp_path = agent
    es = ra.editor_state.EditorState
    f = _make_file(tmp_path, text="old")
    es.set_current("s1", "a.md", "a.md", True, f)
    ra._set_session_id("s1")

    tf.write_file_content.func("a.md", "待存档")           # 进内存，未落盘
    assert f.read_text(encoding="utf-8") == "old"

    out = json.loads(tf.save_asset_file.func("a.md"))
    assert out == {"success": True, "path": "a.md", "saved": True, "migrated_images": 0}
    assert f.read_text(encoding="utf-8") == "待存档"
    assert es.get_dirty("s1", "a.md") is None
    assert ra._file_ops_flagged() is True


def test_save_asset_file_when_memory_equals_disk_clears_dirty(agent):
    """LLM 编辑态写回与磁盘一致的内容（残留未保存标记），存档不写盘但清标记。"""
    ra, tf, tmp_path = agent
    es = ra.editor_state.EditorState
    f = _make_file(tmp_path, text="原文")
    mtime_before = f.stat().st_mtime_ns
    es.set_current("s1", "a.md", "a.md", True, f)
    ra._set_session_id("s1")

    tf.write_file_content.func("a.md", "中间改动")           # dirty 标记已建立
    tf.write_file_content.func("a.md", "原文")               # 又写回与磁盘一致
    assert es.get_dirty("s1", "a.md") == "原文"

    ra._reset_file_ops_ctx()                               # 隔离存档调用自身的标志贡献
    out = json.loads(tf.save_asset_file.func("a.md"))
    assert out == {"success": True, "path": "a.md", "saved": False, "migrated_images": 0}
    assert es.get_dirty("s1", "a.md") is None              # 星号标记清除
    assert es.dirty_sessions() == []
    assert f.read_text(encoding="utf-8") == "原文"
    assert f.stat().st_mtime_ns == mtime_before            # 没有真正写盘
    assert ra._file_ops_flagged() is False                 # 无落盘不触发文件树刷新


def test_save_asset_file_without_dirty_reports_saved_false(agent):
    ra, tf, tmp_path = agent
    es = ra.editor_state.EditorState
    f = _make_file(tmp_path)
    es.set_current("s1", "a.md", "a.md", True, f)
    ra._set_session_id("s1")

    out = json.loads(tf.save_asset_file.func("a.md"))
    assert out["success"] is True and out["saved"] is False


# ---------------------------------------------------------------- 会话隔离

def test_tools_are_session_isolated(agent):
    ra, tf, tmp_path = agent
    es = ra.editor_state.EditorState
    a = _make_file(tmp_path, "a.md", "A")
    b = _make_file(tmp_path, "b.md", "B")
    es.set_current("s1", "a.md", "a.md", True, a)
    es.set_current("s2", "b.md", "b.md", True, b)

    ra._set_session_id("s1")
    tf.write_file_content.func("a.md", "A2")

    ra._set_session_id("s2")
    assert json.loads(tf.get_current_asset_file.func())["filename"] == "b.md"
    tf.write_file_content.func("b.md", "B2")

    assert es.get_dirty("s1", "a.md") == "A2"
    assert es.get_dirty("s2", "b.md") == "B2"
    assert a.read_text(encoding="utf-8") == "A"          # 两会话均未落盘
    assert b.read_text(encoding="utf-8") == "B"


def test_get_current_isolated_between_sessions(agent):
    ra, tf, tmp_path = agent
    es = ra.editor_state.EditorState
    es.set_current("s1", "a.md", "a.md", False, tmp_path / "a.md")

    ra._set_session_id("s1")
    assert json.loads(tf.get_current_asset_file.func())["filename"] == "a.md"

    ra._set_session_id("s2")                             # 另一会话未打开文件
    assert json.loads(tf.get_current_asset_file.func()) == {"filename": None}


# ---------------------------------------------------------------- 未保存文件清单

def test_list_unsaved_files_without_session(agent):
    ra, tf, _ = agent
    out = json.loads(tf.list_unsaved_files.func())
    assert out["files"] == [] and out["count"] == 0
    assert "会话" in out["reason"]


def test_list_unsaved_files_empty_when_no_dirty(agent):
    ra, tf, _ = agent
    ra._set_session_id("s1")
    assert json.loads(tf.list_unsaved_files.func()) == {"files": [], "count": 0}


def test_list_unsaved_files_lists_session_dirty_sorted(agent):
    ra, tf, tmp_path = agent
    es = ra.editor_state.EditorState
    (tmp_path / "docs").mkdir()
    a = _make_file(tmp_path, "a.md", "A")
    b = _make_file(tmp_path, "docs/b.md", "B")
    es.mark_dirty("s1", "a.md", "A2", a)
    es.mark_dirty("s1", "docs/b.md", "B2", b)
    ra._set_session_id("s1")

    out = json.loads(tf.list_unsaved_files.func())
    assert out["count"] == 2
    assert out["files"] == ["a.md", "docs/b.md"]          # 排序后的完整相对路径


def test_list_unsaved_files_session_isolated(agent):
    ra, tf, tmp_path = agent
    es = ra.editor_state.EditorState
    a = _make_file(tmp_path, "a.md", "A")
    b = _make_file(tmp_path, "b.md", "B")
    es.mark_dirty("s1", "a.md", "A2", a)
    es.mark_dirty("s2", "b.md", "B2", b)

    ra._set_session_id("s1")
    assert json.loads(tf.list_unsaved_files.func())["files"] == ["a.md"]
    ra._set_session_id("s2")
    assert json.loads(tf.list_unsaved_files.func())["files"] == ["b.md"]


def test_save_asset_file_with_path_saves_specific_file(agent):
    """按路径存档：可保存未在当前打开、但存在未保存内容的文件。"""
    ra, tf, tmp_path = agent
    es = ra.editor_state.EditorState
    (tmp_path / "docs").mkdir()
    a = _make_file(tmp_path, "a.md", "A")
    b = _make_file(tmp_path, "docs/b.md", "B")
    es.set_current("s1", "a.md", "a.md", True, a)
    ra._set_session_id("s1")
    es.mark_dirty("s1", "a.md", "A2", a)
    es.mark_dirty("s1", "docs/b.md", "B2", b)

    out = json.loads(tf.save_asset_file.func("docs/b.md"))
    assert out == {"success": True, "path": "docs/b.md", "saved": True, "migrated_images": 0}
    assert b.read_text(encoding="utf-8") == "B2"
    assert a.read_text(encoding="utf-8") == "A"            # 当前打开文件未被连带保存
    assert es.get_dirty("s1", "a.md") == "A2"              # 其未保存状态保留
    assert es.get_dirty("s1", "docs/b.md") is None
    assert ra._file_ops_flagged() is True


def test_save_asset_file_with_path_no_dirty_is_noop(agent):
    ra, tf, tmp_path = agent
    ra._set_session_id("s1")
    f = _make_file(tmp_path, "a.md", "A")
    out = json.loads(tf.save_asset_file.func("a.md"))
    assert out["success"] is True and out["saved"] is False
    assert f.read_text(encoding="utf-8") == "A"
    assert ra._file_ops_flagged() is False


# ---------------------------------------------------------------- 保存当前编辑内容（无参工具）

def test_save_current_edit_without_session(agent):
    ra, tf, _ = agent
    assert "会话" in tf.save_current_edit_file.func()


def test_save_current_edit_without_open_file(agent):
    ra, tf, _ = agent
    ra._set_session_id("s1")
    out = json.loads(tf.save_current_edit_file.func())
    assert out["success"] is False
    assert "没有打开" in out["error"]


def test_save_current_edit_writes_open_file(agent):
    """无参工具直接存档当前打开文件，并清除其未保存标记/触发文件树刷新。"""
    ra, tf, tmp_path = agent
    es = ra.editor_state.EditorState
    f = _make_file(tmp_path, text="old")
    es.set_current("s1", "a.md", "a.md", True, f)
    ra._set_session_id("s1")
    es.mark_dirty("s1", "a.md", "编辑中的内容", f)

    out = json.loads(tf.save_current_edit_file.func())
    assert out == {"success": True, "filename": "a.md", "path": "a.md",
                   "saved": True, "migrated_images": 0}
    assert f.read_text(encoding="utf-8") == "编辑中的内容"
    assert es.get_dirty("s1", "a.md") is None
    assert es.get_current("s1")["dirty"] is False
    assert ra._file_ops_flagged() is True


def test_save_current_edit_without_dirty_reports_saved_false(agent):
    ra, tf, tmp_path = agent
    es = ra.editor_state.EditorState
    f = _make_file(tmp_path, "a.md", "A")
    es.set_current("s1", "a.md", "a.md", True, f)
    ra._set_session_id("s1")

    out = json.loads(tf.save_current_edit_file.func())
    assert out["success"] is True and out["saved"] is False
    assert es.get_dirty("s1", "a.md") is None
    assert ra._file_ops_flagged() is False


# ---------------------------------------------------------------- spec §3.12 删除后关闭面板

def test_delete_file_closes_open_panel_and_clears_cache(agent):
    """删除正在编辑的文件：面板关闭（closed 信号）+ 未保存缓存清除。"""
    ra, tf, tmp_path = agent
    es = ra.editor_state.EditorState
    f = _make_file(tmp_path, "a.md", "old")
    es.set_current("s1", "a.md", "a.md", True, f)
    ra._set_session_id("s1")

    tf.write_file_content.func("a.md", "未保存")           # 编辑态：进内存、未落盘
    assert es.get_dirty("s1", "a.md") == "未保存"

    msg = tf.delete_file.func("a.md")
    assert "已删除文件" in msg
    assert not f.exists()
    assert es.get_current("s1") is None                    # 面板关闭
    assert es.get_dirty("s1", "a.md") is None              # 未保存缓存清除
    assert es.pop_closed("s1") == {"path": "a.md", "is_dir": False}
    assert es.dirty_sessions() == []


def test_delete_directory_closes_nested_open_panel(agent):
    ra, tf, tmp_path = agent
    es = ra.editor_state.EditorState
    (tmp_path / "docs").mkdir()
    f = _make_file(tmp_path, "docs/a.md", "old")
    es.set_current("s1", "docs/a.md", "a.md", True, f)
    ra._set_session_id("s1")
    es.mark_dirty("s1", "docs/a.md", "未保存", f)

    msg = tf.delete_directory.func("docs")
    assert "已删除目录" in msg
    assert es.get_current("s1") is None
    assert es.get_dirty("s1", "docs/a.md") is None
    assert es.pop_closed("s1") == {"path": "docs/a.md", "is_dir": True}


def test_delete_unopened_file_keeps_panel(agent):
    ra, tf, tmp_path = agent
    es = ra.editor_state.EditorState
    a = _make_file(tmp_path, "a.md", "A")
    _make_file(tmp_path, "b.md", "B")
    es.set_current("s1", "a.md", "a.md", False, a)
    ra._set_session_id("s1")

    assert "已删除文件" in tf.delete_file.func("b.md")
    assert es.get_current("s1")["path"] == "a.md"
    assert es.pop_closed("s1") is None


# ---------------------------------------------------------------- 删除：回收站优先

def test_delete_file_prefers_trash(agent, monkeypatch):
    """回收站可用时移动文件到回收站，不直接删除。"""
    ra, tf, tmp_path = agent
    from sources.core import recycle_bin

    moved = []
    monkeypatch.setattr(recycle_bin, "move_to_trash", lambda p: moved.append(p))
    f = _make_file(tmp_path, "a.md")

    msg = tf.delete_file.func("a.md")

    assert moved == [f.resolve()]
    assert "已删除文件" in msg and "已移入系统回收站" in msg
    assert f.exists()                      # 移动交给回收站，工具不直接删文件
    assert not (tmp_path / "deletions.log").exists()


def test_delete_file_falls_back_to_direct_and_logs(agent):
    """回收站不可用时直接删除文件，并写审计日志记录降级原因。"""
    ra, tf, tmp_path = agent
    ra._set_session_id("s1")
    f = _make_file(tmp_path, "a.md")

    msg = tf.delete_file.func("a.md")

    assert "已删除文件" in msg and "回收站不可用，已直接删除" in msg
    assert not f.exists()
    entry = json.loads(
        (tmp_path / "deletions.log").read_text(encoding="utf-8").splitlines()[-1])
    assert entry["event"] == "asset_delete_direct"
    assert entry["tool"] == "delete_file"
    assert entry["path"] == str(f.resolve())
    assert entry["session_id"] == "s1"
    assert entry["reason"] == "回收站组件不可用"


def test_delete_file_trash_failed_keeps_file(agent, monkeypatch):
    """单项移入失败（被占用等）不降级直删，文件保留并返回失败。"""
    ra, tf, tmp_path = agent
    from sources.core import recycle_bin

    def _failed(path):
        raise recycle_bin.TrashFailed("移动失败：文件被占用")

    monkeypatch.setattr(recycle_bin, "move_to_trash", _failed)
    f = _make_file(tmp_path, "a.md")

    msg = tf.delete_file.func("a.md")

    assert "删除文件失败" in msg
    assert f.exists()
    assert not (tmp_path / "deletions.log").exists()


def test_delete_directory_prefers_trash(agent, monkeypatch):
    """回收站可用时整目录移动到回收站，目录内容保留。"""
    ra, tf, tmp_path = agent
    from sources.core import recycle_bin

    moved = []
    monkeypatch.setattr(recycle_bin, "move_to_trash", lambda p: moved.append(p))
    (tmp_path / "docs").mkdir()
    f = _make_file(tmp_path, "docs/a.md")

    msg = tf.delete_directory.func("docs")

    assert moved == [(tmp_path / "docs").resolve()]
    assert "已删除目录" in msg and "已移入系统回收站" in msg
    assert f.exists()


def test_delete_directory_falls_back_to_direct_and_logs(agent):
    """回收站不可用时整目录直接删除，并写审计日志。"""
    ra, tf, tmp_path = agent
    ra._set_session_id("s2")
    (tmp_path / "docs").mkdir()
    _make_file(tmp_path, "docs/a.md")

    msg = tf.delete_directory.func("docs")

    assert "已删除目录" in msg and "回收站不可用，已直接删除" in msg
    assert not (tmp_path / "docs").exists()
    entry = json.loads(
        (tmp_path / "deletions.log").read_text(encoding="utf-8").splitlines()[-1])
    assert entry["tool"] == "delete_directory"
    assert entry["path"] == str((tmp_path / "docs").resolve())
    assert entry["session_id"] == "s2"


# ---------------------------------------------------------------- 路径越界防护

def test_write_rejects_out_of_root_path(agent):
    ra, tf, tmp_path = agent
    es = ra.editor_state.EditorState
    es.set_current("s1", "../evil.md", "evil.md", True, tmp_path / ".." / "evil.md")
    ra._set_session_id("s1")

    msg = tf.write_file_content.func("../evil.md", "x")
    assert msg.startswith("错误")
    assert "越出" in msg or "不合法" in msg


# ---------------------------------------------------------------- spec §3.6 协同编辑循环

def test_editing_multiple_updates_pending_keeps_latest(agent):
    """LLM 编辑态连续两次写入：pending 与内存均为最新内容，磁盘不动。"""
    ra, tf, tmp_path = agent
    es = ra.editor_state.EditorState
    f = _make_file(tmp_path, text="old")
    es.set_current("s1", "a.md", "a.md", True, f)
    ra._set_session_id("s1")

    tf.write_file_content.func("a.md", "第一版")
    tf.write_file_content.func("a.md", "第二版")

    assert f.read_text(encoding="utf-8") == "old"
    assert es.get_dirty("s1", "a.md") == "第二版"
    assert es.pop_pending("s1") == {"path": "a.md", "content": "第二版"}


def test_save_then_edit_again_cycle(agent):
    """存档后 LLM 再次编辑：重新标记未保存，再次存档落最新内容。"""
    ra, tf, tmp_path = agent
    es = ra.editor_state.EditorState
    f = _make_file(tmp_path, text="old")
    es.set_current("s1", "a.md", "a.md", True, f)
    ra._set_session_id("s1")

    tf.write_file_content.func("a.md", "v1")
    out1 = json.loads(tf.save_asset_file.func("a.md"))
    assert out1["saved"] is True
    assert f.read_text(encoding="utf-8") == "v1"
    assert es.get_current("s1")["dirty"] is False

    tf.write_file_content.func("a.md", "v2")
    assert es.get_current("s1")["dirty"] is True
    out2 = json.loads(tf.save_asset_file.func("a.md"))
    assert out2["saved"] is True
    assert f.read_text(encoding="utf-8") == "v2"
    assert es.has_any_dirty() is False


def test_llm_edits_saved_by_finish_button_chain(agent):
    """§3.6：LLM 在编辑态写入的内容随用户「完成」一并落盘。

    前端完成时以编辑框文本调 editor_state.save(content=...)；
    编辑框内容已由 pending 同步为 LLM 最新产出。
    """
    ra, tf, tmp_path = agent
    es = ra.editor_state.EditorState
    f = _make_file(tmp_path, text="old")
    es.set_current("s1", "a.md", "a.md", True, f)
    ra._set_session_id("s1")

    tf.write_file_content.func("a.md", "LLM 产出")
    assert es.pop_pending("s1")["content"] == "LLM 产出"   # 前端轮询同步进编辑框

    # 前端点击「完成」：携带编辑框当前文本（即 LLM 产出）存档
    res = es.save("s1", "a.md", content="LLM 产出")
    assert res["ok"] is True and res["saved"] is True
    assert f.read_text(encoding="utf-8") == "LLM 产出"
    assert es.get_current("s1")["dirty"] is False


def test_get_current_dirty_flag_follows_state(agent):
    """非编辑态干净文件返回 editing=false/dirty=false。"""
    ra, tf, tmp_path = agent
    f = _make_file(tmp_path, text="x")
    ra.editor_state.EditorState.set_current("s1", "a.md", "a.md", False, f)
    ra._set_session_id("s1")

    assert json.loads(tf.get_current_asset_file.func()) == {
        "filename": "a.md", "path": "a.md", "editing": False, "dirty": False,
    }


# ---------------------------------------------------------------- 写盘失败回退

def test_write_failure_returns_error_and_no_flag(agent):
    """写盘失败（目标路径是一个目录）必须返回错误字符串，不抛裸异常，且不触发文件树刷新。"""
    ra, tf, tmp_path = agent
    d = tmp_path / "d.md"
    d.mkdir()
    ra._set_session_id("s1")

    msg = tf.write_file_content.func("d.md", "内容")
    assert isinstance(msg, str) and msg.startswith("写入文件失败")
    assert ra.editor_state.EditorState.get_dirty("s1", "d.md") is None
    assert ra._file_ops_flagged() is False                  # 失败不触发文件树刷新


# ---------------------------------------------------------------- rename_file 工具

def test_rename_file_migrates_dirty_state(agent):
    """rename_file：未保存内容随重命名迁移到新路径，不丢失。"""
    ra, tf, tmp_path = agent
    f = _make_file(tmp_path, "old.md", "content")
    ra._set_session_id("s1")
    ra.editor_state.EditorState.set_current("s1", "old.md", "old.md", True, f)
    ra.editor_state.EditorState.mark_dirty("s1", "old.md", "dirty content", f)

    msg = tf.rename_file.func("old.md", "new.md")
    assert "重命名" in msg
    assert not (tmp_path / "old.md").exists()
    assert (tmp_path / "new.md").exists()
    # dirty 状态迁移到新路径
    assert ra.editor_state.EditorState.dirty_paths("s1") == ["new.md"]
    assert ra.editor_state.EditorState.get_dirty("s1", "old.md") is None
    # 当前打开文件路径已更新
    cur = ra.editor_state.EditorState.get_current("s1")
    assert cur["path"] == "new.md"


def test_rename_file_rejects_nonexistent(agent):
    """rename_file：目标文件不存在时返回错误，不触发文件树刷新。"""
    ra, tf, tmp_path = agent
    ra._set_session_id("s1")
    msg = tf.rename_file.func("nope.md", "x.md")
    assert msg.startswith("错误")
    assert ra._file_ops_flagged() is False


def test_rename_file_requires_extension(agent):
    """rename_file：新名称不带扩展名时报错，不会自动补全或继承。"""
    ra, tf, tmp_path = agent
    _make_file(tmp_path, "a.md", "x")
    ra._set_session_id("s1")
    msg = tf.rename_file.func("a.md", "b")
    assert msg.startswith("错误")
    assert "缺少扩展名" in msg
    # 原文件保留，未生成 b.md
    assert (tmp_path / "a.md").exists()
    assert not (tmp_path / "b.md").exists()


def test_rename_file_non_md_with_extension(agent):
    """rename_file：非 md 文件重命名时必须带扩展名，带扩展名正常重命名。"""
    ra, tf, tmp_path = agent
    _make_file(tmp_path, "clip.mp4", "x")
    ra._set_session_id("s1")
    msg = tf.rename_file.func("clip.mp4", "01_clip.mp4")
    assert "01_clip.mp4" in msg
    assert (tmp_path / "01_clip.mp4").exists()
    assert not (tmp_path / "clip.mp4").exists()


def test_rename_file_in_subdir_preserves_dir(agent):
    """rename_file：子目录内的文件重命名，新路径仍在原目录下。"""
    ra, tf, tmp_path = agent
    d = tmp_path / "docs"
    d.mkdir()
    (d / "a.md").write_text("x", encoding="utf-8")
    ra._set_session_id("s1")
    tf.rename_file.func("docs/a.md", "b.md")
    assert (d / "b.md").exists()
    assert not (d / "a.md").exists()


# ---------------------------------------------------------------- rename_directory 工具

def test_rename_directory_migrates_dirty_under_prefix(agent):
    """rename_directory：目录下所有未保存文件的状态迁移到新目录前缀。"""
    ra, tf, tmp_path = agent
    d = tmp_path / "docs"
    d.mkdir()
    (d / "a.md").write_text("A", encoding="utf-8")
    (d / "b.md").write_text("B", encoding="utf-8")
    ra._set_session_id("s1")
    ra.editor_state.EditorState.mark_dirty("s1", "docs/a.md", "A*", d / "a.md")
    ra.editor_state.EditorState.mark_dirty("s1", "docs/b.md", "B*", d / "b.md")

    msg = tf.rename_directory.func("docs", "notes")
    assert "重命名" in msg
    assert (tmp_path / "notes").is_dir()
    assert ra.editor_state.EditorState.dirty_paths("s1") == ["notes/a.md", "notes/b.md"]


def test_rename_directory_rejects_root(agent):
    """rename_directory：不允许重命名根目录。"""
    ra, tf, tmp_path = agent
    ra._set_session_id("s1")
    msg = tf.rename_directory.func("", "x")
    assert "根目录" in msg


# ---------------------------------------------------------------- 文件名回退解析

def test_safe_resolve_falls_back_to_basename(agent):
    """_safe_resolve：LLM 只传文件名时，在资产树中搜索唯一匹配文件。"""
    ra, tf, tmp_path = agent
    d = tmp_path / "docs"
    d.mkdir()
    (d / "plan.md").write_text("x", encoding="utf-8")
    ra._set_session_id("s1")
    # 只传文件名（不含目录），应能找到 docs/plan.md
    target = tf._safe_resolve("plan.md", must_exist=True)
    assert target is not None
    assert target.name == "plan.md"
    assert target.parent.name == "docs"


def test_safe_resolve_basename_ambiguous_returns_none(agent):
    """_safe_resolve：同名文件存在于多个目录时，回退搜索返回 None（不歧义）。"""
    ra, tf, tmp_path = agent
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    (tmp_path / "a" / "x.md").write_text("1", encoding="utf-8")
    (tmp_path / "b" / "x.md").write_text("2", encoding="utf-8")
    ra._set_session_id("s1")
    assert tf._safe_resolve("x.md", must_exist=True) is None


def test_rename_file_with_basename_finds_subdir_file(agent):
    """rename_file：LLM 只传文件名时，能找到子目录中的文件并重命名，状态迁移用真实路径。"""
    ra, tf, tmp_path = agent
    d = tmp_path / "docs"
    d.mkdir()
    (d / "old.md").write_text("content", encoding="utf-8")
    ra._set_session_id("s1")
    ra.editor_state.EditorState.set_current("s1", "docs/old.md", "old.md", True, d / "old.md")
    ra.editor_state.EditorState.mark_dirty("s1", "docs/old.md", "dirty", d / "old.md")

    # 只传文件名 "old.md"（不含 docs/ 前缀），应能正确找到并重命名
    msg = tf.rename_file.func("old.md", "new.md")
    assert "重命名" in msg
    assert not (d / "old.md").exists()
    assert (d / "new.md").exists()
    # 状态迁移到真实的新路径 docs/new.md
    assert ra.editor_state.EditorState.dirty_paths("s1") == ["docs/new.md"]
    cur = ra.editor_state.EditorState.get_current("s1")
    assert cur["path"] == "docs/new.md"


def test_read_file_with_basename_finds_subdir_file(agent):
    """read_file：LLM 只传文件名时，能找到子目录中的文件并读取内容。"""
    ra, tf, tmp_path = agent
    d = tmp_path / "docs"
    d.mkdir()
    (d / "plan.md").write_text("hello world", encoding="utf-8")
    ra._set_session_id("s1")
    # 只传文件名 "plan.md"（不含 docs/ 前缀）
    content = tf.read_file.func("plan.md")
    assert content == "hello world"


def test_delete_file_with_basename_finds_subdir_file(agent):
    """delete_file：LLM 只传文件名时，能找到并删除子目录中的文件。"""
    ra, tf, tmp_path = agent
    d = tmp_path / "docs"
    d.mkdir()
    (d / "plan.md").write_text("x", encoding="utf-8")
    ra._set_session_id("s1")
    msg = tf.delete_file.func("plan.md")
    assert "已删除" in msg
    assert not (d / "plan.md").exists()


def test_write_file_content_editing_mode_only_writes_memory(agent):
    """write_file_content 写入当前**编辑态**文件时：只写内存（dirty+pending），不写磁盘。"""
    ra, tf, tmp_path = agent
    f = tmp_path / "a.md"
    f.write_text("old disk", encoding="utf-8")
    ra._set_session_id("s1")
    ra.editor_state.EditorState.set_current("s1", "a.md", "a.md", True, f)
    msg = tf.write_file_content.func("a.md", "new memory")
    assert "未保存" in msg
    # 磁盘内容不变
    assert f.read_text(encoding="utf-8") == "old disk"
    # 内存 dirty + pending 已设置
    assert ra.editor_state.EditorState.dirty_paths("s1") == ["a.md"]
    pend = ra.editor_state.EditorState.pop_pending("s1")
    assert pend is not None
    assert pend["content"] == "new memory"


def test_write_file_content_non_editing_writes_disk(agent):
    """write_file_content 写入当前**非编辑态**文件时：直接写磁盘。"""
    ra, tf, tmp_path = agent
    f = tmp_path / "a.md"
    f.write_text("old", encoding="utf-8")
    ra._set_session_id("s1")
    ra.editor_state.EditorState.set_current("s1", "a.md", "a.md", False, f)
    tf.write_file_content.func("a.md", "new disk")
    assert f.read_text(encoding="utf-8") == "new disk"
