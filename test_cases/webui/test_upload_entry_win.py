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
"""webui 上传入口的 Windows 平台分支静态用例。

Windows 系统文件对话框不支持「文件 + 目录」混合多选，知识库「+ 添加」与资产
面板右键上传在 Windows 下拆分为「上传文件…」「上传目录…」两个入口；
macOS 桌面端经 launcher 补丁后单个窗口即可混合选择，保持原有实现。
覆盖 specs/done/知识库文件管理.md 与 specs/done/会话资产管理.md 的对应验收标准。
"""

from sources.core.paths import STATIC_DIR


def _html():
    return (STATIC_DIR / "index.html").read_text(encoding="utf-8")


def _js(name):
    return (STATIC_DIR / name).read_text(encoding="utf-8")


def _line_with(text, needle):
    return next(line for line in text.splitlines() if needle in line)


def test_kb_add_split_menu_only_on_windows():
    html = _html()
    menu = html[html.index('id="kbUploadMenu"'):html.index('id="textCtxMenu"')]
    assert 'data-action="files"' in menu and "上传文件…" in menu
    assert 'data-action="folder"' in menu and "上传目录…" in menu
    # 纯文件选择器不带 webkitdirectory；目录选择器仍递归选择
    assert "webkitdirectory" not in _line_with(html, 'id="filesInput"')
    assert "webkitdirectory" in _line_with(html, 'id="folderInput"')

    js = _js("settings.js")
    assert "const KB_IS_WIN = document.documentElement.classList.contains('is-win');" in js
    # 非 Windows（macOS 桌面端等）保持原有实现：直接打开目录选择器
    assert "if (!KB_IS_WIN) {" in js
    assert "folderInput.click();" in js
    # Windows 下弹出两个入口的菜单，按所选项触发对应选择器
    assert "window.showMenuAt(kbUploadMenu" in js
    assert "if (btn.dataset.action === 'folder') { kbPickDir(); return; }" in js
    assert "await uploadFiles(files);" in js
    # 桌面端「上传目录」走原生目录选择（规避 WebView2 的目录上传确认框），
    # 响应收尾与浏览器上传共用 afterKbUpload；浏览器版仍回落到 folderInput
    assert "api.pick_upload_dir('kb', '{}')" in js
    assert "if (!api || !api.pick_upload_dir) { folderInput.click(); return; }" in js
    assert "await afterKbUpload(await resp.json());" in js
    assert "await afterKbUpload(data);" in js


def test_assets_upload_split_menu_only_on_windows():
    html = _html()
    assert 'id="ctxUploadDir"' in html
    assert "上传目录" in html

    js = _js("assets-sidebar.js")
    assert "const ASSETS_IS_WIN = document.documentElement.classList.contains('is-win');" in js
    # 「上传目录」入口仅在 Windows 显示
    assert "ctxUploadDir: showUpload && ASSETS_IS_WIN," in js
    assert "action === 'upload' || action === 'upload-dir'" in js
    assert "if (action === 'upload-dir') input.setAttribute('webkitdirectory', '');" in js
    assert "else if (ASSETS_IS_WIN) input.removeAttribute('webkitdirectory');" in js
    # macOS 桌面端分支保持原样：pywebview 存在时补 webkitdirectory
    assert "else if (window.pywebview) input.setAttribute('webkitdirectory', '');" in js
    # Windows 桌面端「上传目录」走原生目录选择，响应按 NDJSON 事件刷新资产树
    assert "window.pywebview.api.pick_upload_dir('assets'" in js
    assert "_uploadDirNative(targetDir);" in js
    assert "if (ev.type === 'result') resultEv = ev;" in js


def test_macos_keeps_single_entry():
    js = _js("settings.js")
    # 知识库入口仅在 Windows 分支出现菜单，其余平台直接打开原选择器
    assert "if (!KB_IS_WIN) {\n    folderInput.click();\n    return;\n  }" in js
    assets_js = _js("assets-sidebar.js")
    # 资产右键菜单的混合选择依赖 NSOpenPanel，macOS 不设置额外入口分支
    assert "ASSETS_IS_WIN" in assets_js
    assert "is-mac" not in assets_js
