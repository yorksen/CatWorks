"""会话资产树图标（static/assets-sidebar.js + app.css）测试。

目标：资产树图标全部为内联 SVG 线条图标（可彩色），不依赖 emoji 字体，
保证 macOS / Windows 封装下渲染完全一致；文件夹区分展开/折叠两态；
图片文件与 md 文件有专属图标。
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
    for emo in ("📂", "📁", "🖼️", "🖼", "📄"):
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


def test_md_and_image_have_dedicated_icons():
    """md 文件为方框内 MD 字样；图片为方框+山峰图案。"""
    js = _js()
    assert ">MD</text>" in js, "md 图标应为方框内 MD 字样"
    assert 'cy="10" r="1.5"' in js, "图片图标应含太阳圆点"
    # 扩展名分派：图片优先，其次 md，其余通用文件
    assert "isImageName(name)" in js
    assert re.search(r"/\\\.\(md\|markdown\)\$", js) or ".md|markdown" in js


def test_icon_colors_are_distinct():
    """线条图标按类型着色：文件夹琥珀、图片绿、md 蓝、通用灰。"""
    js = _js()
    for color in ("#d9a33a", "#22c55e", "#3b82f6", "#94a3b8"):
        assert color in js, f"缺少图标配色 {color}"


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
