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
"""顶栏按钮图标与垂直居中（static/index.html + app.css）测试。

背景：返回按钮原用 `&larr;`（U+2190）字符箭头，该字形在不同系统字体的行内
基线上位置不同，Windows 下偏低、macOS 下正常。改为内联 SVG 箭头 + flex 居中，
保证两端一致。
"""

import re

from sources.core.paths import STATIC_DIR


def _html() -> str:
    return (STATIC_DIR / "index.html").read_text(encoding="utf-8")


def _css() -> str:
    return (STATIC_DIR / "app.css").read_text(encoding="utf-8")


def test_back_buttons_use_svg_not_char_arrow():
    """所有返回按钮不再使用字符箭头，改内联 SVG。"""
    html = _html()
    assert "&larr;" not in html, "仍有按钮使用字符箭头 &larr;（Windows 下基线偏低）"
    assert "←" not in html, "仍有按钮使用字符箭头 ←"
    # 六个返回按钮（文档 / 日志 / 设置 / 全局记忆 / 关于 / 编辑器）均为 SVG 箭头 + 文字
    assert html.count('<span>返回</span></button>') == 6
    # 箭头 path：水平线与折麦
    assert '<polyline points="12 19 5 12 12 5"/>' in html


def test_btn_back_is_flex_centered():
    """顶栏按钮用 inline-flex + align-items:center，箭头与文字垂直居中。"""
    css = _css()
    m = re.search(r"\.btn-back \{([^}]*)\}", css, re.DOTALL)
    assert m, "未找到 .btn-back 规则"
    body = m.group(1)
    assert "display: inline-flex" in body
    assert "align-items: center" in body
    assert "line-height: 1" in body

    m = re.search(r"\.btn-back svg \{([^}]*)\}", css, re.DOTALL)
    assert m, "未找到 .btn-back svg 规则"
    sbody = m.group(1)
    assert "width: 14px" in sbody and "height: 14px" in sbody
    assert "display: block" in sbody
