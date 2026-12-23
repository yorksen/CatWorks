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
"""知识库界面交互修正测试（static/settings.js / app-history.js / doc-editor.js）。

覆盖 specs/done/知识库文件管理.md 新增验收标准：
- AC：外部文件仅拖到「知识库文件列表」区域才上传，拖到「会话管理」列表不上传
- AC：删除知识库文件时，若该文件（或其派生产物）正在主面板浏览，自动关闭并回到聊天页
"""

import re

from sources.core.paths import STATIC_DIR


def _js(name: str) -> str:
    return (STATIC_DIR / name).read_text(encoding="utf-8")


def _sidebar_drop_block() -> str:
    js = _js("settings.js")
    start = js.index("function setupSidebarDrop()")
    end = js.index("})();", start)
    return js[start:end]


def test_drop_listeners_bound_to_kb_file_list_only():
    """拖拽上传监听必须绑在 #paneFiles，不能绑在包含会话列表的 #sidebar。"""
    block = _sidebar_drop_block()
    assert "document.getElementById('paneFiles')" in block
    # 四个拖拽事件都绑在 zone 上
    for ev in ("dragenter", "dragover", "dragleave", "drop"):
        assert f"zone.addEventListener('{ev}'" in block, f"{ev} 未绑定到知识库列表区域"
        assert f"sidebar.addEventListener('{ev}'" not in block, f"{ev} 仍绑定在 #sidebar 上"
    # 遮罩仍由 sidebar 的 drag-over 类控制
    assert "sidebar.classList.add('drag-over')" in block


def test_window_default_drag_guard_scoped_to_kb_zone():
    """落在知识库列表之外的拖拽只拦截浏览器默认打开，不触发上传。"""
    block = _sidebar_drop_block()
    assert "!zone.contains(e.target)" in block
    assert "!sidebar.contains(e.target)" not in block


def test_delete_batch_closes_open_kb_doc_with_succeeded_names():
    """批量删除成功后，仅用成功删除的文件名尝试关闭正在浏览的文档。"""
    js = _js("settings.js")
    m = re.search(
        r"document\.getElementById\('btnDelete'\).*?closeDocViewIfDeleted\((.*?)\);",
        js, re.DOTALL)
    assert m, "批量删除未调用 closeDocViewIfDeleted"
    arg = m.group(1)
    assert "filter(r => r.ok)" in arg and ".map(r => r.file)" in arg


def test_kb_menu_button_toggles_current_menu():
    """同一文档的「⋯」按钮再次点击关闭菜单；其他文档按钮仍切换打开目标。"""
    js = _js("app-history.js")
    start = js.index("document.getElementById('sbList').addEventListener('click'")
    block = js[start:js.index("\n});", start)]
    guard = "if (_sbMenuName === name && sbCtxMenu.classList.contains('show')) {"
    assert guard in block
    close_idx = block.index("hideSbMenu();", block.index(guard))
    return_idx = block.index("return;", close_idx)
    show_idx = block.index("showSbMenu(name,", return_idx)
    assert close_idx < return_idx < show_idx


def test_ctx_menu_delete_closes_open_kb_doc():
    """右键菜单单文件删除成功后同样关闭正在浏览的文档。"""
    js = _js("app-history.js")
    m = re.search(
        r"action === 'delete'.*?closeDocViewIfDeleted\(\[name\]\);",
        js, re.DOTALL)
    assert m, "右键删除未调用 closeDocViewIfDeleted([name])"
    assert re.search(r"if \(data\.succeeded && .*closeDocViewIfDeleted", js, re.DOTALL)


def test_close_doc_only_touches_kb_documents():
    """只处理标题以「 - 知识库」结尾的主面板文档，资产/外部预览不介入。"""
    js = _js("doc-editor.js")
    start = js.index("function closeDocViewIfDeleted")
    end = js.index("\n}", start)
    body = js[start:end]
    assert "知识库" in body
    assert "_closeAssetPanel('main')" in body
    assert "docView" in body and "hidden" in body


def test_deleted_name_matches_derived_source_names():
    """删除原名需能匹配其派生产物：.txt → _txt.md，.doc/.docx/.pdf → _page_N.md。"""
    js = _js("doc-editor.js")
    start = js.index("function _kbNameMatchesDeleted")
    end = js.index("\n}", start)
    body = js[start:end]
    assert "'_txt.md'" in body
    assert "_page_" in body
    assert "legacy" in body  # 兼容旧的 {stem}_page_N.md 命名
