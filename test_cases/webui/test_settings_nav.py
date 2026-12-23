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
"""设置页侧栏分页（static/index.html / app.css / settings.js）测试。

覆盖 specs/done/设置与模型配置.md 的验收标准：
- 左侧 7 个分类入口，右侧只显示当前分类，切换不重载配置
- 各分类的配置项归属与「每个分组独占一张卡片」的布局
- 校验失败自动切到字段所在分类、重新打开回到上次分类
"""

from sources.core.paths import STATIC_DIR

TABS = [
    ("general", "通用"),
    ("knowledge", "知识库"),
    ("memory", "工作指南与记忆"),
    ("media", "图片视频生成"),
    ("tts", "语音阅读"),
    ("external", "外部服务"),
    ("other", "其他"),
]


def _html() -> str:
    return (STATIC_DIR / "index.html").read_text(encoding="utf-8")


def _js() -> str:
    return (STATIC_DIR / "settings.js").read_text(encoding="utf-8")


def _css() -> str:
    return (STATIC_DIR / "app.css").read_text(encoding="utf-8")


def _settings_block() -> str:
    html = _html()
    return html[html.index('id="settingsView"'):html.index('id="aboutView"')]


def _pane(tab: str) -> str:
    block = _settings_block()
    parts = block.split('data-settings-pane="')
    for part in parts[1:]:
        if part.split('"', 1)[0] == tab:
            return part
    raise AssertionError(f"未找到分类面板：{tab}")


def test_nav_has_seven_tabs_in_order():
    """左侧导航按固定顺序提供 7 个分类入口。"""
    block = _settings_block()
    assert 'id="settingsNav"' in block
    positions = []
    for tab, label in TABS:
        marker = f'data-settings-tab="{tab}">{label}</button>'
        assert marker in block, f"缺少分类入口：{label}"
        positions.append(block.index(marker))
    assert positions == sorted(positions)


def test_each_tab_has_pane_and_only_one_visible_initially():
    """每个分类都有对应内容面板，默认只显示「通用」，其余带 hidden。"""
    block = _settings_block()
    for tab, _ in TABS:
        assert f'data-settings-pane="{tab}"' in block
    assert '<div class="settings-pane" data-settings-pane="general">' in block
    for tab, _ in TABS[1:]:
        assert f'<div class="settings-pane" data-settings-pane="{tab}" hidden>' in block


def test_general_pane_contents():
    """通用：字体 / 模型 / 对话轮数 / 输出上限 / 系统提示词；工作指南已迁至记忆页签。"""
    pane = _pane("general")
    for field in ("cfgFontSize", "cfgLlmProvider", "cfgLlmModel",
                  "cfgVisionProvider", "cfgVisionModel",
                  "cfgMaxTurns", "cfgCompactionTimeout", "cfgMaxTokens",
                  "cfgSystemPrompt"):
        assert f'id="{field}"' in pane, f"通用分类缺少 {field}"
    assert 'id="cfgAgentsMdEnabled"' not in pane
    # 压缩最长等待时间并入「最大对话轮数」；工作指南迁出后共 6 张卡片。
    assert pane.count('class="settings-card') == 6
    for title in ("字体大小", "大模型", "视觉模型", "最大对话轮数",
                  "单轮输出上限", "系统提示词"):
        assert f"<h2>{title}</h2>" in pane
    assert "<h2>工作指南</h2>" not in pane
    # 压缩等待时间不再作为独立卡片标题，但下拉控件仍在通用面板内
    assert "<h2>历史对话压缩最长等待时间</h2>" not in pane
    assert 'id="cfgCompactionTimeout"' in pane


def test_knowledge_pane_contents():
    """知识库：向量化模型 / 切片 / 阈值 / BM25 权重 / 重建并发 / 清空知识库。"""
    pane = _pane("knowledge")
    for field in ("cfgEmbProvider", "cfgEmbModel", "cfgChunkSize", "cfgOverlap",
                  "cfgThreshold", "cfgBm25Weight", "cfgWorkers", "btnCleanKb"):
        assert f'id="{field}"' in pane, f"知识库分类缺少 {field}"
    assert pane.count('class="settings-card') == 6
    assert 'class="settings-note"' in pane
    assert 'class="settings-card danger"' in pane
    # 清空知识库描述面向用户，不暴露 pipeline / SQLite / FAISS 等内部实现细节
    assert "pipeline.py" not in pane
    assert "FAISS" not in pane and "SQLite" not in pane and "index.md" not in pane
    assert "实体数据库" in pane and "向量数据库" in pane
    assert "清空后问答将无知识库可用，需重新构建才能恢复" in pane


def test_media_pane_splits_image_and_video_cards():
    """图片视频生成：图像生成模型、视频生成模型与调色各占一张卡片，无分割线小节标题。"""
    pane = _pane("media")
    assert pane.count('class="settings-card') == 3
    assert "<h2>图像生成模型</h2>" in pane
    assert "<h2>视频生成模型</h2>" in pane
    assert "<h2>调色</h2>" in pane
    assert 'id="cfgImgModel"' in pane and 'id="cfgVideoModel"' in pane
    # 图像卡片在视频卡片之前，调色卡片在最后
    assert pane.index("图像生成模型") < pane.index("视频生成模型") < pane.index("<h2>调色</h2>")
    assert "form-subgroup-title" not in pane


def test_video_comfy_workflow_labels():
    """视频设置区的工作流栏目标题不再重复「视频」前缀。"""
    pane = _pane("media")
    video = pane[pane.index("<h2>视频生成模型</h2>"):pane.index("<h2>调色</h2>")]
    assert "<summary>工作流模版管理</summary>" in video
    assert "<summary>工作流模板转换</summary>" in video
    assert "<summary>视频工作流模板管理</summary>" not in video
    assert "<summary>视频工作流模板转换</summary>" not in video


def test_external_pane_splits_tavily_and_oss_cards():
    """外部服务：Tavily 与 OSS 各占一张卡片，OSS 标题为独立卡片标题。"""
    pane = _pane("external")
    assert pane.count('class="settings-card') == 2
    assert 'id="cfgTavilyKey"' in pane
    assert "<h2>阿里云 OSS 媒体托管（可选）</h2>" in pane
    assert "仅在使用阿里百炼平台做音频生视频、视频编辑任务时才需要" in pane
    for field in ("cfgOssAccessKeyId", "cfgOssAccessKeySecret",
                  "cfgOssEndpointSelect", "cfgOssBucket"):
        assert f'id="{field}"' in pane, f"OSS 卡片缺少 {field}"
    assert "form-subgroup-title" not in pane


def test_other_pane_contains_network_only():
    """其他：仅「网络」（是否暴露到局域网）一张卡片。"""
    pane = _pane("other")
    assert pane.count('class="settings-card') == 1
    assert "<h2>网络</h2>" in pane
    assert 'id="cfgExposeNetwork"' in pane
    assert 'id="cfgLanUrl"' in pane


def test_no_subgroup_title_divider_left():
    """分栏后不再使用分割线小节标题拼接多个分组。"""
    assert "form-subgroup-title" not in _settings_block()
    assert ".form-subgroup-title" not in _css()


def test_switch_tab_js_wires_nav_and_panes():
    """settings.js：切页函数按 data-settings-tab / data-settings-pane 联动显隐。"""
    js = _js()
    assert ("const SETTINGS_TABS = ['general', 'knowledge', 'memory', 'media', 'tts', "
            "'external', 'other'];" in js)
    assert "function switchSettingsTab(tab)" in js
    assert "pane.hidden = pane.dataset.settingsPane !== tab;" in js
    assert "btn.classList.toggle('active', active);" in js
    assert "switchSettingsTab(btn.dataset.settingsTab)" in js


def test_open_settings_restores_last_tab():
    """重新打开设置页回到上次所在分类。"""
    js = _js()
    body = js[js.index("function showSettingsView()"):js.index("function showAboutView()")]
    assert "switchSettingsTab(_settingsTab);" in body


def test_validation_error_switches_to_owning_tab():
    """校验失败时先切到字段所在分类，再滚动聚焦。"""
    js = _js()
    body = js[js.index("function markFieldError(el)"):js.index("function pickModelField")]
    assert "el.closest('.settings-pane')" in body
    assert "switchSettingsTab(pane.dataset.settingsPane);" in body
    assert body.index("switchSettingsTab") < body.index("el.focus()")


def test_css_two_column_layout_and_footer():
    """布局样式：分栏容器、导航选中态、底部操作栏常驻。"""
    css = _css()
    assert "--settings-side-pad: 4px;" in css
    assert "--settings-top-pad: 24px;" in css
    assert "--settings-title-line: 28px;" in css
    assert "overflow: hidden; display: flex; flex-direction: column;" in css
    assert ".settings-layout { flex: 1; min-height: 0; display: flex; }" in css
    assert ".settings-nav-item.active" in css
    assert ".settings-pane-title {" in css
    actions = next(l for l in css.splitlines() if ".settings-actions {" in l)
    assert "flex: none" in actions
    assert "position: sticky" not in actions
    assert ".settings-content { flex: 1; min-width: 0; overflow-y: auto;" in css


def test_nav_aligns_with_first_card_and_tight_side_padding():
    """首个分类项与内容卡片顶部对齐，内容区左右各留 4px。"""
    css = _css()
    nav = next(l for l in css.splitlines() if l.strip().startswith(".settings-nav {"))
    assert "calc(var(--settings-top-pad) + var(--settings-title-line) + var(--settings-title-gap))" in nav
    content = next(l for l in css.splitlines() if l.strip().startswith(".settings-content {"))
    assert "padding: var(--settings-top-pad) var(--settings-side-pad) 32px;" in content
    # 内容列不再居中收窄，否则左右留白会大于 4px
    assert ".settings-pane { max-width" not in css


def test_page_white_background_and_gray_cards():
    """设置页与关于页均为白底，栏目卡片为淡灰底。"""
    css = _css()
    view = next(l for l in css.splitlines() if l.strip().startswith(".settings-view {"))
    assert "background: #fff;" in view
    card = next(l for l in css.splitlines() if l.strip().startswith(".settings-card {"))
    assert "background: #f6f7fb;" in card


def test_content_right_padding_matches_about_page():
    """设置页内容区右侧留白与「关于」页一致（28px），不贴住滚动条。"""
    css = _css()
    assert ".settings-content { padding-right: 28px; }" in css
    about = next(l for l in css.splitlines() if l.strip().startswith(".about-body {"))
    assert "padding: 0 28px 40px" in about
