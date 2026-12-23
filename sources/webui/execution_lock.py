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
"""execution_lock.py — 按 session_id 隔离的进程内原子执行权。

普通发送、队列自动发送与强行插入在真正启动前都必须取得同一执行权；
已占用时调用方返回 409，避免同一会话并发执行导致白板与工具证据串线。
"""

import threading

_lock = threading.Lock()
_owners = {}  # session_id -> True


def is_locked(session_id: str) -> bool:
    if not session_id:
        return False
    with _lock:
        return session_id in _owners


def try_acquire(session_id: str) -> bool:
    """尝试取得执行权；无会话 ID 时视为无需加锁。"""
    if not session_id:
        return True
    with _lock:
        if session_id in _owners:
            return False
        _owners[session_id] = True
        return True


def release(session_id: str) -> None:
    if not session_id:
        return
    with _lock:
        _owners.pop(session_id, None)


def reset():
    """测试用：清空全部执行权。"""
    with _lock:
        _owners.clear()
