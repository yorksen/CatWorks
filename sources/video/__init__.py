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
"""video — 视频生成（DashScope 云端）能力

职责单一：把 DashScope 的视频生成能力封装为 LangChain @tool，供 ReAct 智能体调用。
  - capabilities.py  模型能力画像与规格归一（支持方式 / 参考素材 / 时长 / 分辨率 / 画幅）
  - client.py        异步提交 + 轮询 + 错误翻译
  - video_io.py      MP4 校验、流式下载、落盘与大小格式化
  - progress.py      按会话隔离的进度注册表（前端轮询用）
  - resize.py        视频改分辨率（纯 lanczos 插值放大，本地 ffmpeg）
  - tools.py         @tool 定义（generate_video_* / edit_video / extend_video /
                     upscale_video / resize_video / save_video_to_assets / video_gen_guide）

模型配置与密钥读取统一走 sources.core.app_core.get_video_config()；
默认写入会话临时目录，用户要求落盘时才写入会话资产目录。
"""

from sources.video.tools import (
    VIDEO_TOOLS,
    edit_video,
    extend_video,
    generate_video,
    generate_video_frames,
    generate_video_references,
    resize_video,
    save_video_to_assets,
    upscale_video,
    video_gen_guide,
)

__all__ = [
    "VIDEO_TOOLS",
    "generate_video", "generate_video_frames", "generate_video_references",
    "edit_video", "extend_video", "upscale_video", "resize_video",
    "save_video_to_assets", "video_gen_guide",
]
