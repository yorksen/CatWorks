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
"""会话交互日志验收标准测试。

覆盖 specs/会话管理.md 的交互日志相关验收标准：
- 交互日志按 user → tool_call/tool_result → answer 的时间顺序记录；
- 删除会话后日志文件消失；
- 读取时跳过空行与坏行；
- 文件不存在时返回空列表。

注：tool_result 截断至 2000 字符由 react_agent.py 在产出事件时处理，
    不属本模块职责，故不在这里重复测试。
"""

from sources.webui import sessions


# ---- 写入与读取顺序

def test_log_user_tool_result_answer_order(tmp_path, monkeypatch):
    monkeypatch.setattr(sessions, "SESSION_LOGS_DIR", tmp_path / "logs")
    sessions.append_session_log("s1", "user", text="你好")
    sessions.append_session_log("s1", "tool_call", tool="search", input='{"q":"x"}')
    sessions.append_session_log("s1", "tool_result", tool="search", result="结果")
    sessions.append_session_log("s1", "answer", text="最终回答")
    entries = sessions.read_session_log("s1")
    assert [e["type"] for e in entries] == ["user", "tool_call", "tool_result", "answer"]
    assert entries[0]["text"] == "你好"
    assert entries[1]["tool"] == "search"
    assert entries[2]["result"] == "结果"
    assert entries[3]["text"] == "最终回答"
    # 每条记录含时间戳
    assert all("ts" in e for e in entries)


# ---- 容错：空行、坏行、缺失文件

def test_read_skips_empty_and_bad_lines(tmp_path, monkeypatch):
    monkeypatch.setattr(sessions, "SESSION_LOGS_DIR", tmp_path / "logs")
    path = tmp_path / "logs" / "s1.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        '{"type":"good","ts":"09:00"}\n'
        '\n'
        '不是json\n'
        '   \n'
        '{"type":"also","ts":"09:01"}\n',
        encoding="utf-8",
    )
    entries = sessions.read_session_log("s1")
    assert [e["type"] for e in entries] == ["good", "also"]


def test_read_missing_file_returns_empty(tmp_path, monkeypatch):
    monkeypatch.setattr(sessions, "SESSION_LOGS_DIR", tmp_path / "logs")
    assert sessions.read_session_log("不存在") == []


# ---- 删除行为

def test_delete_session_log_removes_file(tmp_path, monkeypatch):
    monkeypatch.setattr(sessions, "SESSION_LOGS_DIR", tmp_path / "logs")
    sessions.append_session_log("s1", "user", text="x")
    path = tmp_path / "logs" / "s1.jsonl"
    assert path.is_file()
    sessions.delete_session_log("s1")
    assert not path.exists()
    # 幂等：再次删除不抛错
    sessions.delete_session_log("s1")


def test_delete_session_also_removes_log(tmp_path, monkeypatch):
    """会话删除时 delete_session 内部调用 delete_session_log，日志文件一并删除。"""
    monkeypatch.setattr(sessions, "_SESSIONS_FILE", tmp_path / "sessions.json")
    monkeypatch.setattr(sessions, "ASSETS_DIR", tmp_path / "assets")
    monkeypatch.setattr(sessions, "SESSION_LOGS_DIR", tmp_path / "logs")
    sess = sessions.create_session("日志测试")
    sessions.append_session_log(sess["id"], "user", text="hi")
    sessions.delete_session(sess["id"])
    assert not (tmp_path / "logs" / f"{sess['id']}.jsonl").exists()


# ---- 边界

def test_append_empty_sid_or_type_is_noop(tmp_path, monkeypatch):
    monkeypatch.setattr(sessions, "SESSION_LOGS_DIR", tmp_path / "logs")
    sessions.append_session_log("", "user", text="x")
    sessions.append_session_log("s1", "", text="x")
    assert not (tmp_path / "logs").exists() or list((tmp_path / "logs").iterdir()) == []
