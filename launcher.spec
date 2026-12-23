# -*- mode: python ; coding: utf-8 -*-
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
"""PyInstaller spec — 猫工坊 macOS .app 打包配置"""

import importlib.util
import os
import sys
from PyInstaller.utils.hooks import collect_all

block_cipher = None

# 需要完整收集（数据文件 + 动态库 + 子模块）的第三方包
COLLECT_PACKAGES = [
    "faiss",
    "jieba",
    # pypinyin：资产树中文拼音排序，需随包收集词库数据
    "pypinyin",
    "langchain",
    "langchain_core",
    "langchain_community",
    "langchain_openai",
    "langchain_text_splitters",
    "langchain_classic",
    "langchain_protocol",
    "langchain_tavily",
    "dashscope",
    "numpy",
    "rank_bm25",
    "docx",
    "openai",
    # pdfminer.six：纯 Python PDF 解析，其 cmap 数据（CJK 编码映射表）必须一并收集，
    # 否则打包后解析含中日韩文字的 PDF 会失败。
    "pdfminer",
    # 媒体操作：自带静态 ffmpeg 二进制，切分/提帧/合并必需
    "imageio_ffmpeg",
    # 阿里云 OSS SDK（可选媒体托管）
    "oss2",
    # Edge 在线语音（语音阅读）：含 aiohttp 等传递依赖，必须完整收集
    "edge_tts",
    "certifi",
    # pypdfium2：PDF 版面栅格化（矢量图形 / 扫描页渲染为图片），必须收集其
    # pypdfium2_raw 内的 pdfium 动态库，否则打包后图形与扫描页无法渲染。
    "pypdfium2",
    "pypdfium2_raw",
    # send2trash：桌面端删除移入系统回收站（含 plat_osx / plat_win 平台子模块）
    "send2trash",
    "webview",
    "pyobjc",
    "pyobjc_core",
    "Framework",
    "UserNotifications",
]

datas = []
binaries = []
hiddenimports = []

# ── 构建期护栏：缺包必须让打包失败，而不是打出启动即崩的 app ────────────────
# PyInstaller 的 collect_* 对「装了但不在环境里」的包不抛错，只打 WARNING 并
# 返回空列表，Analysis 仍会成功 —— 结果是构建显示成功、产物启动时在 import
# 阶段抛 ModuleNotFoundError（曾因缺 pypinyin 出现过）。
# 因此这里先逐个确认包可导入；元包/分发名与模块名不一致的条目列入白名单。
NON_IMPORTABLE = {
    "pyobjc": "元包，仅用于声明依赖，无同名模块",
    "pyobjc_core": "分发名，实际模块名为 objc",
    "Framework": "pyobjc 子模块，随 pyobjc-framework-Cocoa 提供",
}
missing_packages = [
    pkg for pkg in COLLECT_PACKAGES
    if pkg not in NON_IMPORTABLE and importlib.util.find_spec(pkg) is None
]
if missing_packages:
    raise SystemExit("\n".join([
        "[build][FAIL] 以下包在当前 venv 中不可导入，产物会启动即崩：",
        *["  - " + pkg for pkg in missing_packages],
        "请先在 venv 安装依赖后重新打包：",
        "  ./venv/bin/python -m pip install -r requirements.txt",
    ]))

collect_errors = []
for pkg in COLLECT_PACKAGES:
    try:
        d, b, h = collect_all(pkg)
        datas += d
        binaries += b
        hiddenimports += h
    except Exception as exc:  # 收集失败=产物缺该包的数据/二进制，直接中止
        collect_errors.append((pkg, exc))

if collect_errors:
    raise SystemExit("\n".join([
        "[build][FAIL] 以下包的收集过程报错，产物可能缺少其数据文件或二进制：",
        *[f"  - {pkg}: {type(exc).__name__}: {exc}" for pkg, exc in collect_errors],
        "请修复依赖安装或调整本 spec 中的收集项后重试。",
    ]))

# 项目自身的 Python 模块（随主入口一起分析，但显式列出以防遗漏）
# core 包（已迁移至 sources/core/）
project_modules = [
    "sources.core.paths", "sources.core.app_config", "sources.core.app_core",
    "sources.core.vector_store", "sources.core.context_builder",
    "sources.core.chat_history",
    "sources.core.editor_state", "sources.core.parallel_utils",
    "sources.core.recycle_bin", "sources.core.delete_audit",
    "sources.core.prompts", "sources.core.prompt_enhancers",
    # docproc 包（已迁移至 sources/docproc/）
    "sources.docproc.doc_to_md", "sources.docproc.word_to_md",
    "sources.docproc.pdf_to_md", "sources.docproc.pdf_render",
    "sources.docproc.image_describer", "sources.docproc.batch_translator",
    "sources.docproc.md_to_word", "sources.docproc.md_parser",
    "sources.docproc.doc_rebuilder", "sources.docproc.doc_deleter",
    # retrieval 包（已迁移至 sources/retrieval/）
    "sources.retrieval.entity_retrieval",
    "sources.retrieval.vector_retrieval", "sources.retrieval.hybrid_retrieval",
    # agents 包（已迁移至 sources/agents/）
    "sources.agents.react_agent", "sources.agents.agent_context",
    "sources.agents.tools_fileops",
    # kb 包（已迁移至 sources/kb/）
    "sources.kb.pipeline", "sources.kb.ingest_raw", "sources.kb.extract_terms",
    "sources.kb.link_terms", "sources.kb.gen_index",
    "sources.kb.build_index_db", "sources.kb.build_vector_db",
    # entry 包（已迁移至 sources/entry/）
    "sources.entry.gui_main", "sources.entry.window_state",
    "sources.entry.system_notifications",
    # Web 界面包（gui_main 已拆分至此；已迁移至 sources/webui/）
    "sources.webui", "sources.webui.version", "sources.webui.network",
    "sources.webui.sessions",
    "sources.webui.assets", "sources.webui.multipart", "sources.webui.uploads",
    "sources.webui.uiprefs",
    "sources.webui.completion_notifications",
    "sources.webui.page",
    "sources.webui.api_pages", "sources.webui.api_sessions",
    "sources.webui.api_config",
    "sources.webui.api_tts",
    "sources.webui.api_assets", "sources.webui.api_ask", "sources.webui.api_files",
    "sources.webui.api_misc",
    # 语音阅读（TTS）模块
    "sources.tts", "sources.tts.voices", "sources.tts.service",
    "sources.tts.edge_engine", "sources.tts.qwen_engine", "sources.tts.system_engine",
    # 图像生成（DashScope / 局域网 ComfyUI）
    "sources.imggen", "sources.imggen.client", "sources.imggen.tools",
    "sources.imggen.image_io", "sources.imggen.comfy_templates",
    "sources.imggen.comfy_client", "sources.imggen.progress", "websocket",
    "sources.mediaops.ffmpeg", "sources.mediaops.naming",
    "sources.mediaops.resolve", "sources.mediaops.tools",
    # MTV / 音乐短片生成（LRC 解析与按歌词分段切片）
    "sources.mtv", "sources.mtv.lrc", "sources.mtv.tools",
    "sources.osshost.client",
    "sources.webui.handler", "sources.webui.app",
]
hiddenimports += project_modules

# Workspace 目录不打包（用户首次运行时自动创建）
# static 目录打包（含 mermaid.min.js 等前端静态资源）
# zh_CN.lproj：声明简体中文本地化，使 NSSavePanel/NSOpenPanel 系统控件跟随系统语言
datas += [
    ("static", "static"),
    ("zh_CN.lproj", "zh_CN.lproj"),
    # ComfyUI 内置模板播种源（只读；运行期只写 Workspace/comfy_templates）
    ("sources/comfy_templates", "sources/comfy_templates"),
]

a = Analysis(
    ["sources/entry/launcher.py"],
    pathex=[os.getcwd()],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "matplotlib", "tkinter", "PyQt5", "PyQt6", "PySide2", "PySide6",
        "IPython", "notebook", "jupyter", "pytest",
    ],
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="猫工坊",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,  # 无终端窗口
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch="arm64",
    icon="app_icon.icns",
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="猫工坊",
)

app = BUNDLE(
    coll,
    name="猫工坊.app",
    icon="app_icon.icns",
    bundle_identifier="com.maogongfang.app",
    info_plist={
        "CFBundleDisplayName": "猫工坊",
        "CFBundleShortVersionString": "1.0.0",
        "CFBundleVersion": "1.0.0",
        # 本地化声明：让系统控件（NSSavePanel/NSOpenPanel）跟随系统首选语言
        "CFBundleDevelopmentRegion": "zh_CN",
        "CFBundleLocalizations": ["zh_CN", "en"],
        "NSHighResolutionCapable": True,
        "LSMinimumSystemVersion": "12.0",
    },
)
