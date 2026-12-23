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
"""会话面板搜索与批量管理静态用例。

覆盖 specs/done/会话管理.md §1.8 的验收条目：
- 新建按钮下方的搜索框与状态操作行布局；
- 按名称大小写不敏感筛选、清空与 Esc 恢复；
- 编辑/完成切换、圆形勾选框显隐、全选/反选语义；
- 删除按钮可用性、确认框、逐条删除与复用单条删除实现；
- 编辑态点击仅切换选中、不打开会话，行尾菜单隐藏；
- 批量删除当前会话时的相邻会话切换。
"""

from sources.core.paths import STATIC_DIR


def _html():
    return (STATIC_DIR / "index.html").read_text(encoding="utf-8")


def _js():
    return (STATIC_DIR / "sessions.js").read_text(encoding="utf-8")


def _css():
    return (STATIC_DIR / "app.css").read_text(encoding="utf-8")


def test_log_panel_renders_reasoning_block():
    """交互日志中的模型回答展示思考过程（默认折叠）。"""
    js = _js()
    assert "e.type === 'answer'" in js
    assert 'e.reasoning_content' in js
    assert '<details class="log-reasoning">' in js
    assert "log-reasoning" in _css()


def test_panel_layout_below_new_session_button():
    html = _html()
    assert 'placeholder="搜索会话名…（支持 * ?）"' in html
    assert 'id="sessSearchClear"' in html
    assert 'id="sessStatusText"' in html
    assert 'id="btnSessEdit"' in html
    assert 'id="btnSessSelectAll"' in html
    assert 'id="btnSessDelete"' in html
    # 顺序：新建按钮 → 搜索 → 状态行 → 列表
    order = [
        html.index('id="btnNewSession"'),
        html.index('id="sessSearchInput"'),
        html.index('id="sessStatusText"'),
        html.index('id="sessList"'),
    ]
    assert order == sorted(order)
    # 全选/删除默认隐藏，删除初始置灰
    assert 'id="btnSessSelectAll" class="sb-link-btn sess-edit-only"' in html
    assert 'id="btnSessDelete" class="sb-link-btn sb-link-del sess-edit-only disabled"' in html
    # 编辑态按钮顺序：全选 → 导入 → 删除 → 完成（编辑按钮位于删除之后）
    assert html.index('id="btnSessSelectAll"') < html.index('id="btnSessImport"')
    assert html.index('id="btnSessImport"') < html.index('id="btnSessDelete"')
    assert html.index('id="btnSessDelete"') < html.index('id="btnSessEdit"')


def test_search_filters_by_name_and_clears():
    js = _js()
    assert "_sessFilter = input.value.trim().toLowerCase();" in js
    assert "sessions.filter(s => matchWildcard(s.name || '', _sessFilter))" in js
    assert "if (_sessFilter) suffix += ` · 匹配 ${visible.length} 个`;" in js
    assert "没有匹配“${escapeHtml(_sessFilter)}”的会话" in js
    # 清空按钮与 Esc 均恢复全部
    assert "input.value = '';" in js
    assert "if (e.key === 'Escape' && input.value)" in js


def test_search_input_reset_on_startup():
    """启动即清空搜索框：WKWebView/浏览器会恢复上次表单值，残留关键词却不参与筛选。"""
    js = _js()
    marker = "搜索条件不跨刷新持久化"
    assert marker in js
    tail = js[js.index(marker):]
    assert "input.value = '';" in tail
    assert "box.classList.remove('has-text');" in tail
    assert "_sessFilter = '';" in tail
    # 重置发生在绑定输入事件之前，保证首帧渲染就是「空框 + 全量列表」
    assert js.index(marker) < js.index("input.addEventListener('input', apply)")


def test_edit_mode_toggles_and_shows_checkbox():
    js = _js()
    assert "editBtn.textContent = _sessSelectMode ? '完成' : '编辑';" in js
    assert "pane.classList.toggle('selecting', _sessSelectMode);" in js
    assert "if (!_sessSelectMode) _sessSelected.clear();" in js
    # 编辑态条目追加 selectable 并渲染圆形勾选框
    assert "if (_sessSelectMode) cls.push('selectable');" in js
    assert '<span class="sb-check">${_sessSelected.has(s.id) ? \'✓\' : \'\'}</span>' in js


def test_select_all_invert_semantics():
    js = _js()
    assert "allBtn.textContent = (visible.length > 0 && visible.every(s => _sessSelected.has(s.id)))" in js
    assert "? '反选' : '全选';" in js
    assert "const allPicked = visible.length > 0 && visible.every(s => _sessSelected.has(s.id));" in js
    assert "if (allPicked) _sessSelected.delete(s.id); else _sessSelected.add(s.id);" in js


def test_delete_only_enabled_with_selection():
    js = _js()
    # 「删除」在选中真实会话或勾选导入行（用于取消导入）时均可用
    assert "delBtn.classList.toggle('disabled', _sessSelected.size === 0 && _selectedImports.size === 0);" in js
    # 按钮点击：先取消勾选的导入任务，再删除勾选的真实会话
    assert "if (_selectedImports.size) {" in js
    assert "if (_sessSelected.size) await deleteSelectedSessions();" in js


def test_batch_delete_confirms_and_reuses_single_delete():
    js = _js()
    assert "`确定删除选中的 ${ids.length} 个会话？此操作不可恢复。`" in js
    # 只保留一处删除请求实现，单条与批量共用
    assert js.count("/delete`") == 1
    assert "const r = await fetch(`/api/sessions/${encodeURIComponent(sid)}/delete`" in js
    assert js.count("await _deleteSessionRequest(") >= 2
    # 串行逐条、单条失败不阻断
    assert "for (const sid of ids) {" in js
    assert "/* 单条失败不阻断其余会话删除 */" in js
    # 删除后清空选择并显示结果
    assert "_sessSelected.clear();" in js
    assert "已删除 ${deleted.size} 个会话" in js


def test_current_session_switch_after_bulk_delete():
    js = _js()
    assert "if (deleted.has(currentSessionId)) {" in js
    assert "await _switchAfterSessionDelete(deleted, oldList, curIdx, newSession);" in js
    assert "for (let i = curIdx + 1; i < oldList.length; i++)" in js
    assert "for (let i = curIdx - 1; i >= 0; i--)" in js
    assert "currentSessionId = null;" in js
    assert "if (targetId) await openSession(targetId);" in js


def test_edit_mode_click_only_toggles_selection():
    js = _js()
    assert "if (_sessSelectMode) {" in js
    assert "if (_sessSelected.has(sid)) _sessSelected.delete(sid); else _sessSelected.add(sid);" in js
    assert "renderSessions();\n        return;" in js
    # 编辑态仍渲染行尾菜单按钮（不因进入选择模式而消失）
    assert '<button class="sess-menu-btn" data-sid="${s.id}" title="更多操作">⋯</button>' in js


def test_session_menu_button_toggles_current_menu():
    """同一会话的「⋯」按钮再次点击关闭菜单；其他会话按钮仍切换打开目标。"""
    js = _js()
    start = js.index("list.querySelectorAll('.sess-menu-btn')")
    block = js[start:js.index("\n}", start)]
    assert "const sid = btn.dataset.sid;" in block
    guard = "if (_menuSid === sid && sessCtxMenu.classList.contains('show')) {"
    assert guard in block
    close_idx = block.index("hideSessionMenu();", block.index(guard))
    return_idx = block.index("return;", close_idx)
    show_idx = block.index("showSessionMenu(sid,", return_idx)
    assert close_idx < return_idx < show_idx


def test_render_signature_includes_filter_mode_and_selection():
    js = _js()
    sig = js[js.index("const sig = JSON.stringify({"):js.index("// 渲染输入未变")]
    assert "filter: _sessFilter" in sig
    assert "mode: _sessSelectMode ? 1 : 0" in sig
    assert "picked: [..._sessSelected].sort()" in sig


# ---- 双击选中会话快速滚动聊天窗口 ----


def test_dblclick_scroll_toggles_between_top_and_bottom():
    """双击在聊天窗口底部/顶部之间切换：不在底部 → 底部，已在底部 → 顶部。"""
    js = _js()
    fn = js[js.index("function _toggleChatScrollByDblclick()"):]
    fn = fn[:fn.index("\n}\n") + 3]
    # 底部判定与「在底部则回顶部」分支
    assert "list.scrollHeight - list.scrollTop - list.clientHeight < 80" in fn
    assert "userAtBottom = false;" in fn
    assert "list.scrollTop = 0;" in fn
    # 不在底部时滚到底部并恢复自动跟随，下一帧按真实高度校正
    assert "userAtBottom = true;" in fn
    assert "list.scrollTop = list.scrollHeight;" in fn
    assert "requestAnimationFrame(" in fn
    at_bottom = fn.index("list.scrollTop = 0;")
    to_bottom = fn.index("list.scrollTop = list.scrollHeight;")
    assert at_bottom < to_bottom


def test_dblclick_only_effective_on_selected_session():
    """仅当前选中会话的 dblclick 生效；非选中会话、导入行、菜单按钮与编辑态均不触发。"""
    js = _js()
    start = js.index("el.addEventListener('dblclick'")
    block = js[start:js.index("\n  });", start)]
    assert "if (el.dataset.importTask) return;" in block
    assert "if (e.target.classList.contains('sess-menu-btn')) return;" in block
    assert "if (_sessSelectMode) return;" in block
    assert "if (el.dataset.sid !== currentSessionId) return;" in block
    assert "_toggleChatScrollByDblclick();" in block


def test_selected_session_tooltip_explains_dblclick():
    """选中会话的 tooltip 追加「双击滚动聊天窗口」，非选中会话仅显示会话名。"""
    js = _js()
    assert "const isActive = s.id === currentSessionId;" in js
    assert "const tip = escapeHtml(isActive ? `${rawTitle}\\n双击滚动聊天窗口` : rawTitle);" in js
    assert 'class="sess-name${dirty ? \' unsaved\' : \'\'}" title="${tip}"' in js


def test_css_scopes_session_toolbar_and_checkbox():
    css = _css()
    assert ".sess-status .sb-status-actions { display: inline-flex; }" in css
    assert ".sess-status .sess-edit-only { display: none; }" in css
    assert "#paneSessions.selecting .sess-status .sess-edit-only { display: inline-block; }" in css
    assert ".sess-item.selectable .sb-check { display: inline-flex; }" in css
    assert ".sess-item.selected .sb-check { background: #3b82f6; }" in css
    assert ".sess-item.selectable .sess-menu-btn { visibility: visible; }" in css


# ---- 「打开临时目录」菜单项（原生应用限定） ----


def _sess_ctx_block():
    """截取会话弹出菜单 DOM 片段（sessCtxMenu 到 sbCtxMenu 之间）。"""
    html = _html()
    start = html.index('id="sessCtxMenu"')
    end = html.index('id="sbCtxMenu"', start)
    return html[start:end]


def test_session_menu_has_open_temp_dir_as_first_item():
    """「打开会话文件目录」位于会话菜单第一个菜单项，后接分割线，再是「重命名」。"""
    block = _sess_ctx_block()
    open_idx = block.index('data-action="open-temp-dir"')
    sep_idx = block.index('id="sessCtxOpenTempSep"')
    rename_idx = block.index('data-action="rename"')
    assert open_idx < sep_idx < rename_idx
    # 位于第一个菜单项：该项标签之前只有它自己的 <button 起始标签
    assert block.count("<button", 0, open_idx) == 1
    assert "打开会话文件目录" in block
    # 默认隐藏，由前端按运行环境决定是否显示
    assert 'id="sessCtxOpenTempDir" style="display:none"' in block


def test_session_menu_open_temp_dir_only_in_native_app():
    """仅在 pywebview 原生应用下显示，浏览器访问隐藏；点击调用后端接口。"""
    js = _js()
    assert "const nativeApp = !!window.pywebview;" in js
    assert "document.getElementById('sessCtxOpenTempDir')" in js
    assert "document.getElementById('sessCtxOpenTempSep')" in js
    assert "if (action === 'open-temp-dir') openSessionTempDir(sid);" in js
    assert "fetch('/api/system/open_session_dir'" in js
    assert "body: JSON.stringify({ sid })" in js


# ---- 会话滚动位置持久化（跨程序重启还原）----


def test_scroll_position_persistence_wiring():
    """滚动位置与「切会话还原」共用内存 Map，并持久化到服务端，启动先加载再打开会话。"""
    js = _js()
    # 持久化三层：加载 / 防抖保存 / 立即保存（供退出前 flush）
    for token in ("loadScrollPositions", "saveScrollPositions", "saveScrollPositionsNow",
                  "_attachScrollPersistence", "_serializableScrollPos"):
        assert token in js, f"缺少 {token}"
    # 走 /api/scroll 服务端端点（兼容 .app 打包后 WKWebView 无 localStorage）
    assert "fetch('/api/scroll'" in js
    # 保存时机：_saveSessionScroll 每次写 Map 后都触发持久化保存
    assert js.count("saveScrollPositions();") >= 3
    # 退出/切后台立即保存（pagehide + visibilitychange hidden）
    assert "window.addEventListener('pagehide'" in js
    assert "document.addEventListener('visibilitychange'" in js
    assert "document.visibilityState === 'hidden'" in js
    # 滚动停止后保存（覆盖只滚动不切页就关闭）
    assert "addEventListener('scroll'" in js
    # 启动时序：先加载持久化位置，再打开会话（loadScrollPositions 先于 loadSessions）
    init = js[js.index("(async function initSessions()"):]
    init = init[:init.index("})();")]
    assert init.index("loadScrollPositions()") < init.index("loadSessions()")
    # 删除会话时同步清理持久化记录
    assert "sessionScrollPos.delete(sid);" in js
    # _restoreSessionScroll 仍从内存 Map 读取（持久化已灌入），还原逻辑不变
    assert "function _restoreSessionScroll(list, sid)" in js
