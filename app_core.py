#!/usr/bin/env python
"""app_core.py — 阅师傅共享模块

集中存放实体 / 向量 / BM25混合 三条检索流程共用的：
  - 路径与 LLM 配置、召回参数
  - LLM 调用（call_llm）与回答生成（generate_answer）
  - 源文档内容加载（load_doc_content）与上下文拼接（build_context）
  - FAISS 向量库加载（get_vector_store）
  - LLM 多查询改写（generate_multi_queries）
  - 提问历史记录的读写

三条检索流程分别见 entity_retrieval.py / vector_retrieval.py / hybrid_retrieval.py。
"""

import json
import os
import re
import sys
import threading
import time
from pathlib import Path

import dashscope
from dashscope import Generation
from langchain_community.embeddings import DashScopeEmbeddings
from langchain_community.vectorstores import FAISS

import app_config
from paths import BASE

WIKI_DIR = BASE / "Workspace" / "Wiki"
SOURCE_DIR = WIKI_DIR / "source"
DB_PATH = WIKI_DIR / "wiki_index.db"
VECTOR_DB_DIR = WIKI_DIR / "vector_db"


def get_dashscope_key(category=None):
    """按类别取 DashScope API Key（llm/embedding/vision 三类分开存储，允许不同值）。

    category 为 None 时返回任一非空密钥（用于模型列表刷新等与单一类别无关的场景）。
    """
    if category in ("llm", "embedding", "vision"):
        return app_config.get(category + "_dashscope_api_key")
    for cat in ("llm", "embedding", "vision"):
        key = app_config.get(cat + "_dashscope_api_key")
        if key:
            return key
    return ""


# ===== LLM 配置 =====
MODEL = app_config.get("llm_model")
dashscope.api_key = get_dashscope_key()
dashscope.timeout = 120

# DashScope 的 OpenAI 兼容端点（react_agent 走 OpenAI 协议时复用）
DASHSCOPE_COMPATIBLE_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1"


# ===== 模型提供方抽象（DashScope 云端 / 本地部署 OpenAI 兼容，自由切换）=====

def get_llm_config() -> dict:
    """当前生效的 LLM 连接配置：provider / model / base_url / api_key。"""
    cfg = app_config.load_config()
    if cfg.get("llm_provider") == "local":
        return {
            "provider": "local",
            "model": cfg.get("llm_model", ""),
            "base_url": cfg.get("llm_local_base_url", ""),
            # 本地服务（Ollama/vLLM 等）通常不校验 key，OpenAI 客户端要求非空
            "api_key": cfg.get("llm_local_api_key", "") or "EMPTY",
        }
    return {
        "provider": "dashscope",
        "model": cfg.get("llm_model", ""),
        "base_url": DASHSCOPE_COMPATIBLE_URL,
        "api_key": cfg.get("llm_dashscope_api_key", ""),
    }


def get_embedding_config() -> dict:
    """当前生效的 Embedding 连接配置：provider / model / base_url / api_key。"""
    cfg = app_config.load_config()
    if cfg.get("embedding_provider") == "local":
        return {
            "provider": "local",
            "model": cfg.get("embedding_model", ""),
            "base_url": cfg.get("embedding_local_base_url", ""),
            "api_key": cfg.get("embedding_local_api_key", "") or "EMPTY",
        }
    return {
        "provider": "dashscope",
        "model": cfg.get("embedding_model", ""),
        "base_url": DASHSCOPE_COMPATIBLE_URL,
        "api_key": cfg.get("embedding_dashscope_api_key", ""),
    }


def get_vision_config() -> dict:
    """当前生效的视觉模型连接配置：provider / model / base_url / api_key。

    用于 Word/Markdown 导入时的图片识别（生成文字描述或转 Mermaid 图表）。
    """
    cfg = app_config.load_config()
    if cfg.get("vision_provider") == "local":
        return {
            "provider": "local",
            "model": cfg.get("vision_model", ""),
            "base_url": cfg.get("vision_local_base_url", ""),
            # 本地服务（Ollama/vLLM 等）通常不校验 key，OpenAI 客户端要求非空
            "api_key": cfg.get("vision_local_api_key", "") or "EMPTY",
        }
    return {
        "provider": "dashscope",
        "model": cfg.get("vision_model", ""),
        "base_url": DASHSCOPE_COMPATIBLE_URL,
        "api_key": cfg.get("vision_dashscope_api_key", ""),
    }


# ===== DashScope 可用模型列表（设置页下拉候选：实时拉取 + 本地缓存）=====

MODEL_LISTS_FILE = BASE / "Workspace" / "model_lists.json"
DASHSCOPE_MODELS_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1/models"

# 分类为 LLM 时排除的非对话模型（语音 / 绘图 / 视频 / 翻译 / 重排 / 代理搜索等）
_LLM_EXCLUDE_SUBSTR = (
    "tts", "asr", "s2s", "realtime", "livetranslate", "audio", "image",
    "video", "speech", "omni", "-mt-", "qwen-mt", "wan2", "wan-", "flux",
    "motion", "avatar", "paraformer", "sensevoice", "cosyvoice",
    "deep-research", "deep-search", "rerank",
)


def _categorize_model(mid):
    """按名称把单个模型归类为 'llm' / 'embedding' / 'vision'，非对话类返回 None。"""
    low = (mid or "").lower()
    if "embedding" in low:
        return "embedding"
    if "vl" in low or "vision" in low or "ocr" in low:
        return "vision"
    if any(s in low for s in _LLM_EXCLUDE_SUBSTR):
        return None
    return "llm"


def load_model_lists():
    """读取已缓存的模型列表 {"llm": [...], "embedding": [...], "vision": [...]}，无缓存返回三个空列表。"""
    out = {c: [] for c in _MODEL_CATEGORIES}
    try:
        data = json.loads(MODEL_LISTS_FILE.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            for k, v in data.items():
                if isinstance(v, list) and k in out:
                    out[k] = [str(m) for m in v]
    except Exception:
        pass
    return out


def save_model_lists(lists):
    """保存模型列表缓存。"""
    try:
        MODEL_LISTS_FILE.parent.mkdir(parents=True, exist_ok=True)
        MODEL_LISTS_FILE.write_text(
            json.dumps(lists, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception as e:
        print(f"[模型列表] 保存失败：{type(e).__name__}: {e}")


def fetch_dashscope_models(api_key):
    """拉取 DashScope 兼容模式的模型列表并按用途分类。

    返回 {"llm": [...], "embedding": [...], "vision": [...]}；请求失败返回 None。
    """
    try:
        import requests
        resp = requests.get(
            DASHSCOPE_MODELS_URL,
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=15,
        )
        resp.raise_for_status()
        ids = [m.get("id", "") for m in resp.json().get("data", [])]
    except Exception as e:
        print(f"[模型列表] 获取失败：{type(e).__name__}: {e}")
        return None
    lists = {"llm": [], "embedding": [], "vision": []}
    for mid in ids:
        cat = _categorize_model(mid)
        if cat:
            lists[cat].append(mid)
    for v in lists.values():
        v.sort()
    return lists


_MODEL_CATEGORIES = ("llm", "embedding", "vision")
_MODEL_CAT_LABELS = {"llm": "LLM", "embedding": "Embedding", "vision": "视觉"}


def refresh_model_lists(category=None):
    """刷新并保存模型列表，返回 (是否成功, 提示消息, 最新列表, 是否发生变化)。

    - category 为 None 时三类一起刷新；指定 "llm"/"embedding"/"vision" 时
      只更新该类（DashScope 接口一次返回全部模型，分类在本地完成）；
    - 未设置 DashScope API Key：清空对应范围的列表（下拉仅剩"自定义"），
      视为失败但列表发生了变化；
    - 请求失败：保留原缓存不动；
    - 成功：覆盖保存并返回新列表。
    """
    if category not in _MODEL_CATEGORIES:
        category = None
    key = get_dashscope_key(category)
    if not key:
        saved = load_model_lists()
        if category:
            saved[category] = []
        else:
            saved = {c: [] for c in _MODEL_CATEGORIES}
        save_model_lists(saved)
        scope = _MODEL_CAT_LABELS.get(category)
        msg = (f"未设置 DashScope API Key，已清空{scope}模型列表"
               if scope else "未设置 DashScope API Key，已清空模型列表")
        return False, msg, saved, True
    lists = fetch_dashscope_models(key)
    if lists is None:
        return False, "获取模型列表失败（网络异常或服务不可用），已保留原列表", load_model_lists(), False
    if category:
        saved = load_model_lists()
        saved[category] = lists[category]
        save_model_lists(saved)
        n = len(lists[category])
        return True, f"已从 DashScope 获取 {n} 个{_MODEL_CAT_LABELS[category]}模型", saved, True
    save_model_lists(lists)
    total = sum(len(v) for v in lists.values())
    return True, f"已从 DashScope 获取 {total} 个可用模型", lists, True


def auto_refresh_model_lists_on_startup():
    """启动时后台自动获取一次模型列表（仅在无缓存且已设置 API Key 时）。"""
    def _job():
        try:
            if any(load_model_lists().values()):
                return  # 已有缓存，不重复拉取
            if not get_dashscope_key():
                return
            _, msg, _, _ = refresh_model_lists()
            print(f"[模型列表] {msg}")
        except Exception as e:
            print(f"[模型列表] 自动获取异常：{type(e).__name__}: {e}")
    threading.Thread(target=_job, name="model-lists-refresh", daemon=True).start()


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
    return DashScopeEmbeddings(model=ec["model"], dashscope_api_key=ec["api_key"])


def apply_api_key():
    """配置变更后把最新的 API Key / 模型名同步到运行时，并清空向量库缓存。"""
    global _vector_store, MODEL, EMBEDDING_MODEL
    dashscope.api_key = get_dashscope_key()
    MODEL = app_config.get("llm_model")
    EMBEDDING_MODEL = app_config.get("embedding_model")
    _vector_store = None

# ===== 召回参数（实体检索）=====
TOP_K_PER_ENTITY = 5        # 每个实体最多召回的文档数
MAX_FINAL_DOCS = 8          # 最终交给大模型的文档数上限
MAX_DOC_CHARS = 1500        # 单篇文档截断字符数
MAX_TOTAL_CONTEXT = 12000   # 上下文总字符数上限

# ===== 向量检索参数 =====
EMBEDDING_MODEL = app_config.get("embedding_model")
NUM_VARIANT_QUERIES = 3     # LLM 改写的变体问题数量（原始问题另算）
VECTOR_K = 3                # 每个问题在向量库中取回的切片数

BRACKET_RE = re.compile(r"\[\[([^\[\]]+?)\]\]")


# ---------- 文档内容 ----------

def strip_links(text: str) -> str:
    """将 [[X]] 还原为 X"""
    return BRACKET_RE.sub(r"\1", text)


def load_doc_content(doc_name: str) -> str:
    """加载源文档内容，去除 wiki 链接标记并截断"""
    p = SOURCE_DIR / doc_name
    if not p.exists():
        return ""
    text = p.read_text(encoding="utf-8")
    text = strip_links(text)
    return text[:MAX_DOC_CHARS]


def build_context(doc_names: list) -> str:
    """拼接选中文档的内容作为上下文"""
    parts = []
    total = 0
    for name in doc_names:
        content = load_doc_content(name)
        if not content:
            continue
        block = f"--- 文档：{name} ---\n{content}\n"
        if total + len(block) > MAX_TOTAL_CONTEXT:
            remaining = MAX_TOTAL_CONTEXT - total
            block = block[:remaining]
        parts.append(block)
        total += len(block)
        if total >= MAX_TOTAL_CONTEXT:
            break
    return "\n".join(parts)


# ---------- 证据感知的上下文构建 ----------
# 解决"检索命中、截断丢失"问题：长文档中相关段落可能靠近文末，
# 若统一取文档头部 MAX_DOC_CHARS 字会把命中段落切掉（如视频分镜稿第8节）。
# 对有召回切片的模式，改为以命中切片在原文中的位置为中心取窗口。

def _locate_spans(text: str, anchors: list):
    """在 text 中定位各 anchor，返回合并后的原始坐标区间列表 [(s,e), ...]。

    通过去除空白后做包含匹配来消除换行/空格差异，并记录"归一化下标→原始下标"映射，
    从而把命中位置还原成可切窗口的原始坐标。anchor 匹配失败时逐步缩短前缀再试。
    """
    orig_index = [i for i, ch in enumerate(text) if not ch.isspace()]
    norm = "".join(text[i] for i in orig_index)

    found = []
    for anchor in anchors:
        na = re.sub(r"\s+", "", anchor)
        if len(na) < 8:
            continue
        k, used_len = -1, len(na)
        while used_len >= 12 and k == -1:
            k = norm.find(na[:used_len])
            if k == -1:
                used_len -= 20  # 缩短前缀重试
        if k != -1:
            s = orig_index[k]
            e = orig_index[k + used_len - 1]
            found.append((s, e))

    if not found:
        return []
    found.sort()
    merged = [list(found[0])]
    for s, e in found[1:]:
        if s <= merged[-1][1] + 1:
            merged[-1][1] = max(merged[-1][1], e)
        else:
            merged.append([s, e])
    return [(s, e) for s, e in merged]


def _windows_within_budget(spans, text_len, budget):
    """把命中区间向两侧扩展为窗口，逐步加大半径直到合计长度达到 budget 或覆盖全文。"""
    radius = 0
    while True:
        windows = []
        for s, e in spans:
            windows.append((max(0, s - radius), min(text_len, e + radius)))
        windows.sort()
        merged = [list(windows[0])]
        for s, e in windows[1:]:
            if s <= merged[-1][1]:
                merged[-1][1] = max(merged[-1][1], e)
            else:
                merged.append([s, e])
        total_len = sum(e - s for s, e in merged)
        if total_len >= budget or (merged[0][0] == 0 and merged[-1][1] == text_len):
            return [(s, min(e, s + budget)) for s, e in merged]
        radius += 120


def build_context_with_evidence(doc_names: list, chunks: list) -> str:
    """证据感知版上下文：对有召回切片的文档，以命中切片位置为中心取窗口。

    chunks: 召回切片列表，每项至少含 source 与 snippet（均已去 wiki 链接）。
    - 命中可定位：围绕命中位置取窗口，保证相关段落进入上下文；
    - 命中无法定位：直接把切片文本作为证据纳入，再补文档头部；
    - 无切片证据的文档：退化为文档头部（与 build_context 一致）。
    """
    # 按来源归组证据，保持出现顺序
    evidence = {}
    for c in chunks or []:
        src = c.get("source")
        snip = c.get("snippet")
        if not src or not snip:
            continue
        evidence.setdefault(src, []).append(snip)

    parts, total = [], 0
    for name in doc_names:
        p = SOURCE_DIR / name
        text = strip_links(p.read_text(encoding="utf-8")) if p.exists() else ""
        if not text:
            continue

        anchors = evidence.get(name, [])
        body_parts = []
        if anchors:
            spans = _locate_spans(text, anchors)
            if spans:
                windows = _windows_within_budget(spans, len(text), MAX_DOC_CHARS)
                body_parts = [text[s:e] for s, e in windows]
            else:
                # 定位失败：切片文本本身即为有效证据
                body_parts = list(dict.fromkeys(anchors))

        body = "\n…\n".join(body_parts) if body_parts else text[:MAX_DOC_CHARS]
        if len(body) > MAX_DOC_CHARS:
            body = body[:MAX_DOC_CHARS]

        block = f"--- 文档：{name} ---\n{body}\n"
        if total + len(block) > MAX_TOTAL_CONTEXT:
            block = block[:MAX_TOTAL_CONTEXT - total]
        parts.append(block)
        total += len(block)
        if total >= MAX_TOTAL_CONTEXT:
            break
    return "\n".join(parts)


# ---------- LLM 调用 ----------

def call_llm(messages, max_tokens=2048):
    """调用 LLM，返回文本或 None。

    按配置在 DashScope（原生 SDK）与本地部署模型（OpenAI 兼容接口）之间路由，
    调用方无需感知提供方差异。
    """
    lc = get_llm_config()
    for attempt in range(1, 4):
        try:
            if lc["provider"] == "local":
                from openai import OpenAI

                client = OpenAI(base_url=lc["base_url"], api_key=lc["api_key"], timeout=120)
                resp = client.chat.completions.create(
                    model=lc["model"], messages=messages, max_tokens=max_tokens
                )
                return resp.choices[0].message.content
            resp = Generation.call(
                model=lc["model"], messages=messages, seed=42, max_tokens=max_tokens
            )
            if resp.status_code == 200:
                return resp.output.text
            print(f"  LLM 返回 {resp.status_code}: {getattr(resp, 'message', '')}")
        except Exception as e:
            print(f"  LLM 调用异常: {e}")
        time.sleep(1)
    return None


def generate_answer(query: str, context: str) -> str:
    """基于上下文生成回答"""
    prompt = f"""请基于以下参考资料回答用户问题。回答应简洁准确，引用资料中的信息。
若资料中没有相关信息，请如实说明。

【参考资料】
{context}

【用户问题】
{query}
"""
    messages = [
        {"role": "system", "content": "你是一个知识库问答助手，严格依据参考资料回答。"},
        {"role": "user", "content": prompt},
    ]
    answer = call_llm(messages, max_tokens=2048)
    return answer or "（大模型调用失败，无法生成回答）"


# ---------- 向量库加载（向量检索 / 混合检索共用）----------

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


# ---------- LLM 多查询改写（向量检索 / 混合检索共用）----------

def generate_multi_queries(query: str, num: int = NUM_VARIANT_QUERIES) -> list:
    """用 LLM 将用户问题改写为多个不同视角的类似问题（Multi-Query）。
    返回 [原始问题, 变体1, 变体2, ...]。
    """
    prompt = f"""你是一个AI助手，负责生成多个不同视角的搜索查询。
给定一个用户问题，生成{num}个不同但语义相关的查询，以帮助从知识库中检索更全面的信息。
每个查询应从不同角度表达相同的信息需求（例如换一种说法、使用相关表述）。

原始问题: {query}

请直接输出{num}个查询，每行一个，不要编号和其他内容:"""
    messages = [
        {"role": "system", "content": "你是一个搜索查询改写助手。"},
        {"role": "user", "content": prompt},
    ]
    text = call_llm(messages, max_tokens=512)

    variants = []
    if text:
        for line in text.splitlines():
            line = line.strip()
            # 去除可能残留的编号：1. / 1) / 一、 / - / - 等
            line = re.sub(r"^\d+\s*[.、)）]\s*", "", line)
            line = re.sub(r"^[一二三四五六七八九十]+\s*[.、)）]\s*", "", line)
            line = line.lstrip("-·-* ").strip()
            if line and line != query and line not in variants:
                variants.append(line)
    return [query] + variants[:num]


# ---------- 历史记录 ----------

HISTORY_FILE = WIKI_DIR / "query_history.json"
MAX_HISTORY = 30


def load_history() -> list:
    """加载历史提问列表（去重，最近在前）"""
    if not HISTORY_FILE.exists():
        return []
    try:
        data = json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
        if isinstance(data, list):
            return [str(x) for x in data if str(x).strip()]
    except Exception:
        pass
    return []


def save_history(history: list):
    """保存历史提问列表到 JSON 文件"""
    HISTORY_FILE.write_text(json.dumps(history, ensure_ascii=False, indent=2), encoding="utf-8")


def add_history(query: str) -> list:
    """添加一条提问到历史（去重，最近在前，保留最近 MAX_HISTORY 条）"""
    query = query.strip()
    if not query:
        return load_history()
    history = load_history()
    # 去重：移除已有的相同提问
    history = [q for q in history if q != query]
    history.insert(0, query)
    history = history[:MAX_HISTORY]
    save_history(history)
    return history


def delete_history(index: int) -> list:
    """删除指定索引的历史提问，返回更新后的列表"""
    history = load_history()
    if 0 <= index < len(history):
        del history[index]
        save_history(history)
    return history
