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
"""普通聊天选项卡片的前端静态断言（渲染、点选发送、历史重放）。"""

from sources.core.paths import STATIC_DIR


def _read(name):
    return (STATIC_DIR / name).read_text(encoding="utf-8")


def test_chat_question_event_renders_card_in_bubble():
    core = _read("app-core.js")
    assert "case 'chat_question':" in core
    assert "function renderChatQuestionCard(rec, q)" in core
    # 卡片内嵌在回答气泡里，可点选项带 data-label
    assert "rec.bubble.appendChild(wrap)" in core
    assert 'class="tq-option cq-option"' in core
    assert "data-label=" in core
    # 历史重放时只展示，不绑定点击
    assert "if (rec.replaying) return;" in core


def test_chat_question_option_click_sends_answer():
    core = _read("app-core.js")
    assert "function _wireChatQuestionOptions(wrap, rec, q)" in core
    assert "function _chatQuestionResolve(sid, answer)" in core
    # 点选项：先标记已选择，再作为下一条用户消息发出
    assert "_chatQuestionResolve(rec.sid, label)" in core
    assert "ask();" in core
    # 手动输入答复同样视为已答复
    assert "_chatQuestionResolve(_qSid(), '')" in core
    # 已答复提示
    assert "已选择：" in core


def test_chat_question_history_keeps_options_for_next_turn():
    core = _read("app-core.js")
    branch = core.split("if (!stopped && rec.chatQuestion)", 1)[1].split("else if", 1)[0]
    assert "rec.hist.push" in branch
    assert "可选：" in branch
    assert "toolTraceSummary(rec.events)" in branch


def test_chat_question_restored_when_last_message_is_question():
    core = _read("app-core.js")
    assert "function chatQuestionRestoreLast(sid, msgs)" in core
    assert "window.chatQuestionRestoreLast = chatQuestionRestoreLast" in core
    sessions = _read("sessions.js")
    assert "window.chatQuestionRestoreLast(sid, msgs)" in sessions


def test_chat_question_card_style_present():
    css = _read("app.css")
    assert ".chat-question-wrap { margin: 8px 0 0; }" in css
    assert ".chat-question-card { margin: 0; }" in css
    # 气泡正文是 pre-wrap：卡片必须收回 normal，否则模板换行会撑出大片空白
    card = css.split(".task-question-card {", 1)[1].split("}", 1)[0]
    assert "white-space: normal" in card
    assert "line-height: 1.5" in card
