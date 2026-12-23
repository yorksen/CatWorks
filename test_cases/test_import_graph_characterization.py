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
"""test_import_graph_characterization.py — 特征测试：锁定全部模块可导入

迁移前编写，用于在目录重构后验证所有模块仍可正常导入。
当前行为（平铺布局）：全部 30 个模块名可直接 import。
迁移后（sources 布局）：模块名变为 sources.<pkg>.<mod>，需同步更新清单。
"""

import importlib
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# 全部项目模块（迁移后使用 sources.xxx 点分形式）。
# 注：早期实验脚本 simple_agent（依赖外部包 qwen_agent）已删除，不在清单中。
MODULES = [
    # core 包（已迁移）
    "sources.core.paths",
    "sources.core.app_config",
    "sources.core.app_core",
    "sources.core.vector_store",
    "sources.core.context_builder",
    "sources.core.chat_history",
    "sources.core.editor_state",
    "sources.core.parallel_utils",
    "sources.core.prompts",
    "sources.core.prompt_enhancers",
    # docproc 包（已迁移）
    "sources.docproc.doc_to_md",
    "sources.docproc.word_to_md",
    "sources.docproc.image_describer",
    "sources.docproc.batch_translator",
    "sources.docproc.md_to_word",
    "sources.docproc.md_parser",
    "sources.docproc.doc_rebuilder",
    "sources.docproc.doc_deleter",
    # retrieval 包（已迁移）
    "sources.retrieval.entity_retrieval",
    "sources.retrieval.vector_retrieval",
    "sources.retrieval.hybrid_retrieval",
    # agents 包（已迁移）
    "sources.agents.react_agent",
    "sources.agents.agent_context",
    "sources.agents.tools_fileops",
    # kb 包（已迁移）
    "sources.kb.pipeline",
    "sources.kb.ingest_raw",
    "sources.kb.extract_terms",
    "sources.kb.link_terms",
    "sources.kb.gen_index",
    "sources.kb.build_index_db",
    "sources.kb.build_vector_db",
    # entry 包（已迁移）
    "sources.entry.launcher",
    "sources.entry.gui_main",
    "sources.entry.window_state",
    # webui 子包（已迁移至 sources/webui/）
    "sources.webui",
    "sources.webui.app",
    "sources.webui.handler",
    "sources.webui.page",
    "sources.webui.sessions",
    "sources.webui.assets",
    "sources.webui.multipart",
    "sources.webui.network",
    "sources.webui.uiprefs",
    "sources.webui.uploads",
    "sources.webui.version",
    "sources.webui.api_ask",
    "sources.webui.api_assets",
    "sources.webui.api_config",
    "sources.webui.api_editor",
    "sources.webui.api_files",
    "sources.webui.api_misc",
    "sources.webui.api_pages",
    "sources.webui.api_sessions",
]


def test_all_modules_importable():
    """全部模块应能正常 import，无 ImportError。"""
    failed = []
    for name in MODULES:
        try:
            importlib.import_module(name)
        except Exception as e:
            failed.append((name, type(e).__name__, str(e)))
    assert not failed, f"以下模块导入失败:\n" + "\n".join(
        f"  {n}: {t}: {m}" for n, t, m in failed
    )


def test_module_count():
    """模块清单应包含 53 个条目（34 个根模块 + 19 个 webui 子模块）。"""
    assert len(MODULES) == 53
