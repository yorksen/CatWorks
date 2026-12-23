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
"""纵向 Tab 栏入口图标（static/index.html）测试。

覆盖 specs/界面布局与偏好持久化.md 的验收标准：
- 会话管理与知识库管理入口图标均为 inline SVG 线稿（stroke currentColor），
  与关于、设置按钮风格一致，macOS/Windows 双端无差异
- 会话气泡为 chat 线稿，知识库为书本线稿（不再使用彩色 emoji 📁/📚）
"""

import re

from sources.core.paths import STATIC_DIR


def _tab_icon_svg(html: str, data_tab: str) -> str:
    """取出指定 data-tab 按钮内的 <svg ...>...</svg> 整段（非贪婪）。"""
    pat = rf'data-tab="{re.escape(data_tab)}"[^>]*>.*?(<svg.*?</svg>)'
    m = re.search(pat, html, re.DOTALL)
    assert m, f"未找到 data-tab={data_tab!r} 的 Tab 按钮内的 SVG"
    return m.group(1)


def test_session_and_files_tabs_use_line_svg():
    """两个 Tab 均为 stroke currentColor 的 inline SVG 线稿。"""
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    for tab in ("sessions", "files"):
        svg = _tab_icon_svg(html, tab)
        assert 'stroke="currentColor"' in svg
        assert 'stroke-width="2"' in svg
        assert "fill=\"none\"" in svg
        assert 'stroke-linecap="round"' in svg
        assert 'stroke-linejoin="round"' in svg


def test_session_tab_is_chat_bubble():
    """会话 Tab 为气泡形状（含 chat 气泡 path：l-4 4V5）。"""
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    svg = _tab_icon_svg(html, "sessions")
    assert "l-4 4V5" in svg  # chat 气泡带小尾巴的特征片段


def test_files_tab_is_book_open():
    """知识库 Tab 为打开书本形状（含 path d 属性中 book 特征）。"""
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    svg = _tab_icon_svg(html, "files")
    # book-open 路径含 H20 （水平书脊线）和 A2.5（弧线）
    assert "H20" in svg
    assert "A2.5" in svg


def test_sb_vtab_svg_css_rule_unified():
    """CSS 用通用 .sb-vtab svg 规则统一四个纵向 Tab 图标尺寸（18px）。"""
    css = (STATIC_DIR / "app.css").read_text(encoding="utf-8")
    assert re.search(r'\.sb-vtab\s+svg\s*\{[^}]*width:\s*18px', css, re.DOTALL)
    assert re.search(r'\.sb-vtab\s+svg\s*\{[^}]*stroke:\s*currentColor', css, re.DOTALL)
    # 旧 .sb-vtab-icon 不再负责 Tab 图标尺寸（会退化为仅会话内图标）
    assert 'sb-vtab-icon" ' not in html if (html := (STATIC_DIR / "index.html").read_text(encoding="utf-8")) else True
