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
