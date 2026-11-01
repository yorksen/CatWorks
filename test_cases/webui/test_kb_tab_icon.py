"""知识库管理入口图标（static/index.html 纵向 Tab 栏）测试。

覆盖 specs/界面布局与偏好持久化.md 的验收标准：
- 知识库管理入口图标为书本堆 📚（不再使用目录/文件夹 📁）
- 📚 字形已收录进 Twemoji 子集字体，保证 macOS 端彩色渲染
"""

import re

import pytest

from sources.core.paths import STATIC_DIR


def test_files_tab_icon_is_books():
    """data-tab="files" 按钮的图标为 📚 而非 📁。"""
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    m = re.search(r'data-tab="files"[^>]*>.*?sb-vtab-icon">(.)</span>', html)
    assert m, "未找到知识库管理 Tab 按钮"
    assert m.group(1) == "📚"


def test_books_glyph_in_twemoji_subset():
    """Twemoji 子集字体包含 📚（U+1F4DA），macOS 端无需回退系统字体。"""
    fonttools = pytest.importorskip("fontTools.ttLib")
    font = fonttools.TTFont(str(STATIC_DIR / "twemoji-subset.woff2"))
    assert 0x1F4DA in font.getBestCmap()
