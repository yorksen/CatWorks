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
"""webui.app — 服务启动入口（gui_main.main()）。"""

import argparse
import sys
import threading
import traceback

from http.server import ThreadingHTTPServer

from sources.core import app_config
from sources.core import app_core

from .handler import Handler
from .network import _lan_ip, _server_serve_loop
from .uploads import cleanup_stale_artifacts_async
from .version import APP_VERSION


def _install_excepthooks():
    """捕获主线程与子线程的未处理异常，打印到 stderr 供排查（避免进程静默崩溃）。"""
    def _on_exc(args):
        sys.stderr.write("[未捕获异常] " + "".join(
            traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback)))
        sys.stderr.flush()
    if hasattr(threading, "excepthook"):
        threading.excepthook = _on_exc

    def _on_sys_exc(exc_type, exc_value, exc_tb):
        sys.stderr.write("[未捕获异常] " + "".join(
            traceback.format_exception(exc_type, exc_value, exc_tb)))
        sys.stderr.flush()
    sys.excepthook = _on_sys_exc


def _ensure_index_db():
    """索引库缺失时自动创建空库（首次启动或知识库被清空后无需手动跑流水线）。"""
    if app_core.DB_PATH.exists():
        return
    from sources.kb import build_index_db as _idx
    for d in (_idx.SOURCE_DIR, _idx.ENTITY_DIR, _idx.CONCEPT_DIR):
        d.mkdir(parents=True, exist_ok=True)
    _idx.build_index()
    print(f"[启动] 未找到索引数据库，已自动创建空索引库: {app_core.DB_PATH}")


def main():
    _install_excepthooks()
    # 清理上次进程被强杀时遗留的解析临时目录与 .part 半成品（后台执行，不阻塞启动）
    cleanup_stale_artifacts_async()
    # 对账：上一进程异常退出时残留为 running 的任务运行，落为终态 stopped，
    # 避免白板永远卡在「执行中」并挡住本会话后续的新请求；失败不阻断启动
    try:
        from sources.tasks import board as _task_board
        _fixed = _task_board.reconcile_orphaned_runs()
        if _fixed:
            print(f"[启动对账] 已清理 {len(_fixed)} 个残留为执行中的任务运行："
                  + "、".join(f"{s}/{r}" for s, r in _fixed[:10]))
    except Exception as _e:
        sys.stderr.write(f"[启动对账失败] 不影响启动：{_e}\n")
    if not app_core.get_dashscope_key():
        raise SystemExit("未配置 DashScope API Key，请在设置页填写或设置 DASHSCOPE_API_KEY 环境变量。")
    try:
        _ensure_index_db()
    except SystemExit:
        raise
    except Exception as _e:
        raise SystemExit(f"索引数据库缺失且自动创建失败: {app_core.DB_PATH}\n{_e}")

    parser = argparse.ArgumentParser(description="猫工坊")
    parser.add_argument("--port", type=int, default=50051, help="服务端口")
    args = parser.parse_args()

    # 初始监听地址由配置 expose_network 决定（默认仅本机）
    expose = bool(app_config.get("expose_network"))
    host = "0.0.0.0" if expose else "127.0.0.1"
    server = ThreadingHTTPServer((host, args.port), Handler)
    print(f"猫工坊 {APP_VERSION} 已启动: http://localhost:{args.port}")
    if expose:
        print(f"已暴露到网络，局域网访问: http://{_lan_ip()}:{args.port}")
    print(f"监听地址: {host}:{args.port}")
    print(f"数据库: {app_core.DB_PATH}")
    print("按 Ctrl+C 停止")
    # 首次启动（无模型列表缓存）时后台自动从 DashScope 获取一次，供设置页下拉初始化
    app_core.auto_refresh_model_lists_on_startup()
    try:
        _server_serve_loop(server, args.port, Handler)
    except KeyboardInterrupt:
        print("\n服务已停止")
