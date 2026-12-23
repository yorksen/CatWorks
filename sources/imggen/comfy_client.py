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
"""comfy_client.py — ComfyUI HTTP / WebSocket 协议适配（直连 8188）

职责单一：把 ComfyUI 的「上传参考图 → 提交节点图 → 实时进度 → 轮询历史 →
下载结果」封装成与 DashScope 一致的同步语义，供 tools.py 按 provider 分派调用。

- 只依赖 requests 与 websocket-client；WebSocket 不可用时自动回退为轮询。
- 不共享模块级 Session，避免跨线程复用连接；每次调用独立发起请求。
- 模板参数通过占位符替换注入，见 comfy_templates.py 的模板结构。
"""

import copy
import json
import random
import re
import threading
import time
import uuid
from pathlib import Path
from urllib.parse import urlencode

import requests

from sources.imggen import image_io
from sources.imggen.client import ImageGenError
from sources.media import cancel as _media_cancel

DEFAULT_TIMEOUT = 300
POLL_INTERVAL = 1.0
_CONNECT_TIMEOUT = 10
_UPLOAD_TIMEOUT = 30
_SUBMIT_TIMEOUT = 60
_POLL_TIMEOUT = 30
# WebSocket 无事件超过该秒数时，界面先回到不定态进度环
_WS_SILENCE = 3.0
_WS_MAX_RETRIES = 3

_IMAGE_SLOT_RE = re.compile(r"^\{\{IMAGE(?:_(\d+))?\}\}$")
_CONNECTED_SLOT_RE = re.compile(r"^images\.image_?(\d+)$")
_SIZE_KEYS = ("WIDTH", "HEIGHT", "OUT_WIDTH", "OUT_HEIGHT")


class ComfyError(ImageGenError):
    """ComfyUI 调用失败（中文信息，可直接返回给模型/用户）。"""


def _base_url(base_url) -> str:
    """校验并归一 ComfyUI 地址（去尾部 /）。"""
    url = str(base_url or "").strip().rstrip("/")
    if not url.startswith(("http://", "https://")):
        raise ComfyError("ComfyUI 地址无效，请填写形如 http://<IP>:8188 的地址")
    return url


def _request(method, url, **kwargs):
    """统一发起 HTTP 请求；连接类异常转成可读中文错误。"""
    kwargs.setdefault("timeout", (_CONNECT_TIMEOUT, _POLL_TIMEOUT))
    try:
        return requests.request(method, url, **kwargs)
    except requests.RequestException as e:
        raise ComfyError(
            f"无法连接 ComfyUI（{url}）：{type(e).__name__}，"
            "请检查 IP、端口、防火墙与 ComfyUI 是否以 --listen 启动")


def interrupt(base_url, client_id=None) -> None:
    """中断 ComfyUI 当前运行任务（POST /interrupt）。

    ComfyUI 的 /interrupt 会停止指定 client_id 当前正在执行的 prompt；
    无任务运行时返回 200 空体。幂等、失败静默（仅用于取消路径，不抛异常）。
    """
    base = _base_url(base_url)
    body = {"client_id": client_id} if client_id else {}
    try:
        _request("POST", f"{base}/interrupt", json=body,
                 timeout=(_CONNECT_TIMEOUT, 15))
    except Exception:
        pass


def test_connection(base_url) -> tuple:
    """连通性测试，返回 (是否成功, 中文消息)。"""
    try:
        base = _base_url(base_url)
        resp = _request("GET", f"{base}/system_stats", timeout=(_CONNECT_TIMEOUT, 10))
        if resp.status_code >= 400:
            return False, f"ComfyUI 返回 HTTP {resp.status_code}"
        return True, "连接成功"
    except ComfyError as e:
        return False, str(e)


def _upload_image(base, path) -> str:
    """上传单张参考图，返回 ComfyUI 侧可用于 LoadImage 的文件名。"""
    p = Path(path)
    try:
        data = p.read_bytes()
    except OSError:
        raise ComfyError("参考图片读取失败")
    kind, reason = image_io.validate_image(data, p.name)
    if reason:
        raise ComfyError(f"参考图片无效：{reason}")
    files = {"image": (p.name, data, image_io.image_mime(kind))}
    resp = _request(
        "POST", f"{base}/upload/image",
        files=files, data={"type": "input", "overwrite": "true"},
        timeout=(_CONNECT_TIMEOUT, _UPLOAD_TIMEOUT),
    )
    if resp.status_code >= 400:
        raise ComfyError(f"参考图上传失败（HTTP {resp.status_code}）")
    try:
        info = resp.json()
    except ValueError:
        raise ComfyError("参考图上传失败（返回内容无法解析）")
    name = str(info.get("name") or p.name)
    subfolder = str(info.get("subfolder") or "").strip("/")
    return f"{subfolder}/{name}" if subfolder else name


def _image_slots(node, slots=None) -> set:
    """递归找出模板中 {{IMAGE_n}} / {{IMAGE}} 的槽位编号。"""
    if slots is None:
        slots = set()
    if isinstance(node, dict):
        for value in node.values():
            _image_slots(value, slots)
    elif isinstance(node, list):
        for value in node:
            _image_slots(value, slots)
    elif isinstance(node, str):
        m = _IMAGE_SLOT_RE.match(node.strip())
        if m:
            slots.add(int(m.group(1) or 1))
    return slots


def _connected_slots(node, slots=None) -> set:
    """递归找出 graph 中已连接的 images.image_n / images.imageN 槽位编号。"""
    if slots is None:
        slots = set()
    if isinstance(node, dict):
        for key, value in node.items():
            m = _CONNECTED_SLOT_RE.match(str(key))
            if m and isinstance(value, list) and len(value) == 2:
                slots.add(int(m.group(1)))
            _connected_slots(value, slots)
    elif isinstance(node, list):
        for value in node:
            _connected_slots(value, slots)
    return slots


def reference_capacity(template) -> tuple:
    """返回 (参考图上限, 不支持时的中文原因)。

    - reference 显式为 null：不支持参考图；
    - reference.max 存在：使用模板级上限；
    - 未声明 reference 或没有 max：按 graph 中已连接槽位数量回退。
    """
    graph = template.get("graph") if isinstance(template, dict) else None
    if isinstance(template, dict) and "reference" in template:
        ref = template.get("reference")
        if ref is None:
            return 0, "当前模板不支持参考图"
        if isinstance(ref, dict) and isinstance(ref.get("max"), int):
            return max(0, int(ref["max"])), None
    slots = _connected_slots(graph or {}) | _image_slots(graph or {})
    limit = max(slots) if slots else 0
    return limit, (None if limit else "当前模板不支持参考图")


def _substitute(node, values):
    """递归替换字符串值；只替换与占位符完全相等的字段。"""
    if isinstance(node, dict):
        return {k: _substitute(v, values) for k, v in node.items()}
    if isinstance(node, list):
        return [_substitute(v, values) for v in node]
    if isinstance(node, str):
        key = node.strip()
        if key in values:
            return values[key]
    return node


def _collect_placeholders(node, found=None) -> set:
    """递归收集模板中出现的 {{...}} 占位符（仅整值）。"""
    if found is None:
        found = set()
    if isinstance(node, dict):
        for value in node.values():
            _collect_placeholders(value, found)
    elif isinstance(node, list):
        for value in node:
            _collect_placeholders(value, found)
    elif isinstance(node, str):
        text = node.strip()
        if text.startswith("{{") and text.endswith("}}"):
            found.add(text)
    return found


def _size_wh(size):
    """把 1024x1024 归一成 (width, height)；空串返回 None。"""
    text = str(size or "").strip()
    if not text:
        return None
    try:
        norm = image_io.normalize_size(text)
    except ValueError as e:
        raise ComfyError(str(e))
    if not norm:
        return None
    w, h = norm.split("*")
    return int(w), int(h)


def _align(value, step) -> int:
    """按模板 step 对齐到最近的倍数（四舍五入，至少一个 step）。"""
    step = int(step or 1)
    if step <= 1:
        return int(value)
    return max(step, int((int(value) + step // 2) // step) * step)


def _resolve_size_values(template, size) -> dict:
    """解析生成 / 输出尺寸，返回占位符取值；尺寸不合法抛 ComfyError。"""
    defaults = template.get("defaults") or {}
    limits = template.get("limits") or {}
    placeholders = _collect_placeholders(template.get("graph") or {})
    wh = _size_wh(size)

    if wh:
        step = limits.get("step") or 1
        w, h = _align(wh[0], step), _align(wh[1], step)
        min_side, max_side = limits.get("min_side"), limits.get("max_side")
        if min_side and (w < min_side or h < min_side):
            raise ComfyError(f"当前模板/模型建议尺寸至少 {min_side} 像素")
        if max_side and (w > max_side or h > max_side):
            raise ComfyError(f"当前模板/模型尺寸上限为 {max_side} 像素")
        pixels = w * h
        min_pixels, max_pixels = limits.get("min_pixels"), limits.get("max_pixels")
        if min_pixels and pixels < min_pixels:
            mp = min_pixels / 1_000_000
            raise ComfyError(
                f"当前模板/模型建议至少约 {mp:.1f} MP，请调大尺寸（当前 {w}x{h}）")
        if max_pixels and pixels > max_pixels:
            mp = max_pixels / 1_000_000
            raise ComfyError(
                f"当前模板/模型尺寸上限约 {mp:.1f} MP（当前 {w}x{h}）")
        return {
            "{{WIDTH}}": w, "{{HEIGHT}}": h,
            "{{OUT_WIDTH}}": w, "{{OUT_HEIGHT}}": h,
        }

    values = {}
    for key in _SIZE_KEYS:
        placeholder = "{{" + key + "}}"
        if key in defaults:
            try:
                values[placeholder] = int(defaults[key])
            except (TypeError, ValueError):
                raise ComfyError(f"模板 defaults.{key} 不是有效整数")
        elif placeholder in placeholders:
            raise ComfyError("模板缺少默认尺寸，请填写尺寸或补充模板 defaults")
    return values


def _rewire_refs(node, mapping):
    """把节点输入中的 [原节点ID, 槽位] 链接改写到克隆节点 ID。"""
    if isinstance(node, dict):
        return {k: _rewire_refs(v, mapping) for k, v in node.items()}
    if isinstance(node, list):
        if (len(node) == 2 and isinstance(node[0], str)
                and node[0] in mapping and isinstance(node[1], int)):
            return [mapping[node[0]], node[1]]
        return [_rewire_refs(v, mapping) for v in node]
    return node


def _clone_reference_branch(graph, ref, index, name, enable_pe):
    """克隆 load + chain 分支，把链尾接到 conditioning（PE 开启时也接 text 节点）。"""
    branch = ref.get("branch") or {}
    load_id = str(branch.get("load") or "")
    chain = [str(x) for x in (branch.get("chain") or [])]
    if not load_id or load_id not in graph:
        return
    mapping = {load_id: f"ref_{index}_load"}
    for pos, node_id in enumerate(chain, 1):
        mapping[node_id] = f"ref_{index}_resize{pos}"

    cloned = {}
    for old_id, new_id in mapping.items():
        if old_id not in graph:
            continue
        cloned[new_id] = _rewire_refs(copy.deepcopy(graph[old_id]), mapping)
    cloned[mapping[load_id]]["inputs"]["image"] = name

    tail = mapping.get(chain[-1]) if chain else mapping[load_id]
    graph.update(cloned)
    cond = str(ref.get("conditioning_node") or "")
    if cond and cond in graph:
        graph[cond].setdefault("inputs", {})[
            f"{ref.get('input_prefix') or 'images.image_'}{index}"
        ] = [tail, 0]
    text_node = str(ref.get("text_node") or "")
    if enable_pe and text_node and text_node in graph:
        graph[text_node].setdefault("inputs", {})[
            f"{ref.get('text_prefix') or 'images.image'}{index}"
        ] = [tail, 0]


def _apply_references(graph, template, names, enable_pe):
    """上传后的参考图文件名注入模板：第 1 张替换，后续克隆分支。"""
    ref = template.get("reference") if isinstance(template, dict) else None
    if isinstance(ref, dict) and isinstance(ref.get("branch"), dict):
        branch = ref["branch"]
        load_id = str(branch.get("load") or "")
        if load_id and load_id in graph:
            graph[load_id].setdefault("inputs", {})["image"] = names[0]
        for index, name in enumerate(names[1:], 2):
            _clone_reference_branch(graph, ref, index, name, enable_pe)
        return
    # 未声明 reference：按占位符替换
    for index, name in enumerate(names, 1):
        _substitute_inplace(graph, f"{{{{IMAGE_{index}}}}}", name)
    if names:
        _substitute_inplace(graph, "{{IMAGE}}", names[0])


def _substitute_inplace(node, key, value):
    if isinstance(node, dict):
        for k, v in node.items():
            if isinstance(v, str) and v.strip() == key:
                node[k] = value
            else:
                _substitute_inplace(v, key, value)
    elif isinstance(node, list):
        for i, v in enumerate(node):
            if isinstance(v, str) and v.strip() == key:
                node[i] = value
            else:
                _substitute_inplace(v, key, value)


def _node_errors(payload) -> str:
    """把 /prompt 返回的 node_errors 压成一行可读文本。"""
    errors = payload.get("node_errors") if isinstance(payload, dict) else None
    if not errors:
        return ""
    parts = []
    if isinstance(errors, dict):
        for node_id, detail in errors.items():
            msg = detail.get("errors") if isinstance(detail, dict) else None
            if isinstance(msg, list):
                texts = []
                for x in msg:
                    if not isinstance(x, dict):
                        texts.append(str(x))
                        continue
                    text = str(x.get("message") or x.get("type") or "")
                    # details 常带出具体输入名（如 format.codec.encoding.crf）；
                    # 只有 message（如 Required input is missing）时无法定位缺的是哪个输入
                    item = x.get("details")
                    if item and str(item) not in text:
                        text = f"{text}（{item}）"
                    texts.append(text)
                parts.append(f"节点 {node_id}：{'；'.join(texts)}")
            else:
                parts.append(f"节点 {node_id}：{detail}")
    else:
        parts.append(str(errors))
    return "；".join(parts)[:500]


def _status_message(status) -> str:
    """从 history.status.messages 中提取错误文本。"""
    messages = status.get("messages") if isinstance(status, dict) else None
    if isinstance(messages, list):
        texts = []
        for item in messages:
            if isinstance(item, (list, tuple)):
                texts.extend(str(x) for x in item if x)
            else:
                texts.append(str(item))
        if texts:
            return "；".join(texts)[:500]
    return "未知错误"


def _submit(base, graph, client_id) -> str:
    """提交节点图，返回 prompt_id。"""
    resp = _request(
        "POST", f"{base}/prompt",
        json={"prompt": graph, "client_id": client_id},
        timeout=(_CONNECT_TIMEOUT, _SUBMIT_TIMEOUT),
    )
    try:
        payload = resp.json()
    except ValueError:
        payload = {}
    if resp.status_code >= 400:
        detail = (_node_errors(payload) or payload.get("error")
                  or f"HTTP {resp.status_code}")
        raise ComfyError(f"工作流提交失败：{detail}")
    if _node_errors(payload):
        raise ComfyError(f"工作流校验失败：{_node_errors(payload)}")
    prompt_id = payload.get("prompt_id") if isinstance(payload, dict) else None
    if not prompt_id:
        raise ComfyError("工作流提交失败（未返回 prompt_id）")
    return str(prompt_id)


def _poll(base, prompt_id, deadline, on_tick=None, cancel_token=None,
          cancel_message=None, timeout_message=None) -> dict:
    """轮询 /history/{prompt_id} 直到完成，返回 history 条目。

    on_tick 每轮调用一次（吞异常），用于轮询兜底等旁路逻辑。
    cancel_token 置位时立即抛 ComfyError（已取消），不再等到超时。
    生图 / 生视频共用本函数，取消与超时文案可由调用方覆盖，默认按生图措辞。
    """
    cancel_message = cancel_message or "图像生成已取消（用户删除了该任务）"
    timeout_message = timeout_message or (
        "图像生成超时（可能仍在排队或生成），请稍后重试或调大超时设置")
    while True:
        if _media_cancel.is_cancelled(cancel_token):
            raise ComfyError(cancel_message)
        if on_tick is not None:
            try:
                on_tick()
            except Exception:
                pass
        if time.monotonic() >= deadline:
            # 超时后释放 ComfyUI 资源：排队中删除、运行中中断，避免任务继续占用 GPU
            _terminate_prompt(base, prompt_id)
            raise ComfyError(timeout_message)
        resp = _request(
            "GET", f"{base}/history/{prompt_id}",
            timeout=(_CONNECT_TIMEOUT, _POLL_TIMEOUT),
        )
        if resp.status_code >= 400:
            raise ComfyError(f"查询任务失败（HTTP {resp.status_code}）")
        try:
            data = resp.json()
        except ValueError:
            data = {}
        entry = data.get(prompt_id) if isinstance(data, dict) else None
        if isinstance(entry, dict):
            status = entry.get("status") or {}
            if status.get("status_str") == "error":
                raise ComfyError(f"ComfyUI 执行失败：{_status_message(status)}")
            if status.get("completed") is True or entry.get("outputs"):
                return entry
        time.sleep(POLL_INTERVAL)


def _download_outputs(base, entry, timeout) -> list:
    """下载 history.outputs 中的全部图片，返回统一结果结构。"""
    outputs = entry.get("outputs") if isinstance(entry, dict) else None
    read_timeout = min(max(30, int(timeout)), 120)
    results = []
    for node_output in (outputs or {}).values():
        if not isinstance(node_output, dict):
            continue
        for key in ("images", "gifs"):
            items = node_output.get(key)
            if not isinstance(items, list):
                continue
            for item in items:
                if not isinstance(item, dict):
                    continue
                filename = item.get("filename")
                if not filename:
                    continue
                query = urlencode({
                    "filename": filename,
                    "subfolder": item.get("subfolder") or "",
                    "type": item.get("type") or "output",
                })
                url = f"{base}/view?{query}"
                try:
                    data, kind = image_io.download_image(url, timeout=read_timeout)
                except ValueError as e:
                    raise ComfyError(str(e))
                except requests.RequestException as e:
                    raise ComfyError(
                        f"下载生成结果失败：{type(e).__name__}")
                width, height = image_io.image_dimensions(data)
                results.append({
                    "url": url, "width": width, "height": height,
                    "bytes": data, "kind": kind,
                })
    if not results:
        raise ComfyError("ComfyUI 未返回图片（请确认工作流包含 SaveImage 节点）")
    return results


class _ProgressReporter:
    """把 WebSocket 事件翻译成进度字段。

    WS 不可用或漏事件时，由调用方的轮询兜底（见 _poll_fallback_running）把
    「排队」切到「生成中」，避免界面卡死在排队态。
    """

    def __init__(self, callback):
        self.callback = callback
        self.started = False
        self._lock = threading.Lock()

    def emit(self, **fields):
        if not self.callback:
            return
        try:
            self.callback(fields)
        except Exception:
            pass

    def notify_running(self):
        """轮询兜底入口：任务已在运行但 WS 未上报 started 时，主动切到 sampling。"""
        with self._lock:
            if self.started:
                return
            self.started = True
        self.emit(stage="sampling", percent=None)

    def run(self, base, client_id, prompt_id, stop_event, ws=None):
        """在独立线程中监听 WebSocket；不可用时直接退出。

        若传入已连接的 ws（调用方在提交前预先建立），首轮回直接复用，避免
        execution_start 在 WS 连接建立前发出而被遗漏。
        """
        try:
            import websocket
        except ImportError:
            if ws is not None:
                try:
                    ws.close()
                except Exception:
                    pass
            return
        if base.startswith("https://"):
            ws_base = "wss://" + base[len("https://"):]
        else:
            ws_base = "ws://" + base[len("http://"):]
        url = f"{ws_base}/ws?clientId={client_id}"

        first = True
        for _ in range(_WS_MAX_RETRIES):
            if stop_event.is_set():
                return
            if first and ws is not None:
                first = False
            else:
                try:
                    ws = websocket.create_connection(url, timeout=5)
                except Exception:
                    return
            ws.settimeout(1.0)
            silenced = False
            last_event = time.monotonic()
            try:
                while not stop_event.is_set():
                    try:
                        raw = ws.recv()
                    except websocket.WebSocketTimeoutException:
                        if (self.started and not silenced
                                and time.monotonic() - last_event > _WS_SILENCE):
                            # 3 秒无事件：界面先回到不定态环 + 秒数
                            self.emit(stage="sampling", percent=None)
                            silenced = True
                        continue
                    if raw is None or raw == "":
                        break
                    try:
                        msg = json.loads(raw)
                    except ValueError:
                        continue
                    if not isinstance(msg, dict):
                        continue
                    data = msg.get("data") or {}
                    pid = data.get("prompt_id")
                    if pid and str(pid) != str(prompt_id):
                        continue
                    kind = msg.get("type") or ""
                    last_event = time.monotonic()
                    silenced = False
                    if kind == "execution_start":
                        self.started = True
                        self.emit(stage="sampling", percent=0)
                    elif kind == "progress":
                        try:
                            value = int(data.get("value") or 0)
                            maximum = int(data.get("max") or 0)
                        except (TypeError, ValueError):
                            continue
                        percent = round(value * 100 / maximum) if maximum > 0 else None
                        self.emit(stage="sampling", percent=percent)
                    elif kind == "executing":
                        if data.get("node") is None:
                            self.emit(stage="done", percent=100)
                            return
                    elif kind == "status":
                        queue = (((data.get("status") or {}).get("exec_info") or {})
                                 .get("queue_remaining"))
                        if queue is not None and not self.started:
                            self.emit(stage="queued", queue=int(queue))
                    elif kind in ("execution_error", "execution_interrupted"):
                        self.emit(stage="failed", percent=None)
                        return
            except Exception:
                if stop_event.is_set():
                    return
            finally:
                try:
                    ws.close()
                except Exception:
                    pass


def _connect_ws(base, client_id):
    """预先建立 WebSocket 连接（提交前）；失败返回 None，回退到轮询兜底。"""
    try:
        import websocket
    except ImportError:
        return None
    if base.startswith("https://"):
        ws_base = "wss://" + base[len("https://"):]
    else:
        ws_base = "ws://" + base[len("http://"):]
    try:
        ws = websocket.create_connection(
            f"{ws_base}/ws?clientId={client_id}", timeout=5)
        ws.settimeout(1.0)
        return ws
    except Exception:
        return None


def _queue_has(item, prompt_id: str) -> bool:
    """队列项是否属于 prompt_id（兼容 [序号, prompt_id, ...] 与 [prompt_id, ...]）。"""
    if not isinstance(item, (list, tuple)):
        return False
    return any(str(part) == prompt_id for part in item[:2])


def _is_prompt_running(base, prompt_id) -> bool:
    """查询 /queue，判断 prompt_id 是否正在执行（仅运行队列，不含待执行）。"""
    try:
        resp = _request("GET", f"{base}/queue",
                        timeout=(_CONNECT_TIMEOUT, 5))
        if resp.status_code >= 400:
            return False
        data = resp.json()
    except Exception:
        return False
    pid = str(prompt_id)
    return any(_queue_has(item, pid) for item in data.get("queue_running") or [])


def _terminate_prompt(base, prompt_id) -> None:
    """超时后尽力终止远程任务：排队中从队列删除，运行中中断；失败静默。

    先确认该 prompt 仍在队列中，避免误杀其它任务；确认与中断之间存在极短竞态，
    对本机 / 单用户 ComfyUI 可接受。
    """
    pid = str(prompt_id)
    try:
        resp = _request("GET", f"{base}/queue",
                        timeout=(_CONNECT_TIMEOUT, 5))
        if resp.status_code >= 400:
            return
        data = resp.json()
    except Exception:
        return
    if any(_queue_has(item, pid) for item in data.get("queue_pending") or []):
        try:
            _request("POST", f"{base}/queue", json={"delete": [pid]},
                     timeout=(_CONNECT_TIMEOUT, 15))
        except Exception:
            pass
        return
    if any(_queue_has(item, pid) for item in data.get("queue_running") or []):
        interrupt(base)


def _poll_fallback_running(base, prompt_id, reporter):
    """轮询兜底：WS 未上报 started 但任务已在运行时，主动切到 sampling。"""
    if reporter.started:
        return
    if _is_prompt_running(base, prompt_id):
        reporter.notify_running()


def generate_images(prompt, *, base_url, template, references=None, size="",
                    enable_pe=False, timeout=DEFAULT_TIMEOUT,
                    on_progress=None, sid=None) -> list:
    """按模板生成图片，返回 [{"url","width","height","bytes","kind"}]。

    template 为 comfy_templates 解析出的模板字典（含 graph）。
    失败抛 ComfyError（继承 ImageGenError），由 tools 层统一转文案。
    sid 为会话 ID：传入后任务可被 ``sources.media.cancel`` 按会话取消
    （删气泡 / 停止本轮时触发）；provider 差异封在 on_cancel 回调里。
    """
    base = _base_url(base_url)
    if not isinstance(template, dict) or not isinstance(template.get("graph"), dict):
        raise ComfyError("未找到可用的 ComfyUI 模板")

    graph = copy.deepcopy(template["graph"])
    refs = [str(r) for r in (references or []) if r]
    limit, unsupported = reference_capacity(template)
    if refs:
        if unsupported:
            raise ComfyError(unsupported)
        if len(refs) > limit:
            raise ComfyError(f"当前模板最多支持 {limit} 张参考图")

    image_names = [_upload_image(base, path) for path in refs] if refs else []
    if image_names:
        _apply_references(graph, template, image_names, enable_pe)

    values = {
        "{{PROMPT}}": prompt or "",
        "{{NEGATIVE}}": "",
        "{{BATCH}}": 1,
        "{{SEED}}": random.randint(0, 2 ** 32 - 1),
        "{{ENABLE_PE}}": bool(enable_pe),
    }
    values.update(_resolve_size_values(template, size))
    graph = _substitute(graph, values)

    client_id = str(uuid.uuid4())
    # 注册可取消任务：on_cancel 调 ComfyUI 的 POST /interrupt 中断当前 prompt；
    # 外部取消会置位 cancel_token，轮询循环检测到即抛「已取消」提前退出。
    cancel_token = _media_cancel.register(
        sid, "image", "comfyui", lambda: interrupt(base, client_id))
    try:
        reporter = _ProgressReporter(on_progress)
        reporter.emit(stage="queued", percent=None)
        # 先建立 WebSocket 再提交，避免 execution_start 在连接就绪前发出而被遗漏；
        # 连接失败时 ws 为 None，由下方轮询兜底把「排队」切到「生成中」。
        ws = _connect_ws(base, client_id)
        try:
            prompt_id = _submit(base, graph, client_id)
        except Exception:
            if ws is not None:
                try:
                    ws.close()
                except Exception:
                    pass
            raise

        stop_event = threading.Event()
        thread = threading.Thread(
            target=reporter.run,
            args=(base, client_id, prompt_id, stop_event, ws),
            daemon=True, name="comfy-ws")
        thread.start()
        try:
            entry = _poll(
                base, prompt_id, time.monotonic() + max(1, int(timeout)),
                on_tick=lambda: _poll_fallback_running(base, prompt_id, reporter),
                cancel_token=cancel_token)
        finally:
            stop_event.set()
        reporter.emit(stage="done", percent=100)
        return _download_outputs(base, entry, timeout)
    finally:
        _media_cancel.unregister(sid, "image", cancel_token)
