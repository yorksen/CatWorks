"""消息排队与强行插入前端静态用例。

覆盖 specs/done/消息排队与强行插入.md 的验收标准：
- 队列面板位于输入卡片上方、默认隐藏（队列为空不显示）、非空时默认展开；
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
    assert 'id="msgQueueToggle"' in html
    assert '等待发送...' in html
    # 非空队列默认展开：会话状态初始化与新建状态均为 collapsed: false
    queue = _queue_js()
    assert queue.count("collapsed: false") >= 2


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
    rule = _rule(css, "#askBtn.stopping {")
    assert "background: #b9bfd0" in rule
    assert "cursor: default" in rule
    assert "#askBtn.stopping .ic-stop { display: none; }" in css
    assert "#askBtn.stopping::after" in css
    assert "@keyframes mq-spin" in css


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
    assert "rec.wasStopped || rec.hadError" in turn_end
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


def test_turn_scoped_cancel_and_stopped_event():
    """请求带 turn_id；取消接口按 turn_id 停止；收到 stopped 后结束流。"""
    core = _core_js()
    assert "turn_id: rec.turnId" in core
    assert "/api/ask/stream/cancel" in core
    cancel = core.split("function cancelTurn", 1)[1].split("function ", 1)[0]
    assert "rec.turnId" in cancel
    assert "rec.abortCtrl.abort()" in cancel
    assert "ev.type === 'stopped'" in core


def test_queue_reload_on_session_open():
    """打开会话与新建会话时加载队列并按需渲染。"""
    sessions = _sessions_js()
    assert sessions.count("window.msgQueueOnSessionOpen") >= 2


def test_stopped_turn_keeps_user_message_in_history():
    """停止的轮次保留用户消息：强行插入/下一轮发送时必须带上被打断的问题。"""
    core = _core_js()
    branch = core.split("} else if (stopped) {", 1)[1].split("}", 1)[0]
    assert "用户消息必须保留" in branch
    assert "splice" not in branch


def test_insert_caused_interruption_hides_stopped_marker():
    """被强行插入顶替的轮次不显示「已停止」，手动停止才显示。"""
    core = _core_js()
    assert "!rec.finalAnswer && !rec.pendingInsertId" in core
