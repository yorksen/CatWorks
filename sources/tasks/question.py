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
"""question.py — 任务执行反问的归类、精简、选项生成与答复校验。

模型通过 ask_user 工具提交结构化问题；若未调用工具而以反问文本结束一个 pass，
由 detect_question 做保守识别并转成同构问题。问题最终以 pending_input 落盘，
由前端渲染为聊天卡片。
"""

import re
import time

QUESTION_TYPES = ("yes_no", "choice", "open")

MAX_QUESTION_CHARS = 200
MAX_TITLE_CHARS = 40
MAX_OPTION_CHARS = 20
MAX_OPTIONS = 6
MAX_ANSWER_CHARS = 1000

YES_NO_OPTIONS = [{"id": "yes", "label": "是"}, {"id": "no", "label": "否"}]

# 反问兜底识别：命中这些词才认为是「在向用户提问」而非普通回答
_YES_NO_MARKERS = (
    "是否继续", "是否执行", "是否要", "是否需要", "要不要", "要不要继续",
    "是否生成", "是否删除", "是否覆盖", "是否提交", "是否发送",
)
_QUESTION_MARKERS = (
    "请确认", "请选择", "请问您", "需要你确认", "需要用户确认", "你希望",
    "你想要", "需要我", "确认一下", "可以吗", "好吗", "行吗",
)
# 可解析的选择式反问：A 还是 B / 选 A 或 B / 方案一、方案二
_CHOICE_RE = re.compile(
    r"(?:方案|选项|选|选择)?\s*([A-Za-z0-9一二三四五六七八九十])\s*"
    r"(?:还是|或|、|/)\s*(?:方案|选项)?\s*"
    r"([A-Za-z0-9一二三四五六七八九十])"
)


def now_ms() -> int:
    return int(time.time() * 1000)


def _shorten(text: str, limit: int) -> str:
    s = " ".join(str(text or "").split())
    return s[:limit] + ("…" if len(s) > limit else "")


def summarize_title(question: str) -> str:
    """生成不超过 40 字的问题标题，去掉编号/项目符号等非语义前缀。"""
    s = " ".join(str(question or "").split())
    s = re.sub(r"^(?:[-*•·]|\d{1,2}\s*[.、)）])\s*", "", s)
    return _shorten(s, MAX_TITLE_CHARS)


def _clean_options(options) -> list:
    """去重、去空、截断选项文本；保持模型给出的顺序。"""
    if not isinstance(options, list):
        return []
    out, seen = [], set()
    for raw in options:
        label = " ".join(str(raw or "").split())[:MAX_OPTION_CHARS]
        if not label or label in seen:
            continue
        seen.add(label)
        out.append(label)
    return out


def normalize_question(question_type: str, question: str, options=None,
                       allow_free_text: bool = True):
    """校验并规整一个待确认问题。

    返回 (pending_input, error)；不合法时 pending_input 为 None。
    """
    qt = str(question_type or "").strip()
    if qt not in QUESTION_TYPES:
        return None, "question_type 必须是 yes_no / choice / open"
    text = str(question or "").strip()
    if not text:
        return None, "问题内容不能为空"
    summary = text[:MAX_QUESTION_CHARS] + ("…" if len(text) > MAX_QUESTION_CHARS else "")
    entry = {
        "step_id": "",
        "question_type": qt,
        "question": text,
        "title": summarize_title(text),
        "summary": summary,
        "options": [],
        "allow_free_text": True,
        "risk": "normal",
        "risk_reason": "",
        "source": "tool",
        "asked_at": now_ms(),
        "approval_mode": "manual",
        "ai_decision": None,
    }
    if qt == "yes_no":
        entry["options"] = [dict(o) for o in YES_NO_OPTIONS]
        return entry, ""
    if qt == "choice":
        labels = _clean_options(options)
        if len(labels) < 2 or len(labels) > MAX_OPTIONS:
            return None, f"choice 类型需要 {2}-{MAX_OPTIONS} 个非空且互不重复的选项"
        entry["options"] = [
            {"id": chr(ord("a") + i), "label": label} for i, label in enumerate(labels)
        ]
        entry["allow_free_text"] = bool(allow_free_text)
        return entry, ""
    # open：忽略选项，强制允许自由文本
    entry["allow_free_text"] = True
    return entry, ""


def detect_question(text: str):
    """保守识别以反问文本结束的 pass；命中返回问题描述，否则返回 None。"""
    s = " ".join(str(text or "").split())
    if not s or len(s) > 300:
        return None
    if any(m in s for m in _YES_NO_MARKERS):
        return {"question_type": "yes_no", "question": s, "options": []}
    m = _CHOICE_RE.search(s)
    if m:
        labels = [m.group(1), m.group(2)]
        return {"question_type": "choice", "question": s, "options": labels}
    if "方案一" in s and "方案二" in s:
        return {"question_type": "choice", "question": s,
                "options": ["方案一", "方案二"]}
    # 仅以问号结尾不够，仍需带有人称/请求/确认语义，避免把正常回答误判为反问
    ends_question = s.endswith(("？", "?")) and any(
        k in s for k in ("你", "您", "是否", "请", "要不要", "继续", "确认", "选择"))
    if any(m in s for m in _QUESTION_MARKERS) or ends_question:
        return {"question_type": "open", "question": s, "options": []}
    return None


def validate_answer(question: dict, option_id: str = "", text: str = ""):
    """校验用户答复是否属于当前问题。

    返回 (answer, error)；answer 含 option_id / text / answer 三个字段。
    """
    if not isinstance(question, dict):
        return None, "当前没有待确认问题"
    qt = question.get("question_type")
    oid = str(option_id or "").strip()
    body = str(text or "").strip()
    options = question.get("options") or []
    if qt == "open":
        if not body:
            return None, "该问题需要输入文字答复"
        return {"option_id": "", "text": body[:MAX_ANSWER_CHARS],
                "answer": body[:MAX_QUESTION_CHARS]}, ""
    if oid:
        labels = {o.get("id"): o.get("label") for o in options}
        if oid not in labels:
            return None, "选项不属于当前待确认问题"
        return {"option_id": oid, "text": body[:MAX_ANSWER_CHARS],
                "answer": str(labels.get(oid) or oid)}, ""
    if body:
        if not question.get("allow_free_text", True):
            return None, "该问题只允许选择一个选项"
        return {"option_id": "", "text": body[:MAX_ANSWER_CHARS],
                "answer": body[:MAX_QUESTION_CHARS]}, ""
    return None, "请选择一个选项或输入答复"


def answer_brief(question: dict, answer: dict) -> str:
    """把答复格式化为注入下一 pass 的单行文本。"""
    if not isinstance(answer, dict):
        return ""
    label = str(answer.get("answer") or "").strip()
    text = str(answer.get("text") or "").strip()
    if label and text and label != text:
        return f"{label}（补充：{text}）"
    return label or text


def question_event(question: dict) -> dict:
    """问题事件下发前去掉内部字段，保证前端只拿到卡片所需数据。"""
    if not isinstance(question, dict):
        return {}
    return {
        "step_id": question.get("step_id", ""),
        "question_type": question.get("question_type", "open"),
        "title": question.get("title", ""),
        "summary": question.get("summary", ""),
        "question": question.get("question", ""),
        "options": [dict(o) for o in question.get("options") or []],
        "allow_free_text": bool(question.get("allow_free_text", True)),
        "risk": question.get("risk", "normal"),
        "risk_reason": question.get("risk_reason", ""),
        "source": question.get("source", "tool"),
        "approval_mode": question.get("approval_mode", "manual"),
    }
