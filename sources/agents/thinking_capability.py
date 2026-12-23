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
"""thinking_capability.py — 深度思考参数的自适应能力探测

百炼等平台上的模型与其参数支持随时可能调整，因此不维护固定模型清单：
  - 首次按「理想参数」请求（如 enable_thinking=False、reasoning_effort=max）；
  - 若接口以 400 明确拒绝本次请求中的某个参数，记录到本地能力缓存；
  - 自动去掉该参数后重试，并把结果缓存下来，后续请求不再重复失败。
  - 参数名被接受、但取值不被接受（如某模型最高只支持 high）时，按档位阶梯自动
    降一级再试，并把被拒绝的取值记入缓存，后续请求直接跳过该取值。
已被记录为「不支持」的参数/取值会在后续请求中省略，避免每次多一次失败请求。
"""

import json
import re
import threading

from sources.core.app_config import BASE

CAPS_FILE = BASE / "Workspace" / "thinking_caps.json"
_lock = threading.Lock()
_cache = None
_cache_mtime = None

# 报错文本中出现这些关键词，才认为可能与请求参数有关（用于避免把上下文超长等报错误判）
_PARAM_MARKERS = (
    "invalid_parameter", "invalid parameter", "unsupported", "not supported",
    "unrecognized", "unknown parameter", "invalid value", "参数", "不支持",
)

# 思考强度取值阶梯（由强到弱）：取值不被接受时逐级下降重试
_EFFORT_LADDER = ("max", "xhigh", "high", "medium", "low")


def _model_key(provider: str, model: str) -> str:
    return f"{(provider or '').strip()}:{(model or '').strip().lower()}"


def load_caps() -> dict:
    """读取能力缓存；文件缺失或损坏时返回空字典。

    以文件 mtime 判断是否需要重读：运行中手动删除/修改该文件即可重新探测，
    无需重启应用。
    """
    global _cache, _cache_mtime
    try:
        mtime = CAPS_FILE.stat().st_mtime
    except Exception:
        _cache, _cache_mtime = {}, None
        return _cache
    if _cache is None or _cache_mtime != mtime:
        try:
            loaded = json.loads(CAPS_FILE.read_text(encoding="utf-8"))
            _cache = loaded if isinstance(loaded, dict) else {}
        except Exception:
            _cache = {}
        _cache_mtime = mtime
    return _cache


def _entry(provider: str, model: str) -> dict:
    return load_caps().get(_model_key(provider, model)) or {}


def rejected_params(provider: str, model: str) -> set:
    """返回该模型已被证实不支持的参数名集合。"""
    return set(_entry(provider, model).get("rejected_params") or [])


def rejected_values(provider: str, model: str, param: str) -> set:
    """返回该模型对某参数已证实不支持的取值集合。"""
    vals = _entry(provider, model).get("rejected_values") or {}
    return set(vals.get(param) or [])


def _save(caps: dict) -> None:
    try:
        CAPS_FILE.write_text(
            json.dumps(caps, ensure_ascii=False, indent=1), encoding="utf-8")
    except Exception:
        pass


def record_rejected(provider: str, model: str, params) -> None:
    """记录被接口拒绝的参数名（去重落盘）。"""
    params = [p for p in (params or []) if p]
    if not params:
        return
    with _lock:
        caps = load_caps()
        entry = caps.setdefault(_model_key(provider, model), {})
        lst = entry.setdefault("rejected_params", [])
        for p in params:
            if p not in lst:
                lst.append(p)
        _save(caps)


def record_rejected_value(provider: str, model: str, param: str, value: str) -> None:
    """记录某参数被接口拒绝的具体取值（去重落盘）。"""
    if not param or not value:
        return
    with _lock:
        caps = load_caps()
        entry = caps.setdefault(_model_key(provider, model), {})
        vals = entry.setdefault("rejected_values", {})
        lst = vals.setdefault(param, [])
        if value not in lst:
            lst.append(value)
        _save(caps)


def prune(body: dict, provider: str, model: str) -> dict:
    """按历史能力缓存剔除已知不被支持的参数名，并把被拒绝的强度取值降到可用档。"""
    rej = rejected_params(provider, model)
    out = {}
    for k, v in (body or {}).items():
        if k in rej:
            continue
        if k == "reasoning_effort" and isinstance(v, str):
            bad = {str(x).lower() for x in rejected_values(provider, model, k)}
            cur = v
            while cur and cur.lower() in bad:
                cur = next_lower_effort(cur)
            if not cur:
                continue  # 阶梯上所有取值都被拒绝：该模型不支持强度控制
            out[k] = cur
            continue
        out[k] = v
    return out


def next_lower_effort(value: str):
    """返回思考强度阶梯上的下一档（更弱的一档）；已是最低档返回 None。"""
    v = (value or "").strip().lower()
    if v not in _EFFORT_LADDER:
        return None
    i = _EFFORT_LADDER.index(v)
    return _EFFORT_LADDER[i + 1] if i + 1 < len(_EFFORT_LADDER) else None


def _names(text: str, token: str) -> bool:
    """判断报错文本是否点名了某个标识符（按词边界匹配）。

    避免 `thinking` 被 `enable_thinking` 里的子串误命中（反之亦然）。
    """
    t = (token or "").lower()
    if not t:
        return False
    return re.search(r"(?<![A-Za-z0-9_])" + re.escape(t) + r"(?![A-Za-z0-9_])", text) is not None


def error_text(exc: Exception) -> str:
    """拼接收到的异常文本（含响应体），供参数定位使用。"""
    parts = [str(exc)]
    resp = getattr(exc, "response", None)
    if resp is not None:
        try:
            parts.append(str(resp.text))
        except Exception:
            pass
    return " ".join(parts)


def plan_retry(exc: Exception, body: dict, provider: str, model: str):
    """根据报错决定下一次请求参数。

    返回 (新参数, 是否值得重试)：
      - (body, False)：非参数类报错（如网络错误、上下文超长、鉴权失败），不应重试；
      - (新参数, True)：已定位到被拒绝的参数/取值，用新参数重试即可。
    """
    body = dict(body or {})
    text = error_text(exc).lower()
    if not body or not any(marker in text for marker in _PARAM_MARKERS):
        return body, False
    rejected = {k for k in body if _names(text, k)}
    if not rejected:
        # 报错未点名参数、但点出了我们下发的强度取值：按阶梯降档再试
        val = str(body.get("reasoning_effort") or "").lower()
        if val and _names(text, val):
            lower = next_lower_effort(val)
            if lower:
                record_rejected_value(provider, model, "reasoning_effort", val)
                new_body = dict(body)
                new_body["reasoning_effort"] = lower
                return new_body, True
        return body, False
    # reasoning_effort 常见于「参数本身可用、但取值超出该模型范围」：按阶梯降档再试
    if "reasoning_effort" in rejected:
        val = str(body.get("reasoning_effort") or "").lower()
        if val and _names(text, val):
            lower = next_lower_effort(val)
            if lower:
                record_rejected_value(provider, model, "reasoning_effort", val)
                new_body = dict(body)
                new_body["reasoning_effort"] = lower
                return new_body, True
    record_rejected(provider, model, rejected)
    new_body = {k: v for k, v in body.items() if k not in rejected}
    return new_body, True
