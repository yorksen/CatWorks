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
"""局部编辑文件操作工具测试（replace_text / insert_after / insert_before）。

对应 specs/done/大模型资产文件操作工具.md 中新增的「局部编辑」类工具，覆盖：

- replace_text：唯一匹配替换、未匹配报错、多处匹配报候选行号、count=-1 全部替换、
  count>1 限量替换、count=0/old 为空报错、new 为空即删除；
- insert_after / insert_before：唯一锚点插入位置正确、未匹配/多处匹配/空锚点报错、
  锚点不被删除、多行内容插入；
- 编辑态联动：目标处于编辑态或存在未保存内容时只写内存（dirty / pending）、磁盘不变，
  保存后落盘；非编辑态直接落盘；
- 边界：文件不存在报错、路径越界报错且不产生文件系统变更；
- file_ops 标记记录。
"""

from pathlib import Path

import pytest

from sources.agents import react_agent as ra
from sources.agents import tools_fileops as tf


SID = "s-edit"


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
    editor_state_module.set_current(SID, rel, Path(rel).name, editing, str(abs_path))


# ------------------------- replace_text -------------------------

def test_replace_text_unique_match_writes_disk(agent):
    ra, root = agent
    _write(agent, "note.md", "第一行 alpha\n第二行 beta\n第三行\n")
    msg = tf.replace_text.func("note.md", old="beta", new="gamma")
    assert "已替换" in msg and "1 处" in msg and "行 2" in msg
    assert "未保存" not in msg
    assert (root / "note.md").read_text(encoding="utf-8") == \
        "第一行 alpha\n第二行 gamma\n第三行\n"


def test_replace_text_no_match_returns_error_no_change(agent):
    ra, root = agent
    original = "alpha beta\n"
    _write(agent, "note.md", original)
    msg = tf.replace_text.func("note.md", old="不存在的锚点", new="x")
    assert "错误" in msg and "未找到锚点" in msg
    assert (root / "note.md").read_text(encoding="utf-8") == original


def test_replace_text_nonunique_reports_candidate_lines(agent):
    _write(agent, "note.md", "alpha\nx\nalpha\ny\nalpha\n")
    msg = tf.replace_text.func("note.md", old="alpha", new="z")
    assert "错误" in msg and "不唯一" in msg
    # 候选行号 1、3、5
    assert "1" in msg and "3" in msg and "5" in msg


def test_replace_text_count_minus_one_replaces_all(agent):
    ra, root = agent
    _write(agent, "note.md", "a b a b a\n")
    msg = tf.replace_text.func("note.md", old="a", new="A", count=-1)
    assert "共 3 处" in msg
    assert (root / "note.md").read_text(encoding="utf-8") == "A b A b A\n"


def test_replace_text_count_positive_limits_replacements(agent):
    ra, root = agent
    _write(agent, "note.md", "a a a a\n")
    msg = tf.replace_text.func("note.md", old="a", new="A", count=2)
    assert "2/4 处" in msg
    # 只替换前两处
    assert (root / "note.md").read_text(encoding="utf-8") == "A A a a\n"


def test_replace_text_count_zero_is_error(agent):
    _write(agent, "note.md", "abc\n")
    msg = tf.replace_text.func("note.md", old="b", new="B", count=0)
    assert "错误" in msg and "count" in msg


def test_replace_text_old_empty_is_error(agent):
    _write(agent, "note.md", "abc\n")
    msg = tf.replace_text.func("note.md", old="", new="x")
    assert "错误" in msg and "old" in msg


def test_replace_text_new_empty_deletes_match(agent):
    ra, root = agent
    _write(agent, "note.md", "fooBARbaz\n")
    tf.replace_text.func("note.md", old="BAR", new="")
    assert (root / "note.md").read_text(encoding="utf-8") == "foobaz\n"


def test_replace_text_editing_state_writes_memory_only(agent, editor_state_module):
    ra, root = agent
    p = _write(agent, "note.md", "磁盘原文 alpha\n")
    _set_editing(editor_state_module, "note.md", p)
    msg = tf.replace_text.func("note.md", old="alpha", new="beta")
    assert "未保存" in msg
    # 磁盘未变
    assert (root / "note.md").read_text(encoding="utf-8") == "磁盘原文 alpha\n"
    # 内存（dirty）已更新
    assert editor_state_module.get_dirty(SID, "note.md") == "磁盘原文 beta\n"


def test_replace_text_based_on_dirty_memory_not_disk(agent, editor_state_module):
    ra, root = agent
    p = _write(agent, "note.md", "磁盘: A B A\n")
    # 用户在编辑器里把内容改成了内存版，未保存
    editor_state_module.mark_dirty(SID, "note.md", "内存: A X A\n", str(p))
    msg = tf.replace_text.func("note.md", old="X", new="Y")
    assert "未保存" in msg
    # 磁盘仍是原始版（含 B），未被改动
    assert (root / "note.md").read_text(encoding="utf-8") == "磁盘: A B A\n"
    # 内存基于最新脏内容完成替换
    assert editor_state_module.get_dirty(SID, "note.md") == "内存: A Y A\n"


def test_replace_text_then_save_flushes_to_disk(agent, editor_state_module):
    ra, root = agent
    p = _write(agent, "note.md", "v1\n")
    _set_editing(editor_state_module, "note.md", p)
    tf.replace_text.func("note.md", old="v1", new="v2")
    editor_state_module.save(SID, "note.md")
    assert (root / "note.md").read_text(encoding="utf-8") == "v2\n"


def test_replace_text_nonexistent_file_error(agent):
    msg = tf.replace_text.func("missing.md", old="a", new="b")
    assert "错误" in msg and "不存在" in msg


def test_replace_text_path_traversal_error_no_change(agent):
    ra, root = agent
    before = list(root.rglob("*"))
    msg = tf.replace_text.func("../escape.md", old="a", new="b")
    assert "错误" in msg
    assert list(root.rglob("*")) == before


def test_replace_text_records_file_ops_flag(agent):
    _write(agent, "note.md", "x\n")
    ra._reset_file_ops_ctx()
    tf.replace_text.func("note.md", old="x", new="y")
    assert ra._file_ops_flagged() is True


# ------------------------- insert_after / insert_before -------------------------

def test_insert_after_inserts_after_anchor(agent):
    ra, root = agent
    _write(agent, "note.md", "alpha\nbeta\n")
    msg = tf.insert_after.func("note.md", anchor="alpha", content="\nmid")
    assert "锚点后" in msg and "行 1" in msg and "未保存" not in msg
    assert (root / "note.md").read_text(encoding="utf-8") == "alpha\nmid\nbeta\n"


def test_insert_before_inserts_before_anchor(agent):
    ra, root = agent
    _write(agent, "note.md", "alpha\nbeta\n")
    msg = tf.insert_before.func("note.md", anchor="beta", content="pre\n")
    assert "锚点前" in msg and "行 2" in msg
    assert (root / "note.md").read_text(encoding="utf-8") == "alpha\npre\nbeta\n"


def test_insert_anchor_not_found_error(agent):
    _write(agent, "note.md", "alpha\n")
    assert "错误" in tf.insert_after.func("note.md", anchor="zzz", content="x")
    assert "错误" in tf.insert_before.func("note.md", anchor="zzz", content="x")


def test_insert_anchor_nonunique_reports_lines(agent):
    _write(agent, "note.md", "dup\nx\ndup\ny\ndup\n")
    msg = tf.insert_after.func("note.md", anchor="dup", content="i")
    assert "错误" in msg and "不唯一" in msg
    assert "1" in msg and "3" in msg and "5" in msg


def test_insert_anchor_empty_error(agent):
    _write(agent, "note.md", "a\n")
    assert "错误" in tf.insert_after.func("note.md", anchor="", content="x")
    assert "错误" in tf.insert_before.func("note.md", anchor="", content="x")


def test_insert_does_not_delete_anchor(agent):
    ra, root = agent
    _write(agent, "note.md", "head\nbody\n")
    tf.insert_after.func("note.md", anchor="head", content="\nnew")
    content = (root / "note.md").read_text(encoding="utf-8")
    assert "head" in content and "new" in content


def test_insert_multiline_content(agent):
    ra, root = agent
    _write(agent, "note.md", "## 标题\n正文\n")
    tf.insert_after.func("note.md", anchor="## 标题", content="\n\n第一段\n第二段")
    assert (root / "note.md").read_text(encoding="utf-8") == \
        "## 标题\n\n第一段\n第二段\n正文\n"


# ---- 插入内容自动换行分隔（避免标题/分隔线与相邻行粘连失效）----

def test_insert_auto_separates_lines_before_no_trailing_newline(agent):
    """insert_before：content 末尾漏写换行时，自动与锚点标题分隔，不出现 ---## 粘连。"""
    ra, root = agent
    _write(agent, "doc.md", "前文\n## 四、常见问题\n后续\n")
    tf.insert_before.func("doc.md", anchor="## 四、常见问题",
                          content="## 三、新章节\n内容\n---")
    content = (root / "doc.md").read_text(encoding="utf-8")
    assert "---\n## 四、常见问题" in content
    assert "---## 四、常见问题" not in content
    assert content == "前文\n## 三、新章节\n内容\n---\n## 四、常见问题\n后续\n"


def test_insert_auto_separates_lines_after_no_leading_newline(agent):
    """insert_after：content 开头漏写换行时，自动与锚点标题分隔，不出现 标题新段落 粘连。"""
    ra, root = agent
    _write(agent, "doc.md", "## 一、概述\n正文\n")
    tf.insert_after.func("doc.md", anchor="## 一、概述", content="新段落")
    content = (root / "doc.md").read_text(encoding="utf-8")
    assert content == "## 一、概述\n新段落\n正文\n"
    assert "概述新段落" not in content


def test_insert_auto_separates_no_extra_blank_lines(agent):
    """相邻侧已有换行、content 无换行时，只补恰好一个换行，不产生多余空行。"""
    ra, root = agent
    _write(agent, "doc.md", "A\nB\n")
    tf.insert_before.func("doc.md", anchor="B", content="X")
    content = (root / "doc.md").read_text(encoding="utf-8")
    assert content == "A\nX\nB\n"  # 不是 "A\n\nX\n\nB\n"


def test_insert_auto_separates_idempotent_when_newlines_present(agent):
    """content 已带首尾换行时不重复添加，不产生双倍空行。"""
    ra, root = agent
    _write(agent, "doc.md", "A\nB\n")
    tf.insert_before.func("doc.md", anchor="B", content="\nX\n")
    content = (root / "doc.md").read_text(encoding="utf-8")
    # AI 自带的前置换行形成 A 与 X 间一个空行；系统不再额外追加
    assert content == "A\n\nX\nB\n"


def test_insert_auto_separates_leading_side(agent):
    """锚点前文本不以换行结尾且 content 不以换行开头时，自动在前置侧补换行。"""
    ra, root = agent
    _write(agent, "doc.md", "AB")
    tf.insert_after.func("doc.md", anchor="B", content="C")
    content = (root / "doc.md").read_text(encoding="utf-8")
    assert content == "AB\nC"
    assert "ABC" not in content


def test_patch_file_insert_auto_separates_lines(agent):
    """patch_file 的 insert_before 操作同样自动补换行分隔，不粘连。"""
    ra, root = agent
    _write(agent, "doc.md", "前文\n## 二、章节\n末尾\n")
    tf.patch_file.func("doc.md", diffs=[
        {"op": "insert_before", "anchor": "## 二、章节",
         "content": "## 一、新章节\n正文\n---"},
    ])
    content = (root / "doc.md").read_text(encoding="utf-8")
    assert "---\n## 二、章节" in content
    assert "---## 二、章节" not in content


def test_insert_editing_state_writes_memory_only(agent, editor_state_module):
    ra, root = agent
    p = _write(agent, "note.md", "磁盘原文\n")
    _set_editing(editor_state_module, "note.md", p)
    msg = tf.insert_after.func("note.md", anchor="磁盘原文", content="\n新增")
    assert "未保存" in msg
    assert (root / "note.md").read_text(encoding="utf-8") == "磁盘原文\n"
    assert editor_state_module.get_dirty(SID, "note.md") == "磁盘原文\n新增\n"


def test_insert_then_save_flushes_to_disk(agent, editor_state_module):
    ra, root = agent
    p = _write(agent, "note.md", "原文\n")
    _set_editing(editor_state_module, "note.md", p)
    tf.insert_before.func("note.md", anchor="原文", content="前缀\n")
    editor_state_module.save(SID, "note.md")
    assert (root / "note.md").read_text(encoding="utf-8") == "前缀\n原文\n"


def test_insert_nonexistent_file_error(agent):
    assert "错误" in tf.insert_after.func("missing.md", anchor="a", content="b")
    assert "错误" in tf.insert_before.func("missing.md", anchor="a", content="b")


def test_insert_path_traversal_error_no_change(agent):
    ra, root = agent
    before = list(root.rglob("*"))
    tf.insert_after.func("../escape.md", anchor="a", content="b")
    tf.insert_before.func("../escape.md", anchor="a", content="b")
    assert list(root.rglob("*")) == before


def test_insert_records_file_ops_flag(agent):
    _write(agent, "note.md", "a\n")
    ra._reset_file_ops_ctx()
    tf.insert_after.func("note.md", anchor="a", content="b")
    assert ra._file_ops_flagged() is True


# ------------------------- JSON 协同编辑 -------------------------

def test_json_write_editing_state_uses_memory_and_save_preserves_text(
        agent, editor_state_module, monkeypatch):
    """JSON 编辑态写入只更新 dirty/pending；存档原文落盘且不改变 .json 路径。"""
    _ra, root = agent
    original = '{"version": 1}\n'
    updated = ('{\n  "text": "![图](images/missing.png)",\n'
               '  "url": "/api/session_ext_image?sid=s-edit&key=x.png"\n}\n')
    p = _write(agent, "segments.json", original)
    _set_editing(editor_state_module, "segments.json", p)

    def markdown_processing_forbidden(*_args, **_kwargs):
        raise AssertionError("JSON 不应执行 Markdown 图片处理")

    monkeypatch.setattr(tf, "_migrate_session_images_in_md", markdown_processing_forbidden)
    monkeypatch.setattr(tf, "_localize_md_image_refs", markdown_processing_forbidden)
    monkeypatch.setattr(tf, "_image_missing_hint", markdown_processing_forbidden)

    msg = tf.write_file_content.func("segments.json", updated)
    assert "未保存" in msg
    assert p.read_text(encoding="utf-8") == original
    assert editor_state_module.get_dirty(SID, "segments.json") == updated
    assert editor_state_module.EditorState._pending.get(SID) == {
        "path": "segments.json", "content": updated}
    assert not (root / "segments.md").exists()

    result = tf.save_asset_file.func("segments.json")
    assert '"success": true' in result and '"saved": true' in result
    assert p.read_text(encoding="utf-8") == updated
    assert editor_state_module.get_dirty(SID, "segments.json") is None
    assert not (root / "segments.md").exists()


def test_json_replace_text_editing_state_uses_memory_only(agent, editor_state_module):
    """局部编辑同样识别 .json 后缀，并复用编辑缓存而非直接写磁盘。"""
    _ra, root = agent
    p = _write(agent, "config.json", '{"enabled": false}\n')
    _set_editing(editor_state_module, "config.json", p)
    msg = tf.replace_text.func("config.json", old="false", new="true")
    assert "未保存" in msg
    assert p.read_text(encoding="utf-8") == '{"enabled": false}\n'
    assert editor_state_module.get_dirty(SID, "config.json") == '{"enabled": true}\n'
    assert not (root / "config.md").exists()


def test_lrc_write_editing_state_uses_memory_and_save_preserves_text(
        agent, editor_state_module, monkeypatch):
    """LRC 编辑态写入只更新 dirty/pending；存档原文落盘且不改变 .lrc 路径。"""
    _ra, root = agent
    original = "[00:01.00]第一句\n"
    updated = ("[00:01.00]第一句\n"
               "[00:05.50]![图](images/missing.png)\n")
    p = _write(agent, "lyrics.lrc", original)
    _set_editing(editor_state_module, "lyrics.lrc", p)

    def markdown_processing_forbidden(*_args, **_kwargs):
        raise AssertionError("LRC 不应执行 Markdown 图片处理")

    monkeypatch.setattr(tf, "_migrate_session_images_in_md", markdown_processing_forbidden)
    monkeypatch.setattr(tf, "_localize_md_image_refs", markdown_processing_forbidden)
    monkeypatch.setattr(tf, "_image_missing_hint", markdown_processing_forbidden)

    msg = tf.write_file_content.func("lyrics.lrc", updated)
    assert "未保存" in msg
    assert p.read_text(encoding="utf-8") == original
    assert editor_state_module.get_dirty(SID, "lyrics.lrc") == updated
    assert editor_state_module.EditorState._pending.get(SID) == {
        "path": "lyrics.lrc", "content": updated}
    assert not (root / "lyrics.md").exists()

    result = tf.save_asset_file.func("lyrics.lrc")
    assert '"success": true' in result and '"saved": true' in result
    assert p.read_text(encoding="utf-8") == updated
    assert editor_state_module.get_dirty(SID, "lyrics.lrc") is None
    assert not (root / "lyrics.md").exists()


def test_lrc_replace_text_editing_state_uses_memory_only(agent, editor_state_module):
    """局部编辑同样识别 .lrc 后缀，并复用编辑缓存而非直接写磁盘。"""
    _ra, root = agent
    p = _write(agent, "sub.lrc", "[00:01.00]old\n")
    _set_editing(editor_state_module, "sub.lrc", p)
    msg = tf.replace_text.func("sub.lrc", old="old", new="new")
    assert "未保存" in msg
    assert p.read_text(encoding="utf-8") == "[00:01.00]old\n"
    assert editor_state_module.get_dirty(SID, "sub.lrc") == "[00:01.00]new\n"
    assert not (root / "sub.md").exists()
