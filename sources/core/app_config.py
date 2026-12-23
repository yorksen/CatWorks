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
"""app_config.py — 应用统一配置（单一配置源）

配置文件：Workspace/config.json
优先级：配置文件 > 环境变量 > 代码默认值

首次加载时若配置文件不存在，会用环境变量（DASHSCOPE_API_KEY / TAVILY_API_KEY）
和内置默认值播种一份配置文件，保证从旧版本平滑迁移。

当前管理的配置项：
  - llm/embedding/vision/image/video_dashscope_api_key  DashScope（灵积）API Key，五类分开存储，允许不同值
  - tavily_api_key       Tavily 联网搜索 API Key
  - chunk_size           向量化切片大小（字符数）
  - chunk_overlap_ratio  切片 overlap 占切片大小的比例（0.1 / 0.2 / 0.3）
  - llm_model / embedding_model  当前提供方生效的大模型 / 向量化模型名
  - llm_model_dashscope / llm_model_local  大模型按提供方分别保存的模型名
  - embedding_model_dashscope / embedding_model_local  向量化模型按提供方分别保存
  - vision_model_dashscope / vision_model_local  视觉模型按提供方分别保存
  - rebuild_max_workers  重建文档时的并行文件数（1~100，默认 8）
  - agent_max_turns      允许的最大对话轮数（一问一答算一轮，25~100 步进 5，默认 50）
  - llm_provider / embedding_provider  提供方：dashscope | local（各自独立）
  - image_provider / image_model / image_edit_model  图像生成提供方与模型（dashscope | comfyui）
  - video_provider / video_model / video_gen_timeout  视频生成提供方（dashscope | comfyui）、模型与最大等待时间
  - video_submit_timeout  视频生成任务提交阶段超时（秒），默认 600
  - video_comfy_*  视频 ComfyUI 地址、三套视频模板 ID 与超时（独立于生图 ComfyUI）
  - audio_split_seconds  参考音频切分长度：0=跟随模型画像，5/10/15=手动指定
  - tts_*                语音阅读：引擎、音色、语速、音量与 qwen 专用 DashScope Key
  - oss_*                阿里云 OSS 媒体托管四项配置（可选，本地媒体转公网 URL 用）
  - *_local_base_url / *_local_api_key 本地部署模型的 OpenAI 兼容接口地址与密钥
  - expose_network      是否暴露到局域网（true 监听 0.0.0.0，false 仅监听 127.0.0.1）
"""

import json
import os
import re
import sys
import threading
from pathlib import Path

from sources.core.paths import BASE
from sources.mediaops.color import STYLE_IDS
CONFIG_FILE = BASE / "Workspace" / "config.json"

# 内置默认值
DEFAULTS = {
    # DashScope API Key：LLM / Embedding / Vision / Image / Video 五类分开存储，允许设置不同值
    "llm_dashscope_api_key": "",
    "embedding_dashscope_api_key": "",
    "vision_dashscope_api_key": "",
    "image_dashscope_api_key": "",
    "video_dashscope_api_key": "",
    # 语音阅读（TTS）专用 DashScope Key：仅 qwen3-tts-flash 引擎使用，不复用大模型 Key
    "tts_dashscope_api_key": "",
    # 语音阅读：引擎 edge|qwen|system；音色按引擎清单校验；语速 -50~100；音量 0~100
    "tts_engine": "edge",
    "tts_voice": "zh-CN-XiaoxiaoNeural",
    "tts_rate": 0,
    "tts_volume": 100,
    "tavily_api_key": "",
    "chunk_size": 500,
    "chunk_overlap_ratio": 0.1,
    "llm_model": "deepseek-v4.1-flash",
    "embedding_model": "text-embedding-v1",
    # 模型名按提供方分别保存：切换提供方时各自的模型名互不覆盖。
    # <kind>_model 仍是「当前提供方生效的模型名」，运行时只读它。
    "llm_model_dashscope": "deepseek-v4.1-flash",
    "llm_model_local": "",
    "embedding_model_dashscope": "text-embedding-v1",
    "embedding_model_local": "",
    "vision_model_dashscope": "qwen3-vl-plus",
    "vision_model_local": "",
    "rebuild_max_workers": 8,
    # 最大对话轮数：一问一答算一轮，工具调用不计入。超过该轮数会触发历史对话压缩，
    # 轮数越多压缩前的上下文越长，回答质量与速度会逐步下降
    "agent_max_turns": 50,
    # 历史对话压缩最长等待时间（分钟）：超过轮数上限后自动压缩较早历史，
    # 该值限定单次压缩（含全部分块）的总等待时长；超时按压缩失败降级，本轮沿用原上下文
    "agent_compaction_timeout_min": 5,
    # 单轮 LLM 输出上限（max_tokens）：控制模型单次回复最多生成的 token 数，
    # 越大单次能写入/读出的内容越多，但更慢、更耗 token，且需模型本身支持该上限
    "llm_max_tokens": 8192,
    # 模型提供方：dashscope（云端）| local（本地部署，OpenAI 兼容接口）
    # LLM 与 Embedding 各自独立，可自由组合（如本地 LLM + 云端 Embedding）
    "llm_provider": "dashscope",
    "llm_local_base_url": "",
    "llm_local_api_key": "",
    "embedding_provider": "dashscope",
    "embedding_local_base_url": "",
    "embedding_local_api_key": "",
    # 视觉模型：Word/Markdown 导入时识别图片（生成描述或转 Mermaid 图表）
    "vision_provider": "dashscope",
    "vision_model": "qwen3-vl-plus",
    "vision_local_base_url": "",
    "vision_local_api_key": "",
    # 图像生成（文生图 / 图生图）：DashScope 云端 或 局域网 ComfyUI，可切换
    # image_model 为空表示未启用文生图；image_edit_model 默认与文生图同款，
    # 用户可改为其他模型或清空（清空表示未设置图生图模型，不回退文生图模型）
    "image_provider": "dashscope",
    "image_model": "qwen-image-3.0-pro",
    "image_edit_model": "qwen-image-3.0-pro",
    # ComfyUI（局域网）：地址 + 文生图/图生图选用的模板 ID（模板存 comfy_templates/）
    "image_comfy_base_url": "http://127.0.0.1:8188",
    "image_comfy_template_t2i": "minimax_h3_image_t2i",
    "image_comfy_template_i2i": "minimax_h3_image_edit",
    # 是否启用模板内的 Prompt Expander；默认关闭，保证提示词原样进入图像模型
    "image_comfy_enable_pe": False,
    # 文生图 / 图生图单次最大等待时间（秒），默认 300 秒（5 分钟）
    # 前一组归 DashScope，后一组归 ComfyUI，两组独立保存、互不影响
    "image_gen_timeout": 300,
    "image_edit_timeout": 300,
    "image_comfy_gen_timeout": 300,
    "image_comfy_edit_timeout": 300,
    # 视频生成：DashScope 云端 或 局域网 ComfyUI，可切换
    # DashScope：video_model 为空表示未启用；video_gen_timeout 只约束「提交 → 任务成功」的轮询
    # video_submit_timeout 约束「提交生成任务」这一步的 HTTP 超时（秒），默认 600 秒
    # ComfyUI：使用独立的地址与三套模板，超时归 ComfyUI 自己的档位，互不影响
    "video_provider": "dashscope",
    "video_model": "wan3.0-video",
    "video_gen_timeout": 1800,
    "video_submit_timeout": 600,
    "video_comfy_base_url": "http://127.0.0.1:8188",
    "video_comfy_template_t2v": "minimax_h3_video_t2v",
    "video_comfy_template_fl2v": "minimax_h3_video_fl2v",
    "video_comfy_template_ref2v": "minimax_h3_video_ref2v",
    "video_comfy_gen_timeout": 1800,
    "video_comfy_submit_timeout": 60,
    # 视频超分：独立模板与超时，默认目标 720P（由模板 upscale.default 决定）
    "video_comfy_template_upscale": "seedvr2_video_upscale",
    "video_upscale_gen_timeout": 3600,
    "video_upscale_submit_timeout": 60,
    # 超分时间分块帧数：必须是 4n+1（SeedVR2 的 VAE 时间压缩为 4 倍）；
    # 默认值来自 16G 显卡实测定档，块长越大显存占用越高、块边界越少
    "video_upscale_chunk_720p": 109,
    "video_upscale_chunk_1080p": 73,
    # 图片 / 视频调色默认风格：grade_image / grade_video 始终使用该值，
    # 工具调用时不可临时指定；取值来自 sources/mediaops/color.py 的预设 ID，非法值回退 natural
    "image_color_style": "natural",
    "video_color_style": "natural",
    # 参考音频切分长度（秒）：0 = 跟随当前视频模型画像的音频上限；
    # 5/10/15 = 用户手动指定（超过画像上限时工具直接报错，不静默提交）
    "audio_split_seconds": 0,
    # 阿里云 OSS 媒体托管（可选）：本地音频切片转公网 URL 用；
    # 是否启用只看 AK/SK 是否配置，Bucket/Endpoint 有默认值兜底，未配置不影响其他功能
    "oss_access_key_id": "",
    "oss_access_key_secret": "",
    "oss_bucket": "cat-workshop-media",
    "oss_endpoint": "oss-cn-beijing.aliyuncs.com",
    # 自定义系统提示词：空字符串表示使用内置默认提示词
    "system_prompt": "",
    # 工作指南：开启后每次请求读取会话资产目录根目录下的 AGENTS.md 并注入当前消息
    "agents_md_enabled": False,
    # 长期记忆：总开关与自动累积开关均默认关闭
    "memory_enabled": False,
    "memory_auto_enabled": False,
    # 记忆生成时间：空闲去抖秒数（上次回答结束后等多久才开始累积）与
    # 同一会话两次自动累积的最小启动间隔秒数（避免频繁调用模型）
    "memory_idle_delay": 30,
    "memory_min_interval": 120,
    # 是否暴露到网络：false=仅监听 127.0.0.1（本机访问）；true=监听 0.0.0.0（局域网可访问）
    "expose_network": False,
    # 检索相似度阈值（0~1）：向量检索 / BM25向量检索中，最终相似度低于该值的文档不会被选用；
    # 若全部候选文档均低于阈值，则不选用任何文档。两种检索方式共用同一个阈值（最终相似度均归一化到 0~1）。
    "retrieval_threshold": 0.3,
    # BM25向量检索的融合权重（0~1）：融合分 = (1-w)*向量余弦 + w*BM25 归一化分。
    # 值越大越偏 BM25 词面匹配，越小越偏向量语义检索。
    "hybrid_bm25_weight": 0.5,
    # 大模型（主 LLM + 辅助 LLM 共用）采样温度：0.0 ~ 1.5，默认 0.1
    # 越低越稳定精确（适合工具调用、检索问答），越高越发散（适合创意）；
    # 超过 1.5 为高风险区（很多模型会胡言乱语），故上限限到 1.5。
    "llm_temperature": 0.1,
    # 视觉模型（仅 OpenAI 兼容端点生效，DashScope 原生 SDK 无此参数）采样温度：0.0 ~ 1.5
    # 图片描述/Mermaid 识别类任务追求准确，默认 0.2
    "vision_temperature": 0.2,
}

# 模型提供方取值
PROVIDER_CHOICES = ("dashscope", "local")

# 图像生成提供方取值：DashScope 云端 | 局域网 ComfyUI
IMAGE_PROVIDER_CHOICES = ("dashscope", "comfyui")

# 视频生成提供方取值：DashScope 云端 | 局域网 ComfyUI
VIDEO_PROVIDER_CHOICES = ("dashscope", "comfyui")

# ComfyUI 模板 ID 允许的字符（同时作为文件名，杜绝路径穿越）
_TEMPLATE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

# 允许的切片大小 / overlap 比例（与设置页下拉项保持一致）
CHUNK_SIZE_CHOICES = (250, 500, 1000, 2000)
CHUNK_OVERLAP_RATIO_CHOICES = (0.1, 0.2, 0.3)

# 记忆生成时间下拉候选：空闲去抖秒数 / 最小启动间隔秒数（与设置页下拉项一致）
MEMORY_IDLE_DELAY_CHOICES = (20, 30, 40, 50, 60)
MEMORY_MIN_INTERVAL_CHOICES = (60, 120, 180, 240, 300)

# 重建文档并发数：下拉候选（允许自定义 1~100 的整数）
REBUILD_WORKER_CHOICES = (1, 2, 4, 8, 16, 32)
REBUILD_WORKERS_MIN, REBUILD_WORKERS_MAX = 1, 100

# 文生图 / 图生图最大等待时间（秒）：固定档位 5/10/15/20/25/30 分钟，与设置页下拉一致
IMAGE_TIMEOUT_CHOICES = (300, 600, 900, 1200, 1500, 1800)

# 视频生成最大等待时间（秒）：固定档位 5/10/15/20/30/45/60/75/90/105/120 分钟，与设置页下拉一致
VIDEO_TIMEOUT_CHOICES = (300, 600, 900, 1200, 1800, 2700, 3600, 4500, 5400, 6300, 7200)

# 视频生成任务提交超时（秒）：固定档位 5/10/15/20/30 分钟，与设置页下拉一致
VIDEO_SUBMIT_TIMEOUT_CHOICES = (300, 600, 900, 1200, 1800)

# ComfyUI 视频任务提交超时（秒）：上传素材 + 提交工作流，档位更短
VIDEO_COMFY_SUBMIT_TIMEOUT_CHOICES = (30, 60, 120, 300)

# 参考音频切分长度（秒）：0 表示跟随当前视频模型画像的音频上限，其余为手动档位
AUDIO_SPLIT_SECONDS_CHOICES = (0, 5, 10, 15)

# 超分时间分块帧数：必须是 4n+1（21、25、…、109，共 23 项），与设置页下拉一致
UPSCALE_CHUNK_CHOICES = tuple(range(21, 110, 4))

# 最大对话轮数：固定档位 25、30、…、100（步进 5），与设置页下拉一致
AGENT_MAX_TURNS_CHOICES = tuple(range(25, 101, 5))

# 历史对话压缩最长等待时间（分钟）：固定档位 5/10/15/20/25/30，与设置页下拉一致
AGENT_COMPACTION_TIMEOUT_CHOICES = (5, 10, 15, 20, 25, 30)

# 单轮 LLM 输出上限：固定档位 4k/8k/16k/32k/64k/128k，与设置页下拉一致
LLM_MAX_TOKENS_CHOICES = (4096, 8192, 16384, 32768, 65536, 131072)

# 设置页下拉推荐的模型（仅作候选提示，允许用户输入任意自定义模型名）
LLM_MODEL_CHOICES = (
    "deepseek-v4.1-flash",
    "qwen-max",
    "qwen3.8-max",
    "qwen3.7-plus",
    "qwen3.8-flash",
    "deepseek-v4-pro-0813",
)
EMBEDDING_MODEL_CHOICES = (
    "text-embedding-v1",
    "text-embedding-v4",
    "qwen3.7-text-embedding",
)
# 设置页下拉推荐的视觉模型（仅作候选提示，允许自定义模型名）
# 注意：DashScope 各账号可用视觉模型不同（可用 GET /compatible-mode/v1/models 查询），
# 此处列出主流账号可用的模型，不在此列的模型可通过"自定义…"输入
VISION_MODEL_CHOICES = (
    "qwen3-vl-plus",
    "qwen-vl-ocr",
)
# 设置页下拉推荐的图像生成模型（仅作候选提示，允许自定义模型名）
# 注意：DashScope 的 /compatible-mode/v1/models 通常不返回绘图类模型，
# 因此无 key 或拉取结果为空时以此列表作为兜底候选，保证下拉非空。
# 全部为百炼「图片生成与编辑」模型；qwen-image-3.0-pro 为默认值。
IMAGE_MODEL_CHOICES = (
    "qwen-image-3.0-pro",
    "qwen-image-3.0",
    "wan2.7-image-pro",
    "wan2.7-image",
    "wan2.6-t2i",
    "z-image-turbo",
)

# 设置页下拉推荐的视频生成模型（仅作候选提示，允许自定义模型名）
# DashScope 兼容接口通常不返回视频类模型，因此无 key 或拉取结果为空时以此列表兜底。
VIDEO_MODEL_CHOICES = (
    "wan3.0-video",
    "wan2.7-t2v",
    "wan2.7-i2v",
    "wan2.6-t2v",
    "wan2.6-i2v",
    "wan2.5-t2v",
    "wan2.5-i2v",
    "wan2.2-t2v",
    "wan2.2-i2v",
    "wan2.2-kf2v-flash",
    "wan2.1-t2v",
    "wan2.1-i2v",
    "happyhorse-1.0-t2v",
)

# 使用可重入锁：save_config 持锁后会调用 load_config（同样请求该锁）
_lock = threading.RLock()
_config = None


# 模型类别 → 提供方开关字段
_MODEL_KINDS = (("llm", "llm_provider"), ("embedding", "embedding_provider"),
                ("vision", "vision_provider"))


def _migrate_legacy_models(data: dict) -> None:
    """旧配置只有单一 <kind>_model：就地按当时的提供方迁移到对应槽位。

    不迁移的话，与默认值合并后 DashScope 槽位会占住默认模型，切换提供方时会
    沿用另一方的模型名（设置页表现为下拉变成「自定义」且名称被覆盖）。
    """
    if any(f"{kind}_model_{p}" in data
           for kind, _ in _MODEL_KINDS for p in ("dashscope", "local")):
        return
    for kind, provider_key in _MODEL_KINDS:
        model = str(data.get(f"{kind}_model", "") or "").strip()
        if not model:
            continue
        provider = data.get(provider_key)
        provider = provider if provider in PROVIDER_CHOICES else DEFAULTS[provider_key]
        data[f"{kind}_model_{provider}"] = model


def _seed_values() -> dict:
    """配置文件不存在时的初始值：默认值 + 环境变量回填。"""
    return {
        **DEFAULTS,
        # 环境变量回填：单一 DASHSCOPE_API_KEY 同时初始化五类密钥
        "llm_dashscope_api_key": os.getenv("DASHSCOPE_API_KEY", "").strip(),
        "embedding_dashscope_api_key": os.getenv("DASHSCOPE_API_KEY", "").strip(),
        "vision_dashscope_api_key": os.getenv("DASHSCOPE_API_KEY", "").strip(),
        "image_dashscope_api_key": os.getenv("DASHSCOPE_API_KEY", "").strip(),
        "video_dashscope_api_key": os.getenv("DASHSCOPE_API_KEY", "").strip(),
        "tts_dashscope_api_key": os.getenv("DASHSCOPE_API_KEY", "").strip(),
        "tavily_api_key": os.getenv("TAVILY_API_KEY", "").strip(),
    }


def _apply_provider_models(values: dict, out: dict, provider_key: str, kind: str,
                           default_dashscope: str) -> None:
    """模型名按提供方分别保存，生效字段 <kind>_model 取当前提供方的槽位。

    旧配置的迁移在 load_config 中完成（只有生效模型时按当时的提供方归位）。
    """
    eff_key = f"{kind}_model"
    dash_key = f"{kind}_model_dashscope"
    local_key = f"{kind}_model_local"
    out[dash_key] = str(values.get(dash_key, "") or "").strip() or default_dashscope
    out[local_key] = str(values.get(local_key, "") or "").strip()
    is_local = out[provider_key] == "local"
    out[eff_key] = (out[local_key] if is_local else out[dash_key]) or out[dash_key]


def _coerce(values: dict) -> dict:
    """类型校正与白名单约束，保证写入/读取的配置合法。"""
    out = dict(DEFAULTS)
    # DashScope API Key：五类分开存储；旧版单一 dashscope_api_key 作为未设置项的一次性迁移回填
    old_key = str(values.get("dashscope_api_key", "") or "").strip()
    for k in ("llm_dashscope_api_key", "embedding_dashscope_api_key",
              "vision_dashscope_api_key", "image_dashscope_api_key",
              "video_dashscope_api_key", "tts_dashscope_api_key"):
        out[k] = str(values.get(k, "") or "").strip() or old_key
    out["tavily_api_key"] = str(values.get("tavily_api_key", "") or "").strip()
    try:
        cs = int(values.get("chunk_size", DEFAULTS["chunk_size"]))
        out["chunk_size"] = cs if cs in CHUNK_SIZE_CHOICES else DEFAULTS["chunk_size"]
    except (TypeError, ValueError):
        out["chunk_size"] = DEFAULTS["chunk_size"]
    try:
        ratio = float(values.get("chunk_overlap_ratio", DEFAULTS["chunk_overlap_ratio"]))
        # 容忍前端传 10 / 0.1 两种形式
        if ratio > 1:
            ratio = ratio / 100.0
        out["chunk_overlap_ratio"] = (
            ratio if ratio in CHUNK_OVERLAP_RATIO_CHOICES else DEFAULTS["chunk_overlap_ratio"]
        )
    except (TypeError, ValueError):
        out["chunk_overlap_ratio"] = DEFAULTS["chunk_overlap_ratio"]
    # 提供方与本地连接信息
    for k in ("llm_provider", "embedding_provider"):
        p = str(values.get(k, "") or "").strip()
        out[k] = p if p in PROVIDER_CHOICES else DEFAULTS[k]
    for k in ("llm_local_base_url", "llm_local_api_key",
              "embedding_local_base_url", "embedding_local_api_key",
              "vision_local_base_url", "vision_local_api_key"):
        out[k] = str(values.get(k, "") or "").strip()
    # 视觉模型提供方：白名单
    vp = str(values.get("vision_provider", "") or "").strip()
    out["vision_provider"] = vp if vp in PROVIDER_CHOICES else DEFAULTS["vision_provider"]
    # 模型名按提供方分开保存，<kind>_model 只写入当前提供方的值
    _apply_provider_models(values, out, "llm_provider", "llm", DEFAULTS["llm_model"])
    _apply_provider_models(values, out, "embedding_provider", "embedding",
                           DEFAULTS["embedding_model"])
    _apply_provider_models(values, out, "vision_provider", "vision", DEFAULTS["vision_model"])
    # 图像生成提供方：dashscope 云端 | comfyui 局域网；非法值归一为 dashscope
    # 模型名允许自定义（去空白、超 100 字符截断）；image_model 为空表示未启用，
    # image_edit_model 显式留空表示未设置图生图模型（不回退文生图模型），
    # 缺省（旧配置无此键）时取默认值
    ip = str(values.get("image_provider", "") or "").strip()
    out["image_provider"] = ip if ip in IMAGE_PROVIDER_CHOICES else DEFAULTS["image_provider"]
    im = str(values.get("image_model", DEFAULTS["image_model"]) or "").strip()[:100]
    out["image_model"] = im
    ie = str(values.get("image_edit_model", DEFAULTS["image_edit_model"]) or "").strip()[:100]
    out["image_edit_model"] = ie
    # ComfyUI 地址与模板 ID：地址去尾部 /，空值回默认；
    # 模板 ID 仅允许 [A-Za-z0-9_-] 且长度 1~64，非法值回默认，杜绝路径穿越
    out["image_comfy_base_url"] = (
        str(values.get("image_comfy_base_url", "") or "").strip().rstrip("/")
        or DEFAULTS["image_comfy_base_url"]
    )
    for key in ("image_comfy_template_t2i", "image_comfy_template_i2i"):
        tid = str(values.get(key, "") or "").strip()
        out[key] = tid if _TEMPLATE_ID_RE.match(tid) else DEFAULTS[key]
    # ComfyUI Prompt Expander：仅接受布尔真值，默认关闭
    out["image_comfy_enable_pe"] = bool(values.get("image_comfy_enable_pe", False))
    # 文生图 / 图生图最大等待时间：仅接受下拉固定档位（5~30 分钟），非法值回退默认
    # 两组独立：前一组归 DashScope，后一组归 ComfyUI
    for key in ("image_gen_timeout", "image_edit_timeout",
                "image_comfy_gen_timeout", "image_comfy_edit_timeout"):
        try:
            t = int(float(values.get(key, DEFAULTS[key])))
            out[key] = t if t in IMAGE_TIMEOUT_CHOICES else DEFAULTS[key]
        except (TypeError, ValueError):
            out[key] = DEFAULTS[key]
    # 视频生成：提供方 dashscope 云端 | comfyui 局域网；模型名允许自定义
    # （去空白、超 100 字符截断）；最大等待时间只接受下拉固定档位（5~120 分钟）
    vp = str(values.get("video_provider", "") or "").strip()
    out["video_provider"] = vp if vp in VIDEO_PROVIDER_CHOICES else DEFAULTS["video_provider"]
    vmodel = str(values.get("video_model", DEFAULTS["video_model"]) or "").strip()[:100]
    out["video_model"] = vmodel
    try:
        vt = int(float(values.get("video_gen_timeout", DEFAULTS["video_gen_timeout"])))
        out["video_gen_timeout"] = vt if vt in VIDEO_TIMEOUT_CHOICES else DEFAULTS["video_gen_timeout"]
    except (TypeError, ValueError):
        out["video_gen_timeout"] = DEFAULTS["video_gen_timeout"]
    # 视频 ComfyUI：独立地址、三套模板 ID 与超时；模板 ID 规则与生图一致
    out["video_comfy_base_url"] = (
        str(values.get("video_comfy_base_url", "") or "").strip().rstrip("/")
        or DEFAULTS["video_comfy_base_url"]
    )
    for key in ("video_comfy_template_t2v", "video_comfy_template_fl2v",
                "video_comfy_template_ref2v", "video_comfy_template_upscale"):
        tid = str(values.get(key, "") or "").strip()
        out[key] = tid if _TEMPLATE_ID_RE.match(tid) else DEFAULTS[key]
    try:
        ct = int(float(values.get("video_comfy_gen_timeout",
                                  DEFAULTS["video_comfy_gen_timeout"])))
        out["video_comfy_gen_timeout"] = (
            ct if ct in VIDEO_TIMEOUT_CHOICES else DEFAULTS["video_comfy_gen_timeout"]
        )
    except (TypeError, ValueError):
        out["video_comfy_gen_timeout"] = DEFAULTS["video_comfy_gen_timeout"]
    try:
        cst = int(float(values.get("video_comfy_submit_timeout",
                                   DEFAULTS["video_comfy_submit_timeout"])))
        out["video_comfy_submit_timeout"] = (
            cst if cst in VIDEO_COMFY_SUBMIT_TIMEOUT_CHOICES
            else DEFAULTS["video_comfy_submit_timeout"]
        )
    except (TypeError, ValueError):
        out["video_comfy_submit_timeout"] = DEFAULTS["video_comfy_submit_timeout"]
    # 视频超分：整体等待时间沿用视频档位；提交超时沿用 ComfyUI 视频短档位
    try:
        ut = int(float(values.get("video_upscale_gen_timeout",
                                  DEFAULTS["video_upscale_gen_timeout"])))
        out["video_upscale_gen_timeout"] = (
            ut if ut in VIDEO_TIMEOUT_CHOICES else DEFAULTS["video_upscale_gen_timeout"]
        )
    except (TypeError, ValueError):
        out["video_upscale_gen_timeout"] = DEFAULTS["video_upscale_gen_timeout"]
    try:
        ust = int(float(values.get("video_upscale_submit_timeout",
                                   DEFAULTS["video_upscale_submit_timeout"])))
        out["video_upscale_submit_timeout"] = (
            ust if ust in VIDEO_COMFY_SUBMIT_TIMEOUT_CHOICES
            else DEFAULTS["video_upscale_submit_timeout"]
        )
    except (TypeError, ValueError):
        out["video_upscale_submit_timeout"] = DEFAULTS["video_upscale_submit_timeout"]
    # 视频提交超时：仅接受下拉固定档位（5~30 分钟），非法值回退默认 10 分钟
    try:
        st = int(float(values.get("video_submit_timeout", DEFAULTS["video_submit_timeout"])))
        out["video_submit_timeout"] = (
            st if st in VIDEO_SUBMIT_TIMEOUT_CHOICES else DEFAULTS["video_submit_timeout"]
        )
    except (TypeError, ValueError):
        out["video_submit_timeout"] = DEFAULTS["video_submit_timeout"]
    # 参考音频切分长度：只接受「跟随模型(0) / 5 / 10 / 15」，非法值归一为跟随模型
    try:
        a = int(float(values.get("audio_split_seconds", DEFAULTS["audio_split_seconds"])))
        out["audio_split_seconds"] = (
            a if a in AUDIO_SPLIT_SECONDS_CHOICES else DEFAULTS["audio_split_seconds"]
        )
    except (TypeError, ValueError):
        out["audio_split_seconds"] = DEFAULTS["audio_split_seconds"]
    # 图片 / 视频调色默认风格：白名单校验，非法值静默回退 natural（不抛错）
    for key in ("image_color_style", "video_color_style"):
        style = str(values.get(key, "") or "").strip()
        out[key] = style if style in STYLE_IDS else DEFAULTS[key]
    # 超分时间分块帧数：仅接受 4n+1 预设档，越界 / 非数字 / 非 4n+1 一律回退内置定档
    for key in ("video_upscale_chunk_720p", "video_upscale_chunk_1080p"):
        try:
            frames = int(float(values.get(key, DEFAULTS[key])))
            out[key] = frames if frames in UPSCALE_CHUNK_CHOICES else DEFAULTS[key]
        except (TypeError, ValueError):
            out[key] = DEFAULTS[key]
    # 语音阅读：引擎白名单、语速/音量限幅、音色按当前引擎清单回落
    from sources.tts.voices import TTS_ENGINES, default_voice, voice_ids

    engine = str(values.get("tts_engine", "") or "").strip()
    out["tts_engine"] = engine if engine in TTS_ENGINES else DEFAULTS["tts_engine"]
    try:
        tts_rate = int(float(values.get("tts_rate", DEFAULTS["tts_rate"])))
    except (TypeError, ValueError):
        tts_rate = DEFAULTS["tts_rate"]
    out["tts_rate"] = max(-50, min(100, tts_rate))
    try:
        tts_volume = int(float(values.get("tts_volume", DEFAULTS["tts_volume"])))
    except (TypeError, ValueError):
        tts_volume = DEFAULTS["tts_volume"]
    out["tts_volume"] = max(0, min(100, tts_volume))
    tts_voice = str(values.get("tts_voice", "") or "").strip()
    if out["tts_engine"] == "system":
        # 系统音色由本机安装情况决定，无法静态校验，仅在为空时回落到平台默认音色
        out["tts_voice"] = tts_voice or default_voice("system", sys.platform)
    else:
        valid = voice_ids(out["tts_engine"])
        out["tts_voice"] = (tts_voice if tts_voice in valid
                            else default_voice(out["tts_engine"]))
    # 阿里云 OSS 媒体托管：Bucket/Endpoint 允许留空，留空回退默认值（北京节点 +
    # cat-workshop-media）；是否启用由 AK/SK 是否配置决定，不靠这两个字段判断
    out["oss_access_key_id"] = str(values.get("oss_access_key_id", "") or "").strip()[:200]
    out["oss_access_key_secret"] = str(values.get("oss_access_key_secret", "") or "").strip()[:200]
    out["oss_bucket"] = (str(values.get("oss_bucket", "") or "").strip()[:100]
                         or DEFAULTS["oss_bucket"])
    endpoint = str(values.get("oss_endpoint", "") or "").strip().rstrip("/")[:200]
    for prefix in ("https://", "http://"):
        if endpoint.lower().startswith(prefix):
            endpoint = endpoint[len(prefix):]
            break
    out["oss_endpoint"] = endpoint or DEFAULTS["oss_endpoint"]
    # 自定义系统提示词：原样保存（允许空字符串表示使用默认）
    out["system_prompt"] = str(values.get("system_prompt", "") or "")
    # 工作指南与长期记忆开关：仅接受布尔真值
    out["agents_md_enabled"] = bool(values.get("agents_md_enabled", False))
    out["memory_enabled"] = bool(values.get("memory_enabled", False))
    out["memory_auto_enabled"] = bool(values.get("memory_auto_enabled", False))
    # 记忆生成时间：仅接受白名单值，非法值回退默认
    for key, choices in (("memory_idle_delay", MEMORY_IDLE_DELAY_CHOICES),
                         ("memory_min_interval", MEMORY_MIN_INTERVAL_CHOICES)):
        try:
            v = int(float(values.get(key, DEFAULTS[key])))
            out[key] = v if v in choices else DEFAULTS[key]
        except (TypeError, ValueError):
            out[key] = DEFAULTS[key]
    # 是否暴露到网络：仅接受布尔真值
    out["expose_network"] = bool(values.get("expose_network", False))
    # 重建并发数：1~100 的整数，非法值回退默认
    try:
        w = int(float(values.get("rebuild_max_workers", DEFAULTS["rebuild_max_workers"])))
        out["rebuild_max_workers"] = (
            w if REBUILD_WORKERS_MIN <= w <= REBUILD_WORKERS_MAX
            else DEFAULTS["rebuild_max_workers"]
        )
    except (TypeError, ValueError):
        out["rebuild_max_workers"] = DEFAULTS["rebuild_max_workers"]
    # 最大对话轮数：仅接受下拉固定档位（25~100 步进 5），非法值回退默认
    try:
        t = int(float(values.get("agent_max_turns", DEFAULTS["agent_max_turns"])))
        out["agent_max_turns"] = (
            t if t in AGENT_MAX_TURNS_CHOICES else DEFAULTS["agent_max_turns"]
        )
    except (TypeError, ValueError):
        out["agent_max_turns"] = DEFAULTS["agent_max_turns"]
    # 历史对话压缩最长等待时间：仅接受下拉固定档位（5~30 分钟），非法值回退默认 5
    try:
        ct = int(float(values.get("agent_compaction_timeout_min",
                                  DEFAULTS["agent_compaction_timeout_min"])))
        out["agent_compaction_timeout_min"] = (
            ct if ct in AGENT_COMPACTION_TIMEOUT_CHOICES
            else DEFAULTS["agent_compaction_timeout_min"]
        )
    except (TypeError, ValueError):
        out["agent_compaction_timeout_min"] = DEFAULTS["agent_compaction_timeout_min"]
    # 单轮 LLM 输出上限：仅接受下拉固定档位（4k~128k），非法值回退默认
    try:
        mt = int(float(values.get("llm_max_tokens", DEFAULTS["llm_max_tokens"])))
        out["llm_max_tokens"] = (
            mt if mt in LLM_MAX_TOKENS_CHOICES else DEFAULTS["llm_max_tokens"]
        )
    except (TypeError, ValueError):
        out["llm_max_tokens"] = DEFAULTS["llm_max_tokens"]
    # 检索相似度阈值：0~1 的浮点数，非法值回退默认
    try:
        thr = float(values.get("retrieval_threshold", DEFAULTS["retrieval_threshold"]))
        thr = max(0.0, min(1.0, thr))
        out["retrieval_threshold"] = thr
    except (TypeError, ValueError):
        out["retrieval_threshold"] = DEFAULTS["retrieval_threshold"]
    # BM25 融合权重：0~1 的浮点数，非法值回退默认
    try:
        w = float(values.get("hybrid_bm25_weight", DEFAULTS["hybrid_bm25_weight"]))
        w = max(0.0, min(1.0, w))
        out["hybrid_bm25_weight"] = w
    except (TypeError, ValueError):
        out["hybrid_bm25_weight"] = DEFAULTS["hybrid_bm25_weight"]
    # 大模型采样温度：0.0 ~ 1.5 的浮点数，非法值回退默认
    try:
        lt = float(values.get("llm_temperature", DEFAULTS["llm_temperature"]))
        lt = max(0.0, min(1.5, lt))
        out["llm_temperature"] = lt
    except (TypeError, ValueError):
        out["llm_temperature"] = DEFAULTS["llm_temperature"]
    # 视觉模型采样温度：0.0 ~ 1.5 的浮点数，非法值回退默认
    try:
        vt = float(values.get("vision_temperature", DEFAULTS["vision_temperature"]))
        vt = max(0.0, min(1.5, vt))
        out["vision_temperature"] = vt
    except (TypeError, ValueError):
        out["vision_temperature"] = DEFAULTS["vision_temperature"]
    return out


def load_config(force: bool = False) -> dict:
    """加载生效配置（带缓存）。force=True 时强制重读文件。"""
    global _config
    with _lock:
        if _config is not None and not force:
            return _config
        if CONFIG_FILE.exists():
            try:
                data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
                if not isinstance(data, dict):
                    data = {}
            except Exception:
                data = {}
            _migrate_legacy_models(data)
            merged = {**_seed_values(), **data}
        else:
            merged = _seed_values()
        _config = _coerce(merged)
        return _config


def get(key: str):
    """读取单个配置项。"""
    return load_config().get(key, DEFAULTS.get(key))


def chunk_overlap() -> int:
    """根据当前切片大小与比例计算实际 overlap 字符数。"""
    return int(round(get("chunk_size") * get("chunk_overlap_ratio")))


def save_config(partial: dict) -> dict:
    """合并保存配置到文件，并刷新内存缓存。返回保存后的生效配置。"""
    global _config
    with _lock:
        partial = partial or {}
        current = load_config()
        merged = {**current, **partial}
        # 兼容只提交生效模型的旧调用方：按当前提供方写入对应槽位
        for kind, provider_key in _MODEL_KINDS:
            eff_key = f"{kind}_model"
            if (eff_key in partial
                    and f"{kind}_model_dashscope" not in partial
                    and f"{kind}_model_local" not in partial):
                provider = merged.get(provider_key)
                provider = provider if provider in PROVIDER_CHOICES else "dashscope"
                merged[f"{kind}_model_{provider}"] = str(partial.get(eff_key) or "").strip()
        coerced = _coerce(merged)
        CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = CONFIG_FILE.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(coerced, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(CONFIG_FILE)
        _config = coerced
        return coerced
