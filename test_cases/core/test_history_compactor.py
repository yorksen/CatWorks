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
"""历史对话自动压缩：纯逻辑与摘要生成测试。

覆盖 specs/doing/历史对话自动压缩.md 的核心算法：
- 轮数口径、触发边界、保留区间与新并入区间计算；
- 摘要有效性校验（只依赖 user mid 前缀）、重建原因；
- 注入位置与 mid 不变、不新增中途 system；
- 摘要输入拼装（跳过 system / 空正文、超长截断）；
- 分块（map-reduce）、块数上限裁剪与字符上限；
- 摘要后处理（去代码围栏/引号、按段落截断）。
"""

import pytest

from sources.core import history_compactor as hc


def _history(rounds, start_mid=1, with_system=False):
    """构造 rounds 轮一问一答历史（含助手消息；可选工具轨迹 system 附注）。"""
    out = []
    mid = start_mid
    for i in range(rounds):
        out.append({"mid": mid, "role": "user", "content": f"问题{i}"})
        out.append({"mid": mid + 10000, "role": "assistant", "content": f"回答{i}"})
        if with_system:
            out.append({"role": "system", "content": f"轨迹{i}"})
        mid += 1
    return out


def _record(rounds, mids, summary="旧摘要正文"):
    return {"summary": summary, "covered_rounds": rounds,
            "covered_user_mids": list(mids)}


# ---------------- 触发与区间 ----------------

def test_below_threshold_no_compaction():
    history = _history(20)
    plan = hc.build_plan(history, None, 50)
    assert plan["needs_compaction"] is False
    assert plan["effective"] == history
    assert plan["effective_rounds"] == 21
    assert plan["reason"] == "threshold"


def test_trigger_keeps_last_ten_rounds():
    history = _history(51)
    plan = hc.build_plan(history, None, 50)
    assert plan["needs_compaction"] is True
    assert plan["pending_rounds"] == 41
    assert plan["kept_rounds"] == 10
    assert plan["total_covered_rounds"] == 41
    users = hc.user_indices(history)
    assert plan["tail_start"] == users[41]
    assert plan["pending_start"] == users[0]
    # 待压缩区间正好 41 轮：mid 1..41 的 user 消息
    assert [h["mid"] for h in plan["to_compress"] if h["role"] == "user"] == \
        list(range(1, 42))


def test_summary_valid_reuses_and_reduces_rounds():
    history = _history(52)
    users = [h["mid"] for h in history if h["role"] == "user"]
    record = _record(41, users[:41])
    plan = hc.build_plan(history, record, 50)
    assert plan["valid"] is True
    assert plan["needs_compaction"] is False
    assert plan["effective_rounds"] == 12
    # 有效视图首条 user 消息已注入摘要块，mid 保持不变
    first = plan["effective"][0]
    assert first["mid"] == users[41]
    assert first["content"].startswith(hc.SUMMARY_HEADER)
    assert "旧摘要正文" in first["content"]
    # 有效视图不新增独立消息，user 条数 = 52 - 41
    assert sum(1 for h in plan["effective"] if h["role"] == "user") == 11


def test_missing_user_mid_invalidates_summary_and_rebuilds():
    history = _history(51)
    users = [h["mid"] for h in history if h["role"] == "user"]
    record = _record(5, users[:5])
    assert hc.summary_is_valid(record, history) is True
    # 删除已压缩区间内的第 3 条用户气泡：前缀断裂
    broken = [h for h in history if h.get("mid") != users[2]]
    assert hc.summary_is_valid(record, broken) is False
    plan = hc.build_plan(broken, record, 50)
    assert plan["valid"] is False
    assert plan["reason"] == "rebuild"
    assert plan["covered_rounds"] == 0
    assert plan["needs_compaction"] is True


def test_assistant_mid_not_used_for_validation():
    """删除已压缩区间内的助手消息不影响摘要有效性。"""
    history = _history(20)
    users = [h["mid"] for h in history if h["role"] == "user"]
    record = _record(5, users[:5])
    broken = [h for h in history if not (h["role"] == "assistant" and h["mid"] == 10001)]
    assert hc.summary_is_valid(record, broken) is True


def test_empty_or_missing_record_is_invalid():
    history = _history(5)
    assert hc.summary_is_valid(None, history) is False
    assert hc.summary_is_valid({"summary": "", "covered_rounds": 0,
                                "covered_user_mids": []}, history) is False
    assert hc.summary_is_valid({"summary": "x", "covered_rounds": 2,
                                "covered_user_mids": []}, history) is False


# ---------------- 摘要输入拼装 ----------------

def test_transcript_skips_system_and_empty():
    history = _history(2, with_system=True)
    history.append({"mid": 999, "role": "user", "content": "   "})
    text = hc.build_transcript(history)
    assert "轨迹" not in text
    assert "用户：问题0" in text and "助手：回答0" in text
    # 空正文条目不进入
    assert "\n\n\n\n" not in text


def test_clip_message_keeps_head_and_tail():
    text = "A" * 4000 + "B" * 4000
    clipped = hc.clip_message(text)
    assert clipped.startswith("A" * 100)
    assert clipped.endswith("B" * 100)
    assert "中间省略" in clipped
    assert hc.clip_message("短文本") == "短文本"


# ---------------- 摘要生成 ----------------

def test_compact_single_chunk_calls_llm_once(monkeypatch):
    calls = []

    def fake_summarize(text, target):
        calls.append((text, target))
        return "  【目标与背景】\n做一件事  "

    monkeypatch.setattr(hc, "_summarize", fake_summarize)
    result = hc.compact("", _history(2))
    assert len(calls) == 1
    assert result["chunks"] == 1
    assert result["summary"].startswith("【目标与背景】")
    assert result["source_chars"] > 0
    assert result["summary_chars"] == len(result["summary"])


def test_compact_prepends_old_summary(monkeypatch):
    seen = []

    def fake_summarize(text, target):
        seen.append(text)
        return "新摘要"

    monkeypatch.setattr(hc, "_summarize", fake_summarize)
    hc.compact("旧摘要", _history(1))
    assert "【此前对话摘要】" in seen[0]
    assert "旧摘要" in seen[0]


def test_compact_chunked_when_input_exceeds_limit(monkeypatch):
    calls = []

    def fake_summarize(text, target):
        calls.append((text, target))
        return f"块摘要{len(calls)}"

    monkeypatch.setattr(hc, "_summarize", fake_summarize)
    history = []
    for i in range(25):
        history.append({"mid": i + 1, "role": "user", "content": "字" * 2000})
        history.append({"mid": i + 10001, "role": "assistant", "content": "答" * 2000})
    result = hc.compact("", history)
    assert result["chunks"] > 1
    assert len(calls) == result["chunks"] + 1
    # 中间块摘要按 CHUNK_SUMMARY_CHARS 作为目标长度
    assert calls[0][1] == hc.CHUNK_SUMMARY_CHARS
    assert calls[-1][1] == hc.SUMMARY_MAX_CHARS


def test_compact_drops_earliest_when_too_many_chunks(monkeypatch):
    groups = [[{"mid": i + 1, "role": "user", "content": f"第{i}轮"}] for i in range(12)]
    monkeypatch.setattr(hc, "split_into_chunks", lambda messages, max_chars=0: groups)
    monkeypatch.setattr(hc, "_summarize", lambda text, target: "摘要")
    result = hc.compact("", [g[0] for g in groups])
    assert result["dropped"] is True
    assert result["summary"].endswith(hc.DROPPED_HINT)
    assert result["chunks"] == hc.MAX_CHUNKS


def test_compact_empty_llm_result(monkeypatch):
    monkeypatch.setattr(hc, "_summarize", lambda text, target: "")
    result = hc.compact("", _history(2))
    assert result["summary"] == ""


def test_normalize_summary_strips_fences_and_quotes():
    assert hc.normalize_summary("```\n【目标与背景】\n内容\n```") == "【目标与背景】\n内容"
    assert hc.normalize_summary("「摘要」") == "摘要"
    long_text = "第一段" * 400
    out = hc.normalize_summary(long_text)
    assert len(out) <= hc.SUMMARY_MAX_CHARS


# ---------------- 文案 ----------------

def test_prompt_texts():
    assert "上限（50 轮）" in hc.start_text({"reason": "threshold", "limit": 50})
    assert "被删除" in hc.start_text({"reason": "rebuild", "limit": 50})
    assert "2 轮已归纳" in hc.done_text(2, 10)
    assert hc.failed_text("超时").startswith("历史对话压缩失败（超时）")


@pytest.mark.parametrize("record", [None, {}, {"summary": "x"}])
def test_build_plan_without_covered_mids(record):
    plan = hc.build_plan(_history(3), record, 50)
    assert plan["needs_compaction"] is False
    assert plan["effective_rounds"] == 4
