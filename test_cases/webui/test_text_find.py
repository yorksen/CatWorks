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
"""窗口内文本查找静态契约测试（specs/done/窗口内文本查找.md）。

覆盖 AC-1 ~ AC-17 中可在静态源码层面断言的部分；真实交互（键盘、滚动、
折叠展开动画、IME）以桌面端人工验收补充。
"""

import re

from sources.core.paths import STATIC_DIR


def _js(name: str) -> str:
    return (STATIC_DIR / name).read_text(encoding="utf-8")


def _html() -> str:
    return (STATIC_DIR / "index.html").read_text(encoding="utf-8")


def _css() -> str:
    return (STATIC_DIR / "app.css").read_text(encoding="utf-8")


def _find_js() -> str:
    return _js("find-bar.js")


def _find_block(name: str) -> str:
    """取出 find-bar.js 中某个函数/赋值块（到下一个顶层注释或函数结束附近）。"""
    js = _find_js()
    start = js.find(name)
    assert start >= 0, f"find-bar.js 缺少 {name}"
    return js[start:start + 2600]


# AC-1
def test_shortcut_platform_and_scope():
    js = _find_js()
    # 平台判定：macOS ⌘F（含 Ctrl+F 兼容别名），Windows 只认 Ctrl，Win 键不触发
    assert "IS_MAC ? (e.metaKey || e.ctrlKey) : e.ctrlKey" in js
    assert "key !== 'f'" in js
    assert "e.preventDefault();" in js and "e.stopPropagation();" in js
    # 非目标视图不响应：设置页、日志页、图片查看器、确认弹窗；关于页支持查找
    blocked = js[js.index("function _blockedView()"):
                 js.index("document.addEventListener('keydown'")]
    assert "settingsView" in blocked and "logView" in blocked
    assert "aboutView" not in blocked
    assert "imgViewer" in js and "confirmModal" in js and "mediaViewer" in js
    # 已打开时只聚焦并全选，不重建会话
    assert "const fresh = !_session;" in js
    assert "input.select()" in js


# AC-1 / AC-18：关于页作为独立查找窗口
def test_about_view_supports_find():
    js = _find_js()
    # 窗口判定与内容根容器：搜索正文 .about-body，头部 banner 不参与
    assert "if (win === 'about') return document.getElementById('aboutView');" in js
    assert "view.querySelector('.about-body')" in js
    assert "if (node.closest('#aboutView')) return 'about';" in js
    assert "if (_winVisible('about')) return 'about';" in js
    # 查找框停靠在关于页 banner 下方，与文档窗口一致
    assert "target.winEl.querySelector('.settings-header')" in js
    # 关于页被隐藏时自动结束查找
    assert "'aboutView'" in js[js.index("['qaView', 'docView'"):
                               js.index("window.addEventListener('resize'")]


# AC-2
def test_find_bar_dom_order_and_titles():
    html = _html()
    m = re.search(r'<div id="findBar".*?</div>', html, re.DOTALL)
    assert m, "index.html 缺少查找框标记"
    block = m.group(0)
    ids = ["findInput", "findCase", "findRegex", "findPrev", "findNext", "findClose"]
    positions = [block.index(f'id="{i}"') for i in ids]
    assert positions == sorted(positions), "查找框控件顺序不符合 输入框→Aa→.*→上一个→下一个→关闭"
    # 不做全词匹配按钮
    assert "全词" not in block and "findWord" not in block and "findWhole" not in block
    assert "区分大小写 (Alt+C)" in block
    assert "使用正则表达式 (Alt+R)" in block
    assert "上一个匹配项 (Shift+Enter)" in block
    assert "下一个匹配项 (Enter)" in block
    assert "关闭 (Esc)" in block


# AC-3
def test_toggle_buttons_independent_and_repress():
    js = _find_js()
    assert "btnCase.setAttribute('aria-pressed'" in js
    assert "btnRegex.setAttribute('aria-pressed'" in js
    assert "btnCase.classList.toggle('active'" in js
    assert "btnRegex.classList.toggle('active'" in js
    # 两个开关互相独立，切换后立即重查
    toggle_case = _find_block("function _toggleCase")
    toggle_regex = _find_block("function _toggleRegex")
    assert "caseSensitive = !_session.caseSensitive" in toggle_case
    assert "_runQuery(true)" in toggle_case
    assert "regex = !_session.regex" in toggle_regex
    assert "_runQuery(true)" in toggle_regex


# AC-4
def test_match_options_matrix():
    js = _find_js()
    assert "function _escapeRegExp" in js
    assert r"[.*+?^${}()|[\]\\]" in js  # 字面量特殊字符全部转义
    assert "new RegExp(_escapeRegExp(query)" in js
    assert "'g' + (caseSensitive ? '' : 'i')" in js
    # 字面量与正则、大小写组合由同一函数产出候选匹配
    assert "function _buildMatches(units, query, caseSensitive, useRegex)" in js


# AC-5
def test_invalid_regex_zero_length_and_empty():
    js = _find_js()
    # 非法正则不抛异常，进入错误态并禁用导航
    assert "try {" in js and "new RegExp(query" in js
    assert "return { matches: [], error: true };" in js
    assert "bar.classList.toggle('find-invalid'" in js
    assert "正则表达式无效" in js
    # 零长度匹配忽略
    assert "if (m[0].length === 0) { re.lastIndex++; continue; }" in js
    # 空查询清除高亮并禁用导航
    empty = _find_block("if (!s.query)")
    assert "s.index = -1" in empty


# AC-6
def test_units_and_exclusions():
    js = _find_js()
    for tag in ["'P'", "'LI'", "'TD'", "'PRE'", "'DETAILS'", "'SUMMARY'"]:
        assert tag in js
    # 段落 / <br> 边界
    assert "if (child.tagName === 'BR') { flush(); continue; }" in js
    # 排除查找框、头部、工具条、行号、script/style、Mermaid SVG
    for token in ["'SCRIPT'", "'STYLE'", "'NOSCRIPT'", "'SVG'",
                  "doc-header", "md-toolbar", "doc-gutter", "msg-actions"]:
        assert token in js
    # 不读取图片 alt
    assert "getAttribute('alt')" not in js and re.search(r"\.alt\b", js) is None
    # 折叠内容：details 即使未展开也遍历
    assert "walk(child, inClosedDetails || !child.open)" in js
    # 自定义展开块：带展开入口的隐藏容器参与匹配
    assert "graph-toggle" in js
    assert "aria-expanded" in js


# AC-7
def test_highlight_marks_and_current_unique():
    js = _find_js()
    assert "document.createElement('mark')" in js
    assert "mark.className = 'find-hit'" in js
    assert "mark.dataset.findIdx" in js
    # 当前项唯一：先移除旧的 current，再加新的
    current = _find_block("function _setCurrent")
    assert "querySelectorAll('mark.find-hit-current')" in current
    assert "classList.remove('find-hit-current')" in current
    assert "classList.add('find-hit-current')" in current
    css = _css()
    assert "mark.find-hit" in css and "color: inherit" in css
    assert "mark.find-hit-current" in css


# AC-8
def test_editor_backdrop_highlight_is_non_invasive():
    js = _find_js()
    # 编辑窗口内容根为高亮层，绝不写入 textarea
    assert "const hl = document.getElementById('docEditorHl');" in js
    assert "docEditor'.value" not in js
    assert "setSelectionRange" not in js
    # textarea 滚动由查找模块设置 scrollTop（不改内容/选区/撤销栈）
    assert "ta.scrollTop = Math.max(0, Math.min(target, max));" in js
    # 高亮层重绘后自动重新应用
    assert "window.findBarOnEditorRedrawn" in js
    de = _js("doc-editor.js")
    assert "window.findBarOnEditorRedrawn(_docEdit.ctx)" in de


# AC-9
def test_nav_wrap_and_scroll_target():
    js = _find_js()
    go = _find_block("function _go(delta)")
    assert "(base + delta % len + len) % len" in go
    assert "_revealAndScroll(s.index)" in go
    # 居中滚动；高于可视区域时对齐起始位置
    scroll = _find_block("function _scrollToMark")
    assert "(cr.height - mr.height) / 2" in scroll
    assert "mr.top - cr.top" in scroll


# AC-10
def test_close_restores_dom():
    js = _find_js()
    rm = _find_block("function _removeMarksFrom")
    assert "querySelectorAll('mark.find-hit')" in rm
    assert "insertBefore(mark.firstChild, mark)" in rm
    assert "p.normalize()" in rm
    close = _find_block("function _close()")
    assert "bar.hidden = true" in close
    assert "input.value = ''" in close
    assert "_setOptionUI(false, false)" in close


# AC-11
def test_session_lifecycle_and_mode_switch_closes():
    js = _find_js()
    # 换窗口时清理旧窗口
    active = _find_block("function _setActiveWindow")
    assert "if (_session && _session.win !== win) _close();" in active
    assert "window.findBarCloseOnModeSwitch" in js
    de = _js("doc-editor.js")
    # 浏览/编辑/预览切换
    assert de.count("window.findBarCloseOnModeSwitch()") >= 3
    # 打开另一文件、关闭面板
    assert "if (typeof window.findBarClose === 'function') window.findBarClose();" in de
    ss = _js("sessions.js")
    assert ss.count("window.findBarClose()") >= 3
    # 焦点离开查找框不关闭：没有 blur 关闭逻辑
    assert "input.addEventListener('blur'" not in js


# AC-12
def test_chat_stream_reapply():
    js = _find_js()
    rec = _find_block("function _scheduleRecompute")
    assert "}, 200);" in rec
    assert "_runQuery(false)" in rec
    # 索引钳制、不主动滚动
    run = _find_block("else if (!s.matches.length)")
    assert "s.index = s.matches.length - 1" in run
    ac = _js("app-core.js")
    assert "window.findBarOnChatChanged()" in ac
    # 追加用户消息与流式事件都会触发
    assert ac.count("window.findBarOnChatChanged()") >= 2


# AC-13
def test_active_window_tracking():
    js = _find_js()
    assert "document.addEventListener('pointerdown', _trackActivity, true);" in js
    assert "document.addEventListener('focusin', _trackActivity, true);" in js
    node = _find_block("function _winOfNode")
    assert node.index("editorView") < node.index("docView") < node.index("qaView")
    eff = _find_block("function _effectiveWin")
    assert eff.index("'editor'") < eff.index("'main'") < eff.index("'chat'")
    assert "let _activeWin = 'chat';" in js
    de = _js("doc-editor.js")
    assert de.count("window.findBarSetActiveWindow(") >= 5


# AC-14
def test_layout_dock_narrow_and_zoom():
    js = _find_js()
    dock = _find_block("function _dock")
    assert "getBoundingClientRect()" in dock
    assert "document.body.style.zoom" in dock
    assert "bar.style.maxWidth" in dock
    assert "querySelector('.doc-header')" in dock
    css = _css()
    assert ".find-bar {" in css and "position: fixed;" in css
    assert "z-index: 900" in css
    assert "flex: 1 1 160px" in css and "min-width: 0" in css


# AC-15
def test_ime_composition_and_debounce():
    js = _find_js()
    assert "compositionstart" in js and "compositionend" in js
    assert "_session.composing" in js
    assert "}, 150);" in js
    # 组合输入期间不触发查询
    assert "if (!_session || _session.composing) return;" in js


# AC-16
def test_interaction_mode_panels_isolated():
    js = _find_js()
    resolve = _find_block("function _resolveTarget")
    assert "win === 'editor' ? 'editorView' : 'docView'" in resolve
    assert "win === 'editor' ? 'editorContent' : 'docContent'" in resolve
    # 单实例会话，切换窗口只保留一个查找框与一份高亮
    assert "let _session = null;" in js
    assert "input.value = prefill;" in js


# AC-17
def test_collapsed_content_auto_expand():
    js = _find_js()
    # 折叠内容未展开也参与匹配（见 units 测试），当前匹配时由外到内展开
    anc = _find_block("function _collapsedAncestors")
    assert "return out.reverse();" in anc
    assert "el.tagName === 'DETAILS' && !el.open" in anc
    reveal = _find_block("function _revealAndScroll")
    assert "anc.open = true" in reveal
    assert "fn();" in reveal
    # 展开后重新定位并滚动；异步渲染等待（≤500ms）
    assert "requestAnimationFrame(() => _scrollToMark(_marksFor(idx)[0]))" in reveal
    assert "}, 300);" in reveal
    # 关闭时不收起已展开内容：关闭仅移除标记与状态
    close = _find_block("function _close()")
    assert ".open = false" not in close
