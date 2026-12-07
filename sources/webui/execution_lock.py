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
