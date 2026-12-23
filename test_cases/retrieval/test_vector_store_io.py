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
"""test_vector_store_io.py — 向量库读写（sources.core.vector_store）测试

覆盖 specs/知识库检索引擎.md 与 specs/索引库与向量库构建.md 的验收标准：
- faiss_save_local / faiss_load_local 在含中文路径下 roundtrip（Windows 内存字节序列化）
- get_vector_store 懒加载 + 缓存；reset_cache 后重新加载
- 向量库目录缺失时抛出 FileNotFoundError
- get_embeddings 按 provider 路由（local → OpenAIEmbeddings；dashscope → DashScopeEmbeddings）
"""

import pickle
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import numpy as np
import pytest
from langchain_community.vectorstores import FAISS

from sources.core import app_config, vector_store
from test_cases.retrieval.conftest import FakeEmbeddings


# ---- faiss_save_local / faiss_load_local roundtrip ----

def test_faiss_roundtrip_chinese_path(tmp_path):
    """含中文路径的 FAISS 保存/加载 roundtrip（Windows 内存字节序列化兼容层）。"""
    vector_dir = tmp_path / "向量库" / "中文目录"
    vector_dir.mkdir(parents=True)
    emb = FakeEmbeddings(dim=8)
    texts = ["苹果发布新手机", "香蕉是水果"]
    metas = [{"source": "a.md"}, {"source": "b.md"}]
    vectors = emb.embed_documents(texts)
    store = FAISS.from_embeddings(list(zip(texts, vectors)), emb, metadatas=metas)

    vector_store.faiss_save_local(store, str(vector_dir))
    assert (vector_dir / "index.faiss").is_file()
    assert (vector_dir / "index.pkl").is_file()

    loaded = vector_store.faiss_load_local(str(vector_dir), emb)
    assert loaded.index.ntotal == 2
    assert {d.metadata.get("source") for d in loaded.docstore._dict.values()} == {"a.md", "b.md"}


@pytest.mark.skipif(sys.platform != "win32", reason="仅 Windows 使用内存字节序列化路径")
def test_faiss_save_uses_memory_serialization_on_windows(tmp_path):
    """Windows 下 faiss_save_local 通过 faiss.serialize_index 内存序列化，而非原生 fopen。"""
    vector_dir = tmp_path / "中文向量库"
    vector_dir.mkdir(parents=True)
    emb = FakeEmbeddings(dim=4)
    texts = ["测试文本"]
    metas = [{"source": "t.md"}]
    vectors = emb.embed_documents(texts)
    store = FAISS.from_embeddings(list(zip(texts, vectors)), emb, metadatas=metas)

    import faiss
    real_ser = faiss.serialize_index
    real_des = faiss.deserialize_index
    with patch("faiss.serialize_index") as mock_ser, \
         patch("faiss.deserialize_index") as mock_des:
        mock_ser.side_effect = real_ser
        mock_des.side_effect = real_des
        vector_store.faiss_save_local(store, str(vector_dir))
        mock_ser.assert_called_once()
        loaded = vector_store.faiss_load_local(str(vector_dir), emb)
        mock_des.assert_called_once()
        assert loaded.index.ntotal == 1


# ---- get_vector_store 懒加载与缓存 ----

def test_get_vector_store_lazy_load_and_cache(tmp_path, monkeypatch):
    """首次加载后缓存，reset_cache 后重新加载。"""
    vector_dir = tmp_path / "vector_db"
    vector_dir.mkdir()
    emb = FakeEmbeddings(dim=8)
    texts = ["测试"]
    metas = [{"source": "x.md"}]
    vectors = emb.embed_documents(texts)
    store = FAISS.from_embeddings(list(zip(texts, vectors)), emb, metadatas=metas)
    vector_store.faiss_save_local(store, str(vector_dir))

    monkeypatch.setattr(vector_store, "VECTOR_DB_DIR", vector_dir)
    monkeypatch.setattr(vector_store, "get_embeddings", lambda: emb)
    vector_store.reset_cache()

    s1 = vector_store.get_vector_store()
    assert s1 is not None
    s2 = vector_store.get_vector_store()
    assert s1 is s2   # 缓存命中，同一对象

    vector_store.reset_cache()
    s3 = vector_store.get_vector_store()
    assert s3 is not s1   # 缓存失效后重新加载


def test_get_vector_store_missing_dir_raises(tmp_path, monkeypatch):
    """向量库目录不存在时抛出 FileNotFoundError。"""
    monkeypatch.setattr(vector_store, "VECTOR_DB_DIR", tmp_path / "不存在")
    vector_store.reset_cache()
    with pytest.raises(FileNotFoundError, match="未找到向量数据库目录"):
        vector_store.get_vector_store()


# ---- get_embeddings 路由 ----

def test_get_embeddings_routes_local(monkeypatch):
    """embedding_provider=local 时返回 OpenAIEmbeddings。"""
    cfg = {
        **app_config.DEFAULTS,
        "embedding_provider": "local",
        "embedding_model": "local-model",
        "embedding_local_base_url": "http://localhost:8000/v1",
        "embedding_local_api_key": "EMPTY",
    }
    monkeypatch.setattr(app_config, "load_config", lambda force=False: cfg)
    from langchain_openai import OpenAIEmbeddings
    emb = vector_store.get_embeddings()
    assert isinstance(emb, OpenAIEmbeddings)
    assert emb.model == "local-model"


def test_get_embeddings_routes_dashscope(monkeypatch):
    """embedding_provider=dashscope 时返回 DashScopeEmbeddings。"""
    cfg = {
        **app_config.DEFAULTS,
        "embedding_provider": "dashscope",
        "embedding_model": "text-embedding-v3",
        "embedding_dashscope_api_key": "sk-test",
    }
    monkeypatch.setattr(app_config, "load_config", lambda force=False: cfg)
    from langchain_community.embeddings import DashScopeEmbeddings
    emb = vector_store.get_embeddings()
    assert isinstance(emb, DashScopeEmbeddings)
    assert emb.model == "text-embedding-v3"
