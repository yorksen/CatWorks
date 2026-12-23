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
"""vector_store.py — FAISS 向量库统一读写入口

职责单一：Embedding 实例创建与向量库的加载/保存/进程内缓存。
Windows 平台的中文路径兼容（faiss 原生层 ANSI fopen 问题）也在此收敛，
调用方（检索 / 重建 / 删除 / pipeline）无需感知平台差异。

模型提供方等配置读取依赖 app_core（单向依赖，无循环导入）；
配置变更后由 app_core.apply_api_key 调用 reset_cache 失效缓存。
"""

import sys
from pathlib import Path

from langchain_community.vectorstores import FAISS

from sources.core import app_config
from sources.core.app_core import VECTOR_DB_DIR, get_embedding_config


def get_embeddings():
    """按当前配置创建 Embedding 实例（LangChain Embeddings 接口）。

    所有向量库读写方（检索 / 重建 / 删除 / pipeline）统一走此工厂，
    保证 DashScope 与本地 OpenAI 兼容服务之间自由切换。
    """
    ec = get_embedding_config()
    if ec["provider"] == "local":
        from langchain_openai import OpenAIEmbeddings

        return OpenAIEmbeddings(
            model=ec["model"],
            base_url=ec["base_url"],
            api_key=ec["api_key"],
            # 本地模型无对应 tiktoken 词表，跳过客户端长度预估直接切分发送
            check_embedding_ctx_length=False,
        )
    from langchain_community.embeddings import DashScopeEmbeddings

    return DashScopeEmbeddings(model=ec["model"], dashscope_api_key=ec["api_key"])


_vector_store = None


def reset_cache():
    """失效进程内向量库缓存（删除文档 / 配置变更后调用）。"""
    global _vector_store
    _vector_store = None


def faiss_save_local(store, folder, index_name="index"):
    """保存 FAISS 库（与 store.save_local 产物格式完全一致）。

    Windows 上 faiss 原生层走 ANSI fopen，无法打开含中文等非 ASCII 字符的
    路径（macOS/Linux 无此问题），因此 Windows 改用「内存序列化 + Python
    字节落盘」，含中文目录名/UNC 路径下同样可靠；非 Windows 保持官方实现。
    """
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    if sys.platform != "win32":
        store.save_local(str(folder), index_name)
        return
    import pickle as _pickle

    import faiss
    import numpy as np

    buf = faiss.serialize_index(store.index)
    (folder / f"{index_name}.faiss").write_bytes(
        np.ascontiguousarray(buf).tobytes())
    with open(folder / f"{index_name}.pkl", "wb") as f:
        _pickle.dump((store.docstore, store.index_to_docstore_id), f)


def faiss_load_local(folder, embeddings, index_name="index"):
    """加载 FAISS 库（等价 FAISS.load_local(..., allow_dangerous_deserialization=True)）。

    Windows 下以 Python 读取字节 + faiss 内存反序列化，绕开原生 fopen 不支持
    非 ASCII 路径的问题；非 Windows 保持官方实现。
    """
    folder = Path(folder)
    if sys.platform != "win32":
        return FAISS.load_local(
            str(folder), embeddings, index_name=index_name,
            allow_dangerous_deserialization=True
        )
    import pickle as _pickle

    import faiss
    import numpy as np

    raw = (folder / f"{index_name}.faiss").read_bytes()
    index = faiss.deserialize_index(np.frombuffer(raw, dtype="uint8"))
    with open(folder / f"{index_name}.pkl", "rb") as f:
        docstore, index_to_docstore_id = _pickle.load(f)
    return FAISS(embeddings, index, docstore, index_to_docstore_id)


def get_vector_store():
    """懒加载并缓存 FAISS 向量库"""
    global _vector_store
    if _vector_store is None:
        if not VECTOR_DB_DIR.is_dir():
            raise FileNotFoundError(
                f"未找到向量数据库目录: {VECTOR_DB_DIR}，请先运行 pipeline.py --step vector"
            )
        embeddings = get_embeddings()
        _vector_store = faiss_load_local(str(VECTOR_DB_DIR), embeddings)
    return _vector_store
