#!/usr/bin/env python
"""imggen — 图像生成（文生图 / 图生图）与识图能力

职责单一：把 DashScope 的图像生成能力封装为 LangChain @tool，供 ReAct 智能体调用。
  - image_io.py  图片字节工具（后缀白名单、魔数校验、data URI、尺寸归一、下载落盘）
  - client.py    DashScope 图像协议适配（千问多模态同步 / 万相异步任务）
  - tools.py     @tool 定义（generate_image / edit_image / save_image_to_assets /
                 describe_image / image_gen_guide）

生成结果默认写入会话临时目录 SessionFiles/<sid>/images/，仅在传入 path 或事后调用
save_image_to_assets 时才复制到资产目录。
模型配置与密钥读取统一走 sources.core.app_core.get_image_config()；
会话资产目录与参考图注册表统一走 sources.agents.agent_context 的 contextvars。
"""

from sources.imggen.tools import IMAGE_TOOLS, generate_images

__all__ = ["IMAGE_TOOLS", "generate_images"]
