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
"""progress.py — 图像生成进度注册表

复用 sources/video/progress.py 的注册表实现，用 `<session_id>#image` 作为隔离键，
避免与视频任务互相覆盖。图像任务额外提供 percent / queue 字段：
- percent 为整数时为实时百分比；为 None 表示不定态（进度环旋转 + 秒数）；
- queue 为 ComfyUI 队列剩余数量。
"""

from sources.video import progress as _base


def _key(session_id) -> str:
    return f"{session_id or ''}#image"


def begin(session_id, tool, model):
    """登记一次图像任务并覆盖该会话旧任务，返回 job_id。"""
    job_id = _base.begin(_key(session_id), tool, model)
    _base.update(job_id, stage="queued", percent=_base.CLEAR, queue=_base.CLEAR)
    return job_id


def update(job_id, **fields):
    """更新进度字段；percent=None 表示回到不定态。"""
    if "percent" in fields and fields["percent"] is None:
        fields["percent"] = _base.CLEAR
    _base.update(job_id, **fields)


def finish(job_id):
    """结束并移除任务。"""
    _base.finish(job_id)


def snapshot(session_id):
    """读取当前图像任务快照；无任务返回 {"active": False}。"""
    return _base.snapshot(_key(session_id))
