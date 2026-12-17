#!/usr/bin/env python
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
