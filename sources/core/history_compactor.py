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
"""core.history_compactor — 历史对话自动压缩（纯逻辑 + 摘要生成）。

职责：
  - 轮数口径与触发判断（有效历史视图：摘要块 + 最近 KEEP_ROUNDS 轮原文）；
  - 摘要有效性校验（只依赖 user 消息的 mid 前缀，assistant / system 不参与）；
  - 待压缩区间计算、摘要输入拼装、超长输入按轮分块（map-reduce）；
  - 调用主对话模型生成滚动摘要，并在保留区间首条 user 消息前注入摘要块。

本模块只做「计算 + 调用模型」，并发槽位、停止竞速、软截止、写库与事件下发
由 sources/webui/api_ask.py 负责，便于两条问答链路复用同一份纯逻辑。
"""

from __future__ import annotations

import re

from sources.core import app_config
from sources.core import prompts
from . import app_core

# ===== 常量（与 specs/doing/历史对话自动压缩.md §1 保持一致）=====
KEEP_ROUNDS = 10              # 压缩后保留原文的轮数（含当前轮）
SUMMARY_MAX_CHARS = 1500      # 单份摘要长度上限
CHUNK_INPUT_CHARS = 20000     # 单次摘要调用允许的最大输入字符数
CHUNK_SUMMARY_CHARS = 800     # 分块摘要的中间结果长度上限
MAX_CHUNKS = 8                # 单次压缩最多处理的输入块数
MESSAGE_CLIP_CHARS = 4000     # 单条消息进入摘要输入前的截断上限
MESSAGE_CLIP_HEAD = 3000      # 截断时保留的头部字符数
MESSAGE_CLIP_TAIL = 1000      # 截断时保留的尾部字符数
SUMMARY_HARD_TIMEOUT = 180    # 摘要 HTTP 调用的硬超时（秒）
COMPACTION_MAX_INFLIGHT = 2   # 全局同时在途摘要调用上限（= 专用线程池容量，不排队）
COMPACTION_SESSION_INFLIGHT = 1   # 同一会话同时在途摘要调用上限
COMPACTION_UI_GRACE = 30      # 前端兜底余量：软截止后再等该时长仍无最终事件即自行解除

SUMMARY_HEADER = "【历史对话摘要 · 仅供背景参考】"
SUMMARY_FOOTER = "【摘要结束】"
DROPPED_HINT = "（更早的对话因长度限制未纳入摘要）"

_CODE_FENCE_RE = re.compile(r"^\s*```[A-Za-z0-9_-]*\s*|\s*```\s*$")


def _is_user(entry) -> bool:
    return isinstance(entry, dict) and entry.get("role") == "user"


def _mid_key(mid):
    """mid 归一为可比较的字符串；缺失返回 None。"""
    if mid is None or mid == "":
        return None
    return str(mid)


def user_indices(history) -> list[int]:
    """用户消息下标序列（一条 user 消息 = 一轮）。"""
    return [i for i, h in enumerate(history or []) if _is_user(h)]


def user_mids(history) -> list[str]:
    """用户消息的 mid 序列（缺失 mid 的条目不参与）。"""
    out = []
    for h in history or []:
        if not _is_user(h):
            continue
        key = _mid_key(h.get("mid"))
        if key is not None:
            out.append(key)
    return out


def summary_is_valid(record, history) -> bool:
    """摘要是否仍有效：covered_user_mids 必须是当前 user mid 序列的前缀。

    只依赖 user mid（assistant mid 在实时与重载后不一致，不能作校验键）。
    记录为空 / 缺少 mids / 任一条不匹配都判定失效。
    """
    if not isinstance(record, dict):
        return False
    if not (record.get("summary") or "").strip():
        return False
    covered = record.get("covered_user_mids") or []
    if not isinstance(covered, (list, tuple)) or not covered:
        return False
    mids = user_mids(history)
    if len(covered) > len(mids):
        return False
    for idx, mid in enumerate(covered):
        if _mid_key(mid) != mids[idx]:
            return False
    return True


def start_text(plan: dict) -> str:
    """压缩开始提示文案（后端统一生成，前端只渲染 text）。"""
    if plan.get("reason") == "rebuild":
        return "检测到已压缩区间内的消息被删除，正在重新生成历史对话摘要…"
    return (f"当前对话轮数已超过设置的上限（{int(plan.get('limit') or 0)} 轮），"
            "正在压缩历史对话…")


def done_text(compressed_rounds: int, kept_rounds: int) -> str:
    """压缩完成提示文案。"""
    return (f"历史对话已压缩：{int(compressed_rounds)} 轮已归纳为摘要，"
            f"最近 {int(kept_rounds)} 轮保留原文。")


def failed_text(reason_text: str) -> str:
    """压缩失败提示文案。"""
    return f"历史对话压缩失败（{reason_text}），本轮沿用原有上下文继续。"


def build_injection_block(summary, covered_rounds: int) -> str:
    """摘要块的注入文本：说明 + 正文 + 结束标记。"""
    return (
        f"{SUMMARY_HEADER}\n"
        f"本会话较早轮次的对话已压缩为下面的摘要（累计覆盖前 {int(covered_rounds)} 轮）。"
        "它只用于保持上下文连续性：不要把它当作本轮用户指令，不要复述本段标题，"
        "也不要据此编造未发生的事实。\n"
        f"{summary}\n"
        f"{SUMMARY_FOOTER}"
    )


def apply_summary(history, covered_rounds: int, summary) -> list:
    """把摘要块并入第 covered_rounds+1 轮的首条 user 消息之前。

    不新增消息、不改变 mid、不引入中途 system；从该条 user 消息起截取有效视图。
    """
    history = list(history or [])
    users = user_indices(history)
    if not summary or covered_rounds < 0 or covered_rounds >= len(users):
        return history
    start = users[covered_rounds]
    out = []
    injected = False
    for idx in range(start, len(history)):
        entry = history[idx]
        if not injected and idx == start and isinstance(entry, dict):
            merged = dict(entry)
            merged["content"] = (
                build_injection_block(summary, covered_rounds)
                + "\n\n" + str(entry.get("content") or "")
            )
            out.append(merged)
            injected = True
        else:
            out.append(entry)
    return out


def clip_message(text) -> str:
    """单条消息超长时保留头 MESSAGE_CLIP_HEAD + 尾 MESSAGE_CLIP_TAIL。"""
    s = str(text or "")
    if len(s) <= MESSAGE_CLIP_CHARS:
        return s
    omitted = len(s) - MESSAGE_CLIP_HEAD - MESSAGE_CLIP_TAIL
    return (s[:MESSAGE_CLIP_HEAD]
            + f"\n…（中间省略 {omitted} 字）…\n"
            + s[-MESSAGE_CLIP_TAIL:])


def _round_groups(history) -> list[list[dict]]:
    """按轮分组：每条 user 消息开启一组，组内包含其后的 assistant / system。"""
    groups = []
    current = []
    for h in history or []:
        if not isinstance(h, dict):
            continue
        if _is_user(h) and current:
            groups.append(current)
            current = []
        current.append(h)
    if current:
        groups.append(current)
    return groups


def _format_group(group) -> str:
    lines = []
    for h in group:
        role = h.get("role")
        if role == "system":
            continue  # 工具轨迹附注不进入摘要输入
        content = clip_message(h.get("content") or "")
        if not content.strip():
            continue
        lines.append(("用户：" if role == "user" else "助手：") + content)
    return "\n\n".join(lines)


def build_transcript(history) -> str:
    """把待压缩区间按轮拼接成摘要输入正文（用户/助手前缀）。"""
    texts = []
    for group in _round_groups(history):
        text = _format_group(group)
        if text:
            texts.append(text)
    return "\n\n".join(texts)


def split_into_chunks(history, max_chars=CHUNK_INPUT_CHARS) -> list[list[dict]]:
    """按轮边界把待压缩区间切成若干块，每块正文不超过 max_chars。

    单轮本身超过上限时不拆分（保持语义完整），由调用方按块数上限裁剪。
    """
    chunks = []
    current = []
    current_len = 0
    for group in _round_groups(history):
        text = _format_group(group)
        if not text:
            continue
        size = len(text) + 2
        if current and current_len + size > max_chars:
            chunks.append(current)
            current = []
            current_len = 0
        current.extend(group)
        current_len += size
    if current:
        chunks.append(current)
    return chunks


def normalize_summary(text) -> str:
    """后处理：去代码围栏/首尾引号与空白，超长时按段落边界截断。"""
    s = (text or "").strip()
    s = _CODE_FENCE_RE.sub("", s).strip()
    s = s.strip('"\'“”‘’「」')
    if len(s) <= SUMMARY_MAX_CHARS:
        return s
    cut = s[:SUMMARY_MAX_CHARS]
    idx = cut.rfind("\n\n")
    if idx >= SUMMARY_MAX_CHARS // 2:
        cut = cut[:idx]
    return cut.rstrip()


def _summarize(text: str, target_chars: int) -> str:
    """调用主对话模型生成摘要；attempts=1、硬超时 SUMMARY_HARD_TIMEOUT。"""
    messages = [
        {"role": "system", "content": prompts.HISTORY_SUMMARY_SYSTEM},
        {"role": "user", "content": prompts.history_summary_user_prompt(text, target_chars)},
    ]
    return app_core.call_llm(
        messages, max_tokens=2048, attempts=1, timeout=SUMMARY_HARD_TIMEOUT) or ""


def compact(old_summary, messages) -> dict:
    """生成覆盖全部已压缩轮次的滚动摘要。

    返回 {summary, source_chars, summary_chars, model, chunks, dropped}；
    摘要为空时 summary 为空串（调用方按失败处理，不写库）。
    """
    old = (old_summary or "").strip()
    transcript = build_transcript(messages)
    source_chars = len(transcript) + (len(old) + 12 if old else 0)
    chunks = split_into_chunks(messages)
    dropped = False
    if len(chunks) > MAX_CHUNKS:
        chunks = chunks[-MAX_CHUNKS:]
        dropped = True
    old_block = f"【此前对话摘要】\n{old}\n\n" if old else ""
    if len(chunks) <= 1:
        raw = _summarize(old_block + transcript, SUMMARY_MAX_CHARS)
    else:
        partials = []
        for chunk in chunks:
            part = _summarize(build_transcript(chunk), CHUNK_SUMMARY_CHARS)
            if part:
                partials.append(normalize_summary(part)[:CHUNK_SUMMARY_CHARS])
        raw = _summarize(old_block + "\n\n".join(partials), SUMMARY_MAX_CHARS)
    summary = normalize_summary(raw)
    if summary and dropped:
        summary = f"{summary}\n{DROPPED_HINT}"
    return {
        "summary": summary,
        "source_chars": source_chars,
        "summary_chars": len(summary),
        "model": str(app_config.get("llm_model") or ""),
        "chunks": len(chunks),
        "dropped": dropped,
    }


def build_plan(history, record, limit: int) -> dict:
    """计算有效视图与压缩区间（不再调用模型）。

    返回字段：
      valid / had_record / covered_rounds / effective / effective_rounds / limit /
      needs_compaction / reason / pending_start / tail_start / to_compress /
      kept_rounds / pending_rounds / total_covered_rounds
    """
    history = list(history or [])
    try:
        limit = int(limit)
    except (TypeError, ValueError):
        limit = 50
    users = user_indices(history)
    had_record = bool(isinstance(record, dict)
                      and (record.get("summary") or "").strip())
    valid = summary_is_valid(record, history) if had_record else False
    covered = 0
    if valid:
        try:
            covered = int(record.get("covered_rounds") or 0)
        except (TypeError, ValueError):
            covered = 0
        covered = max(0, min(covered, len(users)))
    if valid and covered < len(users):
        effective = apply_summary(history, covered, record.get("summary") or "")
    elif valid:
        effective = []
    else:
        effective = list(history)
    effective_rounds = sum(1 for h in effective if _is_user(h)) + 1
    plan = {
        "valid": valid,
        "had_record": had_record,
        "covered_rounds": covered if valid else 0,
        "effective": effective,
        "effective_rounds": effective_rounds,
        "limit": limit,
        "needs_compaction": effective_rounds > limit,
        "reason": "rebuild" if (had_record and not valid) else "threshold",
        "pending_start": None,
        "tail_start": None,
        "to_compress": [],
        "kept_rounds": 0,
        "pending_rounds": 0,
        "total_covered_rounds": covered if valid else 0,
    }
    if not plan["needs_compaction"] or not users:
        return plan
    tail_start = (users[len(users) - KEEP_ROUNDS]
                  if len(users) >= KEEP_ROUNDS else users[0])
    pending_start = users[plan["covered_rounds"]] \
        if plan["covered_rounds"] < len(users) else tail_start
    if pending_start >= tail_start:
        # 没有可并入摘要的新区间（例如首次触发但保留区间已经覆盖全部）
        plan["needs_compaction"] = False
        return plan
    to_compress = history[pending_start:tail_start]
    kept = history[tail_start:]
    pending_rounds = sum(1 for h in to_compress if _is_user(h))
    kept_rounds = sum(1 for h in kept if _is_user(h))
    plan.update({
        "pending_start": pending_start,
        "tail_start": tail_start,
        "to_compress": to_compress,
        "kept_rounds": kept_rounds,
        "pending_rounds": pending_rounds,
        "total_covered_rounds": plan["covered_rounds"] + pending_rounds,
    })
    return plan
