#!/usr/bin/env bash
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
# 猫工坊 — Windows 桌面应用统一打包脚本
#
# 与 build_mac.sh 同源：同样的技术栈（PyInstaller + pywebview，onedir）与构建流程，
# 仅把平台相关部分换成 Windows（.exe 免安装目录、Scripts 下的 venv、taskkill 关进程）。
# macOS 打包仍走 build_mac.sh，二者互不影响。
#
# 用法（在 Git Bash / MSYS2 / Cygwin 中执行；Windows 无原生 bash）:
#   bash build_win.sh            # 同 build：干净构建最新 Windows 应用
#   bash build_win.sh build      # 语法检查 → 关闭运行中的应用 → 清理旧产物 → 重新打包
#   bash build_win.sh clean      # 删除 build/ 和 dist/（清理打包产物，节省磁盘，便于备份项目）
#   bash build_win.sh help       # 显示帮助
#
# 产物: dist/猫工坊/（免安装目录，内含 猫工坊.exe，双击即可运行）
# 运行时 Workspace 目录: %USERPROFILE%\MaoGongFang

set -euo pipefail

# ── 路径配置 ──────────────────────────────────────────────────────────────
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$SCRIPT_DIR"

# Windows venv 的 python 在 Scripts\ 下（macOS/Linux 在 bin/ 下）。
# 优先使用本项目专用的 Windows 虚拟环境 venv-win，避免与仓库中 macOS 版 venv 混用；
# 也可用环境变量 VENV_PY 显式指定解释器路径。
VENV_PY="${VENV_PY:-}"
if [[ -z "$VENV_PY" ]]; then
  for _cand in "$SCRIPT_DIR/venv-win/Scripts/python.exe" "$SCRIPT_DIR/venv/Scripts/python.exe"; do
    if [[ -x "$_cand" ]]; then VENV_PY="$_cand"; break; fi
  done
  unset _cand
fi
if [[ -z "$VENV_PY" ]]; then
  VENV_PY="$SCRIPT_DIR/venv-win/Scripts/python.exe"
fi
SPEC_FILE="$SCRIPT_DIR/launcher_win.spec"
ICON_FILE="$SCRIPT_DIR/app_icon.ico"
APP_NAME="猫工坊"
APP_PATH="dist/${APP_NAME}"
APP_EXE="${APP_PATH}/${APP_NAME}.exe"
BUILD_DIR="$SCRIPT_DIR/build"
DIST_DIR="$SCRIPT_DIR/dist"

# ── 工具函数 ──────────────────────────────────────────────────────────────
info() { echo "[build] $*"; }
ok()   { echo "[build] OK $*"; }
warn() { echo "[build] WARN $*"; }
err()  { echo "[build] FAIL $*" >&2; }

# ── 帮助 ──────────────────────────────────────────────────────────────────
usage() {
  cat <<EOF
猫工坊 Windows 打包脚本

用法（在 Git Bash 中执行）:
  bash build_win.sh [build]   干净构建最新的 Windows 应用（默认）
  bash build_win.sh clean      删除 build/ 和 dist/，释放磁盘
  bash build_win.sh help       显示本帮助

前置条件:
  1. 使用 Windows 版 Python 创建虚拟环境: python -m venv venv-win
  2. 安装依赖: venv-win/Scripts/python.exe -m pip install -r requirements.txt pyinstaller pywebview
     （Windows 上 pywebview 会自动带上 pythonnet，即 WebView2 后端所需）
  3. 系统需具备 Microsoft Edge WebView2 运行时（Win11 自带；Win10 多数随 Edge 安装）

当前使用的解释器: $VENV_PY
（如需指定其他 virtualenv，可设置环境变量 VENV_PY=/path/to/python.exe）

产物: $APP_EXE
EOF
}

# ── 前置环境检查 ──────────────────────────────────────────────────────────
check_env() {
  case "$(uname -s)" in
    MINGW*|MSYS*|CYGWIN*) : ;;  # Git Bash / MSYS2 / Cygwin（预期环境）
    *) warn "当前 shell 环境为 $(uname -s)，非典型 Windows bash；仍按 Windows 流程继续" ;;
  esac

  [[ -x "$VENV_PY" ]] || {
    err "找不到 Windows venv 解释器: $VENV_PY"
    err "请先执行: python -m venv venv-win（Windows 版 Python），或用 VENV_PY 指定解释器"
    exit 1
  }
  "$VENV_PY" -c "import PyInstaller" >/dev/null 2>&1 \
    || { err "venv 中未安装 PyInstaller，可执行: $VENV_PY -m pip install pyinstaller"; exit 1; }
  # Windows 原生窗口依赖 pywebview 的 WinForms/EdgeChromium 后端（需要 pythonnet）
  "$VENV_PY" -c "import webview, clr" >/dev/null 2>&1 \
    || { err "venv 中缺少 pywebview 或 pythonnet(clr)，可执行: $VENV_PY -m pip install pywebview pythonnet"; exit 1; }
  [[ -f "$SPEC_FILE" ]] || { err "找不到打包配置: $SPEC_FILE"; exit 1; }
  [[ -f "$ICON_FILE" ]] || { err "找不到应用图标: $ICON_FILE"; exit 1; }
}

# ── 语法检查：编译 sources/ 下所有 .py，提前暴露语法错误 ─────────────────
syntax_check() {
  info "语法检查项目 Python 模块 ..."
  if ! "$VENV_PY" -m compileall -q "$SCRIPT_DIR/sources" >/dev/null 2>&1; then
    err "sources/ 下存在语法错误，已终止打包"
    "$VENV_PY" -m compileall -q "$SCRIPT_DIR/sources" 2>&1 | tail -5 || true
    exit 1
  fi
  ok "语法检查通过"
}

# ── 关闭正在运行的应用（避免占用 dist 内文件导致清理/覆盖失败）────────────
stop_running_app() {
  export APP_NAME
  local pids
  pids="$(powershell.exe -NoProfile -Command \
    '(Get-Process -Name $env:APP_NAME -ErrorAction SilentlyContinue).Id' \
    2>/dev/null | tr -d '\r' | sed '/^$/d' | tr '\n' ' ' || true)"
  if [[ -n "${pids// /}" ]]; then
    warn "检测到 ${APP_NAME}.exe 正在运行 (PID: ${pids})，先关闭 ..."
    powershell.exe -NoProfile -Command \
      'Get-Process -Name $env:APP_NAME -ErrorAction SilentlyContinue | Stop-Process -Force' \
      >/dev/null 2>&1 || true
    # 等待文件句柄释放（端口顺延与文件占用都在此之后才会解除）
    sleep 2
    ok "已关闭运行中的应用"
  fi
}

# ── 清理打包产物 ─────────────────────────────────────────────────────────
# 带重试的强制删除：Windows 上文件句柄释放可能有延迟（资源管理器预览、
# 杀毒软件扫描等），导致 rmdir 报 "Directory not empty"；重试若干次即可成功。
rm_retry() {
  local i
  local t
  for i in 1 2 3 4 5; do
    rm -rf "$@" 2>/dev/null || true
    local all_gone=1
    for t in "$@"; do [[ -e "$t" ]] && all_gone=0; done
    (( all_gone )) && return 0
    sleep 1
  done
  rm -rf "$@"  # 最后一次保留报错，让问题可见
}

do_clean() {
  if [[ -d "$BUILD_DIR" || -d "$DIST_DIR" ]]; then
    local size
    size="$(du -shc "$BUILD_DIR" "$DIST_DIR" 2>/dev/null | tail -1 | awk '{print $1}')"
    info "删除旧的打包产物 build/ dist/ ..."
    rm_retry "$BUILD_DIR" "$DIST_DIR"
    # 清理语法检查生成的缓存
    rm -rf "$SCRIPT_DIR/__pycache__"
    ok "已清理打包产物，释放空间约: ${size:-未知}"
  else
    info "无打包产物需要清理（build/、dist/ 不存在）"
  fi
}

# ── 构建 ─────────────────────────────────────────────────────────────────
do_build() {
  check_env
  syntax_check
  stop_running_app

  # 干净构建：删除 build/ 与 dist/，并配合 PyInstaller --clean 清空其缓存，
  # 从根本上杜绝旧产物/旧缓存残留，确保打进应用的都是最新代码与资源。
  info "清理旧构建产物 ..."
  rm_retry "$BUILD_DIR" "$DIST_DIR"

  info "开始打包（PyInstaller，Windows onedir）..."
  "$VENV_PY" -m PyInstaller "$SPEC_FILE" --noconfirm --clean

  if [[ ! -f "$APP_EXE" ]]; then
    err "打包失败：未生成 $APP_EXE"
    exit 1
  fi

  local size
  size="$(du -sh "$APP_PATH" | awk '{print $1}')"
  ok "打包成功: $APP_EXE ($size)"
  info "启动方式: 双击 ${APP_NAME}.exe，或执行 \"$APP_EXE\""
  info "Workspace 目录: %USERPROFILE%\\MaoGongFang（首次运行自动创建）"
  warn "首次启动若提示缺少 WebView2 运行时，请安装 Microsoft Edge WebView2 Runtime"
}

# ── 分发 ─────────────────────────────────────────────────────────────────
ACTION="${1:-build}"
case "$ACTION" in
  build) do_build ;;
  clean)
    check_env
    stop_running_app
    do_clean
    ;;
  help|-h|--help) usage ;;
  *)
    err "未知参数: $ACTION"
    echo
    usage
    exit 1
    ;;
esac
