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
"""任务确认问题与审批模式前端静态用例（AC-1、AC-2、AC-10）。"""

from sources.core.paths import STATIC_DIR


def _read(name):
    return (STATIC_DIR / name).read_text(encoding="utf-8")


def test_approval_capsule_in_input_row():
    html = _read("index.html")
    assert 'id="approvalModeBtn"' in html
    capsule = html.split('id="approvalModeBtn"', 1)[1].split("</button>", 1)[0]
    assert "手动审批" in capsule
    assert "ic-manual" in capsule and "ic-ai" in capsule
    assert "tool-label" in capsule and "tool-caret" in capsule
    assert 'aria-haspopup="menu"' in capsule
    # 审批胶囊位于联网搜索之前
    assert html.index('id="approvalModeBtn"') < html.index('id="webSearchToggle"')
    # 弹出菜单只提供手动审批 / 自动审批两项
    assert 'id="approvalMenu"' in html
    assert 'data-mode="manual"' in html and 'data-mode="ai"' in html
    assert "重要操作由你确认" in html
    assert "由 AI 审核，必要时再询问你" in html
    # 菜单不显示多余标题与「了解更多」入口
    assert "如何批准" not in html
    assert "了解更多" not in html
    assert "approvalMoreBtn" not in _read("app-core.js")
    assert ".apm-head" not in _read("app.css")


def test_approval_mode_is_session_pref_and_toggle():
    core = _read("app-core.js")
    defaults = core.split("const INPUT_PREF_DEFAULTS", 1)[1].split("};", 1)[0]
    assert "approvalMode: 'manual'" in defaults
    assert "{key: 'approvalMode', get: () => currentApprovalMode" in core
    assert "function applyApprovalMode" in core
    assert "function setApprovalMenuOpen" in core
    assert "APPROVAL_LABELS" in core
    assert "menu.querySelectorAll('.apm-item')" in core
    assert "aria-expanded" in core
    # 审批模式随每轮请求发送，后端按会话持久化
    assert "approval_mode: currentApprovalMode" in core
    assert "saveUiPrefs();" in core


def test_approval_menu_typography_matches_plus_menu():
    """审批菜单的字体、图标与左侧＋号弹出菜单保持一致，不使用粗体。"""
    css = _read("app.css")
    menu = css.split(".approval-menu {", 1)[1].split("}", 1)[0]
    assert "width: 232px" in menu
    assert "padding: 4px" in menu
    title = css.split(".apm-title {", 1)[1].split("}", 1)[0]
    assert "font-size: 13px" in title
    assert "font-weight: 400" in title
    desc = css.split(".apm-desc {", 1)[1].split("}", 1)[0]
    assert "font-size: 12px" in desc
    icon = css.split(".apm-icon svg {", 1)[1].split("}", 1)[0]
    assert "width: 14px" in icon and "height: 14px" in icon
    core = _read("app-core.js")
    assert "wrap.clientWidth - 244" in core


def test_approval_capsule_borderless_and_mode_icon():
    """胶囊无边框、默认透明背景，图标随当前审批方式切换：手动=手型，自动=盾牌。"""
    css = _read("app.css")
    btn = css.split(".approval-mode-btn {", 1)[1].split("}", 1)[0]
    assert "border: none" in btn
    assert "background: transparent" in btn
    assert ".approval-mode-btn .tool-icon .ic-ai { display: none; }" in css
    assert ".approval-mode-btn.mode-ai .tool-icon .ic-manual { display: none; }" in css
    assert ".approval-mode-btn.mode-ai .tool-icon .ic-ai { display: block; }" in css
    core = _read("app-core.js")
    assert "btn.classList.toggle('mode-ai', currentApprovalMode === 'ai')" in core


def test_question_card_render_and_answer_flow():
    core = _read("app-core.js")
    assert "function renderTaskQuestionCard" in core
    assert "function answerTaskQuestion" in core
    assert "pendingTaskQuestions" in core
    assert "/api/tasks/runs/${encodeURIComponent(runId)}/answer" in core
    assert "让 AI 代答" in core
    assert "输入答复后发送，继续当前任务" in core
    # 事件接入与自由文本路由：等待时输入框内容作为答复，不新建任务
    assert "case 'task_question':" in core
    assert "case 'task_question_resolved':" in core
    assert "answerTaskQuestion(waiting.runId, {text: answerText})" in core


def test_task_panel_waiting_state_and_restore_hook():
    board = _read("task-board.js")
    assert "等待用户确认..." in board
    assert "waiting_for_user" in board
    assert "window.taskQuestionRestore" in board
    assert "task-row-waiting" in board


def test_question_card_styles():
    css = _read("app.css")
    assert ".task-question-card" in css
    assert ".tq-option" in css
    assert ".tq-option:disabled" in css
    assert ".tq-ai" in css
    assert ".tq-resolved" in css
    assert ".task-row-waiting" in css
