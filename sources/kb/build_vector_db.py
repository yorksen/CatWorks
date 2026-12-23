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
"""build_vector_db.py — 为 source/ 下所有 md 构建 FAISS 向量数据库

流程:
  1. 读取 Workspace/Wiki/source 下所有 .md
  2. RecursiveCharacterTextSplitter 切片（chunk_size=800, chunk_overlap=80=10%）
  3. 每个切片携带 source 元数据（所属文档名），用 DashScope text-embedding 向量化
  4. 写入 FAISS 并持久化，同时保存 向量行号 → 源文档 映射

输出目录: Workspace/Wiki/vector_db/
  - index.faiss / index.pkl   FAISS 索引与 docstore（含每切片的 source 元数据）
  - doc_map.pkl               {FAISS 行号: 源文档名} 显式映射

通过切片 metadata["source"]（或 doc_map）即可定位并读取 source/<文档名>，
召回该向量切片所属的完整文档。

用法:
  python build_vector_db.py
"""

from sources.core.paths import BASE

import os
import pickle
import shutil
import sys
import time
from pathlib import Path

from sources.core import fs_atomic
from sources.core import parallel_utils
from sources.core import app_config
from sources.core import vector_store
from langchain_text_splitters import RecursiveCharacterTextSplitter
from langchain_community.vectorstores import FAISS
from langchain_core.documents import Document


WIKI_DIR = BASE / "Workspace" / "Wiki"
SOURCE_DIR = WIKI_DIR / "source"
VECTOR_DB_DIR = WIKI_DIR / "vector_db"

# ===== 切片参数（由配置文件 config.json 决定，设置页可改）=====
CHUNK_SIZE = app_config.get("chunk_size")
CHUNK_OVERLAP = app_config.chunk_overlap()

# ===== 嵌入参数 =====
EMBEDDING_MODEL = app_config.get("embedding_model")  # 与设置页保持一致
# 单次嵌入 API 调用的最大文本数（DashScope v3 上限为 10，取 10 对各版本都安全）
EMBED_BATCH_SIZE = 10
EMBED_MAX_RETRY = 3
# 嵌入阶段专用并发数。嵌入接口的 QPS 限制比 LLM 严格：8 线程并发会触发 429
# 限流（实测约 40 次重试）。降到 4 可在不明显拖慢的前提下避免限流；
# 可用环境变量 EMBED_MAX_WORKERS 覆盖。
EMBED_MAX_WORKERS = int(os.getenv("EMBED_MAX_WORKERS", "4"))

# DashScope 云端模式必须有 API Key；本地部署模式由本地服务自行校验，可为空
if app_config.get("embedding_provider") == "dashscope" and not app_config.get("embedding_dashscope_api_key"):
    print("错误: 未配置 DashScope API Key（请在猫工坊设置页填写，或设置 DASHSCOPE_API_KEY 环境变量）")
    sys.exit(1)


def load_and_split():
    """读取所有 source md 并切片，返回带 source 元数据的 Document 列表与每文档切片数"""
    if not SOURCE_DIR.is_dir():
        print(f"错误: 源文档目录不存在: {SOURCE_DIR}")
        sys.exit(1)

    md_files = sorted(SOURCE_DIR.glob("*.md"))
    if not md_files:
        print(f"错误: {SOURCE_DIR} 下没有 .md 文件")
        sys.exit(1)

    splitter = RecursiveCharacterTextSplitter(
        separators=["\n\n", "\n", "。", "！", "？", ".", "！", " ", ""],
        chunk_size=CHUNK_SIZE,
        chunk_overlap=CHUNK_OVERLAP,
        length_function=len,
    )

    documents = []
    chunks_per_doc = {}
    for md in md_files:
        text = md.read_text(encoding="utf-8")
        chunks = splitter.split_text(text)
        chunks_per_doc[md.name] = len(chunks)
        for chunk in chunks:
            documents.append(
                Document(page_content=chunk, metadata={"source": md.name})
            )

    print(f"读取 {len(md_files)} 个源文档，共切出 {len(documents)} 个切片 "
          f"(chunk_size={CHUNK_SIZE}, overlap={CHUNK_OVERLAP})")
    return documents, chunks_per_doc


def build_vector_db():
    """切片 → 向量化 → 写入 FAISS → 持久化"""
    t0 = time.time()
    documents, chunks_per_doc = load_and_split()

    embeddings = vector_store.get_embeddings()  # 由配置决定 DashScope 或本地模型

    # 将切片文本按 EMBED_BATCH_SIZE 分批，多线程并行调用嵌入 API。
    # 每个 worker 只处理自己的批次并返回向量列表，批次间无共享可变状态；
    # DashScope 客户端无状态、线程安全。批内重试保证偶发限流不丢数据。
    texts = [doc.page_content for doc in documents]
    metadatas = [doc.metadata for doc in documents]
    batches = [
        texts[i:i + EMBED_BATCH_SIZE]
        for i in range(0, len(texts), EMBED_BATCH_SIZE)
    ]

    def embed_one_batch(batch):
        for attempt in range(1, EMBED_MAX_RETRY + 1):
            try:
                vectors = embeddings.embed_documents(batch)
                if len(vectors) == len(batch):
                    return vectors
                parallel_utils.log(
                    f"  [嵌入] 返回数量不符（{len(vectors)}/{len(batch)}），重试 {attempt}"
                )
            except Exception as e:
                parallel_utils.log(f"  [嵌入] 第{attempt}次异常: {type(e).__name__}: {e}")
            time.sleep(1)
        return None

    print(f"开始向量化（模型: {EMBEDDING_MODEL}，{len(batches)} 批）...")
    t_emb = time.time()
    batch_vectors = parallel_utils.run_ordered(
        batches, embed_one_batch, max_workers=EMBED_MAX_WORKERS, label="embed"
    )
    failed = sum(1 for v in batch_vectors if v is None)
    if failed:
        raise RuntimeError(f"{failed} 个批次嵌入失败")
    all_vectors = [v for batch in batch_vectors for v in batch]
    print(f"向量化完成，耗时 {time.time()-t_emb:.1f}s")

    # 用已算好的向量构建 FAISS（from_embeddings 不会再次调用嵌入模型）
    text_embedding_pairs = list(zip(texts, all_vectors))
    vectorstore = FAISS.from_embeddings(
        text_embedding_pairs, embeddings, metadatas=metadatas
    )

    # 构建 FAISS 行号 → 源文档名 的显式映射
    doc_map = {}
    for row_idx, docstore_id in vectorstore.index_to_docstore_id.items():
        doc = vectorstore.docstore.search(docstore_id)
        doc_map[row_idx] = doc.metadata.get("source", "")

    # 写时复制：先在新目录完整构建并校验，再整体切换；磁盘写满时旧库不受影响
    next_dir = VECTOR_DB_DIR.with_name(VECTOR_DB_DIR.name + ".next")
    shutil.rmtree(next_dir, ignore_errors=True)
    next_dir.mkdir(parents=True, exist_ok=True)
    vector_store.faiss_save_local(vectorstore, str(next_dir))
    with open(next_dir / "doc_map.pkl", "wb") as f:
        pickle.dump(doc_map, f)
    if not (next_dir / "index.faiss").exists():
        raise RuntimeError("向量库构建产物缺失，已保留旧库")
    fs_atomic.swap_directory(next_dir, VECTOR_DB_DIR)

    elapsed = time.time() - t0
    print(f"\n向量数据库已保存到: {VECTOR_DB_DIR}")
    print(f"  - 向量条数: {vectorstore.index.ntotal}")
    print(f"  - 向量维度: {vectorstore.index.d}")
    print(f"  - doc_map.pkl: {len(doc_map)} 条映射")
    print(f"  - 覆盖源文档: {len(chunks_per_doc)} 个")
    print(f"总耗时 {elapsed:.1f}s")

    return vectorstore, doc_map, chunks_per_doc


if __name__ == "__main__":
    build_vector_db()
