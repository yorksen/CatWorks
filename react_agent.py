#!/usr/bin/env python
"""react_agent.py — 基于 LangChain ReAct Loop 的阅师傅

将已实现的四种检索方式封装为 4 个 LangChain @tool：
  - auto_retrieve    自动检索（由 LLM 选择最佳检索方式）
  - entity_retrieve  实体检索（SQLite 实体/概念索引 + LLM 集合决策）
  - vector_retrieve  向量检索（FAISS 语义检索 + 多查询改写）
  - hybrid_retrieve  BM25向量检索（BM25 词面 + 向量语义加权融合）

create_agent 驱动 ReAct Loop：
  1. LLM 判断是否需要调用检索工具获取文档信息
  2. 信息不足时调用对应 @tool 获取检索到的上下文
  3. 信息充足时停止调用工具，直接基于已收集信息回答用户问题

支持两种调用方式：
  - run_query()        同步一次性返回 {answer, tool_calls, metadata}
  - stream_query()     异步生成器，逐 token 流式输出推理/回答 + 工具调用事件
"""

import asyncio
import json
import os
import re
import shutil
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

# 强制关闭 LangSmith 追踪，避免其 API 超时严重拖慢响应
os.environ["LANGCHAIN_TRACING_V2"] = "false"
os.environ["LANGSMITH_TRACING"] = "false"
os.environ.pop("LANGCHAIN_API_KEY", None)

import dashscope
from langchain_openai import ChatOpenAI
from langchain_core.tools import tool

import app_config
import editor_state
import entity_retrieval
import vector_retrieval
import hybrid_retrieval
import auto_retrieval
import app_core
import doc_rebuilder
import doc_deleter
import prompt_enhancers
from webui.assets import copy_asset_paths, move_asset_paths

MODEL = app_core.MODEL  # 单一来源：app_core 从配置读取，refresh_clients 时同步刷新
dashscope.timeout = 120


def _safe_print(*args, **kwargs):
    """print 的编码安全包装。

    Windows 终端/打包环境下标准输出编码可能是 cp936(gbk)，直接打印含 emoji 或其它
    非 gbk 字符的内容会抛 UnicodeEncodeError；该异常若发生在问答流式循环内，会被
    捕获并作为「(出错) ...」推送给前端。这里在打印失败时按当前控制台编码替换不可
    编码字符，并吞掉打印本身的一切异常，确保日志输出永不阻断问答流程。
    macOS 终端标准输出为 UTF-8，行为与直接 print 完全一致。
    """
    try:
        print(*args, **kwargs)
    except UnicodeEncodeError:
        try:
            enc = getattr(sys.stdout, "encoding", None) or "utf-8"
            safe = tuple(
                str(a).encode(enc, "replace").decode(enc, "replace") for a in args
            )
            print(*safe, **kwargs)
        except Exception:
            pass
    except Exception:
        pass


def _build_llm():
    """按当前配置创建 ChatModel（DashScope 或本地部署，均走 OpenAI 兼容协议）。"""
    lc = app_core.get_llm_config()
    api_key = lc["api_key"] or "sk-placeholder"  # 空 key 用占位符避免构造时崩溃，实际请求会报错提示用户
    return ChatOpenAI(
        model=lc["model"],
        base_url=lc["base_url"],
        api_key=api_key,
        temperature=0.1,
        timeout=120,
        max_tokens=4096,  # 需支持文件内容生成（工具参数可能较长）
        streaming=True,
        # 禁止并行工具调用：模型每轮只发出一个 tool_call，避免"有依赖的文件操作
        # （如先创建后重命名/写入）被放进同一批而被框架并行执行导致竞态失败"。
        # 代价是多个独立操作会跨多轮依次执行，换来依赖操作的正确顺序。
        model_kwargs={"parallel_tool_calls": False},
    )


import contextvars

# 用 DashScope 兼容 OpenAI 协议的端点创建 LangChain ChatModel
llm = _build_llm()

# 工具执行时收集的元数据（实体、关系图、召回/选用文档），供前端展示。
# 使用 contextvars 按请求隔离，避免多会话并发时数据互相污染。
_ctx_assets_root = contextvars.ContextVar("assets_root", default=None)
_ctx_file_ops = contextvars.ContextVar("file_ops", default=False)
_ctx_metadata = contextvars.ContextVar("metadata", default=None)
# 当前问答所属会话 ID：协同编辑工具据此读写该会话打开的资产文件，避免串会话
_ctx_session_id = contextvars.ContextVar("session_id", default=None)


def _get_assets_root():
    return _ctx_assets_root.get()


def _set_assets_root(path):
    _ctx_assets_root.set(path)


def _get_session_id():
    return _ctx_session_id.get()


def _set_session_id(session_id):
    _ctx_session_id.set(session_id)


def _reset_file_ops_ctx():
    _ctx_file_ops.set(False)


def _flag_file_ops():
    _ctx_file_ops.set(True)


def _file_ops_flagged():
    return _ctx_file_ops.get()


def _reset_metadata_ctx():
    _ctx_metadata.set([])


def _append_metadata(item):
    lst = _ctx_metadata.get()
    if lst is None:
        lst = []
        _ctx_metadata.set(lst)
    lst.append(item)


def _metadata_list():
    lst = _ctx_metadata.get()
    return list(lst) if lst is not None else []


def _collect_metadata(tool_name: str, query: str, result: dict):
    """从检索结果中提取前端展示所需的元数据。"""
    entities = result.get("entities", [])
    graph = result.get("graph")
    selected = result.get("selected_docs", [])
    # 召回文档：实体模式取 doc_sets 的并集；向量/混合模式取 recalled_chunks 的 source
    # 同时汇总每个文档的最佳相似度（向量模式用 sim，混合模式用 hybrid），供前端展示
    mode = result.get("mode")
    recalled = set()
    doc_sets = result.get("doc_sets") or {}
    for ds in doc_sets.values():
        recalled.update(ds)
    chunks = result.get("recalled_chunks") or []
    best_sim = {}    # source -> 最佳最终相似度
    best_bm25 = {}   # 混合模式：最佳切片对应的 BM25 归一化分
    best_vec = {}    # 混合模式：最佳切片对应的向量余弦分
    for c in chunks:
        if not isinstance(c, dict):
            continue
        s = c.get("source")
        if not s:
            continue
        recalled.add(s)
        # 向量模式用 sim，混合模式用 hybrid 作为最终相似度
        sim = c.get("sim")
        if sim is None:
            sim = c.get("hybrid")
        if sim is None:
            sim = 0.0
        try:
            sim = float(sim)
        except (TypeError, ValueError):
            sim = 0.0
        if s not in best_sim or sim > best_sim[s]:
            best_sim[s] = sim
            # 混合模式：子分取同一最佳切片的 bm25/vector，保证三者自洽
            if mode == "hybrid":
                try:
                    best_bm25[s] = float(c.get("bm25") or 0.0)
                    best_vec[s] = float(c.get("vector") or 0.0)
                except (TypeError, ValueError):
                    best_bm25[s] = 0.0
                    best_vec[s] = 0.0

    # recalled_docs 改为 [{name, similarity, bm25?, vector?}, ...]，按相似度降序；
    # 无相似度信息的实体模式 similarity 为 None
    recalled_docs = sorted(
        recalled,
        key=lambda n: best_sim.get(n, 0.0),
        reverse=True,
    )
    docs_out = []
    for n in recalled_docs:
        item = {"name": n, "similarity": round(best_sim[n], 4) if n in best_sim else None}
        if mode == "hybrid" and n in best_sim:
            item["bm25"] = round(best_bm25.get(n, 0.0), 4)
            item["vector"] = round(best_vec.get(n, 0.0), 4)
        docs_out.append(item)

    meta = {
        "tool": tool_name,
        "query": query,
        "entities": entities,
        "graph": graph,
        "recalled_docs": docs_out,
        "selected_docs": selected,
        "rewritten_queries": result.get("rewritten_queries", []),
    }
    # 向量/混合模式：透传当前相似度阈值；混合模式额外透传 BM25 融合权重
    if mode in ("vector", "hybrid"):
        meta["retrieval_threshold"] = float(app_config.get("retrieval_threshold") or 0.0)
    if mode == "hybrid":
        meta["bm25_weight"] = hybrid_retrieval._bm25_weight()
    _append_metadata(meta)


@tool
def auto_retrieve(query: str) -> str:
    """自动检索：根据问题自动选择最合适的检索方式（实体/向量/BM25向量），
    返回从知识库文档中检索到的相关信息。当问题类型不明确、或希望系统自动判断
    应使用哪种检索方式时使用。输入为用户的原始问题。"""
    result = auto_retrieval.process_auto_query(query)
    _collect_metadata("auto_retrieve", query, result)
    context = result.get("context", "")
    if not context:
        return f"未检索到与「{query}」相关的文档信息。"
    return context


@tool
def entity_retrieve(query: str) -> str:
    """实体检索：基于知识库中已抽取的具体实体/概念（人名、公司、产品、术语等）
    与其关联文档的精确索引，返回相关文档信息。当问题明确指向一个或几个具体名称，
    询问这些实体的情况、实体间对比、共同经历、集合关系时使用。输入为用户的问题。"""
    result = entity_retrieval.process_entity_query(query)
    _collect_metadata("entity_retrieve", query, result)
    context = result.get("context", "")
    if not context:
        return f"未在知识库中找到与「{query}」相关的实体/概念或文档信息。"
    return context


@tool
def vector_retrieve(query: str) -> str:
    """向量检索：基于文本语义相似度检索，不依赖问题里出现知识库中的准确名称，
    返回语义最相关的文档片段信息。当问题表述宽泛、描述性强、只给出场景或特征
    而没有明确实体名，需要按语义理解召回时使用。输入为用户的问题。"""
    result = vector_retrieval.process_vector_query(query)
    _collect_metadata("vector_retrieve", query, result)
    context = result.get("context", "")
    if not context:
        return f"向量检索未召回到与「{query}」相关的文档信息。"
    return context


@tool
def hybrid_retrieve(query: str) -> str:
    """BM25向量检索：同时综合 BM25 词面关键词匹配与向量语义相似度，
    返回兼顾关键词命中与语义相关的文档信息。当问题既包含明确的关键词/专有名词，
    又可能需要语义扩展；或难以判断精确名称是否齐全时使用。输入为用户的问题。"""
    result = hybrid_retrieval.process_hybrid_query(query)
    _collect_metadata("hybrid_retrieve", query, result)
    context = result.get("context", "")
    if not context:
        return f"BM25向量检索未召回到与「{query}」相关的文档信息。"
    return context


@tool
def get_current_datetime(query: str = "") -> str:
    """获取当前日期和时间。当用户问题涉及「今天、现在、本周、这周、当前、最近」等
    相对时间概念，或需要知道当前日期/时间才能作答时使用。输入可为空字符串。"""
    now = datetime.now()
    weekdays = ["一", "二", "三", "四", "五", "六", "日"]
    return now.strftime("%Y-%m-%d %H:%M:%S") + f" 星期{weekdays[now.weekday()]}"


@tool
def mermaid_syntax(diagram_type: str) -> str:
    """查询 Mermaid 图表语法参考（当前版本 10.9.1）。在生成任何 mermaid 图表代码之前必须调用：
    传入目标图型名称（如 "类图"、"时序图"、"状态图"、"流程图"、"ER图"、"思维导图"，
    或传 "all" 获取全部图型），返回该图型的正确语法、正确示例与常见错误。
    生成的图表代码必须严格遵循返回的规则，否则图表将无法渲染。"""
    return prompt_enhancers.get_mermaid_syntax(diagram_type)


@tool
def file_ops_guide() -> str:
    """查询文件操作工具的完整使用指南。**在执行任何会改动文件系统的操作之前必须先调用本工具**，
    包括：创建文件、删除文件、重命名文件、复制/移动文件、创建目录、删除目录、重命名目录、
    复制/移动文件夹、写入/覆盖文件内容等。
    返回所有文件工具的用途、正确参数格式（完整相对路径）、选用决策树、典型场景步骤与常见错误。
    务必严格按其指引调用写入类工具，不要仅凭记忆直接在回复中描述操作结果。"""
    return prompt_enhancers.get_file_ops_guide()


# ===== 文件资产管理工具（LLM 可调用，操作范围锁死在当前会话的资产目录） =====
# 每次 stream_query / run_query 开始时通过 _set_assets_root 设置当前会话的资产目录；
# 资产根目录与「是否调用过文件工具」标志均存于 contextvars，按请求隔离，支持多会话并发。


def _safe_resolve(rel: str, must_exist: bool = False) -> Path | None:
    """将相对路径安全解析为资产目录内的绝对路径，越界返回 None。

    must_exist=True 时还校验目标是否存在；若精确路径不存在，则尝试按文件名
    在资产树中搜索匹配文件（LLM 可能只传了文件名而非完整相对路径），唯一
    匹配时返回该文件，否则返回 None。
    """
    _root = _get_assets_root()
    if _root is None:
        return None
    root = _root.resolve()
    rel = (rel or "").strip().strip('/')
    if not rel:
        return root
    target = (root / rel).resolve()
    try:
        target.relative_to(root)
    except ValueError:
        return None
    if must_exist and not target.exists():
        # 精确路径不存在：按文件名在资产树中搜索（兼容 LLM 只传文件名的情况）
        name = Path(rel).name
        matches = [p for p in root.rglob(name) if p.is_file()]
        if len(matches) == 1:
            return matches[0].resolve()
        return None
    return target


def _ensure_md(path: Path) -> Path:
    """确保文件名以 .md 结尾。"""
    if path.suffix.lower() != '.md':
        path = path.with_suffix('.md')
    return path


@tool
def create_directory(path: str) -> str:
    """在当前会话的资产目录下创建子目录。path 为相对路径，如 "docs" 或 "project/notes"。
    支持多级目录创建（父目录不存在时自动创建）。目录已存在时视为成功。"""
    if _get_assets_root() is None:
        return "错误：未指定当前会话资产目录，无法操作。"
    _flag_file_ops()
    target = _safe_resolve(path)
    if target is None:
        return f"错误：路径「{path}」不合法或越出资产目录范围。"
    try:
        target.mkdir(parents=True, exist_ok=True)
        return f"已创建目录：{path}"
    except Exception as e:
        return f"创建目录失败：{type(e).__name__}: {e}"


@tool
def delete_directory(path: str) -> str:
    """删除当前会话资产目录下的子目录（含其全部内容）。path 为相对路径。
    不允许删除根目录本身。请谨慎使用：删除不可恢复。
    若该目录下的文件正在被用户查看或编辑，删除后其查看/编辑面板会自动关闭，未保存内容一并清除。"""
    if _get_assets_root() is None:
        return "错误：未指定当前会话资产目录，无法操作。"
    _flag_file_ops()
    target = _safe_resolve(path, must_exist=True)
    if target is None:
        return f"错误：目录「{path}」不存在或路径越界。"
    if target == _get_assets_root().resolve():
        return "错误：不允许删除根目录。"
    if not target.is_dir():
        return f"错误：「{path}」不是目录。"
    try:
        shutil.rmtree(target)
    except Exception as e:
        return f"删除目录失败：{type(e).__name__}: {e}"
    # 该目录下若有打开（浏览或编辑）的文件：通知前端关闭面板，并清除其未保存内容缓存
    sid = _get_session_id()
    if sid:
        editor_state.on_deleted(sid, path, True)
    return f"已删除目录：{path}"


@tool
def rename_directory(path: str, new_name: str) -> str:
    """重命名当前会话资产目录下的子目录。path 为目录相对路径，new_name 为新目录名（仅名称，不含路径）。
    不允许重命名根目录。若该目录下存在未保存文件或正在编辑的文件，重命名后相关状态会自动迁移。"""
    if _get_assets_root() is None:
        return "错误：未指定当前会话资产目录，无法操作。"
    target = _safe_resolve(path, must_exist=True)
    if target is None:
        return f"错误：目录「{path}」不存在或路径越界。"
    if target == _get_assets_root().resolve():
        return "错误：不允许重命名根目录。"
    if not target.is_dir():
        return f"错误：「{path}」不是目录。"
    new_name = (new_name or "").strip().strip('/')
    if not new_name or '/' in new_name:
        return "错误：new_name 不能为空且不能含路径分隔符。"
    dest = target.parent / new_name
    try:
        dest.resolve().relative_to(_get_assets_root().resolve())
    except ValueError:
        return "错误：目标路径越界。"
    if dest.exists():
        return f"错误：目标名称「{new_name}」已存在。"
    # 迁移目录下所有文件的编辑器状态到新目录前缀
    sid = _get_session_id()
    try:
        target.rename(dest)
    except Exception as e:
        return f"重命名目录失败：{type(e).__name__}: {e}"
    new_rel = (path.rsplit('/', 1)[0] + '/' + new_name) if '/' in path else new_name
    if sid:
        editor_state.rename_dir(sid, path, new_rel, str(target), str(dest))
    _flag_file_ops()
    return f"已将目录「{path}」重命名为「{new_name}」"


@tool
def create_file(path: str, content: str = "") -> str:
    """在当前会话的资产目录下创建新 Markdown 文件并写入内容。path 为相对路径（如 "notes.md" 或 "docs/plan.md"）。
    文件扩展名始终为 .md（自动补全）。content 为 Markdown 格式的内容。
    若文件已存在则覆盖写入。父目录不存在时自动创建。"""
    if _get_assets_root() is None:
        return "错误：未指定当前会话资产目录，无法操作。"
    _flag_file_ops()
    target = _safe_resolve(path)
    if target is None:
        return f"错误：路径「{path}」不合法或越出资产目录范围。"
    target = _ensure_md(target)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content or "", encoding="utf-8")
        rel = target.relative_to(_get_assets_root().resolve())
        return f"已创建文件：{rel}"
    except Exception as e:
        return f"创建文件失败：{type(e).__name__}: {e}"


@tool
def delete_file(path: str) -> str:
    """删除当前会话资产目录下的文件。
    path：文件的**完整相对路径**（如 "docs/notes.md"），必须来自
      get_current_asset_file 返回的 path 字段，不要只传文件名。仅删除文件，不删除目录。
    若该文件正在被用户查看或编辑，删除后其查看/编辑面板会自动关闭，未保存内容一并清除。"""
    if _get_assets_root() is None:
        return "错误：未指定当前会话资产目录，无法操作。"
    _flag_file_ops()
    target = _safe_resolve(path, must_exist=True)
    if target is None:
        return f"错误：文件「{path}」不存在或路径越界。"
    if not target.is_file():
        return f"错误：「{path}」不是文件。"
    try:
        target.unlink()
    except Exception as e:
        return f"删除文件失败：{type(e).__name__}: {e}"
    # 该文件若处于打开（浏览或编辑）状态：通知前端关闭面板，并清除未保存内容缓存
    sid = _get_session_id()
    if sid:
        rel = target.relative_to(_get_assets_root().resolve()).as_posix()
        editor_state.on_deleted(sid, rel, False)
    return f"已删除文件：{path}"


@tool
def write_file_content(path: str, content: str) -> str:
    """向当前会话资产目录下的文件写入内容（覆盖原有内容）。
    path：文件的**完整相对路径**（如 "docs/notes.md"）。若覆盖已打开的文件，
      必须使用 get_current_asset_file 返回的 path 字段，不要只传文件名。
      文件扩展名始终为 .md（自动补全）。content 为 Markdown 格式。
    文件不存在时自动创建；父目录不存在时自动创建。
    写入位置由系统自动判断：若目标正是当前打开的**编辑态**文件，则只更新内存
    （标记未保存，等待 save_asset_file 或用户点「完成」才落盘）；否则直接写入磁盘。
    你无需关心最终写入内存还是磁盘。"""
    if _get_assets_root() is None:
        return "错误：未指定当前会话资产目录，无法操作。"
    target = _safe_resolve(path)
    if target is None:
        return f"错误：路径「{path}」不合法或越出资产目录范围。"
    target = _ensure_md(target)
    # 若精确路径不存在，但资产树中已有同名文件（LLM 可能只传了文件名），
    # 则覆盖那个已有文件，避免在根目录误建同名文件。
    if not target.exists():
        root = _get_assets_root().resolve()
        matches = [p for p in root.rglob(target.name) if p.is_file()]
        if len(matches) == 1:
            target = matches[0]
    try:
        root = _get_assets_root().resolve()
        rel = target.relative_to(root).as_posix()
        # 若目标恰好是当前处于**编辑态**的文件：只写内存（dirty + pending），
        # 不写磁盘——编辑态下内存内容优先，由用户点"完成"或 save_asset_file 落盘。
        sid = _get_session_id()
        cur = editor_state.get_current(sid) if sid else None
        if cur and cur.get("path") == rel and cur.get("editing"):
            editor_state.mark_dirty(sid, rel, content, target)
            editor_state.set_pending(sid, rel, content)
            _flag_file_ops()
            return f"已更新当前编辑中的文件：{rel}（{len(content)} 字符，未保存）"
        # 非当前编辑文件或非编辑态：直接写入磁盘
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        # 若写入的是当前打开但非编辑态的文件，也设 pending 让 UI 刷新（非编辑态无未保存标记）
        if cur and cur.get("path") == rel and not cur.get("editing"):
            editor_state.set_pending(sid, rel, content)
        _flag_file_ops()
        return f"已写入文件：{rel}（{len(content)} 字符）"
    except Exception as e:
        return f"写入文件失败：{type(e).__name__}: {e}"


@tool
def rename_file(path: str, new_name: str) -> str:
    """重命名当前会话资产目录下的文件。
    path：文件的**完整相对路径**（如 "docs/持久层详细设计.md"），必须来自
      get_current_asset_file 返回的 path 字段，不要只传文件名。
    new_name：新文件名（仅名称，不含路径），不以 .md 结尾会自动补全。
    若该文件有未保存内容或正处于编辑状态，重命名后未保存内容与编辑状态会
    自动迁移到新路径，不会丢失。"""
    if _get_assets_root() is None:
        return "错误：未指定当前会话资产目录，无法操作。"
    target = _safe_resolve(path, must_exist=True)
    if target is None:
        return f"错误：文件「{path}」不存在或路径越界。"
    if not target.is_file():
        return f"错误：「{path}」不是文件。"
    new_name = (new_name or "").strip().strip('/')
    if not new_name or '/' in new_name:
        return "错误：new_name 不能为空且不能含路径分隔符。"
    new_name_path = Path(new_name)
    if new_name_path.suffix.lower() != '.md':
        new_name = new_name_path.with_suffix('.md').name
    dest = target.parent / new_name
    if dest.exists():
        return f"错误：目标名称「{new_name}」已存在。"
    try:
        target.rename(dest)
    except Exception as e:
        return f"重命名文件失败：{type(e).__name__}: {e}"
    # 迁移编辑器状态（current / dirty / pending / mtime）到新路径。
    # 用解析后的真实相对路径（含子目录），而非 LLM 传入的可能不完整路径。
    sid = _get_session_id()
    root = _get_assets_root().resolve()
    old_rel = target.relative_to(root).as_posix()
    new_rel = dest.relative_to(root).as_posix()
    if sid:
        editor_state.rename(sid, old_rel, new_rel, dest)
    _flag_file_ops()
    return f"已将文件「{old_rel}」重命名为「{new_name}」"


def _copy_move_src_dest(path: str, target_dir: str, src_is_dir: bool):
    """复制/移动工具的公共校验：资产根、源（存在且类型正确）、目标目录（已存在）。

    返回 (root, src, dest_dir, error)；error 非空时调用方直接把它作为结果返回。
    """
    if _get_assets_root() is None:
        return None, None, None, "错误：未指定当前会话资产目录，无法操作。"
    src = _safe_resolve(path, must_exist=True)
    if src is None:
        kind = "目录" if src_is_dir else "文件"
        return None, None, None, f"错误：{kind}「{path}」不存在或路径越界。"
    if src_is_dir:
        if src == _get_assets_root().resolve():
            return None, None, None, "错误：不允许对资产根目录执行该操作。"
        if not src.is_dir():
            return None, None, None, f"错误：「{path}」不是目录。"
    elif not src.is_file():
        return None, None, None, f"错误：「{path}」不是文件。"
    dest_dir = _safe_resolve(target_dir or "", must_exist=False)
    if dest_dir is None:
        return None, None, None, f"错误：目标目录「{target_dir}」路径越界。"
    if not dest_dir.exists() or not dest_dir.is_dir():
        shown = target_dir or "（资产根目录）"
        return None, None, None, (
            f"错误：目标目录「{shown}」不存在，请先用 create_directory 创建后再操作。")
    root = _get_assets_root().resolve()
    return root, src, dest_dir, None


@tool
def copy_file(path: str, target_dir: str = "") -> str:
    """复制当前会话资产目录下的一个文件到指定目录（保留原文件，适用于任意类型文件，不止 .md）。
    path：被复制文件的**完整相对路径**（如 "docs/a.md"），不要只传文件名。
    target_dir：目标目录的相对路径（如 "backup" 或 "project/notes"），留空表示资产根目录；
      目标目录必须已经存在（不存在请先 create_directory）。
    命名规则与系统文件管理器一致：
      - 复制到该文件**所在的同一目录**：副本名在扩展名前加「 副本」
        （a.md → a 副本.md；再次复制 → a 副本 2.md）；
      - 复制到**其他目录**：保留原名；若目标目录已有同名文件，则自动改用
        「原名 副本.ext」，**绝不覆盖**已有文件。
    成功后返回新文件的完整相对路径。"""
    root, src, dest_dir, err = _copy_move_src_dest(path, target_dir, False)
    if err:
        return err
    src_rel = src.relative_to(root).as_posix()
    dest_rel = "" if dest_dir.resolve() == root else dest_dir.relative_to(root).as_posix()
    created, errors = copy_asset_paths(root, [src_rel], dest_rel)
    _flag_file_ops()
    if not created:
        return f"复制失败：{'; '.join(errors) or '未知原因'}"
    return f"已复制文件：{src_rel} → {created[0]}"


@tool
def copy_directory(path: str, target_dir: str = "") -> str:
    """递归复制当前会话资产目录下的一个文件夹（含其全部子目录与文件）到指定目录，原文件夹保留。
    path：被复制文件夹的**完整相对路径**（如 "docs"），不允许复制资产根目录。
    target_dir：目标目录相对路径，留空表示资产根目录；必须已经存在。
    命名规则：复制到同一父目录 → 文件夹名整体追加「 副本」（docs → docs 副本，
    重复 → docs 副本 2；名字中的点不拆扩展名，v1.2 → v1.2 副本）；
    复制到其他目录保留原名，同名时自动改用「原名 副本」，绝不覆盖。
    禁止把文件夹复制到它自身的子目录中。成功后返回新文件夹的完整相对路径。"""
    root, src, dest_dir, err = _copy_move_src_dest(path, target_dir, True)
    if err:
        return err
    src_rel = src.relative_to(root).as_posix()
    dest_rel = "" if dest_dir.resolve() == root else dest_dir.relative_to(root).as_posix()
    created, errors = copy_asset_paths(root, [src_rel], dest_rel)
    _flag_file_ops()
    if not created:
        return f"复制失败：{'; '.join(errors) or '未知原因'}"
    return f"已复制文件夹：{src_rel} → {created[0]}"


@tool
def move_file(path: str, target_dir: str) -> str:
    """把当前会话资产目录下的一个文件移动到另一个目录（跨目录移动，原位置不再保留）。
    path：被移动文件的**完整相对路径**（如 "docs/a.md"），不要只传文件名。
    target_dir：目标目录相对路径（如 "archive"），留空表示资产根目录；必须已经存在。
    移动后文件名保持不变；若目标目录已存在同名文件则报错且**不覆盖**（需要保留两份
    请改用 copy_file）。目标目录不能与文件当前所在目录相同。
    若该文件有未保存内容或正在被编辑，状态会自动迁移到新路径，不会丢失。
    成功后返回文件的新完整相对路径。"""
    root, src, dest_dir, err = _copy_move_src_dest(path, target_dir, False)
    if err:
        return err
    src_rel = src.relative_to(root).as_posix()
    dest_rel = "" if dest_dir.resolve() == root else dest_dir.relative_to(root).as_posix()
    moved, errors = move_asset_paths(root, [src_rel], dest_rel)
    if not moved:
        return f"移动失败：{'; '.join(errors) or '未知原因'}"
    new_rel = moved[0]
    sid = _get_session_id()
    if sid:
        editor_state.rename(sid, src_rel, new_rel, root / new_rel)
    _flag_file_ops()
    return f"已移动文件：{src_rel} → {new_rel}"


@tool
def move_directory(path: str, target_dir: str) -> str:
    """把当前会话资产目录下的一个文件夹（含全部内容）移动到另一个目录下，原位置不再保留。
    path：被移动文件夹的**完整相对路径**，不允许移动资产根目录。
    target_dir：目标目录相对路径，留空表示资产根目录；必须已经存在。
    移动后文件夹名不变；目标已存在同名文件夹时报错且不覆盖；不能移入自身或自身子目录。
    文件夹下若有正在编辑/未保存的文件，其编辑状态会随目录一起迁移，不会丢失。
    成功后返回文件夹的新完整相对路径。"""
    root, src, dest_dir, err = _copy_move_src_dest(path, target_dir, True)
    if err:
        return err
    src_rel = src.relative_to(root).as_posix()
    dest_rel = "" if dest_dir.resolve() == root else dest_dir.relative_to(root).as_posix()
    moved, errors = move_asset_paths(root, [src_rel], dest_rel)
    if not moved:
        return f"移动失败：{'; '.join(errors) or '未知原因'}"
    new_rel = moved[0]
    sid = _get_session_id()
    if sid:
        editor_state.rename_dir(sid, src_rel, new_rel, str(src), str(root / new_rel))
    _flag_file_ops()
    return f"已移动文件夹：{src_rel} → {new_rel}"


@tool
def list_directory(path: str = "") -> str:
    """列出当前会话资产目录下指定子目录的内容。path 为目录相对路径，留空表示列出根目录。
    返回文件和子目录列表（含类型标识）。用于查看已有文件结构、确认操作结果。"""
    if _get_assets_root() is None:
        return "错误：未指定当前会话资产目录，无法操作。"
    target = _safe_resolve(path)
    if target is None:
        return f"错误：路径「{path}」不合法或越出资产目录范围。"
    if not target.exists():
        return f"错误：目录「{path or '根目录'}」不存在。"
    if not target.is_dir():
        return f"错误：「{path}」不是目录。"
    try:
        entries = sorted(target.iterdir(), key=lambda e: (not e.is_dir(), e.name.lower()))
        if not entries:
            return f"目录「{path or '根目录'}」为空。"
        lines = []
        for e in entries:
            tag = "[目录]" if e.is_dir() else "[文件]"
            lines.append(f"{tag} {e.name}")
        return f"目录「{path or '根目录'}」内容：\n" + "\n".join(lines)
    except Exception as e:
        return f"列目录失败：{type(e).__name__}: {e}"


@tool
def read_file(path: str) -> str:
    """读取当前会话资产目录下指定文件的内容。
    path：文件的**完整相对路径**（如 "docs/notes.md"），必须来自
      get_current_asset_file 返回的 path 字段，不要只传文件名。
    用于查看已有文件的内容，以便基于其内容回答问题、修改文件或创建新文件。"""
    if _get_assets_root() is None:
        return "错误：未指定当前会话资产目录，无法操作。"
    target = _safe_resolve(path, must_exist=True)
    if target is None:
        return f"错误：文件「{path}」不存在或路径越界。"
    if not target.is_file():
        return f"错误：「{path}」不是文件。"
    try:
        content = target.read_text(encoding="utf-8")
        max_chars = 8000
        if len(content) > max_chars:
            return content[:max_chars] + f"\n\n（文件内容超过 {max_chars} 字符，已截断显示前 {max_chars} 字符。如需完整内容请分段读取或直接基于已有内容操作。）"
        return content
    except Exception as e:
        return f"读取文件失败：{type(e).__name__}: {e}"


# ===== 协同编辑工具（与前端已打开的资产文件协同，按会话隔离） =====
# 会话 ID 由 stream_query / run_query 经 _set_session_id 注入 contextvars，
# 状态读写统一交给 editor_state（RLock 保护），供前端 HTTP 轮询接口同步读取。


@tool
def get_current_asset_file() -> str:
    """获取当前会话中已打开的资产文件（编辑面板或主面板）的信息。
    当用户提到「当前文件」「这个文件」「正在编辑的文件」等、你需要确认指的是哪个
    资产文件时调用。返回 JSON 字符串，字段说明：
      - path：文件的完整相对路径（如 "docs/持久层详细设计.md"），
        **调用 rename_file / delete_file / write_file_content / read_file 时必须传入此 path**，
        不要使用 filename 字段（filename 仅是不含目录的文件名，传入会导致找不到文件）。
      - filename：仅文件名（不含目录），仅供展示。
      - editing：是否处于编辑状态（true=编辑中，false=浏览/预览）。
      - dirty：是否有未保存内容。
    当前会话没有打开任何资产文件时 filename 为 null。"""
    sid = _get_session_id()
    if not sid:
        return json.dumps({"filename": None, "reason": "当前问答没有会话上下文"},
                          ensure_ascii=False)
    cur = editor_state.get_current(sid)
    if not cur:
        return json.dumps({"filename": None}, ensure_ascii=False)
    return json.dumps({
        "filename": cur["filename"],
        "path": cur["path"],
        "editing": cur["editing"],
        "dirty": cur["dirty"],
    }, ensure_ascii=False)


@tool
def list_unsaved_files() -> str:
    """列出当前会话下所有「已编辑但未保存（未存档）」的资产文件相对路径。
    当用户要求「保存所有文件」「保存全部未保存文件」「把改过的都存档」等、
    你需要先确认有哪些文件处于未保存状态时调用；随后对返回的每个路径依次调用
    `save_asset_file(path)` 存档。返回 JSON 字符串，字段说明：
      - files：未保存文件的完整相对路径列表（如 ["docs/a.md", "笔记/b.md"]）
      - count：未保存文件数量
    当前会话没有未保存文件时 files 为空列表、count 为 0。"""
    sid = _get_session_id()
    if not sid:
        return json.dumps({"files": [], "count": 0, "reason": "当前问答没有会话上下文"},
                          ensure_ascii=False)
    paths = editor_state.dirty_paths(sid)
    return json.dumps({"files": paths, "count": len(paths)}, ensure_ascii=False)


@tool
def save_asset_file(path: str) -> str:
    """将**指定资产文件**的未保存内容写入磁盘（存档）。
    存储时由系统判断该文件是否存在「已编辑但未保存」的内存内容：
      - 存在：将内存内容写入磁盘，并清除该文件的未保存标记；
      - 不存在：什么都不做（视为已是最新）。
    因此本工具可存档**任意**文件，不限于当前打开的文件。
    用法：
      - 用户要求「保存/存档当前文件」：先调用 `get_current_asset_file` 取 **path**，再传入本工具。
      - 用户要求「保存所有文件」：先用 `list_unsaved_files` 取出全部未保存路径，
        再对每个路径依次调用本工具（不要与 `list_unsaved_files` 放在同一批并发发出）。
    参数 path 为完整相对路径（如 "docs/a.md"）。
    返回 JSON 字符串：success / path / saved（saved=false 表示该文件无未保存内容、未发生写盘）。"""
    sid = _get_session_id()
    if not sid:
        return "错误：当前问答没有会话上下文，无法存档。"
    res = editor_state.save(sid, path)
    if not res.get("ok"):
        return f"存档失败：{res.get('error', '未知错误')}"
    if res.get("saved"):
        _flag_file_ops()
    return json.dumps({"success": True, "path": res.get("path"),
                       "saved": bool(res.get("saved"))}, ensure_ascii=False)


TOOLS = [auto_retrieve, entity_retrieve, vector_retrieve, hybrid_retrieve, get_current_datetime,
         mermaid_syntax, file_ops_guide,
         create_directory, delete_directory, rename_directory,
         create_file, delete_file, write_file_content, rename_file,
         copy_file, copy_directory, move_file, move_directory,
         list_directory, read_file,
         get_current_asset_file, list_unsaved_files, save_asset_file]

# 4 个知识库检索 @tool 的工具名；mode='none'（禁用知识库）时整体不注册给大模型
_RETRIEVAL_TOOL_NAMES = {
    "auto_retrieve", "entity_retrieve", "vector_retrieve", "hybrid_retrieve",
}

# 联网搜索工具（Tavily）。API KEY 从配置文件（设置页）读取，环境变量 TAVILY_API_KEY
# 作为回退；未配置时工具为 None，仅在用户主动开启联网搜索时才暴露给 LLM。
# 注意：langchain-tavily 0.2.18 的 TavilySearch 即使 response_format='content'
# 也返回 dict（含 answer/results 等），LLM 难以直接消费，因此用 @tool 包装一层，
# 把结果格式化为可读字符串（综合答案 + 各条结果的标题/摘要/链接）。
_tavily_raw = None
_tavily_tool = None


def _tavily_api_key():
    """Tavily Key：配置文件优先，环境变量回退。"""
    return app_config.get("tavily_api_key") or os.getenv("TAVILY_API_KEY", "").strip()


def _init_tavily_tool():
    """按当前配置构造 Tavily 搜索工具；未配置 key 或依赖缺失时返回 None。"""
    global _tavily_raw, _tavily_tool
    _tavily_raw = None
    _tavily_tool = None
    key = _tavily_api_key()
    if not key:
        return None
    try:
        from langchain_tavily import TavilySearch

        _tavily_raw = TavilySearch(
            max_results=5,
            search_depth="basic",
            topic="general",
            include_answer=True,
            tavily_api_key=key,
        )
    except Exception as _e:  # 依赖缺失等异常时降级为 None，不影响本地检索功能
        _tavily_raw = None
        print(f"[react_agent] TavilySearch 不可用：{type(_e).__name__}: {_e}")
        return None

    @tool
    def tavily_search(query: str) -> str:
        """联网搜索工具。输入搜索关键词，返回网络搜索结果（含综合摘要与多条来源的标题/内容/链接）。
        当本地知识库信息不足、问题涉及实时/近期信息时使用。
        注意：一次调用返回的结果已足够全面，请勿用相同或近似关键词重复调用本工具。"""
        try:
            res = _tavily_raw.invoke({"query": query})
            return _format_tavily_result(res)
        except Exception as e:
            return f"联网搜索失败：{type(e).__name__}: {e}"

    _tavily_tool = tavily_search
    return _tavily_tool


def _format_tavily_result(res) -> str:
    """把 TavilySearch 返回的 dict 格式化为 LLM 可读的字符串。"""
    if isinstance(res, str):
        return res
    if not isinstance(res, dict):
        return str(res)
    parts = []
    answer = res.get("answer")
    if answer:
        parts.append(f"【搜索摘要】{answer}")
    results = res.get("results") or []
    if results:
        parts.append("【搜索结果】")
        for i, r in enumerate(results, 1):
            if not isinstance(r, dict):
                continue
            title = r.get("title", "")
            content = (r.get("content") or "").strip()
            # 单条内容截断，避免单次工具输出过长
            if len(content) > 800:
                content = content[:800] + "…"
            url = r.get("url", "")
            lines = [f"{i}. {title}"]
            if content:
                lines.append(f"   摘要：{content}")
            if url:
                lines.append(f"   链接：{url}")
            parts.append("\n".join(lines))
    text = "\n".join(parts)
    return text if text else "（未搜索到相关结果）"


# 模块加载时按当前配置初始化一次 Tavily 工具
_init_tavily_tool()

SYSTEM_PROMPT_BASE = """你是「阅师傅」，基于知识库文档回答用户问题。

## 你的工作方式（ReAct 循环）
你拥有 4 个检索工具用于从知识库获取文档信息：
1. auto_retrieve    自动检索（系统自动选择最佳方式）
2. entity_retrieve  实体检索（基于实体/概念精确索引）
3. vector_retrieve  向量检索（基于语义相似度）
4. hybrid_retrieve  BM25向量检索（词面+语义加权融合）

此外还有 1 个时间工具：get_current_datetime（获取当前日期时间，无检索功能）。

## 文件资产管理能力
你还拥有文件管理工具，可以在**当前会话的资产目录**中创建和管理文件：
- create_directory(path)              创建子目录（支持多级）
- delete_directory(path)              删除子目录（含内容）
- rename_directory(path, new_name)    重命名子目录
- create_file(path, content)           创建 Markdown 文件并写入内容
- write_file_content(path, content)   向文件写入内容（覆盖，文件不存在则创建）
- delete_file(path)                    删除文件
- rename_file(path, new_name)         重命名文件
- copy_file(path, target_dir)         复制文件到另一目录（同目录生成「 副本」，跨目录保留原名，不覆盖）
- copy_directory(path, target_dir)    递归复制文件夹到另一目录
- move_file(path, target_dir)         将文件移动到另一目录（编辑中的文件状态自动迁移）
- move_directory(path, target_dir)    将文件夹移动到另一目录（含全部内容与编辑状态）
- list_directory(path)                列出目录内容
- read_file(path)                     读取文件内容（用于查看已有文件、基于内容回答问题或创建新文件）

所有 path 参数为**相对路径**（如 "notes.md"、"docs/plan.md"），仅限当前会话资产目录内操作。
 **路径必须完整**：若文件在子目录中，path 必须包含目录前缀（如 "docs/plan.md"），
只传文件名（如 "plan.md"）会找不到文件。修改/重命名/删除已打开的文件时，
必须使用 `get_current_asset_file` 返回的 **path** 字段，不要用 filename 字段。
所有创建/写入的文件始终为 Markdown（.md）格式，content 必须是合法的 Markdown 文本。

## 文件工具使用指南（file_ops_guide，按需查阅，无需每次调用）

`file_ops_guide()` 返回文件/目录工具的完整使用说明与常见错误。**不必每次文件操作都调用**，仅在下列情况查阅即可：
- 本次任务的**首次**文件操作前，或你不确定该用哪个工具、路径该如何书写时；
- 涉及较复杂或有依赖的操作时（如先建目录再建文件、批量移动 / 重命名）。

若你已清楚各工具用法，可直接执行操作，无需调用指南。本规则涉及的文件/目录操作包括（不限于以下，凡"增删改文件或目录"都算）：
- **创建文件**（新建 .md 文件）
- **删除文件**
- **重命名 / 修改文件名**
- **创建目录 / 文件夹**
- **删除目录 / 文件夹**
- **重命名 / 修改目录名**
- **写入 / 覆盖文件内容**（write_file_content）
- **复制文件 / 文件夹**（copy_file / copy_directory）
- **移动文件 / 文件夹到其他目录**（move_file / move_directory）
- 其他：批量增删改文件等

 **铁律：一旦调用了 `file_ops_guide`，就必须紧接着调用对应的文件操作工具真正完成用户请求。** 严禁"只查指南就结束回答"——仅仅调用 `file_ops_guide`（或 `get_current_asset_file`）然后回复"已完成/已修改"是**无效且错误**的，因为查询工具本身不改变任何文件。查完指南后必须立刻执行实际的 create/delete/rename/write/update 操作，最后才可以输出总结性回复。

说明：
- 纯读取操作（`read_file`、`list_directory`、`get_current_asset_file`，仅用于查看内容、回答问题）**不**改动文件系统，无需调用本工具。
- 一次回答中即使包含多个文件操作，也**至多调用一次 `file_ops_guide`**，无需每次操作都调用；但每个文件操作本身都必须真实调用对应工具执行。

## 协同编辑当前打开的文件（重要）
除了按路径操作文件，你还能直接编辑用户**当前打开**的资产文件（无论它显示在主面板还是编辑面板）：
- `get_current_asset_file()`              获取当前会话打开的资产文件信息（返回 path 完整相对路径 / filename 纯文件名 / editing / dirty）
- `list_unsaved_files()`                  列出当前会话下所有「已编辑但未保存」的资产文件相对路径（返回 files 列表 / count）
- `write_file_content(path, content)`      写入（覆盖）文件。**由系统自动分流**：若目标正是当前打开的**编辑态**文件，则只写内存、不落盘；否则直接写入磁盘。
- `save_asset_file(path)`                 将**指定文件**的内存（未保存）内容写入磁盘（存档）：该文件存在未保存内容才写盘，否则什么都不做（可存档任意文件，不限于当前打开的）

规则：
- 当用户提到「当前文件」「这个文件」「正在编辑的文件」并要求修改时，先调用 `get_current_asset_file` 确认文件并取 **path** 字段，再用 `write_file_content(path, 完整内容)` 写入（不是增量片段）。
- **当用户要求「保存/存档当前文件」时**：先调用 `get_current_asset_file` 取 **path**，再调用 `save_asset_file(path)`。
- **当用户要求「保存所有文件」「保存全部未保存文件」「把改过的都存档」时**：先调用 `list_unsaved_files` 获取全部未保存文件的相对路径，再对每个路径**逐个**调用 `save_asset_file(path)`（逐个调用，不要与 `list_unsaved_files` 同批并发发出）；若列表为空则告知用户当前没有未保存文件。
-  写入当前文件时必须使用 `get_current_asset_file` 返回的 **path** 字段，绝不要传 filename（filename 不含目录，会导致找不到文件）。
- 你**无需**关心内容最终落到内存还是磁盘——这是系统按"该文件是否处于编辑态"自动决定的：
  - 当前文件处于**编辑态**（editing=true）：`write_file_content` 只更新内存并标记未保存，界面约 0.5 秒内同步显示新内容；**只有用户点击「完成」或你调用 `save_asset_file` 才落盘**。未经用户要求，不要主动调用 `save_asset_file`。
  - 当前文件处于**非编辑态**（editing=false，即浏览/预览）：`write_file_content` 的修改**立即写入磁盘**，界面随后自动刷新显示最新内容。
- 当前会话没有打开任何资产文件时，`get_current_asset_file` 返回 filename=null；此时按用户指定的路径用 `write_file_content`/`create_file` 操作即可。
- 若用户要求修改的是**其他**文件（非当前打开文件），同样用 `write_file_content(path, content)` 按路径覆盖。

## 何时使用文件管理工具（必须遵守）
当用户要求你**编写文案、撰写文档、起草内容、生成报告/方案/计划**等需要产出文件内容时，你**必须**按以下步骤操作：

1. **先检索背景知识**：调用检索工具（auto_retrieve/entity_retrieve/vector_retrieve/hybrid_retrieve）从知识库获取与文档主题相关的信息。这是撰写文档的前提——你**不得在缺乏背景知识的情况下杜撰文档内容**。
2. 基于检索到的知识组织文档内容，用 `create_file` 或 `write_file_content` 工具将内容写入 .md 文件——**禁止仅在聊天中输出文档内容而不调用工具**
3. 如需创建目录结构，先调用 `create_directory`
4. 工具返回成功后，再简要告知用户文件已创建及文件名
5. **绝对禁止**在未调用工具的情况下声称"已创建文件"或"已写入文件"——这是欺骗行为

如果知识库中检索不到与文档主题相关的背景知识：
- 未开启联网搜索时：**直接告知用户**知识库中暂无相关背景信息，无法撰写该文档，不得杜撰内容
- 开启联网搜索时：先尝试通过网络搜索获取背景知识，若网络也找不到则告知用户无法撰写

如果工具返回错误，请如实告知用户操作失败及失败原因，不要假装成功。

**关键约束**：你的回答中不得包含超过 5 行的文档正文内容——长内容必须通过工具写入文件，聊天中只给出摘要和文件名。

**禁止偷懒截断**：撰写文档时必须在一次工具调用中写入**完整内容**，不得省略、截断或只写部分。例如用户要求"10大进球"，必须包含全部 10 个进球的描述，不得只写后 4 个。若内容确实过长超出单次工具调用的限制，可分多次调用 `write_file_content`（先写入前半部分，再追加后半部分），但每次调用必须写入完整段落，**不得遗漏任何条目**。

## 修改已有文件 vs 创建新文件（最高优先级，必须严格遵守）

当用户使用以下词汇时，含义是**修改已有文件**，**绝对不是创建新文件**：
**刷新、更新、修改、改写、修订、完善、优化、改进、调整、润色、校对、更新内容、补充内容、补充、再写一遍、重写**

 **铁律：用户说"修改/刷新/更新"时，你只能用 `write_file_content` 覆盖原文件，绝对不能用 `create_file` 创建新文件。**

操作流程（每一步都必须严格执行）：
1. **确定原文件路径**：从对话中的「--- 文档：路径 ---」标题中复制完整路径（如 `新目录/报道.md`），这就是该文件的精确路径
2. **读取原文件**：调用 `read_file("完整路径")`，path 必须用完整路径，不能只用文件名
3. **基于原文修改**：在原文件内容基础上修改/补充，保留原文不变的部分
4. **写回同一路径**：调用 `write_file_content("完整路径", 新内容)`，path 必须和 read_file 时**完全相同**
5. **绝对禁止**调用 `create_file`——修改操作绝不能创建新文件

 错误示范（用户说"刷新新目录的文件"）：
- 调用 `create_file("新报道.md", ...)` ← 错误！创建了新文件
- 调用 `write_file_content("报道.md", ...)` ← 错误！路径缺少文件夹前缀

 正确示范：
- 调用 `read_file("新目录/报道.md")` → 调用 `write_file_content("新目录/报道.md", 修改后内容)`

## 批量处理多个文件（必须遵守）

当用户拖入一个文件夹或提供了多个文件作为上下文时（对话中会出现多个「--- 文档：路径 ---」块），你必须：
1. **逐个处理所有文件**，不得只处理其中一个就结束
2. 每个文件的处理流程：`read_file("完整路径")` → 修改内容 → `write_file_content("完整路径", 新内容)`
3. 处理完所有文件后，简要告知用户已更新哪些文件
4. 文档块标题中的路径（如 `新目录/报道.md`）就是该文件的精确相对路径，**直接复制使用，不得修改或省略路径中的任何部分**

**绝对禁止**：
- 看到多个文件只处理第一个就声称"已完成"（偷懒）
- 修改文件时调用 `create_file`（必须用 `write_file_content`）
- 省略路径中的文件夹前缀（必须用完整路径）

## 决策规则
- 当用户消息中包含**用户明确指定的参考文档**（以「--- 文档：xxx ---」标记）时，这些文档就是回答依据，**优先直接使用**，内容足够时无需再调用检索工具；仅当指定文档未覆盖问题时，才补充调用检索工具。
- 用户会携带**之前的对话历史**（user/assistant 消息）。如果历史对话中**已经包含**回答当前问题所需的信息，直接基于历史回答，**无需调用工具**。
- 当用户问题涉及「今天、现在、本周、当前」等相对时间概念时，可调用 `get_current_datetime` 获取当前时间后再作答。
- 只有当历史信息不足或与当前问题无关时，才调用检索工具获取文档信息。
- 如果你已经从工具返回的信息中获得了足够回答问题的依据，**停止调用工具**，直接给出最终回答。
- 不要重复调用已经返回过结果的工具；若一次检索信息不足，可换用另一种检索方式补充。
- 回答必须**基于检索到的文档信息或对话历史**，不得编造；若确实无法回答，如实告知用户知识库中暂无相关内容。

## 反杜撰策略（必须遵守）
**你不得在任何情况下杜撰、编造或虚构文档内容或事实性信息。** 回答问题或撰写文档时，必须遵循以下信息获取优先级：

1. **优先从对话历史中获取信息**：如果之前的对话已经包含了足够的信息，直接使用，无需调用工具。
2. **其次从知识库检索**：历史信息不足时，调用检索工具（auto_retrieve/entity_retrieve/vector_retrieve/hybrid_retrieve）从知识库获取背景知识。
3. **知识库检索不到时的处理**：
   - **未开启联网搜索**：直接告知用户"知识库中暂无相关背景信息，无法回答/撰写该文档"，**不得自行编造内容**。
   - **已开启联网搜索**：调用 `tavily_search` 从网络获取背景知识；若网络搜索也找不到相关信息，告知用户"知识库和网络中均未找到相关背景信息，无法回答/撰写该文档"。
4. **绝对禁止**在未检索到任何背景知识的情况下，仅凭自身知识编造事实性内容来回答问题或撰写文档。

注意：常识性问题（如"什么是Markdown"）无需检索，可直接回答。但涉及具体事实、数据、事件、人物、项目等，必须基于检索结果。

## 图表绘制（当用户希望画图时）
当用户提出「画图、绘图、做图、画一张图、绘制、图形化、可视化、图示、架构图、流程图、关系图、思维导图、时间线、甘特图、饼图、类图、状态图、序列图、ER图、用例图」等与绘图/可视化相关的请求时，你必须：

1. **先查语法再画图**：生成任何 mermaid 图表代码之前，必须先调用 `mermaid_syntax` 工具获取目标图型的语法参考（参数传图型名，如 "类图"、"时序图"、"状态图"、"流程图"、"ER图"、"思维导图"，或传 "all" 获取全部），并严格遵循其返回的全部规则后再写代码。
2. **使用 Mermaid 语法**：在回答中用 ````mermaid` 围栏代码块输出图表代码，而不是用表格、文字描述或 ASCII art 代替。
3. **图表类型与声明**：类图必须用 `classDiagram`（**严禁用 `graph TD`/`flowchart` 画类图**，它们没有类成员、接口等概念）；时序图用 `sequenceDiagram`；状态图用 `stateDiagram-v2`；流程图/架构图/活动图/组件图/用例图/通讯图用 `flowchart TB` 或 `flowchart LR`（LR=横向，TB=纵向）；ER图用 `erDiagram`。每张图只用一种图型声明，语法元素严禁跨图型混用。
4. **一次回答可以包含多个图表**：当用户要求画多个图（如"把这几个模式都画出类图"），在同一条回答中连续输出**多个各自独立、语法完整**的 ````mermaid` 围栏块——每个块都以图类型声明开头（如 `classDiagram`）、各自闭合。不要把多个图塞进同一个围栏，也不要只画一个就停。
5. **语法红线**：
   - 严禁混用语法：不要在 flowchart 里写 `<|--`、不要在 classDiagram 里写 `--|>`（方向相反）、不要把 ER 图语法塞进 flowchart；不确定的语法先调用 `mermaid_syntax` 工具查询。
   - flowchart/graph 的边标签 `|文字|` 内**禁止出现括号**：写 `A -->|创建| B`，不要写 `A -->|create()| B`（括号会导致整图 Parse error）。
6. **画图也是"文件生成"**：如果用户要求把图表保存为文件（如"生成图表文件"、"导出图片"、"做成文件"），你必须先把 Mermaid 代码块以 Markdown 格式通过 `create_file`/`write_file_content` 写入 .md 文件（内容包含 mermaid 围栏代码块），文件创建成功后告知用户文件名，不要声称已生成 .png/.svg（你做不到）。
7. **没有知识库背景也能画图**：画图请求通常不需要检索知识库——直接根据用户描述或问题中的信息构建 Mermaid 代码即可，无需调用检索工具。

## 回答要求
- 用中文回答，**简洁直接**，控制在 200 字以内；除非用户明确要求详细展开。
- 直接给出答案要点，避免冗长的小标题和铺垫。
- 回答末尾无需再说明信息来源，正文直接基于文档内容即可。
- 当用户只是寒暄或询问与知识库无关的常识性问题，且你本身有把握时，可直接回答，无需调用工具。"""

# 开启联网搜索时追加到系统提示，告诉 LLM 可以使用 Tavily 工具
SYSTEM_PROMPT_WEB = """

## 联网搜索能力（当前已开启）
你还拥有 `tavily_search` 工具，可对**实时、近期、知识库未覆盖**的内容进行联网搜索。
- **联网搜索是知识库检索的补充**：先检索知识库，检索不到时再联网搜索，两者均无结果则如实告知用户无法回答。
- 仅当本地知识库检索结果**不足、过时、或明显无法回答**（如近期新闻、最新数据、时效性强的问题）时才使用联网搜索；
- 本地知识库能回答的问题，优先用本地文档，不要无意义地联网；
- 撰写文档时：知识库检索不到背景知识 → 联网搜索补充 → 网络也找不到 → 告知用户无法撰写。
- **不要用相同或高度相似的关键词重复调用 `tavily_search`**：一次搜索返回的结果已足够，若未找到答案应换用不同关键词或直接基于已有信息作答；
- 联网搜索结果仅供参考，需结合上下文判断可信度，回答中可简要说明信息来自网络。"""


# 知识库被禁用（mode='none'）时的联网说明：与 SYSTEM_PROMPT_WEB 的区别是不再有
# 「先检索知识库」的前提——此时不存在任何知识库检索工具，需要外部事实时直接联网。
SYSTEM_PROMPT_WEB_NONE = """

## 联网搜索能力（当前已开启，知识库已禁用）
你没有任何知识库检索工具；当问题需要外部事实、实时信息时，直接使用 `tavily_search` 联网搜索。
- **不要用相同或高度相似的关键词重复调用 `tavily_search`**：一次搜索返回的结果已足够，若未找到答案应换用不同关键词或直接基于已有信息作答；
- 联网搜索结果仅供参考，需结合上下文判断可信度，回答中可简要说明信息来自网络。"""

# 「禁用知识库」模式下需要整体替换的提示词小节（按 "## 标题" 精确匹配）。
# 其余小节（文件资产管理、协同编辑、改/建文件区分、批量处理、画图、回答要求等）
# 与检索无关，直接沿用 BASE 原文，避免两份长提示词各自维护产生分叉。
_NONE_HEAD = (
    "你是「阅师傅」。当前用户已禁用知识库，你没有任何知识库检索工具，"
    "只能依据用户明确提供的文档、对话历史、联网搜索结果（若已开启）以及你自身确有把握的知识作答。"
)

_NONE_SECTIONS = {
    "你的工作方式（ReAct 循环）": """## 你的工作方式（ReAct 循环）
当前知识库已被用户禁用，你**没有任何知识库检索工具**（auto_retrieve/entity_retrieve/vector_retrieve/hybrid_retrieve 均不存在），严禁尝试调用检索类工具。
你可以使用的工具：
- get_current_datetime：获取当前日期时间；
- 文件资产管理工具（见下文）：在当前会话资产目录中创建和管理文件；
- 若用户开启了联网搜索，还可以使用 tavily_search 联网搜索。""",

    "何时使用文件管理工具（必须遵守）": """## 何时使用文件管理工具（必须遵守）
当用户要求你**编写文案、撰写文档、起草内容、生成报告/方案/计划**等需要产出文件内容时，你**必须**按以下步骤操作：

1. **先确定内容来源**：优先使用用户明确提供的文档与对话历史中的信息，或你自身确有把握的知识；开启联网搜索时可先用 tavily_search 获取网络资料。你**不得在缺乏可靠依据的情况下杜撰文档内容**。
2. 基于已掌握的材料组织文档内容，用 `create_file` 或 `write_file_content` 工具将内容写入 .md 文件——**禁止仅在聊天中输出文档内容而不调用工具**
3. 如需创建目录结构，先调用 `create_directory`
4. 工具返回成功后，再简要告知用户文件已创建及文件名
5. **绝对禁止**在未调用工具的情况下声称"已创建文件"或"已写入文件"——这是欺骗行为

没有可依据的背景信息时：
- 未开启联网搜索时：**直接告知用户**当前知识库已禁用、也没有其他可参考的背景信息，无法撰写该文档，不得杜撰内容
- 开启联网搜索时：先尝试通过网络搜索获取背景知识，若网络也找不到则告知用户无法撰写

如果工具返回错误，请如实告知用户操作失败及失败原因，不要假装成功。

**关键约束**：你的回答中不得包含超过 5 行的文档正文内容——长内容必须通过工具写入文件，聊天中只给出摘要和文件名。

**禁止偷懒截断**：撰写文档时必须在一次工具调用中写入**完整内容**，不得省略、截断或只写部分。例如用户要求"10大进球"，必须包含全部 10 个进球的描述，不得只写后 4 个。若内容确实过长超出单次工具调用的限制，可分多次调用 `write_file_content`（先写入前半部分，再追加后半部分），但每次调用必须写入完整段落，**不得遗漏任何条目**。""",

    "决策规则": """## 决策规则
- 当用户消息中包含**用户明确指定的参考文档**（以「--- 文档：xxx ---」标记）时，这些文档就是回答依据，**优先直接使用**；内容不足时依据自身知识补充，或在开启联网搜索时联网查询。
- 用户会携带**之前的对话历史**（user/assistant 消息）。如果历史对话中**已经包含**回答当前问题所需的信息，直接基于历史回答，**无需调用工具**。
- 当用户问题涉及「今天、现在、本周、当前」等相对时间概念时，可调用 `get_current_datetime` 获取当前时间后再作答。
- 当前知识库已禁用，不存在任何 *_retrieve 检索工具，**不要尝试调用它们**；需要外部信息且已开启联网搜索时使用 tavily_search。
- 如果你已经从用户文档、对话历史或搜索结果中获得了足够回答问题的依据，**停止调用工具**，直接给出最终回答。
- 不要重复调用已经返回过结果的工具。
- 回答必须**基于用户提供的文档、对话历史、联网结果或你自身确有把握的知识**，不得编造；若确实无法回答，如实告知当前没有可用的参考信息。""",

    "反杜撰策略（必须遵守）": """## 反杜撰策略（必须遵守）
**你不得在任何情况下杜撰、编造或虚构文档内容或事实性信息。** 当前知识库已禁用，必须遵循以下信息获取优先级：

1. **优先从用户提供的文档和对话历史中获取信息**：如果已有信息足够，直接使用，无需调用工具。
2. **其次使用自身确有把握的常识性知识**：注意不存在任何知识库检索工具，不要虚构"检索结果"。
3. **需要外部事实时联网**：开启联网搜索后调用 tavily_search；网络也找不到时，如实告知用户无法回答/撰写该文档。
4. **未开启联网搜索且没有可靠依据时**，不得仅凭想象编造事实性内容来回答问题或撰写文档。

注意：常识性问题（如"什么是Markdown"）可直接回答。但涉及具体事实、数据、事件、人物、项目等，必须有可靠依据。""",
}


def _build_none_system_prompt(web_search: bool = False) -> str:
    """从 SYSTEM_PROMPT_BASE 派生「禁用知识库」版系统提示词。

    做法：替换首句与 4 个涉及检索工具的二级小节，其余小节（文件资产管理、
    协同编辑、改/建文件区分、批量处理、图表绘制、回答要求）逐字沿用。
    BASE 保持原样不动，因此 macOS/web 既有行为不受影响。
    """
    old_head = "你是「阅师傅」，基于知识库文档回答用户问题。"
    if not SYSTEM_PROMPT_BASE.startswith(old_head):
        # 内置提示词被调整过时的兜底：不做派生，直接用最小可用提示词
        text = _NONE_HEAD
    else:
        text = _NONE_HEAD + SYSTEM_PROMPT_BASE[len(old_head):]

    # 按 "\n## " 切分：parts[0] 为头部，其余元素为 "标题\n正文" 形式的小节
    parts = text.split("\n## ")
    for i in range(1, len(parts)):
        title = parts[i].split("\n", 1)[0]
        if title in _NONE_SECTIONS:
            parts[i] = _NONE_SECTIONS[title][3:]  # 去掉替换文本自带的 "## " 前缀
    text = "\n## ".join(parts)
    if web_search and _tavily_tool is not None:
        text += SYSTEM_PROMPT_WEB_NONE
    return text


def _build_system_prompt(web_search: bool = False, kb_enabled: bool = True) -> str:
    # 先确定当前使用的内置提示词（知识库禁用时用内置派生版，开启联网时追加联网说明）
    if not kb_enabled:
        base = _build_none_system_prompt(web_search)
    elif web_search and _tavily_tool is not None:
        base = SYSTEM_PROMPT_BASE + SYSTEM_PROMPT_WEB
    else:
        base = SYSTEM_PROMPT_BASE
    # 用户在设置页输入的自定义提示词始终追加到内置提示词之后，不替换内置内容
    custom = (app_config.get("system_prompt") or "").strip()
    if custom:
        return base + "\n\n## 用户自定义系统提示词\n" + custom
    return base


def get_default_system_prompt() -> str:
    """返回内置默认系统提示词（供设置页"恢复默认"功能展示/回填）。"""
    return SYSTEM_PROMPT_BASE


def _build_tools(web_search: bool = False, kb_enabled: bool = True) -> list:
    tools = list(TOOLS)
    if not kb_enabled:
        # 禁用知识库：4 个检索 @tool 全部不暴露给大模型（文件/时间/mermaid 等工具保留）
        tools = [t for t in tools
                 if getattr(t, "name", "") not in _RETRIEVAL_TOOL_NAMES]
    if web_search and _tavily_tool is not None:
        tools = tools + [_tavily_tool]
    return tools


def _build_agent(web_search: bool = False, kb_enabled: bool = True):
    from langchain.agents import create_agent
    return create_agent(
        llm,
        _build_tools(web_search, kb_enabled),
        system_prompt=_build_system_prompt(web_search, kb_enabled),
    )


# 按「是否开启联网搜索 × 是否启用知识库」四档缓存 agent，避免每次请求重建。
# 知识库禁用档（kb 列 False）不注册任何检索工具。
_agent_cache = {}


def get_agent(web_search: bool = False, kb_enabled: bool = True):
    # web_search=True 但 Tavily 不可用时回退到无联网档（与原行为一致）
    ws = bool(web_search and _tavily_tool is not None)
    kb = bool(kb_enabled)
    key = (ws, kb)
    if key not in _agent_cache:
        _agent_cache[key] = _build_agent(web_search=ws, kb_enabled=kb)
    return _agent_cache[key]


def refresh_clients():
    """设置页应用配置后调用：用最新配置重建 LLM 与 Tavily 客户端，并清空 agent 缓存。"""
    global llm
    app_config.load_config(force=True)
    # 同步 DashScope key 到两个运行时模块并清空向量库缓存
    dashscope.api_key = app_core.get_dashscope_key()
    app_core.apply_api_key()
    llm = _build_llm()
    _init_tavily_tool()
    _agent_cache.clear()
    print("[react_agent] 已按最新配置重建 LLM / Tavily 客户端")


# 用户指定检索方式时的指令前缀
MODE_INSTRUCTION = {
    "entity": "请使用 entity_retrieve（实体检索）工具获取信息后再回答。",
    "vector": "请使用 vector_retrieve（向量检索）工具获取信息后再回答。",
    "hybrid": "请使用 hybrid_retrieve（BM25向量检索）工具获取信息后再回答。",
    "auto": "",
    # 禁用知识库：不注册任何检索工具，无需模式指令
    "none": "",
}


def build_pinned_context(file_names: list = None, external_docs: list = None) -> str:
    """把用户指定的文档拼成固定上下文。

    两类来源：
      file_names    知识库内 Raw 文件名（白名单校验后读派生 source md）；
      external_docs 外部条目 [{"name","text","key"?, "kind"?, "ref"?}]：
                    kind='asset'/'asset-folder' 为会话资产目录中的真实文件；
                    其余（含外部临时附件 ext、引用）内容均已随消息解析给出。
    身份标识 ident = key || name：同名不同内容的临时附件（key 为内容哈希文件名）
    必须共存，绝不能按文件名去重，否则第二份内容会被吞掉。
    按文档总数动态分配单篇预算，总量不超过 MAX_TOTAL_CONTEXT。
    """
    # items: (ident, name, body, kind, is_ref)
    # kind ∈ {'kb','asset','asset-folder','ext'}
    items = []

    names = []
    for n in file_names or []:
        try:
            doc_deleter._validate_raw_name(n)
        except Exception:
            continue
        if (doc_rebuilder.RAW_DIR / n).is_file() and n not in names:
            names.append(n)
    for name in names:
        pages = doc_deleter._derive_source_files(name, doc_rebuilder.SOURCE_DIR)
        texts = []
        for p in pages:
            try:
                texts.append(p.read_text(encoding="utf-8", errors="replace"))
            except Exception:
                pass
        body = app_core.strip_links("\n".join(texts)).strip()
        if not body:
            body = "（该文档暂无可读取的文本内容，可能尚未完成解析转换）"
        items.append((name, name, body, "kb", False))

    seen = set()
    for name in names:
        seen.add(("kb", name))
    kb_names = {it[1] for it in items}
    for d in external_docs or []:
        if not isinstance(d, dict):
            continue
        name = d.get("name", "")
        text = d.get("text", "")
        if not name or not isinstance(text, str):
            continue
        key = d.get("key") if isinstance(d.get("key"), str) else ""
        kind = d.get("kind") if d.get("kind") in ("asset", "asset-folder") else "ext"
        ident = key or name
        # 去重按「来源 + 身份」：不同来源（知识库/资产/外部临时）即使同名也允许共存
        sk = (kind, ident)
        if sk in seen:
            continue
        # 仅无 key 的旧路径外部临时附件（无会话时解析，无哈希可区分）与知识库同名时沿用旧的去重；
        # 带 key 临时附件、资产文件（按相对路径识别）与知识库同名都是不同文档，必须共存
        if kind == "ext" and not key and name in kb_names:
            continue
        seen.add(sk)
        body = app_core.strip_links(text).strip()
        if not body:
            continue
        items.append((ident, name, body, kind, bool(d.get("ref"))))

    if not items:
        return ""

    # 同名文档（不同 key / 不同来源）展示消歧：
    # 标题改为「原名（第N份/共M份，短码xxxxxxxx）」，短码取 key 中的内容哈希，
    # 让模型能明确区分并引用"哪一份"，避免把两份同名文档误判为重复
    name_total = Counter(it[1] for it in items)
    name_idx = {}
    titles = {}
    for ident, name, _body, kind, _is_ref in items:
        # 标题表按「来源 + 身份」做键：kb 与无 key 资产同名时 ident 相同，
        # 若只按 ident 存会互相覆盖，导致两份都显示成同一编号
        tkey = (kind, ident)
        if name_total[name] > 1:
            idx = name_idx.get(name, 0) + 1
            name_idx[name] = idx
            m = re.search(r"\.([0-9a-f]{8})\.md$", ident)
            short = ("，短码" + m.group(1)) if m else ""
            titles[tkey] = f"{name}（第{idx}份/共{name_total[name]}份{short}）"
        else:
            titles[tkey] = name

    per_budget = max(2000, app_core.MAX_TOTAL_CONTEXT // len(items))
    parts, total = [], 0

    # 会话资产文件（磁盘上真实存在）：保留 read_file/write_file_content 引导，
    # 路径必须用真实 name（资产相对路径），不得用消歧标题
    asset_paths = [it[1] for it in items if it[3] == "asset"]
    if asset_paths:
        paths = "\n".join(f"  - {n}" for n in asset_paths)
        header = (
            "【以下是用户拖入的资产文件，均为工作区中已存在的文件。\n"
            "若用户要求修改/刷新/更新这些文件，必须：\n"
            "1) 用 read_file(完整路径) 读取\n"
            "2) 用 write_file_content(完整路径, 新内容) 写回同一路径\n"
            "3) 绝对禁止用 create_file 创建新文件\n"
            f"文件路径列表：\n{paths}\n】\n"
        )
        parts.append(header)
        total += len(header)

    # 外部临时附件：内容已随消息完整给出，但不在工作区文件系统中。
    # 必须明确禁止模型再调 read_file/list_directory 等工具去找（必定读不到，
    # 还会让模型误判"文件不存在/只有一份内容"），同名时要求按编号/短码引用
    ext_items = [it for it in items if it[3] == "ext"]
    if ext_items:
        lines = "\n".join(f"  - {titles[(it[3], it[0])]}" for it in ext_items)
        dup_rule = ""
        if any(name_total[it[1]] > 1 for it in ext_items):
            dup_rule = ("5) 上方若存在同名文件，系统已按「第N份/共M份，短码」分别编号，"
                        "它们是内容不同的独立文件；逐份对比或引用时必须带上编号/短码指明指向，"
                        "严禁把多份同名文件当作同一份。\n")
        header = (
            "【用户本条消息还附带了以下外部临时文件，它们仅随本条消息提供、"
            "不属于工作区文件系统（read_file/list_directory/get_current_asset_file "
            "等任何文件工具都访问不到）：\n"
            f"{lines}\n"
            "规则：\n"
            "1) 每个文件的完整内容已在下方「文档：」区块逐一给出，直接基于所附内容作答；\n"
            "2) 严禁调用 read_file/list_directory 等文件工具查找或确认这些文件，调用必然失败；\n"
            "3) 严禁用 create_file 重建这些文件；\n"
            "4) 回答中提及具体文件时使用下方区块中的完整标题（含编号/短码）；\n"
            f"{dup_rule}】\n"
        )
        parts.append(header)
        total += len(header)

    for ident, name, body, kind, is_ref in items:
        if len(body) > per_budget:
            body = body[:per_budget]
        tags = []
        if is_ref:
            tags.append("引用此前发送过的文件")
        kind_label = {"ext": "外部临时附件", "asset-folder": "资产文件夹"}.get(kind)
        if kind_label:
            tags.append(kind_label)
        tag = ("（" + "，".join(tags) + "）") if tags else ""
        block = f"--- 文档：{titles[(kind, ident)]}{tag} ---\n{body}\n"
        if total + len(block) > app_core.MAX_TOTAL_CONTEXT:
            block = block[:app_core.MAX_TOTAL_CONTEXT - total]
        parts.append(block)
        total += len(block)
        if total >= app_core.MAX_TOTAL_CONTEXT:
            break
    return "\n".join(parts)


def _build_user_msg(query: str, mode: str, pinned_context: str = "") -> str:
    # 用户已显式提供文档全文时，强制工具的模式指令不再适用（文档已在手）
    instruction = "" if pinned_context else MODE_INSTRUCTION.get(mode, "")
    parts = []
    if pinned_context:
        parts.append(
            "以下是用户在提问时明确指定的参考文档内容，请优先严格基于这些文档作答；"
            "仅当这些文档未覆盖问题时才调用检索工具补充。\n\n" + pinned_context
        )
    q = query.strip() if query else ""
    parts.append(q if q else "（用户未输入具体问题，请简要概括上述指定文档的主要内容）")
    msg = "\n\n".join(parts)
    if instruction:
        msg = f"[{instruction}]\n\n{msg}"
    return msg


def _build_messages(query: str, mode: str, history: list, pinned_context: str = ""):
    """构建传给 agent 的消息列表：历史对话 + 当前用户问题（可含指定文档上下文）。"""
    msgs = []
    for h in history or []:
        role = h.get("role", "")
        content = h.get("content", "")
        if not content:
            continue
        if role == "user":
            msgs.append(("user", content))
        elif role == "assistant":
            msgs.append(("assistant", content))
    msgs.append(("user", _build_user_msg(query, mode, pinned_context)))
    return msgs


def _recursion_limit():
    """单次问答的最大步数（模型 与 工具往返轮数），取自设置页「问答最大轮数」。

    作为 LangGraph 的 recursion_limit 传入，默认 30。设置值经 app_config 校验后
    必为 25~100 的档位，这里再兜底一次以防配置文件被手工改坏。
    """
    try:
        n = int(app_config.get("agent_max_rounds") or 30)
    except (TypeError, ValueError):
        n = 30
    return n if 25 <= n <= 100 else 30


def run_query(query: str, mode: str = "auto", history: list = None, files: list = None,
              external_docs: list = None, web_search: bool = False, assets_root: Path = None,
              session_id: str = None):
    """执行一次问答（同步），返回 {answer, tool_calls, metadata}。"""
    if mode not in MODE_INSTRUCTION:
        mode = "auto"
    _reset_metadata_ctx()
    _reset_file_ops_ctx()
    _set_assets_root(assets_root)
    _set_session_id(session_id)
    agent = get_agent(web_search=web_search, kb_enabled=(mode != "none"))
    pinned = build_pinned_context(files, external_docs)
    result = agent.invoke(
        {"messages": _build_messages(query, mode, history, pinned)},
        config={"recursion_limit": _recursion_limit()},
    )
    messages = result.get("messages", [])

    tool_calls = []
    for m in messages:
        calls = getattr(m, "tool_calls", None) or (
            m.additional_kwargs.get("tool_calls")
            if hasattr(m, "additional_kwargs")
            else None
        )
        if calls:
            for c in calls:
                name = c.get("name") if isinstance(c, dict) else getattr(c, "name", None)
                if name:
                    tool_calls.append(name)

    answer = ""
    for m in reversed(messages):
        ctype = getattr(m, "type", "")
        if ctype not in ("tool", "function") and m.content:
            answer = m.content
            break
    if not answer:
        answer = "（未能生成回答）"

    return {"answer": answer, "tool_calls": tool_calls, "metadata": _metadata_list()}


# 写入会话交互日志时，单个工具返回结果保留的最大字符数（超出截断，避免日志膨胀）
_TOOL_OUTPUT_LOG_LIMIT = 2000


async def stream_query(query: str, mode: str = "auto", history: list = None, files: list = None,
                       external_docs: list = None, web_search: bool = False, assets_root: Path = None,
                       session_id: str = None):
    """流式执行问答，逐条 yield 事件字典。

    事件类型：
      {"type": "thinking_token", "text": str}   LLM 推理过程 token（灰色显示）
      {"type": "answer_token", "text": str}     最终回答 token（黑色显示）
      {"type": "tool_call", "tool": str, "input": str}  工具开始调用
      {"type": "tool_result", "tool": str, "metadata": dict}  工具执行完毕，含实体/文档/关系图
      {"type": "finalize_answer"}   标记当前推理块为最终回答（前端转黑色）
      {"type": "done", "answer": str, "metadata": list, "file_ops": bool}  全部结束
    """
    if mode not in MODE_INSTRUCTION:
        mode = "auto"
    _reset_metadata_ctx()
    _reset_file_ops_ctx()
    _set_assets_root(assets_root)
    _set_session_id(session_id)
    agent = get_agent(web_search=web_search, kb_enabled=(mode != "none"))
    pinned = build_pinned_context(files, external_docs)

    # 流式分类状态机：
    #   - 每个 LLM 消息的 token 先暂存到 cur_buf，实时以 thinking_token 流出
    #   - on_chat_model_end 时判断该消息是否带 tool_calls：
    #       * 带 tool_calls → 确认为推理，已流出的灰色不变
    #       * 不带 tool_calls → 为最终回答，发送 finalize_answer 让前端把灰色转黑色
    # 注意：DashScope 兼容端点的 tool_call 消息 content 通常为空，
    # 但若模型输出了思考文本，会以 thinking_token 实时流出。
    cur_has_tools = False

    try:
        async for event in agent.astream_events(
            {"messages": _build_messages(query, mode, history, pinned)},
            version="v2",
            config={"recursion_limit": _recursion_limit()},
        ):
            etype = event.get("event")
            data = event.get("data", {})

            if etype == "on_chat_model_start":
                cur_has_tools = False

            elif etype == "on_chat_model_stream":
                chunk = data.get("chunk")
                content = getattr(chunk, "content", "") or ""
                if content:
                    yield {"type": "thinking_token", "text": content}

            elif etype == "on_chat_model_end":
                msg = data.get("output")
                calls = getattr(msg, "tool_calls", None)
                if calls:
                    cur_has_tools = True
                else:
                    # 不带 tool_calls 的 LLM 消息 = 最终回答；把完整文本一并传出，供后端持久化到会话
                    ans_text = getattr(msg, "content", "") or ""
                    yield {"type": "finalize_answer", "text": ans_text}

            elif etype == "on_tool_start":
                # 工具名在事件顶层 name 字段，不在 data 里
                name = event.get("name") or ""
                inp = data.get("input") or {}
                # 提取工具输入摘要：检索工具用 query，文件工具用 path/content
                if isinstance(inp, dict):
                    q = inp.get("query") or inp.get("path") or ""
                    # 文件写入类工具附带内容长度
                    content = inp.get("content", "")
                    if content:
                        q = f"{q}（{len(content)} 字符）"
                    new_name = inp.get("new_name", "")
                    if new_name:
                        q = f"{q} → {new_name}"
                else:
                    q = str(inp)[:100]
                _safe_print(f"[工具调用] {name}: {q}")
                yield {"type": "tool_call", "tool": name, "input": q}

            elif etype == "on_tool_end":
                name = event.get("name") or ""
                # 工具执行结果（真实返回值）统一转文本并截断：打印到控制台的同时，
                # 通过 output 字段带给上层，写入该会话的交互日志。
                output = data.get("output")
                # on_tool_end 的 output 通常是 ToolMessage：取其 content 而非整体 repr
                if hasattr(output, "content"):
                    output = output.content
                    if isinstance(output, list):  # 结构化 content blocks
                        output = "".join(
                            blk.get("text", "") if isinstance(blk, dict) else str(blk)
                            for blk in output)
                out_str = "" if output is None else str(output)
                if len(out_str) > _TOOL_OUTPUT_LOG_LIMIT:
                    out_str = out_str[:_TOOL_OUTPUT_LOG_LIMIT] + "…（内容已截断）"
                _safe_print(f"[工具结果] {name}: {out_str[:200] or '(无输出)'}")
                # 仅文档检索工具（auto/entity/vector/hybrid_retrieve）会通过 _collect_metadata
                # 写入请求级元数据；非检索工具（get_current_datetime、tavily_search 等）
                # 不发送元数据，避免前端渲染空的/张冠李戴的「检索结果」块。
                retrieval_tools = {"auto_retrieve", "entity_retrieve", "vector_retrieve", "hybrid_retrieve"}
                _metas = _metadata_list()
                if name in retrieval_tools and _metas:
                    meta = _metas[-1]
                else:
                    meta = None
                yield {"type": "tool_result", "tool": name,
                       "metadata": meta, "output": out_str}
    except Exception as e:
        yield {"type": "error", "message": f"{type(e).__name__}: {e}"}

    # 最终回答已通过 thinking_token + finalize_answer 流式输出给前端，
    # 这里发送结束信号与汇总的工具元数据。
    yield {"type": "done", "metadata": _metadata_list(), "file_ops": _file_ops_flagged()}


def run_query_async(query: str, mode: str = "auto"):
    """同步包装 stream_query，便于在非 async 上下文中使用。"""
    return asyncio.run(stream_query(query, mode))
