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
"""聊天「语音回复」胶囊与自动朗读（AC-7 / AC-8 / AC-11 ~ AC-16）。"""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HTML = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
APP_CORE = (ROOT / "static" / "app-core.js").read_text(encoding="utf-8")
SESSIONS_JS = (ROOT / "static" / "sessions.js").read_text(encoding="utf-8")
UIPREFS = (ROOT / "sources" / "webui" / "uiprefs.py").read_text(encoding="utf-8")


def test_capsule_before_doc_parse_with_same_structure():
    tts = HTML.index('id="ttsReplyToggle"')
    doc_parse = HTML.index('id="docParseToggle"')
    ask = HTML.index('id="askBtn"')
    assert tts < doc_parse < ask
    assert 'class="web-toggle" id="ttsReplyToggle"' in HTML
    assert 'id="ttsReplyInput" hidden' in HTML
    assert ">语音回复</span>" in HTML


def test_toggle_persisted_per_session():
    """语音回复随会话输入区配置持久化：登记在配置表，按会话保存与恢复。"""
    assert '"ttsReply": False' in UIPREFS
    assert "{key: 'ttsReply', checkbox: 'ttsReplyInput', toggle: 'ttsReplyToggle'}" in APP_CORE
    assert "saveUiState({prefs: collectInputPrefs()})" in APP_CORE
    assert "applyInputPrefs((window.__UI_PREFS || {}).prefs || {});" in APP_CORE
    assert "applyInputPrefs(j.session.ui_prefs || {});" in SESSIONS_JS


def test_enable_requires_qwen_key_and_disable_stops():
    assert "if (window.ttsCanStart && !(await window.ttsCanStart()))" in APP_CORE
    assert "} else if (window.ttsStopAll) {\n      window.ttsStopAll();" in APP_CORE


def test_finalize_triggers_once_for_current_session_only():
    assert "if (!stopped && !rec.hadError && rec.finalAnswer && rec.sid === currentSessionId &&" in APP_CORE
    assert "document.getElementById('ttsReplyInput')?.checked === true && window.ttsSpeakChat" in APP_CORE
    assert "window.ttsSpeakChat(rec.bubble, rec.ansRaw);" in APP_CORE


def test_stop_hooks_for_generation_actions():
    assert "function stopAsk() {\n  if (window.ttsStopAll) window.ttsStopAll();" in APP_CORE
    assert "function resendMsg(el) {\n  if (window.ttsStopAll) window.ttsStopAll();" in APP_CORE
    assert "function delMsg(el) {\n  if (window.ttsStopAll) window.ttsStopAll();" in APP_CORE
    assert "// 发送新消息立即停止当前朗读；同时借这次用户交互解锁自动播放" in APP_CORE


def test_stop_hooks_for_session_switching():
    assert "async function newSession() {\n  if (window.ttsStopAll) window.ttsStopAll();" in SESSIONS_JS
    assert "// 切换会话立即停止朗读（聊天与文档共用同一条播放链路）" in SESSIONS_JS
    assert "function clearChat() {\n  if (window.ttsStopAll) window.ttsStopAll();" in SESSIONS_JS


def test_toggle_not_in_message_snapshot():
    """语音回复不进入消息配置快照：只作为输入区配置登记与触发朗读。"""
    assert "{key: 'ttsReply', checkbox: 'ttsReplyInput', toggle: 'ttsReplyToggle'}" in APP_CORE
    # 消息快照（options）仍只含检索模式 / 联网 / 深度思考
    assert "mode, web_search: webSearch, deep_think: deepThink" in APP_CORE


def test_chat_reading_does_not_highlight():
    """聊天窗口朗读不高亮文字：仅文档与选区朗读调用分段高亮。"""
    tts_js = (ROOT / "static" / "tts.js").read_text(encoding="utf-8")
    assert "if (kind !== 'chat') highlight(segments[i].range);" in tts_js
