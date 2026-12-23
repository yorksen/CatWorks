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
"""消息排队与强行插入前端静态用例。

覆盖 specs/done/消息排队与强行插入.md 的验收标准：
- 队列面板位于输入卡片上方、默认隐藏（队列为空不显示），折叠态沿用服务端偏好；
- 悬浮卡片样式与 hover 才显示的操作图标（编辑/强行插入/删除）；
- 入队入口只有 Enter，发送按钮在有进行中问答时已被停止按钮取代；
- 停止中按钮禁用置灰并显示进度圈，收到 stopped 后才恢复；
- 强行插入标记「插入中」并可撤回；恢复条目与出错/停止后不自动续发；
- 打开/新建会话时加载队列。
"""

from sources.core.paths import STATIC_DIR


def _html():
    return (STATIC_DIR / "index.html").read_text(encoding="utf-8")


def _css():
    return (STATIC_DIR / "app.css").read_text(encoding="utf-8")


def _queue_js():
    return (STATIC_DIR / "msg-queue.js").read_text(encoding="utf-8")


def _core_js():
    return (STATIC_DIR / "app-core.js").read_text(encoding="utf-8")


def _sessions_js():
    return (STATIC_DIR / "sessions.js").read_text(encoding="utf-8")


def _task_board_js():
    return (STATIC_DIR / "task-board.js").read_text(encoding="utf-8")


def _rule(css, selector_part):
    idx = css.index(selector_part)
    start = css.index("{", idx)
    return css[start + 1:css.index("}", start)]


def test_panel_between_input_column_and_input_card():
    """面板挂在输入列内、输入卡片之前，默认隐藏，文案与结构完整。"""
    html = _html()
    assert html.index('class="chat-input-col"') < html.index('id="msgQueuePanel"')
    assert html.index('id="msgQueuePanel"') < html.index('id="chatInputWrap"')
    assert '<div class="msg-queue-panel" id="msgQueuePanel" hidden>' in html
    assert 'class="mq-card"' in html
    assert 'id="msgQueueList"' in html
    assert 'id="sharedPanelFooter"' in html
    assert 'id="msgQueueTab"' in html
    assert 'id="taskBoardTab"' in html
    assert 'id="taskBoardView"' in html
    assert 'id="sharedPanelCollapse"' in html
    assert '等待发送...' in html
    # 折叠态是全局偏好：初始默认展开，启动时从 /api/layout 恢复，切换后写回
    board = _task_board_js()
    assert "let collapsed = false" in board
    assert "msg_queue_collapsed" in board
    assert board.count("fetch('/api/layout')") >= 2
    assert "persistCollapsed();" in board


def test_shared_tabs_keep_fixed_order_and_switch_views():
    """页签固定：第一个图标任务清单、第二个图标等待发送；点击各自切换视图。"""
    html = _html()
    assert html.index('id="taskBoardTab"') < html.index('id="msgQueueTab"')
    board = _task_board_js()
    # 不再因当前视图把按钮换到左侧，避免图标位置与列表对应关系漂移
    assert "insertBefore(left, summary)" not in board
    assert "qTab.addEventListener('click'" in board
    assert "tTab.addEventListener('click'" in board
    assert "choose('queue')" in board and "choose('tasks')" in board


def test_empty_list_tabs_stay_clickable_and_show_empty_state():
    """列表为空时页签仍可点击，切过去显示空态，不自动跳回另一视图。"""
    board = _task_board_js()
    assert "qTab.disabled = false" in board
    assert "tTab.disabled = false" in board
    assert "qTab.disabled = !qHas" not in board
    assert "tTab.disabled = !tHas" not in board
    assert "if (!qTab.disabled)" not in board
    assert "if (!tTab.disabled)" not in board
    # 不再因当前视图为空而强制切回另一视图
    assert "activeView === 'queue' && !qHas" not in board
    assert "activeView === 'tasks' && !tHas" not in board
    assert "暂无任务清单" in board
    queue = _queue_js()
    assert "暂无等待发送的消息" in queue
    assert "panel-empty" in queue
    assert ".panel-empty" in _css()


def test_panel_hidden_when_task_and_queue_both_empty():
    """任务列表与消息队列都为空时，共享浮框整体隐藏。"""
    board = _task_board_js()
    assert "if (!qHas && !tHas)" in board
    assert "panel.hidden = true" in board
    assert "panel.classList.remove('expanded')" in board


def test_successful_task_run_clears_task_list():
    """全部任务成功完成时自动清空任务列表；存在失败/阻塞则保留。"""
    board = _task_board_js()
    assert "if (status === 'completed')" in board
    assert "st.run = null" in board
    assert "st.run.status = status" in board
    assert "activeView = 'queue'" in board


def test_turn_end_autosends_after_finished_task_run():
    """任务运行 completed / completed_with_errors 都自动续发；仅失败类保留队列。"""
    js = _queue_js()
    assert "taskStatus === 'completed'" in js
    assert "taskStatus === 'completed_with_errors'" in js
    assert "if (taskStatus && !taskFinished) return;" in js
    assert "if (rec.hadError && !taskFinished) return;" in js
    assert "if (rec.wasStopped) return;" in js


def test_queue_script_loaded_after_core_and_attach():
    """队列脚本在 app-core.js / app-attach.js 之后加载（依赖其全局变量）。"""
    html = _html()
    queue = html.index('/static/msg-queue.js')
    assert queue > html.index('/static/app-core.js')
    assert queue > html.index('/static/app-attach.js')


def test_panel_and_hover_action_styles():
    """透明容器 + 悬浮卡片；操作图标默认隐藏、hover 才显示。"""
    css = _css()
    assert "margin-bottom: 20px" in _rule(css, ".msg-queue-panel")
    assert "border-radius: 16px" in _rule(css, ".mq-card")
    assert "box-shadow" in _rule(css, ".mq-card")
    acts = _rule(css, ".mq-acts")
    assert "opacity: 0" in acts
    assert ".mq-row:hover .mq-acts" in css
    assert ".mq-row.inserting .mq-acts" in css
    assert "rotate(180deg)" in css


def test_stopping_button_style():
    """停止中：按钮禁用置灰，隐藏停止图标并显示旋转进度圈。"""
    css = _css()
    rule = _rule(css, "#askBtn.stopping, #askBtn.parsing {")
    assert "background: #b9bfd0" in rule
    assert "cursor: default" in rule
    assert "#askBtn.stopping .ic-stop { display: none; }" in css
    assert "#askBtn.stopping::after" in css
    assert "@keyframes mq-spin" in css


def test_parsing_disables_send_with_progress_spinner():
    """附件解析中：发送按钮禁用并显示进度圈，而不是可点但无效果的发送图标。"""
    core = _core_js()
    fn = core.split("function updateAskBtn", 1)[1].split("\n}", 1)[0]
    assert "btn.classList.toggle('parsing', parsing)" in fn
    assert "btn.disabled = parsing;" in fn
    css = _css()
    assert "#askBtn.parsing .ic-send { display: none; }" in css
    assert "#askBtn.parsing::after" in css


def test_enter_is_the_only_enqueue_entry():
    """有进行中问答时 Enter 走入队；停止中只提示，不入队也不发送。"""
    core = _core_js()
    assert "window.msgQueueEnqueueCurrent()" in core
    assert "正在停止上一轮，请稍候" in core
    # 入队只复制当前输入内容，队列路径不触发 ask()
    queue = _queue_js()
    assert "async function enqueueCurrent()" in queue
    assert "attachedFiles = [];" in queue
    assert "externalDocs = [];" in queue


def test_queue_item_actions_and_insert_stop():
    """编辑回填输入框、强行插入复用停止链路、插入中按钮变为停止。"""
    queue = _queue_js()
    edit = queue.split("async function editItem", 1)[1].split("async function", 1)[0]
    assert "input.value" in edit and "j.text" in edit
    assert "renderAttachedChips" in edit

    insert = queue.split("function insertItem", 1)[1].split("function ", 1)[0]
    assert "item.inserting = true" in insert
    assert "rec.pendingInsertId = item.id" in insert
    assert "stopAsk()" in insert
    # 平时用发送箭头图标，进入插入中后才变为「圆圈+正方形」停止图标
    icons = queue.split("const ICONS = {", 1)[1].split("};", 1)[0]
    stop_icon = icons.split("stop:", 1)[1].split("'", 2)[1]
    assert '<circle cx="12" cy="12" r="9"/>' in stop_icon
    assert '<rect x="9" y="9" width="6" height="6"' in stop_icon
    assert "insert:" in icons and "polygon points=\"22 2 15 22 11 13 2 9 22 2\"" in icons

    # 等待发送期间，强行插入按钮就地变为停止按钮；点击后留在队列、不发送
    row_acts = queue.split("function buildRow", 1)[1].split("function ", 1)[0]
    assert "mq-stop" in row_acts and "消息留在队列" in row_acts
    assert "ICONS.insert)" in row_acts
    stopfn = queue.split("function stopInsert", 1)[1].split("function ", 1)[0]
    assert "rec.pendingInsertId = null" in stopfn
    assert "item.cancelled = true" in stopfn
    assert "item.inserting = false" in stopfn

    # 取件途中被停止：消息原样写回队列并标记 restored（不自动续发）
    send = queue.split("async function sendItem", 1)[1].split("async function", 1)[0]
    assert "if (item.cancelled)" in send
    assert "restored: true" in send


def test_restored_and_stopped_items_are_not_auto_sent():
    """恢复条目、出错/被停止的轮次都不自动续发。"""
    queue = _queue_js()
    auto = queue.split("function maybeAutoSend", 1)[1].split("function ", 1)[0]
    assert "head.restored" in auto and "head.inserting" in auto
    turn_end = queue.split("function onTurnEnd", 1)[1].split("function ", 1)[0]
    assert "if (rec.wasStopped) return;" in turn_end
    assert "taskFinished" in turn_end
    # 恢复出来的条目标记 restored，且不随刷新丢失
    refresh = queue.split("async function refresh", 1)[1].split("async function", 1)[0]
    assert "restored" in refresh


def test_attachment_snapshot_and_take_before_send():
    """入队携带附件与配置快照；发送前先 take（失效返回提示且保留条目）。"""
    queue = _queue_js()
    collect = queue.split("function collectAttachments", 1)[1].split("// ---", 1)[0]
    assert "kind: 'in'" in collect
    assert "kind: 'asset-folder'" in collect
    assert "kind: 'ref'" in collect
    assert "web_search" in queue and "deep_think" in queue

    send = queue.split("async function sendItem", 1)[1].split("async function", 1)[0]
    assert "take(sid, item.id)" in send
    assert "部分附件已失效，请编辑后重新选择" in send
    assert "payload.fromQueue = true" in send


def test_edit_take_allowed_while_session_busy():
    """排队消息尚未执行：编辑取件不占用执行权，会话执行中也能取出编辑/删除。"""
    queue = _queue_js()
    take_fn = queue.split("async function take", 1)[1].split("async function", 1)[0]
    assert "body.purpose = purpose" in take_fn
    edit = queue.split("async function editItem", 1)[1].split("async function", 1)[0]
    assert "take(sid, item.id, 'edit')" in edit
    # 真正发送仍走默认 purpose=send，保留执行权预检
    send = queue.split("async function sendItem", 1)[1].split("async function", 1)[0]
    assert "take(sid, item.id)" in send
    assert "'edit'" not in send


def test_copy_buttons_for_queue_and_task_rows():
    """队列行与任务行右侧均提供「复制」工具按钮，各自复制对应文字。"""
    queue = _queue_js()
    queue_icons = queue.split("const ICONS = {", 1)[1].split("};", 1)[0]
    assert "copy:" in queue_icons
    row = queue.split("function buildRow", 1)[1].split("function ", 1)[0]
    assert "mq-copy" in row and "ICONS.copy" in row
    assert "复制消息文字" in row
    assert "copy.disabled = !item.text;" in row
    # 复制按钮位于编辑按钮之前（红框位置）
    assert row.index("mq-copy") < row.index("mq-edit")
    copy_fn = queue.split("function copyItem", 1)[1].split("function ", 1)[0]
    assert "_copyText(text, '已复制消息文字')" in copy_fn
    click_handler = queue.split("list.addEventListener('click'", 1)[1]
    assert ".mq-copy" in click_handler

    board = _task_board_js()
    board_icons = board.split("const ICONS = {", 1)[1].split("};", 1)[0]
    assert "copy:" in board_icons
    tasks_fn = board.split("function renderTasks", 1)[1].split("function ", 1)[0]
    assert "task-copy" in tasks_fn and "ICONS.copy" in tasks_fn
    assert "复制任务描述" in tasks_fn
    # 点击复制不得触发行展开/折叠
    assert "e.stopPropagation();" in tasks_fn
    copy_task = board.split("function copyTask", 1)[1].split("function ", 1)[0]
    assert "_copyText(text, '已复制任务描述')" in copy_task
    css = _css()
    assert ".task-row:hover .task-copy" in css
    assert ".task-copy svg" in css


def test_finished_task_delete_button_and_panel_auto_hide():
    """终态任务可手动删除（复制按钮右侧），执行中/待执行任务不显示删除。"""
    board = _task_board_js()
    board_icons = board.split("const ICONS = {", 1)[1].split("};", 1)[0]
    assert "trash:" in board_icons
    assert "TASK_DELETABLE = ['completed', 'failed', 'blocked']" in board
    assert "function runIsActive(run)" in board
    tasks_fn = board.split("function renderTasks", 1)[1].split("function ", 1)[0]
    # 删除按钮在复制按钮之后，仅运行结束且任务终态时渲染
    assert tasks_fn.index("task-copy") < tasks_fn.index("task-del")
    assert "!runIsActive(run) && TASK_DELETABLE.includes(status)" in tasks_fn
    assert "deleteTask(t)" in tasks_fn
    assert "e.stopPropagation();" in tasks_fn
    delete_fn = board.split("async function deleteTask", 1)[1].split("async function", 1)[0]
    assert "/api/tasks/active/tasks/" in delete_fn
    assert "await refresh(sid);" in delete_fn
    css = _css()
    assert ".task-row:hover .task-del" in css
    # 删完所有任务后 active 返回 null → 既有空列表规则隐藏共享浮框
    assert "if (!qHas && !tHas)" in board
    assert "panel.hidden = true" in board


def test_missing_attachment_keeps_item_and_toasts():
    """ST-MQ-15/16：知识库/资产引用失效时 take 返回 409，提示且条目保留、不发送。"""
    queue = _queue_js()
    send = queue.split("async function sendItem", 1)[1].split("async function", 1)[0]
    # 409 分支必须在出队之前 return，条目才不会被静默丢弃
    assert send.index("if (!j.ok)") < send.index("removeLocal(sid, item.id)")
    assert "部分附件已失效，请编辑后重新选择" in send
    # 编辑入口同样提示重新选择，不静默丢弃
    assert "部分附件已失效，请重新选择后再发送" in queue


def test_error_turn_pauses_auto_send_and_later_success_resumes():
    """ST-MQ-28：本轮出错不自动续发，队列保留；之后任意一轮正常完成恢复自动发送。"""
    core = _core_js()
    queue = _queue_js()
    assert "if (ev.type === 'error') rec.hadError = true;" in core
    on_end = queue.split("function onTurnEnd", 1)[1].split("// ---", 1)[0]
    assert "if (rec.wasStopped) return;" in on_end
    # 任务运行已完成时，过程中可恢复的 error 不拦截续发；失败类终态才保留队列
    assert "if (rec.hadError && !taskFinished) return;" in on_end
    assert "if (taskStatus && !taskFinished) return;" in on_end
    assert on_end.index("if (rec.hadError && !taskFinished) return;") < on_end.index("maybeAutoSend();")


def test_turn_scoped_cancel_and_stopped_event():
    """请求带 turn_id；取消接口按 turn_id 停止并区分手动/强行插入。"""
    core = _core_js()
    assert "turn_id: rec.turnId" in core
    assert "/api/ask/stream/cancel" in core
    cancel = core.split("function cancelTurn", 1)[1].split("function ", 1)[0]
    assert "rec.turnId" in cancel
    assert "reason: rec.pendingInsertId ? 'insert' : 'manual'" in cancel
    assert "rec.abortCtrl.abort()" in cancel
    assert "ev.type === 'stopped'" in core


def test_queue_reload_on_session_open():
    """打开会话与新建会话时加载队列并按需渲染。"""
    sessions = _sessions_js()
    assert sessions.count("window.msgQueueOnSessionOpen") >= 2


def test_stopped_turn_saves_partial_output_and_note():
    """手动停止：部分输出+末尾终止提示一并入历史，用户说「继续」时模型知道进度。"""
    core = _core_js()
    branch = core.split("} else if (stopped) {", 1)[1]
    assert "rec.streamedText" in branch[:400]
    assert "输出被手动终止" in branch[:400]
    assert "const trace = toolTraceSummary(rec.events);" in branch[:800]
    assert "rec.hist.push({role: 'system', content: trace})" in branch[:800]
    assert "rec.pendingInsertId" in branch[:400]


def test_stopped_note_rendered_live_and_on_replay():
    """手动停止提示：实时收尾与历史重放共用 appendStoppedNote，灰色小字单独一行。"""
    core = _core_js()
    assert "function appendStoppedNote(rec)" in core
    assert "if (!rec.pendingInsertId) appendStoppedNote(rec);" in core
    assert "if (ev.manual) appendStoppedNote(rec);" in core
    rule = _rule(_css(), ".msg-stopped-note")
    assert "color:" in rule and "font-size:" in rule


def test_insert_caused_interruption_hides_stopped_marker():
    """被强行插入顶替的轮次不显示终止提示，手动停止才显示。"""
    core = _core_js()
    assert "if (!rec.pendingInsertId) appendStoppedNote(rec);" in core


def test_user_msg_renders_config_icons_from_options():
    """用户气泡顶部按配置快照渲染图标：联网/深度思考/检索方式，未启用则不渲染。"""
    core = _core_js()
    assert 'class="msg-col"' in core
    assert "configIconsHtml(options)" in core
    fn = core.split("function configIconsHtml", 1)[1].split("\nfunction ", 1)[0]
    assert "options.web_search === true" in fn
    # 深度思考三档共用同一灯泡图标，档位只体现在 tooltip 文案
    assert "if (['low', 'high', 'max'].includes(dt))" in fn
    assert "items.push(['深度思考：' + (DEEP_THINK_LABELS[dt] || dt), 'think'])" in fn
    # 无知识库（none）不显示检索图标，其余检索方式各自显示
    assert "['auto', 'vector', 'hybrid', 'entity'].includes(mode)" in fn
    assert "msg-config-icons" in fn


def test_deep_think_icon_matches_input_capsule():
    """深度思考配置图标复用输入框胶囊按钮的灯泡图标，三档形态完全一致。"""
    core = _core_js()
    capsule = _html().split('id="deepThinkBtn"', 1)[1].split("</button>", 1)[0]
    bulb = '<path d="M12 2a7 7 0 0 0-4 12.7V17a2 2 0 0 0 2 2h4a2 2 0 0 0 2-2v-2.3A7 7 0 0 0 12 2z"/>'
    assert bulb in capsule
    fn = core.split("function _configIcon", 1)[1].split("\nfunction ", 1)[0]
    assert bulb in fn
    # 档位不再区分图标形态：不存在旧的三套灯泡
    assert "think_low" not in core and "think_high" not in core and "think_max" not in core


def test_config_icons_smaller_than_actions_and_hover_reserved():
    """配置图标略小于操作按钮（17px），行高先占位，hover 气泡列时才淡入；
    悬停整条消息行的空白处不触发（与气泡下方操作按钮的触发范围一致）。"""
    css = _css()
    row = _rule(css, ".msg-config-icons")
    assert "height: 16px" in row and "opacity: 0" in row
    assert ".msg-user .msg-col:hover .msg-config-icons { opacity: 1; }" in css
    assert ".msg-user:hover .msg-config-icons" not in css
    icon = _rule(css, ".msg-config-icon {")
    assert "width: 13px" in icon and "height: 13px" in icon
    assert ".msg-config-icon.dt-low" not in css
    # 首条消息为上方 tooltip 预留空间，贴滚动容器顶部时不被裁切
    assert ".chat-list > .msg:first-child { margin-top: 12px; }" in css


def test_resend_while_inflight_enqueues_with_options():
    """进行中重发改为入队，并携带原文、附件引用与当时的配置快照。"""
    core = _core_js()
    queue = _queue_js()
    # 用户气泡记录本轮配置快照，历史恢复与实时提问都要写入
    assert "wrap.dataset.options = JSON.stringify(options)" in core
    assert ("appendMsg('user', m.content, null, m.mid, m.attachments || [], [], "
            "undefined, m.options, m.ts)") in _sessions_js()
    # 重发不再直接 return，改为入队并透传配置
    resend = core[core.index("function resendMsg"):]
    resend = resend[:resend.index("\n}")]
    assert "curInflight()" in resend
    assert "msgQueueEnqueuePayload" in resend
    assert "parseMsgOptions(userWrap)" in resend
    # 组件侧提供通用入队入口，并保留配置快照
    assert "window.msgQueueEnqueuePayload = enqueuePayload" in queue
    assert "const options = (data && data.options) || {" in queue


def test_deep_think_switch_allowed_while_inflight():
    """进行中也可切换深度思考：档位在发送/入队瞬间快照，不回改已发出的轮次。"""
    core = _core_js()
    queue = _queue_js()
    handler = core.split("setupDeepThinkBtn", 1)[1].split("})();", 1)[0]
    # 按钮点击不再被进行中状态拦截
    assert "curInflight()" not in handler
    assert "无法切换深度思考" not in core
    # 手动发送按发送瞬间的档位写入本轮快照
    assert "deepThink = ov && ov.deep_think ? ov.deep_think : currentDeepThink" in core
    # 入队按入队瞬间的档位写入队列条目快照
    assert "deep_think: typeof currentDeepThink !== 'undefined' ? currentDeepThink : 'off'" in queue


def test_deep_think_tooltip_reflects_current_level():
    """胶囊 tooltip 随档位更新并标明当前强度，窄屏收成圆钮时仍可辨认。"""
    core = _core_js()
    fn = core.split("function updateDeepThinkBtn", 1)[1].split("\n}", 1)[0]
    assert "const levelText = DEEP_THINK_LABELS[currentDeepThink];" in fn
    assert ("btn.title = '深度思考：当前' + levelText + '（点击循环切换：关闭→低→高→最高）';"
            in fn)


def test_enqueue_auto_switches_to_queue_view():
    """新消息入队后，共享浮框自动切到等待发送页签（当前已是则不动）。"""
    queue = _queue_js()
    fn = queue.split("async function enqueuePayload", 1)[1].split("async function", 1)[0]
    assert "window.taskBoardShowView('queue')" in fn
    # 入队渲染后再切页签，保证列表已就绪
    assert fn.index("render();") < fn.index("window.taskBoardShowView('queue')")
    board = _task_board_js()
    assert "window.taskBoardShowView = autoSwitch;" in board


def test_restored_item_auto_switches_to_queue_view():
    """取件途中被停止、消息写回队列后，同样自动切到等待发送页签。"""
    queue = _queue_js()
    # 第二个分支：take 取件完成后发现被取消，消息写回队列
    seg = queue.split("if (item.cancelled) {", 2)[2].split("return;", 1)[0]
    assert "let restored = false;" in seg
    assert "if (restored" in seg
    assert "window.taskBoardShowView('queue')" in seg


def test_new_subtasks_auto_switch_to_task_view():
    """新增子任务（新运行或同运行内任务数增加）时自动切到任务视图并展开浮框。"""
    board = _task_board_js()
    assert "function taskCount(run)" in board
    assert "function tasksAdded(prevRun, nextRun)" in board
    assert "return n > taskCount(prevRun);" in board
    snap = board.split("if (ev.type === 'task_run_snapshot'", 1)[1].split("if (ev.type === 'done'", 1)[0]
    assert "autoSwitch('tasks')" in snap
    auto = board.split("function autoSwitch(view)", 1)[1].split("\n  }", 1)[0]
    assert "if (activeView === view)" in auto       # 已是目标页签则保持不动
    assert "activeView = view;" in auto
    assert "userChosen = true;" in auto             # 防止默认规则把视图回跳
    assert "expandPanel();" in auto                 # 折叠时展开，保证立即可见


def test_footer_row_click_toggles_collapse():
    """整行 footer 可点击折叠/展开；页签只切换视图，箭头保持原行为。"""
    board = _task_board_js()
    assert "sharedPanelFooter" in board
    assert "function toggleCollapse()" in board
    footer = board.split("if (footer) footer.addEventListener('click'", 1)[1].split("});", 1)[0]
    assert "closest('.shared-tab')" in footer
    assert "closest('.shared-collapse')" in footer
    assert "toggleCollapse();" in footer
    css = _css()
    footer_rule = _rule(css, ".shared-panel-footer {")
    assert "cursor: pointer" in footer_rule


def test_panel_text_not_selectable():
    """任务清单与消息队列浮框内文字不可被光标选中（含摘要与空态）。"""
    css = _css()
    rule = _rule(css, ".msg-queue-panel {")
    assert "-webkit-user-select: none" in rule
    assert "user-select: none" in rule
