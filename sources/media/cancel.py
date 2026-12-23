#!/usr/bin/env python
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
"""cancel.py — 统一的可取消媒体任务注册表（进程内，按会话隔离）

屏蔽 ComfyUI / DashScope（及未来其它提供方）的取消差异，对上层只暴露一致语义：

- 每个任务登记一个 cancel_token（threading.Event）+ 一个 provider 专属的
  ``on_cancel`` 回调（执行远程中断，必须幂等、自吞异常）；
- 各 client 的轮询循环每轮读取 token，置位即抛 :class:`TaskCancelled` 尽早退出；
- 外部取消（前端删气泡 / 停止本轮）置位 token 并触发 ``on_cancel``；
- 同一 ``<sid, kind>`` 同时只保留最新任务；旧任务被覆盖时其 token 也会被置位，
  让旧轮询尽快退出，避免「删了新任务、旧任务还在跑」。

``kind``: ``"image"`` | ``"video"``。未来 ComfyUI 生视频只需在其 client 内注册
一个 ``kind="video"`` 的任务，provider 差异封在各自的 ``on_cancel`` 回调里，
无需改动注册表与路由。
"""

import threading

_LOCK = threading.Lock()
_TASKS: dict[str, dict] = {}  # key = f"{sid}#{kind}"


class TaskCancelled(RuntimeError):
    """媒体任务被取消：轮询循环检测到 cancel_token 置位时抛出。"""


def _key(sid, kind) -> str:
    return f"{sid or ''}#{kind}"


def register(sid, kind, provider, on_cancel) -> threading.Event:
    """登记一个可取消任务，返回 cancel_token（threading.Event）。

    Args:
        sid: 会话 ID；为空时仍登记（键为 ``#kind``），但无法被按会话取消命中。
        kind: ``"image"`` 或 ``"video"``。
        provider: 提供方标识（``"comfyui"`` / ``"dashscope"`` ...），仅用于日志/返回。
        on_cancel: 无参回调，执行 provider 专属远程中断；必须幂等、自吞异常。

    同 ``<sid, kind>`` 已有旧任务时，先置位旧 token（让其轮询退出）再覆盖。
    """
    token = threading.Event()
    with _LOCK:
        old = _TASKS.get(_key(sid, kind))
        if old is not None:
            old["token"].set()
        _TASKS[_key(sid, kind)] = {
            "token": token,
            "provider": provider,
            "on_cancel": on_cancel,
            "sid": sid,
            "kind": kind,
        }
    return token


def cancel(sid, kind=None) -> list:
    """取消会话 ``sid`` 的媒体任务；``kind=None`` 时取消 image + video。

    对每个命中任务：置位 token、从注册表移除、调用其 ``on_cancel``。
    返回被取消任务的描述列表 ``[{"provider", "kind"}]``。幂等：无活动任务返回空。
    """
    prefix = f"{sid or ''}#"
    targets = []
    with _LOCK:
        keys = [
            k for k in list(_TASKS)
            if k.startswith(prefix) and (kind is None or k.endswith(f"#{kind}"))
        ]
        for k in keys:
            t = _TASKS.pop(k, None)
            if t is not None:
                targets.append(t)
    out = []
    for t in targets:
        t["token"].set()
        out.append({"provider": t["provider"], "kind": t["kind"]})
        try:
            t["on_cancel"]()
        except Exception:
            # on_cancel 约定自吞异常；这里再兜一层，保证注册表不被单个 provider 拖垮
            pass
    return out


def is_cancelled(token) -> bool:
    """token 为 None 或未置位 → False；已置位 → True。"""
    return token is not None and token.is_set()


def unregister(sid, kind, token) -> None:
    """任务结束（成功/失败/取消）后注销。

    仅当 ``token`` 仍匹配当前登记项才删除，避免「旧任务晚到的 finish 误删新任务」。
    """
    with _LOCK:
        cur = _TASKS.get(_key(sid, kind))
        if cur is not None and cur["token"] is token:
            _TASKS.pop(_key(sid, kind), None)


def active(sid=None, kind=None) -> list:
    """返回当前活动任务快照列表（诊断 / 前端判断用，不含 token 句柄）。"""
    with _LOCK:
        out = []
        for t in _TASKS.values():
            if sid is not None and t["sid"] != sid:
                continue
            if kind is not None and t["kind"] != kind:
                continue
            out.append({
                "sid": t["sid"], "kind": t["kind"],
                "provider": t["provider"],
                "cancelled": t["token"].is_set(),
            })
        return out
