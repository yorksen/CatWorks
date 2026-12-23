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
"""完成通知菜单、开关、提示音与 Web/桌面差异测试（AC-1 至 AC-6）。"""

import re

from sources.core.paths import STATIC_DIR


def _read(name):
    return (STATIC_DIR / name).read_text(encoding="utf-8")


def _rule(css, selector):
    match = re.search(re.escape(selector) + r"\s*\{([^}]+)\}", css)
    assert match, selector
    return match.group(1)


def test_completion_item_is_last_after_none_and_separator():
    html = _read("index.html")
    none = html.index('data-mode="none"')
    sep = html.index('id="completionNotifySep"')
    item = html.index('id="completionNotifyItem"')
    switch = html.index('id="completionNotifySwitch"')
    assert none < sep < item < switch
    assert item < html.index('id="approvalMenu"')
    row = html[item:html.index("</div>", item)]
    assert "完成通知" in row
    assert "data-mode" not in row and "pm-check" not in row and "pm-icon" not in row


def test_menu_item_is_rendered_for_both_desktop_and_web():
    """Web App 也提供菜单入口，因此分割线与菜单项不再默认隐藏。"""
    html = _read("index.html")
    item = re.search(r'<div[^>]+id="completionNotifyItem"[^>]*>', html).group(0)
    sep = re.search(r'<div[^>]+id="completionNotifySep"[^>]*>', html).group(0)
    switch = re.search(r'<span[^>]+id="completionNotifySwitch"[^>]*>', html).group(0)
    assert "hidden" not in item and "hidden" not in sep
    assert 'role="menuitem"' in item
    assert 'role="switch"' in switch
    assert 'aria-label="完成通知"' in switch
    assert 'aria-checked="false"' in switch
    assert 'tabindex="0"' in switch
    core = _read("app-core.js")
    assert "updateCompletionNotifyVisibility" not in core


def test_menu_and_compact_switch_styles():
    css = _read("app.css")
    menu = _rule(css, ".plus-menu")
    track = _rule(css, ".pm-completion .pm-switch")
    knob = _rule(css, ".pm-completion .pm-switch::before")
    assert "width: 200px" in menu
    assert "width: 30px" in track and "height: 14px" in track
    assert "flex: none" in track and "background: #d1d5db" in track
    assert "width: 10px" in knob and "height: 10px" in knob
    assert "background: #fff" in knob and "left: 2px" in knob and "top: 2px" in knob
    assert "line-height: 16px" in _rule(css, ".plus-menu-item.pm-completion")
    assert "padding-left: 32px" in _rule(css, ".plus-menu-item.pm-completion")
    assert '.pm-completion .pm-switch[aria-checked="true"]' in css
    assert "background: #667eea" in _rule(
        css, '.pm-completion .pm-switch[aria-checked="true"]')
    assert "translateX(16px)" in css
    assert ".pm-completion .pm-switch:focus-visible" in css


def test_special_click_keyboard_and_close_behavior():
    core = _read("app-core.js")
    attach = _read("app-attach.js")
    assert "item.addEventListener('click'" in core
    assert "e.stopPropagation();" in core
    assert "toggleCompletionNotify();" in core
    assert "e.key !== 'Enter' && e.key !== ' '" in core
    assert "e.preventDefault();" in core
    assert "item.id !== 'completionNotifyItem'" in attach
    assert "e.key === 'Escape'" in attach


def test_web_never_uses_browser_notification_api():
    core = _read("app-core.js")
    assert "Notification.requestPermission" not in core
    assert not re.search(r"\bnew\s+Notification\s*\(", core)
    assert not re.search(r"(?<![A-Za-z])Notification\s*\(", core)


def test_web_toggle_skips_system_permission_request():
    """Web 没有 pywebview 桥时只保存偏好，不申请任何系统权限。"""
    core = _read("app-core.js")
    assert ("if (!api || typeof api.request_completion_notification_permission "
            "!== 'function') return;") in core
    tail = core.split("function toggleCompletionNotify", 1)[1]
    tail = tail.split("function playCompletionSound", 1)[0]
    request_at = tail.index("request_completion_notification_permission()")
    guard_at = tail.index("if (!api || typeof api.request_completion_notification_permission")
    assert guard_at < request_at


def test_session_pref_and_permission_hint_keeps_switch_on():
    core = _read("app-core.js")
    defaults = core.split("const INPUT_PREF_DEFAULTS", 1)[1].split("};", 1)[0]
    assert "completionNotify: false" in defaults
    assert "{key: 'completionNotify', get: () => currentCompletionNotify" in core
    assert "currentCompletionNotify = value === true" in core
    assert "const sid = currentSessionId" in core
    assert "_completionNotifyIntents.get(sid) !== intent" in core
    assert "activate: false" in core
    # 权限被拒只提示，不回退开关（提示音仍然可用）
    tail = core.split("function toggleCompletionNotify", 1)[1]
    tail = tail.split("function playCompletionSound", 1)[0]
    assert "saveCompletionNotifyPref(sid, false)" not in tail
    assert "当前仅播放提示音" in tail
    off = core.split("if (!enabled) return;", 1)[0]
    assert "request_completion_notification_permission()" not in off


def test_non_ok_permission_opens_system_notification_settings():
    """拿不到系统通知能力时主动打开系统设置的「通知」面板。"""
    core = _read("app-core.js")
    tail = core.split("async function toggleCompletionNotify", 1)[1]
    tail = tail.split("function playCompletionSound", 1)[0]
    ok_at = tail.index("result.ok === true")
    open_at = tail.index("open_completion_notification_settings()")
    assert ok_at < open_at, "授权成功时不应打开设置"
    assert "已打开系统设置" in tail
    assert tail.count("open_completion_notification_settings") == 2  # typeof 检测 + 调用
    assert "系统通知暂不可用，请在系统设置中检查" in tail


def test_completion_sounds_exist_and_are_bound_to_both_done_paths():
    for tone in ("success", "failure"):
        path = STATIC_DIR / f"completion-{tone}.mp3"
        assert path.is_file() and path.stat().st_size > 0, path
    core = _read("app-core.js")
    assert "success: '/static/completion-success.mp3'" in core
    assert "failure: '/static/completion-failure.mp3'" in core
    # 普通问答与任务确认续跑两条 done 路径都要播放
    assert core.count("if (ev.completion_notify) playCompletionSound") == 2
    assert "p.catch(() => {})" in core
