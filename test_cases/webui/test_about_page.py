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
"""关于页面（static/index.html / settings.js / sessions.js）测试。

覆盖 specs/关于页面.md 的验收标准：
- Tab 栏设置齿轮上方有关于按钮；关于页 banner 为「关于」且复用设置页头部样式
- 内容区与设置页同宽铺满，不再使用 640px 居中窄栏
- 卡片标题「关于猫工坊」，含版本号/作者不屑猫/邮箱 yorksen@sina.com
- 「工具列表」按分类展示全部工具，两列为中文名称与功能简介，且与 TOOL_LABELS 同步
- 设置页不再有版本卡片；视图互斥与会话切换时的隐藏联动
"""

import re

from sources.core.paths import STATIC_DIR


def _html() -> str:
    return (STATIC_DIR / "index.html").read_text(encoding="utf-8")


def _settings_js() -> str:
    return (STATIC_DIR / "settings.js").read_text(encoding="utf-8")


def _sessions_js() -> str:
    return (STATIC_DIR / "sessions.js").read_text(encoding="utf-8")


def _css() -> str:
    return (STATIC_DIR / "app.css").read_text(encoding="utf-8")


def _tool_labels() -> set:
    """解析 app-core.js 的 TOOL_LABELS 工具名集合。"""
    js = (STATIC_DIR / "app-core.js").read_text(encoding="utf-8")
    start = js.index("const TOOL_LABELS = {")
    block = js[start:js.index("};", start)]
    return set(re.findall(r"(\w+):\s*'", block))


def _tool_catalog() -> list:
    """解析 settings.js 的 ABOUT_TOOL_GROUPS，返回 [(工具名, 简介)]。"""
    js = _settings_js()
    start = js.index("const ABOUT_TOOL_GROUPS = [")
    block = js[start:js.index("function renderAboutTools", start)]
    return re.findall(r"\{\s*name:\s*'([^']+)',\s*desc:\s*'([^']+)'\s*\}", block)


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


def test_about_body_matches_settings_width():
    """关于页内容区取消 640px 居中窄栏，与设置页同宽铺满。"""
    assert 'class="settings-body about-body"' in _html()
    css = _css()
    assert ".about-body { max-width: none;" in css


def test_about_tool_catalog_matches_labels():
    """工具列表与 TOOL_LABELS 完全同步，简介非空且工具名不重复。"""
    labels = _tool_labels()
    entries = _tool_catalog()
    names = [name for name, _ in entries]
    assert names, "工具列表为空"
    assert len(names) == len(set(names)), "工具列表存在重复项"
    assert set(names) == labels, (
        f"工具列表与 TOOL_LABELS 不一致：缺少 {sorted(labels - set(names))}，"
        f"多余 {sorted(set(names) - labels)}"
    )
    assert all(desc.strip() for _, desc in entries), "存在空的工具简介"


def test_about_tools_rendered_on_open():
    """打开关于页时按分类渲染工具列表，名称取自 TOOL_LABELS。"""
    html = _html()
    assert 'id="aboutTools"' in html
    assert "工具列表" in html
    js = _settings_js()
    assert "function renderAboutTools()" in js
    assert "renderAboutTools();" in js
    assert "TOOL_LABELS[t.name] || t.name" in js
    assert "class=\"about-tool-row\"" in js

