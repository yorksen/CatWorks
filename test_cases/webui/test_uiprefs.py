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
"""webui.uiprefs / 会话输入区配置测试。

覆盖 specs/界面布局与偏好持久化.md 的验收标准：
- 每个会话独立保存输入区配置（会话之间互不影响）
- 配置缺失 / 非法值回落默认值
- 未登记的新配置键（标量）可原样存取，非标量被忽略
- Workspace/ui_prefs.json 只记录上次打开的会话，旧版全局配置自动迁移到该会话
- 全局文件损坏 / 写盘失败时不抛异常
"""

import json
import sqlite3

import pytest

from sources.webui import sessions, uiprefs


@pytest.fixture()
def store(tmp_path, monkeypatch):
    """把全局偏好文件与会话存储都指向临时目录，并预置两个会话。"""
    prefs_file = tmp_path / "ui_prefs.json"
    sess_file = tmp_path / "sessions.json"
    monkeypatch.setattr(uiprefs, "_UI_PREFS_FILE", prefs_file)
    monkeypatch.setattr(sessions, "_SESSIONS_FILE", sess_file)
    monkeypatch.setattr(sessions, "ASSETS_DIR", tmp_path / "assets")
    sess_file.write_text(json.dumps({"sessions": [
        {"id": "s1", "name": "会话一", "messages": []},
        {"id": "s2", "name": "会话二", "messages": []},
    ]}, ensure_ascii=False), encoding="utf-8")
    return tmp_path


# ---- 默认值 ----

def test_missing_session_prefs_returns_defaults(store):
    """会话未保存过配置时返回默认配置。"""
    assert uiprefs.load_session_prefs("s1") == {
        "mode": "none", "webSearch": True, "docParse": False,
        "ttsReply": False, "deepThink": "off", "approvalMode": "manual",
        "completionNotify": False,
    }


def test_empty_or_unknown_session_returns_defaults(store):
    """无会话 id / 会话不存在时同样回落到默认配置。"""
    assert uiprefs.load_session_prefs(None)["mode"] == "none"
    assert uiprefs.load_session_prefs("")["mode"] == "none"
    assert uiprefs.load_session_prefs("not-exist")["mode"] == "none"


# ---- 按会话隔离 ----

def test_sessions_keep_independent_prefs(store):
    """两个会话各自保存一套配置，读写互不影响。"""
    uiprefs.save_session_prefs("s1", {"mode": "hybrid", "webSearch": True,
                                      "deepThink": "max"})
    uiprefs.save_session_prefs("s2", {"mode": "vector", "docParse": True})
    p1 = uiprefs.load_session_prefs("s1")
    p2 = uiprefs.load_session_prefs("s2")
    assert (p1["mode"], p1["webSearch"], p1["deepThink"]) == ("hybrid", True, "max")
    assert (p2["mode"], p2["docParse"], p2["webSearch"]) == ("vector", True, True)
    assert p1["docParse"] is False


def test_manual_off_keeps_while_others_default_on(store):
    """某会话手动关闭联网搜索后仅该会话保持关闭；其余会话仍默认开启。"""
    uiprefs.save_session_prefs("s1", {"webSearch": False})
    assert uiprefs.load_session_prefs("s1")["webSearch"] is False
    # 未保存过配置的会话（含后续新建）回落默认值：联网搜索默认开启
    assert uiprefs.load_session_prefs("s2")["webSearch"] is True
    assert uiprefs.load_session_prefs("new-session")["webSearch"] is True


def test_partial_update_keeps_other_fields(store):
    """仅更新传入字段，未传入字段保留旧值。"""
    uiprefs.save_session_prefs("s1", {"mode": "hybrid", "webSearch": True,
                                      "docParse": True, "ttsReply": True})
    prefs = uiprefs.save_session_prefs("s1", {"mode": "entity"})
    assert prefs["mode"] == "entity"
    assert prefs["webSearch"] is True
    assert prefs["docParse"] is True
    assert prefs["ttsReply"] is True


def test_prefs_persisted_in_sessions_json(store):
    """配置落在会话库对应会话的 ui_prefs 字段，而非全局文件。"""
    uiprefs.save_session_prefs("s1", {"mode": "hybrid"})
    with sqlite3.connect(str(store / "sessions.db")) as conn:
        rows = dict(conn.execute("SELECT id, ui_prefs FROM sessions").fetchall())
    assert json.loads(rows["s1"])["mode"] == "hybrid"
    assert rows["s2"] is None


# ---- 校验与扩展 ----

def test_invalid_mode_and_deep_think_fall_back(store):
    """非法检索模式 / 深度思考档位 / 审批模式被归一为默认值。"""
    prefs = uiprefs.save_session_prefs(
        "s1", {"mode": "invalid", "deepThink": "x", "approvalMode": "auto"})
    assert prefs["mode"] == "none"
    assert prefs["deepThink"] == "off"
    assert prefs["approvalMode"] == "manual"


def test_approval_mode_is_per_session(store):
    """审批模式按会话独立保存：AI 审批不影响其他会话。"""
    uiprefs.save_session_prefs("s1", {"approvalMode": "ai"})
    assert uiprefs.load_session_prefs("s1")["approvalMode"] == "ai"
    assert uiprefs.load_session_prefs("s2")["approvalMode"] == "manual"


def test_completion_notify_is_per_session_and_persistent(store):
    """完成通知按会话独立保存，新会话与其他会话始终默认关闭。"""
    uiprefs.save_session_prefs("s1", {"completionNotify": True})
    assert uiprefs.load_session_prefs("s1")["completionNotify"] is True
    assert uiprefs.load_session_prefs("s2")["completionNotify"] is False
    assert uiprefs.load_session_prefs("new-session")["completionNotify"] is False
    uiprefs.save_session_prefs("s1", {"completionNotify": False})
    assert uiprefs.load_session_prefs("s1")["completionNotify"] is False


@pytest.mark.parametrize("value", ["false", "true", 1, 0, None, [], {}])
def test_completion_notify_invalid_values_fall_back_to_false(store, value):
    """完成通知只接受布尔 true，字符串、数字与空值均不能开启。"""
    prefs = uiprefs.save_session_prefs("s1", {"completionNotify": value})
    assert prefs["completionNotify"] is False
    assert uiprefs.load_session_prefs("s1")["completionNotify"] is False


def test_completion_notify_save_does_not_change_session_order(store):
    """通知偏好不是内容变更：不更新 updated_at，也不改变列表排序。"""
    before = sessions.list_sessions()
    before_meta = sessions.get_session_meta("s1")
    uiprefs.save_session_prefs("s1", {"completionNotify": True})
    after = sessions.list_sessions()
    after_meta = sessions.get_session_meta("s1")
    assert [s["id"] for s in after] == [s["id"] for s in before]
    assert after_meta["updated_at"] == before_meta["updated_at"]


def test_unknown_scalar_key_roundtrip(store):
    """未登记的新配置键（标量）自动随会话存取，新增配置无需改后端。"""
    uiprefs.save_session_prefs("s1", {"voiceSpeed": 1.5, "kbName": "默认库"})
    prefs = uiprefs.load_session_prefs("s1")
    assert prefs["voiceSpeed"] == 1.5
    assert prefs["kbName"] == "默认库"


def test_non_scalar_value_ignored(store):
    """对象 / 数组等非标量值不落盘。"""
    uiprefs.save_session_prefs("s1", {"bad": {"x": 1}, "mode": "auto"})
    prefs = uiprefs.load_session_prefs("s1")
    assert "bad" not in prefs
    assert prefs["mode"] == "auto"


# ---- 上次打开会话 ----

def test_last_session_id_roundtrip(store):
    """上次打开的会话 id 可保存并读回；空值不覆盖。"""
    assert uiprefs.load_last_session_id() is None
    uiprefs.save_last_session_id("s2")
    assert uiprefs.load_last_session_id() == "s2"
    uiprefs.save_last_session_id("")
    assert uiprefs.load_last_session_id() == "s2"


def test_corrupted_global_file_returns_none(store):
    """全局偏好文件损坏时返回 None，不抛异常。"""
    (store / "ui_prefs.json").write_text("not-json", encoding="utf-8")
    assert uiprefs.load_last_session_id() is None


# ---- 旧版全局配置迁移 ----

def test_legacy_global_prefs_migrated_to_last_session(store):
    """旧版全局配置迁移到当时的活动会话，全局文件收敛为仅 sessionId。"""
    (store / "ui_prefs.json").write_text(json.dumps({
        "mode": "hybrid", "webSearch": True, "docParse": True,
        "deepThink": "max", "ttsReply": True, "sessionId": "s1",
    }), encoding="utf-8")
    assert uiprefs.load_last_session_id() == "s1"
    prefs = uiprefs.load_session_prefs("s1")
    assert (prefs["mode"], prefs["webSearch"], prefs["docParse"],
            prefs["deepThink"], prefs["ttsReply"]) == ("hybrid", True, True, "max", True)
    # 迁移后全局文件只保留 sessionId，其他会话仍是默认配置
    assert json.loads((store / "ui_prefs.json").read_text(encoding="utf-8")) == {
        "sessionId": "s1"}
    assert uiprefs.load_session_prefs("s2")["mode"] == "none"


def test_legacy_migration_skips_existing_session_prefs(store):
    """会话已有自己的配置时，旧全局配置不得覆盖它。"""
    uiprefs.save_session_prefs("s1", {"mode": "vector"})
    (store / "ui_prefs.json").write_text(json.dumps({
        "mode": "hybrid", "sessionId": "s1",
    }), encoding="utf-8")
    uiprefs.load_last_session_id()
    assert uiprefs.load_session_prefs("s1")["mode"] == "vector"


def test_write_failure_does_not_raise(store, monkeypatch):
    """全局文件写盘失败时仅静默跳过，不影响返回。"""
    from unittest.mock import MagicMock
    mock_file = MagicMock()
    mock_file.is_file.return_value = False
    mock_file.write_text.side_effect = OSError("disk full")
    monkeypatch.setattr(uiprefs, "_UI_PREFS_FILE", mock_file)
    uiprefs.save_last_session_id("s1")
    assert uiprefs.load_last_session_id() is None
