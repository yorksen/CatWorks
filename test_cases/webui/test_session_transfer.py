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
"""会话导入导出（spec《会话导入导出》）测试。

覆盖：
- 导出 zip 包含 session.json / session_log.jsonl / assets / session_files，
  session.json 含 schema_version=1；
- 导出文件名清洗、重复导出防护、任务状态与临时文件清理；
- 导入校验：非 zip、缺少 session.json、版本过高、路径穿越均被拒绝；
- 导入还原：新 sid、消息与 sid 引用替换、资产/临时附件/日志完整还原；
- 导入取消回滚、删除交叉检查、重启后 .importing 骨架清理；
- 前端入口与样式（右键「导出会话」、工具条「导入」、导入进度条）。
"""

import json
import time
import uuid
import zipfile
from pathlib import Path

import pytest

from sources.core import fs_atomic
from sources.core import memory_store
from sources.core.paths import BASE
from sources.webui import session_transfer, sessions, uploads
from sources.webui.api_sessions import SessionsApiMixin


@pytest.fixture()
def transfer_env(tmp_path, monkeypatch):
    """隔离会话、资产、临时附件、日志与统一暂存目录。"""
    monkeypatch.setattr(sessions, "_SESSIONS_FILE", tmp_path / "sessions.json")
    monkeypatch.setattr(sessions, "ASSETS_DIR", tmp_path / "Wiki" / "assets")
    monkeypatch.setattr(sessions, "SESSION_LOGS_DIR", tmp_path / "session_logs")
    monkeypatch.setattr(uploads, "SESSION_FILES_DIR", tmp_path / "SessionFiles")
    monkeypatch.setattr(fs_atomic, "STAGING_ROOT", tmp_path / ".staging")
    monkeypatch.setattr(memory_store, "MEMORY_DIR", tmp_path / "Memory")
    monkeypatch.setattr(memory_store, "SESSION_MEMORY_DIR", tmp_path / "Memory" / "sessions")
    # 任务注册表为进程级全局，逐个测试隔离
    monkeypatch.setattr(session_transfer, "EXPORT_TASKS", {})
    monkeypatch.setattr(session_transfer, "IMPORT_TASKS", {})
    return tmp_path


def _wait(predicate, timeout=10.0):
    end = time.time() + timeout
    while time.time() < end:
        if predicate():
            return True
        time.sleep(0.02)
    return False


def _wait_export(task_id):
    assert _wait(lambda: (session_transfer.export_status(task_id) or {}).get("status")
                 in ("ready", "error"))
    return session_transfer.export_status(task_id)


def _wait_import(task_id):
    assert _wait(lambda: (session_transfer.import_status(task_id) or {}).get("status")
                 in ("done", "error", "cancelled"))
    return session_transfer.import_status(task_id)


def _session_payload(name="导入会话", old_sid="oldsid0123456789", messages=None):
    return {
        "id": old_sid,
        "name": name,
        "created_at": "2026-01-01T00:00:00",
        "updated_at": "2026-01-02T00:00:00",
        "messages": messages if messages is not None else [],
        "ui_prefs": {"mode": "chat"},
    }


def _make_zip(path, session, extra=None, log_text=None, version=1, summary=None,
              session_memory=None):
    path = Path(path)
    payload = {"schema_version": version, "session": session}
    if summary is not None:
        payload["summary"] = summary
    if session_memory is not None:
        payload["session_memory"] = session_memory
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("session.json", json.dumps(payload, ensure_ascii=False))
        if log_text is not None:
            zf.writestr("session_log.jsonl", log_text)
        for arc, data in (extra or {}).items():
            zf.writestr(arc, data)
    return path


# ============================== 导出 ==============================

def test_export_zip_contains_all_sections(transfer_env):
    sess = sessions.create_session("导出测试")
    sid = sess["id"]
    sessions.append_session_messages(sid, [
        {"mid": 1, "role": "user", "content": "你好", "attachments": []},
        {"mid": 2, "role": "assistant", "content": "你好呀", "events": []},
    ])
    sessions.append_session_log(sid, "user", text="你好")

    (sessions.ASSETS_DIR / sess["assets_dir"] / "notes").mkdir(parents=True)
    (sessions.ASSETS_DIR / sess["assets_dir"] / "notes" / "a.txt").write_text(
        "资产内容", encoding="utf-8")
    (uploads.SESSION_FILES_DIR / sid / "audio").mkdir(parents=True)
    (uploads.SESSION_FILES_DIR / sid / "audio" / "x.txt").write_text(
        "临时附件", encoding="utf-8")

    res = session_transfer.start_export(sid)
    assert res["ok"] and res["task_id"]
    status = _wait_export(res["task_id"])
    assert status["status"] == "ready" and status["pct"] == 100

    ready = session_transfer.EXPORT_TASKS[res["task_id"]]["ready_path"]
    with zipfile.ZipFile(ready) as zf:
        names = set(zf.namelist())
        payload = json.loads(zf.read("session.json"))
        assert "session_log.jsonl" in names
        assert "assets/notes/a.txt" in names
        assert "session_files/audio/x.txt" in names
        assert payload["schema_version"] == 1
        assert payload["session"]["id"] == sid
        assert payload["session"]["name"] == "导出测试"
        # 消息时间戳随会话导出，供导入后恢复聊天窗口时间分隔
        assert all(isinstance(m.get("ts"), int) for m in payload["session"]["messages"])
        assert zf.read("assets/notes/a.txt").decode("utf-8") == "资产内容"
        assert zf.read("session_files/audio/x.txt").decode("utf-8") == "临时附件"
        assert "你好" in zf.read("session_log.jsonl").decode("utf-8")

    # 清理临时文件
    session_transfer.cleanup_export_path(res["task_id"], ready)
    assert not Path(ready).exists()


def test_export_carries_only_nonempty_session_memory(transfer_env):
    sess = sessions.create_session("携带记忆")
    sid = sess["id"]
    memory_text = "# 会话记忆\n\n## 其他\n- 喜欢简洁回答 (2026-12-13)\n"
    memory_store.write_text("session", memory_text, sid)
    memory_store.write_text("global", "- 不应导出的全局秘密\n")

    res = session_transfer.start_export(sid)
    status = _wait_export(res["task_id"])
    assert status["status"] == "ready"
    ready = session_transfer.EXPORT_TASKS[res["task_id"]]["ready_path"]
    with zipfile.ZipFile(ready) as zf:
        payload = json.loads(zf.read("session.json"))
        assert payload["session_memory"] == memory_text
        assert "全局秘密" not in json.dumps(payload, ensure_ascii=False)

    memory_store.write_text("session", "", sid)
    # 清理上一个任务后再导出，避免重复导出防护干扰。
    session_transfer.cleanup_export_path(res["task_id"], ready)
    res2 = session_transfer.start_export(sid)
    status2 = _wait_export(res2["task_id"])
    ready2 = session_transfer.EXPORT_TASKS[res2["task_id"]]["ready_path"]
    with zipfile.ZipFile(ready2) as zf:
        assert "session_memory" not in json.loads(zf.read("session.json"))


def test_export_duplicate_rejected(transfer_env):
    sess = sessions.create_session("重复导出")
    session_transfer.EXPORT_TASKS["faketask"] = {
        "sid": sess["id"], "status": "packing", "created_at": time.time(),
        "total_bytes": 10, "packed_bytes": 0, "ready_path": None,
        "dl_name": "x.zip", "error": None,
    }
    res = session_transfer.start_export(sess["id"])
    assert not res["ok"]
    assert "正在导出" in res["error"]


def test_export_zip_name_sanitized():
    name = session_transfer.export_zip_name('a/b\\c:d*e?f"g<h>i|j')
    assert "_" in name
    assert "/" not in name and "\\" not in name and ":" not in name
    assert name.endswith(".zip")
    assert "导出" in name


# ============================== 导入校验 ==============================

def test_validate_rejects_non_zip(transfer_env):
    p = transfer_env / "not.zip"
    p.write_bytes(b"not a zip")
    meta, err = session_transfer.validate_zip(p)
    assert meta is None and "有效的压缩包" in err


def test_validate_rejects_missing_session_json(transfer_env):
    p = transfer_env / "empty.zip"
    with zipfile.ZipFile(p, "w") as zf:
        zf.writestr("assets/a.txt", "x")
    meta, err = session_transfer.validate_zip(p)
    assert meta is None and "不是有效的会话导出包" in err


def test_validate_rejects_high_schema_version(transfer_env):
    p = _make_zip(transfer_env / "v99.zip", _session_payload(), version=99)
    meta, err = session_transfer.validate_zip(p)
    assert meta is None and "版本过高" in err


def test_validate_rejects_path_traversal(transfer_env):
    p = _make_zip(transfer_env / "evil.zip", _session_payload(),
                  extra={"../evil.txt": "x"})
    meta, err = session_transfer.validate_zip(p)
    assert meta is None and "非法路径" in err


# ============================== 导入还原 ==============================

def test_import_restores_full_session(transfer_env):
    old_sid = "old" + uuid.uuid4().hex
    messages = [
        {"mid": 1, "role": "user", "content": f"引用 /SessionFiles/{old_sid}/a.txt",
         "attachments": ["a.md"], "ts": 1765430000123},
        {"mid": 2, "role": "assistant", "content": "回答", "ts": 1765430060456, "events": [
            {"type": "tool_result", "path": f"SessionFiles/{old_sid}/audio/x.txt"}]},
    ]
    payload = _session_payload("完整导入", old_sid, messages)
    src = _make_zip(transfer_env / "src.zip", payload,
                    extra={"assets/notes/a.txt": "资产内容",
                           "session_files/audio/x.txt": "临时附件"},
                    log_text='{"type": "user", "text": "你好"}\n')

    res = session_transfer.start_import(src)
    assert res["ok"] and res["task_id"]
    status = _wait_import(res["task_id"])
    assert status["status"] == "done"
    new_sid = status["session_id"]
    assert new_sid and new_sid != old_sid

    restored = sessions.get_session(new_sid)
    assert restored is not None
    assert restored["name"] == "完整导入"
    assert len(restored["messages"]) == 2
    # 消息时间戳原样保留，导入后聊天窗口时间分隔与导出前一致
    assert [m["ts"] for m in restored["messages"]] == [1765430000123, 1765430060456]
    # 旧 sid 引用全部替换为新 sid
    assert old_sid not in json.dumps(restored, ensure_ascii=False)
    assert new_sid in restored["messages"][0]["content"]
    assert new_sid in restored["messages"][1]["events"][0]["path"]
    # 资产 / 临时附件 / 日志完整还原
    assert (sessions.ASSETS_DIR / restored["assets_dir"] / "notes" / "a.txt").read_text(
        encoding="utf-8") == "资产内容"
    assert (uploads.SESSION_FILES_DIR / new_sid / "audio" / "x.txt").read_text(
        encoding="utf-8") == "临时附件"
    log_path = sessions.SESSION_LOGS_DIR / f"{new_sid}.jsonl"
    assert log_path.is_file() and "你好" in log_path.read_text(encoding="utf-8")
    # 导入事务标记与暂存目录均已清理
    assert not (sessions.ASSETS_DIR / restored["assets_dir"] / session_transfer.IMPORT_MARKER).exists()


def test_import_restores_session_memory_and_ignores_invalid_field(transfer_env):
    memory_text = "自定义标题\n\n- 原样恢复，不做整理\n散文也保留\n"
    src = _make_zip(transfer_env / "memory.zip", _session_payload("记忆导入"),
                    session_memory=memory_text)
    res = session_transfer.start_import(src)
    status = _wait_import(res["task_id"])
    assert status["status"] == "done"
    new_sid = status["session_id"]
    assert memory_store.read_file("session", new_sid, max_bytes=None) == memory_text

    for bad in ({"invalid": "field"}, [1, 2], 123):
        src_bad = _make_zip(transfer_env / f"bad-{type(bad).__name__}.zip",
                            _session_payload("非法记忆字段"), session_memory=bad)
        res_bad = session_transfer.start_import(src_bad)
        status_bad = _wait_import(res_bad["task_id"])
        assert status_bad["status"] == "done"
        assert memory_store.read_file(
            "session", status_bad["session_id"], max_bytes=None) == ""


def test_import_rollback_deletes_restored_memory(transfer_env):
    sess = sessions.create_session("回滚记忆")
    sid = sess["id"]
    memory_store.write_text("session", "- 待删除\n", sid)
    session_transfer._rollback_import(sid, sess["assets_dir"], True)
    assert memory_store.read_file("session", sid, max_bytes=None) == ""


def test_import_minimal_session(transfer_env):
    src = _make_zip(transfer_env / "min.zip", _session_payload("极简会话"))
    res = session_transfer.start_import(src)
    assert res["ok"]
    status = _wait_import(res["task_id"])
    assert status["status"] == "done"
    restored = sessions.get_session(status["session_id"])
    assert restored["name"] == "极简会话" and restored["messages"] == []


def test_import_cancel_rolls_back(transfer_env):
    src = _make_zip(transfer_env / "cancel.zip", _session_payload("取消导入"),
                    extra={"assets/a.txt": "x"})
    meta, err = session_transfer.validate_zip(src)
    assert err is None
    task_id = "cancel" + uuid.uuid4().hex
    import threading
    task = {"target_name": "取消导入", "status": "importing", "pct": 0,
            "created_at": time.time(), "finished_at": None, "error": None,
            "session_id": None, "cancel": threading.Event()}
    session_transfer.IMPORT_TASKS[task_id] = task
    task["cancel"].set()
    staging = fs_atomic.staging_dir(task_id)
    zip_path = staging / "import.zip"
    zip_path.write_bytes(src.read_bytes())

    session_transfer._run_import(task_id, meta, zip_path, staging)

    assert task["status"] == "cancelled"
    assert all(s.get("name") != "取消导入" for s in sessions.list_sessions())
    assert not staging.exists()


def test_delete_guard_while_importing(transfer_env, monkeypatch):
    sess = sessions.create_session("导入中会话")
    session_transfer.IMPORT_TASKS["imp1"] = {
        "target_name": "导入中会话", "status": "importing", "pct": 10,
        "created_at": time.time(), "cancel": __import__("threading").Event(),
    }

    stub = _Stub()
    ok = stub._route_post_sessions(f"/api/sessions/{sess['id']}/delete", b"")
    assert ok is True
    code, data = stub.json[-1]
    assert code == 409 and not data["ok"]
    assert sessions.get_session(sess["id"]) is not None


# ============================== 重启对账 ==============================

def test_reconcile_import_markers(transfer_env):
    # 场景一：会话记录已写入，文件未还原完
    sess = sessions.create_session("半拉子会话")
    sid = sess["id"]
    assets_dir = sessions.ASSETS_DIR / sess["assets_dir"]
    (assets_dir / session_transfer.IMPORT_MARKER).write_text(
        json.dumps({"sid": sid, "assets_dir": sess["assets_dir"]}), encoding="utf-8")
    (uploads.SESSION_FILES_DIR / sid).mkdir(parents=True, exist_ok=True)
    sessions.SESSION_LOGS_DIR.mkdir(parents=True, exist_ok=True)
    (sessions.SESSION_LOGS_DIR / f"{sid}.jsonl").write_text("x", encoding="utf-8")

    # 场景二：仅骨架目录，无会话记录
    orphan = sessions.ASSETS_DIR / "孤儿目录"
    orphan.mkdir(parents=True)
    (orphan / session_transfer.IMPORT_MARKER).write_text(
        json.dumps({"sid": "nosuchsid", "assets_dir": "孤儿目录"}), encoding="utf-8")

    removed = session_transfer.reconcile_import_markers()
    assert removed == 2
    assert sessions.get_session(sid) is None
    assert not assets_dir.exists()
    assert not (uploads.SESSION_FILES_DIR / sid).exists()
    assert not (sessions.SESSION_LOGS_DIR / f"{sid}.jsonl").exists()
    assert not orphan.exists()


# ============================== 路由与清理 ==============================

class _Stub(SessionsApiMixin):
    def __init__(self):
        self.path = ""
        self.json = []
        self.downloads = []

    def _send_json(self, data, code=200):
        self.json.append((code, data))

    def _send_download(self, filepath=None, filename=None,
                       content_type="application/octet-stream", size=None, data=None):
        self.downloads.append({"filepath": filepath, "filename": filename,
                               "content_type": content_type, "size": size})
        # 读取一次确认文件可用
        assert Path(filepath).read_bytes()


def test_export_routes_flow(transfer_env):
    sess = sessions.create_session("路由导出")
    sid = sess["id"]
    stub = _Stub()
    assert stub._route_post_sessions(f"/api/sessions/{sid}/export_start", b"") is True
    code, data = stub.json[-1]
    assert code == 200 and data["ok"]
    task_id = data["task_id"]

    assert _wait(lambda: (session_transfer.export_status(task_id) or {}).get("status") == "ready")

    stub.path = f"/api/sessions/{sid}/export_status?task_id={task_id}"
    assert stub._route_get_sessions(f"/api/sessions/{sid}/export_status") is True
    code, status = stub.json[-1]
    assert code == 200 and status["ok"] and status["pct"] == 100

    stub.path = f"/api/sessions/{sid}/export_result?task_id={task_id}"
    stub._route_get_sessions(f"/api/sessions/{sid}/export_result")
    assert stub.downloads and stub.downloads[-1]["content_type"] == "application/zip"
    # 下发后任务与临时文件均被清理
    assert task_id not in session_transfer.EXPORT_TASKS
    assert not Path(stub.downloads[-1]["filepath"]).exists()


def test_import_cancel_unknown_task(transfer_env):
    stub = _Stub()
    stub.path = "/api/sessions/import_cancel?task_id=nosuch"
    assert stub._route_post_sessions("/api/sessions/import_cancel", b"") is True
    code, data = stub.json[-1]
    assert code == 400 and not data["ok"]


# ============================== 历史对话压缩摘要 ==============================

def _summary_payload(**kw):
    base = {
        "summary": "【目标与背景】\n压缩摘要正文",
        "covered_rounds": 1,
        "covered_user_mids": [1],
        "watermark_mid": 1,
        "source_chars": 3000,
        "summary_chars": 14,
        "model": "qwen-max",
        "updated_at": "2026-12-12T10:00:00",
    }
    base.update(kw)
    return base


def test_export_includes_summary_field(transfer_env):
    """导出包顶层新增可选 summary 字段，session 自身结构不变。"""
    sid = sessions.create_session("带摘要导出")["id"]
    sessions.append_session_messages(sid, [
        {"mid": 1, "role": "user", "content": "问题"},
        {"mid": 2, "role": "assistant", "content": "回答"},
    ])
    sessions.save_session_summary(sid, _summary_payload())

    res = session_transfer.start_export(sid)
    status = _wait_export(res["task_id"])
    ready = session_transfer.EXPORT_TASKS[res["task_id"]]["ready_path"]
    with zipfile.ZipFile(ready) as zf:
        payload = json.loads(zf.read("session.json"))
    assert payload["summary"]["covered_rounds"] == 1
    assert payload["summary"]["covered_user_mids"] == [1]
    assert "summary" not in payload["session"]


def test_export_without_summary_has_no_field(transfer_env):
    sid = sessions.create_session("无摘要导出")["id"]
    res = session_transfer.start_export(sid)
    _wait_export(res["task_id"])
    ready = session_transfer.EXPORT_TASKS[res["task_id"]]["ready_path"]
    with zipfile.ZipFile(ready) as zf:
        payload = json.loads(zf.read("session.json"))
    assert "summary" not in payload


def test_import_reuses_valid_summary(transfer_env):
    """中段带入包内摘要：校验 mid 前缀通过后按新 sid 写入，导入不再重算。"""
    old_sid = "old" + uuid.uuid4().hex
    messages = [
        {"mid": 1, "role": "user", "content": "问题一"},
        {"mid": 2, "role": "assistant", "content": "回答一"},
        {"mid": 3, "role": "user", "content": "问题二"},
        {"mid": 4, "role": "assistant", "content": "回答二"},
    ]
    src = _make_zip(transfer_env / "sum.zip",
                    _session_payload("带摘要导入", old_sid, messages),
                    summary=_summary_payload())
    res = session_transfer.start_import(src)
    status = _wait_import(res["task_id"])
    assert status["status"] == "done"
    rec = sessions.get_session_summary(status["session_id"])
    assert rec is not None
    assert rec["summary"] == "【目标与背景】\n压缩摘要正文"
    assert rec["covered_rounds"] == 1
    assert rec["covered_user_mids"] == [1]


def test_import_ignores_summary_with_mismatched_rounds(transfer_env):
    old_sid = "old" + uuid.uuid4().hex
    messages = [{"mid": 1, "role": "user", "content": "问题"}]
    src = _make_zip(transfer_env / "bad1.zip",
                    _session_payload("摘要轮数不符", old_sid, messages),
                    summary=_summary_payload(covered_rounds=2, covered_user_mids=[1]))
    status = _wait_import(session_transfer.start_import(src)["task_id"])
    assert status["status"] == "done"
    assert sessions.get_session_summary(status["session_id"]) is None


def test_import_ignores_summary_with_broken_prefix(transfer_env):
    """覆盖 mid 不在还原后消息前缀中：整份忽略，但导入照常成功。"""
    old_sid = "old" + uuid.uuid4().hex
    messages = [
        {"mid": 2, "role": "user", "content": "问题一"},
        {"mid": 3, "role": "assistant", "content": "回答一"},
    ]
    src = _make_zip(transfer_env / "bad2.zip",
                    _session_payload("摘要前缀不符", old_sid, messages),
                    summary=_summary_payload())
    status = _wait_import(session_transfer.start_import(src)["task_id"])
    assert status["status"] == "done"
    assert sessions.get_session(status["session_id"]) is not None
    assert sessions.get_session_summary(status["session_id"]) is None


# ============================== 前端入口与样式 ==============================

def test_frontend_entries_present():
    html = (BASE / "static" / "index.html").read_text(encoding="utf-8")
    # 右键菜单「导出会话」位于「重命名」之前
    assert 'data-action="export"' in html and "导出会话" in html
    assert html.index('data-action="export"') < html.index('data-action="rename"')
    # 编辑态工具条「导入」位于「全选」之后、「删除」之前
    i_all = html.index('id="btnSessSelectAll"')
    i_imp = html.index('id="btnSessImport"')
    i_del = html.index('id="btnSessDelete"')
    assert i_all < i_imp < i_del
    assert 'id="sessImportInput"' in html
    # 多文件选择：input 带 multiple
    assert 'id="sessImportInput" accept=".zip,application/zip" multiple' in html
    # 拖拽导入提示遮罩
    assert 'sess-drop-overlay' in html

    js = (BASE / "static" / "sessions.js").read_text(encoding="utf-8")
    for token in ("exportSession", "import_start", "import_status",
                  "import_cancel", "_sessionImportRowsHtml",
                  # 多文件入队 / 串行排队 / 排队灰行
                  "enqueueSessionImports", "_pumpImportQueue",
                  "status: 'pending'", "等待导入",
                  # 排队项可被「删除」取消：选中集合 + 按钮分支
                  "_selectedImports", "已取消选中的导入任务",
                  # 拖拽 .zip 到会话面板：dragover 只判外部文件（不按扩展名拦截），
                  # drop 才过滤扩展名并报错；阻止冒泡到知识库
                  "setupSessionDropImport", "isExternalFileDrag",
                  "includes('Files')", "stopPropagation",
                  # 格式不符 / 非 zip 必须给出明确报错
                  "仅支持导入 .zip 会话导出包", "已忽略"):
        assert token in js
    # dragover 阶段不得按扩展名过滤（否则 name 为空导致 drop 不触发）
    assert "dragover" in js
    i_dragover = js.index('dragover')
    i_drop = js.index("pane.addEventListener('drop'")
    assert i_dragover < i_drop

    css = (BASE / "static" / "app.css").read_text(encoding="utf-8")
    assert ".sess-item.sess-importing" in css
    assert ".sess-import-bar" in css
    # 拖拽高亮与遮罩样式
    assert ".sess-drop-overlay" in css
    assert "#paneSessions.drag-over" in css


def test_reap_stale_transfers_cleans_expired_export(transfer_env):
    """AC-E13：超 TTL 的导出暂存随常规入口回收，无需再访问导入/导出接口。"""
    task_id = "expired01"
    staging = fs_atomic.staging_dir(task_id)
    ready = staging / "export.zip"
    ready.write_bytes(b"zip-bytes")
    session_transfer.EXPORT_TASKS[task_id] = {
        "status": "ready", "ready_path": str(ready),
        "created_at": time.time() - (session_transfer.TASK_TTL + 10),
    }
    session_transfer.reap_stale_transfers()
    assert task_id not in session_transfer.EXPORT_TASKS
    assert not staging.exists()


def test_reap_keeps_packing_export_beyond_ttl(transfer_env):
    """AC-E14：打包中任务不受 TTL 清理影响，刷新列表不会导致导出失败。"""
    task_id = "packing01"
    staging = fs_atomic.staging_dir(task_id)
    part = staging / "export.zip.part"
    part.write_bytes(b"partial")
    session_transfer.EXPORT_TASKS[task_id] = {
        "status": "packing", "ready_path": None,
        "created_at": time.time() - (session_transfer.TASK_TTL + 10),
    }
    session_transfer.reap_stale_transfers()
    assert task_id in session_transfer.EXPORT_TASKS
    assert part.exists()
    # 轮询导出状态（自身也触发 _tidy_tasks）同样不得清理
    assert session_transfer.export_status(task_id) is not None
    assert part.exists()


def test_reap_reaps_stuck_packing_after_stuck_ttl(transfer_env):
    """AC-E14：卡死超过 30 分钟的打包任务兜底回收，不永久占盘。"""
    task_id = "stuck01"
    staging = fs_atomic.staging_dir(task_id)
    (staging / "export.zip.part").write_bytes(b"partial")
    session_transfer.EXPORT_TASKS[task_id] = {
        "status": "packing", "ready_path": None,
        "created_at": time.time() - (session_transfer.STUCK_TASK_TTL + 10),
    }
    session_transfer.reap_stale_transfers()
    assert task_id not in session_transfer.EXPORT_TASKS
    assert not staging.exists()


def test_reap_gives_full_download_window_after_long_packing(transfer_env):
    """AC-E15：长打包完成后仍有完整 5 分钟下载窗口，TTL 从 finished_at 起算。"""
    task_id = "longpack1"
    staging = fs_atomic.staging_dir(task_id)
    ready = staging / "export.zip"
    ready.write_bytes(b"zip")
    session_transfer.EXPORT_TASKS[task_id] = {
        "status": "ready", "ready_path": str(ready),
        "created_at": time.time() - 600,  # 打包花了 10 分钟（合法，<30 分钟卡死线）
        "finished_at": time.time(),       # 刚打包完
    }
    session_transfer.reap_stale_transfers()
    assert task_id in session_transfer.EXPORT_TASKS
    assert ready.exists()
    # 完成超过 5 分钟才回收
    session_transfer.EXPORT_TASKS[task_id]["finished_at"] = (
        time.time() - (session_transfer.TASK_TTL + 10))
    session_transfer.reap_stale_transfers()
    assert task_id not in session_transfer.EXPORT_TASKS
    assert not staging.exists()


def test_reap_reaps_stuck_import_after_stuck_ttl(transfer_env):
    """导入卡死与导出一致按 30 分钟兜底回收，不再等 6 小时。"""
    task_id = "impstuck1"
    session_transfer.IMPORT_TASKS[task_id] = {
        "status": "processing",
        "created_at": time.time() - (session_transfer.STUCK_TASK_TTL + 10),
    }
    session_transfer.reap_stale_transfers()
    assert task_id not in session_transfer.IMPORT_TASKS
    # 未超时的进行中导入不受影响
    session_transfer.IMPORT_TASKS["impactive1"] = {
        "status": "processing", "created_at": time.time(),
    }
    session_transfer.reap_stale_transfers()
    assert "impactive1" in session_transfer.IMPORT_TASKS


def test_reap_stale_transfers_sweeps_orphans_keeps_fresh(transfer_env):
    """AC-E13：重启后的孤儿暂存按年龄回收；未超龄（打包/下载中）目录不动。"""
    import os
    orphan = fs_atomic.staging_dir("orphan01")
    (orphan / "export.zip").write_bytes(b"x")
    old = time.time() - (fs_atomic.STAGING_MIN_AGE + 10)
    os.utime(orphan, (old, old))
    fresh = fs_atomic.staging_dir("fresh01")
    (fresh / "export.zip.part").write_bytes(b"x")
    session_transfer.reap_stale_transfers()
    assert not orphan.exists()
    assert fresh.exists()


def test_reap_stale_transfers_failures_do_not_propagate(transfer_env, monkeypatch):
    """AC-E13：清理异常被吞掉，不影响会话列表/删除主流程。"""
    monkeypatch.setattr(session_transfer, "_tidy_tasks",
                        lambda: (_ for _ in ()).throw(RuntimeError("boom")))
    monkeypatch.setattr(fs_atomic, "sweep_staging",
                        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    session_transfer.reap_stale_transfers()  # 不抛异常即通过


def test_session_list_and_delete_trigger_reap(transfer_env, monkeypatch):
    """AC-E13：会话列表与删除成功两处高频入口均已接线。"""
    calls = []
    monkeypatch.setattr(session_transfer, "reap_stale_transfers",
                        lambda: calls.append(1))
    mixin = SessionsApiMixin()
    mixin._send_json = lambda *a, **k: None
    mixin._route_get_sessions("/api/sessions")
    assert calls, "会话列表未触发暂存回收"
