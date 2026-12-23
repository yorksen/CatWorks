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
"""e2e 链路 2：知识库流水线全链路。

覆盖 spec：《知识库重建流水线.md》《索引库与向量库构建.md》《知识库检索引擎.md》。

链路：Raw 原始 .md 文档 → ingest_raw 解析到 Wiki/source → extract_terms
（mock LLM 提取实体/概念，jieba 分词为真实调用）→ link_terms 建立 [[链接]]
→ build_index_db 构建 SQLite 索引 → build_vector_db 构建 FAISS 向量库
（embedding mock 为确定性哈希向量）→ 向量检索 / 实体检索均命中刚入库的文档
→ GET /api/raw_files 路由确认索引状态。

说明：pipeline.py 的 run_step 以子进程方式执行（脱离 monkeypatch 的临时工作区），
故本链路在进程内按相同步骤顺序调用各模块入口，语义与流水线一致。
"""

import importlib
import json
import pickle
import sqlite3

import pytest


@pytest.fixture()
def built_kb(e2e_ws, monkeypatch):
    """在临时工作区跑完 ingest→extract→link→db→vector 全流程，返回工作区。"""
    from sources.core import app_core, prompts
    from sources.kb import build_index_db, extract_terms, ingest_raw, link_terms

    # ---- 0) 原始文档入库（两篇内容互不相关）----
    (e2e_ws.raw / "苹果手机.md").write_text(
        "苹果手机采用自研A17芯片，性能强劲。续航持久，做工精良。", encoding="utf-8")
    (e2e_ws.raw / "香蕉.md").write_text(
        "香蕉富含钾元素，是常见水果，口感软糯。", encoding="utf-8")

    # ---- 1) ingest：Raw → Wiki/source（真实解析）----
    failed = ingest_raw.ingest(e2e_ws.raw)
    assert failed == []
    assert (e2e_ws.source / "苹果手机.md").is_file()
    assert (e2e_ws.source / "香蕉.md").is_file()

    # ---- 2) extract：LLM 提取实体/概念（mock 为按文档内容返回确定术语）----
    def kb_call_llm(messages, max_tokens=2048):
        system = messages[0].get("content", "") if messages else ""
        user = messages[-1].get("content", "") if messages else ""
        if system == prompts.EXTRACT_TERMS_SYSTEM:
            if "苹果" in user:
                return json.dumps(
                    {"entity": ["苹果", "A17芯片"], "concept": ["性能"]},
                    ensure_ascii=False)
            if "香蕉" in user:
                return json.dumps({"entity": ["香蕉"], "concept": ["水果"]},
                                  ensure_ascii=False)
            return json.dumps({"entity": [], "concept": []})
        if system == prompts.SESSION_TITLE_SYSTEM:
            return "智能标题"
        return "{}"

    monkeypatch.setattr(app_core, "call_llm", kb_call_llm)
    monkeypatch.setattr(extract_terms.dashscope, "api_key", "fake-key")
    extract_terms.main()
    assert (e2e_ws.entity / "苹果.md").is_file()
    assert (e2e_ws.entity / "A17芯片.md").is_file()
    assert (e2e_ws.entity / "香蕉.md").is_file()
    assert (e2e_ws.concept / "性能.md").is_file()
    assert (e2e_ws.concept / "水果.md").is_file()

    # ---- 3) link：source 内建立 [[...]] 链接（纯本地正则）----
    link_terms.main()
    text_apple = (e2e_ws.source / "苹果手机.md").read_text(encoding="utf-8")
    assert "[[苹果]]" in text_apple and "[[A17芯片]]" in text_apple
    assert "[[香蕉]]" in (e2e_ws.source / "香蕉.md").read_text(encoding="utf-8")

    # ---- 4) db：构建 SQLite 实体/概念—文档关联索引 ----
    build_index_db.build_index()
    assert e2e_ws.db_path.is_file()

    # ---- 5) vector：构建 FAISS 向量库（假嵌入 + 真实 FAISS）----
    import sources.kb.build_vector_db as bvd
    bvd = importlib.reload(bvd)   # 模块级配置取自假配置（local 提供方，不触发 key 校验）
    monkeypatch.setattr(bvd, "SOURCE_DIR", e2e_ws.source)
    monkeypatch.setattr(bvd, "VECTOR_DB_DIR", e2e_ws.vector_db)
    bvd.build_vector_db()

    return e2e_ws


# ---- 流水线产物：索引库与向量库 ----

def test_流水线产物完整(built_kb):
    ws = built_kb
    # SQLite：术语、文档、关联三层数据齐备
    conn = sqlite3.connect(str(ws.db_path))
    terms = dict(conn.execute("SELECT name, type FROM terms").fetchall())
    docs = {r[0] for r in conn.execute("SELECT name FROM documents").fetchall()}
    links = conn.execute(
        "SELECT t.name, d.name FROM term_document td "
        "JOIN terms t ON t.id=td.term_id JOIN documents d ON d.id=td.document_id"
    ).fetchall()
    conn.close()
    assert terms == {"苹果": "entity", "A17芯片": "entity", "香蕉": "entity",
                     "性能": "concept", "水果": "concept"}
    assert docs == {"苹果手机.md", "香蕉.md"}
    assert ("苹果", "苹果手机.md") in links
    assert ("香蕉", "香蕉.md") in links
    # 「性能」只出现在苹果文档，不应关联到香蕉文档
    assert ("性能", "香蕉.md") not in links

    # FAISS：三个产物文件齐全，doc_map 覆盖两篇文档
    assert (ws.vector_db / "index.faiss").is_file()
    assert (ws.vector_db / "index.pkl").is_file()
    with open(ws.vector_db / "doc_map.pkl", "rb") as f:
        doc_map = pickle.load(f)
    assert set(doc_map.values()) == {"苹果手机.md", "香蕉.md"}


# ---- 检索引擎命中刚入库的文档 ----

def test_实体检索命中(built_kb, monkeypatch):
    """实体链路：查询 → 术语匹配 → SQLite 召回 → LLM 集合决策 → 生成回答。"""
    from sources.retrieval import entity_retrieval

    monkeypatch.setattr(
        entity_retrieval, "call_llm",
        lambda messages, max_tokens=1024: '["苹果手机.md"]')
    monkeypatch.setattr(
        entity_retrieval, "generate_answer",
        lambda q, c: f"实体答案：{q}")

    res = entity_retrieval.process_entity_query("苹果的性能怎么样")
    assert res["mode"] == "entity"
    # 实体提取命中刚建库的术语（按长度降序最长匹配）
    names = [e["name"] for e in res["entities"]]
    assert "苹果" in names and "性能" in names
    # 召回与决策均定位到苹果手机.md
    assert res["doc_sets"]["苹果"] == ["苹果手机.md"]
    assert res["selected_docs"] == ["苹果手机.md"]
    assert res["answer"] == "实体答案：苹果的性能怎么样"
    # 图谱包含实体节点与文档节点及连边
    node_ids = {n["id"] for n in res["graph"]["nodes"]}
    assert "e:苹果" in node_ids and "d:苹果手机.md" in node_ids
    assert any(e["from"] == "e:苹果" and e["to"] == "d:苹果手机.md"
               for e in res["graph"]["edges"])


def test_向量检索命中(built_kb, monkeypatch):
    """向量链路：查询（=源文档切片原文，余弦=1.0）经 FAISS 召回并过阈值。"""
    from sources.core import app_config, vector_store
    from sources.retrieval import vector_retrieval

    # 高阈值下仅完全同向量（余弦 1.0）的文档能被选中，验证真实相似度过滤
    cfg = dict(app_config.DEFAULTS, llm_provider="local",
               embedding_provider="local", retrieval_threshold=0.99)
    monkeypatch.setattr(app_config, "load_config", lambda force=False: dict(cfg))
    monkeypatch.setattr(
        vector_retrieval, "generate_multi_queries", lambda q, num=3: [q])
    monkeypatch.setattr(
        vector_retrieval, "generate_answer", lambda q, c: f"向量答案：{q}")
    vector_store.reset_cache()

    # 以苹果文档（含 [[链接]] 标记）的当前全文为查询：与自身切片向量完全一致
    query = (built_kb.source / "苹果手机.md").read_text(encoding="utf-8")
    res = vector_retrieval.process_vector_query(query)
    assert res["mode"] == "vector"
    assert res["selected_docs"] == ["苹果手机.md"]
    assert "香蕉.md" not in res["selected_docs"]
    assert res["answer"] == f"向量答案：{query}"
    # 召回切片携带来源元数据
    assert any(c["source"] == "苹果手机.md" for c in res["recalled_chunks"])


# ---- webui 路由层：知识库文件列表与索引状态 ----

def test_知识库文件列表显示已索引(built_kb, helpers, monkeypatch):
    """GET /api/raw_files 返回 Raw 文件列表，indexed 状态反映真实建库结果。"""
    from sources.core import vector_store
    from sources.docproc import doc_deleter

    # list_raw_files 的默认参数在定义期绑定了真实 RAW_DIR，
    # 这里仅把默认目录换成临时 Raw，逻辑本体不变
    orig_list = doc_deleter.list_raw_files
    monkeypatch.setattr(
        doc_deleter, "list_raw_files",
        lambda raw_dir=None: orig_list(raw_dir or built_kb.raw))
    vector_store.reset_cache()

    h = helpers.get_json("/api/raw_files")
    assert set(h.json["files"]) == {"苹果手机.md", "香蕉.md"}
    assert h.json["count"] == 2
    assert h.json["indexed"] == {"苹果手机.md": True, "香蕉.md": True}
    # 字节大小元信息附带
    assert h.json["sizes"]["苹果手机.md"] > 0
