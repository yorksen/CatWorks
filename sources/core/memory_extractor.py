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
"""轮末记忆抽取、操作合并、去抖并发控制与压缩后的双文件精炼。"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from dataclasses import dataclass, field
from datetime import date
from difflib import SequenceMatcher

from sources.core import app_config, app_core, memory_store, prompts

logger = logging.getLogger(__name__)

EXTRACT_TIMEOUT = 120
EXTRACT_RETRY_BACKOFF = 60
EXTRACT_MAX_INFLIGHT = 2
# 默认值；实际以配置 memory_idle_delay / memory_min_interval 为准（设置页可调）
EXTRACT_IDLE_DELAY = 30
EXTRACT_MIN_INTERVAL = 120
REFINE_TIMEOUT = 180

_TURN_CLIP_CHARS = 4000
_TRANSCRIPT_MAX_CHARS = 20000
# 抽取时提供给模型的已有条目上限：条数、单条字符数与总字符数
_EXISTING_MAX_ENTRIES = 40
_EXISTING_ENTRY_CHARS = 120
_EXISTING_MAX_CHARS = 2000
_DATE_RE = re.compile(r"\s*\(\d{4}-\d{2}-\d{2}\)\s*$")
_FENCED_JSON_RE = re.compile(r"^\s*```(?:json)?[ \t]*\n([\s\S]*?)\n[ \t]*```\s*$", re.IGNORECASE)


@dataclass
class _SessionState:
    active: int = 0
    pending: list[dict] = field(default_factory=list)
    timer: threading.Timer | None = None
    last_started: float = 0.0
    cooldown_until: float = 0.0


_states: dict[str, _SessionState] = {}
_inflight_sessions: set[str] = set()
_inflight_count = 0
_lock = threading.RLock()


def _valid_sid(sid) -> bool:
    try:
        memory_store.memory_path("session", sid)
        return True
    except (TypeError, ValueError):
        return False


def _enabled(auto: bool) -> bool:
    if not bool(app_config.get("memory_enabled")):
        return False
    return bool(app_config.get("memory_auto_enabled")) if auto else True


def _timing(key: str, fallback: int) -> float:
    """读取可配置的记忆生成时间（秒），非法值回退内置默认。"""
    try:
        raw = app_config.get(key, fallback)
    except TypeError:
        # 测试里可能注入只收 key 的假 get
        raw = app_config.get(key)
    try:
        return float(raw)
    except (TypeError, ValueError):
        return float(fallback)


def _cancel_timer(state: _SessionState) -> None:
    timer = state.timer
    state.timer = None
    if timer is not None:
        timer.cancel()


def _reserve_locked(sid: str) -> bool:
    global _inflight_count
    if sid in _inflight_sessions or _inflight_count >= EXTRACT_MAX_INFLIGHT:
        return False
    _inflight_sessions.add(sid)
    _inflight_count += 1
    return True


def _release(sid: str) -> None:
    global _inflight_count
    with _lock:
        if sid in _inflight_sessions:
            _inflight_sessions.remove(sid)
            _inflight_count = max(0, _inflight_count - 1)


def _schedule_locked(sid: str, state: _SessionState) -> None:
    _cancel_timer(state)
    if state.active or not state.pending or not _enabled(auto=True):
        return
    now = time.monotonic()
    delay = max(
        0.0,
        _timing("memory_idle_delay", EXTRACT_IDLE_DELAY),
        state.last_started + _timing("memory_min_interval", EXTRACT_MIN_INTERVAL) - now,
        state.cooldown_until - now,
    )
    timer = threading.Timer(delay, _scheduled_start, args=(sid,))
    timer.daemon = True
    state.timer = timer
    timer.start()


def _spawn(target, *args) -> None:
    thread = threading.Thread(target=target, args=args, daemon=True)
    thread.start()


def _launch(target, sid: str, *args) -> bool:
    try:
        _spawn(target, sid, *args)
        return True
    except Exception:
        _release(sid)
        _set_cooldown(sid)
        logger.exception("记忆后台线程启动失败：sid=%s", sid)
        return False


def note_turn_start(sid: str) -> None:
    if not _valid_sid(sid):
        return
    with _lock:
        state = _states.setdefault(sid, _SessionState())
        state.active += 1
        _cancel_timer(state)


def note_turn_end(sid: str) -> None:
    """结束非 done 轮次的 idle 追踪，不加入任何待抽取内容。"""
    if not _valid_sid(sid):
        return
    with _lock:
        state = _states.get(sid)
        if state is None:
            return
        state.active = max(0, state.active - 1)
        if state.active == 0 and state.pending:
            _schedule_locked(sid, state)


def schedule_done(sid: str, query: str, answer: str, resume_answer=None) -> bool:
    if not _valid_sid(sid):
        return False
    explicit = has_explicit_intent(query)
    turn = {"query": query, "answer": answer, "resume_answer": resume_answer}
    reserved = False
    with _lock:
        state = _states.setdefault(sid, _SessionState())
        state.active = max(0, state.active - 1)

        if not _enabled(auto=False) or (not explicit and not _enabled(auto=True)):
            state.pending.clear()
            _cancel_timer(state)
            return False

        if explicit or _enabled(auto=True):
            state.pending.append(turn)
        if state.active:
            return False

        now = time.monotonic()
        if explicit and now >= state.cooldown_until and _reserve_locked(sid):
            state.pending.pop()  # 快速通道只携带当前轮，之前待处理轮次仍按普通流程走。
            state.last_started = now
            reserved = True

        if state.pending and _enabled(auto=True):
            _schedule_locked(sid, state)
        elif not _enabled(auto=True):
            state.pending.clear()
            _cancel_timer(state)

    if reserved:
        return _launch(_extract_worker, sid, [turn], True)
    return False


def _scheduled_start(sid: str) -> None:
    reserved = False
    with _lock:
        state = _states.get(sid)
        if state is None:
            return
        state.timer = None
        if state.active or not state.pending or not _enabled(auto=True):
            if not _enabled(auto=True):
                state.pending.clear()
            return
        now = time.monotonic()
        earliest = max(state.cooldown_until,
                       state.last_started + _timing("memory_min_interval", EXTRACT_MIN_INTERVAL))
        if now < earliest:
            _schedule_locked(sid, state)
            return
        if not _reserve_locked(sid):
            state.pending.clear()  # 在途名额不足时本轮跳过，不排队。
            return
        turns = state.pending[:]
        state.pending.clear()
        state.last_started = now
        reserved = True
    if reserved:
        _launch(_extract_worker, sid, turns, False)


def has_explicit_intent(query: str) -> bool:
    text = str(query or "").lower()
    return any(word in text for word in ("记住", "记一下", "请记住", "帮我记住")) or \
        re.search(r"\bremember\b", text, re.IGNORECASE) is not None


def _clip_turn_value(value) -> str:
    return str(value or "")[:_TURN_CLIP_CHARS]


def build_transcript(turns) -> str:
    rendered = []
    for turn in turns or []:
        if isinstance(turn, dict):
            query = turn.get("query")
            answer = turn.get("answer")
            resume = turn.get("resume_answer")
        else:
            values = list(turn)
            query = values[0] if values else ""
            answer = values[1] if len(values) > 1 else ""
            resume = values[2] if len(values) > 2 else None
        lines = [f"用户：{_clip_turn_value(query)}", f"助手：{_clip_turn_value(answer)}"]
        if resume:
            lines.append(f"已确认的用户答复：{_clip_turn_value(resume)}")
        rendered.append("\n".join(lines))

    selected: list[str] = []
    total = 0
    for chunk in reversed(rendered):
        extra = len(chunk) + (2 if selected else 0)
        if total + extra > _TRANSCRIPT_MAX_CHARS:
            break
        selected.append(chunk)
        total += extra
    return "\n\n".join(reversed(selected))


def _decode_json(raw):
    if not isinstance(raw, str) or not raw.strip():
        return None
    text = raw.strip()
    match = _FENCED_JSON_RE.fullmatch(text)
    if match:
        text = match.group(1).strip()
    try:
        return json.loads(text)
    except (TypeError, ValueError, json.JSONDecodeError):
        return None


def _normalize_operations(data) -> list[dict]:
    if not isinstance(data, list):
        return []
    operations = []
    for item in data:
        if not isinstance(item, dict):
            continue
        scope = item.get("scope")
        action = item.get("action")
        if scope not in ("session", "global") or action not in ("add", "update", "delete"):
            continue
        section = item.get("section")
        if section not in memory_store.SECTION_NAMES:
            section = "其他"
        text = str(item.get("text") or "").strip()
        target = str(item.get("target") or "")
        if action in ("add", "update") and not text:
            continue
        if action == "delete" and not target.strip():
            continue
        operations.append({
            "scope": scope, "action": action, "section": section,
            "text": text, "target": target,
        })
    return operations


def parse_operations(raw) -> list[dict]:
    return _normalize_operations(_decode_json(raw))


def _scan_lines(lines):
    entries = []
    headings = []
    in_fence = False
    for index, line in enumerate(lines):
        plain = line.rstrip("\r\n")
        if plain.lstrip().startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        if plain.startswith("- ") and plain[2:].strip():
            entries.append((index, plain[2:]))
        match = re.match(r"^(#{1,6})[ \t]+(.+?)\s*$", plain)
        if match:
            headings.append((index, len(match.group(1)), match.group(2).strip()))
    return entries, headings


def _dated_text(text: str, today) -> str:
    value = " ".join(str(text or "").splitlines()).strip()
    if value.startswith("- "):
        value = value[2:].strip()
    day = str(today) if today is not None else date.today().isoformat()
    if value and not _DATE_RE.search(value):
        value = f"{value} ({day})"
    return value


def _canonical_entry(text: str) -> str:
    return re.sub(r"\s+", " ", _DATE_RE.sub("", text).strip())


def _is_duplicate(entries, value: str) -> bool:
    canonical = _canonical_entry(value)
    for _index, existing in entries:
        other = _canonical_entry(existing)
        if canonical == other:
            return True
        if min(len(canonical), len(other)) >= 12 and \
                SequenceMatcher(None, canonical, other).ratio() >= 0.95:
            return True
    return False


def _subsumed_entry(entries, value: str) -> tuple[str, int] | None:
    """检查包含关系：一段措辞包含另一段，说明是同一事实的详略两版。

    返回 ("dup", index) 表示新条目已被已有条目覆盖，跳过；
    返回 ("supersede", index) 表示新条目更完整，应替换已有条目。
    """
    canonical = _canonical_entry(value)
    if not canonical:
        return None
    for index, existing in entries:
        other = _canonical_entry(existing)
        if not other or other == canonical:
            continue
        if len(other) >= 4 and other in canonical:
            return ("supersede", index)
        if len(canonical) >= 4 and canonical in other:
            return ("dup", index)
    return None


def _insert_add(lines, section: str, value: str, newline: str) -> None:
    entries, headings = _scan_lines(lines)
    if _is_duplicate(entries, value):
        return
    subsumed = _subsumed_entry(entries, value)
    if subsumed:
        kind, index = subsumed
        if kind == "dup":
            return
        old = lines[index]
        ending = "\r\n" if old.endswith("\r\n") else "\n" if old.endswith("\n") else \
            "\r" if old.endswith("\r") else ""
        lines[index] = f"- {value}{ending}"
        return
    heading = next((item for item in headings if item[1] == 2 and item[2] == section), None)
    if heading is None:
        if lines:
            if not lines[-1].endswith(("\n", "\r")):
                lines[-1] += newline
            if lines[-1].strip():
                lines.append(newline)
        lines.extend([f"## {section}{newline}", f"- {value}{newline}"])
        return

    start = heading[0]
    end = len(lines)
    for index, _level, _title in headings:
        if index > start:
            end = index
            break
    section_entries = [index for index, _text in entries if start < index < end]
    insert_at = section_entries[-1] + 1 if section_entries else start + 1
    if insert_at > 0 and insert_at == len(lines) and not lines[insert_at - 1].endswith(("\n", "\r")):
        lines[insert_at - 1] += newline
    lines.insert(insert_at, f"- {value}{newline}")


def merge_operations(text: str, operations, scope: str = "session",
                     file_existed: bool = True, today=None) -> str:
    original = str(text or "")
    ops = [op for op in _normalize_operations(operations) if op["scope"] == scope]
    if not ops:
        return original
    if not file_existed and not original and not any(
            op["action"] in ("add", "update") for op in ops):
        return original

    base = memory_store.skeleton(scope) if not file_existed and not original else original
    newline = "\r\n" if "\r\n" in base else "\n"
    lines = base.splitlines(keepends=True)

    for op in ops:
        action = op["action"]
        if action == "add" or (action == "update" and not op["target"]):
            _insert_add(lines, op["section"], _dated_text(op["text"], today), newline)
            continue

        entries, _headings = _scan_lines(lines)
        match = next((index for index, value in entries if value == op["target"]), None)
        if action == "delete":
            if match is not None:
                lines.pop(match)
            continue

        value = _dated_text(op["text"], today)
        if match is None:
            _insert_add(lines, op["section"], value, newline)
        else:
            old = lines[match]
            ending = "\r\n" if old.endswith("\r\n") else "\n" if old.endswith("\n") else \
                "\r" if old.endswith("\r") else ""
            lines[match] = f"- {value}{ending}"
    return "".join(lines)


def _set_cooldown(sid: str) -> None:
    with _lock:
        state = _states.setdefault(sid, _SessionState())
        state.cooldown_until = time.monotonic() + EXTRACT_RETRY_BACKOFF


def _write_operations(sid: str, scope: str, operations: list[dict]) -> None:
    for attempt in range(2):
        snap = memory_store.snapshot(scope, sid if scope == "session" else None)
        if snap.exists and snap.size > memory_store.MEMORY_FILE_MAX_BYTES:
            logger.warning("记忆文件过大，跳过自动合并以免截断：scope=%s", scope)
            return
        merged = merge_operations(snap.text, operations, scope, snap.exists)
        if merged == snap.text and (snap.exists or not merged):
            return
        expected = snap.mtime_ns if snap.exists else None
        if memory_store.write_text(scope, merged, sid if scope == "session" else None,
                                   expected_mtime_ns=expected):
            return
        if attempt == 1:
            logger.warning("记忆自动合并发生连续 mtime 冲突，本轮放弃：scope=%s", scope)


def _existing_entries_text(scope: str, sid: str | None) -> str:
    """列出已有条目交给模型，便于用 update 改写而不是换措辞重复新增。"""
    try:
        text = memory_store.read_file(
            scope, sid if scope == "session" else None,
            max_bytes=memory_store.MEMORY_FILE_MAX_BYTES)
    except Exception:
        logger.exception("读取已有记忆条目失败：scope=%s", scope)
        return ""
    lines: list[str] = []
    total = 0
    for entry in memory_store.parse_entries(text)[:_EXISTING_MAX_ENTRIES]:
        value = entry if len(entry) <= _EXISTING_ENTRY_CHARS else \
            entry[:_EXISTING_ENTRY_CHARS] + "…"
        if total + len(value) > _EXISTING_MAX_CHARS:
            break
        total += len(value)
        lines.append(f"- {value}")
    return "\n".join(lines)


def _extract_worker(sid: str, turns: list[dict], explicit: bool = False) -> None:
    try:
        raw = app_core.call_llm(
            [
                {"role": "system", "content": prompts.MEMORY_EXTRACT_SYSTEM},
                {"role": "user", "content": prompts.memory_extract_user_prompt(
                    build_transcript(turns), explicit,
                    _existing_entries_text("session", sid),
                    _existing_entries_text("global", None))},
            ],
            attempts=1,
            timeout=EXTRACT_TIMEOUT,
        )
        data = _decode_json(raw)
        if not isinstance(data, list):
            _set_cooldown(sid)
            logger.warning("记忆抽取返回空或非法 JSON：sid=%s", sid)
            return
        if not _enabled(auto=not explicit):
            return
        operations = _normalize_operations(data)
        for scope in ("session", "global"):
            scoped = [op for op in operations if op["scope"] == scope]
            if scoped:
                _write_operations(sid, scope, scoped)
    except Exception:
        _set_cooldown(sid)
        logger.exception("记忆抽取失败：sid=%s", sid)
    finally:
        _release(sid)


def schedule_refine(sid: str, summary: str) -> bool:
    if not _valid_sid(sid) or not _enabled(auto=True):
        return False
    with _lock:
        state = _states.setdefault(sid, _SessionState())
        if time.monotonic() < state.cooldown_until or not _reserve_locked(sid):
            return False
    try:
        return _launch(_refine_worker, sid, summary)
    except Exception:
        logger.exception("记忆精炼调度失败：sid=%s", sid)
        return False


def _refine_worker(sid: str, summary: str) -> None:
    try:
        session_snap = memory_store.snapshot("session", sid)
        global_snap = memory_store.snapshot("global")
        raw = app_core.call_llm(
            [
                {"role": "system", "content": prompts.MEMORY_REFINE_SYSTEM},
                {"role": "user", "content": prompts.memory_refine_user_prompt(
                    session_snap.text, global_snap.text, str(summary or ""))},
            ],
            attempts=1,
            timeout=REFINE_TIMEOUT,
        )
        data = _decode_json(raw)
        if not isinstance(data, dict):
            _set_cooldown(sid)
            logger.warning("记忆精炼返回空或非法 JSON：sid=%s", sid)
            return
        if not _enabled(auto=True):
            return

        for scope, snap in (("session", session_snap), ("global", global_snap)):
            value = data.get(scope)
            if not snap.exists or not snap.text or not isinstance(value, str) or not value.strip():
                continue
            if snap.size > memory_store.MEMORY_FILE_MAX_BYTES:
                logger.warning("记忆文件过大，跳过精炼写回：scope=%s", scope)
                continue
            if value == snap.text:
                continue
            target_sid = sid if scope == "session" else None
            try:
                if not memory_store.write_text(scope, value, target_sid,
                                               expected_mtime_ns=snap.mtime_ns):
                    logger.warning("记忆精炼发生 mtime 冲突，放弃该文件：scope=%s", scope)
            except OSError:
                logger.exception("记忆精炼写回失败：scope=%s", scope)
    except Exception:
        _set_cooldown(sid)
        logger.exception("记忆精炼失败：sid=%s", sid)
    finally:
        _release(sid)


def _reset_state() -> None:
    """测试辅助：取消去抖并清空调度状态，不等待已在后台运行的调用。"""
    global _inflight_count
    with _lock:
        for state in _states.values():
            _cancel_timer(state)
        _states.clear()
        _inflight_sessions.clear()
        _inflight_count = 0
