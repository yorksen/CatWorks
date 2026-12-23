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
"""webui.network — HTTP 服务监听管理（地址热切换 / 局域网 IP）"""

import socket
import threading
from http.server import ThreadingHTTPServer

# ============================== 运行时服务管理：支持监听地址热切换（127.0.0.1 与 0.0.0.0） ==============================

# ---------- 运行时服务管理：支持监听地址热切换（127.0.0.1 与 0.0.0.0） ----------
# main 线程在 _server_serve_loop 中循环 serve_forever；切换时由定时器线程调用
# old.shutdown()，循环线程关闭旧 socket、按 pending_host 绑定新 socket 后继续服务。
_server_lock = threading.RLock()
_server_state = {"server": None, "port": 50051, "pending_host": None}


def _lan_ip() -> str:
    """获取本机在局域网中的 IPv4（UDP connect 不会真正发包），失败回退 127.0.0.1。"""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))
        return s.getsockname()[0]
    except Exception:
        return "127.0.0.1"
    finally:
        s.close()


def _rebind_server(host: str):
    """切换 HTTP 服务监听地址。必须在非 serve 线程中调用（此处由定时器线程触发）。"""
    with _server_lock:
        old = _server_state.get("server")
        if old is None:
            return
        _server_state["pending_host"] = host
    # shutdown() 阻塞至 serve_forever 循环退出；随后循环线程读取 pending_host 完成重绑
    old.shutdown()


def _schedule_rebind(host: str, delay: float = 0.6):
    """延迟触发重绑定，确保触发切换的那个 HTTP 响应先完整送达客户端。"""
    t = threading.Timer(delay, _rebind_server, args=(host,))
    t.daemon = True
    t.start()


def _server_serve_loop(initial_server, port: int, handler_cls):
    """main 线程入口：持续服务；收到重绑定请求后换 socket 继续，否则退出。"""
    server = initial_server
    with _server_lock:
        _server_state["port"] = port
    while True:
        with _server_lock:
            _server_state["server"] = server
        server.serve_forever()
        with _server_lock:
            pending = _server_state.pop("pending_host", None)
        try:
            server.server_close()
        except Exception:
            pass
        if pending is None:
            break
        try:
            server = ThreadingHTTPServer((pending, port), handler_cls)
            print(f"[网络] 监听地址已切换：{pending}:{port}")
        except OSError as e:
            print(f"[网络] 切换监听地址失败（{pending}:{port}）：{e}；服务已停止。")
            break
