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


def test_editor_textarea_monospace_on_mac():
    """透明 textarea 与语法高亮层必须同为等宽字体，否则换行位置不同导致光标错位。

    macOS 下全局规则 `html.is-mac textarea { font-family: inherit }` 特异性高于
    `.doc-editor` 的 font 简写，会把 textarea 变成比例字体；需以更高特异性补回。
    """
    rule = _rule("html.is-mac textarea.doc-editor")
    assert "font-family" in rule
    for family in ("SF Mono", "Menlo", "Consolas", "monospace"):
        assert family in rule
    assert "SF Mono" in _rule(".hl-backdrop {")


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
