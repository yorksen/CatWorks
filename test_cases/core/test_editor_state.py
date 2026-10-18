"""editor_state 单元测试。

覆盖：当前打开文件状态、未保存内容（版本与冲突）、pending 待刷新、
外部变更检测（一次性信号 / 编辑态基线保持）、内容写入分流、
存档（写盘 / 版本冲突 / 失败回填）、会话隔离与并发安全。
"""

import os
import threading
import time


# ---------------------------------------------------------------- 当前打开文件

def test_set_and_get_current(editor_state_module, tmp_path):
    es = editor_state_module.EditorState
    f = tmp_path / "a.md"
    f.write_text("hi", encoding="utf-8")

    es.set_current("s1", "a.md", "a.md", False, f)
    assert es.get_current("s1") == {
        "path": "a.md", "filename": "a.md", "editing": False, "dirty": False,
    }
    assert es.get_current("s2") is None


def test_set_current_ignores_empty(editor_state_module):
    es = editor_state_module.EditorState
    es.set_current("", "a.md", "a.md", False, None)
    es.set_current("s1", "", "a.md", False, None)
    assert es.get_current("s1") is None


def test_filename_falls_back_to_path_name(editor_state_module, tmp_path):
    es = editor_state_module.EditorState
    es.set_current("s1", "dir/b.md", "", False, tmp_path / "dir" / "b.md")
    assert es.get_current("s1")["filename"] == "b.md"


def test_set_editing_updates_only_editing(editor_state_module, tmp_path):
    es = editor_state_module.EditorState
    f = tmp_path / "a.md"
    f.write_text("x", encoding="utf-8")
    es.set_current("s1", "a.md", "a.md", False, f)

    es.set_editing("s1", True)
    cur = es.get_current("s1")
    assert cur["editing"] is True
    assert cur["path"] == "a.md"

    es.set_editing("s9", True)          # 无当前文件：静默忽略
    assert es.get_current("s9") is None


def test_clear_current_keeps_dirty(editor_state_module, tmp_path):
    es = editor_state_module.EditorState
    f = tmp_path / "a.md"
    f.write_text("x", encoding="utf-8")
    es.set_current("s1", "a.md", "a.md", True, f)
    es.mark_dirty("s1", "a.md", "编辑中", f)

    es.clear_current("s1")
    assert es.get_current("s1") is None
    assert es.get_dirty("s1", "a.md") == "编辑中"      # 未保存内容保留


# ---------------------------------------------------------------- 未保存内容

def test_dirty_queries_and_dirty_flag(editor_state_module, tmp_path):
    es = editor_state_module.EditorState
    f = tmp_path / "a.md"
    es.set_current("s1", "a.md", "a.md", True, f)
    assert es.get_current("s1")["dirty"] is False

    es.mark_dirty("s1", "a.md", "v1", f)
    assert es.get_current("s1")["dirty"] is True
    assert es.dirty_paths("s1") == ["a.md"]
    assert es.dirty_sessions() == ["s1"]
    assert es.has_any_dirty() is True

    es.clear_dirty("s1", "a.md")
    assert es.get_dirty("s1", "a.md") is None
    assert es.dirty_paths("s1") == []
    assert es.dirty_sessions() == []
    assert es.has_any_dirty() is False


def test_mark_dirty_version_increments_and_conflict(editor_state_module, tmp_path):
    es = editor_state_module.EditorState
    f = tmp_path / "a.md"

    assert es.mark_dirty("s1", "a.md", "v1", f) == 1
    assert es.mark_dirty("s1", "a.md", "v2", f) == 2
    # 期望版本已过期：拒绝写入，返回 None，内容保持不变
    assert es.mark_dirty("s1", "a.md", "v3", f, expect_version=1) is None
    assert es.get_dirty("s1", "a.md") == "v2"


def test_session_isolation_same_path(editor_state_module, tmp_path):
    es = editor_state_module.EditorState
    f = tmp_path / "a.md"
    es.mark_dirty("s1", "a.md", "S1", f)
    es.mark_dirty("s2", "a.md", "S2", f)

    assert es.get_dirty("s1", "a.md") == "S1"
    assert es.get_dirty("s2", "a.md") == "S2"
    assert sorted(es.dirty_sessions()) == ["s1", "s2"]

    es.clear_dirty("s1", "a.md")
    assert es.get_dirty("s1", "a.md") is None
    assert es.get_dirty("s2", "a.md") == "S2"          # s2 不受影响


def test_dirty_paths_sorted_and_scoped(editor_state_module, tmp_path):
    es = editor_state_module.EditorState
    es.mark_dirty("s1", "b.md", "b", tmp_path / "b.md")
    es.mark_dirty("s1", "a.md", "a", tmp_path / "a.md")
    es.mark_dirty("s2", "c.md", "c", tmp_path / "c.md")

    assert es.dirty_paths("s1") == ["a.md", "b.md"]
    assert es.dirty_paths("s2") == ["c.md"]


# ---------------------------------------------------------------- pending

def test_pending_lifecycle(editor_state_module):
    es = editor_state_module.EditorState
    assert es.pop_pending("s1") is None

    es.set_pending("s1", "a.md", "内容")
    assert es.pop_pending("s1") == {"path": "a.md", "content": "内容"}
    assert es.pop_pending("s1") is None                  # 弹即清

    es.set_pending("s1", "a.md", "内容2")
    es.clear_pending("s1", "other.md")                   # 路径不匹配：不清
    assert es.pop_pending("s1") == {"path": "a.md", "content": "内容2"}


def test_clear_pending_without_path_always_clears(editor_state_module):
    es = editor_state_module.EditorState
    es.set_pending("s1", "a.md", "内容")
    es.clear_pending("s1")
    assert es.pop_pending("s1") is None


# ---------------------------------------------------------------- 外部变更检测

def test_check_external_change_without_current(editor_state_module):
    es = editor_state_module.EditorState
    assert es.check_external_change("s1") is None


def test_external_change_is_one_shot(editor_state_module, tmp_path):
    es = editor_state_module.EditorState
    f = tmp_path / "a.md"
    f.write_text("v1", encoding="utf-8")
    es.set_current("s1", "a.md", "a.md", False, f)
    assert es.check_external_change("s1")["changed"] is False

    # 外部程序改写文件（显式推进 mtime，保证检测到变化）
    f.write_text("v2", encoding="utf-8")
    future = time.time() + 10
    os.utime(f, (future, future))

    assert es.check_external_change("s1") == {
        "path": "a.md", "changed": True, "editing": False,
    }
    # 一次性信号：再次调用不再报告
    assert es.check_external_change("s1")["changed"] is False


def test_external_change_while_editing_keeps_editing_flag(editor_state_module, tmp_path):
    """编辑态下外部变更仍被记录，且不改变编辑态（由前端按编辑态忽略刷新）。"""
    es = editor_state_module.EditorState
    f = tmp_path / "a.md"
    f.write_text("v1", encoding="utf-8")
    es.set_current("s1", "a.md", "a.md", False, f)
    assert es.check_external_change("s1")["changed"] is False

    es.set_editing("s1", True)          # 进入编辑态：不重置 mtime 基线
    f.write_text("v2", encoding="utf-8")
    future = time.time() + 10
    os.utime(f, (future, future))

    res = es.check_external_change("s1")
    assert res["editing"] is True
    assert res["changed"] is True


def test_switching_file_resets_baseline(editor_state_module, tmp_path):
    es = editor_state_module.EditorState
    a = tmp_path / "a.md"
    b = tmp_path / "b.md"
    a.write_text("a", encoding="utf-8")
    b.write_text("b", encoding="utf-8")

    es.set_current("s1", "a.md", "a.md", False, a)
    assert es.check_external_change("s1")["changed"] is False

    es.set_current("s1", "b.md", "b.md", False, b)
    assert es.get_current("s1")["path"] == "b.md"
    assert es.check_external_change("s1")["changed"] is False


# ---------------------------------------------------------------- 内容写入分流

def test_update_content_non_editing_writes_disk(editor_state_module, tmp_path):
    es = editor_state_module.EditorState
    f = tmp_path / "a.md"
    f.write_text("old", encoding="utf-8")
    past = time.time() - 100
    os.utime(f, (past, past))
    es.set_current("s1", "a.md", "a.md", False, f)
    assert es.check_external_change("s1")["changed"] is False

    res = es.update_content("s1", "a.md", "new", f, False)
    assert res == {"saved": True, "length": 3}
    assert f.read_text(encoding="utf-8") == "new"
    assert es.get_dirty("s1", "a.md") is None            # 非编辑态不产生未保存
    assert es.pop_pending("s1") is None
    # 不同步基线：前端轮询可感知本次写入并刷新显示
    assert es.check_external_change("s1")["changed"] is True


def test_update_content_editing_is_memory_only(editor_state_module, tmp_path):
    es = editor_state_module.EditorState
    f = tmp_path / "a.md"
    f.write_text("old", encoding="utf-8")
    es.set_current("s1", "a.md", "a.md", True, f)

    res = es.update_content("s1", "a.md", "内存内容", f, True)
    assert res == {"saved": False, "length": 4}
    assert f.read_text(encoding="utf-8") == "old"        # 不落盘
    assert es.get_dirty("s1", "a.md") == "内存内容"
    assert es.pop_pending("s1") == {"path": "a.md", "content": "内存内容"}


# ---------------------------------------------------------------- 存档

def test_save_without_dirty_is_noop(editor_state_module, tmp_path):
    es = editor_state_module.EditorState
    f = tmp_path / "a.md"
    f.write_text("x", encoding="utf-8")
    es.set_current("s1", "a.md", "a.md", True, f)

    assert es.save("s1") == {"ok": True, "path": "a.md", "saved": False, "version": 0}
    assert f.read_text(encoding="utf-8") == "x"


def test_save_without_open_file(editor_state_module):
    es = editor_state_module.EditorState
    res = es.save("s1")
    assert res["ok"] is False
    assert "没有打开的文件" in res["error"]


def test_save_writes_disk_and_clears_flags(editor_state_module, tmp_path):
    es = editor_state_module.EditorState
    f = tmp_path / "a.md"
    f.write_text("old", encoding="utf-8")
    es.set_current("s1", "a.md", "a.md", True, f)
    es.mark_dirty("s1", "a.md", "共有内容", f)
    es.set_pending("s1", "a.md", "共有内容")

    res = es.save("s1")
    assert res["ok"] is True and res["saved"] is True and res["path"] == "a.md"
    assert f.read_text(encoding="utf-8") == "共有内容"
    assert es.get_dirty("s1", "a.md") is None
    assert es.has_any_dirty() is False
    assert es.pop_pending("s1") is None                  # 存档同时清 pending


def test_save_content_param_overrides_memory(editor_state_module, tmp_path):
    es = editor_state_module.EditorState
    f = tmp_path / "a.md"
    f.write_text("disk", encoding="utf-8")
    es.set_current("s1", "a.md", "a.md", True, f)
    es.mark_dirty("s1", "a.md", "memory", f)

    res = es.save("s1", "a.md", content="editbox")
    assert res["ok"] is True
    assert f.read_text(encoding="utf-8") == "editbox"


def test_save_with_content_but_no_prior_dirty_uses_current_abs(editor_state_module, tmp_path):
    """用户直接点「完成」（无预先 mark_dirty），save(content=...) 须从 _current
    取 abs 路径写盘，不应报"文件路径未知"。"""
    es = editor_state_module.EditorState
    f = tmp_path / "a.md"
    f.write_text("disk", encoding="utf-8")
    es.set_current("s1", "a.md", "a.md", True, f)
    # 不调用 mark_dirty，直接 save 传入编辑框内容
    res = es.save("s1", "a.md", content="editbox")
    assert res["ok"] is True
    assert res["saved"] is True
    assert f.read_text(encoding="utf-8") == "editbox"


def test_save_version_conflict_rejected(editor_state_module, tmp_path):
    es = editor_state_module.EditorState
    f = tmp_path / "a.md"
    f.write_text("x", encoding="utf-8")
    es.set_current("s1", "a.md", "a.md", True, f)
    es.mark_dirty("s1", "a.md", "v1", f)                # version 1
    es.mark_dirty("s1", "a.md", "v2", f)                # version 2

    res = es.save("s1", "a.md", expect_version=1)
    assert res["ok"] is False
    assert "版本" in res["error"]
    assert es.get_dirty("s1", "a.md") == "v2"            # 未清除、未覆盖
    assert f.read_text(encoding="utf-8") == "x"


def test_save_disk_failure_backfills_dirty(editor_state_module, tmp_path):
    es = editor_state_module.EditorState
    missing = tmp_path / "no_such_dir" / "a.md"
    es.set_current("s1", "a.md", "a.md", True, missing)
    es.mark_dirty("s1", "a.md", "内容", missing)

    res = es.save("s1")
    assert res["ok"] is False
    assert es.get_dirty("s1", "a.md") == "内容"          # 写盘失败回填未保存内容


# ---------------------------------------------------------------- reset

def test_reset_clears_all_state(editor_state_module, tmp_path):
    es = editor_state_module.EditorState
    es.set_current("s1", "a.md", "a.md", True, tmp_path / "a.md")
    es.mark_dirty("s1", "a.md", "x", tmp_path / "a.md")
    es.set_pending("s1", "a.md", "x")

    es.reset()
    assert es.get_current("s1") is None
    assert es.get_dirty("s1", "a.md") is None
    assert es.pop_pending("s1") is None
    assert es.has_any_dirty() is False
    assert es.dirty_sessions() == []


# ---------------------------------------------------------------- 并发安全

def test_concurrent_sessions_are_isolated(editor_state_module, tmp_path):
    """两个会话并发编辑各自文件：互不阻塞、内容正确、无未保存残留。"""
    es = editor_state_module.EditorState
    files = {}
    for sid in ("sA", "sB"):
        f = tmp_path / f"{sid}.md"
        f.write_text("origin", encoding="utf-8")
        files[sid] = f
    errors = []

    def worker(sid):
        try:
            f = files[sid]
            rel = f.name
            es.set_current(sid, rel, rel, True, f)
            for i in range(200):
                es.mark_dirty(sid, rel, f"{sid}-{i}", f)
                es.pop_pending(sid)
            res = es.save(sid)
            assert res["ok"] is True
        except Exception as exc:                         # pragma: no cover
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(s,)) for s in ("sA", "sB")]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert errors == []
    assert files["sA"].read_text(encoding="utf-8") == "sA-199"
    assert files["sB"].read_text(encoding="utf-8") == "sB-199"
    assert es.has_any_dirty() is False


def test_has_any_dirty_snapshot_under_concurrency(editor_state_module, tmp_path):
    """has_any_dirty 在并发写入下始终反映真实状态（锁内快照）。"""
    es = editor_state_module.EditorState
    f = tmp_path / "a.md"
    es.mark_dirty("s1", "a.md", "常驻", f)               # s1 始终未保存

    stop = threading.Event()
    seen = []

    def reader():
        while not stop.is_set():
            seen.append(es.has_any_dirty())

    def writer():
        for i in range(500):
            es.mark_dirty("s2", "b.md", f"v{i}", tmp_path / "b.md")
        stop.set()

    t1 = threading.Thread(target=reader)
    t2 = threading.Thread(target=writer)
    t1.start()
    t2.start()
    t2.join()
    t1.join()

    assert seen and all(seen)


# ---------------------------------------------------------------- spec §3.4 内存保持

def test_reopen_file_after_close_keeps_dirty(editor_state_module, tmp_path):
    """关闭面板（close）后重新打开同一文件，未保存内容仍在且 dirty 回传。"""
    es = editor_state_module.EditorState
    f = tmp_path / "a.md"
    f.write_text("disk", encoding="utf-8")
    es.set_current("s1", "a.md", "a.md", True, f)
    es.mark_dirty("s1", "a.md", "未保存版", f)

    es.clear_current("s1")                            # 用户点返回关闭面板
    assert es.get_current("s1") is None

    es.set_current("s1", "a.md", "a.md", False, f)    # 再次双击打开
    cur = es.get_current("s1")
    assert cur["dirty"] is True
    assert es.get_dirty("s1", "a.md") == "未保存版"


def test_switching_files_keeps_each_dirty(editor_state_module, tmp_path):
    """同会话切换当前文件，各文件的未保存内容互不影响、均可返回。"""
    es = editor_state_module.EditorState
    a = tmp_path / "a.md"
    b = tmp_path / "b.md"
    a.write_text("a", encoding="utf-8")
    b.write_text("b", encoding="utf-8")

    es.set_current("s1", "a.md", "a.md", True, a)
    es.mark_dirty("s1", "a.md", "A*", a)
    es.set_current("s1", "b.md", "b.md", True, b)    # 切到 b
    es.mark_dirty("s1", "b.md", "B*", b)

    assert es.dirty_paths("s1") == ["a.md", "b.md"]

    es.set_current("s1", "a.md", "a.md", True, a)    # 切回 a
    assert es.get_dirty("s1", "a.md") == "A*"
    assert es.get_dirty("s1", "b.md") == "B*"


def test_session_disappears_from_dirty_sessions_after_last_save(editor_state_module, tmp_path):
    """会话下多个未保存文件：全部存档后会话才从未保存会话列表消失（§3.8）。"""
    es = editor_state_module.EditorState
    for name in ("a.md", "b.md"):
        f = tmp_path / name
        f.write_text("x", encoding="utf-8")
        es.set_current("s1", name, name, True, f)
        es.mark_dirty("s1", name, f"{name}*", f)

    assert es.dirty_sessions() == ["s1"]
    es.save("s1", "a.md")
    assert es.dirty_sessions() == ["s1"]             # 还有 b.md 未保存
    assert es.dirty_paths("s1") == ["b.md"]

    es.set_current("s1", "b.md", "b.md", True, tmp_path / "b.md")
    es.save("s1", "b.md")
    assert es.dirty_sessions() == []
    assert es.has_any_dirty() is False


# ---------------------------------------------------------------- spec §3.7 编辑态内存优先

def test_external_change_while_editing_keeps_memory_intact(editor_state_module, tmp_path):
    """编辑态下磁盘被外部改写：上报 changed + editing，但内存内容原封不动。"""
    es = editor_state_module.EditorState
    f = tmp_path / "a.md"
    f.write_text("disk-v1", encoding="utf-8")
    es.set_current("s1", "a.md", "a.md", True, f)
    es.mark_dirty("s1", "a.md", "我的编辑", f)

    f.write_text("外部程序写入", encoding="utf-8")
    future = time.time() + 10
    os.utime(f, (future, future))

    res = es.check_external_change("s1")
    assert res["changed"] is True and res["editing"] is True
    # 内存优先：未保存内容不被外部写入覆盖
    assert es.get_dirty("s1", "a.md") == "我的编辑"


def test_save_with_stale_disk_overwrites_with_memory(editor_state_module, tmp_path):
    """编辑期间磁盘被外部修改，存档时仍以内存内容写盘（§3.7）。"""
    es = editor_state_module.EditorState
    f = tmp_path / "a.md"
    f.write_text("disk-v1", encoding="utf-8")
    es.set_current("s1", "a.md", "a.md", True, f)
    es.mark_dirty("s1", "a.md", "内存为准", f)

    f.write_text("外部抢写", encoding="utf-8")
    future = time.time() + 10
    os.utime(f, (future, future))
    # 前端轮询观测到外部变更（但编辑态不刷新编辑框）
    assert es.check_external_change("s1")["changed"] is True

    res = es.save("s1")
    assert res["ok"] is True and res["saved"] is True
    assert f.read_text(encoding="utf-8") == "内存为准"
    # 存档后基线刷新：不会再把刚写入的内容误报为外部变更
    assert es.check_external_change("s1")["changed"] is False


def test_external_change_reported_after_leaving_edit_mode(editor_state_module, tmp_path):
    """编辑期间发生的外部变更，退出编辑态后仍应被检测到（切 editing 不重置基线）。

    且编辑态轮询期间信号持续保持（不被消费），退出编辑态被消费一次后即清，
    避免前端在浏览态反复刷新。
    """
    es = editor_state_module.EditorState
    f = tmp_path / "a.md"
    f.write_text("v1", encoding="utf-8")
    es.set_current("s1", "a.md", "a.md", False, f)
    assert es.check_external_change("s1")["changed"] is False

    es.set_editing("s1", True)
    f.write_text("v2", encoding="utf-8")
    future = time.time() + 10
    os.utime(f, (future, future))
    # 编辑态连续轮询：信号持续为真（前端忽略，但不能被提前消费）
    assert es.check_external_change("s1") == {
        "path": "a.md", "changed": True, "editing": True}
    assert es.check_external_change("s1")["changed"] is True

    es.set_editing("s1", False)                       # 用户未保存直接退出编辑态
    res = es.check_external_change("s1")
    assert res["editing"] is False and res["changed"] is True   # 触发一次浏览态刷新
    assert es.check_external_change("s1")["changed"] is False   # 消费即清


def test_mark_dirty_remembers_abs_path_across_updates(editor_state_module, tmp_path):
    """mark_dirty 首次带 abs 后，后续上报不带 abs 也能沿用到存档路径。"""
    es = editor_state_module.EditorState
    f = tmp_path / "a.md"
    es.mark_dirty("s1", "a.md", "v1", f)
    assert es.mark_dirty("s1", "a.md", "v2") == 2    # 不传 abs_path
    es.set_current("s1", "a.md", "a.md", True, f)

    res = es.save("s1")
    assert res["ok"] is True
    assert f.read_text(encoding="utf-8") == "v2"


# ---------------------------------------------------------------- spec §3.8 内容与磁盘一致时清除星号

def test_save_dirty_equal_to_disk_clears_flag_without_write(editor_state_module, tmp_path):
    """改了又改回原样：dirty 内容与磁盘一致时不写盘，但必须清除未保存标记。"""
    es = editor_state_module.EditorState
    f = tmp_path / "a.md"
    f.write_text("原文", encoding="utf-8")
    mtime_before = f.stat().st_mtime_ns
    es.set_current("s1", "a.md", "a.md", True, f)
    # 编辑过程上报过改动（触发星号），最终内容又回到与磁盘一致
    es.mark_dirty("s1", "a.md", "中间改动", f)
    es.mark_dirty("s1", "a.md", "原文", f)
    assert es.has_any_dirty() is True

    res = es.save("s1", "a.md", content="原文")
    assert res["ok"] is True and res["saved"] is False
    assert res.get("unchanged") is True
    # 未保存标记与会话星号必须清除
    assert es.get_dirty("s1", "a.md") is None
    assert es.dirty_sessions() == []
    assert es.has_any_dirty() is False
    # 没有真正写盘（mtime 不变）
    assert f.stat().st_mtime_ns == mtime_before
    assert f.read_text(encoding="utf-8") == "原文"
    # 基线已刷新：不会误报外部变更
    assert es.check_external_change("s1")["changed"] is False


def test_save_reverted_content_param_clears_flag(editor_state_module, tmp_path):
    """内存残留中间改动，完成时携带的编辑框文本已改回磁盘内容：同样清标记不写盘。"""
    es = editor_state_module.EditorState
    f = tmp_path / "a.md"
    f.write_text("X", encoding="utf-8")
    es.set_current("s1", "a.md", "a.md", True, f)
    es.mark_dirty("s1", "a.md", "中间改动", f)

    res = es.save("s1", "a.md", content="X")
    assert res["ok"] is True and res["saved"] is False
    assert res.get("unchanged") is True
    assert es.get_dirty("s1", "a.md") is None
    assert f.read_text(encoding="utf-8") == "X"


def test_save_equal_content_in_session_with_other_dirty_keeps_other_star(editor_state_module, tmp_path):
    """同会话另一文件仍未保存时，会话级星号保留；只清当前文件。"""
    es = editor_state_module.EditorState
    a = tmp_path / "a.md"
    b = tmp_path / "b.md"
    a.write_text("A", encoding="utf-8")
    b.write_text("B", encoding="utf-8")
    es.set_current("s1", "a.md", "a.md", True, a)
    es.mark_dirty("s1", "a.md", "A", a)               # 与磁盘一致的残留标记
    es.mark_dirty("s1", "b.md", "B*", b)              # 另一文件真有改动

    res = es.save("s1", "a.md", content="A")
    assert res["ok"] is True and res["saved"] is False
    assert es.dirty_paths("s1") == ["b.md"]
    assert es.dirty_sessions() == ["s1"]              # 会话红星仍在


# ---------------------------------------------------------------- 未保存目录路径（spec §3.11）

def test_dirty_dirs_root_level_file_marks_root_only(editor_state_module, tmp_path):
    """根目录下的未保存文件：仅根目录（空串）标红。"""
    es = editor_state_module.EditorState
    f = tmp_path / "a.md"
    f.write_text("A", encoding="utf-8")
    es.mark_dirty("s1", "a.md", "A*", f)
    assert es.dirty_dirs("s1") == {""}


def test_dirty_dirs_nested_file_marks_all_ancestors(editor_state_module, tmp_path):
    """深层未保存文件：从根到父目录的整条路径均标红（含直接父目录）。"""
    es = editor_state_module.EditorState
    f = tmp_path / "x.md"
    f.write_text("X", encoding="utf-8")
    es.mark_dirty("s1", "a/b/c/x.md", "X*", f)
    assert es.dirty_dirs("s1") == {"", "a", "a/b", "a/b/c"}


def test_dirty_dirs_multiple_files_union(editor_state_module, tmp_path):
    """多个未保存文件：祖先目录取并集。"""
    es = editor_state_module.EditorState
    f1 = tmp_path / "a.md"
    f2 = tmp_path / "b.md"
    f1.write_text("A", encoding="utf-8")
    f2.write_text("B", encoding="utf-8")
    es.mark_dirty("s1", "a/b/c.md", "A*", f1)
    es.mark_dirty("s1", "d/e.md", "B*", f2)
    assert es.dirty_dirs("s1") == {"", "a", "a/b", "d"}


def test_dirty_dirs_empty_when_no_dirty(editor_state_module):
    """无未保存文件时目录集合为空。"""
    es = editor_state_module.EditorState
    assert es.dirty_dirs("s1") == set()


def test_dirty_dirs_cleared_after_save(editor_state_module, tmp_path):
    """文件保存后，若路径上无其他未保存文件，目录标红消失。"""
    es = editor_state_module.EditorState
    a = tmp_path / "a.md"
    b = tmp_path / "b.md"
    a.write_text("A", encoding="utf-8")
    b.write_text("B", encoding="utf-8")
    es.set_current("s1", "a/b/a.md", "a.md", True, a)
    es.mark_dirty("s1", "a/b/a.md", "A*", a)
    es.mark_dirty("s1", "a/b/b.md", "B*", b)
    assert es.dirty_dirs("s1") == {"", "a", "a/b"}

    # 保存 a.md，b.md 仍未保存 → a/b 目录仍标红
    es.save("s1", "a/b/a.md", content="A*")
    assert es.dirty_dirs("s1") == {"", "a", "a/b"}

    # 保存 b.md → 路径上无未保存文件，目录标红消失
    es.set_current("s1", "a/b/b.md", "b.md", True, b)
    es.save("s1", "a/b/b.md", content="B*")
    assert es.dirty_dirs("s1") == set()


def test_dirty_dirs_session_isolated(editor_state_module, tmp_path):
    """不同会话的未保存目录互不干扰。"""
    es = editor_state_module.EditorState
    f = tmp_path / "x.md"
    f.write_text("X", encoding="utf-8")
    es.mark_dirty("s1", "a/b/x.md", "X*", f)
    assert es.dirty_dirs("s1") == {"", "a", "a/b"}
    assert es.dirty_dirs("s2") == set()


# ---------------------------------------------------------------- 重命名状态迁移

def test_rename_moves_dirty_to_new_path(editor_state_module, tmp_path):
    """文件重命名：未保存内容从旧路径迁移到新路径。"""
    es = editor_state_module.EditorState
    f = tmp_path / "a.md"
    f.write_text("A", encoding="utf-8")
    es.mark_dirty("s1", "a.md", "A*", f)
    assert es.dirty_paths("s1") == ["a.md"]

    es.rename("s1", "a.md", "b.md")
    assert es.dirty_paths("s1") == ["b.md"]
    assert es.get_dirty("s1", "b.md") is not None
    assert es.get_dirty("s1", "a.md") is None


def test_rename_updates_current_file(editor_state_module, tmp_path):
    """文件重命名：若该文件正被打开/编辑，current 状态同步更新。"""
    es = editor_state_module.EditorState
    f = tmp_path / "a.md"
    f.write_text("A", encoding="utf-8")
    es.set_current("s1", "a.md", "a.md", True, f)
    es.mark_dirty("s1", "a.md", "A*", f)

    es.rename("s1", "a.md", "b.md", f)
    cur = es.get_current("s1")
    assert cur["path"] == "b.md"
    assert cur["filename"] == "b.md"
    assert cur["editing"] is True
    assert es.dirty_paths("s1") == ["b.md"]


def test_rename_moves_pending_and_mtime(editor_state_module, tmp_path):
    """文件重命名：pending 与 mtime 基线一并迁移。"""
    es = editor_state_module.EditorState
    f = tmp_path / "a.md"
    f.write_text("A", encoding="utf-8")
    es.set_current("s1", "a.md", "a.md", False, f)
    es.set_pending("s1", "a.md", "pending content")

    es.rename("s1", "a.md", "b.md", f)
    pend = es.pop_pending("s1")
    assert pend["path"] == "b.md"
    assert pend["content"] == "pending content"


def test_rename_dir_migrates_all_under_prefix(editor_state_module, tmp_path):
    """目录重命名：该目录下所有文件的 dirty/current/pending 批量迁移到新前缀。"""
    es = editor_state_module.EditorState
    fa = tmp_path / "a.md"
    fb = tmp_path / "b.md"
    fa.write_text("A", encoding="utf-8")
    fb.write_text("B", encoding="utf-8")
    es.set_current("s1", "docs/a.md", "a.md", True, fa)
    es.mark_dirty("s1", "docs/a.md", "A*", fa)
    es.mark_dirty("s1", "docs/sub/b.md", "B*", fb)

    es.rename_dir("s1", "docs", "notes")
    assert es.dirty_paths("s1") == ["notes/a.md", "notes/sub/b.md"]
    cur = es.get_current("s1")
    assert cur["path"] == "notes/a.md"


def test_rename_dir_does_not_affect_other_paths(editor_state_module, tmp_path):
    """目录重命名：目录外的未保存文件不受影响。"""
    es = editor_state_module.EditorState
    fa = tmp_path / "a.md"
    fb = tmp_path / "b.md"
    fa.write_text("A", encoding="utf-8")
    fb.write_text("B", encoding="utf-8")
    es.mark_dirty("s1", "docs/a.md", "A*", fa)
    es.mark_dirty("s1", "other/b.md", "B*", fb)

    es.rename_dir("s1", "docs", "notes")
    assert es.dirty_paths("s1") == ["notes/a.md", "other/b.md"]


# ---------------------------------------------------------------- 删除后的状态清理（spec §3.12）

def test_on_deleted_closes_open_file_and_clears_cache(editor_state_module, tmp_path):
    """删除当前打开的文件：清 current、未保存内容、pending、mtime 基线，并置 closed 信号。"""
    es = editor_state_module.EditorState
    f = tmp_path / "a.md"
    f.write_text("old", encoding="utf-8")
    es.set_current("s1", "a.md", "a.md", True, f)
    es.mark_dirty("s1", "a.md", "未保存", f)
    es.set_pending("s1", "a.md", "未保存")

    closed = es.on_deleted("s1", "a.md", False)
    assert closed == ["a.md"]
    assert es.get_current("s1") is None
    assert es.get_dirty("s1", "a.md") is None
    assert es.pop_pending("s1") is None
    assert es.check_external_change("s1") is None      # mtime 基线一并清除
    assert es.dirty_sessions() == []
    assert es.pop_closed("s1") == {"path": "a.md", "is_dir": False}


def test_on_deleted_pop_closed_is_one_shot(editor_state_module, tmp_path):
    es = editor_state_module.EditorState
    f = tmp_path / "a.md"
    f.write_text("old", encoding="utf-8")
    es.set_current("s1", "a.md", "a.md", True, f)
    es.on_deleted("s1", "a.md", False)
    assert es.pop_closed("s1") is not None
    assert es.pop_closed("s1") is None


def test_on_deleted_other_file_keeps_open_panel(editor_state_module, tmp_path):
    """删除未打开的文件：不置关闭信号，当前文件与其未保存内容保留。"""
    es = editor_state_module.EditorState
    fa = tmp_path / "a.md"
    fb = tmp_path / "b.md"
    fa.write_text("A", encoding="utf-8")
    fb.write_text("B", encoding="utf-8")
    es.set_current("s1", "a.md", "a.md", True, fa)
    es.mark_dirty("s1", "a.md", "A*", fa)
    es.mark_dirty("s1", "b.md", "B*", fb)

    closed = es.on_deleted("s1", "b.md", False)
    assert closed == []
    assert es.get_current("s1")["path"] == "a.md"
    assert es.get_dirty("s1", "a.md") == "A*"
    assert es.get_dirty("s1", "b.md") is None           # 被删文件缓存清除
    assert es.pop_closed("s1") is None


def test_on_deleted_dir_closes_nested_open_file(editor_state_module, tmp_path):
    """删除目录：目录下已打开的文件面板关闭、缓存清除；目录外不受影响。"""
    es = editor_state_module.EditorState
    fa = tmp_path / "docs" / "a.md"
    fb = tmp_path / "other.md"
    fa.parent.mkdir(parents=True)
    fa.write_text("A", encoding="utf-8")
    fb.write_text("B", encoding="utf-8")
    es.set_current("s1", "docs/a.md", "a.md", True, fa)
    es.mark_dirty("s1", "docs/a.md", "A*", fa)
    es.mark_dirty("s1", "docs/sub/c.md", "C*", fa)
    es.mark_dirty("s1", "other.md", "B*", fb)

    closed = es.on_deleted("s1", "docs", True)
    assert closed == ["docs/a.md"]
    assert es.get_current("s1") is None
    assert es.dirty_paths("s1") == ["other.md"]
    assert es.pop_closed("s1") == {"path": "docs/a.md", "is_dir": True}


def test_on_deleted_without_session_or_path_is_noop(editor_state_module, tmp_path):
    es = editor_state_module.EditorState
    f = tmp_path / "a.md"
    f.write_text("A", encoding="utf-8")
    es.set_current("s1", "a.md", "a.md", True, f)
    assert es.on_deleted("", "a.md", False) == []
    assert es.on_deleted("s1", "", False) == []
    assert es.get_current("s1") is not None
    assert es.pop_closed("s1") is None


# ---------------------------------------------------------------- 删除会话清理

def test_purge_session_clears_all_its_state(editor_state_module, tmp_path):
    """删除会话：该会话的 current/dirty/pending/mtimes/closed 全部清除，
    其他会话的状态不受影响。"""
    es = editor_state_module.EditorState
    fa = tmp_path / "a.md"
    fa.write_text("A", encoding="utf-8")
    fb = tmp_path / "b.md"
    fb.write_text("B", encoding="utf-8")

    # 待删会话 s1：五类状态齐全
    es.set_current("s1", "docs/a.md", "a.md", True, fa)
    es.mark_dirty("s1", "docs/a.md", "未保存", fa)
    es.set_pending("s1", "docs/a.md", "LLM 写入")
    es.check_external_change("s1")          # 建立 mtime 基线
    es.on_deleted("s1", "docs/a.md", False)  # 产生 closed 一次性信号
    assert es.pop_closed("s1") is not None  # 先消费，再重新制造一个
    es.set_current("s1", "docs/a.md", "a.md", True, fa)
    # 再次构造 closed 信号
    es.on_deleted("s1", "docs/a.md", False)

    # 保留会话 s2：同样有 current/dirty
    es.set_current("s2", "b.md", "b.md", False, fb)
    es.mark_dirty("s2", "b.md", "B*", fb)

    es.purge_session("s1")

    assert es.get_current("s1") is None
    assert es.dirty_paths("s1") == []
    assert es.pop_pending("s1") is None
    assert es.pop_closed("s1") is None
    # s2 完好
    assert es.get_current("s2")["path"] == "b.md"
    assert es.dirty_paths("s2") == ["b.md"]
    assert es.dirty_sessions() == ["s2"]


def test_purge_session_empty_or_unknown_is_noop(editor_state_module, tmp_path):
    es = editor_state_module.EditorState
    f = tmp_path / "a.md"
    f.write_text("A", encoding="utf-8")
    es.set_current("s1", "a.md", "a.md", False, f)
    es.purge_session("")
    es.purge_session("nope")
    assert es.get_current("s1") is not None
