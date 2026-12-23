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
"""任务监督控制器单元测试（AC-5 至 AC-14、AC-20）。"""

from sources.tasks import board as bd
from sources.tasks.controller import (
    TaskController,
    _strip_asset_root_prefix,
)

WRITE_DOMAINS = {
    "create_file": "file",
    "write_file_content": "file",
    "generate_image": "image",
    "search_images": "image",
    "grade_video": "video",
}


def _tasks():
    return [
        {"title": "写文件", "instruction": "写 a.md 与 b.md", "source_spans": ["写文件"],
         "expects": "action", "targets": ["out/a.md", "out/b.md"]},
        {"title": "回答问题", "instruction": "回答", "source_spans": ["回答"],
         "expects": "answer"},
    ]


def _ctl(tasks=None, sid=None):
    b = bd.create_board("r1", sid, "原始请求", tasks or _tasks())
    return TaskController(b, sid, write_domains=WRITE_DOMAINS)


def _todos(ctl, status, result="", error=""):
    out = []
    for t in ctl.board["tasks"]:
        item = {"step_id": t["step_id"], "status": "pending"}
        if t["step_id"] == ctl.board["current_step_id"]:
            item["status"] = status
            if result:
                item["result"] = result
            if error:
                item["error"] = error
        out.append(item)
    return out


def test_start_pass_marks_current_in_progress():
    ctl = _ctl()
    task = ctl.start_pass()
    assert task["step_id"] == "s1"
    assert ctl.board["current_step_id"] == "s1"
    assert task["status"] == bd.STATUS_IN_PROGRESS


def test_answer_task_auto_accepts_candidate():
    ctl = _ctl([
        {"title": "问答", "instruction": "回答", "source_spans": ["问答"],
         "expects": "answer"},
        {"title": "再答", "instruction": "再答", "source_spans": ["再答"],
         "expects": "answer"},
    ])
    ctl.start_pass()
    ctl.note_pass("这是一个答案")
    assert ctl.finish_pass() == "advance"
    assert ctl.board["tasks"][0]["status"] == bd.STATUS_COMPLETED
    assert ctl.board["tasks"][0]["result"] == "这是一个答案"


def test_answer_task_rejects_restated_instruction():
    """回答型任务把任务要求复述进 result 时拒绝完成，避免最终回答看不到答案。"""
    instr = "根据《猜不透》歌词写5个两句式片尾诗句版本，每版第二句都包含猜不透"
    ctl = _ctl([{"title": "写片尾诗句", "instruction": instr,
                 "source_spans": ["写片尾诗句"], "expects": "answer"}])
    ctl.start_pass()
    ok, msg = ctl.apply_todos(_todos(ctl, "completed", result=instr))
    assert ok is False
    assert "复述" in msg or "完整答案" in msg
    # 给出真实答案内容后允许完成
    ok, msg = ctl.apply_todos(_todos(
        ctl, "completed",
        result="版本1：\n忽远忽近的温柔，我偏猜不透。\n版本2：\n忽冷忽热的从前，谁都猜不透。"))
    assert ok is True, msg
    assert ctl.board["tasks"][0]["status"] == bd.STATUS_COMPLETED


def test_answer_task_prefers_full_pass_text_over_pointer_summary():
    """result 只是「已在上方给出」这类指代摘要时，用本 pass 正文中的完整答案覆盖。"""
    ctl = _ctl([{"title": "写总结", "instruction": "给这首歌写一段总结，给5个方案",
                 "source_spans": ["写总结"], "expects": "answer"}])
    ctl.start_pass()
    ok, msg = ctl.apply_todos(_todos(
        ctl, "completed", result="五个总结方案已在上方给出，你可以挑一个。"))
    assert ok is True, msg
    full = "方案1：忽远忽近的温柔，像风穿过指缝。\n方案2：越是在乎的人，越是猜不透。"
    ctl.note_pass(full)
    assert ctl.finish_pass() == "advance"
    assert ctl.board["tasks"][0]["result"] == full


def test_identical_write_todos_rejections_stop_retry_and_keep_answer():
    """同一错误连续被拒 3 次即停止重试；回答型任务已有正文时收编为结果。"""
    ctl = _ctl([{"title": "生成方案", "instruction": "生成5个方案",
                 "source_spans": ["生成5个方案"], "expects": "answer"}])
    ctl.start_pass()
    todos = _todos(ctl, "completed", result="生成5个方案")
    for _ in range(2):
        ok, _ = ctl.apply_todos(todos)
        assert ok is False
        assert ctl.reject_exhausted is False
    ok, msg = ctl.apply_todos(todos)
    assert ok is False
    assert "停止重试" in msg
    assert ctl.reject_exhausted is True
    ctl.note_pass("方案1：忽远忽近的温柔。\n方案2：越是在乎的人，越是猜不透。")
    assert ctl.finish_pass() == "advance"
    assert "方案2" in ctl.board["tasks"][0]["result"]


def test_identical_rejections_fail_action_task():
    """动作任务反复提交无效证据时直接失败，避免无限重试。"""
    ctl = _ctl()
    ctl.start_pass()
    todos = _todos(ctl, "completed", result="写好了")
    for _ in range(3):
        ok, _ = ctl.apply_todos(todos)
        assert ok is False
    assert ctl.reject_exhausted is True
    assert ctl.finish_pass() == "failed"
    assert ctl.board["tasks"][0]["status"] == bd.STATUS_FAILED
    assert "停止重试" in ctl.board["tasks"][0]["error"]


def test_action_task_requires_target_evidence():
    ctl = _ctl()
    ctl.start_pass()
    # 没有任何写证据 → 拒绝完成
    ok, msg = ctl.apply_todos(_todos(ctl, "completed", result="写好了"))
    assert ok is False
    assert "缺少" in msg
    # 只覆盖一个目标 → 仍拒绝
    ctl.record_tool_evidence("create_file", "已创建：out/a.md")
    ok, msg = ctl.apply_todos(_todos(ctl, "completed", result="写好了"))
    assert ok is False
    assert "b.md" in msg
    # 覆盖两个目标 → 允许完成
    ctl.record_tool_evidence("create_file", "已创建：out/b.md")
    ok, msg = ctl.apply_todos(_todos(ctl, "completed", result="写好了"))
    assert ok is True, msg
    assert ctl.board["tasks"][0]["status"] == bd.STATUS_COMPLETED
    assert ctl.accepted_this_pass is True
    assert ctl.finish_pass() == "advance"


def test_search_images_is_not_write_evidence():
    ctl = _ctl([{"title": "搜图", "instruction": "搜图", "source_spans": ["搜图"],
                 "expects": "action"}])
    ctl.start_pass()
    ctl.record_tool_evidence("search_images", "已找到图片")
    ok, msg = ctl.apply_todos(_todos(ctl, "completed", result="搜到了"))
    assert ok is False
    assert "缺少" in msg


def test_expected_writes_count():
    ctl = _ctl([{"title": "写两次", "instruction": "写两次", "source_spans": ["写两次"],
                 "expects": "action", "expected_writes": 2}])
    ctl.start_pass()
    ctl.record_tool_evidence("create_file", "已创建 a.md")
    ok, _ = ctl.apply_todos(_todos(ctl, "completed", result="ok"))
    assert ok is False
    ctl.record_tool_evidence("write_file_content", "已写入 b.md")
    ok, _ = ctl.apply_todos(_todos(ctl, "completed", result="ok"))
    assert ok is True


def test_cannot_complete_future_task_or_revert_current():
    ctl = _ctl()
    ctl.start_pass()
    todos = _todos(ctl, "in_progress")
    todos[1]["status"] = "completed"
    todos[1]["result"] = "越权完成"
    ok, msg = ctl.apply_todos(todos)
    assert ok is False
    assert "pending" in msg

    todos = _todos(ctl, "pending")
    ok, msg = ctl.apply_todos(todos)
    assert ok is False
    assert "回退" in msg


def test_full_step_id_list_required():
    ctl = _ctl()
    ctl.start_pass()
    ok, msg = ctl.apply_todos([{"step_id": "s1", "status": "failed", "error": "x"}])
    assert ok is False
    assert "完整" in msg


def test_no_progress_marks_failed_then_continues():
    ctl = _ctl([
        {"title": "动作", "instruction": "做", "source_spans": ["动作"],
         "expects": "action"},
        {"title": "回答", "instruction": "答", "source_spans": ["回答"],
         "expects": "answer"},
    ])
    ctl.start_pass()
    assert ctl.finish_pass() == "continue"
    assert ctl.finish_pass() == "failed"
    assert ctl.board["tasks"][0]["status"] == bd.STATUS_FAILED
    # 下一个独立任务仍可执行
    nxt = ctl.start_pass()
    assert nxt["step_id"] == "s2"
    ctl.note_pass("答案")
    assert ctl.finish_pass() == "advance"
    assert ctl.finalize() == bd.RUN_COMPLETED_WITH_ERRORS


def test_dependency_failure_blocks_dependent():
    ctl = _ctl([
        {"title": "动作", "instruction": "做", "source_spans": ["动作"],
         "expects": "action"},
        {"title": "依赖", "instruction": "依赖", "source_spans": ["依赖"],
         "expects": "answer", "depends_on": [0]},
        {"title": "独立", "instruction": "独立", "source_spans": ["独立"],
         "expects": "answer"},
    ])
    ctl.start_pass()
    ctl.finish_pass()
    ctl.finish_pass()  # 连续两次无进展 → s1 failed
    nxt = ctl.start_pass()
    assert nxt["step_id"] == "s3"
    assert ctl.board["tasks"][1]["status"] == bd.STATUS_BLOCKED
    ctl.note_pass("独立完成")
    ctl.finish_pass()
    assert ctl.finalize() == bd.RUN_COMPLETED_WITH_ERRORS


def test_ask_question_enters_waiting_without_failing_task():
    ctl = _ctl([
        {"title": "问答", "instruction": "回答", "source_spans": ["问答"],
         "expects": "answer"},
        {"title": "后续", "instruction": "后续", "source_spans": ["后续"],
         "expects": "answer"},
    ])
    ctl.start_pass()
    before = ctl.board["no_progress_count"]
    ok, msg = ctl.ask_question("yes_no", "是否继续生成？")
    assert ok, msg
    assert ctl.board["status"] == bd.RUN_WAITING_FOR_USER
    assert ctl.board["pending_input"]["step_id"] == "s1"
    assert ctl.board["pending_input"]["approval_mode"] == "manual"
    assert ctl.board["resume_cursor"]["current_step_id"] == "s1"
    ctl.note_pass("")
    assert ctl.finish_pass() == "waiting"
    assert ctl.board["no_progress_count"] == before
    assert ctl.board["tasks"][0]["status"] == bd.STATUS_IN_PROGRESS
    assert ctl.board["tasks"][1]["status"] == bd.STATUS_PENDING


def test_only_one_pending_question_allowed():
    ctl = _ctl()
    ctl.start_pass()
    assert ctl.ask_question("yes_no", "继续吗？")[0] is True
    ok, msg = ctl.ask_question("yes_no", "再问一次？")
    assert ok is False and "已有" in msg


def test_approval_mode_switch_only_affects_later_questions():
    modes = ["manual"]
    board = bd.create_board("r1", None, "原始请求", _tasks())
    ctl = TaskController(board, None, write_domains=WRITE_DOMAINS,
                         approval_mode="manual",
                         approval_mode_provider=lambda: modes[0])
    ctl.start_pass()
    assert ctl.ask_question("yes_no", "第一个问题？")[0] is True
    assert ctl.board["pending_input"]["approval_mode"] == "manual"
    ctl.accept_answer("yes")
    # 运行中切换为 AI：只影响之后产生的问题
    modes[0] = "ai"
    assert ctl.ask_question("yes_no", "第二个问题？")[0] is True
    assert ctl.board["pending_input"]["approval_mode"] == "ai"


def test_accept_answer_resumes_same_task_without_rerun():
    ctl = _ctl([
        {"title": "问答", "instruction": "回答", "source_spans": ["问答"],
         "expects": "answer"},
        {"title": "后续", "instruction": "后续", "source_spans": ["后续"],
         "expects": "answer"},
    ])
    ctl.start_pass()
    ctl.ask_question("yes_no", "是否继续？")
    ctl.finish_pass()
    answer, err = ctl.accept_answer("yes")
    assert err == "" and answer["answer"] == "是"
    assert ctl.board["status"] == bd.RUN_RUNNING
    assert ctl.board["pending_input"] is None
    assert ctl.board["last_question"]["answer"]["answer"] == "是"
    assert "是" in ctl.resume_note
    # 恢复后仍是同一个当前任务，不重跑已完成任务
    task = ctl.start_pass()
    assert task["step_id"] == "s1"
    ctl.note_pass("第一项完成")
    assert ctl.finish_pass() == "advance"
    nxt = ctl.start_pass()
    assert nxt["step_id"] == "s2"


def test_text_question_fallback_enters_waiting():
    ctl = _ctl([{"title": "问答", "instruction": "回答", "source_spans": ["问答"],
                 "expects": "answer"}])
    ctl.start_pass()
    ctl.note_pass("任务需要确认：是否继续执行下一步？")
    assert ctl.finish_pass() == "waiting"
    assert ctl.board["status"] == bd.RUN_WAITING_FOR_USER
    assert ctl.board["pending_input"]["question_type"] == "yes_no"
    assert ctl.board["pending_input"]["source"] == "text"
    assert ctl.board["tasks"][0]["status"] == bd.STATUS_IN_PROGRESS


def test_resolve_ai_records_decision_and_resumes():
    ctl = _ctl()
    ctl.start_pass()
    ctl.ask_question("yes_no", "是否继续？")
    ok, _ = ctl.resolve_ai({
        "needs_human": False, "risk": "normal", "option_id": "yes",
        "answer": "是", "reason": "按原请求继续", "source": "ai",
    })
    assert ok is True
    assert ctl.board["pending_input"] is None
    assert ctl.board["status"] == bd.RUN_RUNNING
    decision = ctl.board["last_question"]["ai_decision"]
    assert decision["option_id"] == "yes"
    assert decision["reason"] == "按原请求继续"
    assert "AI 审批选择" in ctl.resume_note
    assert ctl.start_pass()["step_id"] == "s1"


def test_critical_ai_decision_stays_waiting():
    ctl = _ctl()
    ctl.start_pass()
    ctl.ask_question("yes_no", "是否删除该文件？")
    ok, msg = ctl.resolve_ai({
        "needs_human": True, "risk": "critical", "option_id": "",
        "answer": "", "reason": "涉及删除", "source": "ai",
    })
    assert ok is False
    assert ctl.board["status"] == bd.RUN_WAITING_FOR_USER
    assert ctl.board["pending_input"] is not None


def test_finalize_all_completed():
    ctl = _ctl([
        {"title": "一", "instruction": "一", "source_spans": ["一"], "expects": "answer"},
        {"title": "二", "instruction": "二", "source_spans": ["二"], "expects": "answer"},
    ])
    while True:
        t = ctl.start_pass()
        if t is None:
            break
        ctl.note_pass("答案" + t["step_id"])
        ctl.finish_pass()
    assert ctl.finalize() == bd.RUN_COMPLETED
    assert "全部 2 个任务已完成" in ctl.final_answer()


def test_interrupt_orphan_running_to_stopped_and_persists(tmp_path, monkeypatch):
    """进程内兜底：running 运行被打断为 stopped，当前任务标记 failed 并落盘。"""
    monkeypatch.setattr(bd, "SESSION_FILES_DIR", tmp_path)
    ctl = _ctl(sid="sid_interrupt")
    ctl.start_pass()
    assert ctl.board["status"] == bd.RUN_RUNNING
    assert ctl.board["current_step_id"] == "s1"

    ctl.interrupt_orphan()

    assert ctl.board["status"] == bd.RUN_STOPPED
    assert ctl.board["current_step_id"] is None
    assert ctl.board["tasks"][0]["status"] == bd.STATUS_FAILED
    on_disk = bd.load_board("sid_interrupt", "r1")
    assert on_disk["status"] == bd.RUN_STOPPED
    assert on_disk["tasks"][0]["status"] == bd.STATUS_FAILED

    # 已终态后再调用幂等，不覆盖既有错误信息
    ctl.board["tasks"][0]["error"] = "keep"
    ctl.interrupt_orphan()
    assert ctl.board["tasks"][0]["error"] == "keep"


def test_interrupt_orphan_leaves_waiting_untouched(tmp_path, monkeypatch):
    """合法的等待用户暂停态不能被兜底误收尾。"""
    monkeypatch.setattr(bd, "SESSION_FILES_DIR", tmp_path)
    ctl = _ctl(sid="sid_wait")
    ctl.start_pass()
    ctl.board["status"] = bd.RUN_WAITING_FOR_USER
    ctl.interrupt_orphan()
    assert ctl.board["status"] == bd.RUN_WAITING_FOR_USER
    assert ctl.board["current_step_id"] == "s1"
    assert ctl.board["tasks"][0]["status"] == bd.STATUS_IN_PROGRESS


def test_apply_todos_accepts_bare_ordinal_step_id():
    """模型把 step_id 写成 "1" 时按 s1 识别，避免整表被拒导致任务重做。"""
    ctl = _ctl([
        {"title": "问答", "instruction": "回答", "source_spans": ["问答"],
         "expects": "answer"},
        {"title": "后续", "instruction": "后续", "source_spans": ["后续"],
         "expects": "answer"},
    ])
    ctl.start_pass()
    ok, msg = ctl.apply_todos([
        {"step_id": "1", "status": "completed", "result": "答案"},
        {"step_id": "2", "status": "pending"},
    ])
    assert ok, msg
    assert ctl.board["tasks"][0]["step_id"] == "s1"
    assert ctl.board["tasks"][0]["status"] == bd.STATUS_COMPLETED


def test_apply_todos_unknown_step_id_lists_valid_ids():
    """未知 step_id 的报错要列出可用 id，帮助模型下一次写对。"""
    ctl = _ctl()
    ctl.start_pass()
    ok, msg = ctl.apply_todos([{"step_id": "9", "status": "pending"}])
    assert ok is False
    assert "s1" in msg and "s2" in msg


def test_action_task_generic_target_accepts_real_write_evidence():
    """抽象类别 target（如「资产目录」）不会出现在工具输出里：真实成功的写操作
    不应因此被拒，否则会连续重试失败并阻塞后续任务（run faef79c2 场景）。"""
    ctl = _ctl([{"title": "创建文件夹", "instruction": "在资产目录创建一个文件夹",
                 "source_spans": ["创建文件夹"], "expects": "action",
                 "targets": ["资产目录"]}])
    ctl.start_pass()
    ctl.record_tool_evidence("create_file", "已创建目录：小橘的窝")
    ok, msg = ctl.apply_todos(_todos(ctl, "completed", result="已创建文件夹"))
    assert ok is True, msg
    assert ctl.board["tasks"][0]["status"] == bd.STATUS_COMPLETED


def test_action_task_generic_target_still_requires_evidence():
    """抽象 target 放宽的是逐字覆盖，不是证据存在性：没有真实写工具仍不得完成。"""
    ctl = _ctl([{"title": "创建文件夹", "instruction": "在资产目录创建一个文件夹",
                 "source_spans": ["创建文件夹"], "expects": "action",
                 "targets": ["资产目录"]}])
    ctl.start_pass()
    ok, msg = ctl.apply_todos(_todos(ctl, "completed", result="已创建"))
    assert ok is False
    assert "缺少" in msg


def test_action_task_concrete_target_mismatch_still_rejected():
    """具体路径/带扩展名目标仍强制逐字覆盖：写到别的位置不得蒙混过关。"""
    ctl = _ctl([{"title": "写文件", "instruction": "写 a.md", "source_spans": ["写文件"],
                 "expects": "action", "targets": ["out/a.md"]}])
    ctl.start_pass()
    ctl.record_tool_evidence("create_file", "已创建：out/b.md")
    ok, msg = ctl.apply_todos(_todos(ctl, "completed", result="写好了"))
    assert ok is False
    assert "a.md" in msg


def test_action_task_grade_style_suffix_is_equivalent():
    """调色风格后缀等价：白板只写 _调色、产物带 _调色(柯达) 时不得误判未覆盖。"""
    ctl = _ctl([{"title": "视频调色", "instruction": "对成片调色",
                 "source_spans": ["调色"], "expects": "action",
                 "targets": ["调色视频/猜不透_MTV_1080P_优化_调色.mp4"]}])
    ctl.start_pass()
    ctl.record_tool_evidence(
        "grade_video",
        "已完成视频调色（已保存到资产）：调色视频/猜不透_MTV_1080P_优化_调色(柯达).mp4")
    ok, msg = ctl.apply_todos(_todos(ctl, "completed", result="调色完成"))
    assert ok is True, msg


def test_action_task_grade_target_with_style_accepts_plain_output():
    """反向等价：白板带风格后缀、产物只有 _调色 时同样视为覆盖。"""
    ctl = _ctl([{"title": "视频调色", "instruction": "对片段调色",
                 "source_spans": ["调色"], "expects": "action",
                 "targets": ["调色视频/片段_调色(蔡司).mp4"]}])
    ctl.start_pass()
    ctl.record_tool_evidence("grade_video", "已完成视频调色：调色视频/片段_调色.mp4")
    ok, msg = ctl.apply_todos(_todos(ctl, "completed", result="调色完成"))
    assert ok is True, msg


def test_action_task_grade_equivalence_requires_same_stem():
    """风格后缀等价不放宽词干：b_调色(柯达) 不能覆盖 a_调色。"""
    ctl = _ctl([{"title": "视频调色", "instruction": "对 a 调色",
                 "source_spans": ["调色"], "expects": "action",
                 "targets": ["调色视频/a_调色.mp4"]}])
    ctl.start_pass()
    ctl.record_tool_evidence("grade_video", "已完成视频调色：调色视频/b_调色(柯达).mp4")
    ok, msg = ctl.apply_todos(_todos(ctl, "completed", result="调色完成"))
    assert ok is False
    assert "a_调色.mp4" in msg


def test_action_task_bracket_decoration_is_convention_agnostic():
    """括号装饰等价与具体命名约定无关：方括号、中文括号、自动避让序号同样适用。"""
    ctl = _ctl([{"title": "调色", "instruction": "调色", "source_spans": ["调色"],
                 "expects": "action", "targets": ["调色视频/片段_调色.mp4"]}])
    ctl.start_pass()
    ctl.record_tool_evidence("grade_video", "已完成：调色视频/片段_调色【柯达】.mp4")
    ok, msg = ctl.apply_todos(_todos(ctl, "completed", result="完成"))
    assert ok is True, msg


def test_action_task_auto_rename_suffix_is_covered():
    """同名自动避让产物 a (1).mp4 视为 a.mp4 的合法落点。"""
    ctl = _ctl([{"title": "写视频", "instruction": "写 a.mp4", "source_spans": ["写"],
                 "expects": "action", "targets": ["out/a.mp4"]}])
    ctl.start_pass()
    ctl.record_tool_evidence("create_file", "已创建：out/a (1).mp4")
    ok, msg = ctl.apply_todos(_todos(ctl, "completed", result="完成"))
    assert ok is True, msg


def test_action_task_stem_suffix_is_not_decoration():
    """词干后缀不属于括号装饰：片段_调色(柯达).mp4 不能覆盖 片段.mp4。"""
    ctl = _ctl([{"title": "写视频", "instruction": "写 片段.mp4", "source_spans": ["写"],
                 "expects": "action", "targets": ["out/片段.mp4"]}])
    ctl.start_pass()
    ctl.record_tool_evidence("grade_video", "已完成：out/片段_调色(柯达).mp4")
    ok, msg = ctl.apply_todos(_todos(ctl, "completed", result="完成"))
    assert ok is False


def test_action_task_generic_target_count_gate_preserved():
    """抽象 target 下 expected_writes 计数门禁仍然生效。"""
    ctl = _ctl([{"title": "创建两个文件夹", "instruction": "创建两个文件夹",
                 "source_spans": ["创建两个文件夹"], "expects": "action",
                 "targets": ["资产目录"], "expected_writes": 2}])
    ctl.start_pass()
    ctl.record_tool_evidence("create_file", "已创建目录：小橘的窝")
    ok, msg = ctl.apply_todos(_todos(ctl, "completed", result="ok"))
    assert ok is False
    assert "数量不足" in msg
    ctl.record_tool_evidence("create_file", "已创建目录：小白的窝")
    ok, msg = ctl.apply_todos(_todos(ctl, "completed", result="ok"))
    assert ok is True, msg


def test_strip_asset_root_prefix():
    """剥离资产根概念前缀：还原为资产根内真实相对路径；无前缀原样保留。"""
    assert _strip_asset_root_prefix("资产目录/新文件夹") == "新文件夹"
    assert _strip_asset_root_prefix("会话资产目录/docs/a.md") == "docs/a.md"
    assert _strip_asset_root_prefix("当前资产目录\\小橘的窝") == "小橘的窝"
    assert _strip_asset_root_prefix("根目录/笔记") == "笔记"
    assert _strip_asset_root_prefix("资产目录") == ""   # 恰好是根别名 → 空（按无具体目标）
    assert _strip_asset_root_prefix("out/a.md") == "out/a.md"
    assert _strip_asset_root_prefix("小橘的窝") == "小橘的窝"


def test_action_task_asset_root_prefix_target_accepts_real_write():
    """target 带「资产目录/」概念前缀时（run 906e124f：资产目录/新文件夹）：
    前缀不是真实子目录、工具从不回显，剥离后按抽象目标处理，真实写证据应放行，
    否则模型反复创建仍被拒、任务失败并阻塞后续。"""
    ctl = _ctl([{"title": "创建资产文件夹", "instruction": "在资产目录创建一个新文件夹",
                 "source_spans": ["创建文件夹"], "expects": "action",
                 "targets": ["资产目录/新文件夹"], "expected_writes": 1}])
    ctl.start_pass()
    ctl.record_tool_evidence("create_file", "已创建目录：小橘的窝")
    ok, msg = ctl.apply_todos(_todos(ctl, "completed", result="已创建文件夹"))
    assert ok is True, msg
    assert ctl.board["tasks"][0]["status"] == bd.STATUS_COMPLETED


def test_action_task_asset_root_prefix_concrete_mismatch_still_rejected():
    """剥离前缀后仍是具体路径（带扩展名）时，写错位置仍必须拒，不得蒙混；
    且拒绝消息应附带已采集证据，让模型看到实际写了什么。"""
    ctl = _ctl([{"title": "写文件", "instruction": "写 a.md", "source_spans": ["写文件"],
                 "expects": "action", "targets": ["资产目录/out/a.md"]}])
    ctl.start_pass()
    ctl.record_tool_evidence("create_file", "已创建：out/b.md")
    ok, msg = ctl.apply_todos(_todos(ctl, "completed", result="写好了"))
    assert ok is False
    assert "a.md" in msg
    assert "out/b.md" in msg   # 消息含实际证据，帮助模型自纠


def test_action_task_rejection_signature_stable_for_loop_detection():
    """给拒绝消息追加证据详情后，死循环检测用的错误前缀签名必须保持不变，
    否则相同错误不再累加到 MAX_IDENTICAL_REJECTS，会死循环到步数上限。"""
    from sources.tasks.controller import MAX_IDENTICAL_REJECTS
    ctl = _ctl([{"title": "写文件", "instruction": "写 a.md", "source_spans": ["写文件"],
                 "expects": "action", "targets": ["out/a.md"]}])
    ctl.start_pass()
    ctl.record_tool_evidence("create_file", "已创建：out/b.md")
    last_msg = ""
    for _ in range(MAX_IDENTICAL_REJECTS):
        ok, last_msg = ctl.apply_todos(_todos(ctl, "completed", result="x"))
        assert ok is False
    assert ctl.reject_exhausted is True
    assert "停止重试" in last_msg
