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
"""前端朗读核心 static/tts.js 的规则约束测试（AC-9 / AC-10 / AC-32 ~ AC-35）。

前端播放依赖浏览器环境，这里按现有前端用例风格做源码级断言，
覆盖清洗排除范围、分段上限、预取、单一播放器与高亮降级。
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TTS_JS = (ROOT / "static" / "tts.js").read_text(encoding="utf-8")


def test_excludes_table_chart_code_and_media():
    """表格、图表、代码块、图片音视频与交互元素整棵跳过。"""
    assert "const EXCLUDE_SELECTOR = [" in TTS_JS
    for tag in ("'table'", "'pre'", "'img'", "'video'", "'audio'", "'svg'",
                "'canvas'", "'button'", "'.mermaid'", "'.chart'"):
        assert tag in TTS_JS


def test_segment_limit_and_sentence_punctuation():
    """按句末标点与换行分句，单段不超过 280 字。"""
    assert "const MAX_SEGMENT = 280;" in TTS_JS
    assert "const SENTENCE_END = new Set(['。', '！', '？', '!', '?', '；', ';']);" in TTS_JS
    assert "cur.length >= maxLen" in TTS_JS


def test_dom_ranges_are_recorded_without_touching_dom():
    """分段同时产出文本与 Range，只读取 DOM、不插入包裹节点。"""
    assert "document.createTreeWalker(root, NodeFilter.SHOW_TEXT" in TTS_JS
    assert "out.push({ text: text, range: makeRange(cur[s], cur[e - 1]) });" in TTS_JS
    assert "createRange()" in TTS_JS
    assert "insertBefore" not in TTS_JS
    assert "appendChild" not in TTS_JS


def test_cleaning_rules_cover_markdown_leftovers():
    """回退路径清洗围栏代码块、图片、链接、表格、标题与裸 URL。"""
    assert "```[\\s\\S]*?```" in TTS_JS
    assert "!\\[[^\\]]*\\]\\([^)]*\\)" in TTS_JS
    assert "https?:\\/\\/\\S+" in TTS_JS
    assert "<[^>]+>" in TTS_JS


def test_emoji_and_zero_width_are_skipped():
    assert "SKIP_CHAR_RE" in TTS_JS
    assert "\\u200B-\\u200D" in TTS_JS
    assert "\\u{1F000}-\\u{1FAFF}" in TTS_JS


def test_single_audio_element_and_prefetch_next_segment():
    """复用同一个 <audio>，播放当前段时预取下一段。"""
    assert "state.audio = new Audio();" in TTS_JS
    assert "startJob(i + 1);" in TTS_JS
    assert "new Audio(" in TTS_JS and TTS_JS.count("new Audio(") == 1


def test_highlight_uses_css_custom_highlight_and_degrades_silently():
    assert "CSS.highlights.set('tts-active', new Highlight(range));" in TTS_JS
    assert "function highlightSupported()" in TTS_JS
    assert "::highlight(tts-active)" in (ROOT / "static" / "app.css").read_text(encoding="utf-8")


def test_stop_releases_queue_and_highlight():
    assert "window.ttsStopAll = stopAll;" in TTS_JS
    assert "clearHighlight();" in TTS_JS
    assert "URL.revokeObjectURL" in TTS_JS


def test_qwen_does_not_pass_rate():
    assert "rate: engine === 'qwen' ? 0 : (Number(cfg.tts_rate) || 0)," in TTS_JS


def test_public_entry_points_exist():
    for name in ("ttsUpdateConfig", "ttsCanStart", "ttsStopAll", "ttsToggleDocument",
                 "ttsSpeakSelection", "ttsSpeakChat", "ttsUnlockAudio",
                 "ttsIsDocumentSpeaking", "ttsIsSpeaking", "ttsTogglePreview",
                 "ttsIsPreviewing"):
        assert "window." + name in TTS_JS


def test_preview_uses_temporary_config_and_toggles_pressed():
    """试听复用 run() 的临时配置通道，播放中再点即停止，按钮按下态随播放复位。"""
    assert "Object.assign({}, await loadConfig(), options.cfg || {})" in TTS_JS
    assert "window.ttsTogglePreview = function (button, cfg, text)" in TTS_JS
    assert "if (state.session && state.session.kind === 'preview') {" in TTS_JS
    assert "run('preview', [{ text: raw, range: null }], {" in TTS_JS
    assert "button.classList.toggle('pressed', on);" in TTS_JS
    assert "onStop: () => setPressed(false)," in TTS_JS
