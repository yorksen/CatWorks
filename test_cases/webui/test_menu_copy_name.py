"""webui 侧栏行尾菜单「复制名称」静态用例。

覆盖 specs/done/会话管理.md §1.8 与 specs/done/知识库文件管理.md §7：
- 会话菜单项顺序：重命名 → 复制名称 → 日志 → 删除；
- 知识库菜单项顺序：打开 → 复制名称 → 重建 → 停止 → 删除；
- 两个菜单均复用 assets-sidebar.js 的 `_copyText`，不重复实现剪贴板逻辑。
"""

from sources.core.paths import STATIC_DIR


def _html():
    return (STATIC_DIR / "index.html").read_text(encoding="utf-8")


def _js(name):
    return (STATIC_DIR / name).read_text(encoding="utf-8")


def test_session_menu_copy_name_after_rename():
    html = _html()
    menu = html[html.index('id="sessCtxMenu"'):html.index('id="sbCtxMenu"')]
    assert 'data-action="rename"' in menu
    assert 'data-action="copy-name"' in menu
    assert menu.index('data-action="rename"') < menu.index('data-action="copy-name"')
    assert menu.index('data-action="copy-name"') < menu.index('data-action="log"')
    assert '📋 复制名称' in menu


def test_kb_menu_copy_name_after_open():
    html = _html()
    menu = html[html.index('id="sbCtxMenu"'):html.index('id="textCtxMenu"')]
    assert 'data-action="open"' in menu
    assert 'data-action="copy-name"' in menu
    assert menu.index('data-action="open"') < menu.index('data-action="copy-name"')
    assert menu.index('data-action="copy-name"') < menu.index('data-action="rebuild"')
    assert '📋 复制名称' in menu


def test_session_menu_copies_current_name():
    js = _js("sessions.js")
    assert "else if (action === 'copy-name') {" in js
    assert "_copyText(sess.name || '新会话', '已复制');" in js


def test_kb_menu_copies_file_name():
    js = _js("app-history.js")
    assert "} else if (action === 'copy-name') {" in js
    assert "await _copyText(name, '已复制');" in js


def test_copy_name_reuses_shared_clipboard_helper():
    # 剪贴板实现只在 assets-sidebar.js 定义一次，会话与知识库菜单直接调用
    for f in ("sessions.js", "app-history.js"):
        assert "async function _copyText(" not in _js(f)
    assert "async function _copyText(text, okLabel) {" in _js("assets-sidebar.js")
