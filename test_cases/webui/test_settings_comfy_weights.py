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
"""图片 / 视频工作流模版权重查看入口与复制交互测试。"""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SETTINGS_JS = (ROOT / "static" / "settings.js").read_text(encoding="utf-8")
APP_CSS = (ROOT / "static" / "app.css").read_text(encoding="utf-8")
BOOT_JS = (ROOT / "static" / "boot.js").read_text(encoding="utf-8")
API_CONFIG = (ROOT / "sources" / "webui" / "api_config.py").read_text(encoding="utf-8")


def test_view_button_precedes_reset_or_delete_for_both_template_types():
    assert "makeBtn('查看', 'weights');" in SETTINGS_JS
    view_at = SETTINGS_JS.index("makeBtn('查看', 'weights');")
    reset_at = SETTINGS_JS.index("makeBtn('还原', 'reset');", view_at)
    delete_at = SETTINGS_JS.index("makeBtn('删除', 'delete');", view_at)
    assert view_at < reset_at
    assert view_at < delete_at
    assert "await _showComfyTemplateWeights(id, '/api/image');" in SETTINGS_JS
    assert "await _showComfyTemplateWeights(id, '/api/video');" in SETTINGS_JS


def test_weights_modal_displays_selectable_filename_and_install_path():
    assert "权重文件名" in SETTINGS_JS
    assert "安装路径" in SETTINGS_JS
    assert "filename.textContent = weight.filename;" in SETTINGS_JS
    assert "installPath.textContent = weight.install_path;" in SETTINGS_JS
    assert ".comfy-weights-body" in APP_CSS
    assert ".comfy-weights-table td" in APP_CSS
    assert "user-select: text" in APP_CSS
    assert "-webkit-user-select: text" in APP_CSS
    # 全局右键菜单沿用现有文本选区复制能力，不另造一套复制菜单。
    assert "window.getSelection" in BOOT_JS
    assert "拷贝" in BOOT_JS


def test_copy_all_uses_chat_icon_feedback_and_empty_state():
    assert "copyBtn.innerHTML = _msgActIcon('copy');" in SETTINGS_JS
    assert "_copyText(_comfyWeightsCopyText(data), '', true)" in SETTINGS_JS
    assert "copyBtn.classList.add('copied');" in SETTINGS_JS
    assert "权重文件名：${w.filename}" in SETTINGS_JS
    assert "安装路径：${w.install_path}" in SETTINGS_JS
    assert "copyBtn.disabled = weights.length === 0;" in SETTINGS_JS
    assert "该模版未使用可识别的权重文件" in SETTINGS_JS


def test_weights_routes_are_shared_and_media_guarded():
    assert '"/api/image/comfy_template_weights"' in API_CONFIG
    assert '"/api/video/comfy_template_weights"' in API_CONFIG
    assert "get_template_weights(tid, media=media)" in API_CONFIG
