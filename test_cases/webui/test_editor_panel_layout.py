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
"""可视化编辑面板编辑态宽度测试。

覆盖 specs/done/可视化编辑模式特性说明.md 的验收标准：
编辑态下工具条与编辑框铺满编辑面板宽度，两侧不留空白。

回归：`.doc-editor-wrap` 基础规则带 `margin: 0 auto`，进入编辑态后该元素成为
纵向 flex 容器的子项；左右方向的自动外边距会吸收剩余空间，使子项按内容宽度
收缩（工具条/编辑框只剩中间窄窄一条，两侧大片空白）。编辑态规则必须把
margin 清为 0，交给交叉轴 stretch 撑满面板。
"""

from sources.core.paths import STATIC_DIR


def _css() -> str:
    return (STATIC_DIR / "app.css").read_text(encoding="utf-8")


def _rule(selector: str) -> str:
    """取 CSS 中某条规则块（从选择器到其右花括号）。"""
    css = _css()
    start = css.index(selector)
    return css[start:css.index("}", start)]


def test_base_wrap_centered():
    """浏览/编辑共用的基础规则仍是居中定宽（浏览态正文可读性需要）。"""
    base = _rule(".doc-editor-wrap {")
    assert "margin: 0 auto" in base


def test_editing_wrap_fills_panel_width():
    """编辑态：去掉自动外边距与定宽，子项铺满面板。"""
    rule = _rule(".doc-view.doc-editing .doc-editor-wrap")
    assert "max-width: none" in rule
    assert "margin: 0" in rule
    assert "auto" not in rule.split("padding")[0]


def test_editing_toolbar_and_textarea_stretch():
    """工具条与编辑框自身不做宽度限制，随容器铺满。"""
    edit_rule = _rule(".doc-view.doc-editing .doc-editor {")
    assert "flex: 1" in edit_rule
    assert "width: 100%" in _rule(".doc-editor {")


def test_editor_box_has_no_border_or_focus_ring():
    """编辑文本框无灰色边框、聚焦也无蓝色高亮；高亮层同步去边框以保持文字对齐。"""
    css = _css()
    assert ".doc-editor:focus" not in css
    rule = _rule(".doc-editor {")
    assert "border: none" in rule
    assert "border: 1px" not in rule
    assert "border: none" in _rule(".hl-backdrop {")


def test_editor_highlight_and_gutter_share_typography():
    """透明 textarea、语法高亮层与行号共用同一条排版基准，避免字宽或换行位置不同。
    普通文本与行号固定为常规字重且不描边，只有 Markdown 标题/加粗语法保留描边高亮。"""
    rule = _rule(":is(.doc-editor, .hl-backdrop, .doc-gutter)")
    # Menlo（macOS）/ Consolas（Windows）优先，避免 SF Mono 异常字重只影响英文和数字
    assert 'font: 13px/1.7 Menlo, Consolas, "SF Mono"' in rule
    assert "font-weight: 400" in rule
    assert "-webkit-text-stroke: 0" in rule
    assert "letter-spacing: 0" in rule
    assert "word-spacing: 0" in rule
    assert "font-variant-ligatures: none" in rule
    # 三者不得再各写一份 font 简写，避免字号/行高漂移
    assert "font:" not in _rule(".doc-editor {")
    assert "font:" not in _rule(".hl-backdrop {")
    assert "font:" not in _rule(".doc-gutter {")


def test_editor_textarea_monospace_on_all_platforms():
    """表单控件字体在各平台都可能被改写，补回等宽字体族的规则不能只对 macOS 生效。

    macOS 下全局规则 `html.is-mac textarea { font-family: inherit }`（特异性 0,1,2）
    强于 `.doc-editor` 的 font 简写；Windows 部分 UA 组合同样会改写表单字体。因此需用
    `:root textarea.doc-editor`（特异性 0,2,1）在**所有平台**补回等宽字体族。
    """
    assert "html.is-mac textarea { font-family: inherit; }" in _css()
    assert "html.is-mac textarea.doc-editor" not in _css()
    rule = _rule(":root textarea.doc-editor")
    assert "font-family" in rule
    for family in ("SF Mono", "Menlo", "Consolas", "monospace"):
        assert family in rule


def test_highlight_backdrop_compensates_textarea_scrollbar():
    """textarea 的纵向滚动条占掉内容宽度、高亮层没有滚动条，两层换行点会逐行错开。

    必须用实测滚动条宽度（--doc-sbw）补偿高亮层的右内边距，Windows 经典滚动条下
    才不会再出现光标领先/落后文字若干字符的偏移。
    """
    rule = _rule(".hl-backdrop {")
    assert "var(--doc-sbw, 0px)" in rule
    js = (STATIC_DIR / "doc-editor.js").read_text(encoding="utf-8")
    assert "ta.offsetWidth - ta.clientWidth" in js
    assert "style.setProperty('--doc-sbw'" in js


def test_highlight_layer_never_changes_glyph_width():
    """高亮层只能改颜色/绘制效果，不能改字宽。

    `font-weight: 700` 会在 Windows 上把中文回退成黑体，粗体字宽与 textarea 的常规字重
    不一致，含 `**加粗**`/标题的行换行点整体偏移约一个字符。加粗改用 text-stroke 描边；
    行内代码/围栏代码也不切换字体族，避免字宽回退差异。
    """
    heading = _rule(".mh-heading {")
    strong = _rule(".mh-strong {")
    for rule in (heading, strong):
        assert "font-weight" not in rule
        assert "-webkit-text-stroke" in rule
    css = _css()
    assert "font-family" not in _rule(".mh-codeinline {")
    assert ".mh-code, .mh-fence { font-family" not in css


def test_inline_emphasis_handled_on_all_line_kinds():
    """行内加粗/斜体必须在普通行、引用行、列表行统一处理，否则列表里的 **水质** 会原样显示星号。"""
    js = (STATIC_DIR / "doc-editor.js").read_text(encoding="utf-8")
    assert "const emphasize = s => s" in js
    # 定义之外的调用：引用行、列表行、普通行至少三处
    assert js.count("emphasize(") >= 3


def test_preview_pane_has_no_border():
    """编辑预览态渲染面板不得带灰色边框。"""
    rule = _rule(".doc-preview-pane {")
    assert "border: none" in rule
    assert "border: 1px" not in rule


def test_highlight_code_inherits_editor_font():
    """高亮层内层 <code> 必须继承 pre 的等宽字体：UA 会把它强制成 generic monospace，
    字宽与 textarea 的等宽字体栈不同，换行位置随之偏移，表现为光标领先文字约一个字符。"""
    assert "font: inherit" in _rule(".hl-backdrop code")


def test_highlight_wrap_matches_textarea():
    """高亮层的换行属性须与 textarea 的 UA 默认一致（pre-wrap + overflow-wrap: break-word）。"""
    rule = _rule(".hl-backdrop {")
    assert "white-space: pre-wrap" in rule
    assert "word-break: normal" in rule
    assert "overflow-wrap: break-word" in rule
    assert "word-break: break-word" not in rule


def test_line_number_gutter_in_dom():
    """编辑区 DOM 包含行号 gutter（.doc-gutter > #docGutterInner），
    位于 pre 与 textarea 左侧，aria-hidden 避免屏幕阅读器重复朗读。"""
    js = (STATIC_DIR / "doc-editor.js").read_text(encoding="utf-8")
    assert 'class="doc-gutter"' in js
    assert 'id="docGutterInner"' in js
    assert 'aria-hidden="true"' in js


def test_line_number_gutter_style():
    """行号 gutter 白底、无右分隔线，与编辑区融为一体；字体排版走共享规则。"""
    rule = _rule(".doc-gutter {")
    assert "background: #fff" in rule
    assert "border-right: none" in rule
    assert "position: absolute" in rule
    assert "left: 0" in rule
    assert "user-select: none" in rule
    assert "pointer-events: none" in rule
    # 行号列宽度由 CSS 变量控制，随最大行号位数自适应
    assert "var(--doc-gutter-w" in rule
    # 行号行高与 pre 的 div 行高一致（13px * 1.7 = 22.1px）
    inner_rule = _rule(".doc-gutter-inner > div {")
    assert "height: 22.1px" in inner_rule


def test_line_number_gutter_synced_on_input():
    """输入时同步生成行号，并随最大行号位数自适应宽度。"""
    js = (STATIC_DIR / "doc-editor.js").read_text(encoding="utf-8")
    assert "docGutterInner" in js
    assert "lines.map((_, i) => '<div>' + (i + 1) + '</div>')" in js
    assert "--doc-gutter-w" in js


def test_line_number_gutter_synced_on_scroll():
    """滚动时行号列与文本同步滚动，避免行号与代码行错位。"""
    js = (STATIC_DIR / "doc-editor.js").read_text(encoding="utf-8")
    assert "gutter.parentElement.scrollTop = ta.scrollTop" in js


def test_line_number_gutter_matches_wrapped_source_lines():
    """长行软换行后，行号行高必须跟随对应高亮行，否则后续行号逐行错位。"""
    js = (STATIC_DIR / "doc-editor.js").read_text(encoding="utf-8")
    assert "Array.from(hl.children, line => getComputedStyle(line).height)" in js
    assert "gutter.children[i].style.height = lineHeights[i]" in js
