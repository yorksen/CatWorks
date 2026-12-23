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
"""test_pipeline_characterization.py — 特征测试：锁定 pipeline 模块的当前行为

迁移前编写，用于在目录重构后验证 pipeline 的 STEPS 结构与可调用性未变。
当前行为（平铺布局）：
  - pipeline.STEPS 包含 6 个步骤，顺序固定
  - index 步骤标记为可选（默认不执行）
  - pipeline.clean_wiki 存在且可 import
  - pipeline.run_step 存在
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from sources.kb import pipeline


def test_steps_count_and_order():
    """STEPS 应包含 6 个步骤，顺序固定。"""
    names = [s[0] for s in pipeline.STEPS]
    assert names == ["ingest", "extract", "link", "index", "db", "vector"]


def test_steps_default_flags():
    """各步骤的默认执行标记：index 为 False，其余为 True。"""
    defaults = {s[0]: s[3] for s in pipeline.STEPS}
    assert defaults["ingest"] is True
    assert defaults["extract"] is True
    assert defaults["link"] is True
    assert defaults["index"] is False
    assert defaults["db"] is True
    assert defaults["vector"] is True


def test_steps_scripts_mapping():
    """各步骤对应的执行模块（sources 布局后改为模块点分名）。"""
    scripts = {s[0]: s[1] for s in pipeline.STEPS}
    assert scripts["ingest"] == "sources.kb.ingest_raw"
    assert scripts["extract"] == "sources.kb.extract_terms"
    assert scripts["link"] == "sources.kb.link_terms"
    assert scripts["index"] == "sources.kb.gen_index"
    assert scripts["db"] == "sources.kb.build_index_db"
    assert scripts["vector"] == "sources.kb.build_vector_db"


def test_clean_wiki_callable():
    """clean_wiki 存在且可调用。"""
    assert callable(pipeline.clean_wiki)


def test_run_step_callable():
    """run_step 存在且可调用。"""
    assert callable(pipeline.run_step)


def test_main_callable():
    """main 存在且可调用。"""
    assert callable(pipeline.main)
