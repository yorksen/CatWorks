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
"""设置页「按提供方分别保存模型名」测试（static/settings.js）。

覆盖 specs/done/设置与模型配置.md 的验收标准：
DashScope 云端与本地（OpenAI 兼容）两种提供方下的模型名互不干扰——
切换提供方时回填各自保存的模型名，应用时两类模型名一并提交。
"""

from sources.core.paths import STATIC_DIR


def _js() -> str:
    return (STATIC_DIR / "settings.js").read_text(encoding="utf-8")


def test_model_names_restored_per_provider():
    js = _js()
    assert "function providerModel(" in js
    # 三个模型类别都按提供方取名字
    for kind in ("llm", "embedding", "vision"):
        assert f"providerModel(c, '{kind}', 'dashscope')" in js
        assert f"providerModel(c, '{kind}', 'local')" in js
    # 本地模型输入框始终回填本地配置，不再只在「本地为当前提供方」时才回填
    assert "c.llm_provider === 'local' ? (c.llm_model || '')" not in js


def test_apply_saves_both_providers_models():
    js = _js()
    assert "llm_model_dashscope: llmDashModel" in js
    assert "llm_model_local: llmLocalModel" in js
    assert "embedding_model_dashscope: embDashModel" in js
    assert "embedding_model_local: embLocalModel" in js
    assert "vision_model_dashscope: visionDashModel" in js
    assert "vision_model_local: visionLocalModel" in js
