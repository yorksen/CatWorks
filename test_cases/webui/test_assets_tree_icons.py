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
"""会话资产树图标（static/assets-sidebar.js + app.css）测试。

目标：资产树图标全部为内联 SVG 线条图标（可彩色），不依赖 emoji 字体，
保证 macOS / Windows 封装下渲染完全一致；文件夹区分展开/折叠两态；
图片文件有专属图标，其他文件（含 .md）统一使用通用文件图标。
"""

import re

from sources.core.paths import STATIC_DIR


def _js() -> str:
    return (STATIC_DIR / "assets-sidebar.js").read_text(encoding="utf-8")


def _css() -> str:
    return (STATIC_DIR / "app.css").read_text(encoding="utf-8")


def test_tree_icons_no_emoji():
    """资产树不再使用 emoji 图标（emoji 在两端的字形与配色不一致）。"""
    js = _js()
    for emo in ("📂", "📁", "🖼️", "🖼", "📄", "📕", "📘"):
        assert emo not in js, f"assets-sidebar.js 仍残留 emoji {emo}"


def test_tree_icon_svg_helper_exists():
    """存在统一的图标生成函数与类型判定函数。"""
    js = _js()
    assert "function treeIconSvg(" in js
    assert "function treeIconKind(" in js
    assert 'class="tree-icon-svg"' in js


def test_folder_has_open_and_closed_variants():
    """文件夹有展开 / 折叠两种形态，且形态不同。"""
    js = _js()
    m_open = re.search(r"const FOLDER_OPEN =\s*(.+?);\n", js, re.DOTALL)
    assert m_open, "缺少展开态文件夹图标"
    assert "18.5l2.5-7.3" in m_open.group(1), "展开态应为打开文件夹（斜向前板）"

    m_closed = re.search(r"const FOLDER =\s*(.+?);\n", js, re.DOTALL)
    assert m_closed, "缺少折叠态文件夹图标"
    assert "18.5V7.5" in m_closed.group(1), "折叠态应为闭合文件夹轮廓"

    # 目录按展开状态分派到两种图标
    assert "expanded ? 'folder-open' : 'folder'" in js


def test_image_has_dedicated_icon_and_file_covers_md():
    """图片有专属图标；md 与其他文档统一使用通用文件图标。"""
    js = _js()
    assert 'cy="10" r="1.5"' in js, "图片图标应含太阳圆点"
    # md 文件不再有专属 MD 字样图标，treeIconKind 直接返回 file
    assert ">MD</text>" not in js, "md 图标应已移除，不再有 MD 字样"
    # 扩展名分派：图片优先，其余（含 md）统一 file
    assert "isImageName(name)" in js
    # treeIconKind 不再对 md 单独分派
    assert ".md|markdown" not in js and "md" not in js.split("function treeIconKind")[1].split("function")[0]


def test_icon_colors_are_distinct():
    """线条图标按类型着色：文件夹琥珀、图片绿、通用灰。"""
    js = _js()
    for color in ("#d9a33a", "#22c55e", "#94a3b8"):
        assert color in js, f"缺少图标配色 {color}"
    # 不再有 md 专属蓝色
    assert "#3b82f6" not in js, "md 不再有专属蓝色图标"


def test_isimgfile_declared_when_used():
    """双击处理器依赖 isImgFile，声明必须保留。

    回归点：改图标时曾误删 `const isImgFile = ...`，双击时抛 ReferenceError，
    导致资产树无法双击打开文件或浏览图片。
    """
    js = _js()
    assert "if (isImgFile" in js, "双击处理器应仍按图片/文档分流"
    decl = js.find("const isImgFile =")
    assert decl != -1, "isImgFile 声明缺失，双击会抛 ReferenceError"
    assert decl < js.index("if (isImgFile"), "isImgFile 必须先声明后使用"


def test_tree_icon_is_svg_shape_not_font():
    """三处渲染点都改用 SVG；CSS 容器由字号改为定宽 flex。"""
    js = _js()
    assert "treeIconSvg(_assetsRootExpanded" in js, "根节点图标应改为 SVG"
    assert "treeIconSvg(treeIconKind(" in js, "树节点图标应改为 SVG"
    assert "treeIconSvg('file')" in js, "上传占位行图标应改为 SVG"

    css = _css()
    m = re.search(r"\.tree-icon \{([^}]*)\}", css, re.DOTALL)
    assert m, "未找到 .tree-icon 规则"
    body = m.group(1)
    assert "font-size" not in body, ".tree-icon 不应再依赖字体渲染 emoji"
    assert "inline-flex" in body
    assert re.search(r"\.tree-icon svg \{[^}]*width:\s*16px", css, re.DOTALL)


def test_unknown_extension_icon_and_block():
    """无扩展名文件使用带问号的未知图标，且双击/打开被拦截。"""
    js = _js()
    # treeIconKind 对无扩展名文件返回 unknown
    kind_body = js.split("function treeIconKind")[1].split("function")[0]
    assert "'unknown'" in kind_body, "无扩展名文件应分派到 unknown 图标类型"
    # 存在 UNKNOWN 图标定义（带问号）
    assert "const UNKNOWN =" in js, "缺少无扩展名文件的 UNKNOWN 图标定义"
    # 双击处理器拦截 unknown 类型
    assert "treeIconKind(node.name, false, false) === 'unknown'" in js, \
        "双击处理器应拦截无扩展名文件"
    assert "无法预览" in js, "应提示无扩展名文件无法预览"
    # openAssetDocView 内部也拦截无扩展名文件
    doc_js = (STATIC_DIR / "doc-editor.js").read_text(encoding="utf-8")
    assert "无扩展名文件类型未知" in doc_js, "openAssetDocView 应拦截无扩展名文件"
