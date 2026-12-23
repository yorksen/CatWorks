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
"""设置页下拉框箭头样式测试。

背景：原生 select 的箭头紧贴右边框，视觉拥挤。统一改为自绘 chevron，
距右侧 14px，并留出 36px 右内边距，避免长选项文字压到箭头。
"""

from sources.core.paths import STATIC_DIR

CSS = (STATIC_DIR / "app.css").read_text(encoding="utf-8")


def test_settings_select_uses_custom_arrow_with_right_spacing():
    assert "-webkit-appearance: none; appearance: none; padding-right: 36px;" in CSS
    assert "background-position: right 14px center;" in CSS
    assert "background-size: 12px 12px;" in CSS
    assert "stroke='%236b7280'" in CSS
    assert ".form-row select {" in CSS
