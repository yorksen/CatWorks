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
"""历史对话压缩：api_ask 编排层测试。

覆盖 specs/doing/历史对话自动压缩.md 中「编排 / 事件 / 可靠性」相关验收标准：
- 未超限、无会话时不做任何压缩，也不下发事件；
- 成功：先 start（不持久化）后 done（持久化），摘要按覆盖水位写库，下一轮直接复用；
- 失败（模型空返回）与超时：下发 failed（持久化）、摘要不写库、本轮沿用原上下文；
- 停止先到：不写库、不下发最终事件，并设置同水位重试冷却；
- 槽位被占 / 冷却期内：静默跳过（不下发任何事件）。
"""

import asyncio
import time

import pytest

from sources.core import history_compactor as hc
from sources.webui import api_ask


def _history(rounds):
    out = []
    for i in range(rounds):
        out.append({"mid": i + 1, "role": "user", "content": f"问题{i}"})
        out.append({"mid": i + 10001, "role": "assistant", "content": f"回答{i}"})
    return out


@pytest.fixture(autouse=True)
def _reset_compaction_state():
    """压缩槽位与冷却为进程级全局，逐个用例隔离。"""
    with api_ask._COMPACTION_LOCK:
        api_ask._COMPACTION_GLOBAL = 0
        api_ask._COMPACTION_SESSIONS.clear()
        api_ask._COMPACTION_BACKOFF.clear()
    yield
    with api_ask._COMPACTION_LOCK:
        api_ask._COMPACTION_GLOBAL = 0
        api_ask._COMPACTION_SESSIONS.clear()
        api_ask._COMPACTION_BACKOFF.clear()


@pytest.fixture()
def compaction_env(monkeypatch):
    """隔离配置、摘要存储与模型调用。"""
    store = {}
    saved = []

    monkeypatch.setattr(api_ask.app_config, "get", lambda key, default=None: {
        "agent_max_turns": 50,
        "agent_compaction_timeout_min": 5,
    }.get(key, default))

    def fake_get(sid):
        return dict(store[sid]) if sid in store else None

    def fake_save(sid, record):
        store[sid] = dict(record)
        saved.append((sid, dict(record)))
        return True

    monkeypatch.setattr(api_ask, "get_session_summary", fake_get)
    monkeypatch.setattr(api_ask, "save_session_summary", fake_save)
    monkeypatch.setattr(api_ask, "append_session_log", lambda *a, **k: None)
    return {"store": store, "saved": saved}


def _fake_compact(summary="【目标与背景】\n测试摘要", delay=0.0, holder=None):
    def _compact(old_summary, messages):
        if delay:
            time.sleep(delay)
        if holder is not None:
            holder.append((old_summary, len(messages)))
        return {"summary": summary, "source_chars": 123, "summary_chars": len(summary),
                "model": "qwen-max", "chunks": 1, "dropped": False}
    return _compact


def _run(sid, history, should_stop=None):
    events = []

    def emit(ev, persist):
        events.append((dict(ev), bool(persist)))

    effective, result = asyncio.run(
        api_ask._run_compaction_async(sid, history, should_stop, emit))
    return effective, result, events


def test_no_session_is_noop(monkeypatch):
    monkeypatch.setattr(api_ask, "get_session_summary", lambda sid: None)
    history = _history(60)
    effective, result, events = _run("", history)
    assert result is None
    assert events == []
    assert effective == history


def test_below_threshold_is_noop(compaction_env, monkeypatch):
    monkeypatch.setattr(api_ask, "compactor", hc)
    monkeypatch.setattr(hc, "compact", _fake_compact())
    history = _history(20)
    effective, result, events = _run("s1", history)
    assert result is None
    assert events == []


def test_nosession_marker_is_not_compacted(compaction_env, monkeypatch):
    """无会话标记 __nosession__ 视为无持久化锚点：不压缩、不下发事件。"""
    monkeypatch.setattr(hc, "compact", _fake_compact())
    history = _history(60)
    effective, result, events = _run("__nosession__", history)
    assert result is None
    assert events == []
    assert compaction_env["store"] == {}


def test_success_emits_start_then_done_and_persists(compaction_env, monkeypatch):
    monkeypatch.setattr(hc, "compact", _fake_compact())
    history = _history(51)
    effective, result, events = _run("s1", history)

    assert result and result["applied"] is True
    assert [e[0]["type"] for e in events] == [
        "history_compaction_start", "history_compaction_done"]
    # start 不持久化，done 持久化
    assert [e[1] for e in events] == [False, True]
    assert events[0][0]["soft_deadline_ms"] == 5 * 60 * 1000

    record = compaction_env["store"]["s1"]
    assert record["covered_rounds"] == 41
    assert len(record["covered_user_mids"]) == 41
    assert record["watermark_mid"] == 41

    # 有效视图：摘要块并入第 42 轮首条 user 消息，最近 10 轮保留原文
    assert sum(1 for h in effective if h["role"] == "user") == 10
    assert effective[0]["content"].startswith(hc.SUMMARY_HEADER)
    assert effective[0]["mid"] == 42
    assert result["compressed_rounds"] == 41
    assert result["kept_rounds"] == 10


def test_success_schedules_async_memory_refine_after_done(compaction_env, monkeypatch):
    calls = []
    monkeypatch.setattr(hc, "compact", _fake_compact(summary="压缩后的摘要"))
    monkeypatch.setattr(api_ask.memory_extractor, "schedule_refine",
                        lambda sid, summary: calls.append((sid, summary)))
    _run("s1", _history(51))
    assert calls == [("s1", "压缩后的摘要")]


def test_failed_compaction_does_not_schedule_memory_refine(compaction_env, monkeypatch):
    calls = []
    monkeypatch.setattr(hc, "compact", _fake_compact(summary=""))
    monkeypatch.setattr(api_ask.memory_extractor, "schedule_refine",
                        lambda sid, summary: calls.append((sid, summary)))
    _run("s1", _history(51))
    assert calls == []


def test_next_turn_reuses_summary_without_new_call(compaction_env, monkeypatch):
    calls = []
    monkeypatch.setattr(hc, "compact", _fake_compact(holder=calls))
    history = _history(52)
    _run("s1", history)
    assert len(calls) == 1
    # 下一轮（新增一轮）有效轮数回落到 12，不再触发压缩
    history2 = _history(52)
    effective, result, events = _run("s1", history2)
    assert len(calls) == 1
    assert result is None
    assert effective[0]["content"].startswith(hc.SUMMARY_HEADER)


def test_empty_model_result_emits_failed_and_keeps_context(compaction_env, monkeypatch):
    monkeypatch.setattr(hc, "compact", _fake_compact(summary=""))
    history = _history(51)
    effective, result, events = _run("s1", history)
    assert result["applied"] is False
    assert [e[0]["type"] for e in events] == [
        "history_compaction_start", "history_compaction_failed"]
    assert events[1][1] is True
    assert "模型返回为空" in events[1][0]["text"]
    assert "s1" not in compaction_env["store"]
    assert effective == history


def test_timeout_emits_failed_and_discards_result(compaction_env, monkeypatch):
    monkeypatch.setattr(api_ask, "_compaction_timeout_seconds", lambda: 0)
    monkeypatch.setattr(hc, "compact", _fake_compact(delay=0.3))
    history = _history(51)
    effective, result, events = _run("s1", history)
    assert result["applied"] is False
    assert events[-1][0]["type"] == "history_compaction_failed"
    assert "超时" in events[-1][0]["text"]
    # 等后台线程退出：超时放弃的结果不入库
    time.sleep(0.6)
    assert compaction_env["store"] == {}
    assert effective == history


def test_stop_before_done_discards_and_sets_backoff(compaction_env, monkeypatch):
    monkeypatch.setattr(hc, "compact", _fake_compact(delay=0.3))
    history = _history(51)
    effective, result, events = _run("s1", history, should_stop=lambda: True)
    assert result["stopped"] is True
    assert result["applied"] is False
    # 只有 start，没有最终事件
    assert [e[0]["type"] for e in events] == ["history_compaction_start"]
    time.sleep(0.6)
    assert compaction_env["store"] == {}
    with api_ask._COMPACTION_LOCK:
        until = api_ask._COMPACTION_BACKOFF.get("s1")
    assert until and until[0] == 0 and until[1] > time.monotonic()


def test_slot_unavailable_skips_silently(compaction_env, monkeypatch):
    monkeypatch.setattr(hc, "compact", _fake_compact())
    monkeypatch.setattr(api_ask, "_try_acquire_compaction_slot",
                        lambda sid, covered: False)
    history = _history(51)
    effective, result, events = _run("s1", history)
    assert events == []
    assert result["skipped"] is True
    assert effective == history


def test_backoff_skips_next_attempt(compaction_env, monkeypatch):
    monkeypatch.setattr(hc, "compact", _fake_compact(summary=""))
    history = _history(51)
    _run("s1", history)
    # 同会话同水位：失败后 60 秒内再次触发直接跳过
    effective, result, events = _run("s1", history)
    assert events == []
    assert result["skipped"] is True
    assert effective == history


def test_slot_is_released_after_success(compaction_env, monkeypatch):
    monkeypatch.setattr(hc, "compact", _fake_compact())
    _run("s1", _history(51))
    with api_ask._COMPACTION_LOCK:
        assert api_ask._COMPACTION_GLOBAL == 0
        assert "s1" not in api_ask._COMPACTION_SESSIONS
