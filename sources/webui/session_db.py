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
"""webui.session_db — 会话数据的 SQLite 存储与索引检索。

存储位置：与旧 `sessions.json` 同目录（`Workspace/sessions.db`）。首次访问时把
`sessions.json` 一次性迁入库中，迁移成功后把旧文件改名 `sessions.json.bak` 保留，
之后所有读写都走数据库，不再整文件解析 / 重写。

表结构与检索设计（尽量让每次查询只触碰需要的数据）：

- `sessions`：会话元数据，一行一个会话。`updated_at`、`assets_dir` 建索引，
  列表排序与资源目录反查都不需要扫描消息；`msg_count` 冗余保存消息条数，
  会话列表接口无需聚合消息表。
- `messages`：消息正文与事件，复合主键 `(sid, mid)`。该主键同时是按会话读取
  消息的聚簇索引，读取单个会话的消息不需要全表扫描；事件等扩展字段整体存
  JSON，避免为每个字段建列。
- `message_refs`：消息对外部文件 / 临时媒体的引用，`(sid, ref)` 建索引。
  删除附件、清理临时媒体时的「是否仍被引用」判断走索引精确命中，
  不再逐条解析整段事件 JSON。
- `meta`：库结构版本与迁移标记。

并发：Web 服务是多线程多连接的，统一采用「每次操作新建连接 + WAL +
busy_timeout」，写操作使用 `BEGIN IMMEDIATE` 事务，保证原子性的同时读写不互斥。
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import unquote

# 库结构版本：结构变化时递增，便于后续做增量升级
SCHEMA_VERSION = 2

# 已确认建表 / 迁移完成的库路径（每进程只做一次，避免每次操作重复建表）
_PREPARE_LOCK = threading.RLock()
_PREPARED: set[str] = set()

# 消息中单独成列的字段，其余字段整体序列化为 data JSON
_MESSAGE_COLUMNS = ("mid", "role", "content")

# 会话中单独成列的字段，其余字段整体序列化为 extra JSON
_SESSION_COLUMNS = ("id", "name", "created_at", "updated_at", "assets_dir",
                    "ui_prefs", "messages")

# 允许通过 update_session 直接更新的列（固定白名单，避免拼接注入）
_UPDATABLE_COLUMNS = frozenset(
    ("name", "created_at", "updated_at", "assets_dir", "ui_prefs", "extra", "msg_count"))

# SQLite 单条语句的参数上限为 999，IN 查询按块处理
_IN_CHUNK = 400

_SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    id          TEXT PRIMARY KEY,
    name        TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL DEFAULT '',
    updated_at  TEXT NOT NULL DEFAULT '',
    assets_dir  TEXT NOT NULL DEFAULT '',
    ui_prefs    TEXT,
    extra       TEXT,
    msg_count   INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_sessions_updated ON sessions(updated_at);
CREATE INDEX IF NOT EXISTS idx_sessions_assets ON sessions(assets_dir);

CREATE TABLE IF NOT EXISTS messages (
    sid     TEXT NOT NULL,
    mid     INTEGER NOT NULL,
    role    TEXT NOT NULL DEFAULT '',
    content TEXT NOT NULL DEFAULT '',
    data    TEXT NOT NULL DEFAULT '{}',
    PRIMARY KEY (sid, mid)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS idx_messages_role ON messages(sid, role);

CREATE TABLE IF NOT EXISTS message_refs (
    sid  TEXT NOT NULL,
    mid  INTEGER NOT NULL,
    kind TEXT NOT NULL,
    ref  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_message_refs ON message_refs(sid, ref);

CREATE TABLE IF NOT EXISTS session_summaries (
    sid               TEXT PRIMARY KEY,
    summary           TEXT NOT NULL DEFAULT '',
    covered_rounds    INTEGER NOT NULL DEFAULT 0,
    covered_user_mids TEXT NOT NULL DEFAULT '[]',
    watermark_mid     INTEGER NOT NULL DEFAULT 0,
    source_chars      INTEGER NOT NULL DEFAULT 0,
    summary_chars     INTEGER NOT NULL DEFAULT 0,
    model             TEXT NOT NULL DEFAULT '',
    updated_at        TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL DEFAULT ''
);
"""


# ============================== 基础设施 ==============================

def db_path_for(sessions_file) -> Path:
    """会话库路径：与 sessions.json 同目录，便于测试隔离与整体备份。"""
    return Path(sessions_file).with_name("sessions.db")


def _key(path: Path) -> str:
    return os.path.abspath(str(path))


def _connect(db_path: Path) -> sqlite3.Connection:
    """新建连接：自动提交模式（写事务显式 BEGIN），WAL 允许读写并发。"""
    conn = sqlite3.connect(str(db_path), timeout=15.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=15000")
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn


@contextmanager
def _write_tx(conn: sqlite3.Connection):
    """写事务：BEGIN IMMEDIATE 先拿写锁，异常回滚。"""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.rollback()
        raise
    else:
        conn.commit()


def ensure_ready(db_path: Path, legacy_json: Path | None = None) -> None:
    """确保库文件存在、表结构就绪、旧 JSON 已迁移（幂等，每进程一次）。"""
    key = _key(db_path)
    if key in _PREPARED:
        return
    with _PREPARE_LOCK:
        if key in _PREPARED:
            return
        db_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            conn = _connect(db_path)
            try:
                conn.executescript(_SCHEMA)
                _migrate_legacy(conn, db_path, legacy_json)
            finally:
                conn.close()
        except sqlite3.DatabaseError as exc:
            print(f"[会话] 会话库损坏，重建：{exc}")
            _rebuild(db_path, legacy_json)
        _PREPARED.add(key)


def _rebuild(db_path: Path, legacy_json: Path | None) -> None:
    """把损坏的库文件挪到 .corrupt 备份后重建，尽力保留可读数据来源。"""
    stamp = time.strftime("%Y%m%d%H%M%S")
    for suffix in ("", "-wal", "-shm"):
        src = Path(str(db_path) + suffix)
        if not src.exists():
            continue
        try:
            os.replace(src, Path(str(db_path) + f".corrupt-{stamp}{suffix}"))
        except OSError:
            try:
                src.unlink()
            except OSError:
                pass
    conn = _connect(db_path)
    try:
        conn.executescript(_SCHEMA)
        _migrate_legacy(conn, db_path, legacy_json)
    finally:
        conn.close()


def _migrate_legacy(conn: sqlite3.Connection, db_path: Path,
                    legacy_json: Path | None) -> None:
    """把旧 sessions.json 一次性迁入库；成功后旧文件改名 .bak 保留。"""
    row = conn.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()
    if row is not None:
        return
    conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('schema_version', ?)",
                 (str(SCHEMA_VERSION),))
    if legacy_json is None:
        return
    legacy = Path(legacy_json)
    if not legacy.is_file():
        return
    try:
        data = json.loads(legacy.read_text(encoding="utf-8"))
    except Exception as exc:
        # 与旧实现一致：读取失败按空会话处理，保留坏文件便于排查
        print(f"[会话] 读取 sessions.json 失败：{exc}")
        return
    sessions = data.get("sessions") if isinstance(data, dict) else None
    if not isinstance(sessions, list):
        sessions = []
    with _write_tx(conn):
        for sess in sessions:
            if isinstance(sess, dict) and sess.get("id"):
                _insert_session(conn, sess)
        conn.execute(
            "INSERT OR REPLACE INTO meta(key, value) VALUES('legacy_json_migrated', ?)",
            (str(int(time.time())),))
    backup = legacy.with_name(legacy.name + ".bak")
    try:
        os.replace(legacy, backup)
        print(f"[会话] 已迁移 {legacy.name} → {db_path.name}"
              f"（{len(sessions)} 个会话，旧文件备份为 {backup.name}）")
    except OSError as exc:
        print(f"[会话] 旧会话文件备份失败：{exc}")


# ============================== 编解码 ==============================

def _encode_ts(value) -> str:
    """时间字段落库：字符串原样存，毫秒整数等非字符串按 JSON 存以保留类型。"""
    if isinstance(value, str):
        return value
    if value is None:
        return ""
    try:
        return json.dumps(value, ensure_ascii=False)
    except (TypeError, ValueError):
        return str(value)


def _decode_ts(text) -> str | int | float:
    """读回时间字段：数字文本还原为 int/float，其余保持字符串。"""
    if text is None:
        return ""
    raw = str(text)
    if not raw:
        return ""
    body = raw[1:] if raw.startswith("-") else raw
    if body.isdigit():
        try:
            return int(raw)
        except ValueError:
            return raw
    if body.replace(".", "", 1).isdigit():
        try:
            return float(raw)
        except ValueError:
            return raw
    return raw


def _loads_obj(text):
    """解析 JSON 对象字段；空值或损坏时返回 None。"""
    if not text:
        return None
    try:
        obj = json.loads(text)
    except (TypeError, ValueError):
        return None
    return obj if isinstance(obj, dict) else None


def _dumps_obj(obj) -> str | None:
    if not isinstance(obj, dict) or not obj:
        return None
    return json.dumps(obj, ensure_ascii=False)


def _session_columns(sess: dict) -> tuple:
    """把会话字典拆成 sessions 表的一行（元数据 + extra JSON）。"""
    extra = {k: v for k, v in sess.items() if k not in _SESSION_COLUMNS}
    prefs = sess.get("ui_prefs")
    return (
        str(sess.get("id") or ""),
        "" if sess.get("name") is None else str(sess.get("name")),
        "" if sess.get("created_at") is None else str(sess.get("created_at")),
        _encode_ts(sess.get("updated_at")),
        "" if sess.get("assets_dir") is None else str(sess.get("assets_dir")),
        _dumps_obj(prefs),
        _dumps_obj(extra),
    )


def _message_refs(msg: dict) -> list:
    """提取一条消息对外部文件 / 临时媒体的引用（附件 key、临时媒体路径）。"""
    refs = []
    seen = set()
    for att in (msg.get("attachments") or []):
        if isinstance(att, dict) and att.get("key"):
            item = ("attach", str(att["key"]))
            if item not in seen:
                seen.add(item)
                refs.append(item)
    for ev in (msg.get("events") or []):
        meta = ev.get("metadata") if isinstance(ev, dict) else None
        if not isinstance(meta, dict):
            continue
        for field in ("images", "videos", "audios"):
            for it in (meta.get(field) or []):
                if (isinstance(it, dict) and it.get("path")
                        and it.get("storage") == "temp"):
                    item = ("temp", str(it["path"]))
                    if item not in seen:
                        seen.add(item)
                        refs.append(item)
    return refs


def _message_rows(sid: str, messages, start_mid: int = 0) -> tuple:
    """把消息列表编码为表行与引用行；mid 缺失 / 重复时按会话内自增补齐。"""
    rows = []
    refs = []
    seen = set()
    max_mid = start_mid
    for msg in messages or []:
        if not isinstance(msg, dict):
            continue
        try:
            mid = int(msg.get("mid") or 0)
        except (TypeError, ValueError):
            mid = 0
        if mid <= start_mid or mid in seen:
            mid = max_mid + 1
        content = msg.get("content")
        data = {k: v for k, v in msg.items() if k not in _MESSAGE_COLUMNS}
        if isinstance(content, str) or content is None:
            content_col = content or ""
        else:
            # 多模态消息的 content 是结构化列表：单独成列会丢失类型，放回 data JSON
            content_col = ""
            data["content"] = content
        rows.append((sid, mid, str(msg.get("role") or ""), content_col,
                     json.dumps(data, ensure_ascii=False) if data else "{}"))
        for kind, ref in _message_refs(msg):
            refs.append((sid, mid, kind, ref))
        seen.add(mid)
        max_mid = max(max_mid, mid)
    return rows, refs


def _decode_message(row) -> dict:
    out = {"mid": int(row["mid"]), "role": row["role"], "content": row["content"]}
    extra = _loads_obj(row["data"])
    if extra:
        out.update(extra)
    return out


def _decode_session(row, messages: list) -> dict:
    out = {
        "id": row["id"],
        "name": row["name"],
        "created_at": row["created_at"],
        "updated_at": _decode_ts(row["updated_at"]),
        "messages": messages,
    }
    if row["assets_dir"]:
        out["assets_dir"] = row["assets_dir"]
    extra = _loads_obj(row["extra"])
    if extra:
        out.update(extra)
    prefs = _loads_obj(row["ui_prefs"])
    if isinstance(prefs, dict):
        out["ui_prefs"] = prefs
    return out


def _insert_session(conn: sqlite3.Connection, sess: dict) -> None:
    """写入一个完整会话（同 sid 旧数据整体替换），须在调用方事务内执行。"""
    sid, name, created, updated, assets, prefs, extra = _session_columns(sess)
    rows, refs = _message_rows(sid, sess.get("messages") or [])
    conn.execute("DELETE FROM messages WHERE sid = ?", (sid,))
    conn.execute("DELETE FROM message_refs WHERE sid = ?", (sid,))
    conn.execute("DELETE FROM session_summaries WHERE sid = ?", (sid,))
    conn.execute("DELETE FROM sessions WHERE id = ?", (sid,))
    conn.execute(
        "INSERT INTO sessions(id, name, created_at, updated_at, assets_dir,"
        " ui_prefs, extra, msg_count) VALUES(?,?,?,?,?,?,?,?)",
        (sid, name, created, updated, assets, prefs, extra, len(rows)))
    conn.executemany(
        "INSERT INTO messages(sid, mid, role, content, data) VALUES(?,?,?,?,?)", rows)
    if refs:
        conn.executemany(
            "INSERT INTO message_refs(sid, mid, kind, ref) VALUES(?,?,?,?)", refs)


# ============================== 读接口 ==============================

def load_all(db_path: Path, legacy_json: Path | None = None) -> dict:
    """加载全部会话（含消息）；仅兼容接口与对账使用，业务查询应走细分接口。"""
    ensure_ready(db_path, legacy_json)
    conn = _connect(db_path)
    try:
        rows = conn.execute("SELECT * FROM sessions ORDER BY rowid").fetchall()
        grouped: dict[str, list] = {}
        for msg in conn.execute(
                "SELECT sid, mid, role, content, data FROM messages ORDER BY sid, mid"):
            grouped.setdefault(msg["sid"], []).append(_decode_message(msg))
        return {"sessions": [_decode_session(r, grouped.get(r["id"], [])) for r in rows]}
    finally:
        conn.close()


def load_metadata(db_path: Path, legacy_json: Path | None = None) -> list:
    """只读会话元数据（不含消息），供目录对账等只需要元信息的场景。"""
    ensure_ready(db_path, legacy_json)
    conn = _connect(db_path)
    try:
        rows = conn.execute("SELECT * FROM sessions ORDER BY rowid").fetchall()
        return [_decode_session(r, []) for r in rows]
    finally:
        conn.close()


def list_summaries(db_path: Path, legacy_json: Path | None = None) -> list:
    """会话摘要：只读元数据列，消息条数取冗余列，不触碰消息表。"""
    ensure_ready(db_path, legacy_json)
    conn = _connect(db_path)
    try:
        rows = conn.execute(
            "SELECT id, name, created_at, updated_at, msg_count"
            " FROM sessions ORDER BY rowid").fetchall()
        return [{
            "id": r["id"],
            "name": r["name"],
            "created_at": r["created_at"],
            "updated_at": _decode_ts(r["updated_at"]),
            "msg_count": int(r["msg_count"] or 0),
        } for r in rows]
    finally:
        conn.close()


def get_session(db_path: Path, legacy_json: Path | None, sid: str) -> dict | None:
    """按主键读取单个会话（含消息），只扫描该会话的消息行。"""
    ensure_ready(db_path, legacy_json)
    conn = _connect(db_path)
    try:
        row = conn.execute("SELECT * FROM sessions WHERE id = ?", (sid,)).fetchone()
        if row is None:
            return None
        msgs = [_decode_message(m) for m in conn.execute(
            "SELECT sid, mid, role, content, data FROM messages"
            " WHERE sid = ? ORDER BY mid", (sid,))]
        return _decode_session(row, msgs)
    finally:
        conn.close()


def get_session_meta(db_path: Path, legacy_json: Path | None, sid: str) -> dict | None:
    """按主键读取单会话元数据（messages 恒为空列表，供改名 / 删除等场景）。"""
    ensure_ready(db_path, legacy_json)
    conn = _connect(db_path)
    try:
        row = conn.execute("SELECT * FROM sessions WHERE id = ?", (sid,)).fetchone()
        return None if row is None else _decode_session(row, [])
    finally:
        conn.close()


def session_exists(db_path: Path, legacy_json: Path | None, sid: str) -> bool:
    """存在性判断：主键索引直接命中，不读消息。"""
    if not sid:
        return False
    ensure_ready(db_path, legacy_json)
    conn = _connect(db_path)
    try:
        return conn.execute("SELECT 1 FROM sessions WHERE id = ? LIMIT 1",
                            (sid,)).fetchone() is not None
    finally:
        conn.close()


def get_assets_dir(db_path: Path, legacy_json: Path | None, sid: str) -> str | None:
    """读取会话资产目录名；会话不存在返回 None。"""
    if not sid:
        return None
    ensure_ready(db_path, legacy_json)
    conn = _connect(db_path)
    try:
        row = conn.execute("SELECT assets_dir FROM sessions WHERE id = ?",
                           (sid,)).fetchone()
        if row is None:
            return None
        return row["assets_dir"] or ""
    finally:
        conn.close()


def get_ui_prefs(db_path: Path, legacy_json: Path | None, sid: str) -> dict | None:
    """读取会话输入区配置；未保存过返回 None。"""
    if not sid:
        return None
    ensure_ready(db_path, legacy_json)
    conn = _connect(db_path)
    try:
        row = conn.execute("SELECT ui_prefs FROM sessions WHERE id = ?",
                           (sid,)).fetchone()
        return None if row is None else _loads_obj(row["ui_prefs"])
    finally:
        conn.close()


def _decode_summary(row) -> dict:
    """把 session_summaries 一行解码为摘要记录。"""
    try:
        mids = json.loads(row["covered_user_mids"] or "[]")
    except (TypeError, ValueError):
        mids = []
    if not isinstance(mids, list):
        mids = []
    return {
        "summary": row["summary"] or "",
        "covered_rounds": int(row["covered_rounds"] or 0),
        "covered_user_mids": mids,
        "watermark_mid": int(row["watermark_mid"] or 0),
        "source_chars": int(row["source_chars"] or 0),
        "summary_chars": int(row["summary_chars"] or 0),
        "model": row["model"] or "",
        "updated_at": row["updated_at"] or "",
    }


def get_summary(db_path: Path, legacy_json: Path | None, sid: str) -> dict | None:
    """读取会话的历史压缩摘要；无记录返回 None。"""
    if not sid:
        return None
    ensure_ready(db_path, legacy_json)
    conn = _connect(db_path)
    try:
        row = conn.execute("SELECT * FROM session_summaries WHERE sid = ?",
                           (sid,)).fetchone()
        return None if row is None else _decode_summary(row)
    finally:
        conn.close()


def count_sessions(db_path: Path, legacy_json: Path | None = None) -> int:
    ensure_ready(db_path, legacy_json)
    conn = _connect(db_path)
    try:
        row = conn.execute("SELECT COUNT(*) AS c FROM sessions").fetchone()
        return int(row["c"] or 0)
    finally:
        conn.close()


def has_role(db_path: Path, legacy_json: Path | None, sid: str, role: str) -> bool:
    """会话内是否存在指定角色的消息（走 (sid, role) 索引，不读正文）。"""
    if not sid:
        return False
    ensure_ready(db_path, legacy_json)
    conn = _connect(db_path)
    try:
        return conn.execute(
            "SELECT 1 FROM messages WHERE sid = ? AND role = ? LIMIT 1",
            (sid, role)).fetchone() is not None
    finally:
        conn.close()


def has_ref(db_path: Path, legacy_json: Path | None, sid: str,
            kind: str, ref: str) -> bool:
    """消息是否引用某个外部文件 / 临时媒体（(sid, ref) 索引精确命中）。"""
    if not sid or not ref:
        return False
    ensure_ready(db_path, legacy_json)
    conn = _connect(db_path)
    try:
        return conn.execute(
            "SELECT 1 FROM message_refs WHERE sid = ? AND kind = ? AND ref = ? LIMIT 1",
            (sid, kind, ref)).fetchone() is not None
    finally:
        conn.close()


def mentions_text(db_path: Path, legacy_json: Path | None, sid: str, key: str) -> bool:
    """消息正文 / 事件输出中是否出现某个 key（按 URL 解码后比对）。

    只比对正文与事件 output 字段，与旧实现的引用语义完全一致：事件 metadata
    里的资产路径（storage=asset）不算引用，只有临时结果才参与。
    """
    if not sid or not key:
        return False
    ensure_ready(db_path, legacy_json)
    conn = _connect(db_path)
    try:
        for row in conn.execute(
                "SELECT content, data FROM messages WHERE sid = ?", (sid,)):
            if key in unquote(row["content"] or ""):
                return True
            data = _loads_obj(row["data"])
            if not data:
                continue
            if key in unquote(str(data.get("content") or "")):
                return True
            for ev in (data.get("events") or []):
                if (isinstance(ev, dict)
                        and key in unquote(str(ev.get("output") or ""))):
                    return True
        return False
    finally:
        conn.close()


# ============================== 写接口 ==============================

def replace_all(db_path: Path, legacy_json: Path | None, sessions: list) -> None:
    """整体替换全部会话（兼容旧 _save_sessions 语义，单事务原子完成）。"""
    ensure_ready(db_path, legacy_json)
    conn = _connect(db_path)
    try:
        with _write_tx(conn):
            conn.execute("DELETE FROM message_refs")
            conn.execute("DELETE FROM messages")
            conn.execute("DELETE FROM session_summaries")
            conn.execute("DELETE FROM sessions")
            for sess in sessions or []:
                if isinstance(sess, dict) and sess.get("id"):
                    _insert_session(conn, sess)
    finally:
        conn.close()


def insert_session(db_path: Path, legacy_json: Path | None, sess: dict) -> bool:
    """写入 / 覆盖单个会话（元数据 + 消息 + 引用索引，单事务）。"""
    if not isinstance(sess, dict) or not sess.get("id"):
        return False
    ensure_ready(db_path, legacy_json)
    conn = _connect(db_path)
    try:
        with _write_tx(conn):
            _insert_session(conn, sess)
        return True
    finally:
        conn.close()


def update_session(db_path: Path, legacy_json: Path | None, sid: str,
                   fields: dict) -> bool:
    """按主键更新会话元数据字段（列名走白名单），返回是否命中。"""
    if not sid or not isinstance(fields, dict):
        return False
    sets = []
    values = []
    for key, value in fields.items():
        if key not in _UPDATABLE_COLUMNS:
            continue
        if key == "ui_prefs":
            value = _dumps_obj(value)
        elif key == "extra":
            value = _dumps_obj(value)
        elif key == "updated_at":
            value = _encode_ts(value)
        elif key == "msg_count":
            value = int(value or 0)
        else:
            value = "" if value is None else str(value)
        sets.append(f"{key} = ?")
        values.append(value)
    if not sets:
        return False
    ensure_ready(db_path, legacy_json)
    conn = _connect(db_path)
    try:
        with _write_tx(conn):
            values.append(sid)
            cur = conn.execute(
                f"UPDATE sessions SET {', '.join(sets)} WHERE id = ?", values)
            return cur.rowcount > 0
    finally:
        conn.close()


def set_ui_prefs(db_path: Path, legacy_json: Path | None, sid: str,
                 prefs: dict) -> bool:
    """覆盖保存会话输入区配置（不刷新 updated_at，避免影响排序）。"""
    if not isinstance(prefs, dict):
        return False
    return update_session(db_path, legacy_json, sid, {"ui_prefs": prefs})


def delete_session_row(db_path: Path, legacy_json: Path | None, sid: str) -> bool:
    """删除会话及其消息 / 引用索引，返回是否存在并删除。"""
    if not sid:
        return False
    ensure_ready(db_path, legacy_json)
    conn = _connect(db_path)
    try:
        with _write_tx(conn):
            conn.execute("DELETE FROM message_refs WHERE sid = ?", (sid,))
            conn.execute("DELETE FROM messages WHERE sid = ?", (sid,))
            conn.execute("DELETE FROM session_summaries WHERE sid = ?", (sid,))
            cur = conn.execute("DELETE FROM sessions WHERE id = ?", (sid,))
            return cur.rowcount > 0
    finally:
        conn.close()


def append_messages(db_path: Path, legacy_json: Path | None, sid: str,
                    messages: list, updated_at: str = "") -> bool:
    """向会话追加消息（只写新增行并累加 msg_count，不重写历史消息）。"""
    if not sid or not messages:
        return False
    ensure_ready(db_path, legacy_json)
    conn = _connect(db_path)
    try:
        with _write_tx(conn):
            if conn.execute("SELECT 1 FROM sessions WHERE id = ?", (sid,)).fetchone() is None:
                return False
            row = conn.execute("SELECT COALESCE(MAX(mid), 0) AS m FROM messages"
                               " WHERE sid = ?", (sid,)).fetchone()
            rows, refs = _message_rows(sid, messages, start_mid=int(row["m"]))
            if not rows:
                return False
            conn.executemany(
                "INSERT INTO messages(sid, mid, role, content, data) VALUES(?,?,?,?,?)",
                rows)
            if refs:
                conn.executemany(
                    "INSERT INTO message_refs(sid, mid, kind, ref) VALUES(?,?,?,?)",
                    refs)
            conn.execute(
                "UPDATE sessions SET msg_count = msg_count + ?, updated_at = ?"
                " WHERE id = ?",
                (len(rows), _encode_ts(updated_at), sid))
            return True
    finally:
        conn.close()


def delete_messages_by_ref(db_path: Path, legacy_json: Path | None, sid: str,
                           kind: str, refs, role: str = "",
                           updated_at: str = "") -> int:
    """删除引用了指定 key 的消息，返回删除条数（同步清理引用索引与计数）。"""
    keys = [str(k) for k in (refs or []) if str(k)]
    if not sid or not keys:
        return 0
    ensure_ready(db_path, legacy_json)
    targets = set()
    conn = _connect(db_path)
    try:
        for i in range(0, len(keys), _IN_CHUNK):
            chunk = keys[i:i + _IN_CHUNK]
            marks = ",".join("?" * len(chunk))
            for row in conn.execute(
                    f"SELECT DISTINCT mid FROM message_refs"
                    f" WHERE sid = ? AND kind = ? AND ref IN ({marks})",
                    [sid, kind] + chunk):
                targets.add(int(row["mid"]))
        if not targets:
            return 0
        mids = sorted(targets)
        with _write_tx(conn):
            removed = 0
            for i in range(0, len(mids), _IN_CHUNK):
                chunk = mids[i:i + _IN_CHUNK]
                marks = ",".join("?" * len(chunk))
                sql = f"DELETE FROM messages WHERE sid = ? AND mid IN ({marks})"
                params = [sid] + chunk
                if role:
                    sql += " AND role = ?"
                    params.append(role)
                removed += conn.execute(sql, params).rowcount
                conn.execute(
                    f"DELETE FROM message_refs WHERE sid = ? AND mid IN ({marks})",
                    [sid] + chunk)
            conn.execute(
                "UPDATE sessions SET msg_count ="
                " (SELECT COUNT(*) FROM messages WHERE sid = ?), updated_at = ?"
                " WHERE id = ?",
                (sid, _encode_ts(updated_at), sid))
        return removed
    finally:
        conn.close()


def save_summary(db_path: Path, legacy_json: Path | None, sid: str,
                 record: dict) -> bool:
    """覆盖写入会话的历史压缩摘要（sid 主键，一行一份滚动摘要）。"""
    if not sid or not isinstance(record, dict):
        return False
    summary = str(record.get("summary") or "")
    if not summary.strip():
        return False
    covered = record.get("covered_user_mids") or []
    if not isinstance(covered, (list, tuple)):
        covered = []
    try:
        covered_rounds = int(record.get("covered_rounds") or 0)
    except (TypeError, ValueError):
        covered_rounds = 0
    try:
        watermark = int(record.get("watermark_mid") or 0)
    except (TypeError, ValueError):
        watermark = 0
    ensure_ready(db_path, legacy_json)
    conn = _connect(db_path)
    try:
        with _write_tx(conn):
            conn.execute(
                "INSERT OR REPLACE INTO session_summaries"
                "(sid, summary, covered_rounds, covered_user_mids, watermark_mid,"
                " source_chars, summary_chars, model, updated_at)"
                " VALUES(?,?,?,?,?,?,?,?,?)",
                (sid, summary, covered_rounds,
                 json.dumps(list(covered), ensure_ascii=False),
                 watermark,
                 int(record.get("source_chars") or 0),
                 int(record.get("summary_chars") or len(summary)),
                 str(record.get("model") or ""),
                 str(record.get("updated_at") or "")))
        return True
    finally:
        conn.close()


def delete_summary(db_path: Path, legacy_json: Path | None, sid: str) -> bool:
    """删除会话的历史压缩摘要，返回是否命中原记录。"""
    if not sid:
        return False
    ensure_ready(db_path, legacy_json)
    conn = _connect(db_path)
    try:
        with _write_tx(conn):
            cur = conn.execute("DELETE FROM session_summaries WHERE sid = ?", (sid,))
            return cur.rowcount > 0
    finally:
        conn.close()
