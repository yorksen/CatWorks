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
"""记忆抽取编排、最小合并、冲突保护及精炼测试（AC-23~27/30/38~40）。"""

import re
import time

import pytest

from sources.core import memory_extractor as extractor
from sources.core import memory_store as store
from sources.core import prompts




class _FakeTimer:
    instances = []

    def __init__(self, delay, callback, args=()):
        self.delay = delay
        self.callback = callback
        self.args = args
        self.daemon = False
        self.started = False
        self.cancelled = False
        type(self).instances.append(self)

    def start(self):
        self.started = True

    def cancel(self):
        self.cancelled = True

    def fire(self):
        assert self.started and not self.cancelled
        self.callback(*self.args)


@pytest.fixture(autouse=True)
def memory_env(tmp_path, monkeypatch):
    memory = tmp_path / "Memory"
    monkeypatch.setattr(store, "MEMORY_DIR", memory)
    monkeypatch.setattr(store, "SESSION_MEMORY_DIR", memory / "sessions")
    config = {"memory_enabled": True, "memory_auto_enabled": True}
    monkeypatch.setattr(extractor.app_config, "get", lambda key: config.get(key))
    _FakeTimer.instances = []
    monkeypatch.setattr(extractor.threading, "Timer", _FakeTimer)
    workers = []
    monkeypatch.setattr(extractor, "_spawn", lambda target, *args: workers.append((target, args)))
    extractor._reset_state()
    yield {"config": config, "workers": workers, "memory": memory}
    extractor._reset_state()


def _latest_timer():
    active = [timer for timer in _FakeTimer.instances if timer.started and not timer.cancelled]
    assert active
    return active[-1]


def _turn(query="问题", answer="回答", resume=None):
    return {"query": query, "answer": answer, "resume_answer": resume}


@pytest.mark.parametrize("query", ["请记住这一点", "帮我记住：偏好简洁", "记一下这个项目", "Remember this", "REMEMBER: tea"])
def test_explicit_intent_keywords(query):
    assert extractor.has_explicit_intent(query) is True


@pytest.mark.parametrize("query", ["普通问题", "remembered 不是命令", "记得吗"])
def test_normal_turn_has_no_explicit_intent(query):
    assert extractor.has_explicit_intent(query) is False


def test_transcript_clips_values_and_drops_earliest_rounds():
    turns = [
        _turn("EARLIEST" + "问" * 5000, "答" * 5000),
        _turn("第二轮" + "问" * 5000, "答" * 5000, "确认补充"),
        _turn("第三轮" + "问" * 5000, "答" * 5000),
    ]
    text = extractor.build_transcript(turns)
    assert len(text) <= 20000
    assert "EARLIEST" not in text
    assert "第二轮" in text and "第三轮" in text
    assert "已确认的用户答复：确认补充" in text

    clipped = extractor.build_transcript([_turn("Q" * 5000, "A" * 5000)])
    assert "Q" * 4001 not in clipped and "A" * 4001 not in clipped


def test_parse_operations_accepts_fenced_json_and_filters_invalid_items():
    raw = """```json
    [
      {"scope":"session","action":"add","section":"其他","text":"有效"},
      {"scope":"global","action":"delete","target":"旧条目"},
      {"scope":"bad","action":"add","text":"丢弃"},
      {"scope":"session","action":"add","text":""},
      "not-an-object"
    ]
    ```"""
    operations = extractor.parse_operations(raw)
    assert len(operations) == 2
    assert operations[0]["text"] == "有效"
    assert operations[1]["action"] == "delete"
    assert extractor.parse_operations("not json") == []
    assert extractor.parse_operations("{}") == []


def test_merge_add_to_new_file_builds_skeleton_and_date_only_once():
    operations = [
        {"scope": "session", "action": "add", "section": "用户偏好与反馈", "text": "喜欢简洁回答"},
        {"scope": "session", "action": "add", "section": "其他", "text": "已有日期 (2026-01-01)"},
        {"scope": "global", "action": "add", "section": "其他", "text": "不应写入会话"},
    ]
    result = extractor.merge_operations("", operations, "session", file_existed=False,
                                          today="2026-12-13")
    assert result.startswith("# 会话记忆\n")
    assert "## 用户偏好与反馈\n- 喜欢简洁回答 (2026-12-13)" in result
    assert "- 已有日期 (2026-01-01)\n" in result
    assert "(2026-01-01) (" not in result
    assert "不应写入会话" not in result
    assert extractor.merge_operations("", [], file_existed=False) == ""
    assert extractor.merge_operations("", [operations[0]], "global", file_existed=False) == ""


def test_merge_add_is_minimal_and_appends_missing_section():
    original = (
        "散文原样保留\n## 用户偏好与反馈\n- 旧条目\n中间段落\n- 旧二条\n\n"
        "## 自定义\n| 表格 | 原样 |\n"
    )
    added = extractor.merge_operations(original, [
        {"scope": "session", "action": "add", "section": "用户偏好与反馈", "text": "新偏好"}
    ], today="2026-12-13")
    assert added == original.replace("- 旧二条\n", "- 旧二条\n- 新偏好 (2026-12-13)\n")

    missing = extractor.merge_operations(original, [
        {"scope": "session", "action": "add", "section": "环境与工具事实", "text": "使用 Python"}
    ], today="2026-12-13")
    assert missing.startswith(original)
    assert missing.endswith("\n## 环境与工具事实\n- 使用 Python (2026-12-13)\n")
    assert "| 表格 | 原样 |" in missing and "中间段落" in missing


def test_merge_deduplicates_and_update_delete_ignore_fenced_examples():
    original = "- 喜欢咖啡 (2026-12-01)\n"
    duplicate = extractor.merge_operations(original, [
        {"scope": "session", "action": "add", "section": "其他", "text": "喜欢咖啡"}
    ], today="2026-12-13")
    assert duplicate == original

    original = (
        "- 旧条目\n- 待删除\n```md\n- 代码条目\n```\n"
    )
    result = extractor.merge_operations(original, [
        {"scope": "session", "action": "update", "section": "其他",
         "target": "旧条目", "text": "新条目"},
        {"scope": "session", "action": "delete", "target": "待删除"},
        {"scope": "session", "action": "delete", "target": "代码条目"},
        {"scope": "session", "action": "update", "section": "其他",
         "target": "不存在", "text": "降级追加"},
    ], today="2026-12-13")
    assert "- 新条目 (2026-12-13)\n" in result
    assert "- 待删除" not in result and "- 旧条目" not in result
    assert "```md\n- 代码条目\n```" in result
    assert "- 降级追加 (2026-12-13)" in result


def test_done_debounces_resets_and_merges_multiple_turns(memory_env):
    extractor.note_turn_start("debounce")
    assert extractor.schedule_done("debounce", "第一问", "第一答") is False
    first_timer = _latest_timer()
    assert first_timer.delay == extractor.EXTRACT_IDLE_DELAY
    assert first_timer.daemon is True
    assert memory_env["workers"] == []

    extractor.note_turn_start("debounce")
    assert first_timer.cancelled is True
    extractor.schedule_done("debounce", "第二问", "第二答")
    second_timer = _latest_timer()
    assert second_timer is not first_timer
    assert len(extractor._states["debounce"].pending) == 2

    second_timer.fire()
    workers = memory_env["workers"]
    assert len(workers) == 1 and workers[0][0] is extractor._extract_worker
    sid, turns, explicit = workers[0][1]
    assert sid == "debounce" and explicit is False
    assert [turn["query"] for turn in turns] == ["第一问", "第二问"]


def test_note_turn_end_does_not_extract_or_stick_later_debounce(memory_env):
    extractor.note_turn_start("stopped")
    extractor.note_turn_end("stopped")
    assert memory_env["workers"] == []
    assert _FakeTimer.instances == []

    extractor.note_turn_start("stopped")
    extractor.schedule_done("stopped", "正常轮", "回答")
    timer = _latest_timer()
    timer.fire()
    assert len(memory_env["workers"]) == 1
    assert memory_env["workers"][0][1][0] == "stopped"


def test_note_turn_end_reschedules_existing_pending_without_adding_turn(memory_env):
    extractor.schedule_done("pending", "先完成", "回答")
    first = _latest_timer()
    extractor.note_turn_start("pending")
    assert first.cancelled
    extractor.note_turn_end("pending")
    second = _latest_timer()
    assert second is not first
    assert len(extractor._states["pending"].pending) == 1
    second.fire()
    turns = memory_env["workers"][0][1][1]
    assert len(turns) == 1 and turns[0]["query"] == "先完成"


def test_normal_requires_both_switches_and_idle_delay(memory_env):
    memory_env["config"]["memory_auto_enabled"] = False
    assert extractor.schedule_done("off", "普通", "回答") is False
    assert _FakeTimer.instances == []
    memory_env["config"]["memory_enabled"] = False
    assert extractor.schedule_done("off", "请记住", "回答") is False
    assert memory_env["workers"] == []
    assert extractor.schedule_done("__nosession__", "请记住", "回答") is False


def test_explicit_fast_path_only_needs_master_and_skips_interval(memory_env):
    memory_env["config"]["memory_auto_enabled"] = False
    state = extractor._states.setdefault("fast", extractor._SessionState())
    state.last_started = time.monotonic()
    assert extractor.schedule_done("fast", "请记住当前偏好", "好的") is True
    workers = memory_env["workers"]
    assert len(workers) == 1
    sid, turns, explicit = workers[0][1]
    assert sid == "fast" and explicit is True
    assert len(turns) == 1 and turns[0]["query"] == "请记住当前偏好"
    assert _FakeTimer.instances == []


def test_explicit_does_not_merge_previous_pending_round(memory_env):
    extractor.schedule_done("fast-merge", "普通上一轮", "回答")
    extractor.note_turn_start("fast-merge")
    extractor.schedule_done("fast-merge", "请记住这一条", "回答")
    sid, turns, explicit = memory_env["workers"][0][1]
    assert explicit is True and len(turns) == 1
    assert turns[0]["query"] == "请记住这一条"
    assert len(extractor._states[sid].pending) == 1


def test_min_interval_defers_normal_but_not_explicit(memory_env):
    state = extractor._states.setdefault("interval", extractor._SessionState())
    state.last_started = time.monotonic()
    extractor.schedule_done("interval", "普通", "回答")
    timer = _latest_timer()
    assert timer.delay >= extractor.EXTRACT_MIN_INTERVAL - 0.1
    extractor._reset_state()
    _FakeTimer.instances = []

    state = extractor._states.setdefault("interval", extractor._SessionState())
    state.last_started = time.monotonic()
    extractor.schedule_done("interval", "remember this", "回答")
    assert len(memory_env["workers"]) == 1


def test_global_two_and_session_one_inflight_limits(memory_env):
    assert extractor.schedule_done("one", "remember", "a") is True
    assert extractor.schedule_done("two", "remember", "a") is True
    assert extractor.schedule_done("three", "remember", "a") is False
    assert len(memory_env["workers"]) == 2
    assert len(extractor._inflight_sessions) == 2

    # 同会话已有在途任务时也不能再占第二个槽位。
    extractor.schedule_done("one", "remember again", "a")
    assert len(memory_env["workers"]) == 2


def test_cooldown_applies_to_explicit_and_falls_back_to_debounce(memory_env):
    state = extractor._states.setdefault("cooldown", extractor._SessionState())
    state.cooldown_until = time.monotonic() + extractor.EXTRACT_RETRY_BACKOFF
    assert extractor.schedule_done("cooldown", "remember", "a") is False
    assert memory_env["workers"] == []
    assert _latest_timer().delay >= extractor.EXTRACT_RETRY_BACKOFF - 0.1


def test_background_start_failure_does_not_escape_or_leak_slot(memory_env, monkeypatch):
    def fail_start(*args):
        raise RuntimeError("cannot start")

    monkeypatch.setattr(extractor, "_spawn", fail_start)
    assert extractor.schedule_done("thread-error", "remember", "a") is False
    assert "thread-error" not in extractor._inflight_sessions
    assert extractor._inflight_count == 0
    assert extractor._states["thread-error"].cooldown_until > time.monotonic()


def test_extract_worker_single_call_writes_both_scopes(memory_env, monkeypatch):
    calls = []
    operations = [
        {"scope": "session", "action": "add", "section": "项目背景与决策", "text": "本会话决定"},
        {"scope": "global", "action": "add", "section": "用户偏好与反馈", "text": "跨会话偏好"},
    ]

    def fake_llm(messages, **kwargs):
        calls.append((messages, kwargs))
        import json
        return json.dumps(operations, ensure_ascii=False)

    monkeypatch.setattr(extractor.app_core, "call_llm", fake_llm)
    extractor._extract_worker("worker", [_turn()], False)
    assert len(calls) == 1
    assert calls[0][1] == {"attempts": 1, "timeout": extractor.EXTRACT_TIMEOUT}
    session_text = store.read_file("session", "worker", max_bytes=None)
    global_text = store.read_file("global", max_bytes=None)
    assert "本会话决定" in session_text and "跨会话偏好" not in session_text
    assert "跨会话偏好" in global_text and "本会话决定" not in global_text
    assert re.search(r"本会话决定 \(\d{4}-\d{2}-\d{2}\)", session_text)


def test_empty_operations_do_not_create_files_and_bad_json_sets_cooldown(monkeypatch):
    monkeypatch.setattr(extractor.app_core, "call_llm", lambda *a, **kw: "[]")
    extractor._extract_worker("empty", [_turn()], False)
    assert not store.memory_path("session", "empty").exists()
    assert not store.memory_path("global").exists()

    monkeypatch.setattr(extractor.app_core, "call_llm", lambda *a, **kw: "bad json")
    extractor._extract_worker("bad", [_turn()], False)
    assert extractor._states["bad"].cooldown_until > time.monotonic()
    assert not store.memory_path("session", "bad").exists()


@pytest.mark.parametrize("switch", ["memory_enabled", "memory_auto_enabled"])
def test_switch_off_during_normal_inflight_discards_result(memory_env, monkeypatch, switch):
    import json

    def fake_llm(*args, **kwargs):
        memory_env["config"][switch] = False
        return json.dumps([{"scope": "session", "action": "add", "section": "其他", "text": "丢弃"}])

    monkeypatch.setattr(extractor.app_core, "call_llm", fake_llm)
    extractor._extract_worker("disabled", [_turn()], False)
    assert not store.memory_path("session", "disabled").exists()


def test_explicit_inflight_still_writes_when_auto_switch_is_off(memory_env, monkeypatch):
    import json
    memory_env["config"]["memory_auto_enabled"] = False
    monkeypatch.setattr(extractor.app_core, "call_llm", lambda *a, **kw: json.dumps([
        {"scope": "session", "action": "add", "section": "其他", "text": "显式保留"}
    ]))
    extractor._extract_worker("explicit", [_turn()], True)
    assert "显式保留" in store.read_file("session", "explicit")


def test_merge_rereads_once_after_mtime_conflict(monkeypatch):
    snapshots = iter([
        store.MemorySnapshot("- 旧内容\n", 111, True, 8),
        store.MemorySnapshot("- 用户刚保存\n", 222, True, 12),
    ])
    monkeypatch.setattr(store, "snapshot", lambda *a, **kw: next(snapshots))
    writes = []

    def fake_write(scope, text, sid=None, expected_mtime_ns=None):
        writes.append((text, expected_mtime_ns))
        return len(writes) == 2

    monkeypatch.setattr(store, "write_text", fake_write)
    operations = [{"scope": "session", "action": "add", "section": "其他", "text": "新事实"}]
    extractor._write_operations("conflict", "session", operations)
    assert len(writes) == 2
    assert writes[0][1] == 111 and writes[1][1] == 222
    assert "旧内容" in writes[0][0]
    assert "用户刚保存" in writes[1][0] and "旧内容" not in writes[1][0]
    assert "新事实" in writes[1][0]


def test_refine_worker_one_call_updates_both_existing_files(memory_env, monkeypatch):
    import json
    store.write_text("session", "- 旧会话\n", "refine")
    store.write_text("global", "- 旧全局\n")
    calls = []

    def fake_llm(messages, **kwargs):
        calls.append((messages, kwargs))
        return json.dumps({"session": "- 新会话\n", "global": "- 新全局\n"})

    monkeypatch.setattr(extractor.app_core, "call_llm", fake_llm)
    extractor._refine_worker("refine", "最新摘要")
    assert len(calls) == 1
    assert calls[0][1] == {"attempts": 1, "timeout": extractor.REFINE_TIMEOUT}
    assert "旧会话" in calls[0][0][1]["content"]
    assert "旧全局" in calls[0][0][1]["content"]
    assert "最新摘要" in calls[0][0][1]["content"]
    assert store.read_file("session", "refine") == "- 新会话\n"
    assert store.read_file("global") == "- 新全局\n"


def test_refine_empty_or_bad_result_preserves_and_never_creates_empty(memory_env, monkeypatch):
    import json
    store.clear_session("empty-refine")
    monkeypatch.setattr(extractor.app_core, "call_llm", lambda *a, **kw: json.dumps({
        "session": "- 不应创建\n", "global": "- 不应创建\n"
    }))
    extractor._refine_worker("empty-refine", "摘要")
    assert store.read_file("session", "empty-refine") == ""
    assert not store.memory_path("global").exists()

    store.write_text("session", "- 保留原文\n", "bad-refine")
    monkeypatch.setattr(extractor.app_core, "call_llm", lambda *a, **kw: "not-json")
    extractor._refine_worker("bad-refine", "摘要")
    assert store.read_file("session", "bad-refine") == "- 保留原文\n"
    assert extractor._states["bad-refine"].cooldown_until > time.monotonic()


def test_refine_empty_key_and_switch_off_preserve_original(memory_env, monkeypatch):
    import json
    store.write_text("session", "- 原文\n", "keep")
    monkeypatch.setattr(extractor.app_core, "call_llm", lambda *a, **kw: json.dumps({
        "session": "", "global": "- 不创建\n"
    }))
    extractor._refine_worker("keep", "摘要")
    assert store.read_file("session", "keep") == "- 原文\n"
    assert not store.memory_path("global").exists()

    def disable_during_call(*args, **kwargs):
        memory_env["config"]["memory_enabled"] = False
        return json.dumps({"session": "- 覆盖\n", "global": ""})

    monkeypatch.setattr(extractor.app_core, "call_llm", disable_during_call)
    extractor._refine_worker("keep", "摘要")
    assert store.read_file("session", "keep") == "- 原文\n"


def test_refine_mtime_conflict_abandons_only_conflicting_file(memory_env, monkeypatch):
    import json
    store.write_text("session", "- 会话原文\n", "race")
    store.write_text("global", "- 全局原文\n")
    monkeypatch.setattr(extractor.app_core, "call_llm", lambda *a, **kw: json.dumps({
        "session": "- 会话精炼\n", "global": "- 全局精炼\n"
    }))
    real_write = store.write_text

    def conflict_session(scope, text, sid=None, expected_mtime_ns=None):
        if scope == "session":
            return False
        return real_write(scope, text, sid, expected_mtime_ns)

    monkeypatch.setattr(store, "write_text", conflict_session)
    extractor._refine_worker("race", "摘要")
    assert store.read_file("session", "race") == "- 会话原文\n"
    assert store.read_file("global") == "- 全局精炼\n"


def test_schedule_refine_async_slot_reuse_and_switch_guard(memory_env):
    assert extractor.schedule_refine("r1", "摘要") is True
    assert extractor.schedule_refine("r2", "摘要") is True
    assert extractor.schedule_refine("r3", "摘要") is False
    assert len(memory_env["workers"]) == 2
    assert all(job[0] is extractor._refine_worker for job in memory_env["workers"])

    extractor._reset_state()
    memory_env["workers"].clear()
    memory_env["config"]["memory_auto_enabled"] = False
    assert extractor.schedule_refine("r4", "摘要") is False
    assert memory_env["workers"] == []


def test_timing_reads_configurable_values(memory_env):
    """累积延迟与最小间隔以配置为准，且非法值回退内置默认。"""
    memory_env["config"]["memory_idle_delay"] = 20
    memory_env["config"]["memory_min_interval"] = 60
    assert extractor._timing("memory_idle_delay", extractor.EXTRACT_IDLE_DELAY) == 20.0
    assert extractor._timing("memory_min_interval", extractor.EXTRACT_MIN_INTERVAL) == 60.0

    memory_env["config"]["memory_idle_delay"] = "非法"
    assert extractor._timing("memory_idle_delay", extractor.EXTRACT_IDLE_DELAY) == 30.0


def test_schedule_uses_configured_idle_delay(memory_env):
    """去抖计时器按配置的延迟时间创建。"""
    memory_env["config"]["memory_idle_delay"] = 50
    memory_env["config"]["memory_min_interval"] = 60
    extractor.note_turn_start("cfg")
    assert extractor.schedule_done("cfg", "问题", "回答") is False
    assert _FakeTimer.instances, "应创建去抖计时器"
    assert _FakeTimer.instances[-1].delay >= 50


def test_extract_prompt_contains_existing_entries(memory_env, monkeypatch):
    """抽取时把已有会话/全局条目交给模型，并要求同义内容用 update 改写。"""
    store.write_text("session", "# 会话记忆\n\n## 其他\n- 本会话方案定为 A\n",
                            sid="have")
    store.write_text("global", "# 全局记忆\n\n## 用户偏好与反馈\n- 用户不喜欢吃辣\n")

    captured = {}

    def fake_llm(messages, **kwargs):
        captured["messages"] = messages
        return "[]"

    monkeypatch.setattr(extractor.app_core, "call_llm", fake_llm)
    extractor._extract_worker("have", [{"query": "随便聊聊", "answer": "好"}], explicit=True)

    prompt = captured["messages"][1]["content"]
    assert "【已有会话记忆条目】" in prompt
    assert "- 本会话方案定为 A" in prompt
    assert "【已有全局记忆条目】" in prompt
    assert "- 用户不喜欢吃辣" in prompt
    assert "请用 update 改写" in prompt
    assert "不要新增重复条目" in prompt


def test_existing_entries_text_is_bounded(memory_env):
    """已有条目清单有条数与字数上限，避免撑爆抽取输入。"""
    body = "".join(f"- 条目{i:02d} " + "内容" * 80 + "\n" for i in range(60))
    store.write_text("global", "# 全局记忆\n\n## 其他\n" + body)
    text = extractor._existing_entries_text("global", None)
    assert text.count("\n- ") + 1 <= extractor._EXISTING_MAX_ENTRIES
    assert len(text) <= extractor._EXISTING_MAX_CHARS + extractor._EXISTING_MAX_ENTRIES
    assert "…" in text


def test_extraction_system_prompt_prefers_session_for_session_only_facts():
    """归属规则按顺序判定：仅本会话有用 → session，跨会话成立 → global。"""
    system = prompts.MEMORY_EXTRACT_SYSTEM
    assert "只对本次会话有用 → session" in system
    assert "跨会话仍然成立 → global" in system
    assert "本次会话选定的方案或参数" in system
    assert "用户身份与偏好一律进 global" in system
    # 不得再出现与 session 冲突的旧表述
    assert "全局记忆宁缺毋滥" not in system


def test_refine_prompt_requires_merging_synonym_duplicates():
    """精炼要求把措辞不同但同义的条目合并为一条。"""
    system = prompts.MEMORY_REFINE_SYSTEM
    assert "表达同一事实但措辞不同的条目必须合并为一条" in system


def test_add_skips_or_supersedes_contained_entries():
    """同一事实的详略两版只留一条：新条目更完整时替换旧条目，反之跳过。"""
    text = "# 全局记忆\n\n## 用户偏好与反馈\n- 用户不吃辣\n"
    longer = extractor.merge_operations(
        text, [{"scope": "global", "action": "add", "section": "用户偏好与反馈",
                "text": "用户不吃辣，不希望被推荐川菜等辣味菜品"}], scope="global")
    assert longer.count("\n- ") == 1
    assert "不希望被推荐川菜" in longer

    shorter = extractor.merge_operations(
        longer, [{"scope": "global", "action": "add", "section": "用户偏好与反馈",
                  "text": "用户不吃辣"}], scope="global")
    assert shorter == longer


def test_subsumed_entry_ignores_short_fragments():
    """短片段（少于 6 字）不参与包含判断，避免误合并。"""
    assert extractor._subsumed_entry([(3, "猫")], "用户喜欢猫") is None
