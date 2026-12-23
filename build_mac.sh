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
# 猫工坊 — macOS .app 统一打包脚本
#
# 以后生成 .app 一律通过本脚本，确保每次打包进 app 的都是最新代码。
#
# 用法:
#   ./build_mac.sh            # 同 build：干净构建最新 .app
#   ./build_mac.sh build      # 语法检查 → 关闭运行中的 app → 清理旧产物 → 重新打包
#   ./build_mac.sh clean      # 删除 build/ 和 dist/（清理打包产物，节省磁盘，便于备份项目）
#   ./build_mac.sh help       # 显示帮助
#
# 产物: dist/猫工坊.app

set -euo pipefail

# ── 路径配置 ──────────────────────────────────────────────────────────────
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$SCRIPT_DIR"

VENV_PY="$SCRIPT_DIR/venv/bin/python"
SPEC_FILE="$SCRIPT_DIR/launcher.spec"
APP_NAME="猫工坊"
APP_PATH="dist/${APP_NAME}.app"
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
猫工坊 打包脚本

用法:
  ./build_mac.sh [build]   干净构建最新的 .app（默认）
  ./build_mac.sh clean     删除 build/ 和 dist/，释放磁盘
  ./build_mac.sh help      显示本帮助

产物: $APP_PATH
EOF
}

# ── 前置环境检查 ──────────────────────────────────────────────────────────
check_env() {
  if [[ "$(uname -s)" != "Darwin" ]]; then
    err "本脚本仅用于 macOS（当前系统: $(uname -s)）"
    exit 1
  fi
  [[ -x "$VENV_PY" ]] || { err "找不到 venv 解释器: $VENV_PY"; exit 1; }
  "$VENV_PY" -c "import PyInstaller" >/dev/null 2>&1 \
    || { err "venv 中未安装 PyInstaller，可执行: $VENV_PY -m pip install pyinstaller"; exit 1; }
  [[ -f "$SPEC_FILE" ]] || { err "找不到打包配置: $SPEC_FILE"; exit 1; }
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

# ── 关闭正在运行的 app（避免占用 dist 内文件导致清理/覆盖失败）────────────
stop_running_app() {
  local pids
  pids="$(ps -eo pid,command | grep "${APP_NAME}.app/" | grep -v grep | awk '{print $1}' || true)"
  if [[ -n "$pids" ]]; then
    warn "检测到 ${APP_NAME}.app 正在运行 (PID: $(echo "$pids" | tr '\n' ' '))，先关闭 ..."
    for pid in $pids; do kill -9 "$pid" 2>/dev/null || true; done
    # 等待端口/文件句柄释放（find_free_port 重启时可能顺延，故多等一会）
    sleep 3
    ok "已关闭运行中的 app"
  fi
}

# ── 清理打包产物 ─────────────────────────────────────────────────────────
# 带重试的强制删除：macOS 上 Finder/Spotlight 可能在删除瞬间写入
# .DS_Store，导致 rmdir 报 "Directory not empty"；重试若干次即可成功。
rm_retry() {
  local i
  for i in 1 2 3 4 5; do
    rm -rf "$@" 2>/dev/null || true
    local all_gone=1
    local t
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

# ── macOS 26+ 窗口外观：抬高主可执行文件 SDK 版本以启用 Liquid Glass ──────
# macOS 26 起，系统依据主可执行文件 LC_BUILD_VERSION 里的 SDK 版本决定是否启用
# Liquid Glass 窗口外观。PyInstaller 会把该 SDK 主动降回 Python 运行时的版本
# （当前 12.1），导致打包版沿用旧式窗口控件；这里在签名前用 vtool 改写为 26.0
# 并重新 ad-hoc 签名。源码模式（run.sh）不经过本步骤，仍是旧式外观。
LIQUID_GLASS_SDK="26.0"

patch_macos_sdk() {
  local exe="$APP_PATH/Contents/MacOS/${APP_NAME}"
  if [[ ! -f "$exe" ]]; then
    warn "未找到主可执行文件，跳过 SDK 改写: $exe"
    return 0
  fi
  if ! command -v vtool >/dev/null 2>&1; then
    warn "未找到 vtool（需 Xcode Command Line Tools），跳过 SDK 改写，窗口保持旧式外观"
    return 0
  fi

  local current_sdk minos major tmp
  current_sdk="$(vtool -show-build "$exe" 2>/dev/null | awk '/^ *sdk /{print $2; exit}')"
  if [[ -z "$current_sdk" ]]; then
    warn "无法读取主可执行文件 SDK 版本，跳过改写"
    return 0
  fi
  # 已是 26 及以上（未来 PyInstaller/Python 自带新 SDK）则无需改写。
  major="${current_sdk%%.*}"
  if [[ "$major" =~ ^[0-9]+$ ]] && (( major >= 26 )); then
    ok "主可执行文件 SDK 已是 ${current_sdk}，无需改写"
    return 0
  fi

  minos="$(vtool -show-build "$exe" 2>/dev/null | awk '/^ *minos /{print $2; exit}')"
  minos="${minos:-11.0}"
  tmp="${exe}.sdk.tmp"
  info "改写主可执行文件 SDK ($current_sdk -> $LIQUID_GLASS_SDK) 以启用 Liquid Glass ..."
  if ! vtool -set-build-version macos "$minos" "$LIQUID_GLASS_SDK" \
      -output "$tmp" "$exe" >/dev/null 2>&1; then
    rm -f "$tmp"
    warn "vtool 改写失败，窗口保持旧式外观"
    return 0
  fi
  chmod 755 "$tmp"
  mv "$tmp" "$exe"
  if ! codesign --force --deep --sign - "$APP_PATH" >/dev/null 2>&1 \
      || ! codesign --verify "$APP_PATH" >/dev/null 2>&1; then
    err "SDK 改写后重签名失败"
    return 1
  fi
  ok "已启用 Liquid Glass 窗口外观（SDK ${LIQUID_GLASS_SDK}）"
}

# ── 构建 ─────────────────────────────────────────────────────────────────
do_build() {
  check_env
  syntax_check
  stop_running_app

  # 干净构建：删除 build/ 与 dist/，并配合 PyInstaller --clean 清空其缓存，
  # 从根本上杜绝旧产物/旧缓存残留，确保打进 app 的都是最新代码与资源。
  info "清理旧构建产物 ..."
  rm_retry "$BUILD_DIR" "$DIST_DIR"

  info "开始打包（PyInstaller，目标 arm64）..."
  "$VENV_PY" -m PyInstaller "$SPEC_FILE" --noconfirm --clean

  if [[ ! -d "$APP_PATH" ]]; then
    err "打包失败：未生成 $APP_PATH"
    exit 1
  fi

  local size
  size="$(du -sh "$APP_PATH" | awk '{print $1}')"
  ok "打包成功: $APP_PATH ($size)"

  patch_macos_sdk || exit 1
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
