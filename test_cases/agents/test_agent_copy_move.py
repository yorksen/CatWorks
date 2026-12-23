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
"""文件操作工具（tools_fileops）复制/移动 @tool 测试。

copy_file / copy_directory / move_file / move_directory 经 ``.func`` 直接调用
底层实现；资产根与会话 id 通过 contextvars 注入。覆盖：

- 复制：跨目录保留原名、同目录「 副本」、二进制文件可复制、目录递归；
- 移动：跨目录、同名拒绝、同目录拒绝、目录禁入自身子目录、目标目录不存在；
- 编辑态迁移：移动文件/文件夹后未保存内容随路径迁移且可写回新路径（含 abs 重写）；
- TOOLS 注册完整。
"""
import pytest


@pytest.fixture()
def agent(editor_state_module, tmp_path):
    from sources.agents import react_agent as ra
    from sources.agents import tools_fileops as tf

    ra._set_assets_root(tmp_path)
    ra._set_session_id("s1")
    ra._reset_file_ops_ctx()
    yield ra, tf, tmp_path
    ra._set_assets_root(None)
    ra._set_session_id(None)
    ra._reset_file_ops_ctx()


def _mkfile(root, rel, data="x", binary=False):
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data) if binary else p.write_text(data, encoding="utf-8")
    return p


def _mkdir(root, rel):
    p = root / rel
    p.mkdir(parents=True, exist_ok=True)
    return p


# ---------------------------------------------------------------- 注册

def test_copy_move_tools_registered(agent):
    ra, tf, _ = agent
    names = {t.name for t in ra.TOOLS}
    assert {"copy_file", "copy_directory", "move_file", "move_directory"} <= names


# ---------------------------------------------------------------- copy_file

def test_copy_file_cross_dir(agent):
    ra, tf, root = agent
    _mkfile(root, "A/a.md", "内容")
    _mkdir(root, "B")
    out = tf.copy_file.func("A/a.md", "B")
    assert "已复制文件：A/a.md → B/a.md" == out
    assert (root / "A/a.md").exists()
    assert (root / "B/a.md").read_text(encoding="utf-8") == "内容"


def test_copy_file_same_dir_makes_fuben(agent):
    ra, tf, root = agent
    _mkfile(root, "A/a.md", "内容")
    out = tf.copy_file.func("A/a.md", "A")
    assert out == "已复制文件：A/a.md → A/a 副本.md"
    assert (root / "A/a.md").exists()
    assert (root / "A/a 副本.md").read_text(encoding="utf-8") == "内容"


def test_copy_file_to_root_default(agent):
    """target_dir 留空 = 资产根目录。"""
    ra, tf, root = agent
    _mkfile(root, "A/a.md", "内容")
    out = tf.copy_file.func("A/a.md", "")
    assert out == "已复制文件：A/a.md → a.md"
    assert (root / "a.md").exists()


def test_copy_file_binary_type(agent):
    """非 Markdown 文件也能复制（read+create 变通方案做不到）。"""
    ra, tf, root = agent
    _mkfile(root, "pic.png", b"\x89PNG\x00\x01", binary=True)
    _mkdir(root, "imgs")
    out = tf.copy_file.func("pic.png", "imgs")
    assert out == "已复制文件：pic.png → imgs/pic.png"
    assert (root / "imgs/pic.png").read_bytes() == b"\x89PNG\x00\x01"


def test_copy_file_missing_target_dir_hint(agent):
    ra, tf, root = agent
    _mkfile(root, "a.md", "x")
    out = tf.copy_file.func("a.md", "nope")
    assert out.startswith("错误：目标目录") and "create_directory" in out


def test_copy_file_missing_src(agent):
    ra, tf, _ = agent
    out = tf.copy_file.func("ghost.md", "")
    assert "不存在" in out


def test_copy_file_type_mismatch(agent):
    """源是目录却用 copy_file：类型错误。"""
    ra, tf, root = agent
    _mkdir(root, "d")
    out = tf.copy_file.func("d", "")
    assert "不是文件" in out


# ------------------------------------------------------------ copy_directory

def test_copy_directory_recursive(agent):
    ra, tf, root = agent
    _mkfile(root, "d/sub/x.md", "x")
    _mkdir(root, "bak")
    out = tf.copy_directory.func("d", "bak")
    assert out == "已复制文件夹：d → bak/d"
    assert (root / "d/sub/x.md").exists()
    assert (root / "bak/d/sub/x.md").read_text(encoding="utf-8") == "x"


def test_copy_directory_same_parent_fuben(agent):
    ra, tf, root = agent
    _mkfile(root, "docs/v1.2/note.md", "n")
    out = tf.copy_directory.func("docs", "")
    assert out == "已复制文件夹：docs → docs 副本"
    assert (root / "docs 副本/v1.2/note.md").exists()


def test_copy_root_rejected(agent):
    ra, tf, _ = agent
    assert "根目录" in tf.copy_directory.func("", "")


def test_copy_directory_into_own_subtree(agent):
    ra, tf, root = agent
    _mkfile(root, "d/x.md", "x")
    _mkdir(root, "d/sub")
    out = tf.copy_directory.func("d", "d/sub")
    assert "不能复制到自身子目录" in out


# ---------------------------------------------------------------- move_file

def test_move_file_cross_dir(agent):
    ra, tf, root = agent
    _mkfile(root, "A/a.md", "m")
    _mkdir(root, "B")
    out = tf.move_file.func("A/a.md", "B")
    assert out == "已移动文件：A/a.md → B/a.md"
    assert not (root / "A/a.md").exists()
    assert (root / "B/a.md").read_text(encoding="utf-8") == "m"
    assert ra._file_ops_flagged() is True


def test_move_file_same_dir_rejected(agent):
    ra, tf, root = agent
    _mkfile(root, "A/a.md", "m")
    out = tf.move_file.func("A/a.md", "A")
    assert "移动失败" in out and "已在目标目录中" in out
    assert (root / "A/a.md").exists()


def test_move_file_conflict_rejected(agent):
    ra, tf, root = agent
    _mkfile(root, "A/x.md", "源")
    _mkdir(root, "B")
    _mkfile(root, "B/x.md", "目标")
    out = tf.move_file.func("A/x.md", "B")
    assert "目标已存在同名项" in out
    assert (root / "A/x.md").exists()
    assert (root / "B/x.md").read_text(encoding="utf-8") == "目标"


def test_move_file_requires_target_dir_param(agent):
    """move_file 的 target_dir 是必填（与 copy 默认根目录不同也兼容传空串）。"""
    ra, tf, root = agent
    _mkfile(root, "A/a.md", "m")
    out = tf.move_file.func("A/a.md", "")  # 显式根目录：合法
    assert out == "已移动文件：A/a.md → a.md"


def test_move_file_migrates_dirty_state(agent):
    """移动带未保存内容的文件：dirty 状态迁移到新路径，存档写回新位置。"""
    ra, tf, root = agent
    from sources.core import editor_state
    f = _mkfile(root, "A/a.md", "磁盘原文")
    editor_state.mark_dirty("s1", "A/a.md", "未保存内容", f)
    _mkdir(root, "B")

    out = tf.move_file.func("A/a.md", "B")
    assert out == "已移动文件：A/a.md → B/a.md"

    # 旧路径无 dirty，新路径有 dirty，且 abs 已指向新位置
    assert editor_state.get_dirty("s1", "A/a.md") is None
    assert editor_state.get_dirty("s1", "B/a.md") == "未保存内容"
    res = editor_state.EditorState.save("s1", "B/a.md")
    assert res["ok"] is True and res["saved"] is True
    assert (root / "B/a.md").read_text(encoding="utf-8") == "未保存内容"


# ------------------------------------------------------------ move_directory

def test_move_directory_cross_dir(agent):
    ra, tf, root = agent
    _mkfile(root, "src/d/x.md", "x")
    _mkdir(root, "dst")
    out = tf.move_directory.func("src/d", "dst")
    assert out == "已移动文件夹：src/d → dst/d"
    assert not (root / "src/d").exists()
    assert (root / "dst/d/x.md").read_text(encoding="utf-8") == "x"


def test_move_directory_into_subtree_rejected(agent):
    ra, tf, root = agent
    _mkfile(root, "d/x.md", "x")
    _mkdir(root, "d/sub")
    out = tf.move_directory.func("d", "d/sub")
    assert "不能移入自身子目录" in out


def test_move_directory_conflict_rejected(agent):
    ra, tf, root = agent
    _mkfile(root, "A/d/x.md", "1")
    _mkdir(root, "B/d")
    out = tf.move_directory.func("A/d", "B")
    assert "目标已存在同名项" in out
    assert (root / "A/d/x.md").exists()


def test_move_root_rejected(agent):
    ra, tf, _ = agent
    assert "根目录" in tf.move_directory.func("", "")


def test_move_directory_migrates_dirty_state_with_abs(agent):
    """移动含未保存文件的文件夹：前缀迁移 + abs 改写，存档必须写回新目录。"""
    ra, tf, root = agent
    from sources.core import editor_state
    f = _mkfile(root, "d/a.md", "磁盘原文")
    editor_state.mark_dirty("s1", "d/a.md", "目录内未保存", f)
    _mkdir(root, "dst")

    out = tf.move_directory.func("d", "dst")
    assert out == "已移动文件夹：d → dst/d"

    assert editor_state.get_dirty("s1", "d/a.md") is None
    assert editor_state.get_dirty("s1", "dst/d/a.md") == "目录内未保存"
    res = editor_state.EditorState.save("s1", "dst/d/a.md")
    assert res["ok"] is True and res["saved"] is True
    assert (root / "dst/d/a.md").read_text(encoding="utf-8") == "目录内未保存"
    # 旧位置不应被存档动作重建
    assert not (root / "d/a.md").exists()
