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
"""test_build_vector_db.py — FAISS 向量库构建（sources.kb.build_vector_db）测试

覆盖 specs/索引库与向量库构建.md 的验收标准：
- FAISS 库产物三个文件齐全（index.faiss / index.pkl / doc_map.pkl），
  切片数与 doc_map 一致
- 切片携带 source 元数据；切不出内容/目录缺失时以明确错误终止
- 缺少云端 embedding key 时重建以 SystemExit(1) 终止，不产出半个向量库
- 嵌入批次重试失败时整库构建以 RuntimeError 中止（不产出脏库）

embedding 一律 mock 为确定性哈希向量（FakeEmbeddings），FAISS 用真实库；
模块导入时的 key 校验通过 monkeypatch app_config.load_config 绕过。
"""

import importlib
import pickle
import sys
import time

import pytest

from sources.core import app_config
from sources.core import vector_store


class FakeEmbeddings:
    """确定性假嵌入：文本 md5 展开为定长向量，维数可配。"""

    def __init__(self, dim=8, short_result=False):
        self.dim = dim
        self.short_result = short_result  # True 时故意少返回向量，模拟数量不符
        self.calls = 0

    def _vec(self, text):
        import hashlib
        h = hashlib.md5(text.encode("utf-8")).digest()
        return [((h[i % 16] - 127.5) / 127.5) for i in range(self.dim)]

    def embed_documents(self, texts):
        self.calls += 1
        vecs = [self._vec(t) for t in texts]
        return vecs[:-1] if self.short_result and vecs else vecs

    def embed_query(self, text):
        return self._vec(text)


_FAKE_CONFIG = {
    **app_config.DEFAULTS,
    "embedding_provider": "local",          # 绕过导入时的 dashscope key 校验
    "embedding_model": "fake-embedding",
    "chunk_size": 500,
    "chunk_overlap_ratio": 0.1,
}


@pytest.fixture()
def bvd(tmp_path, monkeypatch):
    """以临时目录与假配置加载 build_vector_db 模块，返回 (模块, source目录, 向量库目录)。"""
    monkeypatch.setattr(
        app_config, "load_config", lambda force=False: dict(_FAKE_CONFIG))
    import sources.kb.build_vector_db as module
    module = importlib.reload(module)   # 保证模块级配置取自假配置
    source = tmp_path / "source"
    source.mkdir()
    vector_dir = tmp_path / "vector_db"
    monkeypatch.setattr(module, "SOURCE_DIR", source)
    monkeypatch.setattr(module, "VECTOR_DB_DIR", vector_dir)
    yield module, source, vector_dir
    # 恢复：以假配置再 reload 一次，避免模块停留在被用例改写的路径上
    importlib.reload(module)


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch):
    """嵌入重试中的 time.sleep 一律置空，避免拖慢用例。"""
    monkeypatch.setattr(time, "sleep", lambda *_a, **_kw: None)


# ---- load_and_split：切片与元数据 ----

def test_load_and_split_chunks_with_source_metadata(bvd, monkeypatch):
    module, source, _ = bvd
    monkeypatch.setattr(module, "CHUNK_SIZE", 20)
    monkeypatch.setattr(module, "CHUNK_OVERLAP", 2)
    # 内容超过 chunk_size=20 且存在段落分隔，必然切出多段
    (source / "a.md").write_text("第一段内容比较长一些。\n\n第二段内容也比较长一些。", encoding="utf-8")
    (source / "b.md").write_text("短篇", encoding="utf-8")

    documents, chunks_per_doc = module.load_and_split()

    assert chunks_per_doc["b.md"] == 1
    assert chunks_per_doc["a.md"] >= 2           # 超过 chunk_size 被切多段
    assert sum(chunks_per_doc.values()) == len(documents)
    assert all(d.metadata.get("source") in {"a.md", "b.md"} for d in documents)


def test_load_and_split_missing_dir_exits(bvd):
    module, source, _ = bvd
    import shutil
    shutil.rmtree(source)
    with pytest.raises(SystemExit):
        module.load_and_split()


def test_load_and_split_empty_dir_exits(bvd):
    module, source, _ = bvd
    with pytest.raises(SystemExit):
        module.load_and_split()


# ---- build_vector_db：三产物齐全且 doc_map 与切片一致 ----

def test_build_vector_db_produces_three_artifacts(bvd, monkeypatch):
    module, source, vector_dir = bvd
    monkeypatch.setattr(module, "CHUNK_SIZE", 500)
    monkeypatch.setattr(module, "CHUNK_OVERLAP", 50)
    (source / "a.md").write_text("苹果发布新手机，搭载自研芯片。", encoding="utf-8")
    (source / "b.md").write_text("香蕉是常见水果，富含钾元素。", encoding="utf-8")
    fake = FakeEmbeddings(dim=8)
    monkeypatch.setattr(vector_store, "get_embeddings", lambda: fake)

    store, doc_map, chunks_per_doc = module.build_vector_db()

    # 产物三文件齐全
    assert (vector_dir / "index.faiss").is_file()
    assert (vector_dir / "index.pkl").is_file()
    assert (vector_dir / "doc_map.pkl").is_file()
    # 切片数与 doc_map 一致
    assert store.index.ntotal == 2
    assert len(doc_map) == 2
    assert set(doc_map.values()) == {"a.md", "b.md"}
    assert set(doc_map.keys()) == {0, 1}
    # 磁盘上的 doc_map.pkl 与内存一致
    with open(vector_dir / "doc_map.pkl", "rb") as f:
        assert pickle.load(f) == doc_map
    # 重新加载后可用（Windows 下走内存字节序列化兼容层）
    loaded = vector_store.faiss_load_local(str(vector_dir), fake)
    assert loaded.index.ntotal == 2
    sources = {d.metadata.get("source") for d in loaded.docstore._dict.values()}
    assert sources == {"a.md", "b.md"}


def test_build_vector_db_batch_failure_aborts(bvd, monkeypatch):
    """嵌入批次重试后仍数量不符：整库构建以 RuntimeError 中止，不产出向量库。"""
    module, source, vector_dir = bvd
    (source / "a.md").write_text("内容", encoding="utf-8")
    fake = FakeEmbeddings(dim=8, short_result=True)
    monkeypatch.setattr(vector_store, "get_embeddings", lambda: fake)

    with pytest.raises(RuntimeError, match="嵌入失败"):
        module.build_vector_db()
    assert fake.calls == module.EMBED_MAX_RETRY    # 重试至多 3 次
    assert not vector_dir.exists()                 # 不产出半个向量库


# ---- 缺云端 key：导入时以 SystemExit(1) 终止 ----

def test_missing_dashscope_key_exits_at_import(bvd, monkeypatch):
    """embedding_provider=dashscope 且无 key：模块加载即 SystemExit，不产出任何产物。"""
    module, _, vector_dir = bvd
    no_key = {
        **app_config.DEFAULTS,
        "embedding_provider": "dashscope",
        "embedding_dashscope_api_key": "",
    }
    monkeypatch.setattr(app_config, "load_config", lambda force=False: dict(no_key))
    with pytest.raises(SystemExit) as excinfo:
        importlib.reload(module)
    assert excinfo.value.code == 1
    assert not vector_dir.exists()
    # 恢复：fixture 收尾时会以假配置再 reload
    monkeypatch.setattr(
        app_config, "load_config", lambda force=False: dict(_FAKE_CONFIG))
    importlib.reload(module)
