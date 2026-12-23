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


def test_tool_name_target_is_not_action_target():
    """用户只说「用某工具生成方案」时，工具名不能当作动作目标，任务应为回答型。"""
    query = "使用write_todo工具的方式生成这5个方案"
    data = {"mode": "task_run", "tasks": [
        {"title": "生成5个方案", "instruction": "生成这5个方案",
         "source_spans": [query], "expects": "action",
         "targets": ["write_todo"], "expected_writes": 1}]}
    norm, err = ti.validate_intake(data, query)
    assert not err, err
    task = norm["tasks"][0]
    assert task["expects"] == "answer"
    assert task["targets"] == []
    assert task["expected_writes"] is None


def test_tool_name_target_with_punctuation_is_filtered():
    query = "使用write_todo工具的方式生成这5个方案"
    data = {"mode": "task_run", "tasks": [
        {"title": "生成5个方案", "instruction": "生成这5个方案",
         "source_spans": [query], "expects": "action",
         "targets": ["`write_todo()`", "write_todos 工具", "upscale_video"]}]}
    norm, err = ti.validate_intake(data, query)
    assert not err, err
    assert norm["tasks"][0]["targets"] == []
    assert norm["tasks"][0]["expects"] == "answer"


def test_real_path_target_is_kept_as_action():
    query = "在 docs 下创建 my_plan.md 和 测试文件.txt"
    data = {"mode": "task_run", "tasks": [
        {"title": "创建文档", "instruction": "创建两个文档",
         "source_spans": ["创建 my_plan.md"], "expects": "action",
         "targets": ["docs/my_plan.md", "测试文件.txt"], "expected_writes": 2}]}
    norm, err = ti.validate_intake(data, query)
    assert not err, err
    task = norm["tasks"][0]
    assert task["expects"] == "action"
    assert task["targets"] == ["docs/my_plan.md", "测试文件.txt"]
    assert task["expected_writes"] == 2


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


def test_validate_accepts_more_than_twenty_tasks():
    """批量任务列表不设固定数量上限，25 个任务应全部保留。"""
    query = "将视频片段 seg_003 到 seg_027 依次超分到 1080P"
    data = {"mode": "task_run", "tasks": [
        {"title": f"超分 seg_{i:03d}",
         "instruction": f"将 seg_{i:03d}.mp4 超分到 1080P",
         "source_spans": [query], "expects": "action",
         "targets": [f"超分视频片段/1080P/seg_{i:03d}.mp4"],
         "expected_writes": 1}
        for i in range(3, 28)
    ]}
    norm, err = ti.validate_intake(data, query)
    assert not err, err
    assert len(norm["tasks"]) == 25
    assert [task["step_id"] for task in norm["tasks"]] == [f"s{i}" for i in range(1, 26)]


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


def test_validate_infers_missing_spans_from_query():
    """模型漏填 source_spans 时，从 title/instruction 与原文的交集回填。"""
    query = "创建4个测试文件，分别为txt, json, lrc和md类型的文件，然后在它们里面写入测试内容"
    data = {"mode": "task_run", "tasks": [
        {"title": "创建txt测试文件", "instruction": "创建txt测试文件并写入测试内容",
         "expects": "action"},
        {"title": "创建json测试文件", "instruction": "创建json测试文件并写入测试内容",
         "expects": "action"},
    ]}
    norm, err = ti.validate_intake(data, query)
    assert not err, err
    assert len(norm["tasks"]) == 2
    for task in norm["tasks"]:
        assert task["source_spans"]
        assert task["source_spans"][0] in query


def test_validate_rejects_unrelated_task_missing_spans():
    """漏填 source_spans 且与原文无足够交集的任务仍判失败。"""
    data = {"mode": "task_run", "tasks": [
        {"title": "删除数据库", "instruction": "清空全部用户数据", "expects": "action"}]}
    _, err = ti.validate_intake(data, "创建文件并写入内容")
    assert "缺少 source_spans" in err


def test_classify_infers_missing_spans_instead_of_error():
    """接入结果只缺 source_spans 时自动回填，不再直接判为高风险失败。"""
    query = "创建4个测试文件，分别为txt, json, lrc和md类型的文件，然后在它们里面写入测试内容"
    text = json.dumps({"mode": "task_run", "tasks": [
        {"title": "创建txt测试文件", "instruction": "创建txt测试文件并写入测试内容",
         "expects": "action"},
        {"title": "创建md测试文件", "instruction": "创建md测试文件并写入测试内容",
         "expects": "action"},
    ]}, ensure_ascii=False)
    res = _run(ti.classify(query, _chat_reply(text)))
    assert res["mode"] == "task_run"
    assert res.get("error", "") == ""
    assert len(res["tasks"]) == 2


def test_intake_prompt_includes_recent_history():
    """接入提示应携带最近对话，帮助理解「它们/依次」等指代。"""
    prompt = ti.intake_prompt("依次删除它们", history=[
        {"role": "user", "content": "创建4个测试文件，分别为txt, json, lrc和md类型"},
        {"role": "assistant", "content": "已创建 test.md / test.json / test.txt / test.lrc"},
    ])
    assert "最近对话" in prompt
    assert "创建4个测试文件" in prompt
    assert "本次用户原文" in prompt
    assert prompt.index("创建4个测试文件") < prompt.index("依次删除它们")


def test_validate_followup_missing_spans_uses_whole_query():
    """短句指代漏填 source_spans 时，用整句原文作为锚点。"""
    query = "依次删除它们"
    history = [{"role": "user", "content": "创建4个测试文件，分别为txt, json, lrc和md类型"}]
    data = {"mode": "task_run", "tasks": [
        {"title": "删除md测试文件", "instruction": "删除 test.md", "expects": "action"},
        {"title": "删除json测试文件", "instruction": "删除 test.json", "expects": "action"},
    ]}
    norm, err = ti.validate_intake(data, query, history)
    assert not err, err
    assert [t["source_spans"] for t in norm["tasks"]] == [[query], [query]]


def test_validate_followup_without_history_still_rejected():
    """没有历史上下文时，与原文无交集的任务不能借整句锚点放行。"""
    data = {"mode": "task_run", "tasks": [
        {"title": "删除md测试文件", "instruction": "删除 test.md", "expects": "action"}]}
    _, err = ti.validate_intake(data, "依次删除它们")
    assert "缺少 source_spans" in err


def test_classify_followup_with_history_splits_tasks():
    """带历史时，指代型多动作请求可拆成多个任务且不因漏填 spans 失败。"""
    query = "依次删除它们"
    history = [{"role": "user", "content": "创建4个测试文件，分别为txt, json, lrc和md类型"}]
    text = json.dumps({"mode": "task_run", "tasks": [
        {"title": "删除md测试文件", "instruction": "删除 test.md", "expects": "action"},
        {"title": "删除json测试文件", "instruction": "删除 test.json", "expects": "action"},
        {"title": "删除txt测试文件", "instruction": "删除 test.txt", "expects": "action"},
        {"title": "删除lrc测试文件", "instruction": "删除 test.lrc", "expects": "action"},
    ]}, ensure_ascii=False)
    res = _run(ti.classify(query, _chat_reply(text), history))
    assert res["mode"] == "task_run"
    assert res.get("error", "") == ""
    assert len(res["tasks"]) == 4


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


def test_protective_task_moved_before_overwriting_actions():
    """「不要删除原文件、我要做对比」必须排在超分/覆盖动作之前，不能变成末尾收尾任务。"""
    query = "把视频片段seg_001分别超分到720P和1080P, 不要删除原来的文件, 我要做对比"
    data = {"mode": "task_run", "tasks": [
        {"title": "seg_001 超分到 720P", "instruction": "把 seg_001 超分到 720P",
         "source_spans": ["把视频片段seg_001分别超分到720P"], "expects": "action",
         "targets": ["超分视频片段/720P/seg_001.mp4"], "expected_writes": 1},
        {"title": "seg_001 超分到 1080P", "instruction": "把 seg_001 超分到 1080P",
         "source_spans": ["和1080P"], "expects": "action",
         "targets": ["超分视频片段/1080P/seg_001.mp4"], "expected_writes": 1,
         "depends_on": [0]},
        {"title": "保留原片用于对比", "instruction": "保留原片，不要删除",
         "source_spans": ["不要删除原来的文件"], "expects": "answer"},
    ]}
    norm, err = ti.validate_intake(data, query)
    assert not err, err
    tasks = norm["tasks"]
    assert tasks[0]["title"] == "保留原片用于对比"
    # 顺序变化后旧下标失效，依赖必须清空，避免指向被挪走的任务
    assert [t["step_id"] for t in tasks] == ["s1", "s2", "s3"]
    assert all(t["depends_on"] == [] for t in tasks)


def test_protective_task_already_first_is_untouched():
    """保护性任务本来就在首位时，顺序与依赖都不改动。"""
    query = "保留原片不要删除，然后把 seg_001 超分到 720P"
    data = {"mode": "task_run", "tasks": [
        {"title": "保留原片", "instruction": "复制原片到备份目录",
         "source_spans": ["保留原片不要删除"], "expects": "action",
         "targets": ["备份/seg_001.mp4"], "expected_writes": 1},
        {"title": "超分到 720P", "instruction": "把 seg_001 超分到 720P",
         "source_spans": ["然后把 seg_001 超分到 720P"], "expects": "action",
         "targets": ["720P/seg_001.mp4"], "expected_writes": 1, "depends_on": [0]},
    ]}
    norm, err = ti.validate_intake(data, query)
    assert not err, err
    assert [t["title"] for t in norm["tasks"]] == ["保留原片", "超分到 720P"]
    assert norm["tasks"][1]["depends_on"] == [0]


def test_intake_prompt_requires_protective_requirement_first():
    """接入提示词必须显式要求保护性要求排在覆盖性动作之前。"""
    p = ti.intake_prompt("把视频超分到720P，不要删除原片")
    assert "保护性" in p
    assert "不要删除原片" in p
    assert "第 1 个任务" in p
