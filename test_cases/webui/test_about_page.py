"""关于页面（static/index.html / settings.js / sessions.js）测试。

覆盖 specs/关于页面.md 的验收标准：
- Tab 栏设置齿轮上方有关于按钮；关于页 banner 为「关于」且复用设置页头部样式
- 卡片标题「关于猫工坊」，含版本号/作者不屑猫/邮箱 yorksen@sina.com
- 设置页不再有版本卡片；视图互斥与会话切换时的隐藏联动
"""

from sources.core.paths import STATIC_DIR


def _html() -> str:
    return (STATIC_DIR / "index.html").read_text(encoding="utf-8")


def _settings_js() -> str:
    return (STATIC_DIR / "settings.js").read_text(encoding="utf-8")


def _sessions_js() -> str:
    return (STATIC_DIR / "sessions.js").read_text(encoding="utf-8")


def test_about_button_above_settings_gear():
    """关于按钮位于 sb-vtabs 内、设置齿轮之前。"""
    html = _html()
    i_about = html.index('id="aboutBtn"')
    i_gear = html.index('id="settingsGear"')
    assert 0 < i_about < i_gear
    assert 'class="sb-vtab sb-vtab-about"' in html


def test_about_view_structure_and_content():
    """关于页复用设置页样式，banner「关于」，卡片「关于猫工坊」含三条目。"""
    html = _html()
    assert '<div id="aboutView" class="settings-view" hidden>' in html
    block = html[html.index('id="aboutView"'):html.index('</div><!-- /.main -->')]
    assert "<h1>关于</h1>" in block
    assert 'id="btnAboutBack"' in block
    assert "关于猫工坊" in block
    assert 'id="cfgVersion"' in block
    assert "不屑猫" in block
    assert "yorksen@sina.com" in block


def test_version_card_removed_from_settings():
    """设置页不再有版本卡片，版本号元素全页唯一（在关于页）。"""
    html = _html()
    settings = html[html.index('id="settingsView"'):html.index('id="aboutView"')]
    assert "<h2>版本</h2>" not in settings
    assert "cfgVersion" not in settings
    assert html.count('id="cfgVersion"') == 1


def test_view_toggle_and_version_fetch():
    """settings.js：关于页显隐函数、按钮绑定、打开时拉取版本号。"""
    js = _settings_js()
    assert "function showAboutView()" in js
    assert "function hideAboutView()" in js
    assert "document.getElementById('aboutBtn').addEventListener('click', showAboutView)" in js
    assert "document.getElementById('btnAboutBack').addEventListener('click', hideAboutView)" in js
    # 互斥：打开设置页时隐藏关于页
    assert "document.getElementById('aboutView').hidden = true;" in js
    # 独立打开关于页时拉取版本
    assert "j.version || 'v1.0.0'" in js


def test_sessions_hide_about_view():
    """会话新建/切换/删除与打开日志时隐藏关于页（>=4 处联动）。"""
    js = _sessions_js()
    assert js.count("document.getElementById('aboutView').hidden = true;") >= 3
    assert "av.hidden = true;" in js
