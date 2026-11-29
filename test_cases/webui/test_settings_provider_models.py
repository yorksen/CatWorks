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
