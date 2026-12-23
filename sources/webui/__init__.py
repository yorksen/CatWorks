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
"""webui — 猫工坊 Web 界面包（由原 gui_main.py 按功能拆分而来）。

模块布局：
  handler.py      HTTP Handler（Mixin 组装 + 路由调度）
  api_pages.py    页面 / 静态资源 / 资产文件直出 / wiki 图片
  api_sessions.py 会话 / 历史 / 布局 / UI 偏好
  api_config.py   配置读取与保存（监听地址热切换）
  api_assets.py   会话文件资产 CRUD
  api_editor.py   资产文件可视化编辑模式接口（状态/轮询/存档）
  api_ask.py      同步/流式问答与临时上下文解析
  api_files.py    Raw 原始文件管理
  api_misc.py     重建 / 清空知识库
  sessions.py     会话持久化与交互日志
  assets.py       会话资产目录
  uploads.py      上传解析（multipart / zip / doc 转换）
  uiprefs.py      UI 偏好持久化
  page.py         根页面渲染
  network.py      监听地址热切换
  app.py          启动入口
"""

from .version import APP_VERSION
from .handler import Handler
from .app import main, _install_excepthooks

# 导入 webui 包时即安装全局异常钩子（覆盖 launcher / app.py 两种启动方式）
_install_excepthooks()

__all__ = ["APP_VERSION", "Handler", "main"]
