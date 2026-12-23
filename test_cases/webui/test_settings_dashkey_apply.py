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
"""DashScope Key 失焦即生效的前端接线测试（specs/设置与模型配置.md）。

覆盖验收标准：
- Key 输入框 blur 同步空框后自动调用生效接口（仅 DashScope 组，本地 key 组不触发）；
- 生效接口为 POST /api/config/apply_api_key；
- 已生效的 key 与输入相同 / 正在生效中时跳过，不重复提交；
- 生效成功后四类模型下拉按返回列表重填（保留当前选择，图像分组保留「（不启用）」）。
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SETTINGS_JS = (ROOT / "static" / "settings.js").read_text(encoding="utf-8")


def test_blur_sync_triggers_apply_for_dashscope_group():
    """DashScope 组 blur 同步后立即触发自动生效；本地 key 组不触发。"""
    assert "if (group[0] === 'cfgLlmDashKey') applyDashscopeKey(v);" in SETTINGS_JS
    assert "async function applyDashscopeKey(v)" in SETTINGS_JS


def test_apply_endpoint_and_payload():
    """生效请求打到 /api/config/apply_api_key，body 为 {api_key}。"""
    assert "'/api/config/apply_api_key'" in SETTINGS_JS
    assert "body: JSON.stringify({ api_key: v })" in SETTINGS_JS


def test_apply_skip_when_same_or_inflight():
    """与已生效 key 相同或正在生效中时跳过，避免每次失焦重复提交。"""
    assert "_lastAppliedDashKey" in SETTINGS_JS
    assert "v === _lastAppliedDashKey || v === _dashKeyApplying" in SETTINGS_JS
    # 配置加载时记录已生效 key 作为基准
    assert "_lastAppliedDashKey = (c.llm_dashscope_api_key || '').trim();" in SETTINGS_JS


def test_apply_success_refills_all_model_selects():
    """生效成功后遍历四类模型映射重填下拉，并同步恢复默认快照；图生图下拉同步重填。"""
    assert "Object.keys(_MODEL_REFRESH_MAP).forEach(cat =>" in SETTINGS_JS
    assert "_refillModelSelectAfterRefresh(sel, custom, j[m.choices]);" in SETTINGS_JS
    assert "_refillEditModelSelect(j.image_model_choices);" in SETTINGS_JS


def test_image_select_keeps_empty_option_after_refill():
    """模型列表重填（含手动刷新与失焦自动刷新）时图像/视频分组保留「（不启用）」空选项。"""
    assert "sel && (sel.id === 'cfgImgModel' || sel.id === 'cfgVideoModel')" in SETTINGS_JS
