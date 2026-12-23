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
"""build_pinned_context：外部附件注入 LLM 固定上下文的规则测试。

重点覆盖同名不同内容（不同 key）的外部临时附件必须双双注入、标题可区分，
以及 asset 真实文件与 ext 临时附件的引导分流。
"""
from sources.docproc import doc_deleter
from sources.docproc import doc_rebuilder
from sources.agents import react_agent


def _docs(*triples):
    """triples: (name, text, key=None, kind=None, ref=False)"""
    out = []
    for t in triples:
        name, text = t[0], t[1]
        d = {"name": name, "text": text}
        if len(t) >= 3 and t[2]:
            d["key"] = t[2]
        if len(t) >= 4 and t[3]:
            d["kind"] = t[3]
        if len(t) >= 5 and t[4]:
            d["ref"] = True
        out.append(d)
    return out


def test_same_name_diff_key_both_injected():
    """同名不同内容（key 不同）：两份正文都必须注入，不得按名去重吞掉第二份。"""
    ctx = react_agent.build_pinned_context(None, _docs(
        ("报告.docx", "这是版本一的正文内容AAA", "报告.aaaaaaaa.md"),
        ("报告.docx", "这是版本二完全不同的正文BBB", "报告.bbbbbbbb.md"),
    ))
    assert "版本一的正文内容AAA" in ctx
    assert "版本二完全不同的正文BBB" in ctx
    assert "第1份/共2份" in ctx and "第2份/共2份" in ctx
    assert "短码aaaaaaaa" in ctx and "短码bbbbbbbb" in ctx
    # 外部临时附件引导：禁止再调文件工具查找、同名须按编号区分
    assert "外部临时文件" in ctx
    assert "read_ext_file" in ctx
    assert "严禁把多份同名文件当作同一份" in ctx


def test_same_ident_dedup():
    """同 key（同名同内容重复发送）只注入一份。"""
    ctx = react_agent.build_pinned_context(None, _docs(
        ("报告.docx", "同一份正文XYZ", "报告.12345678.md"),
        ("报告.docx", "同一份正文XYZ", "报告.12345678.md"),
    ))
    assert ctx.count("同一份正文XYZ") == 1
    assert "共2份" not in ctx


def test_same_name_no_key_legacy_dedup():
    """无 key（旧数据/资产路径）同名仍按文件名去重，保持历史行为。"""
    ctx = react_agent.build_pinned_context(None, _docs(
        ("旧文件.md", "第一份"),
        ("旧文件.md", "第二份"),
    ))
    assert "第一份" in ctx
    assert "第二份" not in ctx


def test_asset_gets_readfile_guide_not_ext_guide():
    """kind='asset'：走资产文件 read_file/write 引导，路径用真实 name。"""
    ctx = react_agent.build_pinned_context(None, _docs(
        ("工作笔记/notes.md", "资产文件正文", None, "asset"),
    ))
    assert "资产文件正文" in ctx
    assert "read_file(完整路径)" in ctx
    assert "工作笔记/notes.md" in ctx
    # 不应被当作外部临时附件
    assert "外部临时文件" not in ctx
    assert "外部临时附件" not in ctx


def test_ext_not_listed_as_asset_path():
    """ext 临时附件不得出现在资产文件 read_file 引导中。"""
    ctx = react_agent.build_pinned_context(None, _docs(
        ("外部.docx", "外部正文", "外部.deadbeef.md"),
    ))
    assert "read_file(完整路径)" not in ctx
    assert "外部正文" in ctx
    assert "外部.docx" in ctx


def test_asset_and_ext_mixed():
    ctx = react_agent.build_pinned_context(None, _docs(
        ("资产.md", "资产正文AAA", None, "asset"),
        ("临时.docx", "临时正文BBB", "临时.cafebabe.md"),
    ))
    assert "资产正文AAA" in ctx and "临时正文BBB" in ctx
    assert "read_file(完整路径)" in ctx          # 资产引导保留
    assert "资产.md" in ctx.split("文件路径列表")[1].split("】")[0]
    assert "read_ext_file" in ctx           # ext 引导改用 read_ext_file 分段读全
    assert "外部临时附件" in ctx                 # ext 文档块标签


def test_ref_tag_preserved_with_key():
    """带 key 的同名 ext 引用：ref 标注保留且两份共存。"""
    ctx = react_agent.build_pinned_context(None, _docs(
        ("报告.docx", "引用正文一", "报告.11111111.md", "ext", True),
        ("报告.docx", "引用正文二", "报告.22222222.md", "ext", True),
    ))
    assert "引用正文一" in ctx and "引用正文二" in ctx
    assert ctx.count("引用此前发送过的文件") == 2
    assert "第1份/共2份" in ctx and "第2份/共2份" in ctx


def test_kb_and_same_name_keyed_ext_coexist(tmp_path, monkeypatch):
    """知识库已附「同名.docx」时，带 key 的同名外部附件是另一份文档，必须共存注入。"""
    raw = tmp_path / "Raw"
    raw.mkdir()
    (raw / "同名.docx").write_bytes(b"x")
    src = tmp_path / "src"
    src.mkdir()
    page = src / "同名_page_1.md"
    page.write_text("知识库版本正文KB", encoding="utf-8")
    monkeypatch.setattr(doc_rebuilder, "RAW_DIR", raw)
    monkeypatch.setattr(doc_rebuilder, "SOURCE_DIR", src)
    monkeypatch.setattr(doc_deleter, "_validate_raw_name", lambda n: None)
    monkeypatch.setattr(doc_deleter, "_derive_source_files", lambda name, d: [page])

    ctx = react_agent.build_pinned_context(["同名.docx"], _docs(
        ("同名.docx", "外部版本正文EXT", "同名.abcdef01.md", "ext")))
    assert "知识库版本正文KB" in ctx
    assert "外部版本正文EXT" in ctx
    assert ctx.count("--- 文档：") == 2
    assert "第1份/共2份" in ctx and "第2份/共2份" in ctx
    assert "短码abcdef01" in ctx


def test_kb_and_same_name_keyless_ext_legacy_excluded(tmp_path, monkeypatch):
    """无 key（无会话旧路径）外部条目与知识库同名：沿用旧的按名互斥，不重复注入。"""
    raw = tmp_path / "Raw"
    raw.mkdir()
    (raw / "同名.md").write_bytes(b"x")
    src = tmp_path / "src"
    src.mkdir()
    page = src / "同名_page_1.md"
    page.write_text("知识库正文KB", encoding="utf-8")
    monkeypatch.setattr(doc_rebuilder, "RAW_DIR", raw)
    monkeypatch.setattr(doc_rebuilder, "SOURCE_DIR", src)
    monkeypatch.setattr(doc_deleter, "_validate_raw_name", lambda n: None)
    monkeypatch.setattr(doc_deleter, "_derive_source_files", lambda name, d: [page])

    ctx = react_agent.build_pinned_context(["同名.md"], [
        {"name": "同名.md", "text": "外部正文EXT"}])
    assert "知识库正文KB" in ctx
    assert "外部正文EXT" not in ctx


def test_assets_same_basename_diff_folder_both_injected():
    """不同目录的同名资产（相对路径不同）：两份都是真实独立文件，必须双双注入。"""
    ctx = react_agent.build_pinned_context(None, _docs(
        ("项目A/report.md", "A目录报告正文AAA", None, "asset"),
        ("项目B/report.md", "B目录报告正文BBB", None, "asset"),
    ))
    assert "A目录报告正文AAA" in ctx
    assert "B目录报告正文BBB" in ctx
    paths = ctx.split("文件路径列表")[1].split("】")[0]
    assert "项目A/report.md" in paths and "项目B/report.md" in paths


def test_asset_and_keyed_ext_same_basename_coexist():
    """根目录同名的资产文件与带 key 外部临时附件：来源不同，允许共存。"""
    ctx = react_agent.build_pinned_context(None, _docs(
        ("report.md", "资产版本正文ASSET", None, "asset"),
        ("report.md", "外部版本正文EXT", "report.abcd1234.md", "ext"),
    ))
    assert "资产版本正文ASSET" in ctx
    assert "外部版本正文EXT" in ctx
    assert ctx.count("--- 文档：") == 2
    assert "第1份/共2份" in ctx and "第2份/共2份" in ctx
    # asset 仍拿到 read_file 引导，ext 仍被禁止文件查找
    paths = ctx.split("文件路径列表")[1].split("】")[0]
    assert "report.md" in paths
    assert "read_ext_file" in ctx


def test_asset_complete_and_ref_same_path_dedup():
    """同路径的资产完整附件与资产引用只注入一份（前端已拦截，后端再兜底）。"""
    ctx = react_agent.build_pinned_context(None, _docs(
        ("notes.md", "资产完整正文", None, "asset"),
        ("notes.md", "资产引用正文", None, "asset", True),
    ))
    assert "资产完整正文" in ctx
    assert "资产引用正文" not in ctx


def test_kb_and_same_name_asset_coexist(tmp_path, monkeypatch):
    """知识库文件「同名.md」与资产文件「同名.md」（资产根同名文件是另一份物理文档）共存注入。"""
    raw = tmp_path / "Raw"
    raw.mkdir()
    (raw / "同名.md").write_bytes(b"x")
    src = tmp_path / "src"
    src.mkdir()
    page = src / "同名_page_1.md"
    page.write_text("知识库版本正文KB", encoding="utf-8")
    monkeypatch.setattr(doc_rebuilder, "RAW_DIR", raw)
    monkeypatch.setattr(doc_rebuilder, "SOURCE_DIR", src)
    monkeypatch.setattr(doc_deleter, "_validate_raw_name", lambda n: None)
    monkeypatch.setattr(doc_deleter, "_derive_source_files", lambda name, d: [page])

    ctx = react_agent.build_pinned_context(["同名.md"], _docs(
        ("同名.md", "资产版本正文ASSET", None, "asset")))
    assert "知识库版本正文KB" in ctx
    assert "资产版本正文ASSET" in ctx
    assert ctx.count("--- 文档：") == 2
    assert "第1份/共2份" in ctx and "第2份/共2份" in ctx


def test_empty():
    assert react_agent.build_pinned_context(None, None) == ""
    assert react_agent.build_pinned_context([], []) == ""
    # 空文本条目被跳过
    assert react_agent.build_pinned_context(None, [{"name": "a.md", "text": "  "}]) == ""
