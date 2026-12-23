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
"""上下文菜单统一样式（去 emoji、加右侧快捷键标签）测试。

覆盖 specs/上下文菜单统一样式与快捷键显示.md。
"""

import re

from sources.core.paths import STATIC_DIR


def _html() -> str:
    return (STATIC_DIR / "index.html").read_text(encoding="utf-8")


def _css() -> str:
    return (STATIC_DIR / "app.css").read_text(encoding="utf-8")


def test_all_four_menus_have_no_emoji():
    """四个 ctx-menu 容器里都没有 emoji 字符残留。"""
    html = _html()
    for mid in ("sessCtxMenu", "sbCtxMenu", "textCtxMenu", "assetsCtxMenu"):
        start = html.index(f'id="{mid}"')
        end = html.index('</div>', start) + 6  # 吃掉 </div>
        block = html[start:end]
        # 常见 emoji 字符集合（本应用用过的：✏️📋📂🔄⏹️🗑️📁🔗⬇️📝📤✂️📌）
        for emoji in list("✏️📋📂🔄⏹️🗑️📁🔗⬇️📝📤✂️📌📄") + ["⬇️", "📝", "📤", "📄"]:
            # ✏️ 📋 📂 这些是多码点 emoji，直接 in 检查
            pass  # 下面逐个精确检查
        assert "✏️" not in block, f"{mid} 还留着重命名 emoji"
        assert "📋" not in block, f"{mid} 还留着复制 emoji"
        assert "📂" not in block, f"{mid} 还留着打开 emoji"
        assert "🗑️" not in block, f"{mid} 还留着删除 emoji"
        assert "🔄" not in block, f"{mid} 还留着重建 emoji"


def test_all_menus_have_ctx_mi_accel_shortcuts():
    """四个菜单都包含快捷键标签容器 ctx-mi-accel。"""
    html = _html()
    # 全文件 ctx-mi-accel 总数：会话 3 + 知识库 4 + 文字编辑 5 + 资产 7 = 19
    assert html.count('class="ctx-mi-accel"') >= 18


def test_session_menu_shortcut_labels():
    """会话菜单具体快捷键标签。"""
    html = _html()
    m = html[html.index('id="sessCtxMenu"'):html.index('id="sbCtxMenu"')]
    assert '<span class="ctx-mi-label">重命名</span><span class="ctx-mi-accel">F2</span>' in m
    assert '<span class="ctx-mi-label">复制名称</span><span class="ctx-mi-accel">Ctrl+Shift+C</span>' in m
    assert '<span class="ctx-mi-label">删除</span><span class="ctx-mi-accel">Delete</span>' in m


def test_text_menu_shortcut_labels():
    """文字编辑菜单快捷键（Ctrl+X/C/V/C/A）。"""
    html = _html()
    m = html[html.index('id="textCtxMenu"'):html.index('class="main"')]
    assert '<span class="ctx-mi-label">剪切</span><span class="ctx-mi-accel">Ctrl+X</span>' in m
    assert '<span class="ctx-mi-label">拷贝</span><span class="ctx-mi-accel">Ctrl+C</span>' in m
    assert '<span class="ctx-mi-label">粘贴</span><span class="ctx-mi-accel">Ctrl+V</span>' in m
    assert '<span class="ctx-mi-label">全选</span><span class="ctx-mi-accel">Ctrl+A</span>' in m


def test_menu_css_flex_layout_and_accel_style():
    """ctx-menu button flex + .ctx-mi-accel 有边框 + .ctx-mi-ic 存在 + 背景浅灰。"""
    css = _css()
    # button flex + space-between
    assert re.search(r'\.ctx-menu button \{[^}]*display:\s*flex', css, re.DOTALL)
    assert re.search(r'\.ctx-menu button \{[^}]*justify-content:\s*space-between', css, re.DOTALL)
    # .ctx-mi-accel 有边框、等宽字体、浅灰背景
    assert '.ctx-mi-accel {' in css
    assert 'border: 1px solid #e5e7eb' in css
    assert 'background: #fff' in css  # 按键标签白底
    # 新增 .ctx-mi-ic 图标类
    assert '.ctx-mi-ic {' in css
    assert 'width: 14px' in css
    # 菜单容器背景改为淡灰（不是纯白）
    assert 'background: #f8f9fa' in css  # 容器
    assert 'background: #e9ecef' in css  # 悬停态
    # .ctx-mi-shrink emoji 专用类已彻底移除
    assert "ctx-mi-shrink {" not in css


def test_assets_menu_has_line_icons():
    """资产菜单常用项配 .ctx-mi-ic 线条 SVG 图标。"""
    html = _html()
    m = html[html.index('id="assetsCtxMenu"'):html.index('ctxSepDelete')]
    # 新建文件、新建目录、在 Finder 中显示、下载 Markdown、下载为 Word 都有图标
    assert m.count('class="ctx-mi-ic"') >= 5  # 5 个菜单项带图标
    # 所有图标都是 stroke currentColor 的 1.8 线稿
    assert 'stroke="currentColor"' in m


def _plus_menu_block() -> str:
    """截取 #plusMenu 容器到文件选择框之间的片段。"""
    html = _html()
    return html[html.index('id="plusMenu"'):html.index('id="ctxFileInput"')]


def test_plus_menu_uses_line_icons_and_no_shortcuts():
    """＋号菜单：6 项全部线条 SVG 图标、无 emoji、不显示快捷键。"""
    m = _plus_menu_block()
    # 附件 1 + 5 种检索模式，每项一个线条 SVG
    assert m.count('<svg class="pm-icon"') == 6
    # 原 emoji 图标已全部替换
    for emo in ("📎", "✨", "📐", "🔗", "🏷️", "🚫"):
        assert emo not in m, f"＋号菜单仍残留 emoji {emo}"
    # 按需求不显示快捷键：既无快捷键容器也无 Ctrl/⌘ 文本
    assert "ctx-mi-accel" not in m
    assert "Ctrl" not in m and "⌘" not in m


def test_plus_menu_style_matches_ctx_menu():
    """＋号菜单背景淡灰、hover 加深、图标 14px 线条、单行不换行。"""
    css = _css()
    m = re.search(r'\.plus-menu \{([^}]*)\}', css, re.DOTALL)
    assert m, "未找到 .plus-menu 规则"
    assert 'background: #f8f9fa' in m.group(1), "＋号菜单背景应为淡灰，与右键菜单一致"

    m = re.search(r'\.plus-menu-item \.pm-icon \{([^}]*)\}', css, re.DOTALL)
    assert m, "未找到 .pm-icon 规则"
    body = m.group(1)
    assert 'width: 14px' in body and 'height: 14px' in body, "pm-icon 应为 14px 线条图标"
    assert 'stroke: currentColor' in body

    m = re.search(r'\.plus-menu-item \{([^}]*)\}', css, re.DOTALL)
    assert m
    assert 'white-space: nowrap' in m.group(1), "＋号菜单文字不应换行"


def test_reveal_shortcut_changed_from_f8_to_ctrl_shift_r():
    """在 Finder/资源管理器中显示的快捷键改为 Ctrl+Shift+R（VSCode 惯例）。"""
    html = _html()
    assert '<span class="ctx-mi-label">在 Finder 中显示</span><span class="ctx-mi-accel">Ctrl+Shift+R</span>' in html


def test_fixShortcutHints_includes_ctx_mi_accel():
    """boot.js 的 fixShortcutHints 覆盖 .ctx-mi-accel 文本节点。"""
    js = (STATIC_DIR / "boot.js").read_text(encoding="utf-8")
    assert ".ctx-mi-accel" in js


def test_menu_label_must_grow_so_text_stays_left():
    """菜名必须 flex-grow:1，否则 space-between 会把文字推到中间（对齐回归防护）。"""
    css = _css()
    m = re.search(r'\.ctx-mi-label \{([^}]*)\}', css, re.DOTALL)
    assert m, "未找到 .ctx-mi-label 规则"
    body = m.group(1)
    assert re.search(r'flex:\s*1\s', body), "ctx-mi-label 必须 flex-grow:1，否则菜名会被居中"
    assert 'white-space: nowrap' in body, "ctx-mi-label 必须禁止换行"


def test_menu_text_never_wraps():
    """菜单按钮一律 nowrap，长文字不折行。"""
    css = _css()
    for sel in ('.ctx-menu button', '.assets-ctx-menu button'):
        m = re.search(re.escape(sel) + r' \{([^}]*)\}', css, re.DOTALL)
        assert m, f"未找到 {sel} 规则"
        assert 'white-space: nowrap' in m.group(1), f"{sel} 必须 white-space: nowrap"


def test_menu_width_is_max_content():
    """菜单容器宽度按内容自适应，避免挤压长菜单项。"""
    css = _css()
    assert re.search(r'\.ctx-menu \{[^}]*width:\s*max-content', css, re.DOTALL)
    assert re.search(r'\.assets-ctx-menu \{[^}]*width:\s*max-content', css, re.DOTALL)


def test_show_menu_at_shared_and_used_everywhere():
    """四个菜单模块共用 window.showMenuAt 做视口钳制，不各自重复实现。"""
    boot = (STATIC_DIR / "boot.js").read_text(encoding="utf-8")
    assert "window.showMenuAt = function" in boot
    assert "window.showMenuAt(textMenu" in boot
    for name in ("sessions.js", "app-history.js", "assets-sidebar.js"):
        js = (STATIC_DIR / name).read_text(encoding="utf-8")
        assert "window.showMenuAt(" in js, f"{name} 未使用共享的 showMenuAt"


def test_text_only_selection_has_single_raw_download_item():
    """全部目标是 JSON/LRC/TXT 文件时仅保留「下载文件」，不提供 Word 转换。"""
    js = (STATIC_DIR / "assets-sidebar.js").read_text(encoding="utf-8")
    m = re.search(r"function _syncDownloadMenuVisibility\(\) \{.*?\n\}", js, re.S)
    assert m, "未找到资产下载菜单同步函数"
    body = m.group(0)
    assert re.search(r"const textOnly = targets\.length > 0 && targets\.every\(\s*"
                     r"p => p && !_isDirPath\(p\) && /\\\.\(json\|lrc\|txt\)\$/i\.test\(p\)\)", body)
    assert "textOnly ? '下载文件'" in body
    assert "ctxDownloadMd: canDownload" in body
    assert "ctxDownloadDocx: canDownload && !imgOnly && !textOnly" in body


def test_json_download_reuses_raw_md_format_not_docx_conversion():
    """「下载文件」复用 format=md 原样直出/打包链路，不走 docx 转换。"""
    html = _html()
    m = re.search(r'<button data-action="download-md" id="ctxDownloadMd">.*?</button>', html, re.S)
    assert m, "JSON 动态复用的原样下载按钮不存在"
    js = (STATIC_DIR / "assets-sidebar.js").read_text(encoding="utf-8")
    assert "action === 'download-md' || action === 'download-docx'" in js
    assert "const fmt = action === 'download-docx' ? 'docx' : 'md';" in js


def test_json_success_response_is_saved_not_treated_as_error():
    """HTTP 200 的 application/json 是原文件，不得被误判为错误响应。"""
    js = (STATIC_DIR / "assets-sidebar.js").read_text(encoding="utf-8")
    m = re.search(r"async function downloadAssets\([^)]*\) \{.*?\n\}", js, re.S)
    assert m, "未找到资产下载函数"
    body = m.group(0)
    # 新实现：异步 start/status 轮询 + ReadableStream 分块写
    assert "download_start" in body       # 启动异步打包
    assert "download_status" in body       # 轮询进度
    assert "if (!resp.ok)" in body         # HTTP 错误拦截
    assert "resp.body.getReader()" in body  # ReadableStream 分块下载
    assert "ctype.includes('application/json')" not in body  # 不按 Content-Type 误判错误


def _css_z_index(selector: str) -> int:
    """取某个类选择器规则体里的 z-index 数值。"""
    css = _css()
    m = re.search(re.escape(selector) + r"\s*\{[^}]*?z-index:\s*(\d+)", css, re.DOTALL)
    assert m, f"{selector} 未定义 z-index"
    return int(m.group(1))


def test_ctx_menus_stack_above_every_modal_layer():
    """自定义右键菜单必须盖过所有模态层，否则对话框内右键菜单被卡片遮挡。

    boot.js 全局 preventDefault 原生 contextmenu 换成自定义 HTML 菜单，
    因此菜单层级必须高于 .modal-overlay / .confirm-mask / 图片与媒体查看器。
    """
    z_ctx = _css_z_index(".ctx-menu")
    z_assets = _css_z_index(".assets-ctx-menu")
    assert z_ctx >= 3100, f".ctx-menu z-index={z_ctx}，应 ≥ 3100"
    assert z_assets >= 3100, f".assets-ctx-menu z-index={z_assets}，应 ≥ 3100"
    for selector in (".modal-overlay", ".confirm-mask", ".img-viewer", ".media-viewer"):
        z = _css_z_index(selector)
        assert z_ctx > z, f".ctx-menu({z_ctx}) 必须高于 {selector}({z})"
        assert z_assets > z, f".assets-ctx-menu({z_assets}) 必须高于 {selector}({z})"


def test_prompt_dialogs_use_modal_overlay():
    """重命名会话 / 新建文件 / 新建目录都走 appPrompt（.modal-overlay）对话框。"""
    history = (STATIC_DIR / "app-history.js").read_text(encoding="utf-8")
    assert "function appPrompt" in history
    assert "overlay.className = 'modal-overlay'" in history
    sessions = (STATIC_DIR / "sessions.js").read_text(encoding="utf-8")
    assert "appPrompt(" in sessions and "重命名会话" in sessions
    assets = (STATIC_DIR / "assets-sidebar.js").read_text(encoding="utf-8")
    assert "appPrompt(" in assets
    assert "新建文件名称" in assets and "新建目录名称" in assets


def test_prompt_dialog_ok_before_cancel():
    """新建/重命名弹框：确定在左，取消固定最右（避免误操作）。"""
    history = (STATIC_DIR / "app-history.js").read_text(encoding="utf-8")
    ok_idx = history.index("modal-btn ok")
    cancel_idx = history.index("modal-btn cancel")
    assert ok_idx < cancel_idx, "「确定」应在「取消」左侧，取消固定最右"


def _css_rule(selector: str) -> str:
    """返回某个类选择器规则体的文本（不含选择器与花括号）。"""
    css = _css()
    m = re.search(re.escape(selector) + r"\s*\{([^}]*)\}", css)
    assert m, f"{selector} 规则不存在"
    return m.group(1)


def test_modal_text_and_buttons_not_selectable():
    """弹窗标签/按钮、顶栏与媒体浏览工具条仿传统 GUI，不可拖选；输入框仍可选。"""
    # 三端共用 app.css，一处声明即对 Windows app / macOS app / web app 生效
    for selector in (".modal-box", ".doc-header", ".mv-toolbar", ".iv-toolbar"):
        rule = _css_rule(selector)
        assert "-webkit-user-select: none" in rule, f"{selector} 缺 WKWebView 前缀禁选"
        assert "user-select: none" in rule, f"{selector} 未禁止选中"
    # 输入框必须恢复可选中/可编辑，否则无法拖选修改文字
    rule = _css_rule(".modal-input")
    assert "-webkit-user-select: text" in rule and "user-select: text" in rule
    # 全局按钮文字禁选（覆盖 doc-header 之外的工具按钮）
    m = re.search(r"(?:^|\n)\s*button\s*\{([^}]*)\}", _css())
    assert m, "缺少全局 button 禁选规则"
    assert "-webkit-user-select: none" in m.group(1)
    assert "user-select: none" in m.group(1)
