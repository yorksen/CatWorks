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
"""文档正文右键菜单「阅读」（AC-28 ~ AC-31）。"""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HTML = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
BOOT_JS = (ROOT / "static" / "boot.js").read_text(encoding="utf-8")
TTS_JS = (ROOT / "static" / "tts.js").read_text(encoding="utf-8")


def test_menu_item_is_first():
    menu_start = HTML.index('<div class="ctx-menu" id="textCtxMenu">')
    read = HTML.index('data-action="ttsRead"')
    read_from = HTML.index('data-action="ttsReadFrom"')
    cut = HTML.index('data-action="cut"')
    copy = HTML.index('data-action="copy"')
    select_all = HTML.index('data-action="selectAll"')
    assert menu_start < read < read_from < cut < copy < select_all
    assert ">阅读</span></button>" in HTML
    assert ">从此处阅读</span></button>" in HTML
    assert 'data-action="ttsRead" style="display:none"' in HTML
    assert 'data-action="ttsReadFrom" style="display:none"' in HTML


def test_read_from_item_only_for_doc_selection():
    """「从此处阅读」只在文档正文里出现；聊天窗口只有「阅读」。"""
    assert "textMenu.querySelector('[data-action=\"ttsReadFrom\"]')" in BOOT_JS
    assert "if (ttsFromItem) ttsFromItem.style.display = docRange ? '' : 'none';" in BOOT_JS


def test_read_from_click_starts_at_selection_end_of_doc():
    assert "window.ttsSpeakFromSelection(_ttsCtxRange, _ttsCtxBox, _ttsCtxButton(_ttsCtxBox));" in BOOT_JS
    assert "window.ttsSpeakFromSelection = function (range, container, button) {\n    stopAll();" in TTS_JS
    assert "from.setStart(range.startContainer, range.startOffset);" in TTS_JS
    assert "from.setEnd(container, container.childNodes.length);" in TTS_JS
    assert "const segments = extractSegments(container, from, MAX_SEGMENT);" in TTS_JS


def test_item_only_for_doc_body_or_chat_selection():
    assert "el.closest('#docContent, .doc-content, #docPreviewPane')" in BOOT_JS
    assert "const docBox = !editable && el.closest" in BOOT_JS
    assert "const docRange = rangeIn(docBox);" in BOOT_JS
    assert "_ttsCtxRange = docRange || rangeIn(chatBox);" in BOOT_JS
    assert "sel.getRangeAt(0).cloneRange()" in BOOT_JS


def test_chat_window_selection_can_read_selected_text():
    """聊天窗口正文选区同样提供「阅读」，但不联动文档顶部按钮。"""
    assert "const chatBox = !editable && el.closest ? el.closest('#chatList') : null;" in BOOT_JS
    assert "box.contains(sel.getRangeAt(0).commonAncestorContainer)" in BOOT_JS
    assert "_ttsCtxBox = docRange ? docBox : (_ttsCtxRange ? chatBox : null);" in BOOT_JS
    assert "isDocBox ? _ttsCtxButton(_ttsCtxBox) : null" in BOOT_JS


def test_menu_click_reads_saved_range():
    assert "window.ttsSpeakSelection(_ttsCtxRange, _ttsCtxBox," in BOOT_JS
    assert "window.ttsSpeakSelection = function (range, container, button) {" in TTS_JS
    assert "if (!segments.length) {\n      showError('选中的文字没有可朗读的内容');" in TTS_JS


def test_selection_extraction_reuses_exclusions():
    assert "return splitChars(collectChars(root, range), maxLen || MAX_SEGMENT);" in TTS_JS
    assert "if (!range.intersectsNode(node)) return NodeFilter.FILTER_REJECT;" in TTS_JS
    assert "inside = range.comparePoint(node, i) >= 0;" in TTS_JS


def test_selection_read_stops_other_playback_first():
    assert "window.ttsSpeakSelection = function (range, container, button) {\n    stopAll();" in TTS_JS
    assert "window.ttsToggleDocument = function (button, container) {" in TTS_JS


def test_selection_reading_presses_top_button_and_click_stops():
    """选区朗读期间顶部「阅读」按钮呈凹陷态，点击即停止当前朗读。"""
    assert "function _ttsCtxButton(box)" in BOOT_JS
    # 按所在文档视图判断：主文档页（含其编辑预览）用 btnDocTts，编辑面板用 btnEditorTts
    assert "const editor = box && box.closest ? box.closest('#editorView') : null;" in BOOT_JS
    assert "return document.getElementById(editor ? 'btnEditorTts' : 'btnDocTts') ||" in BOOT_JS
    # 选区朗读传入按钮，run/stopAll 按会话绑定的按钮点亮与复位凹陷态
    assert "run('selection', segments, { button: button || null });" in TTS_JS
    assert "if (session.button) setDocButton(session.button, true);" in TTS_JS
    assert "if (session.button) setDocButton(session.button, false);" in TTS_JS
    assert "return !!(state.session && state.session.button &&" in TTS_JS
    assert "if (state.session) {\n      stopAll();\n      return false;\n    }" in TTS_JS
