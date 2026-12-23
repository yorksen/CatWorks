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
"""普通模式聊天区最小宽度（28px）测试。

覆盖 specs/界面布局与偏好持久化.md 的验收标准：
普通模式下任一侧栏拖宽时聊天区始终 ≥ 28px，两侧栏把手不会重合。
两侧栏把手各自的上限 = min(比例上限, 窗口 − 另一侧栏宽 − CHAT_MIN_W)。
"""

from sources.core.paths import STATIC_DIR


def _sidebar_js() -> str:
    return (STATIC_DIR / "layout-drag.js").read_text(encoding="utf-8")


def _assets_js() -> str:
    return (STATIC_DIR / "assets-sidebar.js").read_text(encoding="utf-8")


def test_chat_min_width_constant():
    """两个拖拽脚本均定义 CHAT_MIN_W = 28。"""
    assert _sidebar_js().count("CHAT_MIN_W = 28") == 1
    assert _assets_js().count("CHAT_MIN_W = 28") == 1


def test_sidebar_clamp_subtracts_assets_width():
    """会话侧栏上限扣除资产栏宽度与聊天区最小宽度。"""
    js = _sidebar_js()
    assert "getPropertyValue('--assets-width')" in js
    assert "window.innerWidth - assetsW - CHAT_MIN_W" in js


def test_assets_clamp_subtracts_sidebar_width():
    """资产侧栏上限扣除会话侧栏宽度与聊天区最小宽度。"""
    js = _assets_js()
    assert "getPropertyValue('--sidebar-width')" in js
    assert "window.innerWidth - sidebarW - CHAT_MIN_W" in js
