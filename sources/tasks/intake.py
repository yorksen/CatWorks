"""intake.py — TaskIntake：任务接入、原文映射与清单覆盖校验。

接入使用当前会话的同一模型（由调用方注入 chat 函数），不引入第二模型。
校验失败允许同一模型修正一次；仍失败时按保守降级规则处理。
"""

import json
import re

from .board import EXPECTS_ACTION, EXPECTS_ANSWER

MODE_DIRECT = "direct"
MODE_TASK_RUN = "task_run"

MAX_TASKS = 20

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


def validate_intake(data, query: str):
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
    if len(raw_tasks) > MAX_TASKS:
        return None, f"任务数量超过上限 {MAX_TASKS}"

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
        if not isinstance(spans, list) or not spans:
            return None, f"第 {i + 1} 个任务缺少 source_spans"
        spans = [str(s) for s in spans if str(s).strip()]
        if not spans:
            return None, f"第 {i + 1} 个任务 source_spans 为空"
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
    return {"mode": MODE_TASK_RUN, "tasks": tasks, "direct_reason": ""}, ""


def _fallback_tasks(query: str):
    """普通单请求兜底：创建单项 task_run，要求逐项完成原始请求。"""
    q = (query or "").strip()
    instruction = (
        "逐项完成用户在原始请求中提出的全部要求，不得只完成其中一部分；"
        "完成后在 result 中逐项说明做了什么。原始请求：" + q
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


def intake_prompt(query: str, repair_error: str = "", previous: str = "") -> str:
    base = """你是任务接入器。请判断用户这次请求应如何执行，并只输出一个 JSON 对象（不要代码块、不要解释）。

可选模式：
- "direct"：单一即时问答/闲聊/解释，不需要跟踪多个步骤，直接交给问答链。
- "task_run"：一个或多个需要逐项跟踪执行的任务（多任务、清单、需要多个动作）。

task_run 的 tasks 必须是按用户原意顺序排列的有序列表，每项字段：
- title：简短标题（不超过 20 字）
- instruction：该任务完整执行指令
- source_spans：该任务对应的用户原文片段，必须是用户原文的精确子串（非空）
- expects："answer"（回答型）或 "action"（必须产生真实工具副作用的动作型）
- targets：动作任务需要触及的目标文件/产物路径/对象名称，可选数组
- expected_writes：动作任务至少需要的成功写工具次数，可选正整数
- depends_on：依赖的前置任务下标（从 0 开始，只能引用更早任务），无依赖用 []

规则：
1. 用户一次交代多个可辨识任务时必须返回 task_run，不得用 direct 绕过。
2. source_spans 必须非空且是原文精确子串，不得编造用户没有交代的任务。
3. 明确编号/项目符号清单的每个清单项都必须被至少一个任务覆盖，任务顺序与清单顺序一致。
4. 不得输出任务状态、completed 或任何已完成声明。
5. 只输出 JSON：{"mode":"direct"|"task_run","direct_reason":"","tasks":[...]}

用户原文：
"""
    text = base + (query or "")
    if repair_error:
        text += (
            "\n\n上一次输出未通过校验，错误：" + repair_error
            + "\n上一次输出：\n" + (previous or "")[:4000]
            + "\n请修正后重新只输出一个 JSON 对象。"
        )
    return text


async def classify(query: str, chat):
    """调用模型做结构化接入。

    chat: async callable(prompt) -> str。
    返回 {"mode": "direct"|"task_run"|"error", "tasks": [...], "error": "",
          "fallback": bool, "usage": dict|None}。
    """
    usage = None
    previous = ""
    error = ""
    data = None
    for attempt in range(2):
        prompt = intake_prompt(query, error if attempt else "", previous)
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
        norm, error = validate_intake(data, query)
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
