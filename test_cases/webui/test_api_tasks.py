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
"""任务查询接口、答复接口与单会话执行权测试（AC-15、AC-16、AC-9）。"""

import json

import pytest

from sources.tasks import board as bd
from sources.tasks import question as q
from sources.webui import api_msg_queue as mq
from sources.webui import execution_lock
from sources.webui.api_ask import AskApiMixin
from sources.webui.api_tasks import TasksApiMixin


class _Handler(TasksApiMixin):
    def __init__(self, path):
        self.path = path
        self.responses = []

    def _send_json(self, obj, status=200):
        self.responses.append((obj, status))


def _tasks():
    return [
        {"title": "一", "instruction": "做一", "source_spans": ["一"], "expects": "answer"},
        {"title": "二", "instruction": "做二", "source_spans": ["二"], "expects": "answer"},
    ]


@pytest.fixture(autouse=True)
def _reset_lock():
    execution_lock.reset()
    yield
    execution_lock.reset()


def test_active_and_run_query(tmp_path, monkeypatch):
    monkeypatch.setattr(bd, "SESSION_FILES_DIR", tmp_path)
    board = bd.create_board("run1", "sid1", "请求", _tasks())
    bd.save_board(board, "sid1")

    h = _Handler("/api/tasks/active?session_id=sid1")
    assert h._route_get_tasks("/api/tasks/active") is True
    assert h.responses[-1][1] == 200
    assert h.responses[-1][0]["task_run"]["run_id"] == "run1"

    h = _Handler("/api/tasks/runs/run1?session_id=sid1")
    assert h._route_get_tasks("/api/tasks/runs/run1") is True
    assert h.responses[-1][0]["task_run"]["run_id"] == "run1"

    # 跨会话查询：同一 run_id 不存在于另一会话 → 404
    h = _Handler("/api/tasks/runs/run1?session_id=other")
    h._route_get_tasks("/api/tasks/runs/run1")
    assert h.responses[-1][1] == 404


def test_active_returns_null_when_none(tmp_path, monkeypatch):
    monkeypatch.setattr(bd, "SESSION_FILES_DIR", tmp_path)
    h = _Handler("/api/tasks/active?session_id=none")
    h._route_get_tasks("/api/tasks/active")
    assert h.responses[-1] == ({"ok": True, "task_run": None}, 200)


def test_missing_session_id_rejected():
    h = _Handler("/api/tasks/active")
    h._route_get_tasks("/api/tasks/active")
    assert h.responses[-1][1] == 400


def test_execution_lock_is_per_session():
    assert execution_lock.try_acquire("s1") is True
    assert execution_lock.try_acquire("s1") is False
    assert execution_lock.try_acquire("s2") is True
    assert execution_lock.is_locked("s1") is True
    execution_lock.release("s1")
    assert execution_lock.is_locked("s1") is False


class _QueueHandler(mq.MsgQueueApiMixin):
    def __init__(self, body):
        self.path = "/api/msg_queue"
        self.headers = {"Content-Type": "application/json"}
        self._body = body
        self.responses = []

    def _send_json(self, obj, status=200):
        self.responses.append((obj, status))


class _AnswerHandler(AskApiMixin):
    def __init__(self):
        self.responses = []

    def _send_json(self, obj, status=200):
        self.responses.append((obj, status))


def _waiting_board(sid, run_id="runw"):
    board = bd.create_board(run_id, sid, "请求", _tasks())
    board["tasks"][0]["status"] = bd.STATUS_IN_PROGRESS
    board["current_step_id"] = "s1"
    entry, _ = q.normalize_question("yes_no", "是否继续？")
    entry["step_id"] = "s1"
    board["pending_input"] = entry
    board["status"] = bd.RUN_WAITING_FOR_USER
    return board


def _post_answer(run_id, payload):
    h = _AnswerHandler()
    h._route_post_ask(f"/api/tasks/runs/{run_id}/answer",
                      json.dumps(payload, ensure_ascii=False).encode("utf-8"))
    return h


def _finished_board(sid, run_id="runf", status=bd.RUN_COMPLETED_WITH_ERRORS):
    """一块已结束、存在失败项的运行（任务列表保留供用户查看/清理）。"""
    b = bd.create_board(run_id, sid, "请求", _tasks())
    b["tasks"][0]["status"] = bd.STATUS_COMPLETED
    b["tasks"][0]["result"] = "已完成"
    b["tasks"][1]["status"] = bd.STATUS_FAILED
    b["tasks"][1]["error"] = "失败"
    b["status"] = status
    return b


def test_delete_finished_task_and_clear_list(tmp_path, monkeypatch):
    """手动删除终态任务：逐条移除，删完返回 null 让前端清空并隐藏浮框。"""
    monkeypatch.setattr(bd, "SESSION_FILES_DIR", tmp_path)
    bd.save_board(_finished_board("sid1"), "sid1")

    h = _Handler("/api/tasks/active/tasks/s1?session_id=sid1")
    assert h._route_delete_tasks("/api/tasks/active/tasks/s1") is True
    obj, status = h.responses[-1]
    assert status == 200 and obj["ok"]
    assert [t["step_id"] for t in obj["task_run"]["tasks"]] == ["s2"]

    h = _Handler("/api/tasks/active?session_id=sid1")
    h._route_get_tasks("/api/tasks/active")
    assert [t["step_id"] for t in h.responses[-1][0]["task_run"]["tasks"]] == ["s2"]

    # 删除最后一条：任务列表清空，active 返回 None（前端据此隐藏浮框）
    h = _Handler("/api/tasks/active/tasks/s2?session_id=sid1")
    h._route_delete_tasks("/api/tasks/active/tasks/s2")
    assert h.responses[-1][0]["task_run"] is None
    h = _Handler("/api/tasks/active?session_id=sid1")
    h._route_get_tasks("/api/tasks/active")
    assert h.responses[-1] == ({"ok": True, "task_run": None}, 200)

    # 落盘：dismissed 标记持久化，重启后不会复活
    saved = bd.load_board("sid1", "runf")
    assert all(t.get("dismissed") for t in saved["tasks"])


def test_delete_rejects_pending_task_and_active_run(tmp_path, monkeypatch):
    """执行中/待执行任务不可删除；运行仍在进行时整体拒绝删除。"""
    monkeypatch.setattr(bd, "SESSION_FILES_DIR", tmp_path)
    b = _finished_board("sid1", status=bd.RUN_STOPPED)
    b["tasks"][1]["status"] = bd.STATUS_PENDING
    b["tasks"][1]["error"] = ""
    bd.save_board(b, "sid1")
    h = _Handler("/api/tasks/active/tasks/s2?session_id=sid1")
    h._route_delete_tasks("/api/tasks/active/tasks/s2")
    assert h.responses[-1][1] == 409

    # 运行仍进行中：即使已有终态任务也不允许删除（避免与执行中的白板写入冲突）
    running = bd.create_board("runr", "sid1", "请求", _tasks())
    running["tasks"][0]["status"] = bd.STATUS_COMPLETED
    running["tasks"][0]["result"] = "已完成"
    running["tasks"][1]["status"] = bd.STATUS_IN_PROGRESS
    running["current_step_id"] = "s2"
    bd.save_board(running, "sid1")
    h = _Handler("/api/tasks/active/tasks/s1?session_id=sid1")
    h._route_delete_tasks("/api/tasks/active/tasks/s1")
    assert h.responses[-1][1] == 409
    assert h.responses[-1][0]["error"] == "任务正在执行，暂不能删除"


def test_delete_unknown_task_and_bad_sid(tmp_path, monkeypatch):
    monkeypatch.setattr(bd, "SESSION_FILES_DIR", tmp_path)
    bd.save_board(_finished_board("sid1"), "sid1")
    h = _Handler("/api/tasks/active/tasks/nope?session_id=sid1")
    h._route_delete_tasks("/api/tasks/active/tasks/nope")
    assert h.responses[-1][1] == 404
    h = _Handler("/api/tasks/active/tasks/s1?session_id=../x")
    h._route_delete_tasks("/api/tasks/active/tasks/s1")
    assert h.responses[-1][1] == 400


def test_answer_missing_run_returns_404(tmp_path, monkeypatch):
    monkeypatch.setattr(bd, "SESSION_FILES_DIR", tmp_path)
    h = _post_answer("nope", {"session_id": "sid1", "option_id": "yes"})
    assert h.responses[-1][1] == 404


def test_answer_cross_session_returns_404(tmp_path, monkeypatch):
    monkeypatch.setattr(bd, "SESSION_FILES_DIR", tmp_path)
    bd.save_board(_waiting_board("sid1"), "sid1")
    h = _post_answer("runw", {"session_id": "other", "option_id": "yes"})
    assert h.responses[-1][1] == 404


def test_answer_requires_waiting_status(tmp_path, monkeypatch):
    monkeypatch.setattr(bd, "SESSION_FILES_DIR", tmp_path)
    board = bd.create_board("runr", "sid1", "请求", _tasks())
    bd.save_board(board, "sid1")
    h = _post_answer("runr", {"session_id": "sid1", "option_id": "yes"})
    assert h.responses[-1][1] == 409
    assert h.responses[-1][0]["code"] == "not_waiting"


def test_answer_invalid_option_returns_400(tmp_path, monkeypatch):
    monkeypatch.setattr(bd, "SESSION_FILES_DIR", tmp_path)
    bd.save_board(_waiting_board("sid1"), "sid1")
    h = _post_answer("runw", {"session_id": "sid1", "option_id": "z"})
    assert h.responses[-1][1] == 400


def test_answer_open_requires_text(tmp_path, monkeypatch):
    monkeypatch.setattr(bd, "SESSION_FILES_DIR", tmp_path)
    board = _waiting_board("sid1")
    entry, _ = q.normalize_question("open", "请补充路径")
    entry["step_id"] = "s1"
    board["pending_input"] = entry
    bd.save_board(board, "sid1")
    h = _post_answer("runw", {"session_id": "sid1"})
    assert h.responses[-1][1] == 400


def test_answer_blocked_by_execution_lock(tmp_path, monkeypatch):
    monkeypatch.setattr(bd, "SESSION_FILES_DIR", tmp_path)
    bd.save_board(_waiting_board("sid1"), "sid1")
    execution_lock.try_acquire("sid1")
    h = _post_answer("runw", {"session_id": "sid1", "option_id": "yes"})
    obj, status = h.responses[-1]
    assert status == 409
    assert obj["code"] == "busy"


def test_queue_take_blocked_by_execution_lock_keeps_item(tmp_path, monkeypatch):
    root = tmp_path / "msg_queue"
    item_dir = root / "item1"
    item_dir.mkdir(parents=True)
    (item_dir / "meta.json").write_text(json.dumps({
        "id": "item1", "text": "排队消息", "options": {}, "attachments": [],
        "created_at": 1,
    }, ensure_ascii=False), encoding="utf-8")
    (root / "order.json").write_text(json.dumps(["item1"]), encoding="utf-8")

    monkeypatch.setattr(mq, "_queue_root", lambda sid: root)
    monkeypatch.setattr(mq, "_get_session", lambda sid: {"id": sid})
    monkeypatch.setattr(mq, "_session_ext_dir", lambda sid: tmp_path)

    execution_lock.try_acquire("sid1")
    h = _QueueHandler({})
    h._queue_take(json.dumps({"sid": "sid1"}).encode("utf-8"), "item1")
    obj, status = h.responses[-1]
    assert status == 409
    assert obj["code"] == "busy"
    # 条目与附件保留，不丢消息
    assert (item_dir / "meta.json").is_file()
    assert json.loads((root / "order.json").read_text(encoding="utf-8")) == ["item1"]
