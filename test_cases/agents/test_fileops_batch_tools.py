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
"""P1 局部编辑工具测试（read_lines / replace_lines / patch_file）。

对应 specs/done/大模型资产文件操作工具.md 的「局部编辑」类工具，覆盖：

- read_lines：1-based 行号区间读取、行号前缀、总行数元信息、end 越界截断提示、
  start 越界报错、优先读取编辑缓存；
- replace_lines：区间替换（行数可变）、content 为空即删除区间、end 超总行数截断、
  start 越界报错且不改文件、编辑态/未保存内容只写内存；
- patch_file：多操作一次原子应用且位置互不顶偏、任一失败整体回滚、区间重叠回滚、
  支持 JSON 字符串输入、空数组无操作、不支持的 op 报错、编辑态只写内存；
- file_ops 标记记录。
"""

import pytest

from sources.agents import react_agent as ra
from sources.agents import tools_fileops as tf


SID = "s-batch"


@pytest.fixture()
def agent(editor_state_module, tmp_path):
    """注入资产根目录与会话 id 并复位 contextvars；用例结束后清理。"""
    ra._set_assets_root(tmp_path)
    ra._set_session_id(SID)
    ra._reset_file_ops_ctx()
    yield ra, tmp_path
    ra._set_assets_root(None)
    ra._set_session_id(None)
    ra._reset_file_ops_ctx()


def _write(agent, rel, text):
    _ra, root = agent
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def _set_editing(editor_state_module, rel, abs_path, editing=True):
    editor_state_module.set_current(SID, rel, rel.split("/")[-1], editing, str(abs_path))


# ------------------------- read_lines -------------------------

def test_read_lines_returns_numbered_range(agent):
    _write(agent, "note.md", "第一行\n第二行\n第三行\n第四行\n")
    out = tf.read_lines.func("note.md", start=2, end=3)
    assert "2| 第二行" in out and "3| 第三行" in out
    assert "1| 第一行" not in out and "4| 第四行" not in out
    assert "共 4 行" in out and "第 2~3 行" in out


def test_read_lines_default_reads_to_end(agent):
    _write(agent, "note.md", "a\nb\nc\n")
    out = tf.read_lines.func("note.md")
    assert "1| a" in out and "3| c" in out and "共 3 行" in out


def test_read_lines_end_beyond_total_is_truncated(agent):
    _write(agent, "note.md", "a\nb\n")
    out = tf.read_lines.func("note.md", start=1, end=99)
    assert "2| b" in out
    assert "超出总行数" in out and "共 2 行" in out


def test_read_lines_start_out_of_range_returns_error(agent):
    _write(agent, "note.md", "a\n")
    out = tf.read_lines.func("note.md", start=5)
    assert "错误" in out and "超出文件总行数" in out


def test_read_lines_prefers_dirty_cache(agent, editor_state_module):
    _ra, root = agent
    p = _write(agent, "note.md", "磁盘旧内容\n")
    editor_state_module.mark_dirty(SID, "note.md", "缓存第一行\n缓存第二行\n", p)
    out = tf.read_lines.func("note.md")
    assert "缓存第一行" in out and "磁盘旧内容" not in out


def test_read_lines_missing_file_returns_error(agent):
    out = tf.read_lines.func("不存在.md")
    assert "错误" in out


# ------------------------- replace_lines -------------------------

def test_replace_lines_writes_disk_with_line_count_change(agent):
    _ra, root = agent
    _write(agent, "note.md", "a\nb\nc\nd\n")
    msg = tf.replace_lines.func("note.md", start=2, end=3, content="B1\nB2\nB3")
    assert "已替换行区间" in msg and "第 2~3 行" in msg
    assert "未保存" not in msg
    assert (root / "note.md").read_text(encoding="utf-8") == "a\nB1\nB2\nB3\nd\n"


def test_replace_lines_empty_content_deletes_range(agent):
    _ra, root = agent
    _write(agent, "note.md", "a\nb\nc\n")
    msg = tf.replace_lines.func("note.md", start=2, end=2, content="")
    assert "已替换行区间" in msg
    assert (root / "note.md").read_text(encoding="utf-8") == "a\nc\n"


def test_replace_lines_end_beyond_total_is_clamped(agent):
    _ra, root = agent
    _write(agent, "note.md", "a\nb\n")
    tf.replace_lines.func("note.md", start=2, end=99, content="B")
    assert (root / "note.md").read_text(encoding="utf-8") == "a\nB\n"


def test_replace_lines_start_out_of_range_keeps_file(agent):
    _ra, root = agent
    original = "a\nb\n"
    _write(agent, "note.md", original)
    msg = tf.replace_lines.func("note.md", start=5, end=6, content="x")
    assert "错误" in msg and "超出文件总行数" in msg
    assert (root / "note.md").read_text(encoding="utf-8") == original


def test_replace_lines_editing_state_writes_memory_only(agent, editor_state_module):
    _ra, root = agent
    p = _write(agent, "note.md", "a\nb\n")
    _set_editing(editor_state_module, "note.md", p)
    msg = tf.replace_lines.func("note.md", start=2, end=2, content="B")
    assert "未保存" in msg
    assert (root / "note.md").read_text(encoding="utf-8") == "a\nb\n"
    assert editor_state_module.get_dirty(SID, "note.md") == "a\nB\n"
    editor_state_module.save(SID, "note.md")
    assert (root / "note.md").read_text(encoding="utf-8") == "a\nB\n"


def test_replace_lines_uses_dirty_content_as_base(agent, editor_state_module):
    _ra, root = agent
    p = _write(agent, "note.md", "磁盘行1\n磁盘行2\n")
    editor_state_module.mark_dirty(SID, "note.md", "缓存行1\n缓存行2\n", p)
    tf.replace_lines.func("note.md", start=2, end=2, content="缓存行2改")
    assert editor_state_module.get_dirty(SID, "note.md") == "缓存行1\n缓存行2改\n"


# ------------------------- patch_file -------------------------

_BASE = "# 标题\nalpha 旧值\n第三行\n第四行\n"


def test_patch_file_applies_multiple_ops_without_position_drift(agent):
    _ra, root = agent
    _write(agent, "doc.md", _BASE)
    msg = tf.patch_file.func("doc.md", [
        {"op": "replace", "old": "alpha 旧值", "new": "alpha 新值"},
        {"op": "insert_after", "anchor": "alpha 旧值\n", "content": "新增段落\n"},
        {"op": "replace_lines", "start": 4, "end": 4, "content": "第四行改"},
    ])
    assert "已应用 3 处修改" in msg
    assert (root / "doc.md").read_text(encoding="utf-8") == \
        "# 标题\nalpha 新值\n新增段落\n第三行\n第四行改\n"


def test_patch_file_failure_rolls_back_everything(agent):
    _ra, root = agent
    _write(agent, "doc.md", _BASE)
    msg = tf.patch_file.func("doc.md", [
        {"op": "replace", "old": "alpha 旧值", "new": "alpha 新值"},
        {"op": "insert_after", "anchor": "不存在的锚点", "content": "x"},
    ])
    assert "错误" in msg and "第 1 项" in msg and "原子回滚" in msg
    assert (root / "doc.md").read_text(encoding="utf-8") == _BASE


def test_patch_file_overlapping_ranges_rolls_back(agent):
    _ra, root = agent
    _write(agent, "doc.md", _BASE)
    msg = tf.patch_file.func("doc.md", [
        {"op": "replace_lines", "start": 1, "end": 2, "content": "X"},
        {"op": "replace_lines", "start": 2, "end": 3, "content": "Y"},
    ])
    assert "错误" in msg and "重叠" in msg
    assert (root / "doc.md").read_text(encoding="utf-8") == _BASE


def test_patch_file_accepts_json_string(agent):
    _ra, root = agent
    _write(agent, "doc.md", "a\nb\n")
    msg = tf.patch_file.func("doc.md", '[{"op":"replace","old":"a","new":"A"}]')
    assert "已应用 1 处修改" in msg
    assert (root / "doc.md").read_text(encoding="utf-8") == "A\nb\n"


def test_patch_file_empty_diffs_noop(agent):
    _ra, root = agent
    _write(agent, "doc.md", "a\n")
    msg = tf.patch_file.func("doc.md", [])
    assert "无操作" in msg
    assert (root / "doc.md").read_text(encoding="utf-8") == "a\n"


def test_patch_file_unsupported_op_rolls_back(agent):
    _ra, root = agent
    _write(agent, "doc.md", "a\n")
    msg = tf.patch_file.func("doc.md", [{"op": "move", "old": "a"}])
    assert "错误" in msg and "不支持的 op" in msg
    assert (root / "doc.md").read_text(encoding="utf-8") == "a\n"


def test_patch_file_editing_state_writes_memory_only(agent, editor_state_module):
    _ra, root = agent
    p = _write(agent, "doc.md", "a\nb\n")
    _set_editing(editor_state_module, "doc.md", p)
    msg = tf.patch_file.func("doc.md", [
        {"op": "replace", "old": "a", "new": "A"},
        {"op": "delete", "old": "b\n"},
    ])
    assert "未保存" in msg
    assert (root / "doc.md").read_text(encoding="utf-8") == "a\nb\n"
    assert editor_state_module.get_dirty(SID, "doc.md") == "A\n"
    assert ra._file_ops_flagged()
