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
"""文档浏览缩放（static/index.html / doc-editor.js / app.css）测试。

覆盖 specs/doing/文档浏览缩放.md 的验收标准：
- 资产浏览窗口（#docView）与可视化编辑面板（#editorView）头部各有一组
  「缩小 / 恢复 / 放大」按钮，顺序为 返回 → 编辑 → 预览 → 缩小 → 恢复 → 放大
  （浏览态预览按钮隐藏，缩放按钮视觉上紧跟「编辑」；编辑预览态则在「预览」之后）
- 步进 10 个百分点，范围 25%~500%（与 Chrome 页面缩放上下限一致）
- 只缩放当前显示的正文（浏览态为内容容器，编辑中预览为 #docPreviewPane），
  不缩放头部/侧栏/编辑框，也不触碰全局字体大小用的 --zoom
- 源码编辑态隐藏按钮，编辑中预览态重新显示
"""

from sources.core.paths import STATIC_DIR


def _html() -> str:
    return (STATIC_DIR / "index.html").read_text(encoding="utf-8")


def _js() -> str:
    return (STATIC_DIR / "doc-editor.js").read_text(encoding="utf-8")


def _css() -> str:
    return (STATIC_DIR / "app.css").read_text(encoding="utf-8")


def _func_segment(js: str, signature: str) -> str:
    """截取函数体：从签名到下一个顶层 function 定义之前。"""
    start = js.index(signature)
    nxt = js.find("\nfunction ", start + len(signature))
    return js[start:nxt if nxt >= 0 else len(js)]


def test_buttons_inserted_in_both_headers():
    """头部顺序为 返回 → 编辑 → 预览 → 缩小 → 恢复 → 放大。

    浏览态「预览」隐藏，缩放按钮视觉上紧跟「编辑」；编辑预览态「预览」显示，
    缩放按钮跟在「预览」之后。故 DOM 顺序固定为把缩放三按钮放在预览之后。
    """
    html = _html()
    cases = [
        ("btnDocBack", "btnDocZoomOut", "btnDocZoomReset", "btnDocZoomIn",
         "btnDocEdit", "btnDocPreview", "docTitle"),
        ("btnEditorBack", "btnEditorZoomOut", "btnEditorZoomReset",
         "btnEditorZoomIn", "btnEditorEdit", "btnEditorPreview", "editorTitle"),
    ]
    for back, out, reset, inc, edit, preview, title in cases:
        start = html.index('id="' + back + '"')
        end = html.index('id="' + title + '"', start)
        seg = html[start:end]
        pos = [seg.index('id="' + x + '"')
               for x in (back, edit, preview, out, reset, inc)]
        assert pos == sorted(pos), seg


def test_zoom_buttons_have_class_and_title():
    """三个按钮复用 .btn-back 并带 .btn-zoom；初始 title 说明功能。"""
    html = _html()
    for btn_id, text in (
        ("btnDocZoomOut", "缩小"), ("btnDocZoomReset", "恢复"),
        ("btnDocZoomIn", "放大"),
        ("btnEditorZoomOut", "缩小"), ("btnEditorZoomReset", "恢复"),
        ("btnEditorZoomIn", "放大"),
    ):
        i = html.index('id="' + btn_id + '"')
        seg = html[i:i + 200]
        assert 'class="btn-back btn-zoom"' in seg
        assert 'title="' + text in seg
        assert text in seg


def test_step_and_range_constants():
    """步进 10 个百分点，范围 25~500，越界钳制而非越界显示。"""
    js = _js()
    assert "DOC_ZOOM_MIN = 25" in js
    assert "DOC_ZOOM_MAX = 500" in js
    assert "DOC_ZOOM_STEP = 10" in js
    # 钳制：Math.min(上限, Math.max(下限, 目标))
    assert ("Math.min(DOC_ZOOM_MAX, Math.max(DOC_ZOOM_MIN, Math.round(pct))"
            in js)


def test_boundary_disable_rules():
    """500% 禁用放大、25% 禁用缩小、100% 禁用恢复。"""
    js = _js()
    assert "dec.disabled = pct <= DOC_ZOOM_MIN;" in js
    assert "reset.disabled = pct === 100;" in js
    assert "inc.disabled = pct >= DOC_ZOOM_MAX;" in js


def test_per_context_state():
    """主面板与编辑面板各自维护比例，两个上下文各自绑定按钮。"""
    js = _js()
    assert "const _docZoom = { main: 100, editor: 100 };" in js
    for ctx, ids in (
        ("main", ("btnDocZoomOut", "btnDocZoomReset", "btnDocZoomIn")),
        ("editor", ("btnEditorZoomOut", "btnEditorZoomReset", "btnEditorZoomIn")),
    ):
        for i in ids:
            assert i in js
        assert "_bindDocZoomButtons('%s');" % ctx in js


def test_zoom_applies_to_content_only():
    """只缩放正文目标：浏览态内容容器、编辑中预览预览面板；不写 body.style.zoom。"""
    js = _js()
    assert "content.style.zoom = pct === 100 ? '' : pct + '%';" in js
    assert "pv.style.zoom = previewing ? pct + '%' : '';" in js
    assert "document.body.style.zoom" not in js
    # 源码编辑态必须清零内容容器缩放（编辑框与高亮层不能缩放）
    assert "content.style.zoom = '';" in js


def test_content_width_compensated():
    """阅读宽度随比例反比调整，避免放大后横向溢出。"""
    css = _css()
    assert "max-width: calc(860px / var(--doc-zoom, 1))" in css
    js = _js()
    assert "content.style.setProperty('--doc-zoom'" in js


def test_hidden_in_editing_state():
    """源码编辑态隐藏按钮，编辑中预览态重新显示；进入/退出/预览切换均有同步。"""
    js = _js()
    assert "const show = !editing || !!previewing;" in js
    # 进入编辑态
    assert ("_applyDocZoom(ctx);\n  _syncDocZoomVisibility(ctx);" in js)
    # 预览切换（on/off 两个分支后统一同步）
    seg = _func_segment(js, "function _setDocPreview(on)")
    assert "_syncDocZoomVisibility(ctx);" in seg
    # 退出编辑态/关闭文档
    seg = _func_segment(js, "function _resetDocPreview(ctx)")
    assert "_syncDocZoomVisibility(ctx);" in seg


def test_kb_view_shares_doc_view_header():
    """知识库文件浏览复用 #docView 头部，打开时应用主面板比例并显示按钮。"""
    html = _html()
    assert html.count('id="docTitle"') == 1
    js = _js()
    idx = js.index("async function openDocView(name, fromSource)")
    end = js.index("function openTextDocView", idx)
    seg = js[idx:end]
    assert "_applyDocZoom('main');" in seg
    assert "_syncDocZoomVisibility('main');" in seg


def test_independent_from_font_size_zoom():
    """文档缩放与设置页字体大小（全局 --zoom）互不覆盖。"""
    js = _js()
    assert "'--zoom'" not in js          # 不写全局字体缩放
    assert "style.zoom = pct" in js      # 只写文档自身比例
    core = (STATIC_DIR / "app-core.js").read_text(encoding="utf-8")
    assert "setProperty('--zoom', scale)" in core


def test_hidden_on_narrow_screen():
    """手机布局（≤768px）隐藏缩放按钮，避免头部按钮溢出。"""
    css = _css()
    idx = css.index("@media (max-width: 768px)")
    seg = css[idx:idx + 1200]
    assert ".doc-header .btn-zoom { display: none; }" in seg

