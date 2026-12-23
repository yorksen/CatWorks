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
"""输入区底行窄宽度自适应（static/app.css）测试。

覆盖 specs/done/界面布局与偏好持久化.md 第 9 节与验收标准：
- 底行单行排列、允许内部收缩
- 胶囊图标不缩、文案单行省略
- ＋按钮与发送按钮不参与收缩
- 输入列宽度 ≤ 360px 时胶囊退化为纯图标圆钮
"""

import re

from sources.core.paths import STATIC_DIR


def _css() -> str:
    return (STATIC_DIR / "app.css").read_text(encoding="utf-8")


def _rule(css: str, selector: str) -> str:
    """取出某个选择器的第一条声明块内容。"""
    match = re.search(re.escape(selector) + r"\s*\{([^}]*)\}", css)
    assert match, f"未找到样式规则：{selector}"
    return match.group(1)


def test_bottom_row_single_line_and_shrinkable():
    """底行不换行、允许收缩，避免把发送按钮挤出卡片。"""
    body = _rule(_css(), ".input-bottom-row")
    assert "flex-wrap: nowrap" in body
    assert "min-width: 0" in body


def test_toggle_label_ellipsis_and_icon_fixed():
    """胶囊可收缩：图标固定、文案单行省略。"""
    css = _css()
    toggle = _rule(css, ".web-toggle")
    assert "min-width: 0" in toggle
    assert "white-space: nowrap" in toggle
    assert "flex: 0 1 auto" in toggle

    icon = _rule(css, ".web-toggle .tool-icon")
    assert "flex: none" in icon

    label = _rule(css, ".web-toggle .tool-label")
    assert "text-overflow: ellipsis" in label
    assert "white-space: nowrap" in label


def test_deep_think_keeps_fixed_basis():
    """深度思考按钮保持 130px 基准宽度，切换档位不跳变。"""
    body = _rule(_css(), ".deep-think-btn")
    assert "flex: 0 1 130px" in body


def test_core_buttons_never_shrink():
    """＋按钮与发送按钮不参与收缩。"""
    css = _css()
    assert "flex: none" in _rule(css, ".plus-btn")
    assert "flex: none" in _rule(css, "#askBtn")


def test_narrow_container_collapses_to_icon_buttons():
    """输入列 ≤360px 时胶囊退化为纯图标圆钮，文案收 0 宽淡出（平滑过渡）。"""
    css = _css()
    assert "container-type: inline-size" in _rule(css, ".chat-input-col")
    assert "@container (max-width: 360px)" in css
    assert ".web-toggle { flex: none; gap: 0; padding: 0 7px; justify-content: center; }" in css
    label = _rule(css, ".web-toggle .tool-label")
    assert "max-width: 200px" in label
    assert "transition: max-width" in label
    assert ".web-toggle .tool-label { max-width: 0; opacity: 0; }" in css


def test_approval_pill_collapses_to_icon_in_narrow_container():
    """审批方式胶囊在 ≤360px 时同样退化为纯图标圆钮：文案淡出、下拉箭头隐藏。"""
    css = _css()
    # 审批按钮的窄态覆盖必须写在其基准规则之后（同优先级靠源码顺序生效），
    # 用 open 规则之后的片段断言，确保没有被后面的基准规则覆盖回去
    tail = css.split(".approval-mode-btn.open .tool-caret", 1)[1]
    assert "@container (max-width: 360px)" in tail
    assert (".approval-mode-btn { flex: none; gap: 0; padding: 0 7px; "
            "justify-content: center; }") in tail
    assert ".approval-mode-btn .tool-label { max-width: 0; opacity: 0; }" in tail
    # 不隐藏箭头的话，图标＋箭头仍会比其他圆钮宽
    assert ".approval-mode-btn .tool-caret { display: none; }" in tail


def test_extreme_narrow_hides_pills():
    """输入列 ≤220px 时收起三个胶囊，只留＋与发送，防止按钮外溢。"""
    css = _css()
    assert "@container (max-width: 220px)" in css
    assert ".input-bottom-row .web-toggle { display: none; }" in css
