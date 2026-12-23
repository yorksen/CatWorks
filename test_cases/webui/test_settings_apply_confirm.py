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
"""设置页「应用 / 确定」按钮行为测试（static/index.html、settings.js、app.css）。

覆盖 specs/done/设置与模型配置.md：
- 底部操作栏同时提供「应用」与「确定」；按钮顺序为「确定」「应用」「取消」，
  「取消」始终在最右侧；
- 应用：保存并生效后留在设置页；确定：保存并生效后关闭设置页；
- 两者共用 saveSettings(btn, closeAfter)，保存中同时禁用。
"""

from sources.core.paths import STATIC_DIR


def _html() -> str:
    return (STATIC_DIR / "index.html").read_text(encoding="utf-8")


def _js() -> str:
    return (STATIC_DIR / "settings.js").read_text(encoding="utf-8")


def _css() -> str:
    return (STATIC_DIR / "app.css").read_text(encoding="utf-8")


def test_both_buttons_in_actions_bar():
    html = _html()
    assert 'id="btnSettingsApply"' in html and ">应用</button>" in html
    assert 'id="btnSettingsConfirm"' in html and ">确定</button>" in html
    # 顺序：确定 → 应用 → 取消（取消始终在最右侧，避免误点）
    assert html.index('id="btnSettingsConfirm"') < html.index('id="btnSettingsApply"')
    assert html.index('id="btnSettingsApply"') < html.index('id="btnSettingsCancel"')


def test_apply_stays_open_confirm_closes():
    js = _js()
    assert "async function saveSettings(btn, closeAfter)" in js
    assert "saveSettings(e.currentTarget, false)" in js
    assert "saveSettings(e.currentTarget, true)" in js
    # 保存成功后的关闭只受 closeAfter 控制
    assert "if (closeAfter) hideSettingsView();" in js


def test_confirm_is_primary_button():
    css = _css()
    confirm = css.split(".btn-settings-confirm {")[1].split("}")[0]
    assert "background: #667eea" in confirm
    apply = css.split(".btn-settings-apply {")[1].split("}")[0]
    assert "background: #fff" in apply
