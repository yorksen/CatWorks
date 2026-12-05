"""AGENTS.md 工作指南读取与注入测试（sources/agents/react_agent.py）。

覆盖 specs/done/AGENTS.md工作指南.md：
- 开关关闭时不读取、不注入；
- 开启时读取当前会话资产目录根目录下的 AGENTS.md；
- 文件不存在 / 是目录 / 内容为空 / 读取异常 / 越出资产目录时静默跳过；
- 超过上限时截断并标记；
- 注入位置在当前 user 消息最前，历史消息不重复注入；
- 不新增中途 system 消息。
"""

from pathlib import Path

import pytest

from sources.agents import react_agent as ra


def _enable(monkeypatch, enabled: bool):
    monkeypatch.setattr(ra.app_config, "get",
                        lambda key: enabled if key == "agents_md_enabled" else None)


def test_load_work_guide_disabled_does_not_read(monkeypatch, tmp_path):
    """开关关闭：即使文件存在也不读取，不注入。"""
    (tmp_path / "AGENTS.md").write_text("约定内容", encoding="utf-8")
    _enable(monkeypatch, False)
    assert ra.load_work_guide(tmp_path) is None


def test_load_work_guide_reads_root_file(monkeypatch, tmp_path):
    """开关开启：读取根目录 AGENTS.md，path 只保留资产目录内相对路径。"""
    (tmp_path / "AGENTS.md").write_text("  先用表格回答。  ", encoding="utf-8")
    _enable(monkeypatch, True)
    wg = ra.load_work_guide(tmp_path)
    assert wg["path"] == "AGENTS.md"
    assert wg["text"] == "先用表格回答。"
    assert wg["truncated"] is False


def test_load_work_guide_missing_file(monkeypatch, tmp_path):
    """文件不存在时跳过。"""
    _enable(monkeypatch, True)
    assert ra.load_work_guide(tmp_path) is None


def test_load_work_guide_directory_not_read(monkeypatch, tmp_path):
    """同名目录不是普通文件，跳过。"""
    (tmp_path / "AGENTS.md").mkdir()
    _enable(monkeypatch, True)
    assert ra.load_work_guide(tmp_path) is None


def test_load_work_guide_empty_file(monkeypatch, tmp_path):
    """空文件 / 仅空白视为未提供工作指南。"""
    (tmp_path / "AGENTS.md").write_text(" \n\t ", encoding="utf-8")
    _enable(monkeypatch, True)
    assert ra.load_work_guide(tmp_path) is None


def test_load_work_guide_read_error_is_silent(monkeypatch, tmp_path):
    """读取异常时不抛出、不注入。"""
    (tmp_path / "AGENTS.md").write_text("内容", encoding="utf-8")
    _enable(monkeypatch, True)

    def boom(self, *args, **kwargs):
        raise OSError("permission denied")

    monkeypatch.setattr(Path, "read_text", boom)
    assert ra.load_work_guide(tmp_path) is None


def test_load_work_guide_rejects_symlink_outside_assets(monkeypatch, tmp_path):
    """符号链接指向资产目录外时跳过，避免越界读取。"""
    outside = tmp_path.parent / "outside-agents.md"
    outside.write_text("外部内容", encoding="utf-8")
    root = tmp_path / "assets"
    root.mkdir()
    try:
        (root / "AGENTS.md").symlink_to(outside)
    except OSError:
        pytest.skip("当前环境无创建符号链接的特权（Windows 需开发者模式或管理员）")
    _enable(monkeypatch, True)
    assert ra.load_work_guide(root) is None


def test_load_work_guide_truncates(monkeypatch, tmp_path):
    """超过上限时截断并标记 truncated。"""
    (tmp_path / "AGENTS.md").write_text(
        "a" * (ra.AGENTS_MD_MAX_CHARS + 50), encoding="utf-8")
    _enable(monkeypatch, True)
    wg = ra.load_work_guide(tmp_path)
    assert wg["truncated"] is True
    assert len(wg["text"]) == ra.AGENTS_MD_MAX_CHARS


def test_load_work_guide_rereads_each_request(monkeypatch, tmp_path):
    """每次调用重新读盘，不使用跨请求缓存。"""
    target = tmp_path / "AGENTS.md"
    target.write_text("第一版", encoding="utf-8")
    _enable(monkeypatch, True)
    assert ra.load_work_guide(tmp_path)["text"] == "第一版"
    target.write_text("第二版", encoding="utf-8")
    assert ra.load_work_guide(tmp_path)["text"] == "第二版"


def test_build_user_msg_puts_work_guide_first():
    """工作指南位于当前 user 消息最前，用户问题与文档上下文完整保留。"""
    wg = {"path": "AGENTS.md", "text": "约定内容", "truncated": False}
    msg = ra._build_user_msg("我的问题", "auto", pinned_context="文档正文", work_guide=wg)
    assert msg.startswith("【工作指南 · AGENTS.md】")
    assert msg.index("约定内容") < msg.index("文档正文") < msg.index("我的问题")
    assert msg.rstrip().endswith("我的问题")


def test_build_user_msg_without_work_guide_unchanged():
    """未附带工作指南时消息与原有行为一致。"""
    msg = ra._build_user_msg("我的问题", "vector")
    assert msg.startswith("[请使用 vector_retrieve")
    assert "工作指南" not in msg


def test_build_messages_only_injects_current_user_message():
    """历史消息保持原样，只有当前 user 消息带工作指南；不新增 system 消息。"""
    wg = {"path": "AGENTS.md", "text": "约定内容", "truncated": False}
    history = [{"role": "user", "content": "旧问题"},
               {"role": "assistant", "content": "旧回答"}]
    msgs = ra._build_messages("新问题", "auto", history, work_guide=wg)
    assert [role for role, _ in msgs] == ["user", "assistant", "user"]
    assert msgs[0][1] == "旧问题"
    assert msgs[1][1] == "旧回答"
    assert "工作指南" in msgs[-1][1] and "新问题" in msgs[-1][1]
    assert "system" not in [role for role, _ in msgs]


def test_build_messages_work_guide_with_mode_instruction():
    """工作指南不抑制检索模式指令，模式指令仍在最前。"""
    wg = {"path": "AGENTS.md", "text": "约定内容", "truncated": False}
    msgs = ra._build_messages("问题", "entity", [], work_guide=wg)
    content = msgs[-1][1]
    assert content.startswith("[请使用 entity_retrieve")
    assert "【工作指南 · AGENTS.md】" in content


@pytest.mark.parametrize("truncated,expect", [(False, False), (True, True)])
def test_work_guide_block_truncated_hint(truncated, expect):
    """截断时注入块带截断说明。"""
    wg = {"path": "AGENTS.md", "text": "内容", "truncated": truncated}
    block = ra._work_guide_block(wg)
    assert ("（内容过长已截断" in block) is expect
