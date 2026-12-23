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
"""test_paths_characterization.py — 特征测试：锁定 paths 模块的当前行为

迁移前编写，用于在目录重构后验证路径解析行为未变。
当前行为（平铺布局）：
  - paths.BASE 解析为项目根目录（paths.py 所在目录）
  - paths.STATIC_DIR == BASE / "static"
  - paths.WORKSPACE_SUBDIRS 包含既定子目录
  - 项目根下存在 static/ 目录
"""

import sys
from pathlib import Path

# 确保项目根在 sys.path（兼容直接运行）
ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from sources.core import paths


def test_base_resolves_to_project_root():
    """BASE 应解析为项目根目录（paths.py 上溯两级到项目根）。"""
    expected = Path(paths.__file__).resolve().parents[2]
    assert paths.BASE == expected, f"BASE 应等于项目根目录，实际: {paths.BASE}"
    assert paths.PROJECT_ROOT == expected


def test_static_dir_under_base():
    """STATIC_DIR 应位于 BASE 下的 static/。"""
    assert paths.STATIC_DIR == paths.BASE / "static"
    assert paths.STATIC_DIR.is_dir(), f"static 目录不存在: {paths.STATIC_DIR}"


def test_workspace_subdirs_content():
    """WORKSPACE_SUBDIRS 应包含全部既定子目录。"""
    expected = {
        "Raw",
        "SessionFiles",
        "session_logs",
        "Wiki/source",
        "Wiki/entity",
        "Wiki/concept",
        "Wiki/vector_db",
        "Wiki/assets",
        "Wiki/images",
        "Wiki/.doc_converted",
        "Memory",
        "Memory/sessions",
        "comfy_templates",
    }
    assert set(paths.WORKSPACE_SUBDIRS) == expected


def test_scaffold_workspace_creates_all_subdirs(tmp_path):
    """scaffold_workspace 应创建全部子目录。"""
    target = tmp_path / "Workspace"
    paths.scaffold_workspace(target)
    for rel in paths.WORKSPACE_SUBDIRS:
        assert (target / rel).is_dir(), f"缺少子目录: {rel}"
