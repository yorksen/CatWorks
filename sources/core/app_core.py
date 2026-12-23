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
"""app_core.py — 模型提供方配置与 LLM 调用

职责单一：集中管理模型提供方配置与运行时客户端：
  - 路径常量与 LLM/Embedding/Vision 配置读取
  - 模型列表的缓存与 DashScope 拉取
  - LLM 调用（call_llm）与回答生成（generate_answer）、多查询改写（generate_multi_queries）

相关职责已按单一职责拆分到独立模块：
  - FAISS 向量库读写与缓存            -> vector_store.py
  - 源文档加载与检索上下文拼装        -> context_builder.py
  - 提问历史记录读写                  -> chat_history.py

三条检索流程分别见 entity_retrieval.py / vector_retrieval.py / hybrid_retrieval.py。
"""

import json
import os
import re
import threading
import time

import dashscope

from sources.core import app_config
from sources.core import prompts
from sources.core.paths import BASE

WIKI_DIR = BASE / "Workspace" / "Wiki"
SOURCE_DIR = WIKI_DIR / "source"
DB_PATH = WIKI_DIR / "wiki_index.db"
VECTOR_DB_DIR = WIKI_DIR / "vector_db"


def get_dashscope_key(category=None):
    """按类别取 DashScope API Key（llm/embedding/vision/image/video 五类分开存储）。

    category 为 None 时返回任一非空密钥（用于模型列表刷新等与单一类别无关的场景）。
    """
    if category in ("llm", "embedding", "vision", "image", "video"):
        # 各类密钥各自独立：留空即未设置，不做跨类别回退
        return app_config.get(category + "_dashscope_api_key")
    for cat in ("llm", "embedding", "vision", "image", "video"):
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


def get_image_config() -> dict:
    """当前生效的图像生成连接配置。

    支持两种提供方：dashscope（云端）与 comfyui（局域网），由 image_provider 决定。
    - dashscope：model / edit_model 为空表示未启用；api_key 只取图像分组自己的 Key，
      为空即未设置（不复用大模型 Key）；
    - comfyui：使用 comfy_base_url 与两个工作流模板文件名，不依赖模型名与 Key。
    每次调用直接读取最新配置快照，不做进程级缓存，便于配置热生效。
    """
    cfg = app_config.load_config()
    provider = cfg.get("image_provider", "dashscope")
    if provider == "comfyui":
        gen_timeout = cfg.get("image_comfy_gen_timeout", 300)
        edit_timeout = cfg.get("image_comfy_edit_timeout", 300)
    else:
        gen_timeout = cfg.get("image_gen_timeout", 300)
        edit_timeout = cfg.get("image_edit_timeout", 300)
    return {
        "provider": provider,
        "model": cfg.get("image_model", ""),
        "edit_model": cfg.get("image_edit_model", ""),
        "api_key": cfg.get("image_dashscope_api_key", ""),
        "gen_timeout": gen_timeout,
        "edit_timeout": edit_timeout,
        "comfy_base_url": cfg.get("image_comfy_base_url", ""),
        "comfy_template_t2i": cfg.get("image_comfy_template_t2i", ""),
        "comfy_template_i2i": cfg.get("image_comfy_template_i2i", ""),
        "comfy_enable_pe": bool(cfg.get("image_comfy_enable_pe", False)),
        # 图片调色默认风格：grade_image 始终使用该值（工具不接受风格参数）
        "color_style": cfg.get("image_color_style", "natural"),
    }


def get_video_config() -> dict:
    """当前生效的视频生成连接配置：provider / model / api_key / timeout。

    支持两种提供方：dashscope（云端）与 comfyui（局域网），由 video_provider 决定。
    - dashscope：model 为空表示未启用；api_key 只取视频分组自己的 Key，为空即未设置
      （不复用大模型或图像 Key）；timeout 为「视频生成最大等待时间」（秒），只约束
      提交到任务成功，不含下载耗时。
    - comfyui：使用 video_comfy_base_url 与三套视频模板，不依赖模型名与 Key；
      超时取 ComfyUI 自己的档位。
    每次调用直接读取最新配置快照，不做进程级缓存，便于配置热生效。
    """
    cfg = app_config.load_config()
    provider = cfg.get("video_provider", "dashscope")
    if provider == "comfyui":
        timeout = cfg.get("video_comfy_gen_timeout", 1800)
        submit_timeout = cfg.get("video_comfy_submit_timeout", 60)
    else:
        timeout = cfg.get("video_gen_timeout", 1800)
        submit_timeout = cfg.get("video_submit_timeout", 600)
    return {
        "provider": provider,
        "model": cfg.get("video_model", ""),
        "api_key": cfg.get("video_dashscope_api_key", ""),
        "timeout": timeout,
        "submit_timeout": submit_timeout,
        "comfy_base_url": cfg.get("video_comfy_base_url", ""),
        "comfy_template_t2v": cfg.get("video_comfy_template_t2v", ""),
        "comfy_template_fl2v": cfg.get("video_comfy_template_fl2v", ""),
        "comfy_template_ref2v": cfg.get("video_comfy_template_ref2v", ""),
        # 视频超分：独立模板与超时，复用同一个 ComfyUI 地址
        "comfy_template_upscale": cfg.get("video_comfy_template_upscale", ""),
        "upscale_gen_timeout": cfg.get("video_upscale_gen_timeout", 3600),
        "upscale_submit_timeout": cfg.get("video_upscale_submit_timeout", 60),
        # 超分时间分块帧数（4n+1）：按目标档位分别取值，模板显式指定时以模板为准
        "upscale_chunk_720p": cfg.get("video_upscale_chunk_720p", 109),
        "upscale_chunk_1080p": cfg.get("video_upscale_chunk_1080p", 73),
        # 视频调色默认风格：grade_video 始终使用该值（工具不接受风格参数）
        "color_style": cfg.get("video_color_style", "natural"),
        # 0 表示跟随当前模型画像的音频上限；5/10/15 为手动指定
        "audio_split_seconds": cfg.get("audio_split_seconds", 0),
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

# 判定为视频生成模型的关键字（文生视频 / 图生视频 / 首尾帧）
# 必须在图像分类之前判定：wan2.7-i2v 等名称同时含 "wan2" 与 "video"/"i2v"
_VIDEO_MODEL_SUBSTR = ("video", "t2v", "i2v", "kf2v", "s2v")

# 判定为图像生成模型的关键字（文生图 / 图生图 / 图像编辑）
_IMAGE_MODEL_SUBSTR = (
    "image", "wanx", "wan2", "wan-", "t2i", "i2i", "text2image",
    "image2image", "flux", "stable-diffusion", "sdxl",
)


def _categorize_model(mid):
    """按名称把单个模型归类为 'llm'/'embedding'/'video'/'vision'/'image'，非对话类返回 None。

    判定顺序：embedding → video → image → vision → 排除项（None）→ llm。
    video 必须在 image 之前，避免 `wan2.7-i2v`/`wan2.6-t2v` 因含 `wan2` 被误归图像；
    image 在 vision 之前，避免 `qwen-image` 因含 `image` 被排除项吞掉。
    """
    low = (mid or "").lower()
    if "embedding" in low:
        return "embedding"
    if any(s in low for s in _VIDEO_MODEL_SUBSTR):
        return "video"
    if any(s in low for s in _IMAGE_MODEL_SUBSTR):
        return "image"
    if "vl" in low or "vision" in low or "ocr" in low:
        return "vision"
    if any(s in low for s in _LLM_EXCLUDE_SUBSTR):
        return None
    return "llm"


def load_model_lists():
    """读取已缓存的模型列表（五类），缺失/旧格式时按空列表补齐，不报错。

    旧版 model_lists.json 只有 llm/embedding/vision 三类，image 缺失时补空列表；
    调用方（设置页接口）会再以内置候选兜底，保证下拉非空。
    """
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
    """保存模型列表缓存（先写临时文件再原子替换，避免并发读到半截 JSON）。"""
    try:
        MODEL_LISTS_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = MODEL_LISTS_FILE.with_name(MODEL_LISTS_FILE.name + ".tmp")
        tmp.write_text(
            json.dumps(lists, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, MODEL_LISTS_FILE)
    except Exception as e:
        print(f"[模型列表] 保存失败：{type(e).__name__}: {e}")


def fetch_dashscope_models(api_key):
    """拉取 DashScope 兼容模式的模型列表并按用途分类。

    返回 {"llm": [...], "embedding": [...], "video": [...], "vision": [...], "image": [...]}；
    请求失败返回 None。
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
    lists = {c: [] for c in _MODEL_CATEGORIES}
    for mid in ids:
        cat = _categorize_model(mid)
        if cat:
            lists[cat].append(mid)
    for v in lists.values():
        v.sort()
    return lists


_MODEL_CATEGORIES = ("llm", "embedding", "video", "vision", "image")
_MODEL_CAT_LABELS = {
    "llm": "LLM", "embedding": "Embedding", "video": "视频生成",
    "vision": "视觉", "image": "图像生成",
}


def _image_choices_or_builtin():
    """图像生成模型候选：优先取缓存，为空时回退内置候选（保证设置页下拉非空）。"""
    cached = load_model_lists().get("image") or []
    return list(cached) if cached else list(app_config.IMAGE_MODEL_CHOICES)


def _video_choices_or_builtin():
    """视频生成模型候选：优先取缓存，为空时回退内置候选（保证设置页下拉非空）。"""
    cached = load_model_lists().get("video") or []
    return list(cached) if cached else list(app_config.VIDEO_MODEL_CHOICES)


# 模型列表读取-合并-写盘的并发保护：两会话同时刷新时避免后写覆盖先写
_MODEL_LISTS_LOCK = threading.Lock()


def refresh_model_lists(category=None):
    """刷新并保存模型列表，返回 (是否成功, 提示消息, 最新列表, 是否发生变化)。

    - category 为 None 时四类一起刷新；指定 "llm"/"embedding"/"vision"/"image" 时
      只更新该类（DashScope 接口一次返回全部模型，分类在本地完成）；
    - 未设置 DashScope API Key：清空对应范围的列表（下拉仅剩"自定义"），
      视为失败但列表发生了变化；图像分类例外——恢复为内置候选，保证下拉非空；
    - 请求失败：保留原缓存不动；
    - 成功但图像分类为空：图像列表使用内置候选；
    - 成功：覆盖保存并返回新列表。
    """
    if category not in _MODEL_CATEGORIES:
        category = None
    key = get_dashscope_key(category)
    if not key:
        with _MODEL_LISTS_LOCK:
            saved = load_model_lists()
            if category == "image":
                saved["image"] = list(app_config.IMAGE_MODEL_CHOICES)
            elif category == "video":
                saved["video"] = list(app_config.VIDEO_MODEL_CHOICES)
            elif category:
                saved[category] = []
            else:
                saved = {c: [] for c in _MODEL_CATEGORIES}
                # 四类一起刷新时图像/视频分类同样回退内置候选
                saved["image"] = list(app_config.IMAGE_MODEL_CHOICES)
                saved["video"] = list(app_config.VIDEO_MODEL_CHOICES)
            save_model_lists(saved)
        if category == "image":
            return False, "未设置 DashScope API Key，图像生成模型列表已恢复内置候选", saved, True
        if category == "video":
            return False, "未设置 DashScope API Key，视频生成模型列表已恢复内置候选", saved, True
        scope = _MODEL_CAT_LABELS.get(category)
        msg = (f"未设置 DashScope API Key，已清空{scope}模型列表"
               if scope else "未设置 DashScope API Key，已清空模型列表")
        return False, msg, saved, True
    lists = fetch_dashscope_models(key)
    if lists is None:
        return False, "获取模型列表失败（网络异常或服务不可用），已保留原列表", load_model_lists(), False
    with _MODEL_LISTS_LOCK:
        if category:
            saved = load_model_lists()
            if category == "image":
                # DashScope 兼容接口通常不返回绘图模型，拉取结果为空时用内置候选
                saved["image"] = lists["image"] or list(app_config.IMAGE_MODEL_CHOICES)
            elif category == "video":
                # 视频类同理：接口不返回时用内置候选
                saved["video"] = lists["video"] or list(app_config.VIDEO_MODEL_CHOICES)
            else:
                saved[category] = lists[category]
            save_model_lists(saved)
        else:
            if not lists["image"]:
                lists["image"] = list(app_config.IMAGE_MODEL_CHOICES)
            if not lists["video"]:
                lists["video"] = list(app_config.VIDEO_MODEL_CHOICES)
            save_model_lists(lists)
            saved = lists
    if category:
        n = len(saved[category])
        return True, f"已从 DashScope 获取 {n} 个{_MODEL_CAT_LABELS[category]}模型", saved, True
    total = sum(len(v) for v in saved.values())
    return True, f"已从 DashScope 获取 {total} 个可用模型", saved, True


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


def apply_api_key():
    """配置变更后把最新的 API Key / 模型名同步到运行时，并清空向量库缓存。"""
    global MODEL, EMBEDDING_MODEL
    dashscope.api_key = get_dashscope_key()
    MODEL = app_config.get("llm_model")
    EMBEDDING_MODEL = app_config.get("embedding_model")
    # 函数内导入避免模块级循环依赖（vector_store 读取本模块的配置函数）
    from sources.core import vector_store

    vector_store.reset_cache()

# ===== 召回参数（实体检索）=====
TOP_K_PER_ENTITY = 5        # 每个实体最多召回的文档数
MAX_FINAL_DOCS = 8          # 最终交给大模型的文档数上限

# ===== 向量检索参数 =====
EMBEDDING_MODEL = app_config.get("embedding_model")
NUM_VARIANT_QUERIES = 3     # LLM 改写的变体问题数量（原始问题另算）
VECTOR_K = 3                # 每个问题在向量库中取回的切片数


# ---------- LLM 调用 ----------

# 辅助链路（术语提取、翻译、标题生成、问题改写）的请求上限下限。推理型模型会先消耗
# 隐藏推理 token，预算给小了会返回空正文；放大倍率用于在正文为空时逐步提高上限。
MIN_LLM_TOKENS = 4096
LLM_TOKEN_ESCALATE = 4
MAX_LLM_ATTEMPTS = 3


def call_llm(messages, max_tokens=2048, attempts=None, timeout=180):
    """调用 LLM，返回文本或 None。

    统一走 OpenAI 兼容协议（DashScope 兼容端点 / 本地部署），与问答链路的 ChatOpenAI
    使用同一模型、同一端点，调用方无需感知提供方差异。

    历史实现里 DashScope 分支走原生 SDK 的 Generation.call：原生接口只认其自有模型名，
    对仅在兼容端点开放的模型（如 deepseek 系列）会返回 400「url error」，于是术语提取、
    翻译、问题改写等辅助链路全部静默失败——表现为「构建成功，但一个实体/概念都没提取
    出来」。改用兼容端点后与聊天模型一致，不会再出现这种能力割裂。

    max_tokens 是调用方期望的「正文」预算。推理型模型（deepseek 等）在给出正文前会先
    消耗大量隐藏推理 token，若请求上限给小了，会返回 finish_reason=length 且正文为空，
    辅助链路同样静默失败。故实际请求上限不低于 MIN_LLM_TOKENS，并在正文为空时按
    LLM_TOKEN_ESCALATE 倍率放大重试（最多 MAX_LLM_ATTEMPTS 次）。

    attempts / timeout 供历史压缩等「失败即降级」的场景使用：attempts=1 表示不放大重试，
    timeout 为单次 HTTP 调用的硬超时（秒）。默认值保持原有调用方行为不变。
    """
    lc = get_llm_config()
    api_key = lc["api_key"] or "EMPTY"  # 本地服务通常不校验 key，OpenAI 客户端要求非空
    budget = max(max_tokens, MIN_LLM_TOKENS)
    try:
        max_attempts = MAX_LLM_ATTEMPTS if attempts is None else max(1, int(attempts))
    except (TypeError, ValueError):
        max_attempts = MAX_LLM_ATTEMPTS
    for attempt in range(1, max_attempts + 1):
        try:
            from openai import OpenAI

            client = OpenAI(base_url=lc["base_url"], api_key=api_key, timeout=timeout)
            resp = client.chat.completions.create(
                model=lc["model"], messages=messages, max_tokens=budget,
                temperature=float(app_config.get("llm_temperature") or 0.1),
            )
            text = resp.choices[0].message.content
            if text:
                return text
            # 正文为空：多为推理预算被耗尽，放大上限后再试
            print(f"  LLM 正文为空（上限 {budget}），放大重试…")
        except Exception as e:
            print(f"  LLM 调用异常: {e}")
        if attempt < max_attempts:
            budget *= LLM_TOKEN_ESCALATE
            time.sleep(1)
    return None


def generate_answer(query: str, context: str) -> str:
    """基于上下文生成回答"""
    prompt = prompts.qa_prompt(context, query)
    messages = [
        {"role": "system", "content": prompts.QA_SYSTEM},
        {"role": "user", "content": prompt},
    ]
    answer = call_llm(messages, max_tokens=2048)
    return answer or "（大模型调用失败，无法生成回答）"


# ---------- LLM 多查询改写（向量检索 / 混合检索共用）----------

def generate_multi_queries(query: str, num: int = NUM_VARIANT_QUERIES) -> list:
    """用 LLM 将用户问题改写为多个不同视角的类似问题（Multi-Query）。
    返回 [原始问题, 变体1, 变体2, ...]。
    """
    prompt = prompts.multi_query_prompt(query, num)
    messages = [
        {"role": "system", "content": prompts.MULTI_QUERY_SYSTEM},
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

