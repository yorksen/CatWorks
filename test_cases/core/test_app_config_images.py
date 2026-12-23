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
"""图像生成配置项测试（specs/图像生成模型配置.md 中 app_config 相关部分）。

覆盖验收标准：
- AC-3：首次启动 / 旧配置缺 `image_model` 时默认为 `qwen-image-3.0-pro`；
  清空 `image_model` 允许保存（表示未启用），不报错；
- AC-2：`image_provider` 传入 `local` 或任意非法值一律归一为 `dashscope`；
- AC-5：图像 key 留空即未设置，`get_dashscope_key("image")` 不回退 LLM key；
- AC-14：四个图像配置项保存后可从 config.json 正确回读；
- 环境变量 `DASHSCOPE_API_KEY` 播种四类 key（含图像）；
- 旧版单一 `dashscope_api_key` 迁移时同时回填图像 key；
- 模型名去空白、超长截断到 100 字符。

纯前端条目（红框聚焦、旋转态、恢复默认按钮）不在 pytest 覆盖范围。
"""

import json

import pytest

from sources.core import app_config


@pytest.fixture()
def config_module(tmp_path, monkeypatch):
    """把配置文件重定向到临时目录并重置缓存，保证用例间隔离。"""
    for var in ("DASHSCOPE_API_KEY", "TAVILY_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(app_config, "CONFIG_FILE",
                        tmp_path / "Workspace" / "config.json")
    monkeypatch.setattr(app_config, "_config", None)
    return app_config


def _write_config(config_module, data: dict):
    config_module.CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
    config_module.CONFIG_FILE.write_text(
        json.dumps(data, ensure_ascii=False), encoding="utf-8")


# ---- 默认值 ----

def test_default_image_fields(config_module):
    """AC-3：无配置文件时图像模型默认为 qwen-image-3.0-pro，图生图模型同款默认。"""
    cfg = config_module.load_config(force=True)
    assert cfg["image_provider"] == "dashscope"
    assert cfg["image_model"] == "qwen-image-3.0-pro"
    assert cfg["image_edit_model"] == "qwen-image-3.0-pro"
    assert cfg["image_dashscope_api_key"] == ""


def test_legacy_config_without_image_model_gets_default(config_module):
    """AC-3：旧配置无 image_model / image_edit_model 时读取补默认值。"""
    _write_config(config_module, {"llm_model": "qwen-max"})
    cfg = config_module.load_config(force=True)
    assert cfg["image_model"] == "qwen-image-3.0-pro"
    assert cfg["image_edit_model"] == "qwen-image-3.0-pro"
    assert cfg["image_provider"] == "dashscope"


def test_empty_image_model_allowed(config_module):
    """AC-3：清空 image_model 后保存成功且值为空（表示未启用）。"""
    cfg = config_module.save_config({"image_model": ""})
    assert cfg["image_model"] == ""
    on_disk = json.loads(config_module.CONFIG_FILE.read_text(encoding="utf-8"))
    assert on_disk["image_model"] == ""


# ---- 提供方归一 ----

@pytest.mark.parametrize("value,expected", [
    ("dashscope", "dashscope"),
    ("comfyui", "comfyui"),
    ("local", "dashscope"),
    ("openai", "dashscope"),
    ("", "dashscope"),
    (None, "dashscope"),
    (123, "dashscope"),
])
def test_image_provider_validated(config_module, value, expected):
    """image_provider 仅接受 dashscope / comfyui，其余归一为 dashscope。"""
    cfg = config_module.save_config({"image_provider": value})
    assert cfg["image_provider"] == expected


def test_comfy_config_defaults_and_roundtrip(config_module):
    """ComfyUI 地址与模板 ID 的默认值、去尾斜杠与非法 ID 归一。"""
    cfg = config_module.load_config(force=True)
    assert cfg["image_comfy_base_url"] == "http://127.0.0.1:8188"
    assert cfg["image_comfy_template_t2i"] == "minimax_h3_image_t2i"
    assert cfg["image_comfy_template_i2i"] == "minimax_h3_image_edit"

    saved = config_module.save_config({
        "image_provider": "comfyui",
        "image_comfy_base_url": "http://192.168.1.10:8188/",
        "image_comfy_template_t2i": "my tpl",
        "image_comfy_template_i2i": "my_edit",
    })
    assert saved["image_provider"] == "comfyui"
    assert saved["image_comfy_base_url"] == "http://192.168.1.10:8188"
    assert saved["image_comfy_template_t2i"] == "minimax_h3_image_t2i"
    assert saved["image_comfy_template_i2i"] == "my_edit"


# ---- 保存与回读 ----

def test_image_fields_roundtrip(config_module):
    """AC-14：四个图像配置项保存后可从 config.json 正确回读。"""
    saved = config_module.save_config({
        "image_provider": "dashscope",
        "image_model": "wan2.7-image-pro",
        "image_edit_model": "qwen-image-3.0",
        "image_dashscope_api_key": "sk-img",
    })
    assert saved["image_model"] == "wan2.7-image-pro"
    assert saved["image_edit_model"] == "qwen-image-3.0"
    app_config._config = None
    loaded = config_module.load_config(force=True)
    assert loaded["image_model"] == "wan2.7-image-pro"
    assert loaded["image_edit_model"] == "qwen-image-3.0"
    assert loaded["image_dashscope_api_key"] == "sk-img"


def test_image_model_trimmed_and_truncated(config_module):
    """模型名去空白并截断到 100 字符；编辑模型同样处理。"""
    cfg = config_module.save_config({
        "image_model": "  " + "m" * 120 + "  ",
        "image_edit_model": "  edit-model  ",
    })
    assert len(cfg["image_model"]) == 100
    assert cfg["image_edit_model"] == "edit-model"


def test_image_edit_model_empty_kept(config_module):
    """AC-19：图生图模型留空保持为空（表示未设置，不回退 image_model）。"""
    cfg = config_module.save_config({"image_edit_model": "   "})
    assert cfg["image_edit_model"] == ""


# ---- 环境变量与旧字段迁移 ----

def test_env_seeds_image_key(config_module, monkeypatch):
    """环境变量 DASHSCOPE_API_KEY 同时播种图像 key。"""
    monkeypatch.setenv("DASHSCOPE_API_KEY", "sk-env")
    cfg = config_module.load_config(force=True)
    assert cfg["image_dashscope_api_key"] == "sk-env"


def test_legacy_key_migrates_to_image_key(config_module):
    """旧版 dashscope_api_key 迁移时回填图像 key。"""
    _write_config(config_module, {"dashscope_api_key": "sk-old"})
    cfg = config_module.load_config(force=True)
    assert cfg["image_dashscope_api_key"] == "sk-old"


def test_image_key_not_overridden_by_legacy(config_module):
    """已设置的图像 key 不被旧字段覆盖。"""
    _write_config(config_module, {
        "dashscope_api_key": "sk-old",
        "image_dashscope_api_key": "sk-new",
    })
    cfg = config_module.load_config(force=True)
    assert cfg["image_dashscope_api_key"] == "sk-new"


# ---- get_dashscope_key("image") 独立存储（AC-20）----

def test_get_dashscope_key_image_empty_no_fallback(config_module):
    """图像 key 留空即未设置，不回退大模型 key。"""
    from sources.core import app_core

    config_module.save_config({"llm_dashscope_api_key": "sk-llm",
                               "image_dashscope_api_key": ""})
    assert app_core.get_dashscope_key("image") == ""


def test_get_dashscope_key_image_own_key(config_module):
    """图像分组配置了独立 key 时使用自身 key。"""
    from sources.core import app_core

    config_module.save_config({"llm_dashscope_api_key": "sk-llm",
                               "image_dashscope_api_key": "sk-img"})
    assert app_core.get_dashscope_key("image") == "sk-img"


# ---- get_image_config 结构 ----

def test_get_image_config_shape(config_module):
    """get_image_config 返回 provider/model/edit_model/api_key/timeout 与 comfy 字段；
    编辑模型留空即未设置（AC-19），超时默认 300 秒（AC-22）。"""
    from sources.core import app_core

    config_module.save_config({"image_model": "qwen-image-3.0-pro",
                               "image_edit_model": "",
                               "image_dashscope_api_key": "sk-img"})
    cfg = app_core.get_image_config()
    assert cfg == {"provider": "dashscope", "model": "qwen-image-3.0-pro",
                   "edit_model": "", "api_key": "sk-img",
                   "gen_timeout": 300, "edit_timeout": 300,
                   "comfy_base_url": "http://127.0.0.1:8188",
                   "comfy_template_t2i": "minimax_h3_image_t2i",
                   "comfy_template_i2i": "minimax_h3_image_edit",
                   "comfy_enable_pe": False,
                   "color_style": "natural"}


def test_image_timeout_defaults_and_choices(config_module):
    """文生图/图生图超时默认 300 秒，仅接受 5/10/15/20/25/30 分钟档位（AC-22）。"""
    from sources.core import app_config

    cfg = config_module.load_config(force=True)
    assert cfg["image_gen_timeout"] == 300
    assert cfg["image_edit_timeout"] == 300
    assert app_config.IMAGE_TIMEOUT_CHOICES == (300, 600, 900, 1200, 1500, 1800)
    # 合法档位
    saved = config_module.save_config({"image_gen_timeout": 900, "image_edit_timeout": 1800})
    assert saved["image_gen_timeout"] == 900
    assert saved["image_edit_timeout"] == 1800
    # 非法值回退默认
    saved = config_module.save_config({"image_gen_timeout": 123, "image_edit_timeout": "abc"})
    assert saved["image_gen_timeout"] == 300
    assert saved["image_edit_timeout"] == 300


def test_comfy_pe_and_timeouts_defaults(config_module):
    """ComfyUI PE 默认关闭；两组超时默认 300 且独立保存。"""
    cfg = config_module.load_config(force=True)
    assert cfg["image_comfy_enable_pe"] is False
    assert cfg["image_comfy_gen_timeout"] == 300
    assert cfg["image_comfy_edit_timeout"] == 300

    saved = config_module.save_config({
        "image_comfy_enable_pe": True,
        "image_comfy_gen_timeout": 900,
        "image_comfy_edit_timeout": 1800,
    })
    assert saved["image_comfy_enable_pe"] is True
    assert saved["image_comfy_gen_timeout"] == 900
    assert saved["image_comfy_edit_timeout"] == 1800
    # 非法档位回退默认，且不影响 DashScope 组
    saved = config_module.save_config({
        "image_comfy_gen_timeout": 123,
        "image_comfy_edit_timeout": "abc",
    })
    assert saved["image_comfy_gen_timeout"] == 300
    assert saved["image_comfy_edit_timeout"] == 300
    assert saved["image_gen_timeout"] == 300


def test_get_image_config_timeouts_follow_provider(config_module):
    """运行时按 provider 取对应的一组超时。"""
    from sources.core import app_core

    config_module.save_config({
        "image_provider": "comfyui",
        "image_gen_timeout": 600,
        "image_edit_timeout": 900,
        "image_comfy_gen_timeout": 1200,
        "image_comfy_edit_timeout": 1500,
        "image_comfy_enable_pe": True,
    })
    cfg = app_core.get_image_config()
    assert cfg["provider"] == "comfyui"
    assert cfg["gen_timeout"] == 1200
    assert cfg["edit_timeout"] == 1500
    assert cfg["comfy_enable_pe"] is True

    config_module.save_config({"image_provider": "dashscope"})
    cfg = app_core.get_image_config()
    assert cfg["gen_timeout"] == 600
    assert cfg["edit_timeout"] == 900


def test_get_image_config_edit_model_independent(config_module):
    """图生图模型可独立于文生图模型设置（AC-19）。"""
    from sources.core import app_core

    config_module.save_config({"image_model": "qwen-image-3.0-pro",
                               "image_edit_model": "wan2.7-image-pro",
                               "image_dashscope_api_key": "sk-img"})
    cfg = app_core.get_image_config()
    assert cfg["model"] == "qwen-image-3.0-pro"
    assert cfg["edit_model"] == "wan2.7-image-pro"


def test_get_image_config_api_key_no_fallback(config_module):
    """图像 key 留空时 api_key 为空，不复用大模型 key（AC-20）。"""
    from sources.core import app_core

    config_module.save_config({"image_model": "qwen-image-3.0-pro",
                               "image_dashscope_api_key": "",
                               "llm_dashscope_api_key": "sk-llm"})
    assert app_core.get_image_config()["api_key"] == ""


def test_get_image_config_reads_latest_each_call(config_module):
    """每次调用都读最新快照（无进程级缓存，支持配置热生效）。"""
    from sources.core import app_core

    config_module.save_config({"image_model": "qwen-image-3.0-pro"})
    assert app_core.get_image_config()["model"] == "qwen-image-3.0-pro"
    config_module.save_config({"image_model": "wan2.7-image-pro"})
    assert app_core.get_image_config()["model"] == "wan2.7-image-pro"


def test_builtin_image_choices_include_default(config_module):
    """内置图像候选包含默认模型（设置页下拉非空，AC-8/AC-10 兜底）。"""
    assert "qwen-image-3.0-pro" in app_config.IMAGE_MODEL_CHOICES
    assert len(app_config.IMAGE_MODEL_CHOICES) >= 3
