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
"""文件操作工具（tools_fileops）未覆盖条目补充测试（specs/大模型资产文件操作工具.md）。

已有 test_react_agent_tools.py / test_agent_copy_move.py 覆盖了协同编辑、复制/移动、
重命名与删除等条目；本文件只补差距：

- 32 个工具全部注册并可经 .func 调用；file_ops_guide 返回使用说明文本；
- create_directory：多级创建、已存在幂等、越界拒绝；
- create_file：自动补 .md 后缀、父目录自动创建、覆盖已存在文件、越界拒绝且
  不产生文件系统变更；
- list_directory：根目录/子目录列表（目录在前）、空目录、目录不存在、
  目标是文件、越界；
- list_session_files：会话临时目录根/子目录列表（显示相对路径与文件大小）、
  空目录、目录不存在、越界、未注入会话时报错、不触发文件操作标记；
- delete_session_file：删除临时文件并返回大小、文件不存在/目录/越界/空路径拒绝、
  未注入会话时报错、不触发文件操作标记；
- read_file：正常读取、分页元信息（总字符数/区间/下一步 offset）、多次分页可拼接全文、
  短文件保持旧行为、文件不存在、目标是目录、越界（../ 与绝对路径）；
- append_file_content：末尾追加、文件/父目录自动创建、越界拒绝；
- read_ext_file：按 name/key 分段读当前会话外部附件、无会话报错、找不到报错；
- read_ext_lines：按行号区间读外部附件（含首含尾、行号前缀、越界与参数错误）、
  无会话/找不到时报错；
- read_kb_file：按 Raw 白名单基名分段读派生正文、非白名单报错；
- count_file_chars / count_ext_file_chars / count_kb_file_chars：返回精确字符数（不返回
  正文），越界/不存在/非白名单/无会话均报错；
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


# 32 个工具（spec 工具清单，含局部编辑工具 replace_text/insert_after/insert_before/
# replace_lines/patch_file 与按行读取 read_lines/read_ext_lines、list_session_files、delete_session_file）
_ALL_FILEOPS = {
    "file_ops_guide",
    "create_directory", "delete_directory", "rename_directory",
    "create_file", "delete_file", "write_file_content", "append_file_content", "rename_file",
    "replace_text", "insert_after", "insert_before", "replace_lines", "patch_file",
    "copy_file", "copy_directory", "move_file", "move_directory",
    "list_directory", "list_session_files", "delete_session_file",
    "read_file", "read_lines",
    "read_ext_file", "read_ext_lines", "read_kb_file",
    "count_file_chars", "count_ext_file_chars", "count_kb_file_chars",
    "get_current_asset_file", "list_unsaved_files", "save_asset_file",
}


# ---- 工具注册与指南

def test_all_fileops_tools_registered_and_callable():
    """32 个工具全部注册进 TOOLS，且每个都可经 .func 直接调用。"""
    assert len(_ALL_FILEOPS) == 32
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
    """未指定或不支持的扩展名时自动补全为 .md。"""
    _, root = agent
    out = tf.create_file.func("notes", "内容")
    assert out == "已创建文件：notes.md"
    assert (root / "notes.md").read_text(encoding="utf-8") == "内容"


def test_create_file_supports_txt_json_lrc(agent):
    """create_file 支持 .txt/.json/.lrc 并原样保留扩展名与内容。"""
    _, root = agent
    assert tf.create_file.func("a.txt", "纯文本第一行\n第二行") == "已创建文件：a.txt"
    assert tf.create_file.func("b.json", '{"k": "v"}') == "已创建文件：b.json"
    assert tf.create_file.func("c.lrc", "[00:01.00]歌词") == "已创建文件：c.lrc"
    assert (root / "a.txt").read_text(encoding="utf-8") == "纯文本第一行\n第二行"
    assert (root / "b.json").read_text(encoding="utf-8") == '{"k": "v"}'
    assert (root / "c.lrc").read_text(encoding="utf-8") == "[00:01.00]歌词"


def test_create_file_non_md_keeps_markdown_like_text(agent):
    """create_file 写 .json/.txt/.lrc 时不得扫描或改写类 Markdown 图片引用。"""
    _, root = agent
    raw = '{"img": "![x](images/missing.png)"}'
    out = tf.create_file.func("data.json", raw)
    assert out == "已创建文件：data.json"
    assert (root / "data.json").read_text(encoding="utf-8") == raw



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


# ---- list_session_files

@pytest.fixture()
def session_temp(agent, tmp_path, monkeypatch):
    """把会话临时目录指向 tmp_path/SessionFiles，并预建当前会话根目录。"""
    monkeypatch.setattr(tf.asset_paths, "SESSION_FILES_DIR", tmp_path / "SessionFiles")
    root = tmp_path / "SessionFiles" / "s1"
    root.mkdir(parents=True)
    return agent[0], root


def test_list_session_files_root_dirs_first(session_temp):
    """列出会话临时目录根：显示相对路径与大小，目录在前。"""
    _, root = session_temp
    (root / "images").mkdir()
    (root / "videos").mkdir()
    (root / "黄芪-01.abcd1234.png").write_bytes(b"x" * 2048)
    out = tf.list_session_files.func("")
    assert "会话临时目录「根目录」内容" in out
    assert "[目录] images" in out and "[目录] videos" in out
    assert "[文件] 黄芪-01.abcd1234.png" in out and "2 KB" in out
    assert out.index("[目录] images") < out.index("[文件] 黄芪-01")


def test_list_session_files_subdirectory(session_temp):
    _, root = session_temp
    (root / "images").mkdir()
    (root / "images" / "一只猫-20261123-114302.png").write_bytes(b"x" * 1024)
    out = tf.list_session_files.func("images")
    assert "会话临时目录「images」内容" in out
    assert "images/一只猫-20261123-114302.png" in out and "1 KB" in out


def test_list_session_files_empty(session_temp):
    assert tf.list_session_files.func("") == "会话临时目录「根目录」为空。"


def test_list_session_files_not_exist(session_temp):
    assert "不存在" in tf.list_session_files.func("ghost")


def test_list_session_files_out_of_root_rejected(session_temp):
    out = tf.list_session_files.func("../")
    assert out.startswith("错误")


def test_list_session_files_without_session_errors(agent):
    """未注入会话 id 时返回明确错误。"""
    ra_, _ = agent
    ra_._set_session_id(None)
    out = tf.list_session_files.func("")
    assert out.startswith("错误")


def test_list_session_files_does_not_flag_file_ops(session_temp):
    ra_, root = session_temp
    (root / "a.png").write_bytes(b"x")
    tf.list_session_files.func("")
    assert ra_._file_ops_flagged() is False


# ---- delete_session_file

def test_delete_session_file_removes_file(session_temp):
    """删除临时文件并返回相对路径与大小。"""
    _, root = session_temp
    (root / "images").mkdir()
    (root / "images" / "一只猫-20261123-114302.png").write_bytes(b"x" * 2048)
    out = tf.delete_session_file.func("images/一只猫-20261123-114302.png")
    assert out == "已删除临时文件：images/一只猫-20261123-114302.png（2 KB）"
    assert not (root / "images" / "一只猫-20261123-114302.png").exists()
    assert (root / "images").is_dir()


def test_delete_session_file_missing(session_temp):
    assert "不存在" in tf.delete_session_file.func("ghost.png")


def test_delete_session_file_rejects_directory(session_temp):
    _, root = session_temp
    (root / "images").mkdir()
    (root / "images" / "a.png").write_bytes(b"x")
    out = tf.delete_session_file.func("images")
    assert out.startswith("错误") and "目录" in out
    assert (root / "images" / "a.png").exists()


def test_delete_session_file_rejects_empty_and_out_of_root(session_temp):
    _, root = session_temp
    outside = root.parent / "keep.png"
    outside.write_bytes(b"x")
    assert tf.delete_session_file.func("").startswith("错误")
    assert tf.delete_session_file.func("../keep.png").startswith("错误")
    assert outside.exists()


def test_delete_session_file_without_session_errors(agent):
    ra_, _ = agent
    ra_._set_session_id(None)
    assert tf.delete_session_file.func("a.png").startswith("错误")


def test_delete_session_file_does_not_flag_file_ops(session_temp):
    ra_, root = session_temp
    (root / "a.png").write_bytes(b"x")
    tf.delete_session_file.func("a.png")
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


# ---- read_file 分页

def test_read_file_pagination_meta_and_reassemble(agent):
    """分页读取返回总字符数/区间/下一步 offset；多次分页可拼接出完整内容。"""
    _, root = agent
    body = "".join(str(i % 10) for i in range(9000))
    (root / "big.md").write_text(body, encoding="utf-8")
    out1 = tf.read_file.func("big.md", 0, 8000)
    assert "共 9000 字符" in out1
    assert "本次读取区间 [0, 8000)" in out1
    assert "剩余可用 offset=8000" in out1
    out2 = tf.read_file.func("big.md", 8000, 8000)
    assert "已读完" in out2
    part1 = out1.split("\n\n（共")[0]
    part2 = out2.split("\n\n（共")[0]
    assert part1 + part2 == body


def test_read_file_short_keeps_legacy_format(agent):
    """短文件（不传分页参数）保持旧行为：原样返回、不带分页元信息。"""
    _, root = agent
    (root / "s.md").write_text("短文内容", encoding="utf-8")
    assert tf.read_file.func("s.md") == "短文内容"


# ---- append_file_content

def test_append_file_content_auto_create_and_accumulate(agent):
    """文件不存在时自动创建；多次追加按顺序累积，返回值含本次与累计字符数。"""
    _, root = agent
    o1 = tf.append_file_content.func("draft.md", "第一段")
    assert "已追加写入" in o1 and "本次 3 字符" in o1 and "累计 3 字符" in o1
    tf.append_file_content.func("draft.md", "第二段")
    assert (root / "draft.md").read_text(encoding="utf-8") == "第一段第二段"


def test_append_file_content_creates_parent_dirs(agent):
    """父目录不存在时自动创建。"""
    _, root = agent
    tf.append_file_content.func("a/b/c.md", "X")
    assert (root / "a/b/c.md").read_text(encoding="utf-8") == "X"


def test_append_file_content_out_of_root_rejected(agent):
    """越界路径（../）返回错误，不产生文件系统变更。"""
    _, root = agent
    out = tf.append_file_content.func("../evil.md", "x")
    assert out.startswith("错误")
    assert not (root.parent / "evil.md").exists()


# ---- read_ext_file

def test_read_ext_file_by_name_and_key(agent, tmp_path, monkeypatch):
    """按 name/key 分段读当前会话外部附件；作用域限本会话。"""
    from sources.webui import uploads
    monkeypatch.setattr(uploads, "SESSION_FILES_DIR", tmp_path / "SessionFiles")
    long_text = "外" * 9000
    key = uploads.save_session_ext_file("s1", "报告.pdf", long_text)
    assert key
    out = tf.read_ext_file.func("报告.pdf", None, 0, 8000)
    assert "外部附件：报告.pdf" in out and "共 9000 字符" in out
    out2 = tf.read_ext_file.func("报告.pdf", key, 8000, 8000)
    assert "已读完" in out2


def test_read_ext_file_not_found(agent, tmp_path, monkeypatch):
    """本会话无匹配附件时返回明确错误。"""
    from sources.webui import uploads
    monkeypatch.setattr(uploads, "SESSION_FILES_DIR", tmp_path / "SessionFiles")
    assert "找不到" in tf.read_ext_file.func("不存在.md")


def test_read_ext_file_without_session(agent):
    """无会话上下文时返回明确错误。"""
    ra._set_session_id(None)
    assert "错误" in tf.read_ext_file.func("x.md")


# ---- read_ext_lines

def _prepare_ext_note(agent, tmp_path, monkeypatch, text="第一行\n第二行\n第三行\n"):
    from sources.webui import uploads
    monkeypatch.setattr(uploads, "SESSION_FILES_DIR", tmp_path / "SessionFiles")
    uploads.save_session_ext_file("s1", "笔记.md", text)


def test_read_ext_lines_reads_all_with_line_numbers(agent, tmp_path, monkeypatch):
    """默认读全文：每行带行号前缀，末尾给出总行数与区间。"""
    _prepare_ext_note(agent, tmp_path, monkeypatch)
    out = tf.read_ext_lines.func("笔记.md")
    assert "外部附件：笔记.md" in out
    assert "1| 第一行" in out and "2| 第二行" in out and "3| 第三行" in out
    assert "共 3 行，本次读取第 1~3 行" in out


def test_read_ext_lines_range(agent, tmp_path, monkeypatch):
    """按行号区间读取（1-based，含首含尾）。"""
    _prepare_ext_note(agent, tmp_path, monkeypatch)
    out = tf.read_ext_lines.func("笔记.md", None, 2, 2)
    assert "2| 第二行" in out and "1| 第一行" not in out and "3| 第三行" not in out
    assert "本次读取第 2~2 行" in out and "剩余可继续读 start=3" in out


def test_read_ext_lines_truncates_over_range(agent, tmp_path, monkeypatch):
    """end 超出总行数时截断到末尾并说明。"""
    _prepare_ext_note(agent, tmp_path, monkeypatch)
    out = tf.read_ext_lines.func("笔记.md", None, 2, 99)
    assert "3| 第三行" in out and "已截断到 3" in out


def test_read_ext_lines_invalid_range(agent, tmp_path, monkeypatch):
    """非法行号参数返回明确错误。"""
    _prepare_ext_note(agent, tmp_path, monkeypatch)
    assert "start 必须 >= 1" in tf.read_ext_lines.func("笔记.md", None, 0, 0)
    assert "不能小于 start" in tf.read_ext_lines.func("笔记.md", None, 3, 2)
    assert "超出文件总行数" in tf.read_ext_lines.func("笔记.md", None, 9, 0)


def test_read_ext_lines_not_found_and_without_session(agent, tmp_path, monkeypatch):
    _prepare_ext_note(agent, tmp_path, monkeypatch)
    assert "找不到" in tf.read_ext_lines.func("不存在.md")
    ra._set_session_id(None)
    assert "错误" in tf.read_ext_lines.func("笔记.md")


# ---- read_kb_file

def test_read_kb_file_pagination(agent, tmp_path, monkeypatch):
    """按 Raw 白名单基名分段读派生正文。"""
    from sources.docproc import doc_rebuilder
    raw = tmp_path / "Raw"
    src = tmp_path / "source"
    raw.mkdir()
    src.mkdir()
    (raw / "报告.md").write_text("x", encoding="utf-8")
    (src / "报告.md").write_text("知" * 9000, encoding="utf-8")
    monkeypatch.setattr(doc_rebuilder, "RAW_DIR", raw)
    monkeypatch.setattr(doc_rebuilder, "SOURCE_DIR", src)
    out = tf.read_kb_file.func("报告.md", 0, 8000)
    assert "知识库附件：报告.md" in out and "共 9000 字符" in out


def test_read_kb_file_not_whitelisted(agent, tmp_path, monkeypatch):
    """非 Raw 白名单基名返回错误。"""
    from sources.docproc import doc_rebuilder
    raw = tmp_path / "Raw"
    raw.mkdir()
    monkeypatch.setattr(doc_rebuilder, "RAW_DIR", raw)
    assert "错误" in tf.read_kb_file.func("x.md")


# ---- count_file_chars / count_ext_file_chars / count_kb_file_chars

def test_count_file_chars_exact(agent, tmp_path):
    """统计资产文件精确字符数，且不返回正文。"""
    (tmp_path / "notes.md").write_text("字" * 1234, encoding="utf-8")
    out = tf.count_file_chars.func("notes.md")
    assert "共 1234 字符" in out
    assert len(out) < 60  # 只回字数，不夹带正文


def test_count_file_chars_not_exist_and_out_of_root(agent, tmp_path):
    assert "错误" in tf.count_file_chars.func("nope.md")
    assert "错误" in tf.count_file_chars.func("../outside.md")


def test_count_file_chars_target_is_directory(agent, tmp_path):
    (tmp_path / "d").mkdir()
    assert "不是文件" in tf.count_file_chars.func("d")


def test_count_ext_file_chars_by_name_and_key(agent, tmp_path, monkeypatch):
    from sources.webui import uploads
    monkeypatch.setattr(uploads, "SESSION_FILES_DIR", tmp_path / "SessionFiles")
    key = uploads.save_session_ext_file("s1", "报告.pdf", "外" * 9000)
    assert key
    assert "共 9000 字符" in tf.count_ext_file_chars.func("报告.pdf", None)
    assert "共 9000 字符" in tf.count_ext_file_chars.func("报告.pdf", key)


def test_count_ext_file_chars_not_found(agent, tmp_path, monkeypatch):
    from sources.webui import uploads
    monkeypatch.setattr(uploads, "SESSION_FILES_DIR", tmp_path / "SessionFiles")
    assert "找不到" in tf.count_ext_file_chars.func("不存在.md")


def test_count_ext_file_chars_without_session(agent):
    ra._set_session_id(None)
    assert "错误" in tf.count_ext_file_chars.func("x.md")


def test_count_kb_file_chars(agent, tmp_path, monkeypatch):
    from sources.docproc import doc_rebuilder
    raw = tmp_path / "Raw"
    src = tmp_path / "source"
    raw.mkdir()
    src.mkdir()
    (raw / "报告.md").write_text("x", encoding="utf-8")
    (src / "报告.md").write_text("知" * 9000, encoding="utf-8")
    monkeypatch.setattr(doc_rebuilder, "RAW_DIR", raw)
    monkeypatch.setattr(doc_rebuilder, "SOURCE_DIR", src)
    assert "共 9000 字符" in tf.count_kb_file_chars.func("报告.md")


def test_count_kb_file_chars_not_whitelisted(agent, tmp_path, monkeypatch):
    from sources.docproc import doc_rebuilder
    raw = tmp_path / "Raw"
    raw.mkdir()
    monkeypatch.setattr(doc_rebuilder, "RAW_DIR", raw)
    assert "错误" in tf.count_kb_file_chars.func("x.md")


# ---- 未注入资产根目录

def test_tools_report_missing_assets_root():
    """未指定当前会话资产目录时，各工具返回明确错误。"""
    ra._set_assets_root(None)
    try:
        assert "未指定当前会话资产目录" in tf.create_directory.func("d")
        assert "未指定当前会话资产目录" in tf.create_file.func("a.md", "x")
        assert "未指定当前会话资产目录" in tf.list_directory.func("")
        assert "未指定当前会话资产目录" in tf.read_file.func("a.md")
        assert "未指定当前会话资产目录" in tf.count_file_chars.func("a.md")
    finally:
        pass
