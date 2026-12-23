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
"""设置页图像生成模型「非必选」测试（specs/图像生成模型配置.md AC-18）。

图像生成模型允许留空（不启用）：下拉框必须提供「（不启用）」空选项，
选中后保存 image_model 为空串；留空后图像工具返回明确未配置提示
（工具侧提示已由 test_image_tools 覆盖）。
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SETTINGS_JS = (ROOT / "static" / "settings.js").read_text(encoding="utf-8")
INDEX_HTML = (ROOT / "static" / "index.html").read_text(encoding="utf-8")


def test_fill_model_select_supports_allow_empty():
    """fillModelSelect 支持 allowEmpty + emptyLabel：顶部追加 value='' 的空选项。"""
    assert "function fillModelSelect(sel, custom, choices, current, allowEmpty, emptyLabel)" in SETTINGS_JS
    assert "（不启用）" in SETTINGS_JS
    assert "（未设置）" in SETTINGS_JS
    assert "o0.value = '';" in SETTINGS_JS
    # 空选项被选中时不展示自定义输入框
    assert "if (allowEmpty && !current)" in SETTINGS_JS


def test_image_model_select_uses_allow_empty():
    """三处图像模型下拉的填充调用都传入 allowEmpty=true（仅此分组允许留空）。"""
    assert SETTINGS_JS.count("fillModelSelect(im, imc") == 3
    assert "fillModelSelect(im, imc, [], '', true);" in SETTINGS_JS
    assert "fillModelSelect(im, imc, j.image_model_choices || [], c.image_model || '', true);" in SETTINGS_JS
    assert "fillModelSelect(im, imc, d.image_model_choices, d.image_model, true);" in SETTINGS_JS


def test_edit_model_is_select_with_unset_option():
    """图生图模型是下拉框，候选与图像模型同源，空选项文案为「（未设置）」（AC-19）。"""
    assert "fillModelSelect(document.getElementById('cfgImgEditModel')" in SETTINGS_JS
    assert SETTINGS_JS.count("'（未设置）'") >= 3
    # 加载 / 恢复默认 / 初始化三处都要填充
    assert "c.image_edit_model || ''" in SETTINGS_JS
    assert "d.image_edit_model, true, '（未设置）'" in SETTINGS_JS


def test_edit_model_value_read_from_select_or_custom():
    """保存时按下拉（或自定义输入框）取值，不再直接读输入框 value。"""
    assert ("getModelValue(document.getElementById('cfgImgEditModel'), "
            "document.getElementById('cfgImgEditModelCustom'))") in SETTINGS_JS


def test_edit_model_select_binds_custom_toggle():
    """图生图模型下拉绑定「自定义…」切换。"""
    assert ("bindModelSelectToggle(document.getElementById('cfgImgEditModel'), "
            "document.getElementById('cfgImgEditModelCustom'));") in SETTINGS_JS


def test_refresh_keeps_empty_edit_model():
    """刷新列表后图生图模型为空则保持为空（不自动选中第一个）。"""
    assert "function _refillEditModelSelect(newList)" in SETTINGS_JS
    assert "_refillEditModelSelect(j[m.choices]);" in SETTINGS_JS
    assert "_refillEditModelSelect(j.image_model_choices);" in SETTINGS_JS


def test_image_key_empty_does_not_block_apply():
    """图像分组整体可停用：图像 Key 留空也允许「应用」，只是图像功能不可用（AC-4）。"""
    # 不再有「模型非空但图像 Key 为空就阻止保存」的校验，也不抢大模型 Key 兜底
    assert "(imgModel || imgEditModel) && !document.getElementById('cfgImgDashKey')" not in SETTINGS_JS
    assert "图像生成需要填写图像分组的 DashScope API Key" not in SETTINGS_JS
    assert "&& !document.getElementById('cfgLlmDashKey').value.trim()" not in SETTINGS_JS
    # 图像 Key 仍照常提交（留空即未设置）
    assert "image_dashscope_api_key: document.getElementById('cfgImgDashKey').value.trim()," in SETTINGS_JS


def test_image_key_row_matches_other_groups():
    """图像 Key 行的申请提示与其他模型分组一致；图生图模型不再挂额外提示（AC-19）。"""
    # 图生图模型行不再显示「未设置时不提供图生图能力」之类的提示
    assert "未设置时不提供图生图能力" not in INDEX_HTML
    # 图像 Key 行提供与其他分组相同的「没有密钥？前往阿里云百炼申请」链接
    img_key_row = INDEX_HTML.split('id="imgDashKeyRow"')[1].split('</div>')[0]
    assert "没有密钥？" in img_key_row
    assert "前往阿里云百炼申请 DashScope API Key" in img_key_row
    assert 'href="https://bailian.console.aliyun.com/?apiKey=1#/api-key"' in img_key_row
    assert "留空表示未设置图像生成分组的 Key" not in INDEX_HTML


def test_settings_header_sticky_when_scrolling():
    """设置页顶部标题栏在内容滚动时固定（position: sticky; top: 0）。"""
    css = (ROOT / "static" / "app.css").read_text(encoding="utf-8")
    header = next(l for l in css.splitlines() if ".settings-header {" in l)
    assert "position: sticky" in header
    assert "top: 0" in header


def test_image_timeout_dropdowns_exist_and_wired():
    """图像 Key 后新增文生图/图生图超时下拉：5/10/15/20/25/30 分钟，默认 300 秒（AC-22）。"""
    # HTML 中两个下拉紧跟图像 Key 行之后
    assert 'id="cfgImgGenTimeout"' in INDEX_HTML
    assert 'id="cfgImgEditTimeout"' in INDEX_HTML
    # settings.js 定义 6 档（秒）与"X 分钟"格式化，并在加载/恢复默认/保存三处接线
    assert "const IMAGE_TIMEOUT_CHOICES = [300, 600, 900, 1200, 1500, 1800]" in SETTINGS_JS
    assert "function fmtImageTimeoutChoice(v)" in SETTINGS_JS
    assert "return (Number(v) / 60) + ' 分钟';" in SETTINGS_JS
    assert "cfgImgGenTimeout" in SETTINGS_JS
    assert "cfgImgEditTimeout" in SETTINGS_JS
    # 保存时按所选秒数提交
    assert "image_gen_timeout: parseInt(document.getElementById('cfgImgGenTimeout').value, 10) || 300" in SETTINGS_JS
    assert "image_edit_timeout: parseInt(document.getElementById('cfgImgEditTimeout').value, 10) || 300" in SETTINGS_JS


def test_other_model_selects_stay_required():
    """其余模型下拉（大模型/向量化/视觉/并发数）不追加空选项；图像与视频分组除外。"""
    for line in SETTINGS_JS.splitlines():
        if "fillModelSelect(" not in line or "function" in line:
            continue
        if "im, imc" in line or "vdm, vdmc" in line:
            continue
        assert ", true)" not in line, f"非图像/视频分组不应允许留空: {line.strip()}"
