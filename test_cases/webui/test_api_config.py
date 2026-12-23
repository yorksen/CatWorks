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
"""webui.api_config 接口契约测试。

覆盖 specs/设置与模型配置.md 的验收标准：
- GET /api/config 返回配置、模型 choices、版本、局域网 IP
- POST /api/config 保存配置并热生效（refresh_clients、embedding_changed、rebind）
- POST /api/models/refresh 按 category 刷新模型列表
- 非法 chunk_size / chunk_overlap_ratio / agent_max_turns / llm_max_tokens 值保存时被归一
- retrieval_threshold 越界 clip 到 [0,1]
"""

import json

import pytest

from sources.webui import api_config as mod


class Handler(mod.ConfigApiMixin):
    """最小 Handler 替身。"""

    def __init__(self, path="/"):
        self.path = path
        self.responses = []

    def _send_json(self, obj, status=200):
        self.responses.append((obj, status))


@pytest.fixture()
def cfg_mocks(monkeypatch, tmp_path):
    """mock app_config / app_core / react_agent / network 的依赖。"""
    saved_configs = []
    fake_config = {
        "llm_dashscope_api_key": "sk-old",
        "embedding_dashscope_api_key": "sk-old",
        "vision_dashscope_api_key": "sk-old",
        "tavily_api_key": "",
        "chunk_size": 500,
        "chunk_overlap_ratio": 0.1,
        "llm_model": "qwen-max",
        "embedding_model": "text-embedding-v1",
        "rebuild_max_workers": 4,
        "agent_max_turns": 50,
        "agent_compaction_timeout_min": 5,
        "llm_max_tokens": 8192,
        "llm_provider": "dashscope",
        "llm_local_base_url": "",
        "llm_local_api_key": "",
        "embedding_provider": "dashscope",
        "embedding_local_base_url": "",
        "embedding_local_api_key": "",
        "vision_provider": "dashscope",
        "vision_model": "qwen3-vl-plus",
        "vision_local_base_url": "",
        "vision_local_api_key": "",
        "system_prompt": "",
        "agents_md_enabled": False,
        "memory_enabled": False,
        "memory_auto_enabled": False,
        "oss_access_key_id": "ak-old",
        "oss_access_key_secret": "sk-secret-old",
        "oss_bucket": "bucket-old",
        "oss_endpoint": "oss-cn-hangzhou.aliyuncs.com",
        "expose_network": False,
        "retrieval_threshold": 0.3,
        "hybrid_bm25_weight": 0.5,
    }

    def fake_load_config(force=False):
        return dict(fake_config)

    def fake_save_config(partial):
        merged = {**fake_config, **partial}
        # 模拟 app_config._coerce 的归一化逻辑
        if merged["chunk_size"] not in (250, 500, 1000, 2000):
            merged["chunk_size"] = 500
        if merged["chunk_overlap_ratio"] not in (0.1, 0.2, 0.3):
            merged["chunk_overlap_ratio"] = 0.1
        # OSS Bucket/Endpoint 留空回退默认（与 app_config._coerce 一致）
        if not merged.get("oss_bucket"):
            merged["oss_bucket"] = "cat-workshop-media"
        if not merged.get("oss_endpoint"):
            merged["oss_endpoint"] = "oss-cn-beijing.aliyuncs.com"
        if merged["agent_max_turns"] not in tuple(range(25, 101, 5)):
            merged["agent_max_turns"] = 50
        if merged.get("agent_compaction_timeout_min") not in (5, 10, 15, 20, 25, 30):
            merged["agent_compaction_timeout_min"] = 5
        if merged["llm_max_tokens"] not in (4096, 8192, 16384, 32768, 65536, 131072):
            merged["llm_max_tokens"] = 8192
        merged["retrieval_threshold"] = max(0.0, min(1.0, float(merged["retrieval_threshold"])))
        merged["hybrid_bm25_weight"] = max(0.0, min(1.0, float(merged["hybrid_bm25_weight"])))
        saved_configs.append(merged)
        fake_config.update(merged)
        return merged

    def fake_refresh_model_lists(category=None):
        if category == "llm":
            return True, "已从 DashScope 获取 5 个LLM模型", {"llm": ["qwen-max"]}, True
        return True, "已从 DashScope 获取 10 个可用模型", {
            "llm": ["qwen-max"], "embedding": ["text-embedding-v1"], "vision": ["qwen3-vl-plus"]
        }, True

    monkeypatch.setattr(mod.app_config, "load_config", fake_load_config)
    monkeypatch.setattr(mod.app_config, "save_config", fake_save_config)
    monkeypatch.setattr(mod.app_core, "load_model_lists", lambda: {"llm": [], "embedding": [], "vision": []})
    monkeypatch.setattr(mod.app_core, "refresh_model_lists", fake_refresh_model_lists)
    monkeypatch.setattr(mod.react_agent, "refresh_clients", lambda: None)
    monkeypatch.setattr(mod, "_lan_ip", lambda: "192.168.1.100")
    monkeypatch.setattr(mod, "_schedule_rebind", lambda host: None)
    return {"saved": saved_configs, "config": fake_config}


def test_post_config_keeps_both_providers_models(cfg_mocks):
    """保存时两种提供方的模型名都要落库，生效值跟随当前提供方。"""
    h = Handler("/api/config")
    body = json.dumps({
        "llm_provider": "local", "llm_model": "qwen3:35b",
        "llm_model_dashscope": "qwen-max", "llm_model_local": "qwen3:35b",
    }).encode("utf-8")
    assert h._route_post_config("/api/config", body) is True
    saved = cfg_mocks["saved"][-1]
    assert saved["llm_model_dashscope"] == "qwen-max"
    assert saved["llm_model_local"] == "qwen3:35b"
    assert saved["llm_model"] == "qwen3:35b"


# ---- GET /api/config ----

def test_get_config_returns_all_fields(cfg_mocks):
    """GET /api/config 返回完整配置、choices、版本与局域网 IP。"""
    h = Handler("/api/config")
    assert h._route_get_config("/api/config") is True
    obj, status = h.responses[-1]
    assert status == 200
    cfg = obj["config"]
    assert cfg["chunk_size"] == 500
    assert cfg["agent_max_turns"] == 50
    assert cfg["llm_max_tokens"] == 8192
    assert cfg["retrieval_threshold"] == 0.3
    assert cfg["agents_md_enabled"] is False
    assert cfg["memory_enabled"] is False
    assert cfg["memory_auto_enabled"] is False
    assert obj["version"] == mod.APP_VERSION
    assert obj["lan_ip"] == "192.168.1.100"
    assert "chunk_size_choices" in obj
    assert "agent_max_turns_choices" in obj
    assert "llm_max_tokens_choices" in obj
    assert "llm_model_choices" in obj


def test_get_config_exposes_per_provider_models(cfg_mocks):
    """GET /api/config 同时返回两种提供方各自保存的模型名。"""
    cfg_mocks["config"].update({
        "llm_model_dashscope": "qwen-max", "llm_model_local": "qwen3:35b",
    })
    h = Handler("/api/config")
    assert h._route_get_config("/api/config") is True
    cfg = h.responses[-1][0]["config"]
    assert cfg["llm_model_dashscope"] == "qwen-max"
    assert cfg["llm_model_local"] == "qwen3:35b"
    assert cfg["embedding_model_dashscope"] == ""
    assert cfg["vision_model_local"] == ""


def test_get_config_unknown_path_not_handled(cfg_mocks):
    """非 /api/config 的 GET 路径返回 False。"""
    h = Handler("/api/other")
    assert h._route_get_config("/api/other") is False
    assert h.responses == []


# ---- POST /api/config 保存与归一化 ----

def test_get_config_exposes_compaction_timeout(cfg_mocks):
    """GET /api/config 返回历史对话压缩最长等待时间及其档位。"""
    h = Handler("/api/config")
    assert h._route_get_config("/api/config") is True
    obj = h.responses[-1][0]
    assert obj["config"]["agent_compaction_timeout_min"] == 5
    assert obj["agent_compaction_timeout_choices"] == [5, 10, 15, 20, 25, 30]


def test_post_config_saves_compaction_timeout(cfg_mocks):
    h = Handler()
    body = json.dumps({"agent_compaction_timeout_min": 15}).encode("utf-8")
    assert h._route_post_config("/api/config", body) is True
    obj, status = h.responses[-1]
    assert status == 200
    assert obj["config"]["agent_compaction_timeout_min"] == 15
    assert cfg_mocks["saved"][-1]["agent_compaction_timeout_min"] == 15


def test_post_config_normalizes_invalid_compaction_timeout(cfg_mocks):
    """非法档位（7 分钟）保存时归一到默认 5 分钟。"""
    h = Handler()
    body = json.dumps({"agent_compaction_timeout_min": 7}).encode("utf-8")
    assert h._route_post_config("/api/config", body) is True
    assert h.responses[-1][0]["config"]["agent_compaction_timeout_min"] == 5


def test_post_config_saves_and_returns(cfg_mocks):
    """POST /api/config 保存配置并返回 ok/applied/embedding_changed/rebind。"""
    h = Handler()
    body = json.dumps({"chunk_size": 1000, "agent_max_turns": 50,
                       "llm_max_tokens": 16384}).encode("utf-8")
    assert h._route_post_config("/api/config", body) is True
    obj, status = h.responses[-1]
    assert status == 200
    assert obj["ok"] is True
    assert obj["applied"] is True
    assert obj["config"]["chunk_size"] == 1000
    assert obj["config"]["agent_max_turns"] == 50
    assert obj["config"]["llm_max_tokens"] == 16384


def test_post_config_normalizes_invalid_chunk_size(cfg_mocks):
    """非法 chunk_size 保存时被归一到合法档位（500）。"""
    h = Handler()
    body = json.dumps({"chunk_size": 300}).encode("utf-8")
    h._route_post_config("/api/config", body)
    assert h.responses[-1][0]["config"]["chunk_size"] == 500


def test_post_config_normalizes_invalid_overlap(cfg_mocks):
    """非法 chunk_overlap_ratio 保存时被归一到合法档位（0.1）。"""
    h = Handler()
    body = json.dumps({"chunk_overlap_ratio": 0.5}).encode("utf-8")
    h._route_post_config("/api/config", body)
    assert h.responses[-1][0]["config"]["chunk_overlap_ratio"] == 0.1


def test_post_config_normalizes_invalid_agent_turns(cfg_mocks):
    """非法 agent_max_turns 保存时被归一到合法档位（50）。"""
    h = Handler()
    body = json.dumps({"agent_max_turns": 33}).encode("utf-8")
    h._route_post_config("/api/config", body)
    assert h.responses[-1][0]["config"]["agent_max_turns"] == 50


def test_post_config_normalizes_invalid_llm_max_tokens(cfg_mocks):
    """非法 llm_max_tokens 保存时被归一到默认档位（8192）。"""
    h = Handler()
    body = json.dumps({"llm_max_tokens": 8000}).encode("utf-8")
    h._route_post_config("/api/config", body)
    assert h.responses[-1][0]["config"]["llm_max_tokens"] == 8192


def test_post_config_agents_md_partial_update(cfg_mocks):
    """agents_md_enabled：未传沿用旧值，显式 false 正确关闭。"""
    h = Handler()
    h._route_post_config("/api/config",
                         json.dumps({"agents_md_enabled": True}).encode("utf-8"))
    assert cfg_mocks["saved"][-1]["agents_md_enabled"] is True
    # 未携带该字段：沿用当前值（True）
    h2 = Handler()
    h2._route_post_config("/api/config", json.dumps({"chunk_size": 1000}).encode("utf-8"))
    assert cfg_mocks["saved"][-1]["agents_md_enabled"] is True
    # 显式关闭
    h3 = Handler()
    h3._route_post_config("/api/config",
                          json.dumps({"agents_md_enabled": False}).encode("utf-8"))
    assert cfg_mocks["saved"][-1]["agents_md_enabled"] is False


def test_post_config_memory_partial_update(cfg_mocks):
    """两个记忆开关默认关闭，保存与缺省沿用语义正确。"""
    h = Handler()
    h._route_post_config("/api/config", json.dumps({
        "memory_enabled": True, "memory_auto_enabled": True,
    }).encode("utf-8"))
    saved = cfg_mocks["saved"][-1]
    assert saved["memory_enabled"] is True
    assert saved["memory_auto_enabled"] is True
    assert h.responses[-1][0]["config"]["memory_enabled"] is True

    h2 = Handler()
    h2._route_post_config("/api/config", json.dumps({"chunk_size": 1000}).encode("utf-8"))
    assert cfg_mocks["saved"][-1]["memory_enabled"] is True
    assert cfg_mocks["saved"][-1]["memory_auto_enabled"] is True

    h3 = Handler()
    h3._route_post_config("/api/config", json.dumps({
        "memory_enabled": False, "memory_auto_enabled": False,
    }).encode("utf-8"))
    assert cfg_mocks["saved"][-1]["memory_enabled"] is False
    assert cfg_mocks["saved"][-1]["memory_auto_enabled"] is False


def test_post_config_partial_update_keeps_other_fields(cfg_mocks):
    """只提交部分字段时不误清其他配置：未提交的 Key / 模型沿用旧值。"""
    h = Handler()
    body = json.dumps({"oss_access_key_id": "", "oss_access_key_secret": "",
                       "oss_bucket": "", "oss_endpoint": ""}).encode("utf-8")
    h._route_post_config("/api/config", body)
    saved = cfg_mocks["saved"][-1]
    assert saved["llm_dashscope_api_key"] == "sk-old"
    assert saved["embedding_model"] == "text-embedding-v1"
    # 显式传空串：AK/SK 清空即停用；Bucket/Endpoint 留空回退默认值
    assert saved["oss_access_key_id"] == ""
    assert saved["oss_bucket"] == "cat-workshop-media"
    assert saved["oss_endpoint"] == "oss-cn-beijing.aliyuncs.com"


def test_post_config_empty_body_keeps_all_values(cfg_mocks):
    """请求体为空对象时不修改任何已有配置。"""
    h = Handler()
    h._route_post_config("/api/config", b"{}")
    saved = cfg_mocks["saved"][-1]
    assert saved["llm_dashscope_api_key"] == "sk-old"
    assert saved["oss_bucket"] == "bucket-old"
    assert saved["oss_endpoint"] == "oss-cn-hangzhou.aliyuncs.com"


def test_post_config_normalizes_missing_llm_max_tokens(cfg_mocks):
    """未携带 llm_max_tokens 时沿用当前配置值，不报错。"""
    h = Handler()
    body = json.dumps({"chunk_size": 1000}).encode("utf-8")
    h._route_post_config("/api/config", body)
    assert h.responses[-1][0]["config"]["llm_max_tokens"] == 8192


def test_post_config_clips_retrieval_threshold(cfg_mocks):
    """retrieval_threshold 越界时 clip 到 [0,1]。"""
    h = Handler()
    h._route_post_config("/api/config", json.dumps({"retrieval_threshold": 1.5}).encode("utf-8"))
    assert h.responses[-1][0]["config"]["retrieval_threshold"] == 1.0

    h2 = Handler()
    h2._route_post_config("/api/config", json.dumps({"retrieval_threshold": -0.2}).encode("utf-8"))
    assert h2.responses[-1][0]["config"]["retrieval_threshold"] == 0.0


def test_post_config_auto_creates_oss_bucket_when_oss_changed(cfg_mocks, monkeypatch):
    """OSS 配置变化且 AK/SK 齐全时，保存过程自动建桶并回传结果。"""
    from sources.osshost import client as oss_client
    called = {}

    def fake_create(cfg):
        called["bucket"] = cfg.get("bucket")
        # existed=False：新建成功，oss_result 应回传
        return True, "已创建 Bucket「new-bucket」（私有 ACL + 7 天自动清理临时媒体）", False

    monkeypatch.setattr(oss_client, "create_bucket", fake_create)
    h = Handler("/api/config")
    h._route_post_config("/api/config",
                         json.dumps({"oss_bucket": "new-bucket"}).encode("utf-8"))
    obj, _ = h.responses[-1]
    assert obj["ok"] is True
    assert obj["oss"]["ok"] is True
    assert "已创建" in obj["oss"]["message"]
    assert called["bucket"] == "new-bucket"


def test_post_config_skips_oss_create_when_unchanged(cfg_mocks, monkeypatch):
    """OSS 配置未变化时不触发建桶（日常保存其他设置不发网络请求）。"""
    from sources.osshost import client as oss_client

    def boom(cfg):
        raise AssertionError("OSS 配置未变化时不应创建 Bucket")

    monkeypatch.setattr(oss_client, "create_bucket", boom)
    h = Handler("/api/config")
    h._route_post_config("/api/config", json.dumps({"chunk_size": 1000}).encode("utf-8"))
    assert h.responses[-1][0]["oss"] is None


def test_post_config_skips_oss_create_without_ak_sk(cfg_mocks, monkeypatch):
    """AK/SK 不全时即使 Bucket 变化也不建桶（未启用 OSS）。"""
    from sources.osshost import client as oss_client

    def boom(cfg):
        raise AssertionError("AK/SK 不全时不应创建 Bucket")

    monkeypatch.setattr(oss_client, "create_bucket", boom)
    h = Handler("/api/config")
    h._route_post_config("/api/config",
                         json.dumps({"oss_access_key_id": "",
                                     "oss_access_key_secret": ""}).encode("utf-8"))
    assert h.responses[-1][0]["oss"] is None


def test_post_config_embedding_changed_flag(cfg_mocks):
    """embedding 配置变化时 embedding_changed 为 True。"""
    h = Handler()
    body = json.dumps({"embedding_model": "text-embedding-v4"}).encode("utf-8")
    h._route_post_config("/api/config", body)
    assert h.responses[-1][0]["embedding_changed"] is True


def test_post_config_embedding_unchanged_flag(cfg_mocks):
    """embedding 配置未变化时 embedding_changed 为 False。"""
    # 部分更新语义：未提交的字段沿用旧值，因此无需把全部字段重复提交一遍
    h = Handler()
    body = json.dumps({"embedding_model": "text-embedding-v1"}).encode("utf-8")
    h._route_post_config("/api/config", body)
    assert h.responses[-1][0]["embedding_changed"] is False


def test_post_config_expose_network_triggers_rebind(cfg_mocks, monkeypatch):
    """expose_network 变化时返回 rebind=True 并调用 _schedule_rebind。"""
    rebind_called = []
    monkeypatch.setattr(mod, "_schedule_rebind", lambda host: rebind_called.append(host))
    h = Handler()
    body = json.dumps({"expose_network": True}).encode("utf-8")
    h._route_post_config("/api/config", body)
    obj = h.responses[-1][0]
    assert obj["rebind"] is True
    assert obj["rebind_host"] == "0.0.0.0"
    assert rebind_called == ["0.0.0.0"]


def test_post_config_refresh_clients_failure(cfg_mocks, monkeypatch):
    """refresh_clients 抛异常时 applied=False，不中断保存。"""
    def boom():
        raise RuntimeError("LLM 配置错误")
    monkeypatch.setattr(mod.react_agent, "refresh_clients", boom)
    h = Handler()
    body = json.dumps({"chunk_size": 1000}).encode("utf-8")
    h._route_post_config("/api/config", body)
    obj = h.responses[-1][0]
    assert obj["ok"] is True
    assert obj["applied"] is False


def test_post_config_invalid_body(cfg_mocks):
    """请求体非 JSON 时按空 dict 处理。"""
    h = Handler()
    h._route_post_config("/api/config", b"not-json")
    obj = h.responses[-1][0]
    assert obj["ok"] is True


# ---- POST /api/models/refresh ----

def test_post_models_refresh_all(cfg_mocks):
    """POST /api/models/refresh 无 category 时刷新全部模型列表。"""
    h = Handler()
    h._route_post_config("/api/models/refresh", b"{}")
    obj, status = h.responses[-1]
    assert status == 200
    assert obj["ok"] is True
    assert obj["updated"] is True
    assert obj["llm_model_choices"] == ["qwen-max"]
    assert obj["embedding_model_choices"] == ["text-embedding-v1"]
    assert obj["vision_model_choices"] == ["qwen3-vl-plus"]


def test_post_models_refresh_category_llm(cfg_mocks):
    """POST /api/models/refresh 指定 category=llm 时只刷新 LLM 列表。"""
    h = Handler()
    body = json.dumps({"category": "llm"}).encode("utf-8")
    h._route_post_config("/api/models/refresh", body)
    obj = h.responses[-1][0]
    assert obj["ok"] is True
    assert "LLM" in obj["message"]


def test_post_models_refresh_invalid_category_defaults_all(cfg_mocks):
    """非法 category 时按全部刷新处理。"""
    h = Handler()
    body = json.dumps({"category": "invalid"}).encode("utf-8")
    h._route_post_config("/api/models/refresh", body)
    obj = h.responses[-1][0]
    assert obj["ok"] is True
    assert "10 个可用模型" in obj["message"]


def test_post_models_refresh_no_key_clears_list(cfg_mocks, monkeypatch):
    """无 API Key 时刷新模型列表清空 choices。"""
    def no_key_refresh(category=None):
        return False, "未设置 DashScope API Key，已清空模型列表", \
               {"llm": [], "embedding": [], "vision": []}, True
    monkeypatch.setattr(mod.app_core, "refresh_model_lists", no_key_refresh)
    h = Handler()
    h._route_post_config("/api/models/refresh", b"{}")
    obj = h.responses[-1][0]
    assert obj["ok"] is False
    assert obj["llm_model_choices"] == []
    assert obj["updated"] is True


def test_post_models_refresh_network_failure_keeps_old(cfg_mocks, monkeypatch):
    """网络失败时保留旧列表，updated=False。"""
    def fail_refresh(category=None):
        return False, "获取模型列表失败（网络异常或服务不可用），已保留原列表", \
               {"llm": ["qwen-max"], "embedding": [], "vision": []}, False
    monkeypatch.setattr(mod.app_core, "refresh_model_lists", fail_refresh)
    h = Handler()
    h._route_post_config("/api/models/refresh", b"{}")
    obj = h.responses[-1][0]
    assert obj["ok"] is False
    assert obj["llm_model_choices"] == ["qwen-max"]
    assert obj["updated"] is False


# ---- POST /api/config/apply_api_key（DashScope Key 失焦即生效）----

def test_apply_api_key_empty_rejected(cfg_mocks):
    """空 Key：400，不保存、不刷新。"""
    h = Handler()
    h._route_post_config("/api/config/apply_api_key", json.dumps({"api_key": "  "}).encode("utf-8"))
    obj, status = h.responses[-1]
    assert status == 400
    assert obj["ok"] is False
    assert cfg_mocks["saved"] == []


def test_apply_api_key_saves_four_keys_and_refreshes(cfg_mocks, monkeypatch):
    """合法 Key：四个 DashScope key 字段一起保存、重建客户端、自动刷新四类模型列表。"""
    calls = {"refresh_clients": 0, "refresh_lists": []}
    monkeypatch.setattr(mod.react_agent, "refresh_clients",
                        lambda: calls.__setitem__("refresh_clients", 1))

    def record_refresh(category=None):
        calls["refresh_lists"].append(category)
        return True, "已从 DashScope 获取 12 个可用模型", {
            "llm": ["qwen-max"], "embedding": ["text-embedding-v4"],
            "vision": ["qwen3-vl-plus"], "image": ["qwen-image-3.0-pro"],
        }, True
    monkeypatch.setattr(mod.app_core, "refresh_model_lists", record_refresh)

    h = Handler()
    h._route_post_config("/api/config/apply_api_key",
                         json.dumps({"api_key": " sk-test-123 "}).encode("utf-8"))
    obj, status = h.responses[-1]
    assert status == 200
    assert obj["ok"] is True
    assert obj["refreshed"] is True
    assert obj["image_model_choices"] == ["qwen-image-3.0-pro"]
    # 四个 DashScope key 字段均被写入同一个 key（首尾空格被去掉）
    saved = cfg_mocks["saved"][-1]
    for f in ("llm", "embedding", "vision", "image"):
        assert saved[f"{f}_dashscope_api_key"] == "sk-test-123"
    assert calls == {"refresh_clients": 1, "refresh_lists": [None]}


def test_apply_api_key_refresh_failure_still_applied(cfg_mocks, monkeypatch):
    """Key 生效成功但模型列表刷新失败（网络异常）：ok=True 且 refreshed=False，Key 已保存。"""
    monkeypatch.setattr(mod.app_core, "refresh_model_lists",
                        lambda category=None: (False, "网络异常", {}, False))
    h = Handler()
    h._route_post_config("/api/config/apply_api_key",
                         json.dumps({"api_key": "sk-x"}).encode("utf-8"))
    obj, status = h.responses[-1]
    assert status == 200
    assert obj["ok"] is True
    assert obj["refreshed"] is False
    assert "网络异常" in obj["message"]
    assert cfg_mocks["saved"][-1]["llm_dashscope_api_key"] == "sk-x"


def test_apply_api_key_invalid_body_rejected(cfg_mocks):
    """非法 JSON / 非 dict：按空 Key 处理返回 400，不抛异常。"""
    h = Handler()
    h._route_post_config("/api/config/apply_api_key", b"not-json")
    obj, status = h.responses[-1]
    assert status == 400 and obj["ok"] is False


def test_memory_timing_fields_roundtrip(cfg_mocks):
    """记忆生成时间随配置读写；只提交其它字段时沿用旧值。"""
    h = Handler()
    h._route_post_config("/api/config", json.dumps({
        "memory_idle_delay": 50, "memory_min_interval": 300,
    }).encode("utf-8"))
    saved = cfg_mocks["saved"][-1]
    assert saved["memory_idle_delay"] == 50
    assert saved["memory_min_interval"] == 300
    resp = h.responses[-1][0]["config"]
    assert resp["memory_idle_delay"] == 50
    assert resp["memory_min_interval"] == 300

    h2 = Handler()
    h2._route_post_config("/api/config", json.dumps({"chunk_size": 1000}).encode("utf-8"))
    assert cfg_mocks["saved"][-1]["memory_idle_delay"] == 50
    assert cfg_mocks["saved"][-1]["memory_min_interval"] == 300


# ---- 调色与超分分块配置（specs/planning 两份 Spec）----

def test_get_config_exposes_color_style_and_chunk(cfg_mocks):
    """GET 回传调色风格与超分块长，并下发共用 choices。"""
    from sources.core import app_config
    from sources.mediaops import color

    h = Handler("/api/config")
    assert h._route_get_config("/api/config") is True
    obj = h.responses[-1][0]
    cfg = obj["config"]
    assert cfg["image_color_style"] == "natural"
    assert cfg["video_color_style"] == "natural"
    assert cfg["video_upscale_chunk_720p"] == 109
    assert cfg["video_upscale_chunk_1080p"] == 73
    assert obj["upscale_chunk_choices"] == list(app_config.UPSCALE_CHUNK_CHOICES)
    assert [c["id"] for c in obj["color_style_choices"]] == list(color.STYLE_IDS)


def test_post_config_saves_color_style_and_chunk(cfg_mocks):
    h = Handler()
    body = json.dumps({
        "image_color_style": "leica_vivid",
        "video_color_style": "fujifilm",
        "video_upscale_chunk_720p": 41,
        "video_upscale_chunk_1080p": 25,
    }).encode("utf-8")
    assert h._route_post_config("/api/config", body) is True
    saved = cfg_mocks["saved"][-1]
    assert saved["image_color_style"] == "leica_vivid"
    assert saved["video_color_style"] == "fujifilm"
    assert saved["video_upscale_chunk_720p"] == 41
    assert saved["video_upscale_chunk_1080p"] == 25
    resp = h.responses[-1][0]["config"]
    assert resp["image_color_style"] == "leica_vivid"
    assert resp["video_upscale_chunk_1080p"] == 25


def test_post_config_missing_color_keys_keep_defaults(cfg_mocks):
    """只提交其它字段时不覆盖调色与块长配置。"""
    from sources.core import app_config

    h = Handler()
    h._route_post_config("/api/config", json.dumps({"chunk_size": 1000}).encode("utf-8"))
    saved = cfg_mocks["saved"][-1]
    assert saved["image_color_style"] == app_config.DEFAULTS["image_color_style"]
    assert saved["video_color_style"] == app_config.DEFAULTS["video_color_style"]
    assert saved["video_upscale_chunk_720p"] == app_config.DEFAULTS["video_upscale_chunk_720p"]
    assert saved["video_upscale_chunk_1080p"] == app_config.DEFAULTS["video_upscale_chunk_1080p"]
