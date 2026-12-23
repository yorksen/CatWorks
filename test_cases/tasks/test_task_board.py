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
"""任务白板单元测试（spec Agent任务清单与顺序执行保障机制 AC-2/5/8/15）。"""

import json

import pytest

from sources.tasks import board as bd


def _mk_tasks():
    return [
        {"step_id": "s1", "title": "甲", "instruction": "做甲", "source_spans": ["甲"],
         "expects": "answer"},
        {"step_id": "s2", "title": "乙", "instruction": "做乙", "source_spans": ["乙"],
         "expects": "action", "targets": ["out/a.md"], "depends_on": [0]},
        {"step_id": "s3", "title": "丙", "instruction": "做丙", "source_spans": ["丙"],
         "expects": "answer"},
    ]


def test_create_board_fields_and_validation():
    b = bd.create_board("r1", "sid", "原始请求", _mk_tasks())
    bd.validate_board(b)
    assert b["schema_version"] == bd.SCHEMA_VERSION
    assert b["status"] == bd.RUN_RUNNING
    assert b["request_attachments"] == []
    assert [t["ordinal"] for t in b["tasks"]] == [0, 1, 2]
    assert all(t["status"] == bd.STATUS_PENDING for t in b["tasks"])


def test_request_attachment_names_survive_save_and_load(tmp_path, monkeypatch):
    """确认续跑仍可根据最初附件生成完成通知简介，不保存内部路径。"""
    monkeypatch.setattr(bd, "SESSION_FILES_DIR", tmp_path)
    b = bd.create_board("r-att", "sid", "", _mk_tasks(), attachments=[
        {"name": "一.md", "key": "private-key"}, "二.pdf", {"name": " "}, None])
    bd.save_board(b, "sid")
    loaded = bd.load_board("sid", "r-att")
    assert loaded["request_attachments"] == ["一.md", "二.pdf"]
    assert "private-key" not in bd.board_path("sid", "r-att").read_text(encoding="utf-8")


def test_atomic_save_load_and_find_active(tmp_path, monkeypatch):
    monkeypatch.setattr(bd, "SESSION_FILES_DIR", tmp_path)
    tick = [1000]

    def _now():
        tick[0] += 1
        return tick[0]

    monkeypatch.setattr(bd, "now_ms", _now)
    b = bd.create_board("r1", "sid", "请求", _mk_tasks())
    bd.save_board(b, "sid")
    path = bd.board_path("sid", "r1")
    assert path.is_file()
    loaded = bd.load_board("sid", "r1")
    assert loaded["run_id"] == "r1"
    # running 优先返回
    assert bd.find_active_run("sid")["run_id"] == "r1"

    # 全部任务成功完成后，任务列表自动清空
    for t in b["tasks"]:
        t["status"] = bd.STATUS_COMPLETED
    b["status"] = bd.RUN_COMPLETED
    bd.save_board(b, "sid")
    assert bd.find_active_run("sid") is None

    # 只要存在失败任务，就保留最近一次运行供用户查看
    b2 = bd.create_board("r2", "sid", "请求2", _mk_tasks())
    b2["tasks"][0]["status"] = bd.STATUS_FAILED
    b2["tasks"][0]["error"] = "失败"
    b2["status"] = bd.RUN_COMPLETED_WITH_ERRORS
    bd.save_board(b2, "sid")
    assert bd.find_active_run("sid")["run_id"] == "r2"


def test_find_active_run_latest_success_does_not_fall_back(tmp_path, monkeypatch):
    """最近一次运行全部成功时返回 None，不回退展示更早的失败列表。"""
    monkeypatch.setattr(bd, "SESSION_FILES_DIR", tmp_path)
    tick = [2000]

    def _now():
        tick[0] += 1
        return tick[0]

    monkeypatch.setattr(bd, "now_ms", _now)
    failed = bd.create_board("r1", "sid", "失败请求", _mk_tasks())
    failed["tasks"][0]["status"] = bd.STATUS_FAILED
    failed["status"] = bd.RUN_COMPLETED_WITH_ERRORS
    bd.save_board(failed, "sid")

    ok = bd.create_board("r2", "sid", "成功请求", _mk_tasks())
    for t in ok["tasks"]:
        t["status"] = bd.STATUS_COMPLETED
    ok["status"] = bd.RUN_COMPLETED
    bd.save_board(ok, "sid")

    assert bd.find_active_run("sid") is None
    assert bd.all_tasks_succeeded(ok)
    assert not bd.all_tasks_succeeded(failed)


def test_corrupt_board_raises(tmp_path, monkeypatch):
    monkeypatch.setattr(bd, "SESSION_FILES_DIR", tmp_path)
    path = bd.board_path("sid", "bad")
    path.parent.mkdir(parents=True)
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(bd.BoardError):
        bd.load_board("sid", "bad")


def test_dependency_and_blocked_propagation():
    b = bd.create_board("r1", None, "请求", _mk_tasks())
    b["status"] = bd.RUN_COMPLETED_WITH_ERRORS
    b["tasks"][0]["status"] = bd.STATUS_FAILED
    assert bd.mark_blocked_dependents(b) == 1
    assert b["tasks"][1]["status"] == bd.STATUS_BLOCKED
    assert b["tasks"][2]["status"] == bd.STATUS_PENDING
    assert bd.next_executable(b)["step_id"] == "s3"


def test_compute_status_and_final_answer():
    b = bd.create_board("r1", None, "请求", _mk_tasks())
    for t in b["tasks"]:
        t["status"] = bd.STATUS_COMPLETED
        t["result"] = "已完成" + t["step_id"]
    assert bd.compute_run_status(b) == bd.RUN_COMPLETED
    text = bd.build_final_answer(b)
    assert "全部 3 个任务已完成" in text
    assert text.count("[完成]") == 3

    b["tasks"][1]["status"] = bd.STATUS_FAILED
    b["tasks"][1]["error"] = "网络错误"
    b["tasks"][2]["status"] = bd.STATUS_BLOCKED
    b["tasks"][2]["error"] = "依赖失败"
    assert bd.compute_run_status(b) == bd.RUN_COMPLETED_WITH_ERRORS
    text = bd.build_final_answer(b)
    assert "[失败]" in text and "[阻塞]" in text
    assert "全部" not in text


def test_final_answer_keeps_full_answer_text():
    """回答型任务的 result 作为交付内容完整展示：保留换行且不截断。"""
    b = bd.create_board("r1", None, "请求", _mk_tasks())
    task = b["tasks"][0]
    task["status"] = bd.STATUS_COMPLETED
    long_answer = "\n".join(f"版本{i}：忽远忽近的温柔，我偏猜不透。" for i in range(1, 6))
    task["result"] = long_answer
    text = bd.build_final_answer(b)
    assert long_answer in text
    assert "版本1：忽远忽近的温柔，我偏猜不透。" in text


def test_board_compact_text():
    b = bd.create_board("r1", None, "请求", _mk_tasks())
    b["tasks"][0]["status"] = bd.STATUS_COMPLETED
    b["tasks"][0]["result"] = "甲已完成"
    text = bd.board_compact_text(b)
    assert "1. [已完成] 甲" in text
    assert "3. [待执行] 丙" in text
    # step_id 必须显式渲染给模型，否则模型会按序号猜 "1" → 白板拒绝更新
    assert "step_id: s1" in text
    assert "step_id: s3" in text


def test_waiting_board_fields_and_active_lookup(tmp_path, monkeypatch):
    monkeypatch.setattr(bd, "SESSION_FILES_DIR", tmp_path)
    b = bd.create_board("rw", "sid", "请求", _mk_tasks())
    assert b["pending_input"] is None
    assert b["approval_mode"] == bd.APPROVAL_MANUAL
    assert b["resume_cursor"] is None
    b["tasks"][0]["status"] = bd.STATUS_IN_PROGRESS
    b["current_step_id"] = "s1"
    b["pending_input"] = {
        "step_id": "s1", "question_type": "yes_no", "question": "是否继续？",
        "title": "是否继续？", "summary": "是否继续？", "options": [],
        "allow_free_text": True, "risk": "normal", "risk_reason": "",
        "source": "tool", "asked_at": 1, "approval_mode": "manual",
        "ai_decision": None,
    }
    b["status"] = bd.RUN_WAITING_FOR_USER
    bd.validate_board(b)
    bd.save_board(b, "sid")
    # 等待中的运行也属于 active，重启后仍能查询
    assert bd.find_active_run("sid")["run_id"] == "rw"
    loaded = bd.load_board("sid", "rw")
    assert loaded["status"] == bd.RUN_WAITING_FOR_USER
    assert loaded["pending_input"]["question"] == "是否继续？"


def test_old_schema_board_is_migrated_on_load(tmp_path, monkeypatch):
    monkeypatch.setattr(bd, "SESSION_FILES_DIR", tmp_path)
    b = bd.create_board("rold", "sid", "请求", _mk_tasks())
    data = bd.board_snapshot(b)
    data["schema_version"] = 1
    for key in ("pending_input", "resume_cursor", "last_question", "approval_mode"):
        data.pop(key, None)
    path = bd.board_path("sid", "rold")
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    loaded = bd.load_board("sid", "rold")
    assert loaded["schema_version"] == bd.SCHEMA_VERSION
    assert loaded["approval_mode"] == bd.APPROVAL_MANUAL


def test_validate_rejects_multiple_in_progress():
    b = bd.create_board("r1", None, "请求", _mk_tasks())
    b["tasks"][0]["status"] = bd.STATUS_IN_PROGRESS
    b["tasks"][1]["status"] = bd.STATUS_IN_PROGRESS
    with pytest.raises(bd.BoardError):
        bd.validate_board(b)


def test_interrupt_board_only_acts_on_running():
    b = bd.create_board("r1", None, "请求", _mk_tasks())
    b["tasks"][0]["status"] = bd.STATUS_IN_PROGRESS
    b["current_step_id"] = "s1"
    assert b["status"] == bd.RUN_RUNNING

    # running：打断为 stopped，当前任务标记 failed，清除 current_step_id
    assert bd.interrupt_board(b) is True
    assert b["status"] == bd.RUN_STOPPED
    assert b["current_step_id"] is None
    assert b["tasks"][0]["status"] == bd.STATUS_FAILED
    assert "中断" in b["tasks"][0]["error"]
    bd.validate_board(b)

    # 已终态：不再变更
    assert bd.interrupt_board(b) is False
    assert b["tasks"][0]["status"] == bd.STATUS_FAILED

    # waiting_for_user（合法等待用户）：不动
    w = bd.create_board("r2", None, "请求", _mk_tasks())
    w["status"] = bd.RUN_WAITING_FOR_USER
    w["tasks"][0]["status"] = bd.STATUS_IN_PROGRESS
    w["current_step_id"] = "s1"
    assert bd.interrupt_board(w) is False
    assert w["status"] == bd.RUN_WAITING_FOR_USER
    assert w["tasks"][0]["status"] == bd.STATUS_IN_PROGRESS


def test_reconcile_orphaned_runs_sweeps_only_running(tmp_path, monkeypatch):
    monkeypatch.setattr(bd, "SESSION_FILES_DIR", tmp_path)

    def write(sid, rid, status, inprog=False):
        b = bd.create_board(rid, sid, "请求", _mk_tasks())
        b["status"] = status
        if inprog:
            b["tasks"][0]["status"] = bd.STATUS_IN_PROGRESS
            b["current_step_id"] = "s1"
        bd.save_board(b, sid)

    write("sA", "r_stale", bd.RUN_RUNNING, inprog=True)
    write("sA", "r_done", bd.RUN_COMPLETED)
    write("sA", "r_wait", bd.RUN_WAITING_FOR_USER, inprog=True)
    write("sB", "r_stale2", bd.RUN_RUNNING, inprog=True)

    fixed = bd.reconcile_orphaned_runs()
    fixed_set = set(fixed)
    assert ("sA", "r_stale") in fixed_set
    assert ("sB", "r_stale2") in fixed_set
    assert ("sA", "r_done") not in fixed_set
    assert ("sA", "r_wait") not in fixed_set

    # 残留 running 已落终态，不再是活跃运行；活跃的只剩合法等待的 r_wait
    active_a = bd.find_active_run("sA")
    assert active_a is not None and active_a["run_id"] == "r_wait"
    stale = bd.load_board("sA", "r_stale")
    assert stale["status"] == bd.RUN_STOPPED
    assert stale["tasks"][0]["status"] == bd.STATUS_FAILED

    # waiting 未被误改
    waiting = bd.load_board("sA", "r_wait")
    assert waiting["status"] == bd.RUN_WAITING_FOR_USER
    assert waiting["tasks"][0]["status"] == bd.STATUS_IN_PROGRESS

    # 损坏/半写入文件被跳过，不抛异常
    bad_path = bd.board_path("sC", "r_bad")
    bad_path.parent.mkdir(parents=True)
    bad_path.write_text("{not valid json", encoding="utf-8")
    fixed2 = bd.reconcile_orphaned_runs()
    assert ("sC", "r_bad") not in set(fixed2)

