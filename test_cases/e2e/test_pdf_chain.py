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
"""e2e 链路：PDF 文档 → 按物理页入库 → 按页召回。

覆盖 spec《PDF 文档解析.md》AC-12：
  对含 PDF 的知识库「重建索引」后可按页召回，命中源文档名 <stem>_page_<NNN>.md。

链路：POST /api/raw_files/upload 上传 .pdf → ingest_raw 按物理页解析为
Wiki/source/<stem>_page_<NNN>.md → extract_terms（mock LLM）→ link_terms 建立
[[链接]] → build_index_db 构建 SQLite → build_vector_db 构建 FAISS（embedding
mock 为确定性哈希向量）→ 向量检索按页召回，命中具体页文档而非整篇 PDF。

说明：PDF 内嵌字体为 WinAnsi，正文只能用 ASCII，故 mock 出的术语也用英文名，
链路本身（分页、链接、索引、召回粒度）与中文文档完全一致。
"""

import importlib
import json
import pickle

import pytest


@pytest.fixture()
def built_pdf_kb(e2e_ws, helpers, make_pdf, monkeypatch):
    """在临时工作区跑完 PDF 的上传→解析→术语→链接→索引→向量全流程。"""
    from sources.core import app_core, prompts
    from sources.docproc import pdf_to_md
    from sources.kb import build_index_db, extract_terms, ingest_raw, link_terms

    # 解析输出落到临时工作区；视觉模型与翻译器用替身，不发外部请求
    monkeypatch.setattr(pdf_to_md, "SOURCE_DIR", e2e_ws.source)
    monkeypatch.setattr(pdf_to_md, "IMAGES_ROOT", e2e_ws.wiki / "images")

    class _D:
        def describe(self, image_path, blob, prompt=None):
            return "图片描述"

    class _T:
        def translate_all(self, texts):
            return {}

    monkeypatch.setattr(pdf_to_md, "get_image_describer", lambda: _D())
    monkeypatch.setattr(pdf_to_md, "get_translator", lambda: _T())

    # ---- 0) 上传 PDF 到 Raw（走真实上传路由）----
    pdf = make_pdf([{"texts": [(72, 700, 10, "PAGE ONE ABOUT APPLE")]},
                    {"texts": [(72, 700, 10, "PAGE TWO ABOUT BANANA")]}],
                   path=e2e_ws.root / "白皮书.pdf")
    h = helpers.post_multipart("/api/raw_files/upload",
                               [("白皮书.pdf", pdf.read_bytes())])
    assert h.json["saved"] == ["白皮书.pdf"]

    # ---- 1) ingest：一个物理页 = 一个源文档 ----
    assert ingest_raw.ingest(e2e_ws.raw) == []
    assert (e2e_ws.source / "白皮书_page_001.md").is_file()
    assert (e2e_ws.source / "白皮书_page_002.md").is_file()

    # ---- 2) extract：mock LLM 按页内容返回术语 ----
    def kb_call_llm(messages, max_tokens=2048):
        system = messages[0].get("content", "") if messages else ""
        user = messages[-1].get("content", "") if messages else ""
        if system == prompts.EXTRACT_TERMS_SYSTEM:
            if "APPLE" in user:
                return json.dumps({"entity": ["APPLE"], "concept": ["FRUIT"]},
                                  ensure_ascii=False)
            if "BANANA" in user:
                return json.dumps({"entity": ["BANANA"], "concept": ["FRUIT"]},
                                  ensure_ascii=False)
            return json.dumps({"entity": [], "concept": []})
        if system == prompts.SESSION_TITLE_SYSTEM:
            return "智能标题"
        return "{}"

    monkeypatch.setattr(app_core, "call_llm", kb_call_llm)
    monkeypatch.setattr(extract_terms.dashscope, "api_key", "fake-key")
    extract_terms.main()
    assert (e2e_ws.entity / "APPLE.md").is_file()
    assert (e2e_ws.entity / "BANANA.md").is_file()

    # ---- 3) link：分页文档内建立 [[...]] 链接（纯本地正则）----
    link_terms.main()
    page1 = (e2e_ws.source / "白皮书_page_001.md").read_text(encoding="utf-8")
    page2 = (e2e_ws.source / "白皮书_page_002.md").read_text(encoding="utf-8")
    assert "[[APPLE]]" in page1
    assert "[[BANANA]]" in page2

    # ---- 4) db：SQLite 实体/概念—文档关联（粒度为分页源文档）----
    build_index_db.build_index()
    assert e2e_ws.db_path.is_file()

    # ---- 5) vector：FAISS 向量库（假嵌入 + 真实 FAISS）----
    import sources.kb.build_vector_db as bvd
    bvd = importlib.reload(bvd)
    monkeypatch.setattr(bvd, "SOURCE_DIR", e2e_ws.source)
    monkeypatch.setattr(bvd, "VECTOR_DB_DIR", e2e_ws.vector_db)
    bvd.build_vector_db()

    return e2e_ws


def test_upload_index_retrieve_by_page(built_pdf_kb, monkeypatch):
    """按页入库并可按页召回：命中 <stem>_page_<NNN>.md，而非整篇 PDF。"""
    from sources.core import app_config, vector_store
    from sources.retrieval import vector_retrieval

    ws = built_pdf_kb

    # 向量库中两页各自独立成篇（分页召回粒度的直接证据）
    with open(ws.vector_db / "doc_map.pkl", "rb") as f:
        assert set(pickle.load(f).values()) == {
            "白皮书_page_001.md", "白皮书_page_002.md"}

    cfg = dict(app_config.DEFAULTS, llm_provider="local",
               embedding_provider="local", retrieval_threshold=0.99)
    monkeypatch.setattr(app_config, "load_config", lambda force=False: dict(cfg))
    monkeypatch.setattr(vector_retrieval, "generate_multi_queries",
                        lambda q, num=3: [q])
    monkeypatch.setattr(vector_retrieval, "generate_answer",
                        lambda q, c: f"向量答案：{q}")
    vector_store.reset_cache()

    # 以第 2 页源文档正文为查询（切片器会 strip 首尾空白，故此处同样 strip，
    # 保证查询与库内切片文本逐字一致，余弦=1.0）
    query = (ws.source / "白皮书_page_002.md").read_text(encoding="utf-8").strip()
    res = vector_retrieval.process_vector_query(query)

    assert res["selected_docs"] == ["白皮书_page_002.md"]
    assert "白皮书_page_001.md" not in res["selected_docs"]
    assert any(c["source"] == "白皮书_page_002.md"
               for c in res["recalled_chunks"])


def test_open_pdf_page_from_recall(built_pdf_kb, helpers):
    """召回结果双击：src=1 直接打开分页源文档内容。"""
    ws = built_pdf_kb
    h = helpers.get_json(
        "/api/raw_file/content?name=白皮书_page_002.md&src=1")
    assert h.json["type"] == "source"
    assert "PAGE TWO ABOUT" in h.json["md"]
    assert "[[BANANA]]" in h.json["md"]
