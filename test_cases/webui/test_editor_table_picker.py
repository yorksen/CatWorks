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
"""编辑模式「划网格快速创建表格」测试。

覆盖 specs/doing/编辑模式划网格快速创建表格.md 的验收标准：
- AC-1/AC-6：工具条「表格」按钮与 ⌘T 均打开网格选择框（不再直接插入固定 3×3）；
- AC-2：网格 10 列 × 8 行，悬停高亮左上预选区并实时显示「C × R」，移出恢复 1 × 1；
- AC-3/AC-4：点击格子插入对应尺寸 Markdown 表格（R 含表头，R=1 兜底 1 行数据行），
  插入后关闭弹框并复用 _mdInsertBlock（空行隔离 + 撤销快照）；
- AC-5：点击弹框外 / Esc 关闭且不插入；
- AC-7：插入经 _mdInsertBlock 压撤销栈，⌘Z 可单步撤销。
"""

import re

from sources.core.paths import STATIC_DIR


def _js() -> str:
    return (STATIC_DIR / "doc-editor.js").read_text(encoding="utf-8")


def _css() -> str:
    return (STATIC_DIR / "app.css").read_text(encoding="utf-8")


def _js_func(name: str) -> str:
    """截取 doc-editor.js 中某同步/异步函数的函数体（到首个缩进为 0 的右花括号）。"""
    src = _js()
    m = re.search(r"(?:async )?function " + re.escape(name) + r"\([^)]*\) \{.*?\n\}", src, re.S)
    assert m, f"doc-editor.js 中未找到函数 {name}"
    return m.group(0)


def test_table_cmd_opens_picker_instead_of_fixed_insert():
    """AC-1/AC-6：table 命令分发到网格选择框开关，旧的固定 3×3 直接插入已移除。"""
    body = _js_func("_mdApplyCmd")
    assert "if (cmd === 'table') return _mdToggleTablePicker();" in body
    assert "列1 | 列2 | 列3" not in body
    # ⌘T 快捷键仍走 _mdApplyCmd('table')
    src = _js()
    assert "k === 't') { e.preventDefault(); _mdApplyCmd('table'); return; }" in src


def test_picker_grid_is_10_cols_by_8_rows():
    """AC-2：网格选择框按 10 列 × 8 行生成单元格，初始尺寸显示 1 × 1。"""
    src = _js()
    assert "_MD_TP_MAX_COLS = 10" in src
    assert "_MD_TP_MAX_ROWS = 8" in src
    body = _js_func("_mdTablePickerHtml")
    assert "r <= _MD_TP_MAX_ROWS" in body and "c <= _MD_TP_MAX_COLS" in body
    assert "md-tp-cell" in body and "data-c=" in body and "data-r=" in body
    assert '<div class="md-tp-label">1 × 1</div>' in body
    # 弹框 mousedown preventDefault：悬停/点击不抢编辑框焦点
    assert 'onmousedown="event.preventDefault()"' in body


def test_hover_highlights_top_left_rect_and_updates_label():
    """AC-2：悬停高亮左上角到当前格的矩形区域，底部实时显示「C × R」。"""
    body = _js_func("_mdTpHighlight")
    assert "Number(cell.dataset.c) <= c && Number(cell.dataset.r) <= r" in body
    assert "classList.toggle('on'" in body
    assert "' × '" in body
    bind = _js_func("_mdBindTablePicker")
    assert "mouseover" in bind
    # 移出网格清除高亮、恢复 1 × 1
    assert "mouseleave" in bind and "_mdTpHighlight(p, 0, 0)" in bind


def test_table_md_dimensions_and_minimum_structure():
    """AC-3/AC-4：C 列表头（列1..列C）+ 分隔行 + (R-1) 数据行；R=1 兜底 1 行数据行。"""
    body = _js_func("_mdTableMd")
    assert "'列' + (i + 1)" in body                       # 表头 列1..列C
    assert "Array(cols).fill('---')" in body              # 分隔行随列数
    assert "Array(cols).fill('内容')" in body             # 数据行随列数
    assert "Math.max(rows - 1, 1)" in body                # R 含表头；R=1 时至少 1 行数据


def test_click_cell_inserts_and_closes_via_shared_block_insert():
    """AC-3/AC-7：点击格子生成对应尺寸表格、关闭弹框，并复用 _mdInsertBlock（撤销快照+空行隔离）。"""
    bind = _js_func("_mdBindTablePicker")
    assert "grid.addEventListener('click'" in bind
    assert "_mdTableMd(Number(cell.dataset.c), Number(cell.dataset.r))" in bind
    assert bind.index("_mdCloseTablePicker()") < bind.index("_mdInsertBlock(md)")
    ins = _js_func("_mdInsertBlock")
    assert "_histManualSnapshot()" in ins                 # 插入前压撤销栈（⌘Z 可撤销）


def test_outside_click_and_esc_close_without_insert():
    """AC-5：点击弹框/按钮之外或按 Esc 关闭弹框，且不触发插入。"""
    outside = _js_func("_mdTpOutside")
    assert "closest('#mdTablePicker')" in outside and "closest('[data-cmd=\"table\"]')" in outside
    assert "_mdCloseTablePicker()" in outside
    assert "_mdInsertBlock" not in outside                # 外部点击只关闭、不插入
    esc = _js_func("_mdTpEsc")
    assert "ev.key === 'Escape'" in esc and "_mdCloseTablePicker()" in esc
    toggle = _js_func("_mdToggleTablePicker")
    assert "addEventListener('mousedown', _mdTpOutside, true)" in toggle
    assert "addEventListener('keydown', _mdTpEsc, true)" in toggle
    close = _js_func("_mdCloseTablePicker")
    assert "p.hidden = true" in close and "_mdTpUnbindGlobal()" in close


def test_toggle_again_closes_and_picker_anchors_to_table_button():
    """AC-1：弹框锚定「表格」按钮左缘、位于其下方；已打开时再次触发则关闭。"""
    body = _js_func("_mdToggleTablePicker")
    assert "if (p && !p.hidden) return _mdCloseTablePicker();" in body
    assert "tb.querySelector('[data-cmd=\"table\"]')" in body
    assert "btn.offsetLeft" in body and "btn.offsetTop + btn.offsetHeight" in body


def test_picker_styles_present():
    """弹框/网格/单元格/高亮/尺寸文字样式齐备，hidden 时隐藏。"""
    css = _css()
    for sel in (".md-table-picker[hidden]", ".md-tp-grid", ".md-tp-cell.on", ".md-tp-label"):
        assert sel in css, f"app.css 缺少样式 {sel}"
    m = re.search(r"\.md-table-picker \{[^}]*\}", css)
    assert m and "position: absolute" in m.group(0)
    g = re.search(r"\.md-tp-grid \{[^}]*\}", css)
    assert g and "repeat(10, 18px)" in g.group(0)
