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
"""webui.completion_notifications — 顶层问答终态的提示音与原生通知调度。"""

import re
import threading

from .uiprefs import load_session_prefs

_notification_service = None
_service_lock = threading.Lock()
_sent_keys = set()

# 终态 → (提示音, 通知标题)。部分完成与未完成同属需要回看的结果，播放失败音。
_RUN_OUTCOMES = {
    "completed": ("success", "任务已完成"),
    "completed_with_errors": ("failure", "任务已结束（部分完成）"),
    "failed": ("failure", "任务已结束（未完成）"),
    "blocked": ("failure", "任务已结束（未完成）"),
}


def set_notification_service(service):
    """由桌面入口注册原生服务；纯 Web 不调用，只播放提示音。"""
    global _notification_service
    with _service_lock:
        if service is not _notification_service:
            _sent_keys.clear()
        _notification_service = service


def build_task_summary(request, attachments=None):
    """从原始用户请求生成单行、最多 80 字符的任务简介。"""
    summary = re.sub(r"\s+", " ", str(request or "")).strip()
    if not summary:
        names = []
        for item in attachments or []:
            name = item.get("name") if isinstance(item, dict) else item
            name = str(name or "").strip()
            if name:
                names.append(name)
            if len(names) == 3:
                break
        summary = "处理附件：" + "、".join(names) if names else "未命名任务"
    if len(summary) > 80:
        summary = summary[:79] + "…"
    return summary


def _outcome(event, turn_events):
    """返回 (去重键前缀, (提示音, 标题))；非通知终态返回 ("", None)。"""
    run_id = str(event.get("task_run_id") or "").strip()
    if run_id:
        outcome = _RUN_OUTCOMES.get(str(event.get("task_run_status") or ""))
        return run_id, outcome
    if event.get("awaiting_user"):
        # 普通聊天里模型提出待答复问题时本轮收尾在等用户答复，不算任务完成
        return "", None
    if event.get("task_run_status") in ("waiting_for_user", "stopped"):
        return "", None
    failed = any(isinstance(ev, dict) and ev.get("type") == "error"
                 for ev in turn_events or [])
    return "", ("failure", "任务处理失败") if failed else ("success", "任务已完成")


def _send(service, title, body, key):
    try:
        service.notify(title=title, body=body, key=key)
    except Exception as e:
        print(f"[完成通知] 发送失败：{type(e).__name__}: {e}", flush=True)


def dispatch_done(session_id, event, request, attachments, turn_id, turn_events):
    """在真实 done 后按所属会话最新偏好决定提醒方式。

    返回 "success" / "failure" 表示应播放对应提示音，None 表示不提醒。
    注册了原生服务的桌面壳同时异步发送一条系统通知；纯 Web 只返回提示音。
    任务恢复时，request 由调用方取自白板中的原始请求，不是确认答案。
    """
    if not session_id or not isinstance(event, dict) or event.get("type") != "done":
        return None
    run_id, outcome = _outcome(event, turn_events)
    if not outcome:
        return None
    key = run_id or str(turn_id or "").strip()
    if not key:
        return None
    try:
        enabled = load_session_prefs(session_id).get("completionNotify") is True
    except Exception as e:
        print(f"[完成通知] 读取会话偏好失败：{type(e).__name__}: {e}", flush=True)
        return None
    if not enabled:
        return None

    tone, title = outcome
    with _service_lock:
        if key in _sent_keys:
            return None
        _sent_keys.add(key)
        service = _notification_service
    if service is None:
        return tone

    body = "任务简介：" + build_task_summary(request, attachments)
    try:
        threading.Thread(
            target=_send, args=(service, title, body, key), daemon=True,
            name="completion-notify-" + key[:16]).start()
    except Exception as e:
        print(f"[完成通知] 启动发送线程失败：{type(e).__name__}: {e}", flush=True)
    return tone
