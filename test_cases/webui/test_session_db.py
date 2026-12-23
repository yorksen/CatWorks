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
"""会话 SQLite 存储与索引检索测试。

覆盖 specs/done/会话管理.md 的存储章节：
- 首次访问把旧 sessions.json 全量迁入库，旧文件改名 .bak 保留；
- 迁移幂等：库内已有结构版本标记时不再重复迁移；
- 旧 JSON 损坏时按空会话处理且保留坏文件，不崩溃；
- 消息追加是增量写：只新增消息行并累加 msg_count，历史消息不被重写；
- 列表 / 存在性 / 附件引用查询走主键与索引，不加载无关消息；
- 多线程并发追加不会丢消息或产生重复 mid；
- 删除会话同时清理消息与引用索引；多模态 content 类型原样往返。
"""

import json
import sqlite3
import threading

import pytest

from sources.webui import session_db
from sources.webui import sessions
from sources.webui import uploads


@pytest.fixture()
def env(tmp_path, monkeypatch):
    """会话库、资产、日志与临时附件全部隔离到临时目录。"""
    monkeypatch.setattr(sessions, "_SESSIONS_FILE", tmp_path / "sessions.json")
    monkeypatch.setattr(sessions, "ASSETS_DIR", tmp_path / "Wiki" / "assets")
    monkeypatch.setattr(sessions, "SESSION_LOGS_DIR", tmp_path / "session_logs")
    monkeypatch.setattr(uploads, "SESSION_FILES_DIR", tmp_path / "SessionFiles")
    return tmp_path


def _connect(root):
    conn = sqlite3.connect(str(root / "sessions.db"))
    conn.row_factory = sqlite3.Row
    return conn


def _write_legacy(root, sessions_list):
    (root / "sessions.json").write_text(
        json.dumps({"sessions": sessions_list}, ensure_ascii=False), encoding="utf-8")


# ---- 迁移

def test_legacy_json_migrated_to_sqlite(env):
    """首次读取把旧 JSON 全量迁入库，旧文件备份为 sessions.json.bak。"""
    _write_legacy(env, [{
        "id": "old1", "name": "旧会话", "created_at": "2026-01-01T00:00:00",
        "updated_at": 1796626800000, "assets_dir": "旧会话",
        "ui_prefs": {"mode": "vector"}, "custom_flag": "保留",
        "messages": [
            {"mid": 1, "role": "user", "content": "你好", "ts": 1796626800000},
            {"mid": 2, "role": "assistant", "content": "回答",
             "events": [{"type": "done"}],
             "attachments": [{"name": "a.md", "kind": "ext", "key": "a.md"}]},
        ],
    }])

    items = sessions.list_sessions()
    assert [i["name"] for i in items] == ["旧会话"]
    assert items[0]["msg_count"] == 2

    sess = sessions.get_session("old1")
    assert sess["ui_prefs"] == {"mode": "vector"}
    assert sess["custom_flag"] == "保留"
    assert sess["updated_at"] == 1796626800000     # 毫秒整数类型原样保留
    assert [m["mid"] for m in sess["messages"]] == [1, 2]
    assert sess["messages"][1]["events"] == [{"type": "done"}]
    assert sess["messages"][1]["attachments"][0]["key"] == "a.md"

    assert (env / "sessions.db").is_file()
    assert (env / "sessions.json.bak").is_file()
    assert not (env / "sessions.json").exists()


def test_migration_is_idempotent(env, monkeypatch):
    """库已就绪（含结构版本标记）时不重复迁移，增量数据不被旧 JSON 覆盖。"""
    _write_legacy(env, [{"id": "s1", "name": "会话", "messages": []}])
    sess = sessions.get_session("s1")
    assert sess is not None and sess["messages"] == []
    sessions.append_session_messages("s1", [{"role": "user", "content": "新增"}])

    # 模拟进程重启：清空“已建库”缓存后再次访问
    monkeypatch.setattr(session_db, "_PREPARED", set())
    again = sessions.get_session("s1")
    assert len(again["messages"]) == 1
    assert sessions.list_sessions()[0]["msg_count"] == 1


def test_corrupted_legacy_json_kept_and_returns_empty(env):
    """旧 JSON 损坏时返回空会话，且不删除坏文件（便于排查与手工恢复）。"""
    bad = env / "sessions.json"
    bad.write_text("{坏掉的 json", encoding="utf-8")
    assert sessions.list_sessions() == []
    assert sessions.get_session("任意") is None
    assert bad.exists()


def test_missing_assets_dir_backfilled_and_persisted(env):
    """缺 assets_dir 的旧会话补建目录后写回库，再次读取保持一致。"""
    sessions._save_sessions({"sessions": [
        {"id": "old", "name": "无目录", "created_at": "", "updated_at": "",
         "messages": []}]})
    first = sessions.get_session("old")
    assert first["assets_dir"]
    assert (sessions.ASSETS_DIR / first["assets_dir"]).is_dir()
    assert sessions.get_session("old")["assets_dir"] == first["assets_dir"]


# ---- 增量写与检索

def test_append_messages_is_incremental(env):
    """追加消息只新增行并累加计数，历史消息内容不被重写。"""
    sess = sessions.create_session("增量")
    sid = sess["id"]
    sessions.append_session_messages(sid, [{"role": "user", "content": "第一问"}])
    with _connect(env) as conn:
        before = conn.execute(
            "SELECT mid, content FROM messages WHERE sid = ? ORDER BY mid",
            (sid,)).fetchall()
    sessions.append_session_messages(sid, [{"role": "assistant", "content": "第一答"}])
    with _connect(env) as conn:
        rows = conn.execute(
            "SELECT mid, content FROM messages WHERE sid = ? ORDER BY mid",
            (sid,)).fetchall()
        count = conn.execute("SELECT msg_count FROM sessions WHERE id = ?",
                             (sid,)).fetchone()["msg_count"]
    assert [(r["mid"], r["content"]) for r in rows] == [
        (before[0]["mid"], before[0]["content"]), (2, "第一答")]
    assert count == 2


def test_list_summaries_reads_metadata_only(env):
    """会话列表只读元数据列，不返回消息正文。"""
    sess = sessions.create_session("列表")
    sessions.append_session_messages(sess["id"], [{"role": "user", "content": "q"}])
    items = sessions.list_sessions()
    assert items[0]["msg_count"] == 1
    assert "messages" not in items[0]


def test_indexes_created_and_used(env):
    """会话库建表后带有主键与检索索引，引用查询走索引。"""
    sessions.create_session("索引")
    with _connect(env) as conn:
        names = {r["name"] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'index'")}
        plan = " ".join(
            r["detail"] for r in conn.execute(
                "EXPLAIN QUERY PLAN SELECT 1 FROM message_refs"
                " WHERE sid = ? AND kind = ? AND ref = ? LIMIT 1",
                ("x", "attach", "k")))
    assert {"idx_sessions_updated", "idx_sessions_assets",
            "idx_messages_role", "idx_message_refs"} <= names
    assert "idx_message_refs" in plan


def test_session_exists_and_refs_use_indexed_columns(env):
    """存在性判断与附件 / 临时媒体引用判断互不串味。"""
    sess = sessions.create_session("引用")
    sid = sess["id"]
    sessions.append_session_messages(sid, [{
        "role": "assistant", "content": "",
        "events": [{"type": "tool_result", "metadata": {
            "images": [{"path": "gen.png", "storage": "temp"},
                       {"path": "asset.png", "storage": "asset"}]}}],
    }])
    assert sessions.session_exists(sid) is True
    assert sessions.session_exists("不存在") is False
    assert sessions.is_temp_media_key_referenced(sid, "gen.png") is True
    # 资产结果不参与临时媒体引用判定
    assert sessions.is_temp_media_key_referenced(sid, "asset.png") is False
    assert sessions.is_session_ext_key_referenced(sid, "gen.png") is False


def test_concurrent_appends_keep_all_messages(env):
    """多线程并发追加：消息不丢、mid 不重复（写事务 + WAL）。"""
    sess = sessions.create_session("并发")
    sid = sess["id"]
    errors = []

    def worker(idx):
        try:
            for k in range(3):
                sessions.append_session_messages(
                    sid, [{"role": "user", "content": f"{idx}-{k}"}])
        except Exception as exc:  # noqa: BLE001 - 测试需收集线程内异常
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    msgs = sessions.get_session(sid)["messages"]
    assert len(msgs) == 18
    assert len({m["mid"] for m in msgs}) == 18


def test_delete_session_clears_messages_and_refs(env):
    """删除会话后消息行与引用索引一并清理。"""
    sess = sessions.create_session("待删")
    sid = sess["id"]
    sessions.append_session_messages(sid, [{
        "role": "user", "content": "q",
        "attachments": [{"name": "a.md", "kind": "ext", "key": "a.md"}]}])
    sessions.delete_session(sid)
    with _connect(env) as conn:
        assert conn.execute("SELECT COUNT(*) AS c FROM messages WHERE sid = ?",
                            (sid,)).fetchone()["c"] == 0
        assert conn.execute("SELECT COUNT(*) AS c FROM message_refs WHERE sid = ?",
                            (sid,)).fetchone()["c"] == 0


def test_multimodal_content_roundtrip(env):
    """结构化 content（多模态片段列表）按原类型往返，不被转成字符串。"""
    sess = sessions.create_session("多模态")
    sessions.append_session_messages(sess["id"], [{
        "role": "user",
        "content": [{"type": "text", "text": "看图"},
                    {"type": "image", "path": "a.png"}]}])
    content = sessions.get_session(sess["id"])["messages"][0]["content"]
    assert isinstance(content, list)
    assert content[0] == {"type": "text", "text": "看图"}


def test_replace_all_keeps_atomic_result(env):
    """整体替换接口（兼容旧 _save_sessions）一次事务内完成，结果一致。"""
    sessions._save_sessions({"sessions": [
        {"id": "a", "name": "甲", "assets_dir": "甲", "messages": [
            {"mid": 1, "role": "user", "content": "q"}]},
        {"id": "b", "name": "乙", "assets_dir": "乙", "messages": []},
    ]})
    assert [i["id"] for i in sessions.list_sessions()] == ["a", "b"]
    assert sessions.get_session("a")["messages"][0]["content"] == "q"
    sessions._save_sessions({"sessions": [
        {"id": "c", "name": "丙", "assets_dir": "丙", "messages": []}]})
    assert [i["id"] for i in sessions.list_sessions()] == ["c"]
    assert sessions.get_session("a") is None


# ---- 历史对话压缩摘要（session_summaries）

def _summary_record(**kw):
    base = {
        "summary": "【目标与背景】\n做一件事",
        "covered_rounds": 2,
        "covered_user_mids": [1, 3],
        "watermark_mid": 3,
        "source_chars": 5000,
        "summary_chars": 12,
        "model": "qwen-max",
        "updated_at": "2026-12-12T10:00:00",
    }
    base.update(kw)
    return base


def test_summary_roundtrip_and_overwrite(env):
    """摘要按 sid 覆盖写入：读回字段完整，重复写入仍只有一行。"""
    sid = sessions.create_session("压缩摘要")["id"]
    assert sessions.get_session_summary(sid) is None

    assert sessions.save_session_summary(sid, _summary_record()) is True
    rec = sessions.get_session_summary(sid)
    assert rec["covered_rounds"] == 2
    assert rec["covered_user_mids"] == [1, 3]
    assert rec["watermark_mid"] == 3
    assert rec["model"] == "qwen-max"

    assert sessions.save_session_summary(
        sid, _summary_record(summary="新摘要", covered_rounds=4,
                             covered_user_mids=[1, 3, 5, 7], watermark_mid=7)) is True
    conn = _connect(env)
    try:
        assert conn.execute("SELECT COUNT(*) AS n FROM session_summaries WHERE sid = ?",
                            (sid,)).fetchone()["n"] == 1
    finally:
        conn.close()
    rec = sessions.get_session_summary(sid)
    assert rec["summary"] == "新摘要"
    assert rec["covered_user_mids"] == [1, 3, 5, 7]


def test_summary_requires_non_empty_text(env):
    sid = sessions.create_session("空摘要")["id"]
    assert sessions.save_session_summary(sid, _summary_record(summary="  ")) is False
    assert sessions.get_session_summary(sid) is None


def test_delete_session_cascades_summary(env):
    """删除会话在同一事务内清理摘要行。"""
    sid = sessions.create_session("待删会话")["id"]
    sessions.save_session_summary(sid, _summary_record())
    sessions.delete_session(sid)
    assert sessions.get_session_summary(sid) is None
    conn = _connect(env)
    try:
        assert conn.execute("SELECT COUNT(*) AS n FROM session_summaries WHERE sid = ?",
                            (sid,)).fetchone()["n"] == 0
    finally:
        conn.close()


def test_delete_summary_returns_hit_flag(env):
    sid = sessions.create_session("摘要删除")["id"]
    assert sessions.delete_session_summary(sid) is False
    sessions.save_session_summary(sid, _summary_record())
    assert sessions.delete_session_summary(sid) is True
    assert sessions.get_session_summary(sid) is None


def test_summary_table_created_with_schema_v2(env):
    """库结构版本升为 2，摘要表随建库语句一并创建。"""
    sessions.list_sessions()
    conn = _connect(env)
    try:
        table = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
            " AND name='session_summaries'").fetchone()
    finally:
        conn.close()
    assert session_db.SCHEMA_VERSION == 2
    assert table is not None
