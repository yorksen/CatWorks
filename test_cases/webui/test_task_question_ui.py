"""任务确认问题与审批模式前端静态用例（AC-1、AC-2、AC-10）。"""

from sources.core.paths import STATIC_DIR


def _read(name):
    return (STATIC_DIR / name).read_text(encoding="utf-8")


def test_approval_capsule_in_input_row():
    html = _read("index.html")
    assert 'id="approvalModeBtn"' in html
    capsule = html.split('id="approvalModeBtn"', 1)[1].split("</button>", 1)[0]
    assert "审批：人工" in capsule
    assert "tool-label" in capsule


def test_approval_mode_is_session_pref_and_toggle():
    core = _read("app-core.js")
    defaults = core.split("const INPUT_PREF_DEFAULTS", 1)[1].split("};", 1)[0]
    assert "approvalMode: 'manual'" in defaults
    assert "{key: 'approvalMode', get: () => currentApprovalMode" in core
    assert "function applyApprovalMode" in core
    assert "APPROVAL_LABELS" in core
    # 审批模式随每轮请求发送，后端按会话持久化
    assert "approval_mode: currentApprovalMode" in core
    assert "saveUiPrefs();" in core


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
