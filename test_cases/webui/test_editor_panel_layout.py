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


def test_editor_and_highlight_share_typography():
    """透明 textarea 与语法高亮层必须共用同一条排版基准（字体族/字号/行高/字距/连字），
    否则两层字宽或换行位置不同，出现「光标在一处、输入字符落在另一处」的错位。"""
    rule = _rule(":is(.doc-editor, .hl-backdrop)")
    assert 'font: 13px/1.7 "SF Mono"' in rule
    assert "letter-spacing: 0" in rule
    assert "word-spacing: 0" in rule
    assert "font-variant-ligatures: none" in rule
    # 两层不得再各写一份 font 简写，避免字号/行高漂移
    assert "font:" not in _rule(".doc-editor {")
    assert "font:" not in _rule(".hl-backdrop {")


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
    字宽与 textarea 的 SF Mono 栈不同，换行位置随之偏移，表现为光标领先文字约一个字符。"""
    assert "font: inherit" in _rule(".hl-backdrop code")


def test_highlight_wrap_matches_textarea():
    """高亮层的换行属性须与 textarea 的 UA 默认一致（pre-wrap + overflow-wrap: break-word）。"""
    rule = _rule(".hl-backdrop {")
    assert "white-space: pre-wrap" in rule
    assert "word-break: normal" in rule
    assert "overflow-wrap: break-word" in rule
    assert "word-break: break-word" not in rule
