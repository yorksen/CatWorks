"""TaskIntake 接入与保守降级测试（AC-1 至 AC-4）。"""

import asyncio
import json

from sources.tasks import intake as ti


def _run(coro):
    return asyncio.run(coro)


def _chat_reply(text):
    async def _chat(_prompt):
        return {"text": text, "usage": {"total_tokens": 10}}
    return _chat


def test_validate_direct():
    norm, err = ti.validate_intake({"mode": "direct", "direct_reason": "闲聊"}, "你好")
    assert not err
    assert norm["mode"] == "direct"
    assert norm["tasks"] == []


def test_validate_multi_task_with_exact_spans():
    query = "1. 修改文件\n2. 生成图片\n3. 整理总结"
    data = {"mode": "task_run", "tasks": [
        {"title": "修改", "instruction": "改文件", "source_spans": ["修改文件"],
         "expects": "action", "targets": ["a.md"], "expected_writes": 1},
        {"title": "生图", "instruction": "生成图", "source_spans": ["生成图片"],
         "expects": "action", "depends_on": [0]},
        {"title": "总结", "instruction": "整理", "source_spans": ["整理总结"],
         "expects": "answer"},
    ]}
    norm, err = ti.validate_intake(data, query)
    assert not err, err
    assert len(norm["tasks"]) == 3
    assert norm["tasks"][1]["depends_on"] == [0]


def test_validate_rejects_fabricated_span():
    data = {"mode": "task_run", "tasks": [
        {"title": "编造", "instruction": "做", "source_spans": ["用户没说的事"],
         "expects": "answer"}]}
    _, err = ti.validate_intake(data, "只说了改文件")
    assert "精确子串" in err


def test_validate_rejects_uncovered_list_item():
    query = "1. 改文件\n2. 生成图片"
    data = {"mode": "task_run", "tasks": [
        {"title": "改", "instruction": "改", "source_spans": ["改文件"],
         "expects": "action"}]}
    _, err = ti.validate_intake(data, query)
    assert "未被任务覆盖" in err


def test_classify_direct():
    text = json.dumps({"mode": "direct", "direct_reason": "单一问答", "tasks": []},
                      ensure_ascii=False)
    res = _run(ti.classify("什么是 Markdown", _chat_reply(text)))
    assert res["mode"] == "direct"
    assert res["fallback"] is False


def test_classify_repairs_once_then_succeeds():
    bad = json.dumps({"mode": "task_run", "tasks": [
        {"title": "x", "instruction": "x", "source_spans": ["不存在"],
         "expects": "answer"}]}, ensure_ascii=False)
    good = json.dumps({"mode": "direct", "direct_reason": "ok", "tasks": []},
                      ensure_ascii=False)
    calls = {"n": 0}

    async def chat(_prompt):
        calls["n"] += 1
        return {"text": bad if calls["n"] == 1 else good, "usage": None}

    res = _run(ti.classify("你好", chat))
    assert res["mode"] == "direct"
    assert calls["n"] == 2


def test_classify_high_risk_error_for_explicit_list():
    async def chat(_prompt):
        return {"text": "不是 JSON", "usage": None}

    res = _run(ti.classify("1. 改文件\n2. 生成图片", chat))
    assert res["mode"] == "error"
    assert res["fallback"] is False


def test_classify_fallback_single_task_run():
    async def chat(_prompt):
        return {"text": "不是 JSON", "usage": None}

    res = _run(ti.classify("帮我看看这段话通不通顺", chat))
    assert res["mode"] == "task_run"
    assert res["fallback"] is True
    assert len(res["tasks"]) == 1
    task = res["tasks"][0]
    assert task["expects"] == "answer"
    assert task["expected_writes"] == 1
    assert "逐项完成" in task["instruction"]


def test_classify_chat_exception_falls_back_for_single_request():
    async def chat(_prompt):
        raise RuntimeError("network down")

    res = _run(ti.classify("解释一下什么是 ReAct", chat))
    assert res["mode"] == "task_run"
    assert res["fallback"] is True
