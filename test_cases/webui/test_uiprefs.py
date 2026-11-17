"""webui.uiprefs 模块测试。

覆盖 specs/界面布局与偏好持久化.md 的验收标准：
- 偏好读写 API（load_ui_prefs / save_ui_prefs）
- 持久化文件 Workspace/ui_prefs.json
- 非法 mode 值被后端归一
- 仅更新传入字段（部分更新）
- webSearch / sessionId 字段读写
"""

import json

import pytest

from sources.webui import uiprefs


@pytest.fixture()
def prefs_file(tmp_path, monkeypatch):
    """把 _UI_PREFS_FILE 指向临时目录，返回文件路径。"""
    f = tmp_path / "ui_prefs.json"
    monkeypatch.setattr(uiprefs, "_UI_PREFS_FILE", f)
    return f


# ---- 读取默认值 ----

def test_load_ui_prefs_returns_defaults_when_missing(prefs_file):
    """文件不存在时返回默认偏好。"""
    prefs = uiprefs.load_ui_prefs()
    assert prefs == {"mode": "none", "webSearch": False, "docParse": False,
                     "sessionId": None, "deepThink": "off", "ttsReply": False}


def test_load_ui_prefs_returns_saved_values(prefs_file):
    """已保存的偏好能被正确读取。"""
    prefs_file.write_text(json.dumps({
        "mode": "hybrid", "webSearch": True, "docParse": True,
        "sessionId": "abc123", "deepThink": "max"
    }), encoding="utf-8")
    prefs = uiprefs.load_ui_prefs()
    assert prefs == {"mode": "hybrid", "webSearch": True, "docParse": True,
                     "sessionId": "abc123", "deepThink": "max", "ttsReply": False}


def test_load_ui_prefs_invalid_mode_falls_back(prefs_file):
    """文件中非法 mode 被归一为默认值 none。"""
    prefs_file.write_text(json.dumps({"mode": "invalid"}), encoding="utf-8")
    prefs = uiprefs.load_ui_prefs()
    assert prefs["mode"] == "none"


def test_load_ui_prefs_corrupted_json_returns_defaults(prefs_file):
    """文件损坏时返回默认值，不抛异常。"""
    prefs_file.write_text("not-json", encoding="utf-8")
    prefs = uiprefs.load_ui_prefs()
    assert prefs["mode"] == "none"


# ---- 保存与部分更新 ----

def test_save_ui_prefs_writes_file(prefs_file):
    """保存后文件内容正确。"""
    uiprefs.save_ui_prefs(mode="vector", web_search=True, session_id="s1",
                          doc_parse=True, deep_think="high")
    data = json.loads(prefs_file.read_text(encoding="utf-8"))
    assert data == {"mode": "vector", "webSearch": True, "docParse": True,
                    "sessionId": "s1", "deepThink": "high", "ttsReply": False}


def test_save_ui_prefs_partial_update(prefs_file):
    """仅更新传入的字段，未传入字段保留旧值。"""
    prefs_file.write_text(json.dumps({
        "mode": "hybrid", "webSearch": True, "docParse": True, "sessionId": "old"
    }), encoding="utf-8")
    prefs = uiprefs.save_ui_prefs(mode="entity")
    assert prefs["mode"] == "entity"
    assert prefs["webSearch"] is True       # 未传入，保留
    assert prefs["docParse"] is True        # 未传入，保留
    assert prefs["sessionId"] == "old"      # 未传入，保留


def test_save_ui_prefs_invalid_mode_ignored(prefs_file):
    """保存非法 mode 时忽略该字段（归一为合法值由调用方保证）。"""
    prefs = uiprefs.save_ui_prefs(mode="invalid")
    assert prefs["mode"] == "none"   # 默认值


def test_save_ui_prefs_all_valid_modes(prefs_file):
    """所有合法 mode 均可保存并读回。"""
    for mode in ("auto", "vector", "hybrid", "entity", "none"):
        uiprefs.save_ui_prefs(mode=mode)
        assert uiprefs.load_ui_prefs()["mode"] == mode


def test_save_ui_prefs_empty_session_id_ignored(prefs_file):
    """空字符串 session_id 不覆盖旧值。"""
    prefs_file.write_text(json.dumps({"sessionId": "old"}), encoding="utf-8")
    prefs = uiprefs.save_ui_prefs(session_id="")
    assert prefs["sessionId"] == "old"


def test_save_ui_prefs_write_failure_returns_current(prefs_file, monkeypatch):
    """写盘失败时返回内存中的当前值，不抛异常。"""
    from unittest.mock import MagicMock
    mock_file = MagicMock()
    mock_file.is_file.return_value = False
    mock_file.write_text.side_effect = OSError("disk full")
    monkeypatch.setattr(uiprefs, "_UI_PREFS_FILE", mock_file)
    prefs = uiprefs.save_ui_prefs(mode="vector")
    assert prefs["mode"] == "vector"


# ---- 深度思考档位 ----

def test_save_ui_prefs_all_valid_deep_think_levels(prefs_file):
    """所有合法深度思考档位均可保存并读回。"""
    for level in ("off", "low", "high", "max"):
        uiprefs.save_ui_prefs(deep_think=level)
        assert uiprefs.load_ui_prefs()["deepThink"] == level


def test_save_ui_prefs_invalid_deep_think_ignored(prefs_file):
    """非法深度思考档位被忽略，保留旧值。"""
    uiprefs.save_ui_prefs(deep_think="high")
    prefs = uiprefs.save_ui_prefs(deep_think="invalid")
    assert prefs["deepThink"] == "high"   # 旧值保留


def test_load_ui_prefs_missing_deep_think_defaults_off(prefs_file):
    """旧偏好文件无 deepThink 字段时默认 off。"""
    prefs_file.write_text(json.dumps({"mode": "none"}), encoding="utf-8")
    assert uiprefs.load_ui_prefs()["deepThink"] == "off"
