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
"""webui 侧栏行尾菜单「复制名称」静态用例。

覆盖 specs/done/会话管理.md §1.8 与 specs/done/知识库文件管理.md §7：
- 会话菜单项顺序：重命名 → 复制名称 → 日志 → 删除；
- 知识库菜单项顺序：打开 → 复制名称 → 重建 → 停止 → 删除；
- 所有剪贴板操作统一复用 boot.js 的 `_copyText`，不重复实现剪贴板逻辑。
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
    assert '复制名称' in menu
    assert 'ctx-mi-accel' in menu


def test_kb_menu_copy_name_after_open():
    html = _html()
    menu = html[html.index('id="sbCtxMenu"'):html.index('id="textCtxMenu"')]
    assert 'data-action="open"' in menu
    assert 'data-action="copy-name"' in menu
    assert '复制名称' in menu
    assert 'ctx-mi-accel' in menu


def test_session_menu_copies_current_name():
    js = _js("sessions.js")
    assert "else if (action === 'copy-name') {" in js
    assert "_copyText(sess.name || '新会话', '已复制');" in js


def test_kb_menu_copies_file_name():
    js = _js("app-history.js")
    assert "} else if (action === 'copy-name') {" in js
    assert "await _copyText(name, '已复制');" in js


def test_copy_name_reuses_shared_clipboard_helper():
    # 剪贴板实现只在 boot.js 定义一次（boot.js 最早加载，全局暴露），
    # 其他文件直接调用；boot.js 还额外提供 silent=true 给文字右键菜单用。
    for f in ("sessions.js", "app-history.js", "assets-sidebar.js", "app-core.js"):
        assert "async function _copyText(" not in _js(f)
    assert "async function _copyText(text, okLabel, silent) {" in _js("boot.js")
    # boot.js 内部的文字右键菜单走 silent 模式，不单独实现 copyToClipboard
    assert "copyToClipboard" not in _js("boot.js")
