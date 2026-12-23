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
"""PyInstaller spec — 猫工坊 Windows 打包配置（免安装目录 dist/猫工坊/）

与 macOS 的 launcher.spec 采用同一套技术栈（PyInstaller + pywebview，onedir），
本文件只承载 **Windows 平台差异**，macOS 打包仍使用 launcher.spec，互不影响：

- Windows 的原生 WebView 后端是 WinForms + EdgeChromium（WebView2），运行时依赖
  pythonnet（`clr` / `clr_loader`）与 webview 包内的 WebView2 交互 DLL；
  macOS 专用的 pyobjc / Framework 收集项在此不适用。
- 退出确认弹窗、文件保存对话框等系统弹窗由 pywebview 在 Windows 上走 WinForms
  系统控件（由 launcher.py 内的平台隔离代码驱动），无需在此单列。
- Windows 产物是免安装目录 `dist/猫工坊/`（内含 `猫工坊.exe`），不需要 .app BUNDLE。
"""

import os
import importlib.util

from PyInstaller.utils.hooks import (
    collect_data_files,
    collect_dynamic_libs,
    collect_submodules,
)

block_cipher = None

# 需要完整收集（数据文件 + 动态库 + 子模块）的第三方包。
COLLECT_PACKAGES = [
    # ── 应用依赖（与 mac 版保持一致）──────────────────────────────────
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
    # pypdfium2：PDF 版面栅格化（矢量图形 / 扫描页渲染为图片），必须收集其
    # pypdfium2_raw 内的 pdfium.dll，否则打包后图形与扫描页无法渲染。
    "pypdfium2",
    "pypdfium2_raw",
    # imageio-ffmpeg：自带静态 ffmpeg 二进制（binaries 子目录），
    # 音频切分 / 视频提帧 / 合并依赖它，必须随包收集否则运行时报缺失。
    "imageio_ffmpeg",
    # oss2：纯 Python OSS SDK（含 crcmod 扩展），媒体托管上传/删除用。
    "oss2",
    # edge-tts：语音阅读的 Edge 在线语音合成（含 aiohttp 等传递依赖）。
    "edge_tts",
    # certifi：HTTPS 请求的根证书包，macOS urllib 默认不自带，必须收集
    "certifi",
    # send2trash：桌面端删除移入系统回收站（Windows 走 plat_win 原生调用）
    "send2trash",
    # ── Windows 原生 WebView 后端 ─────────────────────────────────────
    # webview：含 webview/lib 下的 WebView2 交互 DLL 与 js 资源
    "webview",
    # pythonnet：pywebview 在 Windows 上的必需后端（随 pywebview 自动安装）。
    # 必须收集其包内的 runtime/Python.Runtime.dll，pythonnet.load() 会按
    # ``Path(pythonnet.__file__).parent / "runtime" / "Python.Runtime.dll"`` 定位它。
    "pythonnet",
    "clr_loader",
    # Windows 原生 Toast / 通知中心（WinRT）
    "windows_toasts",
    "winrt",
]

datas = []
binaries = []
hiddenimports = []

# ── 构建期护栏：缺包必须让打包失败，而不是打出启动即崩的 app ────────────────
# PyInstaller 的 collect_* 对不在环境里的包不抛错，只打 WARNING 并返回空，
# 构建仍显示成功，产物却在启动 import 阶段崩。这里先逐个确认包可导入。
# 命名空间包（winrt）在 Windows 上本身无 __init__.py，属于正常可导入条目。
missing_packages = [
    pkg for pkg in COLLECT_PACKAGES if importlib.util.find_spec(pkg) is None
]
if missing_packages:
    raise SystemExit("\n".join([
        "[build][FAIL] 以下包在当前 venv-win 中不可导入，产物会启动即崩：",
        *["  - " + pkg for pkg in missing_packages],
        "请先安装依赖后重新打包：",
        "  venv-win\\Scripts\\python.exe -m pip install -r requirements_win.txt",
    ]))

# 逐项收集并各自容错：collect_submodules 对 `clr` 这类"动态模块"会抛错，
# 不能让它的失败连带丢掉同包的数据文件/动态库。仅当某个包三类收集全部失败时
# 才判定为真的不可用并中止；部分失败打印醒目的警告，便于核对产物完整性。
failed_all = []
partial_failures = []
for pkg in COLLECT_PACKAGES:
    failed = []
    for collector, bucket in (
        (collect_data_files, datas),
        (collect_dynamic_libs, binaries),
        (collect_submodules, hiddenimports),
    ):
        try:
            bucket += collector(pkg)
        except Exception as exc:
            failed.append(f"{collector.__name__}: {type(exc).__name__}: {exc}")
    if len(failed) == 3:
        failed_all.append((pkg, failed))
    elif failed:
        partial_failures.append((pkg, failed))

for pkg, failed in partial_failures:
    print(f"[build][WARN] {pkg} 部分收集失败，请核对产物是否缺数据/二进制：")
    for item in failed:
        print(f"[build][WARN]   - {item}")

if failed_all:
    raise SystemExit("\n".join([
        "[build][FAIL] 以下包的所有收集均失败，产物必然不可用：",
        *[f"  - {pkg}: {failed[0]}" for pkg, failed in failed_all],
        "请修复依赖安装后重试。",
    ]))

# pythonnet 的加载入口（`clr` 即 clr.pyd，由 Analysis 作为扩展模块收集），
# 显式列出以防动态导入被漏掉
hiddenimports += [
    "clr", "clr_loader", "pythonnet",
    "winrt.windows.data.xml.dom", "winrt.windows.foundation",
    "winrt.windows.foundation.collections", "winrt.windows.ui.notifications",
]

# 把 pythonnet / clr_loader 的源码以 .py 形式铺到产物目录（而非仅存于 PYZ），
# 保证运行时 `pythonnet.__file__` 指向真实文件，其包内 runtime 目录可被定位。
module_collection_mode = {
    "pythonnet": "py",
    "clr_loader": "py",
}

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
    # 媒体操作与 OSS 托管（新增模块）
    "sources.mediaops.ffmpeg", "sources.mediaops.naming",
    "sources.mediaops.resolve", "sources.mediaops.tools",
    # MTV / 音乐短片生成（LRC 解析与按歌词分段切片）
    "sources.mtv", "sources.mtv.lrc", "sources.mtv.tools",
    "sources.osshost.client",
    "sources.webui.handler", "sources.webui.app",
]
hiddenimports += project_modules

# 旧版二进制 .doc 纯文本兜底解析（doc_to_md 中惰性 import，显式列出以防漏收；
# 纯 Python 包，无数据文件/动态库）。仅影响 Windows 打包，mac 走 launcher.spec 不动。
hiddenimports += ["olefile"]

# Workspace 目录不打包（用户首次运行时在 ~/MaoGongFang 下自动创建）
# static 目录打包（含 mermaid.min.js 等前端静态资源）
# 注：mac 版的 zh_CN.lproj 用于 NSSavePanel/NSOpenPanel 跟随系统语言，
#     Windows 上系统对话框由系统自身本地化，故不打包。
datas += [
    ("static", "static"),
    ("app_icon.ico", "app_icon.ico"),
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
    module_collection_mode=module_collection_mode,
    excludes=[
        "matplotlib", "tkinter", "PyQt5", "PyQt6", "PySide2", "PySide6",
        "IPython", "notebook", "jupyter", "pytest",
        # macOS 专用（Windows 上不存在，显式排除避免误收集）
        "objc", "Foundation", "AppKit", "pyobjc",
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
    console=False,  # 无终端窗口（GUI 子系统）
    disable_windowed_traceback=False,
    argv_emulation=False,
    icon="app_icon.ico",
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
