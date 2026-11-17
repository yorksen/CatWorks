"""文档正文右键菜单「阅读」（AC-28 ~ AC-31）。"""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HTML = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
BOOT_JS = (ROOT / "static" / "boot.js").read_text(encoding="utf-8")
TTS_JS = (ROOT / "static" / "tts.js").read_text(encoding="utf-8")


def test_menu_item_is_first():
    menu_start = HTML.index('<div class="ctx-menu" id="textCtxMenu">')
    read = HTML.index('data-action="ttsRead"')
    cut = HTML.index('data-action="cut"')
    copy = HTML.index('data-action="copy"')
    select_all = HTML.index('data-action="selectAll"')
    assert menu_start < read < cut < copy < select_all
    assert ">阅读</span></button>" in HTML
    assert 'data-action="ttsRead" style="display:none"' in HTML


def test_item_only_for_doc_body_selection():
    assert "el.closest('#docContent, .doc-content, #docPreviewPane')" in BOOT_JS
    assert "const docBox = !editable && el.closest" in BOOT_JS
    assert "_ttsCtxRange = (docBox && hasSel && sel && sel.rangeCount)" in BOOT_JS
    assert "sel.getRangeAt(0).cloneRange()" in BOOT_JS


def test_menu_click_reads_saved_range():
    assert "window.ttsSpeakSelection(_ttsCtxRange, box);" in BOOT_JS
    assert "window.ttsSpeakSelection = function (range, container)" in TTS_JS
    assert "if (!segments.length) {\n      showError('选中的文字没有可朗读的内容');" in TTS_JS


def test_selection_extraction_reuses_exclusions():
    assert "return splitChars(collectChars(root, range), maxLen || MAX_SEGMENT);" in TTS_JS
    assert "if (!range.intersectsNode(node)) return NodeFilter.FILTER_REJECT;" in TTS_JS
    assert "inside = range.comparePoint(node, i) >= 0;" in TTS_JS


def test_selection_read_stops_other_playback_first():
    assert "window.ttsSpeakSelection = function (range, container) {\n    stopAll();" in TTS_JS
    assert "window.ttsToggleDocument = function (button, container) {\n    if (state.session" in TTS_JS
