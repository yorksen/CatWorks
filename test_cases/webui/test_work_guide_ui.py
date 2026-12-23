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
"""AGENTS.md 工作指南前端结构与样式测试（static/index.html、settings.js、app-core.js、app.css）。

覆盖 specs/done/AGENTS.md工作指南.md 及 specs/done/长期记忆机制.md AC-5：
- 「工作指南与记忆」页签包含完整「工作指南」卡片与「开启 AGENTS.md」开关；
- 「通用」页签不再保留该卡片，配置字段 agents_md_enabled 行为不变；
- 配置字段 agents_md_enabled 的加载、恢复默认与保存；
- 气泡灰色提示只显示资产目录内相对路径，并固定在气泡最前；
- 灰色小字样式存在。
"""

from sources.core.paths import STATIC_DIR


def _html() -> str:
    return (STATIC_DIR / "index.html").read_text(encoding="utf-8")


def _settings_js() -> str:
    return (STATIC_DIR / "settings.js").read_text(encoding="utf-8")


def _core_js() -> str:
    return (STATIC_DIR / "app-core.js").read_text(encoding="utf-8")


def _css() -> str:
    return (STATIC_DIR / "app.css").read_text(encoding="utf-8")


def test_settings_switch_exists_as_independent_card():
    """工作指南是 memory 页签的首个独立卡片，通用页签不再保留。"""
    html = _html()
    assert "<h2>工作指南</h2>" in html
    assert 'id="cfgAgentsMdEnabled"' in html
    assert "开启 AGENTS.md" in html
    # 工作指南标题前紧邻一个新的 settings-card 容器
    idx = html.index("<h2>工作指南</h2>")
    assert '<div class="settings-card">' in html[idx - 200:idx]
    general = html[html.index('data-settings-pane="general"'):
                   html.index('data-settings-pane="knowledge"')]
    memory = html[html.index('data-settings-pane="memory"'):
                  html.index('data-settings-pane="media"')]
    assert 'id="cfgSystemPrompt"' in general
    assert 'id="cfgAgentsMdEnabled"' not in general
    assert "<h2>工作指南</h2>" not in general
    assert 'id="cfgAgentsMdEnabled"' in memory
    assert memory.index("<h2>工作指南</h2>") < memory.index("<h2>记忆</h2>")


def test_settings_js_loads_resets_and_saves_field():
    """配置加载、恢复默认与保存 payload 都处理 agents_md_enabled。"""
    js = _settings_js()
    assert "cfgAgentsMdEnabled').checked = !!c.agents_md_enabled" in js
    assert "agents_md_enabled: false" in js
    assert "cfgAgentsMdEnabled').checked = !!d.agents_md_enabled" in js
    assert "agents_md_enabled: document.getElementById('cfgAgentsMdEnabled').checked" in js


def test_work_guide_event_renders_at_bubble_top():
    """前端处理 work_guide 事件：灰色小字、插入气泡最前、只显示相对路径。"""
    js = _core_js()
    assert "case 'work_guide'" in js
    assert "'工作指南：' + p" in js
    assert "bubble.insertBefore(el, rec.bubble.firstChild)" in js
    # 用 DOM 判重，避免切换会话重建气泡后丢失或重复提示
    assert "querySelector('.msg-work-guide')" in js
    # 不拼接 Workspace/Wiki/assets 等完整路径
    assert "Workspace/Wiki/assets" not in js


def test_work_guide_css_is_gray_small_text():
    """灰色小字样式存在。"""
    css = _css()
    assert ".msg-work-guide" in css
