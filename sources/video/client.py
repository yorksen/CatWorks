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
"""client.py — DashScope 视频生成协议适配（异步提交 + 轮询）

职责单一：把 DashScope 的 HTTP 细节（提交载荷、轮询节奏、状态与错误翻译）
封装成 generate_video()，供 video/tools.py 调用；不负责本地参数校验与落盘。

约定：
  - 提交阶段超时由调用方配置（默认 600 秒）；轮询响应等待 30 秒；
  - 提交非幂等：网络异常不重试，避免重复任务与重复扣费；
  - 轮询幂等：网络异常重试 1 次（间隔 2 秒）；
  - 不共享模块级 requests.Session，跨线程安全。
"""

import time

from sources.agents.agent_context import _should_stop
from sources.media import cancel as _media_cancel

_API_BASE = "https://dashscope.aliyuncs.com/api/v1"
_SUBMIT_URL = _API_BASE + "/services/aigc/video-generation/video-synthesis"
_TASK_URL = _API_BASE + "/tasks/{task_id}"
_CANCEL_URL = _API_BASE + "/tasks/{task_id}/cancel"

_THROTTLE_HINTS = ("429", "throttl", "rate limit", "too many requests")


class VideoGenError(RuntimeError):
    """视频生成失败（服务端返回错误、超时或协议异常）。"""


def _headers(api_key, async_submit=False):
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    if async_submit:
        headers["X-DashScope-Async"] = "enable"
    return headers


def _error_text(resp):
    """把 DashScope 错误响应翻译为中文说明。"""
    code, message = "", ""
    try:
        data = resp.json()
        code = str(data.get("code") or data.get("request_id") or "")
        message = str(data.get("message") or "")
    except Exception:
        message = (resp.text or "").strip()[:300]
    blob = f"{code} {message}".lower()
    if resp.status_code == 429 or any(h in blob for h in _THROTTLE_HINTS):
        return "请求过于频繁（视频模型有并发/频率限制），请稍后重试"
    detail = message or (resp.text or "").strip()[:300] or "服务端未返回错误详情"
    if code:
        return f"{code}: {detail}"
    return detail


def _build_payload(prompt, profile, model, duration, resolution, ratio,
                   first_frame, last_frame, references, audio_url,
                   source_video=None):
    """按模型家族组装提交载荷：wan3.0 用 media 数组，其余用顶层字段。"""
    use_media = (model or "").lower().startswith("wan3.0")
    inp = {"prompt": prompt}
    params = {"prompt_extend": True, "watermark": False}
    if duration:
        params["duration"] = duration
    if resolution:
        params["resolution"] = resolution
    # 首帧 / 首尾帧模式画幅由首帧决定，不发送 ratio
    if ratio and not (first_frame or last_frame):
        params["ratio"] = ratio
    if use_media:
        media = []
        if first_frame:
            media.append({"type": "first_frame", "url": first_frame})
        if last_frame:
            media.append({"type": "last_frame", "url": last_frame})
        for ref in references or []:
            media.append({"type": "reference_image", "url": ref})
        if source_video:
            media.append({"type": "reference_video", "url": source_video})
        if audio_url:
            media.append({"type": "reference_audio", "url": audio_url})
        if media:
            inp["media"] = media
    else:
        if first_frame:
            inp["first_frame_url"] = first_frame
        if last_frame:
            inp["last_frame_url"] = last_frame
        # 非 wan3.0 模型无参考图 / 音频能力（工具侧已拦截），这里不发送
    return {"model": model, "input": inp, "parameters": params}


def _extract_video_url(output):
    """兼容三种成功结构，取出视频下载地址。"""
    output = output or {}
    url = output.get("video_url")
    if url:
        return url
    results = output.get("results") or []
    if results and isinstance(results[0], dict):
        url = results[0].get("url") or results[0].get("video_url")
        if url:
            return url
    choices = output.get("choices") or []
    if choices and isinstance(choices[0], dict):
        content = (choices[0].get("message") or {}).get("content") or []
        for item in content:
            if isinstance(item, dict) and item.get("video"):
                return item["video"]
            if isinstance(item, dict) and item.get("video_url"):
                return item["video_url"]
    return ""


def cancel_task(api_key, task_id) -> None:
    """请求 DashScope 取消视频异步任务（POST /tasks/{task_id}/cancel）。

    与图像同理：DashScope 仅能取消 PENDING 任务；RUNNING 时由本地 cancel_token
    兜底停止等待。幂等、失败静默（取消路径不抛异常）。
    """
    if not (api_key or "").strip() or not (task_id or "").strip():
        return
    import requests
    try:
        requests.post(_CANCEL_URL.format(task_id=task_id),
                      headers=_headers(api_key), timeout=(10, 30))
    except Exception:
        pass


def generate_video(prompt, *, model, profile, api_key, duration=0, resolution="",
                   ratio="", first_frame=None, last_frame=None, references=None,
                   audio_url="", source_video=None, timeout=1800,
                   submit_timeout=600, on_progress=None, sid=None):
    """提交并等待视频生成任务成功，返回 {"task_id", "video_url", "elapsed"}。

    source_video 为视频编辑 / 延长的输入视频地址（wan3.0 的 reference_video）。
    timeout 只约束「提交 → 任务成功」的轮询，不含下载耗时。
    submit_timeout 约束提交阶段 HTTP 超时（连接 + 读取），参考图多、payload 大时
    需适当调大，默认 600 秒。
    sid 为会话 ID：传入后任务可被 sources.media.cancel 按会话取消（删气泡 / 停止
    本轮时触发）；provider 差异封在 on_cancel 回调里，未来 ComfyUI 生视频只需在
    其 client 注册 kind="video" 的任务即可复用同一套取消入口，无需改路由。
    """
    import requests

    payload = _build_payload(prompt, profile, model, duration, resolution, ratio,
                             first_frame, last_frame, references, audio_url,
                             source_video)
    # 注册可取消任务：提交后把 task_id 写入 holder，on_cancel 据此远程取消。
    task_holder = {"task_id": None}
    cancel_token = _media_cancel.register(
        sid, "video", "dashscope",
        lambda: cancel_task(api_key, task_holder["task_id"]))
    if on_progress:
        on_progress(stage="submitting", elapsed=0)
    try:
        try:
            resp = requests.post(_SUBMIT_URL, json=payload,
                                 headers=_headers(api_key, async_submit=True),
                                 timeout=(submit_timeout, submit_timeout))
        except Exception as e:
            raise VideoGenError(f"提交视频生成任务时网络异常：{type(e).__name__}: {e}")
        if resp.status_code >= 400:
            raise VideoGenError(_error_text(resp))
        try:
            data = resp.json()
        except Exception:
            raise VideoGenError("提交视频生成任务失败：服务端返回不是合法 JSON。")
        task_id = str((data.get("output") or {}).get("task_id") or "")
        if not task_id:
            raise VideoGenError("提交视频生成任务失败：服务端未返回 task_id。")
        task_holder["task_id"] = task_id

        started = time.time()
        network_failures = 0
        while True:
            # 轮询间隙响应取消信号：用户删气泡 / 停止本轮时立即退出，不必等满整段轮询
            if _media_cancel.is_cancelled(cancel_token) or _should_stop():
                cancel_task(api_key, task_id)
                raise VideoGenError("视频生成任务已取消（用户删除了该任务）。")
            elapsed = int(time.time() - started)
            if elapsed >= timeout:
                raise VideoGenError(
                    f"视频生成超时（已超过设置的最大等待时间 {max(1, int(timeout // 60))} 分钟），"
                    "可在「设置 → 视频生成模型」调大等待时间后重试。")
            try:
                poll = requests.get(_TASK_URL.format(task_id=task_id),
                                    headers=_headers(api_key), timeout=(60, 30))
                poll.raise_for_status()
                body = poll.json()
            except Exception as e:
                network_failures += 1
                if network_failures <= 1:
                    time.sleep(2)
                    continue
                raise VideoGenError(f"查询视频任务状态时网络异常：{type(e).__name__}: {e}")
            network_failures = 0
            output = body.get("output") or {}
            state = str(output.get("task_status") or body.get("task_status") or "").upper()
            if state == "SUCCEEDED":
                url = _extract_video_url(output)
                if not url:
                    raise VideoGenError("视频生成成功，但服务端未返回视频地址。")
                return {"task_id": task_id, "video_url": url, "elapsed": int(time.time() - started)}
            if state in ("FAILED", "CANCELED", "UNKNOWN", "CANCELLED"):
                code = str(output.get("code") or body.get("code") or "")
                message = str(output.get("message") or body.get("message") or "")
                detail = f"{code}: {message}" if code else (message or f"任务状态 {state}")
                raise VideoGenError(f"视频生成失败（{state}）：{detail}")
            if on_progress:
                on_progress(stage="polling", task_status=state or "PENDING", elapsed=elapsed)
            interval = 3 if elapsed < 120 else 10
            time.sleep(min(interval, max(1, timeout - elapsed)))
    finally:
        _media_cancel.unregister(sid, "video", cancel_token)
