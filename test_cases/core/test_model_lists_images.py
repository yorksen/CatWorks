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
"""模型列表四类读写、分类规则与刷新降级测试。

覆盖《图像生成模型配置》AC-8/AC-9/AC-10/AC-11/AC-12/AC-17：
- 分类规则：图像模型归 image，视觉/嵌入/LLM 各自不被误判；
- 旧版三类 model_lists.json 读取补空 image 列表，不报错；
- 刷新无 key → 图像列表恢复内置候选并提示；请求失败 → 保留原缓存；
- 拉取成功但无图像模型 → 用内置候选；
- 并发刷新只写 image 分类，其他三类不丢失；
- `_image_choices_or_builtin` 优先缓存、为空回退内置候选。

全部通过 monkeypatch 隔离，不发生真实网络访问。
"""

import json
import threading

import pytest

from sources.core import app_config, app_core


@pytest.fixture()
def lists_env(tmp_path, monkeypatch):
    """把 model_lists.json 重定向到临时目录。"""
    path = tmp_path / "Workspace" / "model_lists.json"
    monkeypatch.setattr(app_core, "MODEL_LISTS_FILE", path)
    return path


def _write_lists(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def _read_lists(path):
    return json.loads(path.read_text(encoding="utf-8"))


# ---- AC-11 分类规则 ----

@pytest.mark.parametrize("model,expected", [
    ("qwen-image-3.0-pro", "image"),
    ("qwen-image-3.0", "image"),
    ("qwen-image", "image"),
    ("wan2.7-image-pro", "image"),
    ("wan2.6-t2i", "image"),
    ("wanx2.1-t2i-turbo", "image"),
    ("z-image-turbo", "image"),
    ("flux-dev", "image"),
    ("qwen3-vl-plus", "vision"),
    ("text-embedding-v4", "embedding"),
    ("qwen-max", "llm"),
    ("qwen-plus", "llm"),
])
def test_categorize_model(model, expected):
    """AC-11：图像相关模型归 image，视觉/嵌入/LLM 不被误判。"""
    assert app_core._categorize_model(model) == expected


def test_non_chat_model_returns_none():
    """语音等排除项归为 None（不进入任何下拉）；视频模型单独归 video。"""
    assert app_core._categorize_model("qwen-tts") is None
    assert app_core._categorize_model("qwen-video") == "video"


@pytest.mark.parametrize("model", [
    "wan3.0-video", "wan2.7-i2v", "wan2.7-t2v", "wan2.6-kf2v",
    "wan2.5-s2v", "happyhorse-1.0-t2v",
])
def test_categorize_video_models(model):
    """AC-2：视频模型名称归 video，不被图像关键词或 LLM 兜底误判。"""
    assert app_core._categorize_model(model) == "video"


def test_categorize_image_before_vision():
    """含 image 且含 vl 的名称仍归 image（判定顺序保障）。"""
    assert app_core._categorize_model("qwen-image-vl") == "image"


# ---- 读写与旧格式兼容 ----

def test_load_legacy_three_categories(lists_env):
    """AC-12：旧版三类缓存读取时 image 补空列表，不报错。"""
    _write_lists(lists_env, {"llm": ["qwen-max"], "embedding": ["text-embedding-v4"],
                             "vision": ["qwen-vl-plus"]})
    lists = app_core.load_model_lists()
    assert lists["image"] == []
    assert lists["llm"] == ["qwen-max"]


def test_load_missing_file_returns_all_categories(lists_env):
    """文件缺失时五类（含视频）都返回空列表。"""
    lists = app_core.load_model_lists()
    assert set(lists) == {"llm", "embedding", "vision", "image", "video"}
    assert all(v == [] for v in lists.values())


def test_image_choices_prefers_cache(lists_env):
    """有缓存时返回缓存图像列表。"""
    _write_lists(lists_env, {"image": ["my-image-model"]})
    assert app_core._image_choices_or_builtin() == ["my-image-model"]


def test_image_choices_falls_back_to_builtin(lists_env):
    """缓存为空（AC-8/AC-10 兜底）时返回内置候选，保证下拉非空。"""
    _write_lists(lists_env, {"image": []})
    choices = app_core._image_choices_or_builtin()
    assert choices == list(app_config.IMAGE_MODEL_CHOICES)
    assert "qwen-image-3.0-pro" in choices


# ---- 刷新降级 ----

def test_refresh_image_without_key_uses_builtin(lists_env, monkeypatch):
    """AC-8：无 key 刷新图像列表 → 内置候选 + 提示文案，其他三类不受影响。"""
    _write_lists(lists_env, {"llm": ["qwen-max"], "embedding": ["emb"],
                             "vision": ["vl"], "image": []})
    monkeypatch.setattr(app_core, "get_dashscope_key", lambda category=None: "")
    ok, msg, lists, changed = app_core.refresh_model_lists("image")
    assert ok is False and changed is True
    assert "内置候选" in msg
    assert lists["image"] == list(app_config.IMAGE_MODEL_CHOICES)
    on_disk = _read_lists(lists_env)
    assert on_disk["llm"] == ["qwen-max"]
    assert on_disk["embedding"] == ["emb"]
    assert on_disk["vision"] == ["vl"]


def test_refresh_failure_keeps_cache(lists_env, monkeypatch):
    """AC-9：网络失败时保留上一次缓存的图像列表，不清空。"""
    _write_lists(lists_env, {"image": ["cached-image"]})
    monkeypatch.setattr(app_core, "get_dashscope_key", lambda category=None: "sk")
    monkeypatch.setattr(app_core, "fetch_dashscope_models", lambda key: None)
    ok, msg, lists, changed = app_core.refresh_model_lists("image")
    assert ok is False and changed is False
    assert "已保留原列表" in msg
    assert lists["image"] == ["cached-image"]
    assert _read_lists(lists_env)["image"] == ["cached-image"]


def test_refresh_empty_image_uses_builtin(lists_env, monkeypatch):
    """AC-10：拉取成功但没有图像模型 → 内置候选。"""
    monkeypatch.setattr(app_core, "get_dashscope_key", lambda category=None: "sk")
    monkeypatch.setattr(app_core, "fetch_dashscope_models", lambda key: {
        "llm": ["qwen-max"], "embedding": [], "vision": [], "image": []})
    ok, msg, lists, _ = app_core.refresh_model_lists("image")
    assert ok is True
    assert lists["image"] == list(app_config.IMAGE_MODEL_CHOICES)
    assert _read_lists(lists_env)["image"] == list(app_config.IMAGE_MODEL_CHOICES)


def test_refresh_image_keeps_other_categories(lists_env, monkeypatch):
    """指定 image 刷新时只写 image，其他三类原样保留。"""
    _write_lists(lists_env, {"llm": ["qwen-max"], "embedding": ["emb"],
                             "vision": ["vl"], "image": ["old"]})
    monkeypatch.setattr(app_core, "get_dashscope_key", lambda category=None: "sk")
    monkeypatch.setattr(app_core, "fetch_dashscope_models", lambda key: {
        "llm": [], "embedding": [], "vision": [], "image": ["qwen-image-3.0"]})
    ok, _, lists, _ = app_core.refresh_model_lists("image")
    assert ok is True and lists["image"] == ["qwen-image-3.0"]
    on_disk = _read_lists(lists_env)
    assert on_disk["llm"] == ["qwen-max"] and on_disk["embedding"] == ["emb"]
    assert on_disk["vision"] == ["vl"]


# ---- AC-17 并发刷新 ----

def test_concurrent_refresh_keeps_other_lists(lists_env, monkeypatch):
    """两会话并发刷新图像列表后，llm/embedding/vision 内容不丢失。"""
    _write_lists(lists_env, {"llm": ["qwen-max"], "embedding": ["emb"],
                             "vision": ["vl"], "image": []})
    monkeypatch.setattr(app_core, "get_dashscope_key", lambda category=None: "sk")
    monkeypatch.setattr(app_core, "fetch_dashscope_models", lambda key: {
        "llm": [], "embedding": [], "vision": [], "image": []})
    errors = []
    barrier = threading.Barrier(2)

    def worker():
        try:
            barrier.wait()
            app_core.refresh_model_lists("image")
        except Exception as e:  # noqa: BLE001 - 汇总线程内异常
            errors.append(e)

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(5)
    assert not errors
    on_disk = _read_lists(lists_env)
    assert on_disk["llm"] == ["qwen-max"]
    assert on_disk["embedding"] == ["emb"]
    assert on_disk["vision"] == ["vl"]
    assert on_disk["image"] == list(app_config.IMAGE_MODEL_CHOICES)
