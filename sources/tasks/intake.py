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
"""intake.py — TaskIntake：任务接入、原文映射与清单覆盖校验。

接入使用当前会话的同一模型（由调用方注入 chat 函数），不引入第二模型。
校验失败允许同一模型修正一次；仍失败时按保守降级规则处理。
"""

import difflib
import json
import re

from .board import EXPECTS_ACTION, EXPECTS_ANSWER

MODE_DIRECT = "direct"
MODE_TASK_RUN = "task_run"

# 接入只看最近少量对话，避免历史过长挤占上下文；仅用于理解“它们/继续”等指代。
MAX_HISTORY_MESSAGES = 6
MAX_HISTORY_CHARS = 500
# 模型漏填 source_spans 时，从 title/instruction 与原文的最长公共片段兜底回填，
# 片段过短（如仅共享「文件」）不足以证明任务有原文依据，仍判失败。
MIN_INFERRED_SPAN = 3
# 用户提到的工具名往往只是执行方式（如「用 write_todos 生成这 5 个方案」），
# 不能当成动作任务要触及的目标，否则会因永远无法提供该「目标」的写证据而死循环。
# 工具名统一是 snake_case：显式清单兜底，形状匹配覆盖后续新增工具。
_TOOL_NAME_TARGETS = {
    "write_todos", "write_todo", "ask_user", "create_file", "write_file_content",
    "patch_file", "replace_text", "insert_after", "replace_lines", "read_file",
    "search_images", "generate_image", "generate_video", "web_search",
}
_TOOL_NAME_SHAPE_RE = re.compile(r"^[a-z][a-z0-9]*(?:_[a-z0-9]+)+$")
# 短句指代（如「依次删除它们」）本身不含任务细节，允许用整句作为原文锚点。
_FOLLOWUP_MARKERS = ("它们", "他们", "这些", "那些", "上述", "以上", "刚才", "前面",
                     "继续", "依次", "逐个", "全部")
# 保护性/约束性要求（「不要删除原片」「保留原件做对比」「先备份」）是对后续所有动作的限制，
# 不是独立的收尾步骤：排到末尾时，前面的覆盖性写入会先把原件毁掉，导致最后一步无片可留。
_PROTECTIVE_RE = re.compile(
    r"(不要|不得|别|勿|切勿|避免|禁止)\s*(删除|删掉|删了|覆盖|改动|破坏|清空|动原)"
    r"|保留(原|已有)|留住原|先(备份|复制|拷贝)|备份"
)

# 显式清单行：数字编号、项目符号、中文序号、圈码
_LIST_LINE_RE = re.compile(
    r"^\s*(?:"
    r"\d{1,2}\s*[.、)）]"          # 1. / 1、 / 1) / 1）
    r"|[（(]\s*\d{1,2}\s*[)）]"     # （1）
    r"|[-*•·]\s+"                  # - * •
    r"|[①②③④⑤⑥⑦⑧⑨⑩]"           # 圈码
    r"|第\s*[一二三四五六七八九十\d]+\s*[步项点]"  # 第一步
    r")\s*"
)


def _strip_code_fence(text: str) -> str:
    s = (text or "").strip()
    if s.startswith("```"):
        s = re.sub(r"^```[a-zA-Z]*\s*", "", s)
        s = re.sub(r"\s*```$", "", s)
    return s.strip()


def _extract_json_object(text: str):
    s = _strip_code_fence(text)
    try:
        return json.loads(s)
    except Exception:
        pass
    start = s.find("{")
    end = s.rfind("}")
    if start != -1 and end > start:
        try:
            return json.loads(s[start:end + 1])
        except Exception:
            return None
    return None


def _is_tool_name_target(value: str) -> bool:
    """target 是否只是工具名（如 write_todos、`write_todo()`、write_todos 工具）。

    真实目标通常是路径/产物名（含 . 或 / 或中文）；纯 snake_case 标识符按工具名处理，
    这样后续新增工具也不需要同步维护清单。
    """
    s = str(value or "").strip().lower()
    for ch in " \t\r\n`'\"()（）":
        s = s.replace(ch, "")
    if s.endswith("工具"):
        s = s[:-2]
    return s in _TOOL_NAME_TARGETS or bool(_TOOL_NAME_SHAPE_RE.match(s))


def explicit_list_items(query: str):
    """提取显式编号/项目符号清单项正文；无清单返回空列表。"""
    items = []
    for line in (query or "").splitlines():
        m = _LIST_LINE_RE.match(line)
        if not m:
            continue
        body = line[m.end():].strip()
        if body:
            items.append(body)
    return items


def _spans_cover(item: str, tasks: list) -> bool:
    """清单项是否被至少一个任务的 source_spans 覆盖。"""
    snippet = item.strip()
    if not snippet:
        return True
    probes = [snippet[:20], snippet[:12]] if len(snippet) > 12 else [snippet]
    for t in tasks:
        for span in t.get("source_spans") or []:
            span = str(span)
            for p in probes:
                if p and (p in span or span in snippet):
                    return True
    return False


def _infer_span(title: str, instruction: str, query: str) -> str:
    """为漏填 source_spans 的任务从原文推断一个精确片段。

    优先取 title/instruction 在原文中的原样子串；否则依次取 title、instruction 与原文的
    最长公共片段。只接受长度达到 MIN_INFERRED_SPAN 的片段，避免用「文件」这类过短通用词
    把无关任务误判为有原文依据。
    """
    q = (query or "").strip()
    if not q:
        return ""
    for cand in (title, instruction):
        cand = (cand or "").strip()
        if cand and cand in q:
            return cand
    for cand in (title, instruction):
        cand = (cand or "").strip()
        if not cand:
            continue
        match = difflib.SequenceMatcher(None, q, cand).find_longest_match(
            0, len(q), 0, len(cand))
        block = q[match.a:match.a + match.size]
        if match.size >= MIN_INFERRED_SPAN and block.strip():
            return block
    return ""


def _history_block(history) -> str:
    """把最近几轮对话渲染为接入提示中的指代上下文；无可用历史时返回空串。"""
    if not isinstance(history, list) or not history:
        return ""
    lines = []
    for item in history[-MAX_HISTORY_MESSAGES:]:
        if not isinstance(item, dict):
            continue
        role = item.get("role")
        content = str(item.get("content") or "").strip()
        if role not in ("user", "assistant") or not content:
            continue
        label = "用户" if role == "user" else "助手"
        lines.append(f"{label}：{content.replace(chr(10), ' ')[:MAX_HISTORY_CHARS]}")
    if not lines:
        return ""
    return ("\n最近对话（仅用于理解指代，不得作为任务来源）：\n"
            + "\n".join(lines) + "\n")


def _is_followup_query(query: str, history) -> bool:
    """判断当前是否为依赖上文的短句指代（可安全地用整句作为原文锚点）。"""
    q = (query or "").strip()
    if not history or not q or len(q) > 40 or explicit_list_items(q):
        return False
    return any(marker in q for marker in _FOLLOWUP_MARKERS)


def _is_protective_task(task) -> bool:
    """任务是否为保护性要求（保留原件/不要覆盖/先备份）。"""
    parts = [task.get("title") or "", task.get("instruction") or ""]
    parts.extend(task.get("source_spans") or [])
    return bool(_PROTECTIVE_RE.search(" ".join(parts)))


def _reorder_protective(tasks):
    """把保护性要求前移到首位，保证它在任何覆盖性写入之前生效。

    返回 (tasks, moved)。顺序变化后旧的任务下标引用全部失效，依赖统一清空，
    避免 depends_on 指向被挪走或错位的任务。
    """
    pos = next((i for i, t in enumerate(tasks) if _is_protective_task(t)), None)
    if pos in (None, 0):
        return tasks, False
    head = tasks[pos]
    out = [head] + [t for i, t in enumerate(tasks) if i != pos]
    for t in out:
        t["depends_on"] = []
    for i, t in enumerate(out):
        t["step_id"] = f"s{i + 1}"
    return out, True


def validate_intake(data, query: str, history=None):
    """校验并规整接入结果。

    返回 (normalized, error)；合法时 error 为空串。
    """
    if not isinstance(data, dict):
        return None, "接入结果不是 JSON 对象"
    mode = data.get("mode")
    if mode == MODE_DIRECT:
        return {"mode": MODE_DIRECT, "tasks": [],
                "direct_reason": str(data.get("direct_reason") or "")}, ""
    if mode != MODE_TASK_RUN:
        return None, "mode 必须是 direct 或 task_run"
    raw_tasks = data.get("tasks")
    if not isinstance(raw_tasks, list) or not raw_tasks:
        return None, "task_run 必须提供非空 tasks"
    tasks = []
    for i, raw in enumerate(raw_tasks):
        if not isinstance(raw, dict):
            return None, f"第 {i + 1} 个任务不是对象"
        title = str(raw.get("title") or "").strip()
        instruction = str(raw.get("instruction") or "").strip()
        if not title:
            return None, f"第 {i + 1} 个任务缺少 title"
        if not instruction:
            return None, f"第 {i + 1} 个任务缺少 instruction"
        spans = raw.get("source_spans")
        if isinstance(spans, str):
            spans = [spans]
        if not isinstance(spans, list):
            spans = []
        spans = [str(s) for s in spans if str(s).strip()]
        if not spans:
            # 模型偶发漏填：从 title/instruction 与原文的交集确定性回填，不编造原文之外的片段。
            inferred = _infer_span(title, instruction, query)
            if not inferred and _is_followup_query(query, history):
                # 短句指代（如「依次删除它们」）不含文件/对象细节，用整句作为锚点。
                inferred = (query or "").strip()
            if not inferred:
                return None, f"第 {i + 1} 个任务缺少 source_spans"
            spans = [inferred]
        for span in spans:
            if span not in (query or ""):
                return None, f"第 {i + 1} 个任务的 source_spans 不是原文精确子串"
        expects = raw.get("expects")
        if expects not in (EXPECTS_ANSWER, EXPECTS_ACTION):
            return None, f"第 {i + 1} 个任务 expects 非法"
        targets = raw.get("targets")
        if targets is None:
            targets = []
        if not isinstance(targets, list):
            return None, f"第 {i + 1} 个任务 targets 非法"
        targets = [str(t) for t in targets if str(t).strip()]
        expected = raw.get("expected_writes")
        if expected is not None:
            if (not isinstance(expected, int) or isinstance(expected, bool)
                    or expected <= 0):
                return None, f"第 {i + 1} 个任务 expected_writes 必须是正整数"
        # 工具名不是动作目标：过滤后若没有真实目标，说明用户只是指定执行方式，
        # 按回答型任务处理，避免证据门禁永远无法满足
        real_targets = [t for t in targets if not _is_tool_name_target(t)]
        if len(real_targets) != len(targets):
            targets = real_targets
            if not targets:
                expects = EXPECTS_ANSWER
                expected = None
        depends = raw.get("depends_on")
        if depends is None:
            depends = []
        if not isinstance(depends, list):
            return None, f"第 {i + 1} 个任务 depends_on 非法"
        norm_dep = []
        for d in depends:
            if not isinstance(d, int) or isinstance(d, bool) or d < 0 or d >= i:
                return None, f"第 {i + 1} 个任务 depends_on 只能引用更早任务"
            norm_dep.append(d)
        tasks.append({
            "step_id": f"s{i + 1}",
            "title": title,
            "instruction": instruction,
            "source_spans": spans,
            "expects": expects,
            "targets": targets,
            "expected_writes": expected,
            "depends_on": sorted(set(norm_dep)),
        })

    items = explicit_list_items(query)
    if items:
        for item in items:
            if not _spans_cover(item, tasks):
                return None, f"清单项未被任务覆盖：{item[:30]}"
        # 任务顺序需与清单项顺序一致：按任务首个 span 在原文中的位置检查单调
        positions = []
        for t in tasks:
            first = t["source_spans"][0]
            positions.append((query or "").find(first))
        if any(b < a for a, b in zip(positions, positions[1:])):
            return None, "任务顺序与清单项顺序不一致"
    # 保护性要求必须排在最前：否则前面的超分/覆盖动作会先把原件替换掉，最后一步已无片可留。
    tasks, _moved = _reorder_protective(tasks)
    return {"mode": MODE_TASK_RUN, "tasks": tasks, "direct_reason": ""}, ""


def _fallback_tasks(query: str):
    """普通单请求兜底：创建单项 task_run，要求逐项完成原始请求。"""
    q = (query or "").strip()
    instruction = (
        "逐项完成用户在原始请求中提出的全部要求，不得只完成其中一部分；"
        "完成后把完整答案正文（不是摘要）写入 result。原始请求：" + q
    )
    return [{
        "step_id": "s1",
        "title": "处理用户请求",
        "instruction": instruction,
        "source_spans": [q] if q else [query or "用户请求"],
        "expects": EXPECTS_ANSWER,
        "targets": [],
        "expected_writes": 1,
        "depends_on": [],
    }]


def intake_prompt(query: str, repair_error: str = "", previous: str = "",
                  history=None) -> str:
    base = """你是任务接入器。请判断用户这次请求应如何执行，并只输出一个 JSON 对象（不要代码块、不要解释）。

可选模式：
- "direct"：单一即时问答/闲聊/解释，不需要跟踪多个步骤，直接交给问答链。
- "task_run"：一个或多个需要逐项跟踪执行的任务（多任务、清单、需要多个动作）。

task_run 的 tasks 必须是按用户原意顺序排列的有序列表，每项字段：
- title：简短标题（不超过 20 字）
- instruction：该任务完整执行指令
- source_spans：该任务对应的用户原文片段，必须是本次用户原文的精确子串（非空）
- expects："answer"（回答型）或 "action"（必须产生真实工具副作用的动作型）
- targets：动作任务需要触及的目标文件/产物路径/对象名称，可选数组
- expected_writes：动作任务至少需要的成功写工具次数，可选正整数
- depends_on：依赖的前置任务下标（从 0 开始，只能引用更早任务），无依赖用 []

规则：
1. 用户一次交代多个可辨识任务时必须返回 task_run，不得用 direct 绕过；最后一条用户消息
   使用「它们/这些/继续/依次/逐个」等指代上文时，结合最近对话还原指代对象并拆成具体任务。
2. source_spans 必须非空且是本次用户原文（最后一条用户消息）的精确子串，不得编造用户
   没有交代的任务；每个 task 都必须显式携带该字段，即使原文只有一句话也要从这句话中截取，
   不要省略或留空。最后一条消息是短句指代时，多个任务可重复使用该条消息原文作为
   source_spans，不要引用助手回复或更早消息的原文。
3. 明确编号/项目符号清单的每个清单项都必须被至少一个任务覆盖，任务顺序与清单顺序一致。
4. 不得输出任务状态、completed 或任何已完成声明。
5. 只输出 JSON：{"mode":"direct"|"task_run","direct_reason":"","tasks":[...]}
6. 用户提到某个工具名（如 write_todos、write_todo、create_file）只是说明执行方式，
   不能写进 targets，也不能因此判为 action；生成文案、方案、总结、诗句等纯文本产出
   属于 answer 型。targets 只填具体文件路径或产物名称。
7. 保护性/约束性要求（如「不要删除原片」「不要覆盖」「保留原件」「先备份」
   「我要拿原片做对比」）是对后续动作的限制，不是可以放到最后的独立收尾任务：
   必须作为第 1 个任务排在最前面，且必须排在所有会写入、覆盖、移动这些文件的任务之前；
   需要覆盖或删除原文件的动作，前面必须先有保留原文件的任务。
"""
    text = base + _history_block(history) + "\n本次用户原文（最后一条用户消息）：\n" + (query or "")
    if repair_error:
        text += (
            "\n\n上一次输出未通过校验，错误：" + repair_error
            + "\n上一次输出：\n" + (previous or "")[:4000]
            + "\n请修正后重新只输出一个 JSON 对象。"
        )
    return text


async def classify(query: str, chat, history=None):
    """调用模型做结构化接入。

    chat: async callable(prompt) -> str。
    history: 最近对话（role/content），仅用于理解指代，不作为任务来源。
    返回 {"mode": "direct"|"task_run"|"error", "tasks": [...], "error": "",
          "fallback": bool, "usage": dict|None}。
    """
    usage = None
    previous = ""
    error = ""
    data = None
    for attempt in range(2):
        prompt = intake_prompt(query, error if attempt else "", previous, history)
        try:
            res = await chat(prompt)
        except Exception as e:
            error = f"{type(e).__name__}: {e}"
            data = None
            break
        if isinstance(res, dict):
            text = res.get("text", "")
            usage = res.get("usage") or usage
        else:
            text = res or ""
        previous = text
        data = _extract_json_object(text)
        norm, error = validate_intake(data, query, history)
        if not error:
            norm["fallback"] = False
            norm["usage"] = usage
            return norm
    # 保守降级
    high_risk = bool(explicit_list_items(query))
    if isinstance(data, dict):
        raw_tasks = data.get("tasks")
        if isinstance(raw_tasks, list) and len(raw_tasks) >= 2:
            high_risk = True
    if high_risk:
        return {"mode": "error", "tasks": [], "fallback": False, "usage": usage,
                "error": f"任务接入失败：{error}。为避免漏执行，本轮未执行任何任务，请拆分后重试。"}
    return {
        "mode": MODE_TASK_RUN,
        "tasks": _fallback_tasks(query),
        "fallback": True,
        "usage": usage,
        "error": "",
    }
