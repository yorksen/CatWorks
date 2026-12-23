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
"""react_agent 任务模式监督循环测试（AC-6 至 AC-14、AC-19、AC-21）。

使用脚本化假 agent 逐 pass 回放事件，不发起真实模型调用。
"""

import asyncio
from types import SimpleNamespace

import pytest

from sources.agents import react_agent as ra
from sources.tasks import board as bd
from sources.tasks import controller as task_controller_mod


def _model_event(content="", tool_calls=None):
    msg = SimpleNamespace(
        type="ai", content=content, tool_calls=tool_calls,
        invalid_tool_calls=[], usage_metadata=None, response_metadata={})
    return {"event": "on_chat_model_end", "data": {"output": msg}, "name": "model"}


def _tool_start(name, rid="r1"):
    return {"event": "on_tool_start", "name": name, "data": {"input": {}}, "run_id": rid}


def _tool_end(name, out, rid="r1"):
    return {"event": "on_tool_end", "name": name,
            "data": {"output": SimpleNamespace(content=out)}, "run_id": rid}


class _ScriptedAgent:
    """每次 astream_events 取一个脚本（可调用对象）回放事件。"""

    def __init__(self, scripts):
        self.scripts = list(scripts)

    def astream_events(self, payload, version=None, config=None):
        script = self.scripts.pop(0)

        async def _gen():
            for ev in script():
                yield ev

        return _gen()


def _install(monkeypatch, scripts):
    agent = _ScriptedAgent(scripts)
    monkeypatch.setattr(
        ra, "get_agent",
        lambda web_search=False, mode="auto", level="off", extra_body=None,
        task_mode=False: agent)
    monkeypatch.setattr(ra, "_llm_identity", lambda: ("local", "test-model"))
    monkeypatch.setattr(ra, "_initial_extra_body", lambda level, model, provider: {})
    return agent


def _collect(task_plan, query="原始请求", approval_mode="manual"):
    async def _run():
        return [ev async for ev in ra.stream_query(
            query, mode="auto", history=[], task_plan=task_plan,
            approval_mode=approval_mode)]

    return asyncio.run(_run())


def _ask_script(question_type="yes_no", question="是否继续？", options=None):
    def script():
        ctl = task_controller_mod.get_active_controller()
        ok, msg = ctl.ask_question(question_type, question, options)
        assert ok, msg
        return [_tool_start("ask_user"),
                _tool_end("ask_user", "已向用户提出确认问题"),
                _model_event("")]
    return script


def _plan(*tasks):
    return {"mode": "task_run", "tasks": list(tasks)}


def _answer(title, text, depends=None):
    return {"title": title, "instruction": text,
            "source_spans": [text], "expects": "answer",
            "depends_on": depends or []}


def _action(title, text, targets=None, depends=None):
    return {"title": title, "instruction": text,
            "source_spans": [text], "expects": "action",
            "targets": targets or [], "depends_on": depends or []}


@pytest.fixture(autouse=True)
def _clean_ctx():
    ra._reset_metadata_ctx()
    ra._reset_file_ops_ctx()
    ra._set_assets_root(None)
    ra._set_session_id(None)
    task_controller_mod.set_active_controller(None)
    yield
    ra._reset_metadata_ctx()
    ra._reset_file_ops_ctx()
    ra._set_assets_root(None)
    ra._set_session_id(None)
    task_controller_mod.set_active_controller(None)


def test_two_answer_tasks_auto_advance_and_final_summary(monkeypatch):
    _install(monkeypatch, [
        lambda: [_model_event("答案一")],
        lambda: [_model_event("答案二")],
    ])
    events = _collect(_plan(_answer("甲", "问题甲"), _answer("乙", "问题乙")))
    types = [e["type"] for e in events]
    assert types.count("task_run_snapshot") >= 3
    assert "task_run_reset" in types
    done = events[-1]
    assert done["type"] == "done"
    assert done["task_run_status"] == "completed"
    assert done["task_run_id"]
    final = [e for e in events if e["type"] == "finalize_answer"][-1]["text"]
    assert "全部 2 个任务已完成" in final
    assert "答案一" in final and "答案二" in final


def test_action_task_requires_real_write_then_write_todos(monkeypatch):
    def script_write():
        return [_tool_start("create_file"), _tool_end("create_file", "已创建：out/a.md"),
                _model_event("已写入")]

    agent = _ScriptedAgent([script_write, _apply_todos_script()])
    monkeypatch.setattr(
        ra, "get_agent",
        lambda web_search=False, mode="auto", level="off", extra_body=None,
        task_mode=False: agent)
    monkeypatch.setattr(ra, "_llm_identity", lambda: ("local", "test-model"))
    monkeypatch.setattr(ra, "_initial_extra_body", lambda level, model, provider: {})

    events = _collect(_plan(_action("写文件", "写 a.md", targets=["out/a.md"])))
    done = events[-1]
    assert done["task_run_status"] == "completed"
    final = [e for e in events if e["type"] == "finalize_answer"][-1]["text"]
    assert "[完成]" in final


def test_answer_task_full_text_survives_pointer_summary(monkeypatch):
    """正文写出完整答案、result 只写「已在上方给出」时，最终回答仍展示完整正文。"""
    full = "方案1：忽远忽近的温柔，像风穿过指缝。\n方案2：越是在乎的人，越是猜不透。"

    def script():
        ctl = task_controller_mod.get_active_controller()
        todos = [{"step_id": t["step_id"], "status": "pending"}
                 for t in ctl.board["tasks"]]
        todos[0] = {"step_id": todos[0]["step_id"], "status": "completed",
                    "result": "五个总结方案已在上方给出，你可以挑一个。"}
        assert ctl.apply_todos(todos)[0] is True
        return [_model_event(full),
                _tool_start("write_todos"),
                _tool_end("write_todos", "已更新任务白板")]

    _install(monkeypatch, [script])
    events = _collect(_plan(_answer("写总结", "给这首歌写总结，给5个方案")))
    assert events[-1]["task_run_status"] == "completed"
    final = [e for e in events if e["type"] == "finalize_answer"][-1]["text"]
    assert "方案2：越是在乎的人，越是猜不透。" in final


def test_repeated_invalid_write_todos_ends_pass(monkeypatch):
    """同一错误连续被拒时立即结束本轮，不再无限调用 write_todos。"""
    def script():
        ctl = task_controller_mod.get_active_controller()
        todos = [{"step_id": t["step_id"], "status": "pending"}
                 for t in ctl.board["tasks"]]
        todos[0] = {"step_id": todos[0]["step_id"], "status": "completed",
                    "result": "写好了"}
        for _ in range(10):
            ctl.apply_todos(todos)
            yield _tool_start("write_todos")
            yield _tool_end("write_todos", "错误：动作任务缺少真实的成功写工具结果")

    _install(monkeypatch, [script])
    events = _collect(_plan(_action("写文件", "写 a.md", targets=["a.md"])))
    calls = [e for e in events if e["type"] == "tool_call" and e["tool"] == "write_todos"]
    assert len(calls) == 3
    assert events[-1]["task_run_status"] == "completed_with_errors"
    final = [e for e in events if e["type"] == "finalize_answer"][-1]["text"]
    assert "[失败]" in final and "停止重试" in final


def _apply_todos_script():
    def script():
        ctl = task_controller_mod.get_active_controller()
        ctl.record_tool_evidence("create_file", "已创建：out/a.md")
        todos = [{"step_id": t["step_id"], "status": "pending"} for t in ctl.board["tasks"]]
        todos[0] = {"step_id": todos[0]["step_id"], "status": "completed",
                    "result": "文件已写入"}
        assert ctl.apply_todos(todos)[0] is True
        return [_tool_start("write_todos"),
                _tool_end("write_todos", "已更新任务白板"),
                _model_event("")]
    return script


def test_no_progress_fails_task_and_continues_independent(monkeypatch):
    _install(monkeypatch, [
        lambda: [_model_event("")],
        lambda: [_model_event("")],
        lambda: [_model_event("第二项答案")],
    ])
    events = _collect(_plan(_action("做不到", "做动作"),
                            _answer("问答", "回答问题")))
    done = events[-1]
    assert done["task_run_status"] == "completed_with_errors"
    final = [e for e in events if e["type"] == "finalize_answer"][-1]["text"]
    assert "[失败]" in final
    assert "[完成]" in final
    assert "连续两次未产生有效进展" in final


def test_dependency_failure_blocks_dependent_task(monkeypatch):
    _install(monkeypatch, [
        lambda: [_model_event("")],
        lambda: [_model_event("")],
        lambda: [_model_event("第三项答案")],
    ])
    events = _collect(_plan(
        _action("动作", "做动作"),
        _answer("依赖任务", "依赖动作", depends=[0]),
        _answer("独立任务", "独立完成"),
    ))
    done = events[-1]
    assert done["task_run_status"] == "completed_with_errors"
    final = [e for e in events if e["type"] == "finalize_answer"][-1]["text"]
    assert "[阻塞]" in final
    assert "依赖任务未成功完成" in final
    # 第三项仍执行
    assert "第三项答案" in final


def _video_tool_script(out):
    return [_tool_start("generate_video_references"),
            _tool_end("generate_video_references", out),
            _model_event("")]


def test_video_failure_then_success_keeps_single_final_answer(monkeypatch):
    """任务模式：视频先失败、续跑成功时，不得把失败定稿与成功定稿拼接成矛盾正文。"""
    _install(monkeypatch, [
        lambda: _video_tool_script("错误：ComfyUI 执行失败：execution_interrupted"),
        lambda: _video_tool_script("已生成视频（已保存到资产）：模板验证/v.mp4"),
        _apply_todos_script(),
    ])
    events = _collect(_plan(_action("生成视频", "生成 v.mp4", targets=["模板验证/v.mp4"])))
    finals = [e["text"] for e in events if e["type"] == "finalize_answer"]
    assert len(finals) == 1
    assert "视频生成失败" not in finals[0]
    assert "[完成]" in finals[0]


def test_video_failure_final_answer_in_direct_mode_unchanged(monkeypatch):
    """普通聊天：视频失败仍立即定稿说明原因，行为不变。"""
    _install(monkeypatch, [
        lambda: _video_tool_script("错误：ComfyUI 执行失败：execution_interrupted")])
    events = _collect(None)
    finals = [e["text"] for e in events if e["type"] == "finalize_answer"]
    assert len(finals) == 1
    assert "视频生成失败，本轮问答已终止" in finals[0]
    assert "execution_interrupted" in finals[0]


def test_manual_approval_pauses_with_question_event(monkeypatch):
    _install(monkeypatch, [_ask_script()])
    events = _collect(_plan(_answer("问答", "回答问题")))
    types = [e["type"] for e in events]
    assert "task_question" in types
    done = events[-1]
    assert done["type"] == "done"
    assert done["task_run_status"] == "waiting_for_user"
    assert done["task_question"]["question_type"] == "yes_no"
    final = [e for e in events if e["type"] == "finalize_answer"]
    assert final == []  # 等待时不生成最终汇总


def test_ai_approval_answers_yes_and_continues(monkeypatch):
    _install(monkeypatch, [_ask_script(), lambda: [_model_event("已完成")]])
    events = _collect(_plan(_answer("问答", "回答问题")), approval_mode="ai")
    types = [e["type"] for e in events]
    assert "task_question_resolved" in types
    resolved = [e for e in events if e["type"] == "task_question_resolved"][0]
    assert resolved["source"] == "ai" and resolved["answer"] == "是"
    done = events[-1]
    assert done["task_run_status"] == "completed"
    # 同一任务在 AI 代答后继续执行，只执行一次
    snapshots = [e for e in events if e["type"] == "task_run_snapshot"]
    assert snapshots[-1]["snapshot"]["tasks"][0]["status"] == "completed"


def test_ai_approval_blocks_critical_question(monkeypatch):
    _install(monkeypatch, [_ask_script(question="是否删除该目录？")])
    events = _collect(_plan(_answer("清理", "删除目录")), query="删除目录",
                      approval_mode="ai")
    done = events[-1]
    assert done["task_run_status"] == "waiting_for_user"
    assert done["task_question"]["risk"] == "critical"
    assert "task_question_resolved" not in [e["type"] for e in events]


def test_resume_prompt_forbids_repeating_answered_question():
    from sources.tasks import board as bd

    board = bd.create_board("r1", "sid", "原始请求", [
        {"title": "问答", "instruction": "回答问题", "source_spans": ["问答"],
         "expects": "answer"},
    ])
    board["last_question"] = {
        "step_id": "s1", "question": "是否继续生成第二张图？",
    }
    prompt = ra.build_task_pass_prompt(
        "原始请求", board, board["tasks"][0], resume_note="是")
    assert "【已确认的问题】" in prompt
    assert "是否继续生成第二张图？" in prompt
    assert "不得再次调用 ask_user 询问同一问题" in prompt


def test_task_pass_prompt_requires_full_answer_in_result():
    board = bd.create_board("r1", "sid", "原始请求", [
        {"title": "写版本", "instruction": "写5个片尾诗句版本", "source_spans": ["写5个片尾诗句版本"],
         "expects": "answer"},
    ])
    prompt = ra.build_task_pass_prompt("原始请求", board, board["tasks"][0])
    assert "完整答案正文" in prompt
    assert "不能只写「已完成/已生成」等摘要" in prompt


def test_ask_user_registered_in_task_and_direct_mode():
    """两种模式都有 ask_user：任务模式走白板等待，direct 模式渲染选项卡片。"""
    names = [getattr(t, "name", "") for t in ra._build_tools(task_mode=True)]
    assert "ask_user" in names and "write_todos" in names
    direct = [getattr(t, "name", "") for t in ra._build_tools(task_mode=False)]
    assert direct.count("ask_user") == 1 and "write_todos" not in direct


def test_direct_path_unchanged_no_task_events(monkeypatch):
    _install(monkeypatch, [lambda: [_model_event("直接答案")]])
    events = _collect(None)
    types = [e["type"] for e in events]
    assert "task_run_snapshot" not in types
    assert types[-1] == "done"
    assert "task_run_id" not in events[-1]
