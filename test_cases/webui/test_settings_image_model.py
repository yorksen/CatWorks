"""设置页图像生成模型「非必选」测试（specs/图像生成模型配置.md AC-18）。

图像生成模型允许留空（不启用）：下拉框必须提供「（不启用）」空选项，
选中后保存 image_model 为空串；留空后图像工具返回明确未配置提示
（工具侧提示已由 test_image_tools 覆盖）。
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SETTINGS_JS = (ROOT / "static" / "settings.js").read_text(encoding="utf-8")


def test_fill_model_select_supports_allow_empty():
    """fillModelSelect 支持 allowEmpty 参数：顶部追加 value='' 的「（不启用）」选项。"""
    assert "function fillModelSelect(sel, custom, choices, current, allowEmpty)" in SETTINGS_JS
    assert "（不启用）" in SETTINGS_JS
    assert "o0.value = '';" in SETTINGS_JS
    # 空选项被选中时不展示自定义输入框
    assert "if (allowEmpty && !current)" in SETTINGS_JS


def test_image_model_select_uses_allow_empty():
    """三处图像模型下拉的填充调用都传入 allowEmpty=true（仅此分组允许留空）。"""
    assert SETTINGS_JS.count("fillModelSelect(im, imc") == 3
    assert "fillModelSelect(im, imc, [], '', true);" in SETTINGS_JS
    assert "fillModelSelect(im, imc, j.image_model_choices || [], c.image_model || '', true);" in SETTINGS_JS
    assert "fillModelSelect(im, imc, d.image_model_choices, d.image_model, true);" in SETTINGS_JS


def test_other_model_selects_stay_required():
    """其余模型下拉（大模型/向量化/视觉/并发数）不追加空选项。"""
    for line in SETTINGS_JS.splitlines():
        if "fillModelSelect(" in line and "function" not in line and "im, imc" not in line:
            assert ", true)" not in line, f"非图像分组不应允许留空: {line.strip()}"
