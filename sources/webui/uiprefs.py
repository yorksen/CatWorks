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
"""webui.uiprefs — 聊天输入区配置的按会话持久化。

每个会话的输入区配置（检索模式 / 联网搜索 / 深度思考 / 语音回复 / 上传解析等）
保存在 会话库对应会话的 ui_prefs 字段，切换会话即恢复该会话自己的一套，
互不影响。Workspace/ui_prefs.json 仅记录「上次打开的会话」。

新增输入区配置无需改动本模块：任意标量键都会随会话原样存取，缺失时回落到
INPUT_PREF_DEFAULTS 中的默认值。
"""

import json

from sources.core.paths import BASE

_UI_PREFS_FILE = BASE / "Workspace" / "ui_prefs.json"

# 输入区配置默认值（新增配置项在此登记默认值；前端 INPUT_PREF_FIELDS 同步登记控件）
INPUT_PREF_DEFAULTS = {
    "mode": "none",
    "webSearch": True,
    "docParse": False,
    "ttsReply": False,
    "deepThink": "off",
    "approvalMode": "manual",
    "completionNotify": False,
}
# 布尔型配置键：读取时统一收敛为 bool（完成通知只认布尔 true，单独严格归一）
_BOOL_KEYS = ("webSearch", "docParse", "ttsReply")
_VALID_MODES = ("auto", "vector", "hybrid", "entity", "none")
_VALID_DEEP_THINK = ("off", "low", "high", "max")
_VALID_APPROVAL_MODES = ("manual", "ai")
# 扩展字段约束：键名与字符串值的长度上限，防止异常数据无限膨胀
_MAX_KEY_LEN = 40
_MAX_STR_LEN = 200


def _clean_value(value):
    """把任意 JSON 值收敛为可持久化的标量；不可持久化时返回 (False, None)。"""
    if isinstance(value, bool) or value is None:
        return True, value
    if isinstance(value, (int, float)):
        return True, value
    if isinstance(value, str):
        return True, value[:_MAX_STR_LEN]
    return False, None


def normalize_input_prefs(raw):
    """把会话配置归一为完整配置：未知键保留，缺失/非法值回落默认值。"""
    prefs = dict(INPUT_PREF_DEFAULTS)
    if isinstance(raw, dict):
        for key, value in raw.items():
            if not isinstance(key, str) or not key or len(key) > _MAX_KEY_LEN:
                continue
            ok, cleaned = _clean_value(value)
            if ok:
                prefs[key] = cleaned
    if prefs.get("mode") not in _VALID_MODES:
        prefs["mode"] = INPUT_PREF_DEFAULTS["mode"]
    if prefs.get("deepThink") not in _VALID_DEEP_THINK:
        prefs["deepThink"] = INPUT_PREF_DEFAULTS["deepThink"]
    if prefs.get("approvalMode") not in _VALID_APPROVAL_MODES:
        prefs["approvalMode"] = INPUT_PREF_DEFAULTS["approvalMode"]
    for key in _BOOL_KEYS:
        prefs[key] = bool(prefs.get(key))
    # 完成通知只接受 JSON 布尔 true；字符串、数字及其他非法值一律关闭。
    prefs["completionNotify"] = prefs.get("completionNotify") is True
    return prefs


def load_session_prefs(session_id):
    """读取指定会话的输入区配置；会话缺失或未保存过时返回默认配置。"""
    if not isinstance(session_id, str) or not session_id:
        return dict(INPUT_PREF_DEFAULTS)
    from . import sessions as session_store
    return normalize_input_prefs(session_store.get_session_ui_prefs(session_id) or {})


def save_session_prefs(session_id, updates):
    """合并保存指定会话的输入区配置，返回归一后的完整配置。"""
    if not isinstance(session_id, str) or not session_id:
        return dict(INPUT_PREF_DEFAULTS)
    if not isinstance(updates, dict):
        return load_session_prefs(session_id)
    from . import sessions as session_store
    merged = dict(session_store.get_session_ui_prefs(session_id) or {})
    for key, value in updates.items():
        if not isinstance(key, str) or not key or len(key) > _MAX_KEY_LEN:
            continue
        ok, cleaned = _clean_value(value)
        if ok:
            merged[key] = cleaned
    prefs = normalize_input_prefs(merged)
    session_store.update_session_ui_prefs(session_id, prefs)
    return prefs


def _write_state(session_id):
    """写全局偏好文件（只保留上次打开的会话 id）。"""
    payload = {"sessionId": session_id} if session_id else {}
    try:
        _UI_PREFS_FILE.parent.mkdir(parents=True, exist_ok=True)
        _UI_PREFS_FILE.write_text(
            json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass


def load_last_session_id():
    """读取上次打开的会话 id；旧版全局配置在此一次性迁移到对应会话。"""
    if not _UI_PREFS_FILE.is_file():
        return None
    try:
        data = json.loads(_UI_PREFS_FILE.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    sid = data.get("sessionId")
    sid = sid if isinstance(sid, str) and sid else None
    # 旧版文件把输入区配置存在全局（mode/webSearch/...）：迁移到当时的活动会话，
    # 然后把全局文件收敛为只含 sessionId，避免下次启动再次迁移。
    legacy = {k: v for k, v in data.items() if k != "sessionId"}
    if legacy:
        if sid:
            from . import sessions as session_store
            if (session_store.get_session(sid) is not None
                    and not session_store.get_session_ui_prefs(sid)):
                session_store.update_session_ui_prefs(
                    sid, normalize_input_prefs(legacy))
        _write_state(sid)
    return sid


def save_last_session_id(session_id):
    """记录上次打开的会话 id（用于重启后恢复选中会话）。"""
    if isinstance(session_id, str) and session_id:
        _write_state(session_id)
