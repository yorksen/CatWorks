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
"""webui 资产面板文件名搜索（含通配符）静态用例。

覆盖 specs/done/会话资产管理.md §7 与对应验收条目：
- 搜索框位于面板底部、结果面板在其上方；
- 输入按文件名匹配（复用 matchWildcard，支持 * / ?），无匹配与空输入的表现；
- 结果面板限高滚动且上沿可拖拽调整高度；
- 双击结果项在资产树中展开并选中对应文件，并滚动到可见位置；
- 资产树刷新后搜索结果同步重算。
"""

from sources.core.paths import STATIC_DIR


def _html():
    return (STATIC_DIR / "index.html").read_text(encoding="utf-8")


def _js():
    return (STATIC_DIR / "assets-sidebar.js").read_text(encoding="utf-8")


def _css():
    return (STATIC_DIR / "app.css").read_text(encoding="utf-8")


def test_search_markup_below_tree_before_footer():
    html = _html()
    assert 'id="assetsSearchInput" placeholder="搜索资产文件名…（支持 * ?）"' in html
    assert 'id="assetsSearchClear"' in html
    assert 'id="assetsSearchResultsGrip"' in html
    assert 'id="assetsSearchResultsList"' in html
    order = [
        html.index('id="assetsTree"'),
        html.index('id="assetsSearchResults"'),
        html.index('id="assetsSearch"'),
    ]
    assert order == sorted(order)


def test_results_panel_height_limits_and_scroll():
    css = _css()
    panel = css[css.index(".assets-search-results {"):css.index("body.assets-search-resizing")]
    assert "max-height: 60vh" in panel
    assert "min-height: 60px" in panel
    assert ".assets-search-results[hidden] { display: none; }" in css
    assert ".assets-search-results-list { flex: 1; overflow-y: auto;" in css
    assert "cursor: ns-resize" in css


def test_grip_is_single_line_with_three_dots():
    css = _css()
    # 细线由把手底边提供（把手在上、线在下），面板本身不再画上边框
    results = css[css.index(".assets-search-results {"):css.index(".assets-search-results-list {")]
    assert "border-top" not in results
    assert "linear-gradient" not in results
    grip = css[css.index(".assets-search-results-grip {"):css.index(".assets-search-results-list {")]
    assert "height: 16px" in grip
    assert "border-bottom: 1px solid #e5e7eb;" in grip
    assert "position: absolute" not in grip
    assert "box-shadow: -16.2px 0 0 #b8bfd8, -8.1px 0 0 #b8bfd8, 8.1px 0 0 #b8bfd8, 16.2px 0 0 #b8bfd8;" in grip
    # 搜索框与结果列表之间不再有分割线
    footer = css[css.index(".assets-search {"):css.index(".assets-search-results {")]
    assert "border-top" not in footer


def test_search_filters_files_by_name_with_wildcard():
    js = _js()
    # 递归扁平化整棵资产树，只收集文件
    assert "if (node.type === 'dir') _flattenAssetFiles(node.children, path, out);" in js
    assert ".filter(f => matchWildcard(f.name, _assetsSearchQuery));" in js
    # 空输入隐藏面板并清空匹配
    assert "box.hidden = true;" in js
    assert "没有匹配“${escapeHtml(_assetsSearchQuery)}”的文件" in js


def test_clear_and_escape_reset_search():
    js = _js()
    assert "input.addEventListener('input', apply);" in js
    assert "box.classList.toggle('has-text', input.value.length > 0);" in js
    assert "if (e.key === 'Escape' && input.value) {" in js


def test_dblclick_reveals_file_in_tree():
    js = _js()
    assert "el.addEventListener('dblclick', () => {" in js
    assert "if (f) revealAssetInTree(f.path);" in js
    assert "function revealAssetInTree(path) {" in js
    # 展开祖先目录 + 单选该文件 + 重新渲染 + 滚动到可见
    assert "_assetsExpanded.add(acc);" in js
    assert "_assetsSelected.clear();" in js
    assert "_assetsSelected.add(path);" in js
    assert "row.scrollIntoView({ block: 'nearest' });" in js


def test_grip_drags_panel_height_within_limits():
    js = _js()
    assert "const maxH = Math.round(window.innerHeight * 0.6);" in js
    assert "Math.max(60, Math.min(maxH, startH + (startY - clientY)))" in js
    assert "panel.style.height = h + 'px';" in js


def test_tree_reload_refreshes_results():
    js = _js()
    load = js[js.index("async function loadAssetsTree()"):js.index("async function pollAssetsChecksum")]
    assert "renderAssetsSearchResults();" in load
