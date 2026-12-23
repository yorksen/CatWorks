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
"""长期记忆文件存储与格式容错测试（AC-1/2/4/29/31）。"""

import logging

import pytest

from sources.core import memory_store as store


@pytest.fixture(autouse=True)
def memory_dirs(tmp_path, monkeypatch):
    memory = tmp_path / "Workspace" / "Memory"
    monkeypatch.setattr(store, "MEMORY_DIR", memory)
    monkeypatch.setattr(store, "SESSION_MEMORY_DIR", memory / "sessions")
    return memory


def test_ensure_creates_scaffold_and_is_idempotent(memory_dirs):
    path = store.ensure_file("session", "session_A-1")
    assert path.parent == memory_dirs / "sessions"
    assert store.SESSION_MEMORY_DIR.is_dir()
    assert path.read_text(encoding="utf-8") == store.skeleton("session")
    assert store.parse_entries(path.read_text(encoding="utf-8")) == []

    path.write_text("", encoding="utf-8")
    store.ensure_file("session", "session_A-1")
    assert path.read_text(encoding="utf-8") == ""  # 已存在空文件不自动补骨架。

    global_path = store.ensure_file("global")
    assert global_path == memory_dirs / "global.md"
    assert "全局记忆" in global_path.read_text(encoding="utf-8")
    assert "assets" not in path.parts and "SessionFiles" not in path.parts


@pytest.mark.parametrize("sid", [None, "", "__nosession__", "../x", "a/b", "甲", "a" * 65])
def test_session_path_rejects_invalid_sid(sid):
    with pytest.raises(ValueError):
        store.memory_path("session", sid)


def test_scope_and_session_isolation():
    a = store.memory_path("session", "A")
    b = store.memory_path("session", "B")
    assert a != b
    assert a.name == "A.md" and b.name == "B.md"
    with pytest.raises(ValueError):
        store.memory_path("unknown", "A")


def test_parse_entries_tolerates_user_formatting_and_fences():
    text = (
        "散文与标题\n## 改名小节\n- 用户喜欢咖啡  \n"
        "  - 缩进行不是条目\n-   \n| 表格 | 行 |\n"
        "```markdown\n- 代码示例不是记忆\n```\n"
        "- 用户喜欢咖啡  \n- 第二条\n普通段落"
    )
    assert store.parse_entries(text) == ["用户喜欢咖啡", "用户喜欢咖啡", "第二条"]
    assert store.parse_entries("# 只有标题\n普通文本") == []


def test_snapshot_read_non_utf8_and_bounded_read(memory_dirs, caplog):
    path = store.memory_path("session", "bytes")
    path.parent.mkdir(parents=True, exist_ok=True)
    original = b"- abc\xffdef\n-rest"
    path.write_bytes(original)

    with caplog.at_level(logging.WARNING):
        full = store.read_file("session", "bytes", max_bytes=None)
    assert "\ufffd" in full
    assert "非 UTF-8" in caplog.text
    snap = store.snapshot("session", "bytes", max_bytes=None)
    assert snap.exists is True and snap.size == len(original)
    assert isinstance(snap.mtime_ns, int) and snap.text == full

    caplog.clear()
    with caplog.at_level(logging.WARNING):
        clipped = store.read_file("session", "bytes", max_bytes=4)
    assert clipped == "- ab"
    assert "超过读取上限" in caplog.text
    assert path.read_bytes() == original  # 截断读取绝不截断文件本体。

    missing = store.snapshot("session", "missing")
    assert missing == store.MemorySnapshot("", None, False, 0)


def test_atomic_write_mtime_guard_and_no_temp_left(memory_dirs):
    path = store.ensure_file("session", "atomic")
    before = store.snapshot("session", "atomic")
    assert store.write_text("session", "- new\n", "atomic",
                            expected_mtime_ns=before.mtime_ns)
    assert path.read_text(encoding="utf-8") == "- new\n"
    assert not store.write_text("session", "lost", "atomic",
                                expected_mtime_ns=before.mtime_ns)
    assert path.read_text(encoding="utf-8") == "- new\n"
    assert list(path.parent.glob("*.tmp")) == []

    assert not store.write_text("session", "no", "missing", expected_mtime_ns=123)
    assert not store.memory_path("session", "missing").exists()


def test_explicit_none_mtime_guard_protects_concurrent_create(memory_dirs):
    """显式 None 表示基于“文件不存在”的快照写入，不覆盖并发新建内容。"""
    path = store.memory_path("session", "new-file")
    assert store.write_text("session", "- first\n", "new-file", expected_mtime_ns=None)
    assert not store.write_text("session", "- overwrite\n", "new-file",
                                expected_mtime_ns=None)
    assert path.read_text(encoding="utf-8") == "- first\n"
    # 省略校验参数仍是无条件写入，供清空、导入等明确覆盖路径使用。
    assert store.write_text("session", "- explicit overwrite\n", "new-file")


def test_clear_and_delete_only_affect_target_session(memory_dirs):
    other = store.ensure_file("session", "other")
    global_path = store.ensure_file("global")
    other.write_text("- other\n", encoding="utf-8")
    global_path.write_text("- global\n", encoding="utf-8")

    cleared = store.clear_session("target")
    assert cleared.exists() and cleared.read_text(encoding="utf-8") == ""
    store.write_text("session", "- target", "target")
    assert store.clear_session("target").read_text(encoding="utf-8") == ""
    assert other.read_text(encoding="utf-8") == "- other\n"
    assert global_path.read_text(encoding="utf-8") == "- global\n"

    store.delete_session("target")
    store.delete_session("target")  # 幂等。
    assert not cleared.exists()
    assert other.exists() and global_path.exists()
