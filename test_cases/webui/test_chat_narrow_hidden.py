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
"""协作模式聊天区最小宽度与过窄隐藏（static/app-core.js / app.css）测试。

覆盖 specs/可视化编辑模式特性说明.md 的验收标准：
- 聊天区最小宽度 EDITOR_MAIN_MIN 为 28px，
  编辑面板宽度上限 = 窗口 − 资产栏 − EDITOR_MAIN_MIN
- 协作模式下聊天区宽度 ≤ 最小宽度时 #qaView 打标 chat-narrow-hidden，
  CSS 整棵隐藏聊天界面元素；宽度恢复或面板关闭后取消打标
"""

from sources.core.paths import STATIC_DIR


def _js() -> str:
    return (STATIC_DIR / "app-core.js").read_text(encoding="utf-8")


def _css() -> str:
    return (STATIC_DIR / "app.css").read_text(encoding="utf-8")


def test_editor_main_min_value():
    """EDITOR_MAIN_MIN 定义为 28，编辑面板宽度上限据此推导。"""
    js = _js()
    assert "EDITOR_MAIN_MIN = 28" in js
    assert "window.innerWidth - assetsW - EDITOR_MAIN_MIN" in js


def test_narrow_toggle_based_on_chat_width():
    """打标判定：聊天区宽 ≤ EDITOR_MAIN_MIN 即隐藏，普通/协作模式均生效。"""
    js = _js()
    assert "function updateChatNarrowHidden()" in js
    assert "qa.classList.toggle('chat-narrow-hidden', qa.getBoundingClientRect().width <= EDITOR_MAIN_MIN)" in js
    # 窗口缩放统一复评（普通模式下编辑器 resize 钩子在面板隐藏时不生效）
    assert "window.addEventListener('resize', updateChatNarrowHidden)" in js
    # 侧栏拖拽联动（普通模式聊天区挤压来源）
    assert "function onSidebarWidthChange(width)" in js
    assert js.count("updateChatNarrowHidden();") >= 4


def test_narrow_toggle_hooked_on_width_changes():
    """编辑面板拖拽/开合与资产边栏宽度变化均联动触发显隐判定。"""
    js = _js()
    # 编辑面板拖拽 applyWidth、开合 showEditorPanel/closeEditorPanel
    assert js.count("updateChatNarrowHidden();") >= 3
    # 资产边栏宽度变化联动
    assert "if (typeof updateChatNarrowHidden === 'function') updateChatNarrowHidden();" in js


def test_css_hides_chat_children_when_narrow():
    """CSS：chat-narrow-hidden 态整棵隐藏 #qaView 子元素。"""
    css = _css()
    assert ".qa-chat.chat-narrow-hidden > * { display: none; }" in css


def test_dblclick_narrow_and_restore():
    """双击把手：聊天区宽于最小宽度时收窄并记住编辑宽度；已最窄时恢复上次宽度。"""
    js = _js()
    assert "resizer.addEventListener('dblclick'" in js
    # 收窄分支：记录当前编辑宽度，目标 = 窗口 − 资产栏 − 最小聊天宽
    assert "_layoutData.editor_last_width = Math.round(cur);" in js
    assert "window.innerWidth - assetsW - EDITOR_MAIN_MIN" in js
    # 恢复分支：读 editor_last_width，非法时回退默认宽度
    assert "_layoutData && _layoutData.editor_last_width" in js
    assert "saved >= EDITOR_MIN_WIDTH) ? saved : EDITOR_DEFAULT_WIDTH" in js
    # 判定基于聊天区实际宽度
    assert "qa.getBoundingClientRect().width" in js


def test_dblclick_ignored_shortly_after_drag():
    """拖拽结束 400ms 内的 dblclick 被忽略，防止拖完误触发。"""
    js = _js()
    assert "Date.now() - dragMovedAt < 400" in js
    assert "if (dragMoved) dragMovedAt = Date.now();" in js


def test_hidden_chat_view_not_marked_narrow():
    """聊天区隐藏期间宽度为 0，不得据此打标；恢复显示时按真实宽度复评。

    回归：普通模式打开知识库文档 → 切协作模式（侧栏折叠触发复评，此时 #qaView
    隐藏、宽度为 0）→ 点返回，聊天区残留 chat-narrow-hidden 导致整窗白板。
    """
    js = _js()
    # 隐藏态一律清除打标并跳过判定（不能按 0 打标）
    assert "if (qa.hidden) { qa.classList.remove('chat-narrow-hidden'); return; }" in js
    # hidden 属性被移除（任一入口恢复显示）时复评真实宽度
    assert "attributeFilter: ['hidden']" in js
    assert "if (!qa.hidden) updateChatNarrowHidden();" in js


def test_narrow_state_pinned_on_assets_change_and_resize():
    """收窄态期间：资产栏宽度变化与窗口缩放的差量由编辑面板吸收，聊天区保持最小宽度。"""
    js = _js()
    # 统一入口：夹取 + 写变量 + 联动显隐
    assert "function applyEditorWidth(w)" in js
    # 资产栏变化时钉住：收窄态下重设编辑宽度 = 窗口 − 资产栏 − 最小聊天宽
    assert "qa.classList.contains('chat-narrow-hidden')" in js
    assert "applyEditorWidth(window.innerWidth - Math.max(0, width) - EDITOR_MAIN_MIN)" in js
    # 窗口缩放时同样钉住
    assert "const w = applyWidth(window.innerWidth - assetsW - EDITOR_MAIN_MIN);" in js
