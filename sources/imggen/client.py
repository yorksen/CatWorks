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
"""client.py — DashScope 图像协议适配

职责单一：把百炼两类图像接入方式统一成「阻塞直到拿到结果或超时」：
  1. 千问家族（qwen-image-*）走 DashScope 多模态同步接口；
  2. 万相家族（wan2.x / wanx2.x）走异步任务接口（提交 + 轮询）；
  3. 未识别家族先按同步接口尝试，失败再按异步接口重试一次。

上层（tools.py）只感知 generate_images 的同步语义；用户等待体验由前端进度圈承载。
不共享模块级 requests.Session，避免跨线程复用连接；每次调用独立发起请求。
"""

import time

from sources.imggen import image_io
from sources.media import cancel as _media_cancel

DASHSCOPE_BASE = "https://dashscope.aliyuncs.com/api/v1"
MULTIMODAL_URL = f"{DASHSCOPE_BASE}/services/aigc/multimodal-generation/generation"
IMAGE_GEN_URL = f"{DASHSCOPE_BASE}/services/aigc/image-generation/generation"
WANX_URL = f"{DASHSCOPE_BASE}/services/aigc/text2image/image-synthesis"
TASKS_URL = f"{DASHSCOPE_BASE}/tasks"

IMAGE_JOB_TIMEOUT = 300
# 硬上限：防止配置极端值导致单次调用占用过久（对应设置页最大 30 分钟）
IMAGE_JOB_TIMEOUT_MAX = 1800

# 服务端错误里的限流标识
_THROTTLE_HINTS = ("throttling", "rate limit", "too many requests", "requests rate")

# 未识别家族/回退判定：模型不支持、端点不匹配类错误
_NOT_SUPPORTED_HINTS = ("not support", "unsupported", "model not found", "invalid model",
                        "does not exist", "404", "400")


class ImageGenError(RuntimeError):
    """图像生成失败（中文信息，可直接返回给模型/用户）。"""


def _is_qwen(model):
    return (model or "").lower().startswith("qwen-image")


def _is_wanx_legacy(model):
    low = (model or "").lower()
    return low.startswith("wanx2.1") or low.startswith("wanx")


def _is_wan(model):
    """万相家族（wan2.5/2.6/2.7 与 wanx2.*）：只能用异步任务接口。"""
    low = (model or "").lower()
    return low.startswith("wan2") or low.startswith("wanx2")


def _headers(api_key, extra=None):
    h = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    if extra:
        h.update(extra)
    return h


def _error_message(payload, status=None):
    """从 DashScope 错误响应中提取 code/message，拼成中文错误。"""
    code = message = ""
    if isinstance(payload, dict):
        code = str(payload.get("code") or "")
        message = str(payload.get("message") or "")
    detail = "；".join(x for x in (code, message) if x)
    if not detail:
        detail = f"HTTP {status}" if status else "未知错误"
    low = detail.lower()
    if status == 429 or any(s in low for s in _THROTTLE_HINTS):
        return "请求过于频繁（RPM 5），请稍后重试"
    return f"图像生成失败（{detail}）"


def _is_not_supported(payload, status=None):
    if status == 404:
        return True
    text = ""
    if isinstance(payload, dict):
        text = f"{payload.get('code', '')} {payload.get('message', '')}".lower()
    return any(s in text for s in _NOT_SUPPORTED_HINTS)


def _request_json(method, url, api_key, body=None, extra_headers=None, timeout=(10, 90),
                  retry=True):
    """发起一次 HTTP JSON 请求并返回 (status, payload)。

    网络异常重试 1 次（间隔 2 秒）；仍失败抛 ImageGenError。
    retry=False 用于生成/提交类请求：一次调用可能耗时数分钟且非幂等
    （重试会产生重复任务/重复扣费），读超时直接失败而不重发。
    4xx/5xx 不抛异常，交由调用方按协议语义处理（需要回退/透出服务端错误）。
    """
    import requests
    last_exc = None
    for attempt in ((1, 2) if retry else (1,)):
        try:
            resp = requests.request(
                method, url,
                headers=_headers(api_key, extra_headers),
                json=body,
                timeout=timeout,
            )
            try:
                payload = resp.json()
            except Exception:
                payload = {"message": resp.text[:300]}
            return resp.status_code, payload
        except Exception as e:
            last_exc = e
            if attempt == 1:
                time.sleep(2)
    raise ImageGenError(f"网络异常：{type(last_exc).__name__}: {last_exc}")


def _build_body(prompt, model, references=None, size=""):
    """构造千问 / 万相通用的 input.messages + parameters 请求体。"""
    content = [{"image": ref} for ref in (references or [])]
    content.append({"text": prompt})
    params = {"n": 1, "prompt_extend": True, "watermark": False}
    norm = image_io.normalize_size(size)
    if norm:
        params["size"] = norm
    return {
        "model": model,
        "input": {"messages": [{"role": "user", "content": content}]},
        "parameters": params,
    }


def _extract_sync_url(payload):
    """从同步接口响应 output.choices[0].message.content 中取图片 URL。"""
    try:
        content = payload["output"]["choices"][0]["message"]["content"]
    except Exception:
        return None
    if isinstance(content, str):
        return content if content.startswith(("http://", "https://")) else None
    for item in content or []:
        if not isinstance(item, dict):
            continue
        url = item.get("image") or item.get("image_url")
        if isinstance(url, str) and url:
            return url
    return None


def _extract_task_url(payload):
    """从异步任务结果中取图片 URL（兼容 results / choices 两种结构）。"""
    out = payload.get("output") if isinstance(payload, dict) else None
    if not isinstance(out, dict):
        return None
    results = out.get("results")
    if isinstance(results, list):
        for item in results:
            if isinstance(item, dict):
                url = item.get("url") or item.get("image")
                if isinstance(url, str) and url:
                    return url
    return _extract_sync_url(payload)


def _call_sync(prompt, model, api_key, references, size, timeout, cancel_token=None):
    """千问多模态同步接口：不传 image 为文生图，传 image 为图生图。

    同步接口是单次阻塞 HTTP 调用，无法在调用中途中断服务端生成；
    cancel_token 仅在调用返回后检测：若用户已取消，丢弃结果不回传。
    """
    body = _build_body(prompt, model, references, size)
    # 读超时取调用方传入的总超时上限：图生图实测常需 60~150 秒，高分辨率/大模型
    # 可接近 5 分钟；配置项支持 5~30 分钟可调。
    # 生成请求非幂等，读超时后不得自动重发（retry=False）
    status, payload = _request_json(
        "POST", MULTIMODAL_URL, api_key, body,
        timeout=(10, max(10, timeout)),
        retry=False,
    )
    if status >= 400:
        raise ImageGenError(_error_message(payload, status))
    if _media_cancel.is_cancelled(cancel_token):
        raise ImageGenError("图像生成已取消（用户删除了该任务）")
    url = _extract_sync_url(payload)
    if not url:
        raise ImageGenError("图像生成失败（服务端未返回图片地址）")
    return _download([url])


def _submit_async(prompt, model, api_key, references, size):
    """提交异步任务，返回 task_id。"""
    body = _build_body(prompt, model, references, size)
    # 提交异步任务非幂等：网络异常直接报错，避免重试产生重复任务
    status, payload = _request_json(
        "POST", IMAGE_GEN_URL, api_key, body,
        extra_headers={"X-DashScope-Async": "enable"},
        retry=False,
    )
    if status >= 400:
        raise ImageGenError(_error_message(payload, status))
    try:
        return payload["output"]["task_id"]
    except Exception:
        raise ImageGenError("图像生成失败（服务端未返回任务 ID）")


def _submit_wanx_legacy(prompt, model, api_key, size):
    """旧版 wanx 文生图端点回退（input.prompt）。"""
    params = {"n": 1, "prompt_extend": True, "watermark": False}
    norm = image_io.normalize_size(size)
    if norm:
        params["size"] = norm
    body = {"model": model, "input": {"prompt": prompt}, "parameters": params}
    status, payload = _request_json(
        "POST", WANX_URL, api_key, body,
        extra_headers={"X-DashScope-Async": "enable"},
        retry=False,
    )
    if status >= 400:
        raise ImageGenError(_error_message(payload, status))
    try:
        return payload["output"]["task_id"]
    except Exception:
        raise ImageGenError("图像生成失败（服务端未返回任务 ID）")


def cancel_task(api_key, task_id) -> None:
    """请求 DashScope 取消异步任务（POST /tasks/{task_id}/cancel）。

    DashScope 仅允许取消 PENDING 任务；RUNNING 时调用会失败，由本地
    cancel_token 兜底停止等待。幂等、失败静默（取消路径不抛异常）。
    """
    if not (api_key or "").strip() or not (task_id or "").strip():
        return
    import requests
    try:
        requests.post(
            f"{TASKS_URL}/{task_id}/cancel",
            headers=_headers(api_key),
            timeout=(10, 30),
        )
    except Exception:
        pass


def _poll_task(task_id, api_key, deadline, cancel_token=None, task_holder=None):
    """轮询异步任务：前 30 秒每 2 秒，之后每 5 秒；总时长受 deadline 约束。

    cancel_token 置位时立即请求远程取消并抛 ImageGenError（已取消）；
    task_holder 用于把 task_id 暴露给 on_cancel 回调（提交后即写入）。
    """
    if task_holder is not None:
        task_holder["task_id"] = task_id
    start = time.monotonic()
    while True:
        if _media_cancel.is_cancelled(cancel_token):
            cancel_task(api_key, task_id)
            raise ImageGenError("图像生成已取消（用户删除了该任务）")
        remain = deadline - time.monotonic()
        if remain <= 0:
            raise ImageGenError(
                "图像生成超时（已超过设置的最大等待时间，请重试或在「设置 → 图像生成模型」中调大超时）")
        status, payload = _request_json("GET", f"{TASKS_URL}/{task_id}", api_key)
        if status >= 400:
            raise ImageGenError(_error_message(payload, status))
        out = payload.get("output") if isinstance(payload, dict) else {}
        state = str((out or {}).get("task_status", "")).upper()
        if state == "SUCCEEDED":
            url = _extract_task_url(payload)
            if not url:
                raise ImageGenError("图像生成失败（任务成功但未返回图片地址）")
            return _download([url])
        if state in ("FAILED", "CANCELED", "UNKNOWN"):
            code = str((out or {}).get("code") or "")
            message = str((out or {}).get("message") or "")
            detail = "；".join(x for x in (code, message) if x) or state
            raise ImageGenError(f"图像生成失败（{detail}）")
        elapsed = time.monotonic() - start
        time.sleep(2 if elapsed < 30 else 5)


def _call_async(prompt, model, api_key, references, size, timeout,
                cancel_token=None, task_holder=None):
    """万相异步任务接口：提交 + 轮询。旧版 wanx 在模型不支持时回退专用端点。"""
    try:
        task_id = _submit_async(prompt, model, api_key, references, size)
    except ImageGenError:
        if _is_wanx_legacy(model) and not references:
            task_id = _submit_wanx_legacy(prompt, model, api_key, size)
        else:
            raise
    if task_holder is not None:
        task_holder["task_id"] = task_id
    return _poll_task(task_id, api_key, time.monotonic() + timeout,
                      cancel_token=cancel_token, task_holder=task_holder)


def _download(urls):
    """下载全部结果到内存，返回 [{"url","width","height","bytes","kind"}]。"""
    out = []
    for url in urls:
        try:
            data, kind = image_io.download_image(url)
        except ValueError as e:
            raise ImageGenError(str(e))
        w, h = image_io.image_dimensions(data)
        out.append({"url": url, "width": w, "height": h, "bytes": data, "kind": kind})
    return out


def generate_images(prompt, *, model, api_key, references=None, size="",
                    timeout=IMAGE_JOB_TIMEOUT, sid=None):
    """按模型家族选择协议，阻塞直到拿到图片或超时。

    参数：
      prompt      文字提示词
      model       DashScope 图像模型名
      api_key     DashScope API Key
      references  图生图参考图的 data URI 列表（0 张即文生图）
      size        "1024x1024" 形式，空串交给模型自动推荐
      timeout     单次调用总超时（秒）
      sid         会话 ID：传入后任务可被 sources.media.cancel 按会话取消
                  （删气泡 / 停止本轮时触发）；provider 差异封在 on_callback 里。

    返回 [{"url": str, "width": int, "height": int, "bytes": bytes, "kind": str}]。
    失败一律抛 ImageGenError（中文信息）。
    """
    if not (api_key or "").strip():
        raise ImageGenError("尚未配置 DashScope API Key，无法生成图片")
    if not (model or "").strip():
        raise ImageGenError("尚未配置图像生成模型")
    timeout = min(timeout or IMAGE_JOB_TIMEOUT, IMAGE_JOB_TIMEOUT_MAX)
    deadline = time.monotonic() + timeout
    refs = list(references or [])
    # 注册可取消任务：异步路径在提交后把 task_id 写入 task_holder，
    # on_cancel 据此调 DashScope /tasks/{task_id}/cancel；同步路径无 task_id，
    # 仅靠 cancel_token 在调用返回后丢弃结果。
    task_holder = {"task_id": None, "api_key": api_key}
    cancel_token = _media_cancel.register(
        sid, "image", "dashscope",
        lambda: cancel_task(task_holder["api_key"], task_holder["task_id"]))
    try:
        if not refs and _is_wanx_legacy(model):
            # 旧版 wanx 只有文生图专用端点，直接走异步
            task_id = _submit_wanx_legacy(prompt, model, api_key, size)
            task_holder["task_id"] = task_id
            return _poll_task(task_id, api_key, deadline,
                              cancel_token=cancel_token, task_holder=task_holder)
        if _is_wan(model):
            # 万相家族（含图生图）统一走异步任务协议，避免误打多模态同步端点
            return _call_async(prompt, model, api_key, refs, size, _remaining(deadline),
                               cancel_token=cancel_token, task_holder=task_holder)
        if _is_qwen(model) or len(refs) > 0:
            if _is_qwen(model):
                try:
                    return _call_sync(prompt, model, api_key, refs, size,
                                      _remaining(deadline), cancel_token=cancel_token)
                except ImageGenError as sync_err:
                    # 千问模型若同步端点不可用，回退异步再试一次
                    try:
                        return _call_async(prompt, model, api_key, refs, size,
                                           _remaining(deadline),
                                           cancel_token=cancel_token,
                                           task_holder=task_holder)
                    except ImageGenError:
                        raise sync_err
            return _call_async(prompt, model, api_key, refs, size, _remaining(deadline),
                               cancel_token=cancel_token, task_holder=task_holder)
        # 未识别家族：先同步，失败再异步
        try:
            return _call_sync(prompt, model, api_key, None, size, _remaining(deadline),
                              cancel_token=cancel_token)
        except ImageGenError as sync_err:
            try:
                return _call_async(prompt, model, api_key, None, size, _remaining(deadline),
                                   cancel_token=cancel_token, task_holder=task_holder)
            except ImageGenError:
                raise sync_err
    finally:
        _media_cancel.unregister(sid, "image", cancel_token)


def _remaining(deadline):
    return max(1, int(deadline - time.monotonic()))
