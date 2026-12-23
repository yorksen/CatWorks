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
"""会话管理 CRUD、资产目录联动与自动命名测试。

覆盖 specs/会话管理.md 的验收标准：
- 新建会话返回 id/name/created_at/updated_at，磁盘出现同名（清洗后）资产目录
  与 SessionFiles/<sid>/ 目录；
- 同名会话创建时资产目录自动追加 (2)、(3) 后缀，互不覆盖；
- 会话名含 \\ / : * ? " < > | 等字符时资产目录名被清洗为合法名，会话名本身保留原样；
- 重命名会话后磁盘资产目录同步更名；重名为已占用目录名时追加数字后缀；
- 删除会话后：资产目录、<sid>.jsonl、SessionFiles/<sid>/ 均被删除；
  editor_state 中该会话所有条目被清除；
- 删除最后一个会话后自动出现名为「空会话」的新会话，且其资产目录已创建；
- 会话列表按 updated_at 倒序返回，不包含消息正文，含 msg_count；
- 首条问答持久化后会话名被自动改为 LLM 生成标题（≤20 字）；
  LLM 不可用时改为用户问题前 20 字；
- 读取损坏的 sessions.json 时返回空会话列表而不崩溃；
  缺失 assets_dir 的旧会话在读取时被自动补建并持久化；
- /api/sessions 系列路由契约（列表/详情/日志/新建/重命名/删除）。
"""

import json
import shutil
import threading
import time

import pytest

from sources.webui import assets
from sources.webui import sessions
from sources.webui import uploads
from sources.webui import api_sessions


@pytest.fixture()
def sess_env(tmp_path, monkeypatch):
    """把 sessions/uploads 的落盘位置全部隔离到临时目录。"""
    monkeypatch.setattr(sessions, "_SESSIONS_FILE", tmp_path / "sessions.json")
    monkeypatch.setattr(sessions, "ASSETS_DIR", tmp_path / "Wiki" / "assets")
    monkeypatch.setattr(sessions, "SESSION_LOGS_DIR", tmp_path / "session_logs")
    monkeypatch.setattr(uploads, "SESSION_FILES_DIR", tmp_path / "SessionFiles")
    return sessions


# ---- 新建会话：返回字段与磁盘目录

def test_create_returns_fields_and_creates_dirs(sess_env):
    sess = sess_env.create_session("测试会话")
    assert sess["name"] == "测试会话"
    assert sess["id"] and sess["created_at"] and sess["updated_at"]
    # 同名（清洗后）资产目录已创建
    assert (sess_env.ASSETS_DIR / sess["assets_dir"]).is_dir()
    # SessionFiles/<sid>/ 已创建
    assert (uploads.SESSION_FILES_DIR / sess["id"]).is_dir()


def test_create_default_name(sess_env):
    sess = sess_env.create_session()
    assert sess["name"] == "新会话"
    assert sess["assets_dir"] == "新会话"


def test_create_same_name_appends_counter(sess_env):
    """同名会话创建时资产目录自动追加 (2)、(3) 后缀，互不覆盖。"""
    s1 = sess_env.create_session("同名")
    s2 = sess_env.create_session("同名")
    s3 = sess_env.create_session("同名")
    assert s1["assets_dir"] == "同名"
    assert s2["assets_dir"] == "同名 (2)"
    assert s3["assets_dir"] == "同名 (3)"
    # 三个目录都在磁盘上，互不覆盖
    for s in (s1, s2, s3):
        assert (sess_env.ASSETS_DIR / s["assets_dir"]).is_dir()


def test_create_illegal_chars_sanitized_dir_name_preserved(sess_env):
    """会话名含非法字符时资产目录名被清洗为合法名，会话名本身保留原样。"""
    raw = 'a\\b/c:d*e?f"g<h>i|j'
    sess = sess_env.create_session(raw)
    assert sess["name"] == raw                       # 会话名原样保留
    assert sess["assets_dir"] == "a_b_c_d_e_f_g_h_i_j"
    assert (sess_env.ASSETS_DIR / sess["assets_dir"]).is_dir()


def test_sanitize_dir_name_edge_cases():
    """目录名清洗：去除首尾点、空名回退「未命名」、截断 80 字符。"""
    assert sessions._sanitize_dir_name("...") == "未命名"
    assert sessions._sanitize_dir_name("") == "未命名"
    assert sessions._sanitize_dir_name("x" * 100) == "x" * 80
    assert sessions._sanitize_dir_name(".a.") == "a"


# ---- 重命名：磁盘目录同步更名与冲突后缀

def test_rename_syncs_assets_dir(sess_env):
    sess = sess_env.create_session("旧名")
    old_dir = sess["assets_dir"]
    assert sess_env.rename_session(sess["id"], "新名") is True
    updated = sess_env.get_session(sess["id"])
    assert updated["name"] == "新名"
    assert updated["assets_dir"] == "新名"
    assert not (sess_env.ASSETS_DIR / old_dir).exists()
    assert (sess_env.ASSETS_DIR / "新名").is_dir()


def test_rename_holds_assets_dir_lock_against_root_rebuild(sess_env, monkeypatch):
    """改名窗口内并发解析资产根不得按旧目录名重建空目录。

    回归：改名为「移动目录 → 落库 assets_dir」两步，窗口内若有请求按旧目录名
    解析资产根，会补建出空的旧目录，改名完成后残留同名空目录。
    """
    monkeypatch.setattr(assets, "ASSETS_DIR", sess_env.ASSETS_DIR)
    sess = sess_env.create_session("旅行")
    sid = sess["id"]
    old_path = sess_env.ASSETS_DIR / sess["assets_dir"]
    moved = threading.Event()
    release = threading.Event()
    real_move = sess_env._move_assets_dir

    def move_then_pause(old, new):
        ok = real_move(old, new)
        moved.set()          # 目录已改名，库内 assets_dir 仍是「旅行」
        release.wait(5)
        return ok

    monkeypatch.setattr(sess_env, "_move_assets_dir", move_then_pause)
    rename_result = {}

    def do_rename():
        rename_result["ok"] = sess_env.rename_session(sid, "新名")

    renamer = threading.Thread(target=do_rename, daemon=True)
    renamer.start()
    assert moved.wait(5)

    resolved = {}

    def resolve_root():
        resolved["root"] = assets._assets_root(sid)

    worker = threading.Thread(target=resolve_root, daemon=True)
    worker.start()
    time.sleep(0.2)
    assert "root" not in resolved, "改名期间解析资产根应被资产目录锁挡住"

    release.set()
    renamer.join(5)
    worker.join(5)

    assert rename_result["ok"] is True
    assert resolved["root"].name == "新名"
    assert resolved["root"].is_dir()
    assert not old_path.exists()


def test_rename_to_occupied_name_appends_counter(sess_env):
    """重命名为已占用目录名时追加数字后缀。"""
    s1 = sess_env.create_session("甲")
    sess_env.create_session("乙")
    sess_env.rename_session(s1["id"], "乙")
    assert sess_env.get_session(s1["id"])["assets_dir"] == "乙 (2)"


def test_rename_same_name_keeps_dir(sess_env):
    """重命名为自身当前目录名：不追加后缀（排除自身参与冲突判断）。"""
    sess = sess_env.create_session("自身")
    sess_env.rename_session(sess["id"], "自身")
    assert sess_env.get_session(sess["id"])["assets_dir"] == "自身"


def test_rename_empty_and_long_name(sess_env):
    """空名回退「新会话」，超长名截断 60 字符。"""
    sess = sess_env.create_session("原")
    sess_env.rename_session(sess["id"], "   ")
    assert sess_env.get_session(sess["id"])["name"] == "新会话"
    sess_env.rename_session(sess["id"], "x" * 100)
    assert sess_env.get_session(sess["id"])["name"] == "x" * 60


def test_rename_missing_session_returns_false(sess_env):
    assert sess_env.rename_session("不存在", "x") is False


def test_rename_falls_back_to_copy_when_dir_locked(sess_env, monkeypatch):
    """整目录改名失败（Windows 下文件被预览/播放占用）时降级为复制，
    资产仍跟随新目录，不出现「资产消失」。"""
    sess = sess_env.create_session("旧名")
    old_path = sess_env.ASSETS_DIR / sess["assets_dir"]
    (old_path / "a.txt").write_text("资产", encoding="utf-8")
    monkeypatch.setattr(sessions, "_RENAME_RETRY_DELAY", 0)

    def _locked(self, target):
        raise PermissionError("locked")

    monkeypatch.setattr(sessions.Path, "rename", _locked)

    assert sess_env.rename_session(sess["id"], "新名") is True
    updated = sess_env.get_session(sess["id"])
    assert updated["assets_dir"] == "新名"
    assert (sess_env.ASSETS_DIR / "新名" / "a.txt").read_text(encoding="utf-8") == "资产"
    assert not old_path.exists()


def test_rename_failure_keeps_name_and_assets(sess_env, monkeypatch):
    """改名与复制都失败时整体重命名失败：会话名不落盘、资产仍在原目录，
    避免 assets_dir 指向新名而旧资产留在旧目录导致列表为空。"""
    sess = sess_env.create_session("旧名")
    old_path = sess_env.ASSETS_DIR / sess["assets_dir"]
    (old_path / "a.txt").write_text("资产", encoding="utf-8")
    monkeypatch.setattr(sessions, "_RENAME_RETRY_DELAY", 0)

    def _locked(*args, **kwargs):
        raise PermissionError("locked")

    monkeypatch.setattr(sessions.Path, "rename", _locked)
    monkeypatch.setattr(sessions.shutil, "copytree", _locked)

    assert sess_env.rename_session(sess["id"], "新名") is False
    updated = sess_env.get_session(sess["id"])
    assert updated["name"] == "旧名"
    assert updated["assets_dir"] == sess["assets_dir"]
    assert (old_path / "a.txt").read_text(encoding="utf-8") == "资产"


def test_rename_recreates_manually_deleted_dir(sess_env):
    """目录被外部手动删除时，重命名会重新创建对应目录。"""
    sess = sess_env.create_session("原")
    shutil.rmtree(sess_env.ASSETS_DIR / sess["assets_dir"])
    sess_env.rename_session(sess["id"], "重建")
    assert (sess_env.ASSETS_DIR / "重建").is_dir()


# ---- 删除会话：目录/日志/SessionFiles/editor_state 清理与兜底

def test_delete_removes_assets_log_and_sessionfiles(sess_env, tmp_path):
    sess = sess_env.create_session("待删")
    sid = sess["id"]
    sess_env.append_session_log(sid, "user", text="hi")
    uploads.save_session_ext_file(sid, "a.md", "正文")
    assert (sess_env.SESSION_LOGS_DIR / f"{sid}.jsonl").is_file()
    assert (uploads.SESSION_FILES_DIR / sid).is_dir()

    res = sess_env.delete_session(sid)
    assert res["ok"] is True
    assert not (sess_env.ASSETS_DIR / sess["assets_dir"]).exists()
    assert not (sess_env.SESSION_LOGS_DIR / f"{sid}.jsonl").exists()
    assert not (uploads.SESSION_FILES_DIR / sid).exists()


def test_delete_session_itself_does_not_touch_editor_state(sess_env, editor_state_module):
    """delete_session 函数本身不清 editor_state；清理由路由层 purge_session 负责
    （路由层覆盖见 test_route_delete_purges_editor_state）。"""
    es = editor_state_module.EditorState
    sess = sess_env.create_session("x")
    sid = sess["id"]
    f = sess_env.ASSETS_DIR / sess["assets_dir"] / "a.md"
    f.write_text("x", encoding="utf-8")
    es.set_current(sid, "a.md", "a.md", True, f)
    es.mark_dirty(sid, "a.md", "未保存", f)
    sess_env.delete_session(sid)
    # 函数层不动 editor_state（分层职责）
    assert es.get_current(sid) is not None


def test_delete_last_session_creates_empty_session(sess_env):
    """删除最后一个会话后自动出现名为「空会话」的新会话，且其资产目录已创建。"""
    sess = sess_env.create_session("唯一")
    res = sess_env.delete_session(sess["id"])
    assert res["ok"] is True
    assert res["new_session"] is not None
    assert res["new_session"]["name"] == "空会话"
    items = sess_env.list_sessions()
    assert len(items) == 1 and items[0]["name"] == "空会话"
    new_sess = sess_env.get_session(items[0]["id"])
    assert (sess_env.ASSETS_DIR / new_sess["assets_dir"]).is_dir()


def test_delete_nonexistent_returns_not_ok(sess_env):
    """删除不存在的会话返回 {"ok": False}。"""
    assert sess_env.delete_session("不存在") == {"ok": False, "new_session": None}


def test_delete_one_of_many_keeps_others(sess_env):
    s1 = sess_env.create_session("甲")
    s2 = sess_env.create_session("乙")
    res = sess_env.delete_session(s1["id"])
    assert res["ok"] is True and res["new_session"] is None
    names = [i["name"] for i in sess_env.list_sessions()]
    assert names == ["乙"]
    assert not (sess_env.ASSETS_DIR / s1["assets_dir"]).exists()
    assert (sess_env.ASSETS_DIR / s2["assets_dir"]).is_dir()


# ---- 会话列表：排序与摘要字段

def test_list_sessions_sorted_desc_without_messages(sess_env):
    """会话列表按 updated_at 倒序返回，不包含消息正文，含 msg_count。"""
    s1 = sess_env.create_session("较早")
    s2 = sess_env.create_session("较新")
    # 让 s1 的 updated_at 变新（重命名刷新 updated_at）
    sess_env.append_session_messages(s2["id"], [{"role": "user", "content": "q"}])
    sess_env.rename_session(s1["id"], "较早改名")
    items = sess_env.list_sessions()
    assert [i["name"] for i in items] == ["较早改名", "较新"]
    by_name = {i["name"]: i for i in items}
    assert by_name["较新"]["msg_count"] == 1
    for item in items:
        assert "messages" not in item
        assert {"id", "name", "created_at", "updated_at", "msg_count"} <= set(item)


# ---- 容错：损坏文件与旧会话迁移

def test_list_sessions_handles_mixed_timestamp_types(sess_env):
    """历史数据里 updated_at 可能是字符串或毫秒整数，列表排序不应崩溃。"""
    sess_env.create_session("甲")
    sess_env.create_session("乙")
    data = sess_env._load_sessions()
    data["sessions"][0]["updated_at"] = 1796626800000
    data["sessions"][1]["updated_at"] = "2026-12-07T15:00:00"
    sess_env._save_sessions(data)
    items = sess_env.list_sessions()
    assert len(items) == 2


def test_corrupted_sessions_file_returns_empty(sess_env):
    """读取损坏的 sessions.json 时返回空会话列表而不崩溃。"""
    sess_env._SESSIONS_FILE.parent.mkdir(parents=True, exist_ok=True)
    sess_env._SESSIONS_FILE.write_text("{损坏的json", encoding="utf-8")
    assert sess_env.list_sessions() == []
    assert sess_env.get_session("任意") is None


def test_legacy_session_without_assets_dir_migrated(sess_env):
    """缺失 assets_dir 的旧会话在读取时被自动补建并持久化。"""
    sess_env._save_sessions({"sessions": [
        {"id": "old1", "name": "旧会话", "created_at": "", "updated_at": "",
         "messages": []}]})
    data = sess_env._load_sessions()
    sess = data["sessions"][0]
    assert sess["assets_dir"]
    assert (sess_env.ASSETS_DIR / sess["assets_dir"]).is_dir()
    # 已持久化回 sessions.json（再次读取不再变化）
    again = sess_env._load_sessions()
    assert again["sessions"][0]["assets_dir"] == sess["assets_dir"]


# ---- 自动命名：首条问答后的 LLM 标题与回退
# 自动命名在后台线程执行（不阻塞流式事件循环），断言前需轮询等待结果。

def _wait_until(predicate, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        if predicate():
            return True
        time.sleep(0.02)
    return predicate()


def test_auto_name_uses_llm_title(sess_env, monkeypatch):
    """首条问答持久化后会话名被自动改为 LLM 生成标题（剥离引号/书名号）。"""
    sess = sess_env.create_session()
    monkeypatch.setattr(sess_env.app_core, "call_llm",
                        lambda *a, **k: '《RAG 助手用法》')
    sess_env._persist_session_messages(sess["id"], "怎么配置模型？", "在设置页……")
    assert _wait_until(
        lambda: sess_env.get_session(sess["id"])["name"] == "RAG 助手用法")


def test_auto_name_takes_first_line(sess_env, monkeypatch):
    """LLM 返回多行时只取首行作为标题。"""
    sess = sess_env.create_session()
    monkeypatch.setattr(sess_env.app_core, "call_llm",
                        lambda *a, **k: '首行标题\n第二行说明')
    sess_env._persist_session_messages(sess["id"], "问", "答")
    assert _wait_until(
        lambda: sess_env.get_session(sess["id"])["name"] == "首行标题")


def test_auto_name_truncates_to_20_chars(sess_env, monkeypatch):
    sess = sess_env.create_session()
    monkeypatch.setattr(sess_env.app_core, "call_llm", lambda *a, **k: "标" * 30)
    sess_env._persist_session_messages(sess["id"], "问", "答")
    assert _wait_until(
        lambda: sess_env.get_session(sess["id"])["name"] == "标" * 20)


def test_auto_name_llm_failure_falls_back_to_query(sess_env, monkeypatch):
    """LLM 调用失败时回退为用户问题前 20 字。"""
    sess = sess_env.create_session()
    query = "这是一个超过二十个字的用户提问用于验证回退"

    def _boom(*a, **k):
        raise RuntimeError("网络不可用")

    monkeypatch.setattr(sess_env.app_core, "call_llm", _boom)
    sess_env._persist_session_messages(sess["id"], query, "答")
    assert _wait_until(
        lambda: sess_env.get_session(sess["id"])["name"] == query[:20])


def test_auto_name_only_on_first_message(sess_env, monkeypatch):
    """仅首条问答触发自动命名；后续问答不再改名。"""
    sess = sess_env.create_session("初始名")
    calls = []

    def _fake(*a, **k):
        calls.append(1)
        return "自动标题"

    monkeypatch.setattr(sess_env.app_core, "call_llm", _fake)
    sess_env._persist_session_messages(sess["id"], "q1", "a1")
    assert _wait_until(lambda: len(calls) == 1)
    sess_env._persist_session_messages(sess["id"], "q2", "a2")
    assert _wait_until(
        lambda: sess_env.get_session(sess["id"])["name"] == "自动标题")
    assert len(calls) == 1


def test_auto_name_also_renames_assets_dir(sess_env, monkeypatch):
    """自动命名同步触发资产目录重命名。"""
    sess = sess_env.create_session("新会话")
    old_dir = sess["assets_dir"]
    monkeypatch.setattr(sess_env.app_core, "call_llm", lambda *a, **k: "标题")
    sess_env._persist_session_messages(sess["id"], "问", "答")
    assert _wait_until(
        lambda: sess_env.get_session(sess["id"])["assets_dir"] == "标题")
    updated = sess_env.get_session(sess["id"])
    assert not (sess_env.ASSETS_DIR / old_dir).exists()
    assert (sess_env.ASSETS_DIR / "标题").is_dir()


def test_persist_stopped_turn_keeps_user_message_only(sess_env, monkeypatch):
    """停止的轮次只落用户消息：保留后续上下文，不写空回答、不触发自动命名。"""
    sess = sess_env.create_session("初始名")
    calls = []

    def _fake(*a, **k):
        calls.append(1)
        return "自动标题"

    monkeypatch.setattr(sess_env.app_core, "call_llm", _fake)
    sess_env._persist_session_messages(sess["id"], "被中断的问题", "",
                                       allow_empty_answer=True)
    got = sess_env.get_session(sess["id"])
    assert [m["role"] for m in got["messages"]] == ["user"]
    assert got["messages"][0]["content"] == "被中断的问题"
    assert got["name"] == "初始名" and not calls
    # 停止轮次之后的首个完整回答仍会触发自动命名（否则会话会永远停留在新会话）
    sess_env._persist_session_messages(sess["id"], "继续", "完整回答")
    assert _wait_until(
        lambda: sess_env.get_session(sess["id"])["name"] == "自动标题")
    assert [m["role"] for m in sess_env.get_session(sess["id"])["messages"]] == [
        "user", "user", "assistant"]
    # 未显式允许空回答时维持原语义：直接忽略，不写入任何消息
    sess_env._persist_session_messages(sess["id"], "另一问", "")
    assert len(sess_env.get_session(sess["id"])["messages"]) == 3


def test_persist_stopped_turn_with_partial_skips_auto_name(sess_env, monkeypatch):
    """手动停止：部分输出+终止提示写入 assistant 消息，但不据此自动命名。"""
    sess = sess_env.create_session("初始名")
    calls = []

    def _fake(*a, **k):
        calls.append(1)
        return "自动标题"

    monkeypatch.setattr(sess_env.app_core, "call_llm", _fake)
    events = [{"type": "thinking_token", "text": "部分"},
              {"type": "stopped", "manual": True}]
    sess_env._persist_session_messages(
        sess["id"], "被中断的问题", "部分\n\n输出被手动终止", events, auto_name=False)
    got = sess_env.get_session(sess["id"])
    assert [m["role"] for m in got["messages"]] == ["user", "assistant"]
    assert got["messages"][1]["content"] == "部分\n\n输出被手动终止"
    assert got["messages"][1]["events"][-1] == {"type": "stopped", "manual": True}
    assert got["name"] == "初始名" and not calls


def test_persist_messages_assigns_incrementing_mid(sess_env):
    """消息 mid 会话内自增；events/attachments 仅在有值时写入。"""
    sess = sess_env.create_session()
    sess_env.append_session_messages(sess["id"], [
        {"role": "user", "content": "q",
         "attachments": [{"name": "a.md", "kind": "ext", "key": "a.12345678.md"}]},
        {"role": "assistant", "content": "a", "events": [{"type": "done"}]},
    ])
    msgs = sess_env.get_session(sess["id"])["messages"]
    assert [m["mid"] for m in msgs] == [1, 2]
    assert msgs[0]["attachments"][0]["key"] == "a.12345678.md"
    assert "events" not in msgs[0]
    assert msgs[1]["events"] == [{"type": "done"}]


def test_persist_messages_keeps_reasoning_content(sess_env):
    """思考过程随消息一并落盘，会话恢复时据此重建思考块。"""
    sess = sess_env.create_session()
    sess_env.append_session_messages(sess["id"], [
        {"role": "user", "content": "q"},
        {"role": "assistant", "content": "a", "reasoning_content": "先分析问题…"},
        {"role": "assistant", "content": "b"},
    ])
    msgs = sess_env.get_session(sess["id"])["messages"]
    assert msgs[1]["reasoning_content"] == "先分析问题…"
    assert "reasoning_content" not in msgs[2]


def test_persist_messages_records_epoch_ms_ts(sess_env):
    """消息记录毫秒级 ts：用户消息优先采用前端回传值，助手消息取本轮结束时刻。"""
    sess = sess_env.create_session()
    user_ts = int(time.time() * 1000) - 60_000
    sess_env._persist_session_messages(sess["id"], "问", "答", user_ts=user_ts,
                                       auto_name=False)
    msgs = sess_env.get_session(sess["id"])["messages"]
    assert msgs[0]["ts"] == user_ts
    assert isinstance(msgs[1]["ts"], int)
    assert msgs[1]["ts"] >= user_ts


def test_append_messages_fills_missing_ts(sess_env):
    """调用方未提供 ts 的旧路径按当前时刻补齐，保证新消息都能参与时间分隔。"""
    sess = sess_env.create_session()
    before = int(time.time() * 1000)
    sess_env.append_session_messages(sess["id"], [{"role": "user", "content": "q"}])
    after = int(time.time() * 1000)
    ts = sess_env.get_session(sess["id"])["messages"][0]["ts"]
    assert before <= ts <= after


# ---- 路由契约（Handler 替身）

@pytest.fixture()
def api_env(sess_env):
    """最小 Handler 替身驱动 SessionsApiMixin。"""
    import sources.webui.api_sessions as mod

    class Handler(mod.SessionsApiMixin):
        def __init__(self):
            self.responses = []

        def _send_json(self, obj, status=200):
            self.responses.append((obj, status))

    return Handler


def _post(h, path, payload):
    body = json.dumps(payload).encode("utf-8")
    assert h._route_post_sessions(path, body) is True
    return h.responses[-1]


def test_route_list_sessions(api_env, sess_env):
    sess_env.create_session("路由会话")
    h = api_env()
    assert h._route_get_sessions("/api/sessions") is True
    obj, status = h.responses[-1]
    assert status == 200
    assert [s["name"] for s in obj["sessions"]] == ["路由会话"]


def test_route_get_session_detail(api_env, sess_env):
    sess = sess_env.create_session("详情")
    h = api_env()
    assert h._route_get_sessions(f"/api/sessions/{sess['id']}") is True
    obj, status = h.responses[-1]
    assert status == 200 and obj["ok"] is True
    assert obj["session"]["id"] == sess["id"]
    assert "messages" in obj["session"]            # 详情含消息


def test_route_get_session_404(api_env):
    h = api_env()
    h._route_get_sessions("/api/sessions/不存在")
    obj, status = h.responses[-1]
    assert status == 404 and obj["ok"] is False


def test_route_get_session_log(api_env, sess_env):
    sess = sess_env.create_session("日志")
    sess_env.append_session_log(sess["id"], "user", text="你好")
    h = api_env()
    h._route_get_sessions(f"/api/sessions/{sess['id']}/log")
    obj, status = h.responses[-1]
    assert status == 200 and obj["ok"] is True
    assert obj["name"] == "日志"
    assert [e["type"] for e in obj["entries"]] == ["user"]


def test_route_get_session_log_404(api_env):
    h = api_env()
    h._route_get_sessions("/api/sessions/不存在/log")
    obj, status = h.responses[-1]
    assert status == 404 and obj["ok"] is False


def test_route_create_default_and_custom_name(api_env):
    h = api_env()
    obj, status = _post(h, "/api/sessions", {})
    assert status == 200 and obj["ok"] is True
    assert obj["session"]["name"] == "新会话"
    assert {"id", "name", "created_at", "updated_at"} <= set(obj["session"])

    obj, _ = _post(h, "/api/sessions", {"name": "自定义"})
    assert obj["session"]["name"] == "自定义"


def test_route_create_truncates_name_to_60(api_env):
    """路由层对用户提供的名字 strip 并截断至 60 字符。"""
    h = api_env()
    obj, _ = _post(h, "/api/sessions", {"name": "  " + "长" * 100 + "  "})
    assert obj["session"]["name"] == "长" * 60


def test_route_rename(api_env, sess_env):
    sess = sess_env.create_session("旧")
    h = api_env()
    obj, status = _post(h, f"/api/sessions/{sess['id']}/rename", {"name": "新"})
    assert status == 200 and obj["ok"] is True
    assert sess_env.get_session(sess["id"])["name"] == "新"

    obj, _ = _post(h, "/api/sessions/不存在/rename", {"name": "x"})
    assert obj["ok"] is False


def test_route_delete_returns_new_session(api_env, sess_env):
    sess = sess_env.create_session("唯一")
    h = api_env()
    obj, status = _post(h, f"/api/sessions/{sess['id']}/delete", {})
    assert status == 200 and obj["ok"] is True
    assert obj["new_session"]["name"] == "空会话"

    obj, _ = _post(h, "/api/sessions/不存在/delete", {})
    assert obj["ok"] is False and obj["new_session"] is None


def test_route_delete_purges_editor_state(api_env, sess_env, editor_state_module):
    """路由删除会话后调用 editor_state.purge_session 清理全部内存状态。"""
    es = editor_state_module.EditorState
    sess = sess_env.create_session("有编辑")
    sid = sess["id"]
    f = sess_env.ASSETS_DIR / sess["assets_dir"] / "a.md"
    f.write_text("x", encoding="utf-8")
    es.set_current(sid, "a.md", "a.md", True, f)
    es.mark_dirty(sid, "a.md", "未保存", f)

    h = api_env()
    _post(h, f"/api/sessions/{sid}/delete", {})
    assert es.get_current(sid) is None
    assert es.dirty_paths(sid) == []


def test_read_session_log_keeps_reasoning_content(sess_env):
    """交互日志的 answer 条目保留思考过程，供日志面板展示。"""
    sid = sess_env.create_session("s")["id"]
    sess_env.append_session_log(sid, "answer", text="答", reasoning_content="想了 99 字")
    entries = sess_env.read_session_log(sid)
    assert entries[-1]["reasoning_content"] == "想了 99 字"


def test_route_unknown_subpath_404(api_env, sess_env):
    sess = sess_env.create_session("x")
    h = api_env()
    obj, status = _post(h, f"/api/sessions/{sess['id']}/unknown", {})
    assert status == 404 and obj["ok"] is False


def test_route_get_unrelated_path_not_handled(api_env):
    h = api_env()
    assert h._route_get_sessions("/api/other") is False
    assert h.responses == []


def test_persist_session_messages_stores_turn_options(sess_env, monkeypatch):
    """用户消息随存本轮配置快照（检索模式/联网/深度思考），供重发与排队复用。"""
    sess = sess_env.create_session()
    monkeypatch.setattr(sess_env.app_core, "call_llm", lambda *a, **k: "标题")
    opts = {"mode": "vector", "web_search": True, "deep_think": "high"}
    sess_env._persist_session_messages(sess["id"], "带配置的问题", "答", options=opts,
                                       auto_name=False)
    msgs = sess_env.get_session(sess["id"])["messages"]
    assert msgs[0]["role"] == "user"
    assert msgs[0]["options"] == opts


def test_persist_stopped_turn_keeps_options(sess_env, monkeypatch):
    """被停止的轮次只落用户消息时同样保留配置快照。"""
    sess = sess_env.create_session()
    monkeypatch.setattr(sess_env.app_core, "call_llm", lambda *a, **k: "标题")
    opts = {"mode": "none", "web_search": False, "deep_think": "off"}
    sess_env._persist_session_messages(sess["id"], "被停止的问题", "",
                                      allow_empty_answer=True, options=opts)
    msgs = sess_env.get_session(sess["id"])["messages"]
    assert msgs[0]["options"] == opts
    assert all(m["role"] != "assistant" for m in msgs)


# ---- 会话滚动位置持久化端点 /api/scroll ----

class _ScrollHandler(api_sessions.SessionsApiMixin):
    def __init__(self):
        self.sent = []
        self.path = ""

    def _send_json(self, obj, code=200):
        self.sent.append((code, obj))


def test_scroll_endpoint_roundtrip(tmp_path, monkeypatch):
    """GET /api/scroll 初始返回 {}；POST 写入后落盘 scroll_pos.json，再 GET 返回相同内容。"""
    monkeypatch.setattr(api_sessions, "BASE", tmp_path)

    h = _ScrollHandler()
    h.path = "/api/scroll"
    assert h._route_get_sessions("/api/scroll") is True
    code, body = h.sent[-1]
    assert code == 200 and body == {}

    payload = {
        "s1": {"atBottom": True, "top": 120},
        "s2": {"top": 50, "mid": "3", "delta": 2},
    }
    h2 = _ScrollHandler()
    h2.path = "/api/scroll"
    assert h2._route_post_sessions("/api/scroll", json.dumps(payload).encode()) is True
    f = tmp_path / "Workspace" / "scroll_pos.json"
    assert f.exists()
    assert json.loads(f.read_text("utf-8")) == payload

    h3 = _ScrollHandler()
    h3.path = "/api/scroll"
    h3._route_get_sessions("/api/scroll")
    _, body3 = h3.sent[-1]
    assert body3 == payload


def test_scroll_endpoint_rejects_non_dict_body(tmp_path, monkeypatch):
    """POST 非 dict body 不崩溃，落盘为空对象，GET 仍正常返回。"""
    monkeypatch.setattr(api_sessions, "BASE", tmp_path)
    h = _ScrollHandler()
    h.path = "/api/scroll"
    assert h._route_post_sessions("/api/scroll", b"[1,2,3]") is True
    f = tmp_path / "Workspace" / "scroll_pos.json"
    assert json.loads(f.read_text("utf-8")) == {}
    h._route_get_sessions("/api/scroll")
    _, body = h.sent[-1]
    assert body == {}
