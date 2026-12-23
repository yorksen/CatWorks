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
"""长期记忆前端静态结构测试。

覆盖 specs/done/长期记忆机制.md 的 AC-5~14、AC-35~37 中可由源码验证的契约：
设置页迁移与开关、全局/会话记忆编辑入口、非阻塞保存与版本校验，以及
memory_recall 折叠块的实时渲染和历史重放。运行时行为由接口测试与 ST 清单补充。
"""

import re

from sources.core.paths import STATIC_DIR


def _read(name: str) -> str:
    return (STATIC_DIR / name).read_text(encoding="utf-8")


def _func(src: str, name: str) -> str:
    """提取顶层同步/异步函数，避免其它函数中的同名字符串干扰断言。"""
    match = re.search(
        r"(?:async\s+)?function\s+" + re.escape(name)
        + r"\s*\([^)]*\)\s*\{.*?\n\}", src, re.S)
    assert match, f"未找到函数 {name}"
    return match.group(0)


def _region(src: str, start_marker: str, end_marker: str) -> str:
    start = src.index(start_marker)
    end = src.index(end_marker, start + len(start_marker))
    return src[start:end]


def _settings_pane(name: str, next_marker: str) -> str:
    return _region(_read("index.html"), f'data-settings-pane="{name}"', next_marker)


def _stream_case(event_type: str) -> str:
    body = _func(_read("app-core.js"), "applyStreamEvent")
    start = body.index(f"case '{event_type}':")
    match = re.search(r"\n    case '", body[start + 1:])
    assert match, f"{event_type} 后未找到下一事件分支"
    return body[start:start + 1 + match.start()]


def test_memory_tab_is_between_knowledge_and_media_and_owns_work_guide():
    """AC-5：新页签位置正确，工作指南卡片完整迁出通用页签。"""
    html = _read("index.html")
    nav = _region(html, 'id="settingsNav"', "</nav>")
    tabs = re.findall(r'data-settings-tab="([^"]+)"[^>]*>([^<]+)</button>', nav)
    tab_names = [name for name, _ in tabs]
    assert ("memory", "工作指南与记忆") in tabs
    assert tab_names.index("knowledge") < tab_names.index("memory") < tab_names.index("media")

    general = _settings_pane("general", 'data-settings-pane="knowledge"')
    memory = _settings_pane("memory", 'id="globalMemoryView"')
    assert 'id="cfgSystemPrompt"' in general
    assert "<h2>工作指南</h2>" not in general
    assert 'id="cfgAgentsMdEnabled"' not in general
    assert "<h2>工作指南</h2>" in memory
    assert 'id="cfgAgentsMdEnabled"' in memory
    assert "开启 AGENTS.md" in memory
    assert "仅读取资产目录根目录下的 AGENTS.md" in memory
    assert memory.index("<h2>工作指南</h2>") < memory.index("<h2>记忆</h2>")

    settings = _read("settings.js")
    match = re.search(r"const SETTINGS_TABS\s*=\s*\[([^]]+)\]", settings)
    assert match
    registered = re.findall(r"'([^']+)'", match.group(1))
    assert registered.index("knowledge") < registered.index("memory") < registered.index("media")


def test_memory_controls_default_load_reset_and_save():
    """AC-6：两个开关默认关闭，加载、恢复默认和保存均使用既定配置字段。"""
    memory = _settings_pane("memory", 'id="globalMemoryView"')
    for element_id, label in (
        ("cfgMemoryEnabled", "启用记忆"),
        ("cfgMemoryAutoEnabled", "自动生成记忆"),
    ):
        assert label in memory
        tag = re.search(rf'<input\b[^>]*\bid="{element_id}"[^>]*>', memory)
        assert tag and 'type="checkbox"' in tag.group(0)
        assert "checked" not in tag.group(0), "两个记忆开关的 HTML 默认态均应为关闭"
    assert 'id="btnEditGlobalMemory"' in memory

    settings = _read("settings.js")
    opened = _func(settings, "openSettings")
    reset = _func(settings, "resetToDefaultConfig")
    saved = _func(settings, "saveSettings")
    for element_id, field in (
        ("cfgMemoryEnabled", "memory_enabled"),
        ("cfgMemoryAutoEnabled", "memory_auto_enabled"),
    ):
        assert re.search(
            rf"getElementById\('{element_id}'\)\.checked\s*=\s*!!c\.{field}", opened)
        assert re.search(rf"\b{field}\s*:\s*false\b", opened)
        assert re.search(
            rf"getElementById\('{element_id}'\)\.checked\s*=\s*!!d\.{field}", reset)
        assert re.search(
            rf"{field}\s*:\s*document\.getElementById\('{element_id}'\)\.checked", saved)
    assert opened.count("_syncMemorySwitchState()") >= 1
    assert reset.count("_syncMemorySwitchState()") >= 1


def test_auto_memory_switch_tracks_master_switch():
    """AC-7、AC-8：总开关关闭只禁用自动开关，不隐藏文件管理入口。"""
    settings = _read("settings.js")
    sync = _func(settings, "_syncMemorySwitchState")
    assert re.search(r"auto\.disabled\s*=\s*!enabled\.checked", sync)
    assert "auto.setAttribute('aria-disabled'" in sync
    assert "row.classList.toggle('is-disabled'" in sync
    assert re.search(
        r"cfgMemoryEnabled'\)\.addEventListener\('change',\s*_syncMemorySwitchState\)",
        settings)

    memory = _settings_pane("memory", 'id="globalMemoryView"')
    assert 'id="btnEditGlobalMemory"' in memory
    sessions = _read("sessions.js")
    assert "cfgMemoryEnabled" not in sessions
    assert "memory_enabled" not in sessions


def test_global_memory_is_inline_settings_subview_with_markdown_preview():
    """AC-9：全局记忆替换设置内容区，提供返回/编辑并复用 Markdown 浏览。"""
    html = _read("index.html")
    view = _region(html, 'id="globalMemoryView"', 'data-settings-pane="media"')
    for element_id in (
        "btnGlobalMemoryBack", "btnGlobalMemoryEdit", "btnGlobalMemorySave",
        "globalMemoryContent", "globalMemoryEditor",
    ):
        assert f'id="{element_id}"' in view
    assert "<dialog" not in view.lower()

    settings = _read("settings.js")
    opened = _func(settings, "openGlobalMemoryView")
    rendered = _func(settings, "_renderGlobalMemoryView")
    assert "switchSettingsTab('memory')" in opened
    assert re.search(r"fetch\('/api/memory/global'\)(?!\s*,)", opened), "加载应使用固定 GET"
    assert "view.hidden = false" in opened
    assert "pane.hidden = pane.dataset.settingsPane !== tab" in _func(
        settings, "switchSettingsTab")
    assert "mtimeNs: data.mtime_ns" in opened
    assert "preview.innerHTML = renderMarkdown" in rendered
    assert "editor.hidden = !st.editing" in rendered


def test_global_memory_save_return_and_unsaved_confirmation():
    """AC-10、AC-35：固定 PUT 保存、保留返回路径，脏草稿返回需确认。"""
    settings = _read("settings.js")
    saved = _func(settings, "saveGlobalMemory")
    closed = _func(settings, "closeGlobalMemoryView")
    assert "if (!st || !st.editing || st.saving) return" in saved
    assert re.search(r"fetch\('/api/memory/global'\s*,\s*\{", saved)
    assert re.search(r"method\s*:\s*'PUT'", saved)
    assert re.search(
        r"JSON\.stringify\(\{\s*content\s*:\s*st\.draft\s*,"
        r"\s*mtime_ns\s*:\s*st\.mtimeNs\s*\}\)", saved)
    assert "st.base = data.content || ''" in saved
    assert "st.editing = false" in saved
    assert "data.formatted" in saved

    assert "_globalMemoryDirty()" in closed
    assert "appConfirm(" in closed
    assert "if (!go) return" in closed
    assert "switchSettingsTab('memory')" in closed
    for body in (saved, closed, _func(settings, "switchSettingsTab")):
        assert "AbortController" not in body
        assert ".abort(" not in body


def test_global_memory_save_locks_only_editor_and_handles_stale_mtime():
    """AC-35：保存中禁用提交并只读编辑区；HTTP 409 走非 2xx 错误路径且保留草稿。"""
    settings = _read("settings.js")
    rendered = _func(settings, "_renderGlobalMemoryView")
    saved = _func(settings, "saveGlobalMemory")
    assert "saveBtn.disabled = st.saving" in rendered
    assert "saveBtn.textContent = st.saving ? '保存中…' : '保存'" in rendered
    assert "editor.readOnly = st.saving" in rendered
    assert "if (!document.getElementById('globalMemoryView').hidden)" in saved

    # 后端以 409 表示 mtime 冲突；前端统一拒绝所有非 ok 响应，不能推进成功基线。
    conflict = re.search(r"if\s*\(!resp\.ok\s*\|\|\s*!data\.ok\)\s*throw", saved)
    assert conflict
    assert conflict.start() < saved.index("st.base = data.content")
    assert "showToast('保存失败：'" in saved
    assert "st.saving = false" in saved
    assert "st.draft = st.base" not in saved[saved.index("catch (e)"):]


def test_global_memory_view_replaces_settings_content_instead_of_stacking():
    """AC-9：进入全局记忆时内容区整体替换，记忆视图不与设置面板纵向叠加。"""
    html = _read("index.html")
    content_at = html.index('id="settingsContent"')
    actions_at = html.index('class="settings-actions"')
    view_at = html.index('id="globalMemoryView"')
    assert content_at < view_at < actions_at, "记忆视图应位于设置内容区内部、底部操作栏之前"

    settings = _read("settings.js")
    opened = _func(settings, "openGlobalMemoryView")
    assert "classList.add('memory-subview-open')" in opened
    switched = _func(settings, "switchSettingsTab")
    assert "classList.remove('memory-subview-open')" in switched
    assert switched.index("memoryView.hidden = true") < switched.index(
        "classList.remove('memory-subview-open')")

    css = _read("app.css")
    assert ".settings-view.memory-subview-open .settings-pane { display: none; }" in css
    assert ".settings-view.memory-subview-open .settings-actions { display: none; }" in css


def test_global_memory_editor_shows_markdown_toolbar():
    """全局记忆编辑态显示与文档编辑器一致的 Markdown 工具条。"""
    html = _read("index.html")
    assert '<div class="md-toolbar" id="globalMemoryToolbar" hidden></div>' in html
    view_at = html.index('id="globalMemoryView"')
    toolbar_at = html.index('id="globalMemoryToolbar"')
    content_at = html.index('id="globalMemoryContent"')
    assert view_at < toolbar_at < content_at

    settings = _read("settings.js")
    assert "_MD_TOOLBAR_HTML" in settings
    assert "function _syncGlobalMemoryToolbar(toolbar, editing)" in settings
    assert "_syncGlobalMemoryToolbar(toolbar, st.editing && !st.saving)" in settings
    assert "function _gmApplyCmd(cmd)" in settings
    for cmd in ("bold", "italic", "strike", "table", "hr", "ul", "ol", "task"):
        assert f"'{cmd}'" in settings
    assert "/^h[1-6]$/.test(cmd)" in settings
    assert 'data-cmd="image"' in settings  # 工具条中去掉依赖资产上下文的插图按钮
    assert "getElementById('globalMemoryToolbar').addEventListener('click'" in settings

    css = _read("app.css")
    assert ".md-toolbar[hidden] { display: none; }" in css


def test_memory_mtime_is_passed_through_without_number_conversion():
    """会话/全局记忆保存都必须原样回传字符串 mtime，转成数字会因超出 2^53 丢精度并恒 409。"""
    docs = _read("doc-editor.js")
    settings = _read("settings.js")
    assert "mtime_ns: doc.mtimeNs" in docs
    assert "mtime_ns: st.mtimeNs" in settings
    assert "mtimeNs = data.mtime_ns" in docs
    assert "mtimeNs: data.mtime_ns" in docs
    assert "mtimeNs: data.mtime_ns" in settings
    for src in (docs, settings):
        assert "Number(data.mtime_ns" not in src
        assert "parseInt(data.mtime_ns" not in src


def _session_menu() -> str:
    return _region(_read("index.html"), 'id="sessCtxMenu"', 'id="sbCtxMenu"')


def test_session_memory_menu_order_actions_and_availability():
    """AC-11、AC-14：记忆两项位于「导出会话」上方并以分隔线分组，既有顺序不变。"""
    menu = _session_menu()
    actions = re.findall(r'<button\b[^>]*\bdata-action="([^"]+)"', menu)
    assert actions == [
        "open-temp-dir", "edit-memory", "clear-memory", "export",
        "rename", "copy-name", "log", "delete",
    ]
    assert menu.index('id="sessCtxOpenTempSep"') < menu.index('data-action="edit-memory"')
    assert menu.index('data-action="edit-memory"') < menu.index('data-action="clear-memory"')
    assert menu.index('data-action="clear-memory"') < menu.index('id="sessCtxMemorySep"')
    assert menu.index('id="sessCtxMemorySep"') < menu.index('data-action="export"')
    assert menu.index('data-action="export"') < menu.index('data-action="rename"')
    assert menu.index('data-action="rename"') < menu.index('data-action="copy-name"')
    assert menu.index('data-action="copy-name"') < menu.index('data-action="log"')
    assert menu.index('data-action="log"') < menu.index('data-action="delete"')
    for action in ("edit-memory", "clear-memory"):
        tag = re.search(rf'<button\b[^>]*\bdata-action="{action}"[^>]*>', menu)
        assert tag and "disabled" not in tag.group(0)

    sessions = _read("sessions.js")
    assert re.search(r"action\s*===\s*'edit-memory'[^\n]*await editSessionMemory\(sid\)", sessions)
    assert re.search(r"action\s*===\s*'clear-memory'[^\n]*await clearSessionMemory\(sid\)", sessions)


def test_edit_noncurrent_session_switches_before_opening_memory():
    """AC-12：非当前会话先完成 openSession，再在聊天窗口打开对应记忆。"""
    body = _func(_read("sessions.js"), "editSessionMemory")
    switch = re.search(r"if\s*\(sid\s*!==\s*currentSessionId\)\s*await openSession\(sid\)", body)
    assert switch
    assert switch.start() < body.index("openSessionMemoryView(sid)")
    assert re.search(r"if\s*\(currentSessionId\s*!==\s*sid\)\s*return", body)


def test_clear_session_memory_confirms_and_only_calls_session_clear():
    """AC-13、AC-14：清空先确认，取消不动文件，确认后只调用该会话的清空接口。"""
    body = _func(_read("sessions.js"), "clearSessionMemory")
    assert "将清空该会话的全部会话记忆，且不可恢复。是否继续？" in body
    assert "okText: '是'" in body and "cancelText: '否'" in body
    assert body.index("appConfirm(") < body.index("fetch(")
    assert "if (!go) return" in body
    assert re.search(
        r"fetch\(`/api/memory/sessions/\$\{encodeURIComponent\(sid\)\}/clear`", body)
    assert re.search(r"method\s*:\s*'POST'", body)
    assert "onSessionMemoryCleared(sid, data.mtime_ns)" in body
    assert "/api/memory/global" not in body
    assert "/api/ask" not in body


def test_session_memory_uses_fixed_get_put_and_bypasses_asset_editor_api():
    """AC-12、AC-35：记忆只按 sid 走专用 GET/PUT，不进入资产保存/脏状态接口。"""
    source = _read("doc-editor.js")
    api_path = _func(source, "_memoryApiPath")
    assert re.search(
        r"return\s*`/api/memory/sessions/\$\{encodeURIComponent\(sid\)\}`", api_path)
    assert "path" not in re.search(r"function\s+_memoryApiPath\s*\(([^)]*)\)", api_path).group(1)

    opened = _func(source, "openSessionMemoryView")
    assert re.search(r"fetch\(_memoryApiPath\(sid\)\)(?!\s*,)", opened), "浏览应使用固定 GET"
    assert "source: 'memory'" in opened
    assert "ctx: 'main'" in opened
    assert "ctx: 'editor'" not in opened
    assert "window.open" not in opened
    assert "mtimeNs: data.mtime_ns" in opened

    committed = _func(source, "_commitMemoryDocEdit")
    assert re.search(r"fetch\(_memoryApiPath\(doc\.sid\)\s*,\s*\{", committed)
    assert re.search(r"method\s*:\s*'PUT'", committed)
    assert "/api/editor/" not in committed
    dispatch = _func(source, "_commitDocEdit")
    assert dispatch.index("_commitMemoryDocEdit(") < dispatch.index("'/api/editor/save'")
    assert "if (!_docEdit || !_docEdit.editing || _isMemoryDoc(_docEdit)) return" in _func(
        source, "_scheduleDirtyReport")
    assert "if (!_isMemoryDoc(_docEdit))" in _func(source, "_enterDocEdit")


def test_session_memory_save_is_nonblocking_restorable_and_mtime_safe():
    """AC-35：仅当前记忆视图进入保存态，离开不取消，409 不覆盖磁盘基线。"""
    source = _read("doc-editor.js")
    sync = _func(source, "_syncMemorySavingUi")
    committed = _func(source, "_commitMemoryDocEdit")
    assert "editBtn.disabled = saving" in sync
    assert "保存中…" in sync
    assert "ta.readOnly = saving" in sync
    assert "_memorySaving.has(doc.sid)" in committed
    assert "正在保存，请勿重复提交" in committed
    assert re.search(
        r"JSON\.stringify\(\{\s*content\s*:\s*text\s*,"
        r"\s*mtime_ns\s*:\s*doc\.mtimeNs\s*\}\)", committed)
    conflict = re.search(r"if\s*\(!resp\.ok\s*\|\|\s*!data\.ok\)\s*throw", committed)
    assert conflict, "后端 409 等冲突响应必须进入失败路径"
    assert conflict.start() < committed.index("target.baseMd = finalText")
    assert "target.mtimeNs = data.mtime_ns" in committed
    assert "ta.value = finalText" in committed
    assert "_memorySaving.delete(doc.sid)" in committed
    assert "_syncMemorySavingUi(doc, false)" in committed

    opened = _func(source, "openSessionMemoryView")
    assert "const saving = _memorySaving.has(sid)" in opened
    closed = _func(source, "_closeAssetPanel")
    memory_branch = re.search(r"if\s*\(isMemory\)\s*\{(.*?)\n  \}", closed, re.S)
    assert memory_branch
    branch = memory_branch.group(1)
    assert "_resetMainDocView(true)" in branch
    assert "return" in branch
    assert ".abort(" not in branch and "AbortController" not in branch
    assert "_memorySaving.delete" not in branch
    assert "/api/editor/close" not in branch


def test_memory_recall_block_is_collapsed_counted_grouped_and_text_only():
    """AC-37：默认折叠、显示双来源总数，条目按原文插入而不做 Markdown/HTML 渲染。"""
    case = _stream_case("memory_recall")
    assert "document.createElement('details')" in case
    assert "msg-memory-recall tool-call-details" in case
    assert "block.open = false" in case
    assert "ev.session" in case and "ev.global" in case
    assert "〔会话记忆〕" in case and "〔全局记忆〕" in case
    assert re.search(r"summary\.textContent\s*=\s*`记忆召回 · \$\{total\} 条`", case)
    assert "if (!items.length) continue" in case
    assert "heading.textContent = label" in case
    assert "li.textContent = String(item)" in case
    assert "if (!total) break" in case
    assert ".innerHTML" not in case
    assert "renderMarkdown" not in case
    assert ".memory-recall-body { user-select: text; }" in _read("app.css")


def test_memory_recall_is_deduplicated_and_positioned_after_work_guide():
    """AC-37：同一轮只建一个块，位置在工作指南后、思考/工具/回答前。"""
    case = _stream_case("memory_recall")
    assert "rec.bubble.querySelector('.msg-memory-recall')" in case
    assert "rec.bubble.insertBefore(block, guide.nextSibling)" in case
    assert "rec.bubble.insertBefore(block, rec.bubble.firstChild)" in case

    stream = _func(_read("app-core.js"), "applyStreamEvent")
    memory_at = stream.index("case 'memory_recall':")
    assert stream.index("case 'work_guide':") < memory_at
    for later in ("reasoning_token", "tool_call", "finalize_answer"):
        assert memory_at < stream.index(f"case '{later}':")


def test_memory_recall_replays_but_never_enters_tool_trace_summary():
    """AC-36：历史消息与进行中轮次都重放该事件，工具轨迹摘要只处理工具事件。"""
    sessions = _read("sessions.js")
    replay = _func(sessions, "replayMsg")
    assert "rec.replaying = true" in replay
    assert "applyStreamEvent(rec, ev)" in replay
    assert "ev.type === 'done'" in replay

    opened = _func(sessions, "openSession")
    assert re.search(r"m\.events\s*&&\s*m\.events\.length", opened)
    assert re.search(r"replayMsg\(m\.mid\s*,\s*m\.events\s*,\s*m\.ts\)", opened)
    assert re.search(
        r"for\s*\(const ev of rec\.events\.slice\(\)\)\s*applyStreamEvent\(rec,\s*ev\)",
        opened)

    trace = _func(_read("app-core.js"), "toolTraceSummary")
    assert "memory_recall" not in trace
    assert set(re.findall(r"ev\.type\s*===\s*'([^']+)'", trace)) == {
        "tool_call", "tool_result"}


def test_global_memory_clear_button_and_confirm():
    """「清空全局记忆」按钮位于「编辑全局记忆」右侧，点击先弹危险确认框。"""
    html = _read("index.html")
    edit_at = html.index('id="btnEditGlobalMemory"')
    clear_at = html.index('id="btnClearGlobalMemory"')
    assert edit_at < clear_at

    settings = _read("settings.js")
    assert "async function clearGlobalMemory()" in settings
    assert "将清空全部全局记忆，且不可恢复。是否继续？" in settings
    assert "okText: '是', cancelText: '否', danger: true" in settings
    assert "if (!go) return;" in settings
    assert "/api/memory/global/clear" in settings
    assert ("getElementById('btnClearGlobalMemory').addEventListener('click', clearGlobalMemory)"
            in settings)
    # 子视图打开时同步清空内容与版本号，并回到浏览态
    assert "_globalMemoryState.mtimeNs = data.mtime_ns" in settings
    assert "_globalMemoryState.editing = false;" in settings


def test_memory_switches_have_spacing_between_rows():
    """「自动生成记忆」与上方「启用记忆」说明文字之间保持 16px 间距，不再贴在一起。"""
    css = _read("app.css")
    assert ".switch-row { display: flex;" in css
    assert ".switch-row + .switch-row { margin-top: 16px; }" in css


def test_global_memory_buttons_use_outline_styles():
    """编辑=蓝框蓝字、清空=红框红字，与「清空知识库」同一 outline 风格。"""
    html = _read("index.html")
    assert 'class="btn-outline-primary" id="btnEditGlobalMemory"' in html
    assert 'class="btn-danger" id="btnClearGlobalMemory"' in html
    assert 'class="btn-danger" id="btnCleanKb"' in html

    css = _read("app.css")
    shared = ".btn-danger, .btn-outline-primary { flex: none; padding: 9px 20px;"
    assert shared in css  # 尺寸与「清空知识库」一致
    assert ".btn-outline-primary { color: #667eea; border: 1px solid #a5b4fc !important; }" in css
    assert ".btn-danger { color: #dc2626; border: 1px solid #fca5a5 !important; }" in css
    assert ".btn-outline-primary:hover { background: #eef2ff;" in css


def test_global_memory_buttons_have_top_spacing():
    """「全局记忆管理」为独立分组，与上方「自动生成记忆」开关行隔开。"""
    html = _read("index.html")
    assert '<div class="form-row memory-item memory-actions">' in html
    row_at = html.index('<div class="form-row memory-item memory-actions">')
    block = html[row_at:html.index('</div>\n        </div>', row_at)]
    assert '<label class="memory-item-title">全局记忆管理</label>' in block
    assert "全局记忆跨会话生效，可直接编辑或清空。" in block
    assert "不受上方两个开关影响" not in block
    assert 'id="btnEditGlobalMemory"' in block
    assert 'id="btnClearGlobalMemory"' in block
    # 按钮不得再挂在「自动生成记忆」开关行内
    auto_at = html.index('id="cfgMemoryAutoEnabled"')
    assert auto_at < row_at

    css = _read("app.css")
    assert ".settings-card .memory-item { margin-top: 20px; margin-bottom: 0; }" in css
    assert ".memory-buttons { display: flex; gap: 10px; }" in css


def test_memory_timing_setting_options_and_labels():
    """「记忆生成时间」两个下拉的候选值与默认值，标签使用「记忆累积延迟时间」。"""
    html = _read("index.html")
    assert '<label class="memory-item-title">记忆生成时间</label>' in html
    assert '<label for="cfgMemoryIdleDelay">记忆累积延迟时间</label>' in html
    assert '<label for="cfgMemoryMinInterval">最小间隔</label>' in html

    idle = html[html.index('id="cfgMemoryIdleDelay"'):html.index('id="cfgMemoryMinInterval"')]
    for value, label in (("20", "20 秒"), ("30", "30 秒（默认）"),
                         ("40", "40 秒"), ("50", "50 秒"), ("60", "60 秒")):
        assert f'<option value="{value}"' in idle and label in idle
    assert '<option value="30" selected>' in idle

    gap = html[html.index('id="cfgMemoryMinInterval"'):]
    gap = gap[:gap.index("</select>")]
    for value, label in (("60", "1 分钟"), ("120", "2 分钟（默认）"),
                         ("180", "3 分钟"), ("240", "4 分钟"), ("300", "5 分钟")):
        assert f'<option value="{value}"' in gap and label in gap
    assert '<option value="120" selected>' in gap

    settings = _read("settings.js")
    assert "memory_idle_delay: Number(document.getElementById('cfgMemoryIdleDelay').value)" in settings
    assert ("memory_min_interval: Number(document.getElementById('cfgMemoryMinInterval').value)"
            in settings)


def test_memory_card_items_share_one_spacing_rhythm():
    """记忆卡片内各项目统一 20px 间隔、标题下 6px、控件前 10px；时间下拉各占一行。"""
    html = _read("index.html")
    card = html[html.index("<h2>记忆</h2>"):html.index('id="globalMemoryView"')]
    # 四个项目都带 memory-item（两个开关 + 记忆生成时间 + 全局记忆管理）
    assert card.count('class="form-row switch-row memory-item"') == 2
    assert card.count('<div class="form-row memory-item">') == 1
    assert card.count('<div class="form-row memory-item memory-actions">') == 1
    # 三个块标题统一样式
    assert card.count('class="memory-item-title"') == 2
    # 两个时间下拉各占一行：不再使用并排的 form-row-selects
    assert "form-row-selects" not in card
    assert card.count('<div class="form-row memory-field">') == 2
    idle_at = card.index('class="form-row memory-field"')
    gap_at = card.index('class="form-row memory-field"', idle_at + 1)
    assert card.index('id="cfgMemoryIdleDelay"') < gap_at
    assert gap_at < card.index('id="cfgMemoryMinInterval"')

    css = _read("app.css")
    assert ".memory-item .form-hint { margin-top: 0; margin-bottom: 10px; }" in css
    assert ".memory-item-title { display: block; margin-bottom: 6px; }" in css
    assert ".memory-field { margin-bottom: 12px; }" in css
    # 记忆卡片内的项目间距不被通用开关行规则覆盖
    assert css.index(".settings-card .memory-item") > css.index(".switch-row + .switch-row")


def test_disabled_switch_renders_gray():
    """总开关关闭时「自动生成记忆」被禁用，开关本身要呈灰色而不是保持蓝色。"""
    css = _read("app.css")
    assert ".switch input:disabled + .slider { background: #e2e8f0; cursor: not-allowed; }" in css
    assert ".switch input:disabled:checked + .slider { background: #cbd5e1; }" in css
    # 勾选态的蓝色规则必须排在禁用规则之前，否则禁用样式会被覆盖
    assert css.index(".switch input:checked + .slider {") < css.index(
        ".switch input:disabled + .slider {")
    # 文字同样淡化
    assert ".switch-row.is-disabled .switch-text { opacity: .55; }" in css

    settings = _read("settings.js")
    body = settings[settings.index("function _syncMemorySwitchState"):]
    body = body[:body.index("addEventListener")]
    assert "auto.disabled = !enabled.checked;" in body
    assert "is-disabled" in body
