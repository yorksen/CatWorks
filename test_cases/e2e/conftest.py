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
"""e2e 端到端测试共享设施。

- ``e2e_ws``：在 tmp_path 构造完整临时 Workspace（Raw / Wiki / SessionFiles /
  session_logs / sessions.json），并把各模块在导入期固化的路径常量
  （``from sources.core.paths import BASE`` 后计算的派生量）统一指向它；
  同时 mock 全部外部不可控边界：LLM（app_core.call_llm）、Embedding
  （vector_store.get_embeddings，确定性哈希向量）。真实网络/API Key 一律不出现。
- ``api``：与 ``webui.handler.Handler`` 相同路由域组合的最小 Handler 替身
  （无 socket 依赖），分发顺序与 handler.py 保持一致（仅覆盖 e2e 用到的域）。
- multipart / SSE 解析小工具，供各链路文件复用。
"""

import hashlib
import io
import json
import time
from types import SimpleNamespace
from urllib.parse import urlparse

import pytest


# ---- 确定性假嵌入（参考 test_cases/retrieval/conftest.py 的 FakeEmbeddings）----

from langchain_core.embeddings import Embeddings


class FakeEmbeddings(Embeddings):
    """确定性假嵌入：文本 md5 展开为定长 bipolar 向量。

    继承 langchain Embeddings 接口，使 FAISS.embeddings property 正确返回；
    相同文本向量相同（余弦=1），不同文本向量近似正交（余弦≈0）。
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


# 假配置：全部走 local 提供方 + 空 Key，任何模块级 Key 校验都不会触发 SystemExit
FAKE_CONFIG_KEYS = {
    "llm_provider": "local",
    "embedding_provider": "local",
    "vision_provider": "local",
    "chunk_size": 500,
    "chunk_overlap_ratio": 0.1,
    "retrieval_threshold": 0.3,
}


@pytest.fixture()
def e2e_ws(tmp_path, monkeypatch):
    """构造临时工作区并重定向全部路径常量；返回各关键路径的命名空间。"""
    from sources.core import app_config, app_core, chat_history, context_builder
    from sources.core import vector_store
    from sources.core.paths import scaffold_workspace
    from sources.docproc import doc_deleter, doc_rebuilder, md_parser
    from sources.kb import build_index_db, extract_terms, ingest_raw, link_terms
    from sources.retrieval import entity_retrieval
    from sources.webui import api_sessions
    from sources.webui import assets as webui_assets
    from sources.webui import sessions as webui_sessions
    from sources.webui import uploads as webui_uploads

    ws_root = tmp_path / "Workspace"
    scaffold_workspace(ws_root)
    wiki = ws_root / "Wiki"
    raw = ws_root / "Raw"
    source = wiki / "source"
    entity = wiki / "entity"
    concept = wiki / "concept"
    vector_db = wiki / "vector_db"
    assets = wiki / "assets"
    session_logs = ws_root / "session_logs"
    session_files = ws_root / "SessionFiles"

    # ---- 配置：local 提供方 + 空 Key ----
    fake_config = {**app_config.DEFAULTS, **FAKE_CONFIG_KEYS}
    monkeypatch.setattr(
        app_config, "load_config", lambda force=False: dict(fake_config))

    # ---- 会话 / 资产 / 日志 / 外部附件落盘 ----
    monkeypatch.setattr(webui_sessions, "_SESSIONS_FILE",
                        ws_root / "sessions.json")
    monkeypatch.setattr(webui_sessions, "ASSETS_DIR", assets)
    monkeypatch.setattr(webui_sessions, "SESSION_LOGS_DIR", session_logs)
    # webui.assets 以 `from .sessions import ASSETS_DIR` 绑定了独立引用，需单独改
    monkeypatch.setattr(webui_assets, "ASSETS_DIR", assets)
    monkeypatch.setattr(webui_uploads, "SESSION_FILES_DIR", session_files)
    # api_sessions 的布局持久化用 BASE/Workspace/layout.json
    monkeypatch.setattr(api_sessions, "BASE", tmp_path)

    # ---- 知识库 / 文档处理 ----
    monkeypatch.setattr(chat_history, "HISTORY_FILE",
                        wiki / "query_history.json")
    for mod in (doc_rebuilder, doc_deleter):
        monkeypatch.setattr(mod, "RAW_DIR", raw)
        monkeypatch.setattr(mod, "WIKI_DIR", wiki)
        monkeypatch.setattr(mod, "SOURCE_DIR", source)
        monkeypatch.setattr(mod, "ENTITY_DIR", entity)
        monkeypatch.setattr(mod, "CONCEPT_DIR", concept)
        monkeypatch.setattr(mod, "VECTOR_DB_DIR", vector_db)
    monkeypatch.setattr(doc_deleter, "DB_PATH", wiki / "wiki_index.db")
    monkeypatch.setattr(md_parser, "RAW_DIR", raw)
    monkeypatch.setattr(md_parser, "OUT_DIR", source)
    monkeypatch.setattr(md_parser, "IMAGES_ROOT", wiki / "images")
    monkeypatch.setattr(ingest_raw, "RAW_DIR", raw)
    for mod in (extract_terms, link_terms):
        monkeypatch.setattr(mod, "SOURCE_DIR", source)
        monkeypatch.setattr(mod, "ENTITY_DIR", entity)
        monkeypatch.setattr(mod, "CONCEPT_DIR", concept)
    for mod in (build_index_db,):
        monkeypatch.setattr(mod, "WIKI_DIR", wiki)
        monkeypatch.setattr(mod, "SOURCE_DIR", source)
        monkeypatch.setattr(mod, "ENTITY_DIR", entity)
        monkeypatch.setattr(mod, "CONCEPT_DIR", concept)
        monkeypatch.setattr(mod, "DB_PATH", wiki / "wiki_index.db")
    monkeypatch.setattr(context_builder, "SOURCE_DIR", source)
    monkeypatch.setattr(entity_retrieval, "DB_PATH", wiki / "wiki_index.db")
    monkeypatch.setattr(app_core, "WIKI_DIR", wiki)
    monkeypatch.setattr(app_core, "SOURCE_DIR", source)
    monkeypatch.setattr(app_core, "DB_PATH", wiki / "wiki_index.db")
    monkeypatch.setattr(app_core, "VECTOR_DB_DIR", vector_db)
    monkeypatch.setattr(vector_store, "VECTOR_DB_DIR", vector_db)

    # ---- 外部边界：Embedding 用确定性假向量 ----
    fake_emb = FakeEmbeddings(dim=8)
    monkeypatch.setattr(vector_store, "get_embeddings", lambda: fake_emb)
    vector_store.reset_cache()

    # ---- 外部边界：LLM 默认替身（会话自动命名等）；各链路可自行覆盖 ----
    from sources.core import prompts

    def default_call_llm(messages, max_tokens=2048):
        system = messages[0].get("content", "") if messages else ""
        if system == prompts.SESSION_TITLE_SYSTEM:
            return "智能标题"
        return "{}"

    monkeypatch.setattr(app_core, "call_llm", default_call_llm)

    yield SimpleNamespace(
        root=ws_root, wiki=wiki, raw=raw, source=source, entity=entity,
        concept=concept, vector_db=vector_db, assets=assets,
        session_logs=session_logs, session_files=session_files,
        sessions_file=ws_root / "sessions.json",
        db_path=wiki / "wiki_index.db",
        history_file=wiki / "query_history.json",
        embeddings=fake_emb,
    )
    vector_store.reset_cache()


# ---- Handler 替身：与 webui.handler.Handler 相同的路由域与分发顺序 ----

@pytest.fixture()
def api(e2e_ws, editor_state_module):
    """返回组合了会话/资产/编辑器/问答/知识库文件路由的 Handler 替身类。"""
    from sources.webui.api_sessions import SessionsApiMixin
    from sources.webui.api_assets import AssetsApiMixin
    from sources.webui.api_editor import EditorApiMixin
    from sources.webui.api_ask import AskApiMixin
    from sources.webui.api_files import FilesApiMixin

    class ApiHandler(SessionsApiMixin, AssetsApiMixin, EditorApiMixin,
                     AskApiMixin, FilesApiMixin):
        """最小 HTTP Handler 替身（无 socket），分发顺序对齐 handler.py。"""

        def __init__(self, headers=None):
            self.path = "/"
            self.headers = headers or {"Content-Type": "application/json"}
            self.wfile = io.BytesIO()
            self.responses = []       # [(obj, status)]，按发送顺序
            self.status = None
            self.headers_sent = []

        # ---- 传输层替身 ----
        def _send_json(self, obj, status=200):
            self.responses.append((obj, status))

        def send_response(self, code):
            self.status = code

        def send_header(self, key, value):
            self.headers_sent.append((key, value))

        def end_headers(self):
            pass

        # ---- 路由分发（与 handler.py 的域间顺序一致）----
        def get(self, path):
            self.path = path
            p = urlparse(path).path
            for route in (self._route_get_sessions, self._route_get_assets,
                          self._route_get_editor, self._route_get_files):
                if route(p):
                    return self
            raise AssertionError(f"未命中 GET 路由: {path}")

        def post(self, path, body=b""):
            p = urlparse(path).path
            for route in (self._route_post_sessions, self._route_post_assets,
                          self._route_post_editor, self._route_post_ask,
                          self._route_post_files):
                if route(p, body):
                    return self
            raise AssertionError(f"未命中 POST 路由: {path}")

        @property
        def json(self):
            """最近一次 JSON 响应体。"""
            return self.responses[-1][0]

        @property
        def events(self):
            """流式 NDJSON 解析后的事件列表（逐行一个 JSON 对象）。"""
            return parse_ndjson(self.wfile.getvalue())

        @property
        def result(self):
            """流式 NDJSON 的最终 result 事件对象，缺省 None。"""
            for ev in reversed(self.events):
                if ev.get("type") == "result":
                    return ev
            return None

    return ApiHandler


# ---- 请求构造 / 响应解析工具 ----

def post_json(api_cls, path, payload):
    """以 JSON 请求体 POST，返回 Handler 实例（响应在 .responses）。"""
    h = api_cls()
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    return h.post(path, body)


def get_json(api_cls, path):
    """GET 并返回 Handler 实例。"""
    h = api_cls()
    return h.get(path)


def build_multipart(files, fields=None, boundary="E2EBOUND"):
    """构造 multipart/form-data 请求体。

    files : [(filename, bytes)]；fields : {name: value}。
    返回 (body_bytes, content_type)。
    """
    body = b""
    for name, value in (fields or {}).items():
        body += (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="{name}"\r\n\r\n'
            f"{value}\r\n"
        ).encode("utf-8")
    for fname, payload in files:
        body += (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="file"; filename="{fname}"\r\n'
            f"Content-Type: application/octet-stream\r\n\r\n"
        ).encode("utf-8") + payload + b"\r\n"
    body += f"--{boundary}--\r\n".encode("utf-8")
    return body, f"multipart/form-data; boundary={boundary}"


def post_multipart(api_cls, path, files, fields=None):
    """以 multipart/form-data POST 文件，返回 Handler 实例。"""
    body, ctype = build_multipart(files, fields)
    h = api_cls(headers={"Content-Type": ctype})
    return h.post(path, body)


def parse_sse(raw_bytes):
    """解析 SSE 字节流为事件对象列表（按 data: 行、\\n\\n 分块）。"""
    events = []
    for block in raw_bytes.decode("utf-8").split("\n\n"):
        block = block.strip()
        if block.startswith("data: "):
            events.append(json.loads(block[6:]))
    return events


def parse_ndjson(raw_bytes):
    """解析 NDJSON 字节流为事件对象列表（逐行一个 JSON 对象）。"""
    return [json.loads(line) for line in raw_bytes.decode("utf-8").splitlines()
            if line.strip()]


@pytest.fixture()
def agent_stub(monkeypatch):
    """mock react_agent 的 run_query/stream_query 为确定性实现（外部 LLM 边界）。

    stream_query 产出固定事件序列：thinking_token → tool_call → tool_result →
    finalize_answer → done；调用参数全部记录到 calls 供断言。
    """
    from sources.agents import react_agent

    calls = {"stream": [], "run": []}

    async def fake_stream_query(query, **kwargs):
        calls["stream"].append({"query": query, **kwargs})
        yield {"type": "thinking_token", "text": "思考中"}
        yield {"type": "tool_call", "tool": "vector_retrieve", "input": query}
        yield {"type": "tool_result", "tool": "vector_retrieve",
               "output": "命中切片内容",
               "metadata": {"tool": "vector_retrieve", "recalled_docs": []}}
        yield {"type": "finalize_answer", "text": "最终答案：这是确定性回答"}
        yield {"type": "done",
               "metadata": [{"tool": "vector_retrieve"}], "file_ops": False}

    def fake_run_query(query, **kwargs):
        calls["run"].append({"query": query, **kwargs})
        return {"answer": "同步答案", "tool_calls": ["vector_retrieve"],
                "metadata": [{"tool": "vector_retrieve"}]}

    async def fake_task_intake(query, history=None):
        # 链路用例默认走 direct，不发起真实模型接入调用
        return {"mode": "direct", "tasks": [], "usage": None}

    monkeypatch.setattr(react_agent, "stream_query", fake_stream_query)
    monkeypatch.setattr(react_agent, "run_query", fake_run_query)
    monkeypatch.setattr(react_agent, "task_intake", fake_task_intake)
    return calls


def wait_until(predicate, timeout=5.0, interval=0.02):
    """轮询等待异步副作用完成（如后台线程执行的首条问答自动命名）。"""
    end = time.time() + timeout
    while time.time() < end:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


@pytest.fixture()
def helpers(api):
    """把请求构造/解析工具绑定到当前 api Handler 类，供用例直接调用。"""
    return SimpleNamespace(
        api=api,
        post_json=lambda path, payload: post_json(api, path, payload),
        get_json=lambda path: get_json(api, path),
        post_multipart=lambda path, files, fields=None:
            post_multipart(api, path, files, fields),
        parse_sse=parse_sse,
        parse_ndjson=parse_ndjson,
        wait_until=wait_until,
    )
