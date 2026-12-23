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
"""文档浏览窗口「阅读」按钮（AC-21 ~ AC-27）。"""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HTML = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
DOC_JS = (ROOT / "static" / "doc-editor.js").read_text(encoding="utf-8")
TTS_JS = (ROOT / "static" / "tts.js").read_text(encoding="utf-8")
CSS = (ROOT / "static" / "app.css").read_text(encoding="utf-8")


def test_buttons_in_both_headers_after_title():
    for title, btn in (("docTitle", "btnDocTts"), ("editorTitle", "btnEditorTts")):
        assert HTML.index('id="' + title + '"') < HTML.index('id="' + btn + '"')
        assert 'class="btn-back doc-tts-btn"' in HTML
    assert HTML.count('class="btn-back doc-tts-btn"') == 2


def test_views_register_tts_button():
    assert "ttsBtn: 'btnDocTts'" in DOC_JS
    assert "ttsBtn: 'btnEditorTts'" in DOC_JS


def test_button_has_speaker_icon():
    """「阅读」按钮文字左侧的喇叭图标与输入区「语音回复」胶囊一致（AC-21）。"""
    icon = (
        '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" '
        'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
        '<polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5"/>'
        '<path d="M15.54 8.46a5 5 0 0 1 0 7.07"/>'
        '<path d="M19.07 4.93a10 10 0 0 1 0 14.14"/></svg><span>阅读</span>'
    )
    assert HTML.count(icon) == 2


def test_visibility_matches_zoom_and_hides_without_text():
    assert "const show = !editing || !!previewing;" in DOC_JS
    assert "const hasText = !!(target && (target.textContent || '').trim());" in DOC_JS
    assert "btn.style.display = show && hasText ? '' : 'none';" not in DOC_JS
    assert "btn.style.display = 'none';" in DOC_JS


def test_pressed_state_and_title_switch():
    assert "function setDocButton(btn, on)" in TTS_JS
    assert "btn.classList.toggle('pressed', !!on);" in TTS_JS
    assert "btn.setAttribute('aria-pressed', on ? 'true' : 'false');" in TTS_JS
    assert "btn.title = on ? '停止阅读' : '阅读';" in TTS_JS
    assert ".doc-tts-btn.pressed" in CSS


def test_preview_target_and_source_edit_hidden():
    assert "return document.getElementById('docPreviewPane');" in DOC_JS
    assert "if (!content.classList.contains('previewing')) return null;" in DOC_JS


def test_empty_document_does_not_press_and_toasts():
    assert "showError('当前文档没有可朗读的文字');" in TTS_JS
    assert "setDocButton(button, false);" in TTS_JS


def test_stop_on_document_switch_edit_and_rerender():
    assert "function _stopDocTts()" in DOC_JS
    # 函数开头允许插入其他前置处理（如查找会话清理），只要求仍会停止朗读
    assert re.search(r"function _clearDocViewCtx\(ctx\) \{.*?_stopDocTts\(\);", DOC_JS, re.DOTALL)
    assert "function _renderAssetContent(ctx, md) {\n  _stopDocTts();" in DOC_JS
    assert re.search(r"function _enterDocEdit\(preserveHist\) \{.*?_stopDocTts\(\);", DOC_JS, re.DOTALL)
    assert "async function openDocView(name, fromSource) {\n  if (!name) return;\n  _stopDocTts();" in DOC_JS
    assert "function openTextDocView(name, md, opts) {\n  if (!name) return;\n  _stopDocTts();" in DOC_JS


def test_click_uses_current_target_container():
    assert "window.ttsToggleDocument(btn, target);" in DOC_JS
    assert "window.ttsToggleDocument = function (button, container)" in TTS_JS


def test_scroll_follow_avoids_sticky_header():
    """首行文字滚动跟随需让出 sticky 头部高度，避免被阅读按钮所在横幅遮挡。"""
    assert "function stickyTopOffset(box) {" in TTS_JS
    assert "const top = boxRect.top + stickyTopOffset(box) + 6;" in TTS_JS
    assert "scrollIntoView({ block: 'nearest', behavior: 'smooth' })" not in TTS_JS
