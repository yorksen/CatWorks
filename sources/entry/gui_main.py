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
"""gui_main.py — 猫工坊 Web 页面（兼容入口）

实现已按功能拆分至 webui/ 包（详见 webui/__init__.py 模块布局），
前端静态资源已外置至 static/（index.html、app.css、各功能 JS）。
本文件仅保留原导入路径兼容：launcher.py 依赖 gui_main.Handler。

后端检索逻辑位于：
  - app_core.py          共享配置、LLM 调用、文档加载、上下文拼接、历史记录
  - entity_retrieval.py  实体检索流程（SQLite 实体索引 + LLM 集合决策）
  - vector_retrieval.py  向量检索流程（FAISS + LLM 多查询改写）
  - hybrid_retrieval.py  BM25 混合检索流程（BM25 + 向量加权融合 + 多查询改写）
  自动检索不是独立流程：该模式下三种检索工具全部暴露，由 agent LLM 自行选择。

用法:
  python -m sources.entry.gui_main              # 启动 Web 服务（默认端口 50051）
  python -m sources.entry.gui_main --port 9000  # 指定端口
"""

import sys
from pathlib import Path

# 直接以脚本方式运行（python sources/entry/gui_main.py）时，
# sys.path[0] 是 sources/entry，需补上项目根才能解析 sources.* 包
_ROOT = str(Path(__file__).resolve().parents[2])
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from sources.webui import APP_VERSION, Handler, main

__all__ = ["APP_VERSION", "Handler", "main"]

if __name__ == "__main__":
    main()
