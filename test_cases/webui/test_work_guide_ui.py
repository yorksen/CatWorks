"""AGENTS.md 工作指南前端结构与样式测试（static/index.html、settings.js、app-core.js、app.css）。

覆盖 specs/done/AGENTS.md工作指南.md：
- 「通用」→「系统提示词」栏目下新增「工作指南」与「开启 AGENTS.md」开关；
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
    """通用页签存在独立的工作指南卡片，不嵌套在系统提示词卡片内。"""
    html = _html()
    assert "<h2>工作指南</h2>" in html
    assert 'id="cfgAgentsMdEnabled"' in html
    assert "开启 AGENTS.md" in html
    # 工作指南标题前紧邻一个新的 settings-card 容器
    idx = html.index("<h2>工作指南</h2>")
    assert '<div class="settings-card">' in html[idx - 200:idx]
    # 位于系统提示词文本框之后、知识库页签之前
    assert html.index('id="cfgSystemPrompt"') < html.index('id="cfgAgentsMdEnabled"')
    assert html.index('id="cfgAgentsMdEnabled"') < html.index('data-settings-pane="knowledge"')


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
