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
"""imggen — 图像生成（文生图 / 图生图）与识图能力

职责单一：把 DashScope / 局域网 ComfyUI 的图像生成能力封装为 LangChain @tool，
供 ReAct 智能体调用。
  - image_io.py         图片字节工具（后缀白名单、魔数校验、data URI、尺寸归一、下载落盘）
  - client.py           DashScope 图像协议适配（千问多模态同步 / 万相异步任务）
  - comfy_client.py     ComfyUI 协议适配（上传参考图 / 提交节点图 / WebSocket 进度 / 轮询下载）
  - comfy_templates.py  ComfyUI 工作流模板播种、导入、复制、恢复、删除与解析
  - progress.py         图像生成进度注册表（与视频注册表按 <sid>#image 隔离）
  - tools.py            @tool 定义（generate_image / edit_image / save_image_to_assets /
                        describe_image / image_gen_guide）

生成结果默认写入会话临时目录 SessionFiles/<sid>/images/，仅在传入 path 或事后调用
save_image_to_assets 时才复制到资产目录。
模型配置与密钥读取统一走 sources.core.app_core.get_image_config()；
会话资产目录与参考图注册表统一走 sources.agents.agent_context 的 contextvars。
"""

from sources.imggen.tools import IMAGE_TOOLS, generate_images

__all__ = ["IMAGE_TOOLS", "generate_images"]
