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
"""paths.py — 项目路径统一管理

所有项目模块从此处导入 BASE，避免路径逻辑散落多处。
- 源码运行：BASE = 项目根目录（paths.py 位于 sources/core/ 下，上溯两级）
- PyInstaller 打包：从可执行文件向上查找 Workspace 目录

首次运行（Workspace 目录不存在）时，会按既定结构一次性创建全部子目录，
避免后续上传 / 建库时因父目录缺失而写入失败。
"""

import sys
from pathlib import Path

# 项目根目录（源码模式：paths.py → core → sources → 项目根）
PROJECT_ROOT = Path(__file__).resolve().parents[2]

# Workspace 目录骨架（相对 Workspace 根的 POSIX 相对路径）。
# 仅包含应用运行时会写入的目录；.obsidian 等第三方工具配置不在此列。
WORKSPACE_SUBDIRS = (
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
)


def scaffold_workspace(workspace: Path) -> None:
    """按既定结构创建 Workspace 下的全部子目录（已存在则跳过）。"""
    for rel in WORKSPACE_SUBDIRS:
        (workspace / rel).mkdir(parents=True, exist_ok=True)


def _resolve_base() -> Path:
    """解析项目根目录；若 Workspace 不存在（首次运行）则初始化目录骨架。

    Workspace 位置：
    - 若源码/打包目录旁存在 Workspace（开发场景），沿用之；
    - 否则在用户主目录下创建 ~/MaoGongFang，Workspace 为其子目录。
    - 兼容升级：若存在旧目录 ~/YueShiFu 或 ~/DocSmith 而 ~/MaoGongFang 不存在，
      首次运行时自动整体重命名迁移（含 config.json 与全部知识库数据）。
    """
    # 1) 优先使用项目/app 同级目录下的 Workspace（开发调试场景）
    if getattr(sys, "frozen", False):
        app_root = Path(sys.executable).resolve().parent.parent.parent.parent
    else:
        app_root = PROJECT_ROOT
    if (app_root / "Workspace").is_dir():
        # 兼容升级：已有 Workspace 也补齐新版本新增的运行目录。
        scaffold_workspace(app_root / "Workspace")
        return app_root

    # 2) 否则使用用户主目录下的 ~/MaoGongFang
    home = Path.home()
    new_dir = home / "MaoGongFang"
    # 历史版本目录：YueShiFu（旧应用名）、DocSmith（更早版本），按新旧顺序尝试迁移
    legacy_dirs = (home / "YueShiFu", home / "DocSmith")
    if not new_dir.exists():
        for old_dir in legacy_dirs:
            if not old_dir.is_dir():
                continue
            try:
                old_dir.rename(new_dir)
                print(f"[paths] 已将旧数据目录 {old_dir} 迁移至 {new_dir}")
            except OSError as e:
                print(f"[paths] 警告：旧目录 {old_dir} 迁移失败：{e}，改为新建目录")
                new_dir.mkdir(parents=True, exist_ok=True)
            break

    # 首次运行：Workspace 不存在时，创建完整目录骨架；已有目录则补齐新增子目录。
    workspace = new_dir / "Workspace"
    scaffold_workspace(workspace)
    return new_dir


BASE = _resolve_base()

# 会话临时文件根目录：聊天拖入附件、粘贴图片、生成视频等随会话清理的临时产物
SESSION_FILES_DIR = BASE / "Workspace" / "SessionFiles"


def _resolve_resource_dir() -> Path:
    """只读资源根（static 等随包分发、不被用户修改的数据文件）。

    - 源码运行：即项目根目录（static/ 在项目根下）
    - PyInstaller 打包：sys._MEIPASS（.app 内部，onedir 下为
      Contents/Frameworks，其内 static 为指向 Contents/Resources/static
      的符号链接）。必须从包内读取，不能用 BASE/static——
      否则把 .app 拷到独立目录（旁边没有 static/）时资源会 404。
    """
    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            return Path(meipass)
        # 兜底：.app/Contents/Resources
        return Path(sys.executable).resolve().parent.parent / "Resources"
    return PROJECT_ROOT


RESOURCE_DIR = _resolve_resource_dir()
STATIC_DIR = RESOURCE_DIR / "static"
