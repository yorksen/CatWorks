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
# 猫工坊 — 启停脚本（macOS / Linux）
# 用法: ./run.sh [start|stop|restart|status] [--port PORT]

set -euo pipefail

# ── 路径配置 ──────────────────────────────────────────────────────────────
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
APP_DIR="$SCRIPT_DIR"
PY_SCRIPT="$APP_DIR/sources/entry/gui_main.py"
VENV_PY="$APP_DIR/venv/bin/python"
PID_FILE="$APP_DIR/.gui_main.pid"
LOG_DIR="$APP_DIR/logs"
LOG_FILE="$LOG_DIR/gui_main.log"
DEFAULT_PORT=50051

# ── 解析参数 ──────────────────────────────────────────────────────────────
ACTION="start"
PORT="$DEFAULT_PORT"
while [[ $# -gt 0 ]]; do
  case "$1" in
    start|stop|restart|status) ACTION="$1"; shift ;;
    --port) PORT="$2"; shift 2 ;;
    -p) PORT="$2"; shift 2 ;;
    *) echo "未知参数: $1"; exit 1 ;;
  esac
done

# ── 工具函数 ──────────────────────────────────────────────────────────────
info()  { echo "[run] $*"; }
ok()    { echo "[run] OK $*"; }
warn()  { echo "[run]  $*"; }
err()   { echo "[run] FAIL $*"; }

pid_alive() {
  [[ -f "$PID_FILE" ]] || return 1
  local pid; pid=$(cat "$PID_FILE" 2>/dev/null || true)
  [[ -n "$pid" ]] && kill -0 "$pid" 2>/dev/null
}

port_in_use() {
  # macOS: lsof -iTCP:PORT -sTCP:LISTEN -P -n；Linux 兼容
  lsof -iTCP:"$1" -sTCP:LISTEN -P -n >/dev/null 2>&1
}

# ── 动作: start ───────────────────────────────────────────────────────────
do_start() {
  # 1. 前置检查
  [[ -f "$PY_SCRIPT" ]] || { err "找不到 gui_main.py: $PY_SCRIPT"; exit 1; }
  [[ -x "$VENV_PY" ]] || { err "找不到 venv 解释器: $VENV_PY"; exit 1; }

  # 2. 检查已有实例
  if pid_alive; then
    local pid; pid=$(cat "$PID_FILE")
    warn "服务已在运行 (PID=$pid, 端口=$PORT)"
    exit 0
  fi

  # 3. 检查端口占用
  if port_in_use "$PORT"; then
    warn "端口 $PORT 已被占用，尝试停止旧进程..."
    local old_pid; old_pid=$(lsof -t -iTCP:"$PORT" -sTCP:LISTEN 2>/dev/null | head -1 || true)
    if [[ -n "$old_pid" ]]; then
      kill "$old_pid" 2>/dev/null && sleep 1 || true
      kill -9 "$old_pid" 2>/dev/null || true
      sleep 1
    fi
    if port_in_use "$PORT"; then
      err "端口 $PORT 仍被占用，请手动处理"
      exit 1
    fi
    ok "端口已释放"
  fi

  # 4. 清理过期 PID 文件
  rm -f "$PID_FILE"

  # 5. 启动
  info "启动 猫工坊 (端口=$PORT) ..."
  mkdir -p "$LOG_DIR"
  cd "$APP_DIR"
  nohup "$VENV_PY" -u "$PY_SCRIPT" --port "$PORT" > "$LOG_FILE" 2>&1 &
  local pid=$!
  echo "$pid" > "$PID_FILE"

  # 6. 等待就绪
  for i in {1..10}; do
    sleep 1
    if curl -s -o /dev/null -w '%{http_code}' "http://localhost:$PORT/" 2>/dev/null | grep -qE '^[0-9]+$'; then
      ok "启动成功 — PID=$pid, 端口=$PORT"
      info "访问地址: http://localhost:$PORT/"
      info "日志文件: $LOG_FILE"
      return 0
    fi
  done

  warn "服务启动中，但 10 秒内未就绪 — 检查日志: $LOG_FILE"
  return 1
}

# ── 动作: stop ────────────────────────────────────────────────────────────
do_stop() {
  if ! pid_alive; then
    if [[ -f "$PID_FILE" ]]; then
      warn "PID 文件存在但进程已死，清理 $PID_FILE"
      rm -f "$PID_FILE"
    else
      info "服务未在运行"
    fi
    # 注意：用 return 而非 exit，否则 restart 调用时会直接终止整个脚本，
    # 导致后续 do_start 不执行（服务未运行时 restart 将无法拉起服务）
    return 0
  fi

  local pid; pid=$(cat "$PID_FILE")
  info "停止服务 (PID=$pid) ..."

  # 优雅终止
  kill "$pid" 2>/dev/null || true
  for i in {1..10}; do
    if ! kill -0 "$pid" 2>/dev/null; then
      ok "已停止"
      rm -f "$PID_FILE"
      return 0
    fi
    sleep 1
  done

  # 强制终止
  warn "进程未响应 SIGTERM，发送 SIGKILL"
  kill -9 "$pid" 2>/dev/null || true
  sleep 1
  if kill -0 "$pid" 2>/dev/null; then
    err "无法终止进程 $pid，请手动 kill -9"
    exit 1
  fi
  ok "已强制停止"
  rm -f "$PID_FILE"
}

# ── 动作: restart ──────────────────────────────────────────────────────────
do_restart() {
  do_stop
  sleep 1
  do_start
}

# ── 动作: status ──────────────────────────────────────────────────────────
do_status() {
  local pid_text="未运行"
  local port_text="未监听"

  if pid_alive; then
    local pid; pid=$(cat "$PID_FILE")
    pid_text="运行中 (PID=$pid)"
  elif [[ -f "$PID_FILE" ]]; then
    pid_text="PID 文件残留 (进程已死)"
  fi

  if port_in_use "$PORT"; then
    port_text="监听中 (端口 $PORT)"
  fi

  echo "──────────────────────────────"
  echo "  猫工坊 状态"
  echo "──────────────────────────────"
  echo "  PID:    $pid_text"
  echo "  端口:   $port_text"
  echo "  目录:   $APP_DIR"
  echo "  日志:   $LOG_FILE"
  echo "──────────────────────────────"
}

# ── 分发 ──────────────────────────────────────────────────────────────────
case "$ACTION" in
  start)   do_start   ;;
  stop)    do_stop    ;;
  restart) do_restart ;;
  status)  do_status  ;;
  *)       echo "用法: $0 [start|stop|restart|status] [--port PORT]"; exit 1 ;;
esac
