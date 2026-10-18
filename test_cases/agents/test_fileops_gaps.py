"""文件操作工具（tools_fileops）未覆盖条目补充测试（specs/大模型资产文件操作工具.md）。

已有 test_react_agent_tools.py / test_agent_copy_move.py 覆盖了协同编辑、复制/移动、
重命名与删除等条目；本文件只补差距：

- 17 个工具全部注册并可经 .func 调用；file_ops_guide 返回使用说明文本；
- create_directory：多级创建、已存在幂等、越界拒绝；
- create_file：自动补 .md 后缀、父目录自动创建、覆盖已存在文件、越界拒绝且
  不产生文件系统变更；
- list_directory：根目录/子目录列表（目录在前）、空目录、目录不存在、
  目标是文件、越界；
- read_file：正常读取、超长内容截断至 8000 字符并带截断标注、文件不存在、
  目标是目录、越界（../ 与绝对路径）；
- 任何越界路径调用返回错误，不产生文件系统变更；
- 纯读取类工具（list_directory/read_file）不触发本轮文件操作标记；
- 未注入资产根目录时各工具返回明确错误。
"""

import pytest

from sources.agents import react_agent as ra
from sources.agents import tools_fileops as tf


@pytest.fixture()
def agent(editor_state_module, tmp_path):
    """注入资产根目录与会话 id 并复位 contextvars；用例结束后清理。"""
    ra._set_assets_root(tmp_path)
    ra._set_session_id("s1")
    ra._reset_file_ops_ctx()
    yield ra, tmp_path
    ra._set_assets_root(None)
    ra._set_session_id(None)
    ra._reset_file_ops_ctx()


# 17 个资产文件操作工具（spec 工具清单）
_ALL_FILEOPS = {
    "file_ops_guide",
    "create_directory", "delete_directory", "rename_directory",
    "create_file", "delete_file", "write_file_content", "rename_file",
    "copy_file", "copy_directory", "move_file", "move_directory",
    "list_directory", "read_file",
    "get_current_asset_file", "list_unsaved_files", "save_asset_file",
}


# ---- 工具注册与指南

def test_all_17_fileops_tools_registered_and_callable():
    """17 个工具全部注册进 TOOLS，且每个都可经 .func 直接调用。"""
    assert len(_ALL_FILEOPS) == 17
    names = {t.name for t in ra.TOOLS}
    assert _ALL_FILEOPS <= names
    for t in ra.TOOLS:
        if t.name in _ALL_FILEOPS:
            assert callable(t.func)


def test_file_ops_guide_returns_usage_text():
    """file_ops_guide 返回工具使用说明文本。"""
    out = tf.file_ops_guide.func()
    assert isinstance(out, str) and len(out) > 100
    assert "create_file" in out and "write_file_content" in out


# ---- create_directory

def test_create_directory_multi_level(agent):
    """支持多级目录创建（父目录不存在时自动创建），并触发本轮文件操作标记。"""
    ra_, root = agent
    out = tf.create_directory.func("docs/notes/2026")
    assert out == "已创建目录：docs/notes/2026"
    assert (root / "docs/notes/2026").is_dir()
    assert ra_._file_ops_flagged() is True


def test_create_directory_existing_is_success(agent):
    """目录已存在时视为成功（幂等）。"""
    _, root = agent
    (root / "docs").mkdir()
    assert tf.create_directory.func("docs") == "已创建目录：docs"


def test_create_directory_out_of_root_rejected(agent):
    """越界路径返回错误，不产生文件系统变更。"""
    _, root = agent
    out = tf.create_directory.func("../escape")
    assert out.startswith("错误")
    assert not (root.parent / "escape").exists()


# ---- create_file

def test_create_file_auto_md_suffix(agent):
    """文件扩展名始终为 .md（自动补全）。"""
    _, root = agent
    out = tf.create_file.func("notes", "内容")
    assert out == "已创建文件：notes.md"
    assert (root / "notes.md").read_text(encoding="utf-8") == "内容"


def test_create_file_creates_parent_dirs(agent):
    """父目录不存在时自动创建。"""
    _, root = agent
    out = tf.create_file.func("a/b/plan.md", "x")
    # Windows 下返回的相对路径使用反斜杠，只断言关键部分
    assert "已创建文件" in out and "plan.md" in out
    assert (root / "a/b/plan.md").is_file()


def test_create_file_overwrites_existing(agent):
    """文件已存在则覆盖写入。"""
    _, root = agent
    tf.create_file.func("a.md", "旧")
    tf.create_file.func("a.md", "新")
    assert (root / "a.md").read_text(encoding="utf-8") == "新"


def test_create_file_out_of_root_rejected_no_fs_change(agent):
    """越界路径（../）返回错误，不产生文件系统变更。"""
    _, root = agent
    out = tf.create_file.func("../evil.md", "x")
    assert out.startswith("错误")
    assert not (root.parent / "evil.md").exists()


def test_create_file_absolute_path_rejected(agent):
    """越界路径（资产目录外的绝对路径）返回错误，不产生文件系统变更。"""
    _, root = agent
    target = root.parent / "abs_evil_9f8e7d.md"
    out = tf.create_file.func(str(target), "x")
    assert out.startswith("错误")
    assert not target.exists()


# ---- list_directory

def test_list_directory_root_dirs_first(agent):
    """列出根目录内容：目录在前、文件在后，各带类型标识。"""
    _, root = agent
    (root / "docs").mkdir()
    (root / "a.md").write_text("x", encoding="utf-8")
    out = tf.list_directory.func("")
    assert "目录「根目录」内容" in out
    assert "[目录] docs" in out
    assert "[文件] a.md" in out
    assert out.index("[目录] docs") < out.index("[文件] a.md")


def test_list_directory_subdirectory(agent):
    _, root = agent
    (root / "docs").mkdir()
    (root / "docs" / "b.md").write_text("x", encoding="utf-8")
    out = tf.list_directory.func("docs")
    assert "目录「docs」内容" in out and "[文件] b.md" in out


def test_list_directory_empty(agent):
    _, root = agent
    (root / "empty").mkdir()
    assert tf.list_directory.func("empty") == "目录「empty」为空。"


def test_list_directory_not_exist(agent):
    agent_root = agent[1]
    assert "不存在" in tf.list_directory.func("ghost")


def test_list_directory_target_is_file(agent):
    _, root = agent
    (root / "a.md").write_text("x", encoding="utf-8")
    assert "不是目录" in tf.list_directory.func("a.md")


def test_list_directory_out_of_root_rejected(agent):
    out = tf.list_directory.func("../")
    assert out.startswith("错误")


def test_list_directory_does_not_flag_file_ops(agent):
    """纯读取操作不触发本轮文件操作标记（不引起文件树刷新）。"""
    ra_, root = agent
    (root / "a.md").write_text("x", encoding="utf-8")
    tf.list_directory.func("")
    assert ra_._file_ops_flagged() is False


# ---- read_file

def test_read_file_returns_content(agent):
    _, root = agent
    (root / "a.md").write_text("你好，世界", encoding="utf-8")
    assert tf.read_file.func("a.md") == "你好，世界"


def test_read_file_truncates_over_8000_chars(agent):
    """单次最多返回 8000 字符，超出截断并标注。"""
    _, root = agent
    (root / "big.md").write_text("文" * 9000, encoding="utf-8")
    out = tf.read_file.func("big.md")
    assert out.startswith("文" * 100)
    assert "文" * 8001 not in out
    assert "已截断" in out and "8000" in out


def test_read_file_not_exist(agent):
    assert "不存在" in tf.read_file.func("ghost.md")


def test_read_file_target_is_directory(agent):
    _, root = agent
    (root / "docs").mkdir()
    assert "不是文件" in tf.read_file.func("docs")


def test_read_file_out_of_root_rejected(agent):
    """越界（../）返回错误。"""
    _, root = agent
    (root.parent / "outside_read_7c6b5a.md").write_text("x", encoding="utf-8")
    try:
        assert tf.read_file.func("../outside_read_7c6b5a.md").startswith("错误")
    finally:
        (root.parent / "outside_read_7c6b5a.md").unlink()


def test_read_file_absolute_path_rejected(agent):
    """越界（绝对路径）返回错误。"""
    _, root = agent
    target = root.parent / "abs_read_7c6b5a.md"
    target.write_text("x", encoding="utf-8")
    try:
        assert tf.read_file.func(str(target)).startswith("错误")
    finally:
        target.unlink()


def test_read_file_does_not_flag_file_ops(agent):
    ra_, root = agent
    (root / "a.md").write_text("x", encoding="utf-8")
    tf.read_file.func("a.md")
    assert ra_._file_ops_flagged() is False


# ---- 未注入资产根目录

def test_tools_report_missing_assets_root():
    """未指定当前会话资产目录时，各工具返回明确错误。"""
    ra._set_assets_root(None)
    try:
        assert "未指定当前会话资产目录" in tf.create_directory.func("d")
        assert "未指定当前会话资产目录" in tf.create_file.func("a.md", "x")
        assert "未指定当前会话资产目录" in tf.list_directory.func("")
        assert "未指定当前会话资产目录" in tf.read_file.func("a.md")
    finally:
        pass
