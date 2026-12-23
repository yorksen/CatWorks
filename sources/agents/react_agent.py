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
"""react_agent.py — 基于 LangChain ReAct Loop 的猫工坊

将已实现的三种检索方式封装为 3 个 LangChain @tool：
  - entity_retrieve  实体检索（SQLite 实体/概念索引 + LLM 集合决策）
  - vector_retrieve  向量检索（FAISS 语义检索 + 多查询改写）
  - hybrid_retrieve  BM25向量检索（BM25 词面 + 向量语义加权融合）

「自动检索」不是独立工具：该模式下上述 3 个检索工具全部暴露，
由 agent LLM 直接选择最合适的一种（见 _MODE_ALLOWED_RETRIEVAL）。

create_agent 驱动 ReAct Loop：
  1. LLM 判断是否需要调用检索工具获取文档信息
  2. 信息不足时调用对应 @tool 获取检索到的上下文
  3. 信息充足时停止调用工具，直接基于已收集信息回答用户问题

支持两种调用方式：
  - run_query()        同步一次性返回 {answer, tool_calls, metadata}
  - stream_query()     异步生成器，逐 token 流式输出推理/回答 + 工具调用事件
"""

import asyncio
import contextlib
import json
import os
import re
import shutil
import sys
import time
from collections import Counter
from datetime import datetime
from pathlib import Path

import requests

# 强制关闭 LangSmith 追踪，避免其 API 超时严重拖慢响应
os.environ["LANGCHAIN_TRACING_V2"] = "false"
os.environ["LANGSMITH_TRACING"] = "false"
os.environ.pop("LANGCHAIN_API_KEY", None)

import dashscope
from langchain_openai import ChatOpenAI
from langchain_core.messages import AIMessageChunk
from langchain_core.tools import tool
from langgraph.errors import GraphRecursionError

from sources.core import app_config
from sources.core import asset_paths
from sources.core import editor_state
from sources.core import memory_recall as memory_recall_core
from sources.retrieval import entity_retrieval
from sources.retrieval import vector_retrieval
from sources.retrieval import hybrid_retrieval
from sources.core import app_core
from sources.core import context_builder
from sources.core.context_builder import MAX_TOTAL_CONTEXT
from sources.docproc import doc_rebuilder
from sources.docproc import doc_deleter
from sources.core import prompt_enhancers
from sources.core import prompts
from sources.agents import tools_fileops
from sources.agents.thinking_strategy import (
    select_strategy, normalize_level, LEVEL_OFF,
)
from sources.agents import thinking_capability
from sources.agents.agent_context import (
    _append_metadata, _file_ops_flagged, _file_ops_list, _flag_file_ops,
    _get_assets_root, _get_chat_question, _get_reference_images, _get_session_id,
    _metadata_list, _reset_chat_question, _reset_file_ops_ctx, _reset_metadata_ctx,
    _set_assets_root, _set_reference_images, _set_session_id, _set_should_stop,
)
from sources.agents.tools_fileops import FILEOPS_TOOLS
from sources.chat.clarify import CHAT_ASK_TOOL
from sources.tasks import approval as task_approval_mod
from sources.tasks import board as task_board
from sources.tasks import controller as task_controller_mod
from sources.tasks import intake as task_intake_mod
from sources.tasks import question as task_question_mod
from sources.tasks.controller import TASK_TOOLS
from sources.imggen.tools import IMAGE_TOOLS
from sources.mediaops.tools import MEDIA_TOOLS
from sources.mtv.tools import MTV_TOOLS
from sources.video.tools import VIDEO_TOOLS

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


class _ReasoningChatOpenAI(ChatOpenAI):
    """保留第三方兼容接口返回的 reasoning_content 的 ChatOpenAI 子类。

    langchain-openai 的 ChatOpenAI 只提取 OpenAI 官方规范字段，会把流式
    delta 中的 reasoning_content 直接丢弃（见 langchain_openai/chat_models/base.py
    模块文档顶部说明），导致深度思考过程无法展示。这里在父类完成消息块转换后，
    把原始 delta 的 reasoning_content 回填进 additional_kwargs，供
    thinking_strategy.extract_reasoning 读取。
    """

    def _convert_chunk_to_generation_chunk(self, chunk, default_chunk_class,
                                           base_generation_info):
        generation_chunk = super()._convert_chunk_to_generation_chunk(
            chunk, default_chunk_class, base_generation_info)
        if generation_chunk is not None:
            choices = (chunk.get("choices", [])
                       or chunk.get("chunk", {}).get("choices", []))
            if choices:
                delta = choices[0].get("delta") or {}
                reasoning = delta.get("reasoning_content")
                if reasoning and isinstance(generation_chunk.message, AIMessageChunk):
                    generation_chunk.message.additional_kwargs["reasoning_content"] = reasoning
        return generation_chunk


class _ParamRejection(Exception):
    """模型拒绝了本次请求中的深度思考参数（携带去参后的下一次参数）。"""

    def __init__(self, new_body: dict, original: Exception):
        super().__init__(str(original))
        self.new_body = new_body
        self.original = original


# 自适应重试上限：参数逐个被拒绝时最多重试几轮，避免异常情况下的死循环
_MAX_ADAPTIVE_ATTEMPTS = 4


def _llm_identity() -> tuple:
    """当前 LLM 的 (provider, model)，用于能力缓存的键。"""
    lc = app_core.get_llm_config()
    return lc["provider"], lc["model"]


def _initial_extra_body(level: str, model: str, provider: str) -> dict:
    """按当前模型生成「理想参数」，并按已知能力缓存剔除被拒绝的参数/取值。

    平台上的模型与能力随时可能调整，因此这里不依赖固定模型清单：
    策略只输出理想参数，实际是否被接受由运行时探测（thinking_capability）决定。
    """
    strategy = select_strategy(model, provider)
    body = strategy.build_extra_body(normalize_level(level), model) or {}
    return thinking_capability.prune(body, provider, model)


def _build_llm(level: str = LEVEL_OFF, extra_body: dict = None):
    """按当前配置创建 ChatModel（DashScope 或本地部署，均走 OpenAI 兼容协议）。

    level: 深度思考档位（off/low/high/max）。
    extra_body: 显式指定的思考参数；为空时按策略与能力缓存自动生成。
    """
    lc = app_core.get_llm_config()
    api_key = lc["api_key"] or "sk-placeholder"  # 空 key 用占位符避免构造时崩溃，实际请求会报错提示用户
    if extra_body is None:
        extra_body = _initial_extra_body(level, lc["model"], lc["provider"])
    return _ReasoningChatOpenAI(
        model=lc["model"],
        base_url=lc["base_url"],
        api_key=api_key,
        temperature=float(app_config.get("llm_temperature") or 0.1),
        timeout=120,
        max_tokens=int(app_config.get("llm_max_tokens") or 8192),  # 单轮输出上限，设置页可配（默认 8k）
        streaming=True,
        # 禁止并行工具调用：模型每轮只发出一个 tool_call，避免"有依赖的文件操作
        # （如先创建后重命名/写入）被放进同一批而被框架并行执行导致竞态失败"。
        # 代价是多个独立操作会跨多轮依次执行，换来依赖操作的正确顺序。
        model_kwargs={"parallel_tool_calls": False},
        extra_body=extra_body or None,
    )


# 用 DashScope 兼容 OpenAI 协议的端点创建 LangChain ChatModel
llm = _build_llm()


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
def memory_recall(query: str) -> str:
    """检索与输入问题相关的会话记忆和全局记忆。当需要了解用户此前的偏好、
    纠正反馈、决定或项目背景，而当前上下文没有提供时使用。输入为检索问题；
    本工具只读，不能创建、修改或清空记忆。"""
    sid = _get_session_id()
    if sid == "__nosession__":
        sid = None
    result = memory_recall_core.recall(query, sid)
    return memory_recall_core.format_tool_result(result)


@tool
def mermaid_syntax(diagram_type: str) -> str:
    """查询 Mermaid 图表语法参考（当前版本 10.9.1）。在生成任何 mermaid 图表代码之前必须调用：
    传入目标图型名称（如 "类图"、"时序图"、"状态图"、"流程图"、"ER图"、"思维导图"，
    或传 "all" 获取全部图型），返回该图型的正确语法、正确示例与常见错误。
    生成的图表代码必须严格遵循返回的规则，否则图表将无法渲染。"""
    return prompt_enhancers.get_mermaid_syntax(diagram_type)


TOOLS = ([entity_retrieve, vector_retrieve, hybrid_retrieve,
          get_current_datetime, memory_recall, mermaid_syntax] + FILEOPS_TOOLS + IMAGE_TOOLS
         + VIDEO_TOOLS + MEDIA_TOOLS + MTV_TOOLS)


# 3 个知识库检索 @tool 的工具名；mode='none'（禁用知识库）时不注册给大模型
_RETRIEVAL_TOOL_NAMES = {
    "entity_retrieve", "vector_retrieve", "hybrid_retrieve",
}

# 图像生成工具：on_tool_end 时把本次调用新增的 metadata 作为图片卡片数据下发给前端
_IMAGE_TOOL_NAMES = {"generate_image", "edit_image", "grade_image"}
# 视频生成工具：三种模式拆分。_VIDEO_TOOL_NAMES 用于进度计时、metadata 下发、
# full_input 字段、错误熔断等通用逻辑，覆盖所有视频生成工具。
_VIDEO_TOOL_NAMES = {
    "generate_video", "generate_video_frames", "generate_video_references",
    "edit_video", "extend_video", "upscale_video", "grade_video",
}
# 媒体操作工具：提帧返回图片卡片，合并/截取/放大返回视频或音频卡片，均按新增 metadata 下发。
# resize_video 是纯本地 ffmpeg 插值放大，不占 GPU、失败可重试，归入媒体组：
# 既能下发视频卡片与日志明细，又不会触发视频生成的连续失败熔断。
_MEDIA_TOOL_NAMES = {"extract_video_frames", "merge_videos", "clip_video",
                     "clip_audio", "extract_video_audio", "remove_video_audio",
                     "replace_video_audio", "resize_video"}

# 媒体类工具的关键入参：工具气泡只显示提示词摘要，会话日志另存这些字段，
# 便于事后核对本次到底走了首帧模式还是参考图模式、引用了哪些素材、产物如何命名。
_MEDIA_LOG_FIELDS = (
    "source", "source_video", "audio_source", "sources", "start_second", "duration",
    "max_duration", "max_size_mb", "resolution", "ratio",
    "first_frame", "last_frame", "references", "audio_url", "name", "silent",
    "segment_seconds", "which", "target_path", "path",
    "lrc", "vocal_source", "min_seconds", "max_seconds",
    "gap_threshold", "offset",
)


def _tool_input_summary(inp) -> str:
    """提炼工具入参中适合聊天气泡展示的关键参数摘要。

    主参数优先级：query → reference → source → source_video → path → name →
    diagram_type → prompt（截断 60 字符）→ 首个不超过 80 字符的字符串参数；
    再依次追加：offset、行号区间、内容长度、→ new_name / target_dir / target_path /
    输出 path、prompt 摘要、素材与参考图列表、diffs 数量、key / which。
    """
    if not isinstance(inp, dict):
        return str(inp)[:100]
    prompt = inp.get("prompt") if isinstance(inp.get("prompt"), str) else ""
    q = ""
    for k in ("query", "reference", "source", "source_video", "path", "name", "diagram_type"):
        v = inp.get(k)
        if isinstance(v, str) and v:
            q = v
            break
    if not q and prompt:
        q = prompt[:60]
    if not q:
        for k, v in inp.items():
            if k in ("content", "diffs", "old", "anchor", "new", "text", "code", "prompt"):
                continue
            if isinstance(v, str) and v and len(v) <= 80:
                q = v
                break
    primary = q

    def add(seg):
        nonlocal q
        q = f"{q} {seg}" if q else seg

    # 视频超分等工具的目标档位属于关键参数，直接放进气泡摘要（如「→ 720P」）
    resolution = inp.get("resolution")
    if isinstance(resolution, str) and resolution:
        add(f"→ {resolution}")

    if inp.get("offset"):
        add(f"offset={inp['offset']}")
    start_line, end_line = inp.get("start"), inp.get("end")
    if (isinstance(start_line, int) and isinstance(end_line, int)
            and end_line >= start_line):
        add(f"第 {start_line}~{end_line} 行")
    content = inp.get("content")
    if isinstance(content, str) and content:
        q = f"{q}（{len(content)} 字符）" if q else f"（{len(content)} 字符）"
    for k in ("new_name", "target_dir", "target_path"):
        v = inp.get(k)
        if isinstance(v, str) and v:
            add(f"→ {v}")
    out_path = inp.get("path")
    if isinstance(out_path, str) and out_path and out_path != primary:
        add(f"→ {out_path}")
    audio_source = inp.get("audio_source")
    if isinstance(audio_source, str) and audio_source:
        add(f"音源={audio_source}")
    if prompt and prompt[:60] not in q:
        add(f"prompt={prompt[:30]}")
    for k, label in (("sources", "素材"), ("references", "参考图"),
                     ("reference_images", "参考图")):
        v = inp.get(k)
        if isinstance(v, list) and v:
            preview = "、".join(str(x) for x in v[:3]) + ("…" if len(v) > 3 else "")
            add(f"{label} {len(v)} 个：{preview}")
    diffs = inp.get("diffs")
    if isinstance(diffs, list) and diffs:
        add(f"共 {len(diffs)} 处修改")
    for k in ("key", "which"):
        v = inp.get(k)
        if isinstance(v, str) and v:
            add(f"{k}={v}")
    return q


def _media_log_detail(name, inp, summary):
    """返回视频/媒体工具的日志输入明细；非媒体工具或无可记录字段时返回空串。"""
    if name not in _VIDEO_TOOL_NAMES and name not in _MEDIA_TOOL_NAMES:
        return ""
    if not isinstance(inp, dict):
        return ""
    parts = []
    for key in _MEDIA_LOG_FIELDS:
        value = inp.get(key)
        if value in (None, "", [], 0):
            continue
        if key == "path" and summary.startswith(str(value)):
            continue  # 摘要已包含该路径，避免重复
        if isinstance(value, (list, tuple)):
            text = "[" + ", ".join(str(v) for v in value) + "]"
            if len(value) > 1:
                text += f"（共 {len(value)} 项）"
        else:
            text = str(value)
            if key == "audio_url" and len(text) > 80:
                text = text[:80] + "…"
        parts.append(f"{key}={text}")
    if not parts:
        return ""
    joined = "; ".join(parts)
    return f"{summary} | {joined}" if summary else joined


# 批量编辑工具的可折叠详情：只下发展示需要的操作类型与参数，不塞入整份文件内容；
# diffs 允许 JSON 数组文本，解析失败时不下发 full_input（气泡仍显示摘要）。
_PATCH_DIFF_FIELDS = ("op", "old", "new", "anchor", "content", "start", "end")


def _patch_full_input(inp):
    """返回 patch_file 的 full_input（path + 精简后的 diffs），无有效操作时返回 None。"""
    if not isinstance(inp, dict):
        return None
    diffs = inp.get("diffs")
    if isinstance(diffs, str):
        try:
            diffs = json.loads(diffs)
        except Exception:
            return None
    if not isinstance(diffs, list):
        return None
    items = [{k: d[k] for k in _PATCH_DIFF_FIELDS if k in d}
             for d in diffs if isinstance(d, dict)]
    if not items:
        return None
    return {"path": inp.get("path", ""), "diffs": items}


# 图像工具连续失败熔断上限：达到后本轮问答直接收尾，防止无限重试
IMAGE_FAIL_LIMIT = 2
# 视频工具单次耗时很长且非幂等：失败 1 次即终止本轮，绝不自动重试
VIDEO_FAIL_LIMIT = 1

# 联网搜索工具（Tavily）。API KEY 从配置文件（设置页）读取，环境变量 TAVILY_API_KEY
# 作为回退；未配置时工具为 None，仅在用户主动开启联网搜索时才暴露给 LLM。
# 注意：langchain-tavily 0.2.18 的 TavilySearch 即使 response_format='content'
# 也返回 dict（含 answer/results 等），LLM 难以直接消费，因此用 @tool 包装一层，
# 把结果格式化为可读字符串（综合答案 + 各条结果的标题/摘要/链接）。
_tavily_raw = None
_tavily_tool = None

# 真实图片搜索工具（Tavily）。与 tavily_search 共用同一 Key 与联网搜索开关，
# 但使用独立的 TavilySearch 实例（开启 include_images / include_image_descriptions）。
# 搜索到的图片下载后落盘到当前会话的 SessionFiles 目录，返回可直接嵌入 Markdown 的
# 图片引用；落盘到资产目录时由 tools_fileops 自动迁移（见真实图片搜索与百科配图.md）。
_tavily_image_raw = None
_tavily_image_tool = None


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


# 浏览器 UA，避免部分图源对无 UA 请求返回 403
_IMAGE_SEARCH_UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/124.0.0.0 Safari/537.36")


def _download_image_bytes(url: str):
    """下载图片到内存，返回 (data, None) 或 (None, 错误原因)。

    超过 image_io.MAX_IMAGE_BYTES 或非图片内容均视为失败；设置浏览器 UA
    避免部分图源 403。
    """
    from sources.imggen import image_io
    try:
        resp = requests.get(url, headers={"User-Agent": _IMAGE_SEARCH_UA},
                            timeout=(10, 30), stream=True)
        resp.raise_for_status()
        chunks, total = [], 0
        for chunk in resp.iter_content(chunk_size=65536):
            if not chunk:
                continue
            total += len(chunk)
            if total > image_io.MAX_IMAGE_BYTES:
                return None, "图片超过大小限制"
            chunks.append(chunk)
        data = b"".join(chunks)
        return data, None
    except Exception as e:
        return None, f"{type(e).__name__}: {e}"


def _init_tavily_image_tool():
    """按当前配置构造 Tavily 图片搜索工具；未配置 key 或依赖缺失时返回 None。"""
    global _tavily_image_raw, _tavily_image_tool
    _tavily_image_raw = None
    _tavily_image_tool = None
    key = _tavily_api_key()
    if not key:
        return None
    try:
        from langchain_tavily import TavilySearch

        # include_images / include_image_descriptions 必须在实例化时设定
        # （langchain-tavily 限制这两个参数不能在 invoke 时传）
        _tavily_image_raw = TavilySearch(
            max_results=5,
            search_depth="basic",
            topic="general",
            include_answer=False,
            include_images=True,
            include_image_descriptions=True,
            tavily_api_key=key,
        )
    except Exception as _e:
        _tavily_image_raw = None
        print(f"[react_agent] TavilySearch(images) 不可用：{type(_e).__name__}: {_e}")
        return None

    @tool
    def search_images(query: str, max_results: int = 5) -> str:
        """搜索互联网上的真实图片并保存到当前会话临时目录，返回可直接嵌入 Markdown 的图片引用。

        参数：
          query        搜索关键词（中文或英文均可）
          max_results  最多保存的图片数量（1~10，默认 5）

        适用场景：用户希望在百科文章、产品介绍、时事说明中配真实图片（照片、实物图等）。
        不适用：需要 AI 创作的插画、概念图、艺术图（请用 generate_image）。

        返回：每张图片的描述与 Markdown 引用，直接嵌入回答即可；不要自行编造图片 URL。
        一次调用返回的图片通常已足够，请勿用相同关键词重复调用。"""
        from sources.imggen import image_io
        from sources.webui import uploads

        sid = _get_session_id()
        if not sid:
            return "错误：当前没有会话上下文，无法保存搜索到的图片。"
        try:
            n = int(max_results)
        except (TypeError, ValueError):
            n = 5
        n = max(1, min(n, 10))
        try:
            res = _tavily_image_raw.invoke({"query": query})
        except Exception as e:
            return f"图片搜索失败：{type(e).__name__}: {e}"
        if isinstance(res, dict) and "error" in res:
            return f"图片搜索失败：{res['error']}"
        images = res.get("images", []) if isinstance(res, dict) else []
        if not images:
            return "未搜索到可用的真实图片。"
        lines = []
        saved = 0
        for item in images:
            if saved >= n:
                break
            if isinstance(item, str):
                url, desc = item, ""
            elif isinstance(item, dict):
                url, desc = item.get("url") or "", item.get("description") or ""
            else:
                continue
            if not url:
                continue
            data, err = _download_image_bytes(url)
            if data is None:
                continue
            # 校验：大小 / 魔数 / 扩展名与内容一致性；失败丢弃该张
            filename = url.split("?")[0].split("/")[-1] or "image.jpg"
            kind, reason = image_io.validate_image(data, filename)
            if reason:
                continue
            # 落盘到 SessionFiles，返回 key（含内容 md5，同内容复用）。
            # 文件名用「搜索词-序号」这类可读名称，避免直接沿用来源 URL 的随机串，
            # 便于后续在临时目录里识别与复用；扩展名仍取校验通过的真实后缀。
            slug = asset_paths.semantic_slug(query, 20, fallback="搜图")
            ext = Path(filename).suffix.lower()
            if ext not in image_io.IMAGE_INPUT_SUFFIXES:
                ext = image_io.kind_suffix(kind) or ".png"
            key = uploads.save_session_ext_image(sid, f"{slug}-{saved + 1:02d}{ext}", data)
            if not key:
                continue
            md_ref = f"![{desc}](/api/session_ext_image?sid={sid}&key={key})"
            saved += 1
            lines.append(f"[{saved}] {desc}")
            lines.append(f"    Markdown：{md_ref}")
        if not lines:
            return "未搜索到可用的真实图片。"
        return f"已搜索到 {saved} 张真实图片，可在回答中引用：\n" + "\n".join(lines)

    _tavily_image_tool = search_images
    return _tavily_image_tool


# 模块加载时按当前配置初始化一次 Tavily 工具
_init_tavily_tool()
_init_tavily_image_tool()

# 内置系统提示词已迁移至 prompts.py 集中管理；此处保留薄封装以维持模块内调用方式不变。
def _build_system_prompt(web_search: bool = False, kb_enabled: bool = True,
                         task_mode: bool = False) -> str:
    return prompts.build_system_prompt(
        web_search=web_search,
        web_search_available=_tavily_tool is not None,
        image_search_available=_tavily_image_tool is not None,
        kb_enabled=kb_enabled,
        custom=app_config.get("system_prompt"),
        task_mode=task_mode,
    )


# ============================== 工作指南（AGENTS.md） ==============================
# 每次请求读取当前会话资产目录根目录下的 AGENTS.md，作为工作指南注入当次 user 消息。
# 不做跨请求缓存：用户修改文件后，下一条消息立即生效。
AGENTS_MD_FILENAME = "AGENTS.md"


def load_work_guide(assets_root: Path = None) -> dict | None:
    """读取并完整返回 AGENTS.md；未启用 / 不存在 / 为空 / 异常时返回 None。

    返回 {"path": "AGENTS.md", "text": str, "truncated": False}。
    正文不设置独立字符上限；truncated 保留既有事件结构，恒为 False。
    path 为相对当前会话资产目录根的路径，气泡提示只展示该相对路径。
    """
    if not assets_root:
        return None
    if not app_config.get("agents_md_enabled"):
        return None
    try:
        root = Path(assets_root).resolve()
        target = (root / AGENTS_MD_FILENAME).resolve()
        # 防符号链接越出会话资产目录
        target.relative_to(root)
        if not target.is_file():
            return None
        text = target.read_text(encoding="utf-8", errors="replace")
    except (OSError, ValueError) as e:
        _safe_print(f"[react_agent] 读取 AGENTS.md 失败，已跳过工作指南：{e}")
        return None
    text = text.lstrip("\ufeff").strip()
    if not text:
        return None
    return {"path": AGENTS_MD_FILENAME, "text": text, "truncated": False}


def _work_guide_block(work_guide: dict = None) -> str:
    """把完整工作指南格式化为当前 user 消息最前面的上下文块。"""
    text = (work_guide or {}).get("text") if isinstance(work_guide, dict) else ""
    if not text:
        return ""
    return (
        "【工作指南 · AGENTS.md】\n"
        "以下是本会话资产目录根目录下的 AGENTS.md 内容，是本会话的长期工作约定。\n"
        "请在本次及后续回答中遵守；若与用户本次提问冲突，以用户本次提问为准。\n\n"
        + text
        + "\n【工作指南结束】"
    )


# 检索模式 -> 允许暴露给大模型的检索工具名集合。
# 用户在菜单里指定了具体检索方式时只注册对应的检索工具（硬性约束，
# 不依赖提示词软约束，杜绝模型无视指令调用其他检索工具）；
# 仅 auto（自动检索）暴露全部检索工具，none（无知识库）不暴露任何检索工具。
_MODE_ALLOWED_RETRIEVAL = {
    "auto": _RETRIEVAL_TOOL_NAMES,
    "entity": {"entity_retrieve"},
    "vector": {"vector_retrieve"},
    "hybrid": {"hybrid_retrieve"},
    "none": set(),
}


def _build_tools(web_search: bool = False, mode: str = "auto",
                 task_mode: bool = False) -> list:
    allowed = _MODE_ALLOWED_RETRIEVAL.get(mode, _MODE_ALLOWED_RETRIEVAL["auto"])
    # 按模式过滤检索工具（文件/时间/mermaid 等非检索工具始终保留）
    tools = [t for t in TOOLS
             if (getattr(t, "name", "") not in _RETRIEVAL_TOOL_NAMES
                 or getattr(t, "name", "") in allowed)
             and (getattr(t, "name", "") != "memory_recall"
                  or bool(app_config.get("memory_enabled")))]
    if web_search and _tavily_tool is not None:
        tools = tools + [_tavily_tool]
    if web_search and _tavily_image_tool is not None:
        tools = tools + [_tavily_image_tool]
    # 任务模式额外注册 write_todos 与任务版 ask_user；direct 模式注册聊天版
    # ask_user（普通聊天同样支持向用户提出可选/是否/补充类结构化问题）
    if task_mode:
        tools = tools + list(TASK_TOOLS)
    else:
        tools = tools + [CHAT_ASK_TOOL]
    return tools


def _build_agent(web_search: bool = False, mode: str = "auto", level: str = LEVEL_OFF,
                 extra_body: dict = None, task_mode: bool = False):
    from langchain.agents import create_agent
    agent_llm = (_build_llm(level, extra_body)
                 if (level != LEVEL_OFF or extra_body is not None) else llm)
    return create_agent(
        agent_llm,
        _build_tools(web_search, mode, task_mode),
        system_prompt=_build_system_prompt(web_search, mode != "none", task_mode),
    )


# 按「是否开启联网搜索 × 检索模式 × 深度思考档位 × 思考参数」缓存 agent，避免每次请求重建。
# 各检索模式注册的检索工具不同，需分档构建；思考参数不同时 LLM 参数也不同。
_agent_cache = {}


def get_agent(web_search: bool = False, mode: str = "auto", level: str = LEVEL_OFF,
              extra_body: dict = None, task_mode: bool = False):
    # web_search=True 但 Tavily 不可用时回退到无联网档（与原行为一致）
    ws = bool(web_search and _tavily_tool is not None)
    if mode not in _MODE_ALLOWED_RETRIEVAL:
        mode = "auto"
    level = normalize_level(level)
    key = (ws, mode, level, json.dumps(extra_body or {}, sort_keys=True), bool(task_mode))
    if key not in _agent_cache:
        if task_mode:
            _agent_cache[key] = _build_agent(
                web_search=ws, mode=mode, level=level, extra_body=extra_body,
                task_mode=True)
        else:
            # 保持既有调用签名，兼容测试/调用方的 _build_agent 替身
            _agent_cache[key] = _build_agent(
                web_search=ws, mode=mode, level=level, extra_body=extra_body)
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
    _init_tavily_image_tool()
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


def _build_reference_registry(external_docs: list = None) -> dict:
    """由本条消息的图片条目构建工具侧参考图注册表。

    返回 {"keys": {落盘key: abs}, "names": {原名: abs}, "assets": {相对路径: abs}}，
    供 edit_image 解析 references（资产相对路径 → 外部 key → 外部原名）。
    """
    reg = {"keys": {}, "names": {}, "assets": {}}
    for d in external_docs or []:
        if not isinstance(d, dict):
            continue
        path = d.get("image_path")
        kind = d.get("kind")
        if isinstance(path, str) and path:
            if kind == "image-asset":
                name = d.get("name")
                if isinstance(name, str) and name:
                    reg["assets"][name] = path
            else:
                name = d.get("name")
                if isinstance(name, str) and name:
                    reg["names"][name] = path
                key = d.get("key")
                if isinstance(key, str) and key:
                    reg["keys"][key] = path
        for item in d.get("image_paths") or []:
            if isinstance(item, dict) and item.get("name") and item.get("path"):
                reg["assets"][item["name"]] = item["path"]
    return reg


def _pinned_image_sections(external_docs: list = None):
    """收集固定上下文中的图片清单（只列路径/名称，不注入正文）。"""
    asset_rels, ext_items = [], []
    for d in external_docs or []:
        if not isinstance(d, dict):
            continue
        if d.get("kind") == "image-asset" and d.get("image_path") and d.get("name"):
            asset_rels.append(d["name"])
        for item in d.get("image_paths") or []:
            if isinstance(item, dict) and item.get("name"):
                asset_rels.append(item["name"])
        if d.get("image_path") and d.get("kind") != "image-asset":
            ext_items.append({
                "name": d.get("name", ""),
                "key": d.get("key", "") if isinstance(d.get("key"), str) else "",
            })
    # 去重且保持顺序
    asset_rels = list(dict.fromkeys(r for r in asset_rels if r))
    ext_items = list({(i["name"], i["key"]): i for i in ext_items if i["name"]}.values())
    return asset_rels, ext_items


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
        body = context_builder.strip_links("\n".join(texts)).strip()
        if not body:
            body = "（该文档暂无可读取的文本内容，可能尚未完成解析转换）"
        items.append((name, name, body, "kb", False))

    seen = set()
    for name in names:
        seen.add(("kb", name))
    kb_names = {it[1] for it in items}
    media_lines = []
    for d in external_docs or []:
        if not isinstance(d, dict):
            continue
        # 媒体条目只给一行说明；不能当作文档正文注入
        if d.get("media"):
            text = d.get("text") if isinstance(d.get("text"), str) else ""
            if text:
                media_lines.append(text)
            continue
        # 图片条目只有路径/名称（正文为占位说明），其清单由下方图片区块统一给出，
        # 不能进入「文档：」正文，否则会给模型一段并非图片内容的伪正文
        if d.get("image_path"):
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
        body = context_builder.strip_links(text).strip()
        if not body:
            continue
        items.append((ident, name, body, kind, bool(d.get("ref"))))

    # 图片清单：只列名称/路径，绝不注入图片二进制。图片内容由 edit_image
    # 在执行时按 references 从磁盘读取（见 imggen.tools）
    img_asset_rels, img_ext_items = _pinned_image_sections(external_docs)

    if not items and not img_asset_rels and not img_ext_items and not media_lines:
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

    per_budget = max(2000, MAX_TOTAL_CONTEXT // len(items)) if items else 2000
    parts, total = [], 0

    # 知识库文档：正文来自派生 source md，可能因总量被截断；需要全文时用 read_kb_file 分段读
    kb_items = [it for it in items if it[3] == "kb"]
    if kb_items:
        lines = "\n".join(f"  - {titles[(it[3], it[0])]}" for it in kb_items)
        header = (
            "【以下是用户指定的知识库文档，其正文已在下方「文档：」区块给出（可能因总长度被截断）。\n"
            "下方若为节选、需要完整内容时，用 read_kb_file(名称) 读取（可带 offset/limit 分段读全）：\n"
            "需要其总字符数（字数）时用 count_kb_file_chars(名称) 统计，不要估算：\n"
            f"{lines}\n】\n"
        )
        parts.append(header)
        total += len(header)

    # 会话资产文件（磁盘上真实存在）：保留 read_file/write_file_content 引导，
    # 路径必须用真实 name（资产相对路径），不得用消歧标题
    asset_paths = [it[1] for it in items if it[3] == "asset"]
    if asset_paths:
        paths = "\n".join(f"  - {n}" for n in asset_paths)
        header = (
            "【以下是用户拖入的资产文件，均为工作区中已存在的文件。\n"
            "若用户要求修改/刷新/更新这些文件，必须：\n"
            "1) 用 read_file(完整路径) 读取（文件较长时带 offset/limit 分段读全，不要只读一处）\n"
            "2) 用 write_file_content(完整路径, 新内容) 写回同一路径\n"
            "3) 绝对禁止用 create_file 创建新文件\n"
            "4) 需要某文件的总字符数（字数）时用 count_file_chars(完整路径) 统计，不要估算\n"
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
            dup_rule = ("6) 上方若存在同名文件，系统已按「第N份/共M份，短码」分别编号，"
                        "它们是内容不同的独立文件；逐份对比或引用时必须带上编号/短码指明指向，"
                        "严禁把多份同名文件当作同一份。\n")
        header = (
            "【用户本条消息还附带了以下外部临时文件，它们仅随本条消息提供、"
            "不属于工作区资产目录（read_file/list_directory/get_current_asset_file "
            "等资产文件工具访问不到）：\n"
            f"{lines}\n"
            "规则：\n"
            "1) 每个文件的完整内容已在下方「文档：」区块逐一给出（可能因总长度被截断），优先基于所附内容作答；\n"
            "2) 若下方内容为节选、需要全文时，用 read_ext_file(名称) 读取（可带 offset/limit 分段读全）；"
            "需要某附件总字符数（字数）时用 count_ext_file_chars(名称) 统计，不要估算；\n"
            "3) 严禁用 read_file/list_directory 等资产文件工具查找这些文件，调用必然失败；\n"
            "4) 严禁用 create_file 重建这些文件；\n"
            "5) 回答中提及具体文件时使用下方区块中的完整标题（含编号/短码）；\n"
            f"{dup_rule}】\n"
        )
        parts.append(header)
        total += len(header)

    # 图片清单：只列名称/路径，绝不注入图片二进制。图片内容由 describe_image
    # 按需调用视觉模型获取，编辑参考由 edit_image 执行时从磁盘读取（见 imggen.tools）
    if img_asset_rels and total < MAX_TOTAL_CONTEXT:
        lines = "\n".join(f"  - {r}" for r in img_asset_rels)
        header = (
            "【以下是用户拖入的图片资产（工作区真实文件），可作为图像编辑参考图：\n"
            "  需要理解图片内容（用户问图里有什么、图上文字等）时，调用 describe_image，\n"
            "  reference 参数传下方完整相对路径；\n"
            "  需要以其中任一图片为参考生成/修改图片时，调用 edit_image，\n"
            "  references 参数传下方完整相对路径；不要用 read_file 读取图片：\n"
            f"{lines}\n】\n"
        )
        parts.append(header)
        total += len(header)
    if img_ext_items and total < MAX_TOTAL_CONTEXT:
        lines = "\n".join(
            f"  - {i['name']}（引用名：{i['name']}"
            + (f"；落盘 key：{i['key']}" if i["key"] else "") + "）"
            for i in img_ext_items)
        header = (
            "【用户本条消息还附带了以下外部参考图片（仅随本条消息提供，不属于资产目录）：\n"
            f"{lines}\n"
            "  规则：需要理解图片内容时调用 describe_image，reference 可直接传引用名或落盘 key；\n"
            "  调用 edit_image 时 references 可直接传引用名或落盘 key；\n"
            "  严禁用 read_file 查找这些图片；图片内容以 describe_image 返回的描述为准。\n】\n"
        )
        parts.append(header)
        total += len(header)

    if media_lines and total < MAX_TOTAL_CONTEXT:
        lines = "\n".join(f"  - {t}" for t in dict.fromkeys(media_lines))
        header = (
            "【用户本条消息还附带了以下音频/视频文件（系统无法解析其内容）：\n"
            f"{lines}\n"
            "  规则：这些文件仅用于让用户播放/下载/引用，不要声称已理解其画面或声音；\n"
            "  需要查询时长/编码等规格或切分/截取时，调用媒体工具（get_video_info / "
            "get_audio_info / split_audio / clip_audio / clip_video / "
            "extract_video_audio / remove_video_audio / replace_video_audio），source 直接传附件名"
            "（或落盘 key / 完整相对路径）；\n"
            "  作为视频生成的参考音频时，只有公网 https:// 或 oss:// 的 wav/mp3 可直接使用，"
            "本地附件不能直接作为参考。\n】\n"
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
        if total + len(block) > MAX_TOTAL_CONTEXT:
            block = block[:MAX_TOTAL_CONTEXT - total]
        parts.append(block)
        total += len(block)
        if total >= MAX_TOTAL_CONTEXT:
            break
    return "\n".join(parts)


def _build_user_msg(query: str, mode: str, pinned_context: str = "",
                    work_guide: dict = None, memory_block: str = "") -> str:
    # 用户已显式提供文档全文时，强制工具的模式指令不再适用（文档已在手）
    instruction = "" if pinned_context else MODE_INSTRUCTION.get(mode, "")
    parts = []
    wg_block = _work_guide_block(work_guide)
    if wg_block:
        parts.append(wg_block)
    if memory_block:
        parts.append(memory_block)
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


def _build_messages(query: str, mode: str, history: list, pinned_context: str = "",
                    work_guide: dict = None, memory_block: str = ""):
    """构建传给 agent 的消息列表：历史对话 + 当前用户问题（可含指定文档上下文）。

    与模型/提供方无关的统一角色约束：下发给模型的列表里，system 只允许出现在首位
    （由 agent 的 system_prompt 负责），历史里不得再夹带 system 消息。OpenAI 兼容
    端点中，本地部署的 DeepSeek、Mistral 等模型的聊天模板会对「中途出现的 system」
    直接报错 `System message must be at the beginning`；云端端点虽多能容忍，但没必要
    为不同模型维护两套行为。

    因此历史里的轨迹附注（role=system）统一并入相邻 user 消息：既不落进 assistant
    正文（避免模型照抄轨迹格式），也不引入中途 system，对所有模型一致生效。
    """
    msgs = []
    pending_notes = []
    for h in history or []:
        role = h.get("role", "")
        content = h.get("content", "")
        if not content:
            continue
        if role == "user":
            parts = pending_notes + [content]
            pending_notes = []
            msgs.append(("user", "\n\n".join(parts)))
        elif role == "assistant":
            if pending_notes:
                # 异常历史（附注后直接跟 assistant）：单独以 user 消息承载，保持顺序
                msgs.append(("user", "\n\n".join(pending_notes)))
                pending_notes = []
            msgs.append(("assistant", content))
        elif role == "system":
            # 跨轮工具结果附注：缓存到下一个 user 消息里一并下发
            pending_notes.append(content.strip())
    current = _build_user_msg(query, mode, pinned_context, work_guide, memory_block)
    if pending_notes:
        current = "\n\n".join(pending_notes + [current])
    msgs.append(("user", current))
    return msgs


# 单轮执行的步数安全上限：LangGraph 的 recursion_limit 按 superstep 计数（模型一步 +
# 工具一步各算一格）。该值与设置页的「最大对话轮数」无关，仅作死循环兜底，
# 保证长任务（多图 / 多视频 / 多文件操作）不会因步数用尽被中途截断。
_RECURSION_SAFETY_LIMIT = 200


def _recursion_limit() -> int:
    """单轮执行的步数安全上限（与设置页对话轮数解耦，仅防死循环）。"""
    return _RECURSION_SAFETY_LIMIT


def _recursion_limit_hint() -> str:
    """达到步数安全上限时追加在答案末尾的提示文案。"""
    return (f"（本轮工具执行步数已达到安全上限（{_RECURSION_SAFETY_LIMIT} 步），"
            "回答可能不完整。可发送「继续」让模型接着执行，或把任务拆成多步提问。）")


def conversation_round_count(history) -> int:
    """统计当前对话轮数：一条用户消息算一轮（工具调用不计），含本轮提问。"""
    n = sum(1 for h in (history or [])
            if isinstance(h, dict) and h.get("role") == "user")
    return n + 1


def round_limit_notice(history) -> str:
    """对话轮数超过设置上限时返回提示文案，否则返回空串。

    仅作提醒，不阻止本轮执行（spec 问答与流式输出 §5）。
    """
    try:
        limit = int(app_config.get("agent_max_turns") or 50)
    except (TypeError, ValueError):
        limit = 50
    n = conversation_round_count(history)
    if n > limit:
        return (f"当前对话轮数已超过设置的上限（{limit} 轮），继续对话会影响生成质量。"
                "建议新建会话或将长任务拆分后再继续。")
    return ""


def _tool_args_truncated_hint() -> str:
    """工具写入参数因单轮输出上限被截断时的提示文案（spec 长文档读写不截断 AC-12）。

    模型单轮生成的 content 参数超过 max_tokens 时，工具调用的 JSON 参数不完整、
    无法解析，表现为 AIMessage 的 invalid_tool_calls。此时不得静默写入半截内容或
    返回空回答，须向用户明确提示并引导改用分段写入。
    """
    return ("内容过长，工具写入参数在生成时被单轮输出上限截断，未能完整写入。"
            "请改用分段写入：先用 create_file 写入第一段，再用 append_file_content "
            "逐段追加后续内容（每段适当缩短），不要用省略标记代替正文。"
            "也可在设置页调高「单轮输出上限」后重试。")


# DashScope / 通用 OpenAI 兼容端点常见错误码 → 人类可读中文提示
# 参考：https://help.aliyun.com/zh/model-studio/developer-reference/error-codes
_DASHSCOPE_ERROR_CODE_HINTS = {
    "DataSecurityCheckFailed": "请求或回答触发了内容安全管控，请修改问题表述后重试。",
    "DataSecurityCheckFailed.Content": "回答内容触发了安全管控，模型未生成有效回复。",
    "InvalidParameter": "请求参数有误，请检查模型名称、API Key 等配置是否正确。",
    "InvalidParameter.ApiKey": "API Key 无效或已过期，请在设置页重新配置。",
    "InvalidParameter.Timeout": "模型响应超时，请稍后重试或检查网络。",
    "InvalidParameter.ServiceTimeout": "模型服务超时，请稍后重试。",
    "ServiceUnavailable": "模型服务暂时不可用，请稍后重试。",
    "Throttling": "请求过于频繁，请稍后再试。",
    "Throttling.RateLimit": "请求频率超过限制，请降低并发或稍后重试。",
    "Throttling.Quota": "调用额度已用完，请在阿里云控制台充值后重试。",
    "InsufficientQuota": "账户可用额度不足，请在阿里云控制台充值。",
    "PaymentRequired": "账户已欠费，请完成充值后重试。",
    "AuthenticationError": "API Key 认证失败，请检查 Key 是否正确。",
    "PermissionDenied": "当前账户无权访问该模型，请在阿里云控制台开通权限。",
    "ModelNotFound": "所选模型不存在或未开通，请更换模型后重试。",
}


def _humanize_llm_exception(exc: Exception) -> str:
    """把 LLM 调用过程中抛出的异常翻译成人类可读的中文提示。

    DashScope OpenAI 兼容端点报错时，OpenAI SDK / LangChain ChatOpenAI
    会把 HTTP 状态码 + JSON 错误体塞进异常的 str(e) 里，形态为：
        "Error code: 400 - {'error': {'code': 'xxx', 'message': 'yyy'}}"
    本函数从中提取 error.code / error.message，对照白名单给出中文；
    未命中时降级为「异常类型: 原始错误信息」，保证前端总能展示。
    """
    raw = str(exc)
    # 尝试提取 JSON 错误体：openai-python 的 BadRequestError 格式
    m = re.search(r"Error code:\s*\d+\s*-\s*(\{.*\})", raw)
    code = None
    detail = None
    if m:
        try:
            payload = json.loads(m.group(1).replace("'", '"'))
            err = payload.get("error", {}) if isinstance(payload, dict) else {}
            code = err.get("code")
            detail = err.get("message")
        except Exception:
            pass
    # 兜底：在 raw 字符串里直接搜常见错误码
    if not code:
        for candidate in _DASHSCOPE_ERROR_CODE_HINTS:
            if candidate in raw:
                code = candidate
                break

    hint = _DASHSCOPE_ERROR_CODE_HINTS.get(code) if code else None
    if hint:
        msg = hint
        if detail and detail not in hint:
            msg = f"{hint}（{detail}）"
    else:
        # 未识别到已知错误码：输出原始信息但去掉 "Error code: 400 - " 这类冗长前缀
        msg = re.sub(r"^Error code:\s*\d+\s*-\s*", "", raw)
        msg = f"{type(exc).__name__}: {msg}"
    return msg


def _extract_token_usage(msg):
    """从 LLM 消息中提取 token 用量，统一为 prompt/completion/total 三个键。

    兼容两种来源：LangChain 标准 usage_metadata（input/output/total_tokens）
    与 OpenAI 风格 response_metadata.token_usage（prompt/completion/total_tokens）。
    均未返回 usage 时返回 None。
    """
    um = getattr(msg, "usage_metadata", None)
    if isinstance(um, dict) and um:
        return {"prompt_tokens": um.get("input_tokens"),
                "completion_tokens": um.get("output_tokens"),
                "total_tokens": um.get("total_tokens")}
    rm = getattr(msg, "response_metadata", None)
    if isinstance(rm, dict):
        tu = rm.get("token_usage")
        if isinstance(tu, dict) and tu:
            return {"prompt_tokens": tu.get("prompt_tokens"),
                    "completion_tokens": tu.get("completion_tokens"),
                    "total_tokens": tu.get("total_tokens")}
    return None


# ===== 工具调用真实性校验（specs/done/工具调用真实性约束.md）=====
# 只有这些「写操作」工具的成功返回，才能作为回答中对应完成声明的依据。
# 只读/检索类工具不在此表内：仅调用它们等于没有执行。
_WRITE_TOOL_DOMAINS = {
    # 文件 / 目录增删改与存档
    "create_directory": "file", "delete_directory": "file", "rename_directory": "file",
    "create_file": "file", "delete_file": "file", "write_file_content": "file",
    "append_file_content": "file", "rename_file": "file", "replace_text": "file",
    "insert_after": "file", "insert_before": "file", "replace_lines": "file",
    "patch_file": "file", "copy_file": "file", "copy_directory": "file",
    "move_file": "file", "move_directory": "file", "save_asset_file": "file",
    "save_current_edit_file": "file", "delete_session_file": "file",
    # 图片
    "generate_image": "image", "edit_image": "image", "search_images": "image",
    "save_image_to_assets": "image", "grade_image": "image",
    # 视频
    "generate_video": "video", "generate_video_frames": "video",
    "generate_video_references": "video", "edit_video": "video",
    "extend_video": "video", "upscale_video": "video", "grade_video": "video",
    "resize_video": "video",
    "save_video_to_assets": "video",
    # 音视频处理
    "split_audio": "media", "clip_audio": "media", "clip_video": "media",
    "extract_video_audio": "media", "remove_video_audio": "media",
    "replace_video_audio": "media", "extract_video_frames": "media",
    "merge_videos": "media", "prepare_mtv_segments": "file",
}

# 跨域产出：工具名只标出主域，但一次成功调用还会产出其他类型的成果。
# 例如 extract_video_frames 产出帧图片（image）、merge_videos 产出视频（video）、
# split_audio / clip_audio 产出音频文件（file）。若只按主域记账，agent 如实声明
# 「帧图片已保存」「视频已保存到资产」「音频已保存到目录」会被误判为未执行而拦截
# （specs/done/工具调用真实性约束.md AC-15）。
# 记账口径与既有做法一致：只看本次调用是否成功，不区分落在会话临时还是资产目录。
_TOOL_ARTIFACT_DOMAINS = {
    "extract_video_frames": frozenset({"image"}),   # 抽取出的帧图片
    "merge_videos": frozenset({"video"}),           # 合并产物 mp4
    "clip_video": frozenset({"video"}),             # 视频片段
    "clip_audio": frozenset({"file"}),              # 音频片段文件
    "split_audio": frozenset({"file"}),             # 音频切片文件
    "extract_video_audio": frozenset({"file"}),     # 从视频中提取的音频文件
    "remove_video_audio": frozenset({"video"}),     # 无声视频
    "replace_video_audio": frozenset({"video"}),    # 替换音轨后的视频
    # 图片/视频落盘到资产目录：结果里是「已保存到资产：<路径>」，确实新建了文件。
    # 只按 image/video 记账时，agent 如实说「已保存到 Emilia 目录」会被误判成未执行
    # 文件操作而拦截（截图场景：图片落盘成功但回答被改成「没有检测到文件操作」）。
    "save_image_to_assets": frozenset({"file"}),
    "save_video_to_assets": frozenset({"file"}),
}
_EMPTY_DOMAINS = frozenset()

_DOMAIN_LABELS = {
    "file": "文件/目录操作",
    "image": "图片生成或保存",
    "video": "视频生成或编辑",
    "media": "音视频处理",
}

# 回答正文里出现这些标记，说明模型在复述工具轨迹（属于越界内容）。
_TRACE_BLOCK_MARKERS = (
    "[上轮工具调用记录", "[系统附注·上一轮工具结果", "[工具调用记录",
    "请勿怀疑为编造",
)

# 否定表述先剔除，避免「无需修改」「未删除」被当作完成声明。
_NEGATED_ACTION_RE = re.compile(
    r"(?:无需|不用|不需要|未|没有|并未|尚未)[^。！？\n]{0,10}"
    r"(?:修改|更新|调整|改动|删除|创建|写入|保存)"
)

_FILE_DONE_VERBS = (
    "插入|插好|插进|写入|写进|写到|写好|保存|存档|存好|创建|新建|修改|改好|更新"
    "|替换|删除|移除|重命名|改名|复制|移动|转存|追加|落盘"
)
_FILE_OBJECT = r"(?:文件|文档|章节|目录|文件夹|内容|图片|图|引用|正文|路径|\.md)"

# 完成声明：必须带「已完成」语义（前缀 已/已经/成功，或后缀 了/好了/完毕 等）。
# 普通叙述（「如何插入文件」「已删除的文件可以恢复」）不会命中，避免误伤正常问答。
# 检测顺序按具体到宽泛：图片/视频/媒体的声明常夹带「保存/写入到目录」等文件动词，
# 先判定具体域，最后才回落到 file，保证如实说明里的类别准确。
_CLAIM_PATTERNS = {
    "image": re.compile(
        r"(?:已|已经|刚刚|刚|成功)[^。！？\n]{0,12}?(?:生成|画好|绘制|创作|出图)(?!的)"
        r"[^。！？\n]{0,12}?(?:图片|图|插画|海报|照片)"
        r"|(?:图片|图|插画|海报|照片)[^。！？\n]{0,10}?(?:已|已经)(?!的)"
        r"[^。！？\n]{0,8}?(?:生成|画好|绘制|保存)"
        r"|(?:图片|图)(?:已)?生成好了"
    ),
    "video": re.compile(
        r"(?:已|已经|刚刚|刚|成功)[^。！？\n]{0,12}?(?:生成|剪辑|延长|编辑|合成)(?!的)"
        r"[^。！？\n]{0,12}?视频"
        # 间隙排除「音」：避免把「视频中的音频已保存」「视频的音频已保存」这类
        # 以音频为对象的句子误判成视频完成声明。
        r"|视频[^。！？\n音]{0,10}?(?:已|已经)(?!的)[^。！？\n]{0,8}?(?:生成|剪辑|延长|合成|保存)"
    ),
    "media": re.compile(
        r"(?:已|已经|刚刚|刚|成功)[^。！？\n]{0,12}?(?:切分|截取|提取|合并|排序|消除|消音|替换)(?!的)"
        r"[^。！？\n]{0,12}?(?:音频|视频|帧)"
    ),
    "file": re.compile(
        rf"(?:已|已经|刚刚|刚|成功)[^。！？\n]{{0,30}}?(?:{_FILE_DONE_VERBS})(?!的)"
        rf"[^。！？\n]{{0,20}}?{_FILE_OBJECT}"
        r"|(?:插入|插进|插|写入|写进|保存|存档|转存|落盘|删除|重命名|改名)"
        r"(?:了|好了|进去|完毕)"
    ),
}

# 文件写入工具在落盘前会自动把会话临时图片转存到资产 images/
# （_migrate_session_images_in_md，见 specs/done/真实图片搜索与百科配图.md §4）。
# 这件事隐式发生、工具名仍属 file 域，真实性校验只按工具名记账会漏掉，导致 agent
# 用 patch_file 插入已有图片后如实说「图片已保存」被误拦。
# 写工具成功且结果里带以下任一标记，视同「图片保存」已发生：
#   - 人类可读标记：已自动转存 N 张图片
#   - save_asset_file / save_current_edit_file 的 JSON 字段 migrated_images > 0
_IMAGE_SAVED_RE = re.compile(r"已自动转存\s*\d+\s*张图片|\"migrated_images\"\s*:\s*[1-9]\d*")

# 生成/抽取类工具把产物落盘到资产目录时，输出带「已保存到资产」或「（资产）」标记。
# 这确实新建了文件：agent 如实说「视频已生成并保存到资产目录」「尾帧已保存到衔接帧目录」
# 属于有依据的文件落盘声明，需同记 file 域；否则本轮没有其它文件写工具时会被误判成
# 「没有检测到文件/目录操作」而整段替换（红瞳会话 seg_002 场景）。
# 只对写工具/媒体工具生效：read_file 等只读工具读到的文本里可能含同样字样，不能据此授信。
_ASSET_SAVED_RE = re.compile(r"已保存到资产|（资产）")


def _tool_result_failed(out: str) -> bool:
    """判断工具输出是否为失败（与前端 toolTraceSummary 的判定保持一致）。"""
    s = (out or "").strip()
    if not s:
        return True
    head = s[:30]
    return (s.startswith("错误") or s.startswith("无操作")
            or s.startswith("未找到") or s.startswith("未搜索到")
            or "失败：" in head or "失败:" in head)


def _first_line(text: str, limit: int = 120) -> str:
    line = (text or "").strip().split("\n")[0].strip()
    return line[:limit]


def _record_tool_result(ok_domains: set, failed: dict, name: str, output: str) -> None:
    """把一次写工具结果记入本轮账本：成功记域，失败记首个错误原因。"""
    out = "" if output is None else str(output)
    failed_flag = _tool_result_failed(out)
    domain = _WRITE_TOOL_DOMAINS.get(name)
    if domain:
        if failed_flag:
            failed.setdefault(domain, _first_line(out))
        else:
            ok_domains.add(domain)
    if not failed_flag:
        # 跨域产出：工具成功即视为产出了对应成果域（帧图片/视频/音频文件等）。
        ok_domains |= _TOOL_ARTIFACT_DOMAINS.get(name, _EMPTY_DOMAINS)
        # 文件写入工具落盘时自动转存了会话临时图片 → 图片域同样记成功。
        # 仅在成功时记账：失败结果不会触发转存，不应授信。
        if _IMAGE_SAVED_RE.search(out):
            ok_domains.add("image")
        # 产物落盘资产目录 = 新建了文件，file 域同样记成功
        if (domain or name in _TOOL_ARTIFACT_DOMAINS) and _ASSET_SAVED_RE.search(out):
            ok_domains.add("file")


def _ledger_from_messages(messages) -> tuple:
    """同步链路：从 agent 返回的消息里还原本轮写工具结果账本。"""
    ok_domains, failed = set(), {}
    for m in messages or []:
        if getattr(m, "type", "") != "tool":
            continue
        content = getattr(m, "content", "")
        if isinstance(content, list):
            content = "".join(
                blk.get("text", "") if isinstance(blk, dict) else str(blk)
                for blk in content)
        _record_tool_result(ok_domains, failed, getattr(m, "name", "") or "",
                            "" if content is None else str(content))
    return ok_domains, failed


def _strip_trace_block(text: str) -> str:
    """剔除回答正文里被复述的工具轨迹段（轨迹本不该出现在回答里）。

    轨迹附注总是追加在末尾，因此从最早出现的标记处截断到结尾即可；
    保留标记之前的有效回答，避免「回答正确但含轨迹」被整段丢弃。
    """
    s = text or ""
    cut = len(s)
    for marker in _TRACE_BLOCK_MARKERS:
        idx = s.find(marker)
        if idx != -1:
            cut = min(cut, idx)
    return s[:cut].rstrip()


def _detect_unverified_claim(answer: str, ok_domains: set) -> str:
    """检测「声称完成但本轮无对应成功工具结果」的回答。

    返回命中的域（file/image/video/media），未命中返回空串。
    判定偏保守：宁可漏判，也不拦截正常问答；调用前应先用
    _strip_trace_block 去掉轨迹段，只校验真正的回答内容。
    """
    text = answer or ""
    cleaned = _NEGATED_ACTION_RE.sub("", text)
    for domain, pattern in _CLAIM_PATTERNS.items():
        if domain in ok_domains:
            continue
        if pattern.search(cleaned):
            return domain
    return ""


def _honest_claim_text(domain: str, failed: dict) -> str:
    """未通过真实性校验时的如实回答文案。"""
    if domain == "trace":
        return ("（工具调用记录由系统展示，不属于回答正文；本轮实际执行结果请以界面上的"
                "工具记录为准。）")
    label = _DOMAIN_LABELS.get(domain, "操作")
    reason = failed.get(domain)
    if reason:
        return (f"本轮「{label}」没有成功执行，因此不能确认已完成。\n\n"
                f"失败原因：{reason}\n\n请重试，或告诉我下一步怎么处理。")
    return (f"本轮没有检测到「{label}」的执行结果，因此不能确认已完成。\n\n"
            "我不会把没做的事说成已完成。需要我重新执行吗？")


def _run_once(query: str, mode: str = "auto", history: list = None, files: list = None,
              external_docs: list = None, web_search: bool = False, assets_root: Path = None,
              session_id: str = None, deep_think: str = LEVEL_OFF,
              extra_body: dict = None, work_guide: dict = None,
              memory_block: str = ""):
    """执行一次同步问答（单次尝试）；参数被拒时抛 _ParamRejection 交由上层重试。"""
    if mode not in MODE_INSTRUCTION:
        mode = "auto"
    _reset_metadata_ctx()
    _reset_file_ops_ctx()
    _reset_chat_question()
    _set_assets_root(assets_root)
    _set_session_id(session_id)
    _set_reference_images(_build_reference_registry(external_docs))
    agent = get_agent(web_search=web_search, mode=mode, level=normalize_level(deep_think),
                      extra_body=extra_body)
    pinned = build_pinned_context(files, external_docs)
    try:
        result = agent.invoke(
            {"messages": _build_messages(query, mode, history, pinned, work_guide,
                                         memory_block)},
            config={"recursion_limit": _recursion_limit()},
        )
    except GraphRecursionError:
        # 达到单轮步数安全上限：LangGraph 直接抛错且不返回消息状态，
        # 以提示文案作为答案兜底（spec：答案末尾追加「安全上限」提示）
        return {"answer": _recursion_limit_hint(), "tool_calls": [],
                "metadata": _metadata_list()}
    except Exception as e:
        # 参数不被当前模型支持：交给上层按能力缓存降级重试
        new_body, retryable = thinking_capability.plan_retry(
            e, extra_body or {}, *_llm_identity())
        if extra_body is not None and retryable:
            raise _ParamRejection(new_body, e) from e
        raise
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
        if ctype in ("ai", "assistant") and m.content:
            answer = m.content
            break
    # 工具参数因单轮输出上限被截断（invalid_tool_calls）：不得静默返回空回答或回显用户问题，
    # 给出明确错误提示（spec 长文档读写不截断 AC-12）
    if not answer and any(getattr(m, "invalid_tool_calls", None) for m in messages):
        _safe_print("[react_agent] 工具参数解析失败（疑似被单轮输出上限截断），已提示分段写入")
        answer = _tool_args_truncated_hint()
    if not answer:
        answer = "（未能生成回答）"

    # 工具调用真实性：先剔除模型复述的轨迹段，再判断「声称完成」是否真有工具结果支撑。
    # 违规时改为如实说明，避免「空口说白话」（spec 工具调用真实性约束 AC-10）。
    raw_answer = answer
    answer = _strip_trace_block(raw_answer)
    ok_domains, failed = _ledger_from_messages(messages)
    claim = _detect_unverified_claim(answer, ok_domains)
    if claim:
        _safe_print(f"[react_agent] 检测到未经工具验证的完成声明（{claim}），已改为如实说明")
        answer = _honest_claim_text(claim, failed)
    elif not answer:
        # 回答只有被复述的工具轨迹段：换成中立的轨迹说明
        answer = _honest_claim_text("trace", failed)

    # 普通聊天结构化提问：同步链路没有事件通道，把问题与选项并入答案文本，
    # 避免模型调用 ask_user 后返回空回答
    chat_question = _get_chat_question()
    if chat_question is not None:
        _reset_chat_question()
        lines = [chat_question.get("summary") or chat_question.get("question") or ""]
        labels = [o.get("label") for o in chat_question.get("options") or [] if o.get("label")]
        if labels:
            lines.append("选项：" + " / ".join(labels))
        qtext = "\n\n".join(s for s in lines if s)
        if qtext:
            answer = qtext if answer in ("", "（未能生成回答）") else answer + "\n\n" + qtext

    return {"answer": answer, "tool_calls": tool_calls, "metadata": _metadata_list()}


def run_query(query: str, mode: str = "auto", history: list = None, files: list = None,
              external_docs: list = None, web_search: bool = False, assets_root: Path = None,
              session_id: str = None, deep_think: str = LEVEL_OFF,
              work_guide: dict = None, memory_block: str = ""):
    """执行一次问答（同步），返回 {answer, tool_calls, metadata}。

    深度思考参数按当前模型自适应：理想参数被接口拒绝时，自动去参/降档重试。
    """
    level = normalize_level(deep_think)
    provider, model = _llm_identity()
    body = _initial_extra_body(level, model, provider)
    for _ in range(_MAX_ADAPTIVE_ATTEMPTS):
        try:
            return _run_once(query, mode=mode, history=history, files=files,
                             external_docs=external_docs, web_search=web_search,
                             assets_root=assets_root, session_id=session_id,
                             deep_think=level, extra_body=body, work_guide=work_guide, memory_block=memory_block)
        except _ParamRejection as rj:
            _safe_print(f"[react_agent] 深度思考参数 {body} 不被当前模型支持，"
                        f"已自适应降级为 {rj.new_body} 后重试")
            body = rj.new_body
    # 重试上限内仍未成功：以无思考参数做最后一次尝试（保证问答可继续）
    return _run_once(query, mode=mode, history=history, files=files,
                     external_docs=external_docs, web_search=web_search,
                     assets_root=assets_root, session_id=session_id,
                     deep_think=level, extra_body={}, work_guide=work_guide, memory_block=memory_block)


# 写入会话交互日志时，单个工具返回结果保留的最大字符数（超出截断，避免日志膨胀）
_TOOL_OUTPUT_LOG_LIMIT = 2000

# 等待模型事件期间检查停止标记的间隔（秒）
_STOP_POLL_INTERVAL = 0.2


async def _wait_should_stop(should_stop, interval=_STOP_POLL_INTERVAL):
    """异步轮询停止标记：置位后返回 True。"""
    while not should_stop():
        await asyncio.sleep(interval)
    return True


async def _aiter_with_stop(agen, should_stop):
    """带协作式取消的异步迭代。

    只在事件边界检查停止信号的缺陷：本地部署模型单次请求（长提示词预处理、
    慢速生成、阻塞工具）可能几十秒不产出任何事件，这段时间「停止」完全失效。
    这里把「取下一个事件」与「等待停止标记」并发竞争，命中停止即取消在途的
    模型请求并结束迭代，随后由上层补发 stopped 收尾。
    """
    if not callable(should_stop):
        async for item in agen:
            yield item
        return
    it = agen.__aiter__()
    while True:
        if should_stop():
            return
        nxt = asyncio.ensure_future(it.__anext__())
        stop_waiter = asyncio.ensure_future(_wait_should_stop(should_stop))
        try:
            done, _ = await asyncio.wait(
                {nxt, stop_waiter}, return_when=asyncio.FIRST_COMPLETED)
        except asyncio.CancelledError:
            nxt.cancel()
            stop_waiter.cancel()
            raise
        if stop_waiter in done and not nxt.done():
            # 停止先到：取消在途请求（httpx 流会随任务取消而中断）
            nxt.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await nxt
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await it.aclose()
            return
        stop_waiter.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await stop_waiter
        try:
            item = nxt.result()
        except StopAsyncIteration:
            return
        yield item


async def _stream_once(query: str, mode: str = "auto", history: list = None, files: list = None,
                       external_docs: list = None, web_search: bool = False,
                       assets_root: Path = None, session_id: str = None,
                       deep_think: str = LEVEL_OFF, extra_body: dict = None,
                       should_stop=None, work_guide: dict = None,
                       memory_block: str = "", task_controller=None,
                       task_pass_prompt: str = None):
    """流式执行问答，逐条 yield 事件字典。

    事件类型：
      {"type": "reasoning_token", "text": str}  深度思考过程 token（灰色小字，可折叠）
      {"type": "thinking_token", "text": str}   LLM 推理过程 token（灰色显示）
      {"type": "answer_token", "text": str}     最终回答 token（黑色显示）
      {"type": "tool_call", "tool": str, "input": str}  工具开始调用
      {"type": "tool_result", "tool": str, "metadata": dict}  工具执行完毕，含实体/文档/关系图
      {"type": "finalize_answer"}   标记当前推理块为最终回答（前端转黑色）
      {"type": "done", "metadata": list, "file_ops": list, "token_usage": dict,
       "reasoning_content": str}  全部结束；reasoning_content 为本轮完整思考过程文本
    """
    if mode not in MODE_INSTRUCTION:
        mode = "auto"
    level = normalize_level(deep_think)
    _reset_metadata_ctx()
    _reset_file_ops_ctx()
    _reset_chat_question()
    _set_assets_root(assets_root)
    _set_session_id(session_id)
    _set_reference_images(_build_reference_registry(external_docs))
    # 取消信号注入请求上下文：工具（如视频生成轮询）可直接读取以尽快退出
    _set_should_stop(should_stop)
    # 任务模式：把控制器注入上下文，write_todos 据此校验并更新白板
    if task_controller is not None:
        task_controller_mod.set_active_controller(task_controller)
        agent = get_agent(web_search=web_search, mode=mode, level=level,
                          extra_body=extra_body, task_mode=True)
    else:
        agent = get_agent(web_search=web_search, mode=mode, level=level,
                          extra_body=extra_body)
    pinned = build_pinned_context(files, external_docs)
    # 深度思考策略：用于提取思考过程（屏蔽各模型返回方式差异）
    lc = app_core.get_llm_config()
    strategy = select_strategy(lc["model"], lc["provider"])

    # 图像工具元数据基线：记录每次工具调用前的 metadata 长度，
    # on_tool_end 仅透传本次调用新增的条目，避免失败调用误挂上一次的图片卡片
    tool_meta_baseline = {}
    # 图像工具失败熔断：连续失败（返回「错误：…」）达到上限后提前收尾，
    # 避免模型反复重试同一耗时的生成调用导致一轮问答长时间不结束
    image_fail_count = 0
    video_fail_count = 0
    # 图像工具调用起止计时：tool_result 事件携带 img_elapsed（秒），
    # 随 turn_events 持久化，前端恢复会话后仍能展示每张图的生成耗时
    img_run_start = {}
    # 视频工具起止计时：tool_result 携带 video_elapsed，前端展示生成耗时
    video_run_start = {}
    # 本轮写工具结果账本：只有成功返回的写工具才能支撑回答中的完成声明
    ok_domains = set()
    failed_domains = {}

    # 流式分类状态机：
    #   - 每个 LLM 消息的 token 先暂存到 cur_buf，实时以 thinking_token 流出
    #   - on_chat_model_end 时判断该消息是否带 tool_calls：
    #       * 带 tool_calls → 确认为推理，已流出的灰色不变
    #       * 不带 tool_calls → 为最终回答，发送 finalize_answer 让前端把灰色转黑色
    # 注意：DashScope 兼容端点的 tool_call 消息 content 通常为空，
    # 但若模型输出了思考文本，会以 thinking_token 实时流出。
    cur_has_tools = False
    streamed_parts = []  # 本轮已流出的全部 LLM 文本（递归超限时兜底为答案）
    final_answer = ""    # 已确认的最终回答全文（最后一条不带 tool_calls 的消息）
    # 暂存的最终回答候选：流结束后先做工具调用真实性校验，通过才 finalize
    pending_final = None
    reasoning_content = ""  # 本轮完整深度思考过程文本，done 事件携带并写入会话日志
    token_usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    usage_seen = False   # 本轮是否有任一 LLM 消息返回了 usage 信息
    # 参数解析失败（invalid_tool_calls）的工具名队列：等待后续 on_tool_start
    # 逐条消费，用于把这些「只发出调用、不会执行」的事件打标 invalid
    invalid_tool_queue = []

    try:
        _events = agent.astream_events(
            {"messages": _build_messages(task_pass_prompt or query, mode, history,
                                         pinned, work_guide, memory_block)},
            version="v2",
            config={"recursion_limit": _recursion_limit()},
        )
        # 等待模型事件期间持续检查取消信号（见 _aiter_with_stop）：
        # 命中即取消在途请求并退出迭代，不再产出任何事件（含 done）
        async for event in _aiter_with_stop(_events, should_stop):
            etype = event.get("event")
            data = event.get("data", {})

            if etype == "on_chat_model_start":
                cur_has_tools = False

            elif etype == "on_chat_model_stream":
                chunk = data.get("chunk")
                # 深度思考过程：通过策略提取（屏蔽各模型返回方式差异）
                reasoning = strategy.extract_reasoning(chunk)
                if reasoning:
                    reasoning_content += reasoning
                    yield {"type": "reasoning_token", "text": reasoning}
                # ReAct 推理 / 最终回答（content）
                content = getattr(chunk, "content", "") or ""
                if content:
                    streamed_parts.append(content)
                    yield {"type": "thinking_token", "text": content}

            elif etype == "on_chat_model_end":
                msg = data.get("output")
                # 采集本轮 token 用量（模型未返回 usage 时跳过，保持空累计）
                usage = _extract_token_usage(msg)
                if usage:
                    usage_seen = True
                    for k in token_usage:
                        v = usage.get(k)
                        if isinstance(v, int):
                            token_usage[k] += v
                calls = getattr(msg, "tool_calls", None)
                invalid = getattr(msg, "invalid_tool_calls", None) or []
                if invalid:
                    # 工具参数 JSON 不完整/解析失败：多因单轮输出上限截断所致。
                    # 这些调用只会发出 on_tool_start，不会真正执行、也没有 tool_result。
                    # 无论同一消息里是否还有合法调用都必须报出来，否则用户会误以为
                    # 批量编辑等工具已经执行（前端也拿不到可展开的完整参数）。
                    names = [c.get("name") for c in invalid if isinstance(c, dict)]
                    _safe_print(
                        f"[react_agent] 工具参数解析失败（疑似被单轮输出上限截断）：{names}")
                    invalid_tool_queue.extend(n for n in names if n)
                    if calls:
                        # 还有合法调用：用灰色提示行告知，避免覆盖后续正常回答
                        yield {"type": "notice", "text": _tool_args_truncated_hint()}
                    else:
                        # 没有任何合法调用：明示错误，防止被当成空回答
                        yield {"type": "error", "message": _tool_args_truncated_hint()}
                if calls:
                    cur_has_tools = True
                elif invalid:
                    cur_has_tools = True
                else:
                    # 不带 tool_calls 的 LLM 消息 = 最终回答候选；先暂存，
                    # 等本轮结束后校验「声称完成是否真有工具结果」，再决定是否 finalize。
                    ans_text = getattr(msg, "content", "") or ""
                    final_answer = ans_text
                    pending_final = ans_text

            elif etype == "on_tool_start":
                # 工具名在事件顶层 name 字段，不在 data 里
                name = event.get("name") or ""
                inp = data.get("input") or {}
                # 提取工具输入摘要（query/path/name/reference/source/prompt 等关键参数）
                q = _tool_input_summary(inp)
                _safe_print(f"[工具调用] {name}: {q}")
                if (name in _IMAGE_TOOL_NAMES or name in _VIDEO_TOOL_NAMES
                        or name in _MEDIA_TOOL_NAMES):
                    run_id = event.get("run_id") or ""
                    tool_meta_baseline[run_id] = len(_metadata_list())
                    if name in _IMAGE_TOOL_NAMES:
                        img_run_start[run_id] = time.monotonic()
                    elif name in _VIDEO_TOOL_NAMES:
                        video_run_start[run_id] = time.monotonic()
                # 媒体工具额外携带日志明细（前端气泡仍用简短摘要 input）
                ev = {"type": "tool_call", "tool": name, "input": q}
                # 参数解析失败的调用：只发出调用、不会执行也没有 tool_result，
                # 打标后前端可明确提示「未执行」，避免误以为已修改文件
                if name in invalid_tool_queue:
                    invalid_tool_queue.remove(name)
                    ev["invalid"] = True
                detail = _media_log_detail(name, inp, q)
                if detail:
                    ev["log_input"] = detail
                # 图像 / 视频生成工具：前端气泡可展开查看完整提示词与关键参数
                # （inp 为 dict 时才带，避免其它工具把全量文件内容塞进事件）
                if isinstance(inp, dict):
                    if name in _IMAGE_TOOL_NAMES | _VIDEO_TOOL_NAMES:
                        # 精简成前端需要的字段：prompt、尺寸、画幅、时长、模型等
                        ev["full_input"] = {k: v for k, v in inp.items()
                                            if k in ("prompt", "duration", "resolution", "ratio",
                                                     "path", "source_video", "name",
                                                     "first_frame", "last_frame",
                                                     "first_guide_image", "silent",
                                                     "references", "audio_url")}
                    elif name == "patch_file":
                        # 批量编辑：前端展开后可逐条查看 op 类型与具体改动
                        full = _patch_full_input(inp)
                        if full:
                            ev["full_input"] = full
                yield ev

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
                # 仅文档检索工具（entity/vector/hybrid_retrieve）会通过 _collect_metadata
                # 写入请求级元数据；非检索工具（get_current_datetime、tavily_search 等）
                # 不发送元数据，避免前端渲染空的/张冠李戴的「检索结果」块。
                _metas = _metadata_list()
                if name in _RETRIEVAL_TOOL_NAMES and _metas:
                    meta = _metas[-1]
                elif (name in _IMAGE_TOOL_NAMES or name in _VIDEO_TOOL_NAMES
                      or name in _MEDIA_TOOL_NAMES):
                    # 图像/视频工具只在成功时 _append_metadata；仅当本次调用确实新增了条目
                    # 才透传，失败调用（返回「错误：…」）不下发对应卡片
                    base = tool_meta_baseline.pop(event.get("run_id") or "", len(_metas))
                    meta = _metas[base] if len(_metas) > base else None
                else:
                    meta = None
                result_ev = {"type": "tool_result", "tool": name,
                             "metadata": meta, "output": out_str}
                # 记账：写工具的成功/失败决定回答里的完成声明是否成立
                _record_tool_result(ok_domains, failed_domains, name, out_str)
                # 任务模式：记录当前任务真实成功的写工具证据（含目标文本）
                if task_controller is not None:
                    task_controller.record_tool_evidence(name, out_str)
                if name in _IMAGE_TOOL_NAMES:
                    start = img_run_start.pop(event.get("run_id") or "", None)
                    if start is not None:
                        result_ev["img_elapsed"] = max(0, round(time.monotonic() - start))
                if name in _VIDEO_TOOL_NAMES:
                    start = video_run_start.pop(event.get("run_id") or "", None)
                    if start is not None:
                        result_ev["video_elapsed"] = max(0, round(time.monotonic() - start))
                yield result_ev
                # 普通聊天：ask_user 提出结构化问题后本轮立即结束，不再执行其他工具
                # （与任务模式同语义），问题随 chat_question 事件下发给前端卡片
                if task_controller is None and name == "ask_user":
                    break
                # write_todos 被接受或 ask_user 提出确认问题后，当前 pass 立即关闭：
                # 同一 pass 内不再接受其他业务工具调用，保证证据与问题只归属当前任务
                if task_controller is not None and (
                        task_controller.accepted_this_pass
                        or task_controller.question_asked
                        or task_controller.reject_exhausted):
                    break
                if name in _IMAGE_TOOL_NAMES and out_str.startswith("错误"):
                    image_fail_count += 1
                    if image_fail_count >= IMAGE_FAIL_LIMIT:
                        # 图像生成连续失败：下发最终回答并终止本轮，
                        # 防止模型无限重试（单次生成最长可达数分钟）
                        text = ("图像生成已连续失败 "
                                f"{image_fail_count} 次，本轮问答已终止。\n\n"
                                f"最近一次错误：{out_str}\n\n"
                                "请检查网络连通性与图像模型配置后重试，"
                                "或在设置页更换其他图像生成模型。")
                        _safe_print(f"[react_agent] 图像工具连续失败 {image_fail_count} 次，提前收尾")
                        # 任务模式不在这里定稿：控制器可能续跑其它 pass，最终回答
                        # 统一由白板生成；抢发失败定稿会与后续成功定稿拼接成矛盾正文
                        if task_controller is None:
                            yield {"type": "finalize_answer", "text": text}
                        break
                if name in _VIDEO_TOOL_NAMES and out_str.startswith("错误"):
                    # 视频生成单次耗时很长且非幂等：失败达到上限即终止本轮，绝不自动重试
                    video_fail_count += 1
                    if video_fail_count < VIDEO_FAIL_LIMIT:
                        continue
                    text = ("视频生成失败，本轮问答已终止。\n\n"
                            f"错误详情：{out_str}\n\n"
                            "请先修正上述问题（模型配置、参数或参考素材）后再试；"
                            "视频生成不会自动重试，避免重复耗时与重复计费。")
                    _safe_print("[react_agent] 视频工具失败，提前收尾")
                    # 与图像熔断同理：任务模式下失败原因已随 tool_result 记录，
                    # 最终成功/失败由白板汇总，避免与后续定稿拼接
                    if task_controller is None:
                        yield {"type": "finalize_answer", "text": text}
                    break

        # 任务模式：本 pass 只提供候选回答，不在这里 finalize；最终回答由服务端按白板生成
        if task_controller is not None:
            task_controller_mod.set_active_controller(None)
            if callable(should_stop) and should_stop():
                return
            # 候选回答：优先无工具消息的正文；模型把答案与工具调用放在同一条消息时，
            # 退回到本轮已流出的全部正文，避免完整答案被丢弃后只剩摘要
            task_controller.note_pass(pending_final or final_answer or "".join(streamed_parts))
            return

        # 工具调用真实性校验：回答声称完成，但本轮没有对应写工具的成功结果（或工具失败）
        # 时，不下发这条虚假回答；先 retract 清空前端已流出的内容，再改为如实说明。
        # 纯问答/解释类回答不含完成声明，不会命中，行为与改造前一致。
        if pending_final is not None and not (callable(should_stop) and should_stop()):
            original = pending_final or ""
            cleaned = _strip_trace_block(original)
            had_trace = cleaned != original.rstrip()
            claim = _detect_unverified_claim(cleaned, ok_domains) if cleaned else ""
            if claim:
                _safe_print(f"[react_agent] 检测到未经工具验证的完成声明（{claim}），已拦截并改为如实说明")
                yield {"type": "retract"}
                text = _honest_claim_text(claim, failed_domains)
                final_answer = text
                yield {"type": "thinking_token", "text": text}
                yield {"type": "finalize_answer", "text": text}
            elif had_trace and not cleaned:
                # 回答只有被复述的轨迹段：清空后换成中立的轨迹说明
                yield {"type": "retract"}
                text = _honest_claim_text("trace", failed_domains)
                final_answer = text
                yield {"type": "thinking_token", "text": text}
                yield {"type": "finalize_answer", "text": text}
            elif had_trace:
                # 有效回答 + 误复述的轨迹段：只去掉轨迹段，保留真实回答
                yield {"type": "retract"}
                final_answer = cleaned
                yield {"type": "thinking_token", "text": cleaned}
                yield {"type": "finalize_answer", "text": cleaned}
            else:
                yield {"type": "finalize_answer", "text": pending_final}

        # 普通聊天结构化提问：先定稿本轮已流出的正文（若模型没有正文则只有卡片），
        # 再下发 chat_question 事件；done 携带 awaiting_user 表示本轮在等用户答复
        chat_question = _get_chat_question()
        if chat_question is not None and not (callable(should_stop) and should_stop()):
            if pending_final is None:
                qtext = (final_answer or "".join(streamed_parts)).strip()
                if qtext:
                    final_answer = qtext
                    yield {"type": "finalize_answer", "text": qtext}
            yield {"type": "chat_question",
                   "question": task_question_mod.question_event(chat_question)}
    except GraphRecursionError:
        if task_controller is not None:
            # 任务模式：本 pass 未产生明确结果，交由控制器计无进展并续跑
            task_controller_mod.set_active_controller(None)
            task_controller.note_pass("")
            return
        # 达到单轮步数安全上限：把已流出内容作为最终回答下发，末尾追加提示（spec §5）
        hint = _recursion_limit_hint()
        base = final_answer or "".join(streamed_parts)
        text = f"{base}\n\n{hint}" if base else hint
        _safe_print(f"[react_agent] 已达到单轮步数安全上限（{_recursion_limit()}），提前收尾")
        yield {"type": "finalize_answer", "text": text}
    except Exception as e:
        # 参数不被当前模型支持：仅在尚未产出任何内容时交给上层降级重试，
        # 避免前端收到重复的思考/回答片段；重试仍失败则按普通异常处理。
        if extra_body is not None and not streamed_parts and not reasoning_content:
            new_body, retryable = thinking_capability.plan_retry(
                e, extra_body, *_llm_identity())
            if retryable:
                raise _ParamRejection(new_body, e) from e
        # LLM 调用异常（含安全管控、API Key 失效、网络错误等）统一翻译成可读提示，
        # 并继续 yield done 让前端正确收尾（不会卡死在"回答中"状态）
        _safe_print(f"[react_agent] LLM 调用异常：{type(e).__name__}: {e}")
        _msg = _humanize_llm_exception(e)
        if task_controller is not None:
            # 任务模式：模型调用异常属于运行级故障，交由控制器停止自动推进
            task_controller_mod.set_active_controller(None)
            task_controller.note_pass("", _msg)
            yield {"type": "error", "message": _msg}
            return
        yield {"type": "error", "message": _msg}

    # 已请求取消：不再下发 done（上层会以 stopped 事件收尾，且不做持久化）
    if callable(should_stop) and should_stop():
        return
    # 最终回答已通过 thinking_token + finalize_answer 流式输出给前端，
    # 这里发送结束信号与汇总的工具元数据、本轮文件操作列表、token 用量与完整思考过程。
    _done = {"type": "done", "metadata": _metadata_list(),
             "file_ops": _file_ops_list(),
             "token_usage": token_usage if usage_seen else {},
             "reasoning_content": reasoning_content}
    # 普通聊天提出问题后收尾：前端据此知道本轮在等用户答复（不当作任务完成）
    if _get_chat_question() is not None:
        _done["awaiting_user"] = True
    yield _done


async def task_intake(query: str, history: list = None):
    """用当前模型做结构化任务接入；失败时按保守降级规则返回。

    history 仅用于理解「它们/继续/依次」等指代，source_spans 仍必须来自本次用户原文。
    """
    async def _chat(prompt):
        resp = await llm.ainvoke([
            ("system", "你是任务接入器，只输出一个 JSON 对象，不要任何解释或代码块。"),
            ("human", prompt),
        ])
        content = getattr(resp, "content", "") or ""
        if isinstance(content, list):
            content = "".join(
                b.get("text", "") if isinstance(b, dict) else str(b) for b in content)
        return {"text": str(content), "usage": _extract_token_usage(resp)}

    return await task_intake_mod.classify(query, _chat, history)


def _merge_usage(total: dict, usage):
    if not isinstance(usage, dict):
        return
    for k in ("prompt_tokens", "completion_tokens", "total_tokens"):
        v = usage.get(k)
        if isinstance(v, int):
            total[k] = int(total.get(k) or 0) + v


def build_task_pass_prompt(original: str, board: dict, task: dict,
                           resume_note: str = "") -> str:
    """构造单个 pass 的 user 消息：原始请求 + 完整白板 + 当前任务。

    resume_note：用户/AI 对上一轮确认问题的答复，注入后从当前任务继续。
    """
    expect_label = ("动作型（必须真实调用写工具并取得成功结果）"
                    if task.get("expects") == task_board.EXPECTS_ACTION else "回答型")
    target_text = "、".join(task.get("targets") or []) or "（未声明）"
    evidence = task.get("tool_evidence") or []
    if evidence:
        ev_lines = []
        for e in evidence[-8:]:
            text = " ".join(str(e.get("text") or "").split())[:160]
            ev_lines.append(f"- {e.get('tool')}：{text}")
        ev_text = "\n".join(ev_lines)
    else:
        ev_text = "（暂无）"
    resume_block = ""
    if (resume_note or "").strip():
        last_q = board.get("last_question") or {}
        q_text = (last_q.get("question") or last_q.get("title") or "").strip()
        resume_block = (
            "\n【已确认的问题】\n" + (q_text or "（上一轮确认问题）") + "\n"
            f"【用户/AI 对确认问题的答复】\n{resume_note}\n"
            "注意：该确认问题已经得到答复，本轮不得再次调用 ask_user 询问同一问题；"
            "请据此直接继续当前任务。\n"
        )
    return f"""【原始请求】
{original}
{resume_block}
{task_board.board_compact_text(board)}

【当前任务】第 {task.get('ordinal', 0) + 1} 项（step_id: {task.get('step_id', '')}）：{task.get('title', '')}
【指令】{task.get('instruction', '')}
【任务类型】{expect_label}
【目标】{target_text}
【已有证据】
{ev_text}
【规则】
- 只处理当前任务，不要提前处理后续任务，也不要输出最终总结。
- 完成当前任务后调用 write_todos：一次提交完整任务列表（所有 step_id 都要出现），
  把当前项置为 completed 并给出非空 result；失败则置为 failed 并给出非空 error。
- 回答型任务的 result 必须是交付给用户的完整答案正文（保留换行、可直接展示），
  不能只写「已完成/已生成」等摘要，也不能复述任务要求；最终回答直接取自 result。
  先在正文写出完整答案，再把完整答案原文写入 result。
- 动作型任务必须在本轮真实调用写工具并取得成功结果，覆盖目标；文字摘要不能替代证据。
- 未来任务只能保持 pending；不要新增、删除、改标题或改顺序。
- 需要用户决定才能继续时，调用 ask_user 提出结构化问题，不要在正文里自行反问；
  调用后本 pass 结束，等待用户答复或 AI 审批后再继续当前任务。"""


async def _approval_chat(prompt: str):
    """AI 审批的一次结构化模型调用；失败由 approval.decide 回落规则兜底。"""
    resp = await llm.ainvoke([
        ("system", "你是任务审批助手，只输出一个 JSON 对象，不要解释或代码块。"),
        ("human", prompt),
    ])
    content = getattr(resp, "content", "") or ""
    if isinstance(content, list):
        content = "".join(
            b.get("text", "") if isinstance(b, dict) else str(b) for b in content)
    return {"text": str(content)}


def _resume_note_from_answer(resume_answer) -> str:
    """把 API 恢复时携带的答复格式化为 pass 提示块。"""
    if not isinstance(resume_answer, dict):
        return ""
    answer = str(resume_answer.get("answer") or "").strip()
    text = str(resume_answer.get("text") or "").strip()
    if answer and text and answer != text:
        return f"{answer}（补充：{text}）"
    return answer or text


async def _stream_task_run(query: str, plan: dict, mode: str, history: list, files: list,
                           external_docs: list, web_search: bool, assets_root: Path,
                           session_id: str, deep_think: str, should_stop,
                           work_guide: dict, memory_block: str = "",
                           intake_usage=None, board: dict = None,
                           resume_answer: dict = None, approval_mode: str = "manual",
                           approval_mode_provider=None):
    """任务模式监督循环：逐项执行、自动推进、等待确认与白板汇总。

    board 非空时表示恢复既有运行：复用同一白板与当前任务，不重跑已完成任务。
    """
    if board is None:
        run_id = task_board.new_run_id()
        board = task_board.create_board(
            run_id, session_id, query, (plan or {}).get("tasks") or [],
            attachments=(plan or {}).get("request_attachments"))
        board["approval_mode"] = (approval_mode
                                  if approval_mode in task_board.APPROVAL_MODES
                                  else task_board.APPROVAL_MANUAL)
    else:
        run_id = board.get("run_id") or task_board.new_run_id()
    controller = task_controller_mod.TaskController(
        board, session_id, write_domains=_WRITE_TOOL_DOMAINS,
        approval_mode=approval_mode, approval_mode_provider=approval_mode_provider,
        resume_note=_resume_note_from_answer(resume_answer))
    token_total = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    _merge_usage(token_total, intake_usage)
    usage_seen = isinstance(intake_usage, dict) and bool(intake_usage)

    try:
        yield {"type": "task_run_snapshot", "run_id": run_id,
               "snapshot": controller.snapshot()}

        level = normalize_level(deep_think)
        provider, model = _llm_identity()
        body = _initial_extra_body(level, model, provider)
        passes = 0
        stopped = False
        run_failed = False
        pending_note = controller.resume_note

        while True:
            if callable(should_stop) and should_stop():
                stopped = True
                break
            if passes >= task_controller_mod.PASS_SAFETY_LIMIT:
                controller.finalize(task_board.RUN_BLOCKED)
                break
            task = controller.start_pass()
            if task is None:
                break
            passes += 1
            yield {"type": "task_run_snapshot", "run_id": run_id,
                   "snapshot": controller.snapshot()}
            prompt = build_task_pass_prompt(query, controller.board, task,
                                            resume_note=pending_note)
            pending_note = ""

            # 单个 pass：沿用现有自适应思考参数重试
            param_tries = 0
            while True:
                try:
                    async for ev in _stream_once(
                            query, mode=mode, history=history, files=files,
                            external_docs=external_docs, web_search=web_search,
                            assets_root=assets_root, session_id=session_id,
                            deep_think=level, extra_body=body, should_stop=should_stop,
                            work_guide=work_guide, memory_block=memory_block,
                            task_controller=controller, task_pass_prompt=prompt):
                        if ev.get("type") == "done":
                            _merge_usage(token_total, ev.get("token_usage"))
                            usage_seen = True
                            continue
                        yield ev
                    break
                except _ParamRejection as rj:
                    param_tries += 1
                    body = rj.new_body
                    if param_tries > _MAX_ADAPTIVE_ATTEMPTS:
                        controller.note_pass("", "模型参数不被支持")
                        break

            if callable(should_stop) and should_stop():
                stopped = True
                break
            if controller._pass_error:
                controller.finalize(task_board.RUN_FAILED)
                run_failed = True
                break
            action = controller.finish_pass()
            yield {"type": "task_run_snapshot", "run_id": run_id,
                   "snapshot": controller.snapshot()}

            # 产生了待确认问题：AI 审批可代答，否则等待用户
            if controller.question_asked:
                question = controller.board.get("pending_input") or {}
                qmode = question.get("approval_mode") or controller.approval_mode
                if qmode == task_board.APPROVAL_AI:
                    decision = await task_approval_mod.decide(
                        question, task, query, chat=_approval_chat)
                    if not decision.get("needs_human"):
                        ok, _ = controller.resolve_ai(decision)
                        if ok:
                            yield {"type": "task_question_resolved", "run_id": run_id,
                                   "step_id": question.get("step_id", ""),
                                   "option_id": decision.get("option_id", ""),
                                   "answer": decision.get("answer", ""),
                                   "source": "ai",
                                   "reason": decision.get("reason", "")}
                            yield {"type": "task_run_snapshot", "run_id": run_id,
                                   "snapshot": controller.snapshot()}
                            pending_note = controller.resume_note
                            continue
                    # 关键问题：标记风险并转人工等待
                    question["risk"] = decision.get("risk", question.get("risk", "normal"))
                    question["risk_reason"] = (decision.get("reason")
                                               or question.get("risk_reason", ""))
                    controller.board["pending_input"] = question
                controller.enter_waiting()
                question = controller.board.get("pending_input") or question
                qev = task_question_mod.question_event(question)
                yield {"type": "task_run_snapshot", "run_id": run_id,
                       "snapshot": controller.snapshot()}
                yield {"type": "task_question", "run_id": run_id, "question": qev}
                yield {"type": "done", "metadata": _metadata_list(),
                       "file_ops": _file_ops_list(),
                       "token_usage": token_total if usage_seen else {},
                       "reasoning_content": "",
                       "task_run_id": run_id,
                       "task_run_status": task_board.RUN_WAITING_FOR_USER,
                       "task_question": qev}
                return

            if action == "error":
                controller.finalize(task_board.RUN_FAILED)
                run_failed = True
                break

        if stopped:
            controller.stop()
            return

        if not run_failed:
            controller.finalize()
        # 服务端按白板生成最终回答：先清空本轮过程文本，再下发逐项汇总
        yield {"type": "task_run_reset"}
        text = controller.final_answer()
        yield {"type": "thinking_token", "text": text}
        yield {"type": "finalize_answer", "text": text}
        yield {"type": "done", "metadata": _metadata_list(),
               "file_ops": _file_ops_list(),
               "token_usage": token_total if usage_seen else {},
               "reasoning_content": "",
               "task_run_id": run_id,
               "task_run_status": controller.status}
    finally:
        # 进程内兜底：若生成器异常退出/被关闭时运行仍为 running，
        # 落为 stopped 避免白板永远卡在执行中；waiting_for_user 与
        # 已终态运行 interrupt_orphan 不会改动。
        controller.interrupt_orphan()


async def decide_task_question(board: dict):
    """对当前待确认问题执行一次 AI 审批裁决（供「让 AI 代答」使用）。"""
    question = (board or {}).get("pending_input")
    if not isinstance(question, dict):
        return {"risk": "critical", "needs_human": True, "option_id": "",
                "answer": "", "reason": "当前没有待确认问题", "source": "ai"}
    task = task_board.current_task(board)
    return await task_approval_mod.decide(
        question, task, board.get("request") or "", chat=_approval_chat)


async def resume_task_run(board: dict, should_stop=None,
                          approval_mode_provider=None, resume_answer: dict = None):
    """从等待状态恢复一次任务运行（同一白板、同一当前任务）。"""
    async for ev in _stream_task_run(
            board.get("request") or "", None, "auto", [], [], [], False, None,
            board.get("session_id") or None, LEVEL_OFF, should_stop, None,
            board=board, resume_answer=resume_answer,
            approval_mode=board.get("approval_mode", "manual"),
            approval_mode_provider=approval_mode_provider):
        yield ev


async def stream_query(query: str, mode: str = "auto", history: list = None, files: list = None,
                       external_docs: list = None, web_search: bool = False,
                       assets_root: Path = None, session_id: str = None,
                       deep_think: str = LEVEL_OFF, should_stop=None,
                       work_guide: dict = None, memory_block: str = "",
                       task_plan: dict = None, intake_usage: dict = None, approval_mode: str = "manual",
                       approval_mode_provider=None):
    """流式执行问答（自适应包装）。

    按当前模型生成理想思考参数；若接口明确拒绝其中某个参数/取值，
    自动降级重试（能力探测结果会被缓存，后续请求不再重复失败）。
    """
    if task_plan:
        async for ev in _stream_task_run(
                query, task_plan, mode, history, files, external_docs, web_search,
                assets_root, session_id, deep_think, should_stop, work_guide,
                memory_block=memory_block, intake_usage=intake_usage,
                approval_mode=approval_mode,
                approval_mode_provider=approval_mode_provider):
            yield ev
        return
    level = normalize_level(deep_think)
    provider, model = _llm_identity()
    body = _initial_extra_body(level, model, provider)
    for _ in range(_MAX_ADAPTIVE_ATTEMPTS):
        try:
            async for ev in _stream_once(
                    query, mode=mode, history=history, files=files,
                    external_docs=external_docs, web_search=web_search,
                    assets_root=assets_root, session_id=session_id,
                    deep_think=level, extra_body=body, should_stop=should_stop,
                    work_guide=work_guide, memory_block=memory_block):
                yield ev
            return
        except _ParamRejection as rj:
            _safe_print(f"[react_agent] 深度思考参数 {body} 不被当前模型支持，"
                        f"已自适应降级为 {rj.new_body} 后重试")
            body = rj.new_body
    # 重试上限内仍未成功：以无思考参数做最后一次尝试（保证问答可继续）
    async for ev in _stream_once(
            query, mode=mode, history=history, files=files,
            external_docs=external_docs, web_search=web_search,
            assets_root=assets_root, session_id=session_id,
            deep_think=level, extra_body={}, should_stop=should_stop,
            work_guide=work_guide, memory_block=memory_block):
        yield ev
