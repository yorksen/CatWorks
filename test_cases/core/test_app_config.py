#!/usr/bin/env python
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
"""test_app_config.py — 应用统一配置（specs/设置与模型配置.md 中 app_config 相关部分）

覆盖验收标准：
- 非法 chunk_size / chunk_overlap_ratio / agent_max_turns 保存时被归一到合法档位
- retrieval_threshold 输入 1.5 保存后为 1.0，输入 -0.2 后为 0.0（hybrid_bm25_weight 同理）
- 配置写入为原子操作（tmp + replace），不产生损坏的 config.json
- 旧配置的 dashscope_api_key 在首次加载后迁移到新结构，旧字段不再使用
- local provider 下保存空 key，实际请求配置使用 EMPTY；dashscope base_url 固定
- get_dashscope_key 按分组取 key，缺省回退到对话组 key

纯前端条目（红框聚焦、spinning 状态、重建确认弹框）不在 pytest 覆盖范围。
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
    """直接落盘一份配置文件（绕过 save_config，模拟已有配置）。"""
    config_module.CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
    config_module.CONFIG_FILE.write_text(
        json.dumps(data, ensure_ascii=False), encoding="utf-8")


# ---- 档位归一：chunk_size / chunk_overlap_ratio / agent_max_turns ----

@pytest.mark.parametrize("valid", [250, 500, 1000, 2000])
def test_chunk_size_valid_choices_kept(config_module, valid):
    """合法 chunk_size 档位原样保留。"""
    assert config_module.save_config({"chunk_size": valid})["chunk_size"] == valid


@pytest.mark.parametrize("invalid", [0, 300, 999, "abc", None, -500])
def test_chunk_size_invalid_falls_back_to_default(config_module, invalid):
    """非法 chunk_size 保存时归一到默认档位。"""
    cfg = config_module.save_config({"chunk_size": invalid})
    assert cfg["chunk_size"] == config_module.DEFAULTS["chunk_size"]


@pytest.mark.parametrize("valid", [0.1, 0.2, 0.3])
def test_chunk_overlap_ratio_valid_choices_kept(config_module, valid):
    """合法 chunk_overlap_ratio 档位原样保留。"""
    cfg = config_module.save_config({"chunk_overlap_ratio": valid})
    assert cfg["chunk_overlap_ratio"] == valid


def test_chunk_overlap_ratio_accepts_percent_form(config_module):
    """前端传百分数形式（如 20）时按比例换算为 0.2。"""
    cfg = config_module.save_config({"chunk_overlap_ratio": 20})
    assert cfg["chunk_overlap_ratio"] == 0.2


@pytest.mark.parametrize("invalid", [0, 0.15, 0.5, "abc", None])
def test_chunk_overlap_ratio_invalid_falls_back_to_default(config_module, invalid):
    """非法 chunk_overlap_ratio 保存时归一到默认档位。"""
    cfg = config_module.save_config({"chunk_overlap_ratio": invalid})
    assert cfg["chunk_overlap_ratio"] == config_module.DEFAULTS["chunk_overlap_ratio"]


@pytest.mark.parametrize("valid", [25, 30, 55, 100])
def test_agent_max_turns_valid_choices_kept(config_module, valid):
    """合法 agent_max_turns 档位（25~100 步进 5）原样保留。"""
    cfg = config_module.save_config({"agent_max_turns": valid})
    assert cfg["agent_max_turns"] == valid


@pytest.mark.parametrize("invalid", [0, 24, 27, 101, "abc", None])
def test_agent_max_turns_invalid_falls_back_to_default(config_module, invalid):
    """非法 agent_max_turns 保存时归一到默认档位（默认 50）。"""
    cfg = config_module.save_config({"agent_max_turns": invalid})
    assert cfg["agent_max_turns"] == 50


# ---- 档位归一：llm_max_tokens ----

@pytest.mark.parametrize("valid", [4096, 8192, 16384, 32768, 65536, 131072])
def test_llm_max_tokens_valid_choices_kept(config_module, valid):
    """合法 llm_max_tokens 档位（4k~128k）原样保留。"""
    cfg = config_module.save_config({"llm_max_tokens": valid})
    assert cfg["llm_max_tokens"] == valid


@pytest.mark.parametrize("invalid", [0, 1024, 8000, 131073, "abc", None])
def test_llm_max_tokens_invalid_falls_back_to_default(config_module, invalid):
    """非法 llm_max_tokens 保存时归一到默认档位（默认 8192）。"""
    cfg = config_module.save_config({"llm_max_tokens": invalid})
    assert cfg["llm_max_tokens"] == config_module.DEFAULTS["llm_max_tokens"]


@pytest.mark.parametrize("value,expected", [(0, 8), (101, 8), ("abc", 8), (8, 8), (100, 100)])
def test_rebuild_max_workers_range(config_module, value, expected):
    """rebuild_max_workers 限定 1~100，越界/非法回退默认 8。"""
    cfg = config_module.save_config({"rebuild_max_workers": value})
    assert cfg["rebuild_max_workers"] == expected


# ---- 数值裁剪：retrieval_threshold / hybrid_bm25_weight ----

@pytest.mark.parametrize("value,expected", [(1.5, 1.0), (-0.2, 0.0), (0.5, 0.5), (0, 0.0), (1, 1.0)])
def test_retrieval_threshold_clipped_to_unit_interval(config_module, value, expected):
    """retrieval_threshold 保存时裁剪到 [0,1]（1.5→1.0，-0.2→0.0）。"""
    cfg = config_module.save_config({"retrieval_threshold": value})
    assert cfg["retrieval_threshold"] == expected


def test_retrieval_threshold_invalid_falls_back_to_default(config_module):
    """非法 retrieval_threshold 回退默认值。"""
    cfg = config_module.save_config({"retrieval_threshold": "abc"})
    assert cfg["retrieval_threshold"] == config_module.DEFAULTS["retrieval_threshold"]


@pytest.mark.parametrize("value,expected", [(2.0, 1.0), (-1, 0.0), (0.7, 0.7)])
def test_hybrid_bm25_weight_clipped_to_unit_interval(config_module, value, expected):
    """hybrid_bm25_weight 保存时裁剪到 [0,1]。"""
    cfg = config_module.save_config({"hybrid_bm25_weight": value})
    assert cfg["hybrid_bm25_weight"] == expected


# ---- provider 白名单与本地连接信息 ----

@pytest.mark.parametrize("key", ["llm_provider", "embedding_provider", "vision_provider"])
def test_invalid_provider_falls_back_to_dashscope(config_module, key):
    """非法 provider 取值归一到 dashscope。"""
    cfg = config_module.save_config({key: "openai"})
    assert cfg[key] == "dashscope"


def test_local_provider_kept(config_module):
    """local provider 合法保留。"""
    cfg = config_module.save_config({"llm_provider": "local"})
    assert cfg["llm_provider"] == "local"


def test_chunk_overlap_helper(config_module):
    """chunk_overlap() 按切片大小与比例计算实际字符数。"""
    config_module.save_config({"chunk_size": 1000, "chunk_overlap_ratio": 0.2})
    assert config_module.chunk_overlap() == 200


# ---- 旧版 dashscope_api_key 迁移 ----

def test_legacy_dashscope_key_migrated_to_all_categories(config_module):
    """旧配置的 dashscope_api_key 首次加载后迁移到三组新字段。"""
    _write_config(config_module, {"dashscope_api_key": "sk-old"})
    cfg = config_module.load_config(force=True)
    assert cfg["llm_dashscope_api_key"] == "sk-old"
    assert cfg["embedding_dashscope_api_key"] == "sk-old"
    assert cfg["vision_dashscope_api_key"] == "sk-old"


def test_legacy_key_does_not_override_existing_new_keys(config_module):
    """已设置的新分组 key 不被旧字段覆盖，旧字段仅回填未设置项。"""
    _write_config(config_module, {
        "dashscope_api_key": "sk-old",
        "llm_dashscope_api_key": "sk-new",
    })
    cfg = config_module.load_config(force=True)
    assert cfg["llm_dashscope_api_key"] == "sk-new"
    assert cfg["embedding_dashscope_api_key"] == "sk-old"


def test_legacy_key_field_not_in_effective_config(config_module):
    """迁移后的生效配置不再包含旧字段 dashscope_api_key。"""
    _write_config(config_module, {"dashscope_api_key": "sk-old"})
    cfg = config_module.load_config(force=True)
    assert "dashscope_api_key" not in cfg


# ---- 环境变量播种 ----

def test_env_seeds_config_on_first_load(config_module, monkeypatch):
    """配置文件不存在时，环境变量播种三类 DashScope key 与 Tavily key。"""
    monkeypatch.setenv("DASHSCOPE_API_KEY", "sk-env")
    monkeypatch.setenv("TAVILY_API_KEY", "tv-env")
    cfg = config_module.load_config(force=True)
    assert cfg["llm_dashscope_api_key"] == "sk-env"
    assert cfg["embedding_dashscope_api_key"] == "sk-env"
    assert cfg["vision_dashscope_api_key"] == "sk-env"
    assert cfg["tavily_api_key"] == "tv-env"


# ---- 原子写与持久化 ----

def test_save_config_is_atomic_and_leaves_no_tmp(config_module):
    """写入采用 tmp + replace 原子操作，保存后无临时文件残留且内容可读。"""
    cfg = config_module.save_config({"llm_model": "qwen-test"})
    assert config_module.CONFIG_FILE.exists()
    tmp_file = config_module.CONFIG_FILE.with_suffix(".json.tmp")
    assert not tmp_file.exists()
    on_disk = json.loads(config_module.CONFIG_FILE.read_text(encoding="utf-8"))
    assert on_disk["llm_model"] == "qwen-test"
    assert cfg["llm_model"] == "qwen-test"


def test_save_config_creates_parent_dirs(config_module):
    """Workspace 目录不存在时保存自动创建父目录。"""
    assert not config_module.CONFIG_FILE.parent.exists()
    config_module.save_config({"llm_model": "qwen-test"})
    assert config_module.CONFIG_FILE.exists()


def test_save_config_merges_partial_update(config_module):
    """部分保存只更新指定项，其余配置保持。"""
    config_module.save_config({"llm_model": "qwen-a"})
    cfg = config_module.save_config({"embedding_model": "emb-b"})
    assert cfg["llm_model"] == "qwen-a"
    assert cfg["embedding_model"] == "emb-b"


# ---- 模型名按提供方分别保存 ----

def test_models_isolated_between_providers(config_module):
    """DashScope 与本地（OpenAI 兼容）各自保存模型名，切换提供方互不覆盖。"""
    cfg = config_module.save_config({
        "llm_provider": "local", "llm_model": "qwen3:35b",
        "llm_model_dashscope": "qwen-max", "llm_model_local": "qwen3:35b",
        "embedding_provider": "dashscope",
        "embedding_model": "text-embedding-v4",
        "embedding_model_dashscope": "text-embedding-v4",
        "embedding_model_local": "bge-m3",
        "vision_provider": "dashscope",
        "vision_model": "qwen3-vl-plus",
        "vision_model_dashscope": "qwen3-vl-plus",
        "vision_model_local": "qwen3-vl:2b",
    })
    assert cfg["llm_model"] == "qwen3:35b"            # 生效值 = 当前提供方
    assert cfg["llm_model_dashscope"] == "qwen-max"
    assert cfg["llm_model_local"] == "qwen3:35b"
    assert cfg["embedding_model"] == "text-embedding-v4"
    assert cfg["embedding_model_local"] == "bge-m3"
    assert cfg["vision_model_local"] == "qwen3-vl:2b"

    # 只切换提供方：生效值取新提供方的槽位，另一方配置原样保留
    cfg = config_module.save_config({"llm_provider": "dashscope"})
    assert cfg["llm_model"] == "qwen-max"
    assert cfg["llm_model_local"] == "qwen3:35b"
    cfg = config_module.save_config({"llm_provider": "local"})
    assert cfg["llm_model"] == "qwen3:35b"


def test_legacy_single_model_migrates_to_active_provider(config_module):
    """旧配置只有 llm_model：按当时的提供方归位，另一提供方回退默认。"""
    _write_config(config_module, {
        "llm_provider": "local", "llm_model": "qwen3.6:35b",
        "embedding_provider": "dashscope", "embedding_model": "text-embedding-v4",
    })
    cfg = config_module.load_config(force=True)
    assert cfg["llm_model_local"] == "qwen3.6:35b"
    assert cfg["llm_model_dashscope"] == config_module.DEFAULTS["llm_model"]
    assert cfg["llm_model"] == "qwen3.6:35b"
    # 切回 DashScope 不会沿用本地模型名（设置页不再显示成「自定义」）
    cfg = config_module.save_config({"llm_provider": "dashscope"})
    assert cfg["llm_model"] == config_module.DEFAULTS["llm_model"]
    assert cfg["llm_model_local"] == "qwen3.6:35b"


def test_load_config_tolerates_corrupted_file(config_module):
    """config.json 损坏时回退默认配置，不抛异常。"""
    _write_config(config_module, {})
    config_module.CONFIG_FILE.write_text("{损坏", encoding="utf-8")
    cfg = config_module.load_config(force=True)
    assert cfg["llm_model"] == config_module.DEFAULTS["llm_model"]


def test_default_llm_model_in_choices(config_module):
    """默认大模型为 deepseek-v4.1-flash，且必须出现在设置页下拉候选中。"""
    assert config_module.DEFAULTS["llm_model"] == "deepseek-v4.1-flash"
    assert config_module.DEFAULTS["llm_model"] in config_module.LLM_MODEL_CHOICES


# ---- get_dashscope_key 分组与回退（app_core）----

def test_get_dashscope_key_by_category(config_module):
    """get_dashscope_key 按分组返回对应 key。"""
    from sources.core import app_core

    config_module.save_config({
        "llm_dashscope_api_key": "sk-llm",
        "embedding_dashscope_api_key": "sk-emb",
        "vision_dashscope_api_key": "sk-vis",
    })
    assert app_core.get_dashscope_key("llm") == "sk-llm"
    assert app_core.get_dashscope_key("embedding") == "sk-emb"
    assert app_core.get_dashscope_key("vision") == "sk-vis"


def test_get_dashscope_key_fallback_to_llm_group(config_module):
    """未指定分组时回退到对话组 key（首个非空分组）。"""
    from sources.core import app_core

    config_module.save_config({"llm_dashscope_api_key": "sk-llm"})
    assert app_core.get_dashscope_key() == "sk-llm"
    config_module.save_config({"llm_dashscope_api_key": "",
                               "embedding_dashscope_api_key": "sk-emb"})
    assert app_core.get_dashscope_key() == "sk-emb"


def test_get_dashscope_key_empty_when_all_unset(config_module):
    """三组 key 均为空时返回空字符串。"""
    from sources.core import app_core

    config_module.load_config(force=True)
    assert app_core.get_dashscope_key() == ""


# ---- LLM 连接配置：EMPTY 回退与 dashscope 固定端点（app_core）----

def test_llm_config_local_empty_key_becomes_empty(config_module):
    """local provider 下保存空 key，实际请求配置使用 EMPTY。"""
    from sources.core import app_core

    config_module.save_config({
        "llm_provider": "local",
        "llm_model": "qwen-local",
        "llm_local_base_url": "http://127.0.0.1:11434/v1",
        "llm_local_api_key": "",
    })
    lc = app_core.get_llm_config()
    assert lc["provider"] == "local"
    assert lc["api_key"] == "EMPTY"
    assert lc["base_url"] == "http://127.0.0.1:11434/v1"
    assert lc["model"] == "qwen-local"


def test_llm_config_dashscope_fixed_base_url(config_module):
    """dashscope provider 的 base_url 固定为 compatible-mode/v1。"""
    from sources.core import app_core

    config_module.save_config({
        "llm_provider": "dashscope",
        "llm_dashscope_api_key": "sk-x",
        "llm_model": "qwen-max",
    })
    lc = app_core.get_llm_config()
    assert lc["provider"] == "dashscope"
    assert lc["base_url"] == "https://dashscope.aliyuncs.com/compatible-mode/v1"
    assert lc["api_key"] == "sk-x"


def test_embedding_config_local_empty_key_becomes_empty(config_module):
    """embedding 的 local provider 空 key 同样回退 EMPTY。"""
    from sources.core import app_core

    config_module.save_config({
        "embedding_provider": "local",
        "embedding_local_base_url": "http://127.0.0.1:11434/v1",
        "embedding_local_api_key": "",
    })
    ec = app_core.get_embedding_config()
    assert ec["provider"] == "local"
    assert ec["api_key"] == "EMPTY"


def test_vision_config_local_empty_key_becomes_empty(config_module):
    """vision 的 local provider 空 key 同样回退 EMPTY。"""
    from sources.core import app_core

    config_module.save_config({
        "vision_provider": "local",
        "vision_local_base_url": "http://127.0.0.1:11434/v1",
        "vision_local_api_key": "",
    })
    vc = app_core.get_vision_config()
    assert vc["provider"] == "local"
    assert vc["api_key"] == "EMPTY"


# ---- 历史对话压缩最长等待时间（agent_compaction_timeout_min）----

@pytest.mark.parametrize("valid", [5, 10, 15, 20, 25, 30])
def test_compaction_timeout_valid_choices_kept(config_module, valid):
    """合法档位原样保留。"""
    cfg = config_module.save_config({"agent_compaction_timeout_min": valid})
    assert cfg["agent_compaction_timeout_min"] == valid


@pytest.mark.parametrize("invalid", [0, 6, 31, 60, "abc", None, -5])
def test_compaction_timeout_invalid_falls_back(config_module, invalid):
    """非档位值（含 0、非整档、超范围、非数字）回退默认 5 分钟。"""
    cfg = config_module.save_config({"agent_compaction_timeout_min": invalid})
    assert cfg["agent_compaction_timeout_min"] == 5


def test_compaction_timeout_default_is_five(config_module):
    """新装 / 旧配置无该字段时默认 5 分钟，且档位常量与设置页下拉一致。"""
    assert config_module.DEFAULTS["agent_compaction_timeout_min"] == 5
    assert config_module.AGENT_COMPACTION_TIMEOUT_CHOICES == (5, 10, 15, 20, 25, 30)
    cfg = config_module.save_config({})
    assert cfg["agent_compaction_timeout_min"] == 5


@pytest.mark.parametrize("value,expected", [(20, 20), (60, 60), (0, 30), (999, 30)])
def test_memory_idle_delay_whitelist(config_module, value, expected):
    """记忆累积延迟时间仅接受 20/30/40/50/60，非法值回退 30。"""
    cfg = config_module.save_config({"memory_idle_delay": value})
    assert cfg["memory_idle_delay"] == expected


@pytest.mark.parametrize("value,expected", [(60, 60), (300, 300), (0, 120), (90, 120)])
def test_memory_min_interval_whitelist(config_module, value, expected):
    """记忆累积最小间隔仅接受 60/120/180/240/300，非法值回退 120。"""
    cfg = config_module.save_config({"memory_min_interval": value})
    assert cfg["memory_min_interval"] == expected
