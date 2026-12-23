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
"""test_vector_store.py — FAISS 向量库统一读写（specs/知识库检索引擎.md 第 6 节、
specs/工作区目录与跨平台兼容.md 的 FAISS 中文路径条目）

覆盖验收标准：
- FAISS 索引懒加载并缓存；reset_cache 在配置变更后失效缓存
- 向量库目录缺失时抛出带引导信息的 FileNotFoundError
- Windows 中文路径下经内存字节序列化读写索引（原生 fopen 不支持中文路径）
- 非 Windows 平台保持官方 save_local / load_local 实现
- embedding 工厂按 provider 在 DashScope 与本地 OpenAI 兼容服务间切换
  （本地服务 check_embedding_ctx_length=False）

所有 embedding / 网络调用均 mock，不访问真实服务。
"""

import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from sources.core import vector_store as vs


@pytest.fixture()
def fresh_cache(monkeypatch):
    """隔离进程内向量库缓存，用例间互不影响。"""
    monkeypatch.setattr(vs, "_vector_store", None)
    return vs


# ---- 缓存与懒加载 ----

def test_reset_cache_clears_cached_store(fresh_cache, monkeypatch):
    """reset_cache 失效进程内向量库缓存。"""
    monkeypatch.setattr(vs, "_vector_store", object())
    vs.reset_cache()
    assert vs._vector_store is None


def test_get_vector_store_missing_dir_raises(fresh_cache, tmp_path, monkeypatch):
    """向量库目录不存在时报错并提示先运行 pipeline 建库。"""
    monkeypatch.setattr(vs, "VECTOR_DB_DIR", tmp_path / "不存在的向量库")
    with pytest.raises(FileNotFoundError, match="未找到向量数据库目录"):
        vs.get_vector_store()


def test_get_vector_store_lazy_loads_and_caches(fresh_cache, tmp_path, monkeypatch):
    """首次加载后缓存，二次调用不重复加载；reset_cache 后重新加载。"""
    db_dir = tmp_path / "vector_db"
    db_dir.mkdir()
    monkeypatch.setattr(vs, "VECTOR_DB_DIR", db_dir)
    monkeypatch.setattr(vs, "get_embeddings", lambda: None)
    sentinel = object()
    loader = Mock(return_value=sentinel)
    monkeypatch.setattr(vs, "faiss_load_local", loader)

    assert vs.get_vector_store() is sentinel
    assert vs.get_vector_store() is sentinel
    assert loader.call_count == 1

    vs.reset_cache()
    assert vs.get_vector_store() is sentinel
    assert loader.call_count == 2


# ---- 跨平台读写分支 ----

def test_faiss_save_local_uses_official_impl_off_windows(fresh_cache, tmp_path, monkeypatch):
    """非 Windows 平台保持官方 save_local 实现，不走内存序列化。"""
    monkeypatch.setattr(sys, "platform", "linux")
    store = Mock()
    vs.faiss_save_local(store, tmp_path / "db")
    store.save_local.assert_called_once_with(str(tmp_path / "db"), "index")
    assert not (tmp_path / "db" / "index.faiss").exists()


def test_faiss_load_local_uses_official_impl_off_windows(fresh_cache, tmp_path, monkeypatch):
    """非 Windows 平台保持官方 FAISS.load_local（允许反序列化）。"""
    monkeypatch.setattr(sys, "platform", "linux")
    loader = Mock(return_value="向量库")
    monkeypatch.setattr(vs.FAISS, "load_local", staticmethod(loader))

    result = vs.faiss_load_local(tmp_path / "db", embeddings="EMB")
    assert result == "向量库"
    loader.assert_called_once_with(
        str(tmp_path / "db"), "EMB", index_name="index",
        allow_dangerous_deserialization=True)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows 专属的内存序列化读写分支")
def test_faiss_roundtrip_via_memory_serialization_on_chinese_path(fresh_cache, tmp_path):
    """Windows 中文路径下经内存字节序列化保存/加载，索引与文档数据一致。"""
    import faiss
    import numpy as np

    index = faiss.IndexFlatL2(4)
    index.add(np.array([[0.1, 0.2, 0.3, 0.4]], dtype="float32"))
    store = SimpleNamespace(
        index=index,
        docstore={"d1": "文档内容"},
        index_to_docstore_id={0: "d1"},
    )
    folder = tmp_path / "中文目录" / "向量库"

    vs.faiss_save_local(store, folder)
    # 与官方 save_local 产物格式一致：index.faiss + index.pkl
    assert (folder / "index.faiss").is_file()
    assert (folder / "index.pkl").is_file()

    loaded = vs.faiss_load_local(folder, embeddings=None)
    assert isinstance(loaded, vs.FAISS)
    assert loaded.index.ntotal == 1
    assert loaded.docstore == {"d1": "文档内容"}
    assert loaded.index_to_docstore_id == {0: "d1"}


@pytest.mark.skipif(sys.platform != "win32", reason="Windows 专属的内存序列化读写分支")
def test_faiss_save_local_creates_missing_folder(fresh_cache, tmp_path):
    """保存时自动创建不存在的目标目录。"""
    import faiss

    store = SimpleNamespace(
        index=faiss.IndexFlatL2(2), docstore={}, index_to_docstore_id={})
    folder = tmp_path / "深层" / "嵌套" / "目录"
    vs.faiss_save_local(store, folder)
    assert (folder / "index.faiss").is_file()


# ---- Embedding 工厂按 provider 切换 ----

def test_get_embeddings_local_uses_openai_compatible(fresh_cache, monkeypatch):
    """local provider 使用 OpenAIEmbeddings，且跳过 tiktoken 长度预估。"""
    import langchain_openai

    created = {}

    class FakeOpenAIEmbeddings:
        def __init__(self, **kwargs):
            created.update(kwargs)

    monkeypatch.setattr(vs, "get_embedding_config", lambda: {
        "provider": "local",
        "model": "local-emb",
        "base_url": "http://127.0.0.1:11434/v1",
        "api_key": "EMPTY",
    })
    monkeypatch.setattr(langchain_openai, "OpenAIEmbeddings", FakeOpenAIEmbeddings)

    emb = vs.get_embeddings()
    assert isinstance(emb, FakeOpenAIEmbeddings)
    assert created["model"] == "local-emb"
    assert created["base_url"] == "http://127.0.0.1:11434/v1"
    assert created["api_key"] == "EMPTY"
    assert created["check_embedding_ctx_length"] is False


def test_get_embeddings_dashscope(fresh_cache, monkeypatch):
    """dashscope provider 使用 DashScopeEmbeddings 并透传 key。"""
    import langchain_community.embeddings as lc_embeddings

    created = {}

    class FakeDashScopeEmbeddings:
        def __init__(self, **kwargs):
            created.update(kwargs)

    monkeypatch.setattr(vs, "get_embedding_config", lambda: {
        "provider": "dashscope",
        "model": "text-embedding-v4",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "api_key": "sk-x",
    })
    monkeypatch.setattr(lc_embeddings, "DashScopeEmbeddings", FakeDashScopeEmbeddings)

    emb = vs.get_embeddings()
    assert isinstance(emb, FakeDashScopeEmbeddings)
    assert created["model"] == "text-embedding-v4"
    assert created["dashscope_api_key"] == "sk-x"
