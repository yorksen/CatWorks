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
"""progress.py — 视频生成进度注册表（进程内、按会话隔离）

LangGraph 工具执行期间事件流被阻塞，无法向 SSE 插入中间事件，因此采用
「工具写注册表 + 前端 500ms 轮询」的方案：注册表只存进度数字，不存文件字节，
不参与持久化；同一会话同时只保留最新一个任务。
"""

import threading
import time
import uuid

_LOCK = threading.Lock()
_JOBS = {}
# 残留任务的最长保留时间（秒）：超过后读取时顺带清理
_MAX_AGE = 3600


# 显式清空哨兵：update(job_id, percent=CLEAR) 把字段置回 None
CLEAR = object()


def begin(session_id, tool, model):
    """登记一次新任务并覆盖该会话旧任务，返回 job_id。"""
    sid = str(session_id or "")
    job_id = uuid.uuid4().hex
    now = int(time.time())
    with _LOCK:
        _JOBS[sid] = {
            "job_id": job_id,
            "tool": tool,
            "model": model,
            "stage": "submitting",
            "task_status": "",
            "elapsed": 0,
            "began_at": now,
            "download_received": 0,
            "download_total": 0,
            "updated_at": now,
        }
    return job_id


def update(job_id, **fields):
    """更新任务字段；job_id 已不存在（被新任务覆盖或已结束时）静默忽略。

    普通值写为 None 会被忽略；显式传 CLEAR 表示把字段重置为 None
    （图像进度用它把百分比退回不定态，视频调用不受影响）。
    """
    with _LOCK:
        for job in _JOBS.values():
            if job.get("job_id") != job_id:
                continue
            for k, v in fields.items():
                if v is CLEAR:
                    job[k] = None
                elif v is not None:
                    job[k] = v
            job["updated_at"] = int(time.time())
            return


def finish(job_id):
    """结束任务并移除；不存在时静默忽略。"""
    with _LOCK:
        for sid, job in list(_JOBS.items()):
            if job.get("job_id") == job_id:
                _JOBS.pop(sid, None)
                return


def snapshot(session_id):
    """读取会话当前任务快照；无任务或已过期返回 {"active": False}。

    关键：elapsed 在每次读取时按 began_at 实时推进，而不是依赖工具端回调写值。
    这样即使 DashScope 轮询间隔拉长到 10 秒、工具端沉默期间，前端也能拿到递增的秒数，
    避免视频生成"已用时"卡住不动的 bug。
    """
    sid = str(session_id or "")
    now = int(time.time())
    with _LOCK:
        job = _JOBS.get(sid)
        ts = job.get("updated_at") if job else None
        if job and now - int(now if ts is None else ts) > _MAX_AGE:
            _JOBS.pop(sid, None)
            job = None
        if not job:
            return {"active": False}
        out = {k: v for k, v in job.items() if k != "job_id"}
        # elapsed 实时推进：取 max(工具端写入值, 当前时间 - began_at)
        began = int(job.get("began_at") or 0)
        wall = now - began if began else 0
        out["elapsed"] = max(int(job.get("elapsed") or 0), wall)
        out["active"] = True
        return out
