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
"""聊天滚动条位置与胶囊文字不可选中（static/app.css）测试。

覆盖：
- specs/done/界面布局与偏好持久化.md 第 2 节：滚动容器铺满问答区，滚动条贴右缘；
- specs/done/通用界面组件约定.md 第 2 节：确认弹窗操作按钮在左、「取消」始终在最右；
- specs/done/通用界面组件约定.md 第 4 节：可点击控件禁用文字选中，WKWebView 需前缀写法。
"""

import re

from sources.core.paths import STATIC_DIR


def _css() -> str:
    return (STATIC_DIR / "app.css").read_text(encoding="utf-8")


def test_confirm_dialog_cancel_is_rightmost():
    """确认弹窗（含回收站降级「直接删除」）操作按钮在左、取消在最右，避免误点。"""
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    assert html.index('id="confirmOk"') < html.index('id="confirmCancel"')


def _rule(css: str, selector: str) -> str:
    """取出某个选择器的第一条声明块内容。"""
    match = re.search(re.escape(selector) + r"\s*\{([^}]*)\}", css)
    assert match, f"未找到样式规则：{selector}"
    return match.group(1)


def test_chat_list_scrolls_at_pane_right_edge():
    """消息列表滚动容器铺满问答区：滚动条贴右缘，不再随内容列收窄到窗口中间。"""
    body = _rule(_css(), ".chat-list")
    assert "max-width" not in body
    assert "width: 100%" in body
    assert "overflow-y: auto" in body
    # 内容列仍按原 900px（含左右 28px 留白）限宽居中
    assert "max(28px, calc((100% - 844px) / 2))" in body


def test_web_toggle_text_not_selectable():
    """胶囊按钮文字不可选中：macOS WKWebView 只认 -webkit-user-select 前缀。"""
    body = _rule(_css(), ".web-toggle")
    assert "-webkit-user-select: none" in body
    assert "user-select: none" in body


def test_chat_input_card_not_selectable_except_textarea():
    """整个输入卡片（胶囊/按钮/附件卡片/提示层）禁止拖选，仅 textarea 内文字可选中。"""
    css = _css()
    card = _rule(css, ".chat-input-wrap")
    assert "-webkit-user-select: none" in card
    assert "user-select: none" in card
    textarea = _rule(css, ".chat-input-wrap textarea")
    assert "-webkit-user-select: text" in textarea
    assert "user-select: text" in textarea
