"""聊天窗口可折叠块样式（static/app.css + static/app-core.js）测试。

覆盖 specs/深度思考模式.md §6.2 与 specs/问答与流式输出.md §3：
- 「深度思考」块与可展开的工具调用块共用同一套摘要规则；
- 两者均无边框、无底色，与聊天窗口融为一体；
- 三角形字形 15px、盒宽 13px + 3px 间距（共 16px），inline-flex 垂直居中，与扳手图标视觉匹配且与扳手行文字左对齐；
- 可展开工具调用摘要不带扳手 emoji；
- 批量编辑（patch_file）同样可折叠，展开后逐条列出 op 类型与改动。
"""

from sources.core.paths import STATIC_DIR


def _css() -> str:
    return (STATIC_DIR / "app.css").read_text(encoding="utf-8")


def _core() -> str:
    return (STATIC_DIR / "app-core.js").read_text(encoding="utf-8")


def _rule(css: str, selector_part: str) -> str:
    """取包含 selector_part 的第一条规则体（{...} 之间的内容）。"""
    idx = css.index(selector_part)
    start = css.index("{", idx)
    return css[start + 1:css.index("}", start)]


def test_blocks_share_header_rules_without_frame():
    """两类折叠块共用一条基础规则，且无边框、无底色。"""
    css = _css()
    rule = _rule(css, ".msg-deep-thinking,\n  .tool-call-details")
    assert "border: 0" in rule
    assert "background: transparent" in rule


def test_summary_rules_shared_and_triangle_fixed_width():
    """摘要行共用样式，三角形字形 15px、盒 13px + 间距 3px（共 16px），与扳手行文字左对齐。"""
    css = _css()
    assert (".msg-deep-thinking > summary,\n  .tool-call-details > summary") in css
    assert ("  .msg-deep-thinking > summary::before,\n  .tool-call-details > summary::before") in css
    assert "width: 13px; margin-right: 3px;" in css
    tri_rule = _rule(css, ".msg-deep-thinking > summary::before,")
    # 字形放大到 15px，与 12.5px 扳手 emoji 视觉匹配
    assert "font-size: 15px" in tri_rule
    # 垂直居中闭环：inline-flex 居中 + line-height:1 消除继承行高 + vertical-align:middle，
    # 避免三角形因行盒偏高按 baseline 下沉，保证与扳手/文本在同一水平线
    assert "display: inline-flex" in tri_rule
    assert "align-items: center" in tri_rule
    assert "line-height: 1" in tri_rule
    assert "vertical-align: middle" in tri_rule
    # 展开内容不再有分隔线
    assert "border-top" not in _rule(css, ".tool-call-details .tcd-body")
    assert "border-top" not in _rule(css, ".msg-deep-thinking .dt-content")


def test_expandable_tool_summary_has_no_wrench_emoji():
    """可展开工具调用摘要只保留「调用工具：<中文名>…」，不带扳手 emoji。"""
    core = _core()
    assert "const summaryText = '调用工具：' + label + argText + '…';" in core
    assert "argText = (tool === 'upscale_video' && summary)" in core
    assert "🔧 调用工具：" not in core.split("_renderToolCallDetails", 1)[1].split("function ", 1)[0]


def test_patch_file_details_are_collapsible_with_op_types():
    """批量编辑复用折叠块：展开后逐条展示 op 类型与具体改动，并保留中文操作名。"""
    core = _core()
    assert "const PATCH_TOOL_NAMES = new Set(['patch_file']);" in core
    assert "function _renderPatchFileDetails(label, full)" in core
    assert "Array.isArray(ev.full_input.diffs)" in core
    for label in ("替换", "删除", "锚点后插入", "锚点前插入", "按行替换"):
        assert label in core
    css = _css()
    assert ".tool-call-details .tcd-diff {" in css
    assert ".tool-call-details .tcd-op {" in css


def test_guide_image_rendered_in_tool_call_details():
    """视频生成工具展开区展示衔接帧（first_guide_image）取值。"""
    core = _core()
    assert "first_guide_image: '衔接帧'" in core


def test_foldable_tool_summary_has_no_extra_vertical_padding():
    """可折叠工具摘要不得叠加内边距，垂直间距与普通工具行一致。"""
    css = _css()
    assert "\n  .tool-call-details > summary { padding: 0; }" in css
