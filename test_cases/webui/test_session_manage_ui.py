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
    assert '<input type="text" id="sessSearchInput" placeholder="搜索会话名…"' in html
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
    # 编辑态按钮顺序：全选 → 删除 → 完成（编辑按钮位于删除之后）
    assert html.index('id="btnSessSelectAll"') < html.index('id="btnSessDelete"')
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
    assert "delBtn.classList.toggle('disabled', _sessSelected.size === 0);" in js
    assert "if (_sessSelected.size) deleteSelectedSessions();" in js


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


def test_render_signature_includes_filter_mode_and_selection():
    js = _js()
    sig = js[js.index("const sig = JSON.stringify({"):js.index("// 渲染输入未变")]
    assert "filter: _sessFilter" in sig
    assert "mode: _sessSelectMode ? 1 : 0" in sig
    assert "picked: [..._sessSelected].sort()" in sig


def test_css_scopes_session_toolbar_and_checkbox():
    css = _css()
    assert ".sess-status .sb-status-actions { display: inline-flex; }" in css
    assert ".sess-status .sess-edit-only { display: none; }" in css
    assert "#paneSessions.selecting .sess-status .sess-edit-only { display: inline-block; }" in css
    assert ".sess-item.selectable .sb-check { display: inline-flex; }" in css
    assert ".sess-item.selected .sb-check { background: #3b82f6; }" in css
    assert ".sess-item.selectable .sess-menu-btn { visibility: visible; }" in css
