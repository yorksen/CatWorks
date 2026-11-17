"""webui.uiprefs — UI 偏好（检索模式 / 联网搜索 / 上传解析 / 当前会话）持久化。

存于 Workspace/ui_prefs.json，重启 app 后由后端注入页面同步还原。
不依赖 WKWebView localStorage（ad-hoc 签名 / 非沙盒下落盘不稳定）。
"""

import json

from sources.core.paths import BASE

_UI_PREFS_FILE = BASE / "Workspace" / "ui_prefs.json"
_VALID_MODES = ("auto", "vector", "hybrid", "entity", "none")
_VALID_DEEP_THINK = ("off", "low", "high", "max")


def load_ui_prefs():
    """读取 UI 偏好；异常或缺失时返回默认值。"""
    prefs = {"mode": "none", "webSearch": False, "docParse": False,
             "sessionId": None, "deepThink": "off", "ttsReply": False}
    try:
        if _UI_PREFS_FILE.is_file():
            d = json.loads(_UI_PREFS_FILE.read_text(encoding="utf-8"))
            mode = d.get("mode")
            if mode in _VALID_MODES:
                prefs["mode"] = mode
            prefs["webSearch"] = bool(d.get("webSearch", False))
            prefs["docParse"] = bool(d.get("docParse", False))
            prefs["ttsReply"] = bool(d.get("ttsReply", False))
            dt = d.get("deepThink", "off")
            if dt in _VALID_DEEP_THINK:
                prefs["deepThink"] = dt
            sid = d.get("sessionId")
            if isinstance(sid, str) and sid:
                prefs["sessionId"] = sid
    except Exception:
        pass
    return prefs


def save_ui_prefs(mode=None, web_search=None, session_id=None, doc_parse=None,
                  deep_think=None, tts_reply=None):
    """更新并落盘 UI 偏好（仅更新传入的字段）。"""
    prefs = load_ui_prefs()
    if mode in _VALID_MODES:
        prefs["mode"] = mode
    if web_search is not None:
        prefs["webSearch"] = bool(web_search)
    if doc_parse is not None:
        prefs["docParse"] = bool(doc_parse)
    if tts_reply is not None:
        prefs["ttsReply"] = bool(tts_reply)
    if deep_think in _VALID_DEEP_THINK:
        prefs["deepThink"] = deep_think
    if isinstance(session_id, str) and session_id:
        prefs["sessionId"] = session_id
    try:
        _UI_PREFS_FILE.write_text(
            json.dumps(prefs, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass
    return prefs
