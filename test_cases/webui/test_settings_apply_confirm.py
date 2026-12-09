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
