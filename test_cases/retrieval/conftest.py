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
"""retrieval 测试共享 fixture：确定性假嵌入与迷你 FAISS 库构造。"""

import hashlib

import pytest
from langchain_community.vectorstores import FAISS
from langchain_core.embeddings import Embeddings


class FakeEmbeddings(Embeddings):
    """确定性假嵌入：文本 md5 展开为定长 bipolar 向量。

    继承 langchain Embeddings 接口，使 FAISS.embeddings property 正确返回；
    相同文本向量相同（余弦=1），不同文本向量近似正交（余弦≈0），
    便于断言检索排序结果。维数可配，默认 8。
    """

    def __init__(self, dim=8):
        self.dim = dim

    def _vec(self, text):
        h = hashlib.md5(text.encode("utf-8")).digest()
        return [((h[i % 16] - 127.5) / 127.5) for i in range(self.dim)]

    def embed_documents(self, texts):
        return [self._vec(t) for t in texts]

    def embed_query(self, text):
        return self._vec(text)


@pytest.fixture()
def fake_embeddings():
    return FakeEmbeddings(dim=8)


@pytest.fixture()
def mini_store(tmp_path, fake_embeddings):
    """在临时目录构造迷你 FAISS 库，返回 (store, vector_dir)。

    语料：三篇文档各一个切片，内容互不相关。
    """
    chunks = [
        ("苹果手机采用自研芯片，性能强劲。", "手机.md"),
        ("香蕉富含钾元素，是常见水果。", "水果.md"),
        ("云栖大会在杭州举办，聚焦云计算。", "大会.md"),
    ]
    texts = [t for t, _ in chunks]
    metas = [{"source": s} for _, s in chunks]
    vectors = fake_embeddings.embed_documents(texts)
    store = FAISS.from_embeddings(list(zip(texts, vectors)), fake_embeddings, metadatas=metas)
    vector_dir = tmp_path / "vector_db"
    vector_dir.mkdir(parents=True, exist_ok=True)
    return store, vector_dir
