#!/usr/bin/env python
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
"""context_builder.py — 源文档内容加载与检索上下文构建

职责单一：把选中的 Wiki 源文档内容去 wiki 链接标记后按预算拼装为
大模型上下文。提供两种策略：
  - build_context：按文档头部截断拼接
  - build_context_with_evidence：证据感知版，围绕召回切片命中位置取窗口，
    解决"检索命中、截断丢失"问题（长文档中相关段落可能靠近文末）
"""

import re
from sources.core.paths import BASE

SOURCE_DIR = BASE / "Workspace" / "Wiki" / "source"

MAX_DOC_CHARS = 1500        # 单篇文档截断字符数
MAX_TOTAL_CONTEXT = 12000   # 上下文总字符数上限

BRACKET_RE = re.compile(r"\[\[([^\[\]]+?)\]\]")


def strip_links(text: str) -> str:
    """将 [[X]] 还原为 X"""
    return BRACKET_RE.sub(r"\1", text)


def load_doc_content(doc_name: str) -> str:
    """加载源文档内容，去除 wiki 链接标记并截断"""
    p = SOURCE_DIR / doc_name
    if not p.exists():
        return ""
    text = p.read_text(encoding="utf-8")
    text = strip_links(text)
    return text[:MAX_DOC_CHARS]


def build_context(doc_names: list) -> str:
    """拼接选中文档的内容作为上下文"""
    parts = []
    total = 0
    for name in doc_names:
        content = load_doc_content(name)
        if not content:
            continue
        block = f"--- 文档：{name} ---\n{content}\n"
        if total + len(block) > MAX_TOTAL_CONTEXT:
            remaining = MAX_TOTAL_CONTEXT - total
            block = block[:remaining]
        parts.append(block)
        total += len(block)
        if total >= MAX_TOTAL_CONTEXT:
            break
    return "\n".join(parts)


# ---------- 证据感知的上下文构建 ----------
# 解决"检索命中、截断丢失"问题：长文档中相关段落可能靠近文末，
# 若统一取文档头部 MAX_DOC_CHARS 字会把命中段落切掉（如视频分镜稿第8节）。
# 对有召回切片的模式，改为以命中切片在原文中的位置为中心取窗口。

def _locate_spans(text: str, anchors: list):
    """在 text 中定位各 anchor，返回合并后的原始坐标区间列表 [(s,e), ...]。

    通过去除空白后做包含匹配来消除换行/空格差异，并记录"归一化下标→原始下标"映射，
    从而把命中位置还原成可切窗口的原始坐标。anchor 匹配失败时逐步缩短前缀再试。
    """
    orig_index = [i for i, ch in enumerate(text) if not ch.isspace()]
    norm = "".join(text[i] for i in orig_index)

    found = []
    for anchor in anchors:
        na = re.sub(r"\s+", "", anchor)
        if len(na) < 8:
            continue
        k, used_len = -1, len(na)
        while used_len >= 12 and k == -1:
            k = norm.find(na[:used_len])
            if k == -1:
                used_len -= 20  # 缩短前缀重试
        if k != -1:
            s = orig_index[k]
            e = orig_index[k + used_len - 1]
            found.append((s, e))

    if not found:
        return []
    found.sort()
    merged = [list(found[0])]
    for s, e in found[1:]:
        if s <= merged[-1][1] + 1:
            merged[-1][1] = max(merged[-1][1], e)
        else:
            merged.append([s, e])
    return [(s, e) for s, e in merged]


def _windows_within_budget(spans, text_len, budget):
    """把命中区间向两侧扩展为窗口，逐步加大半径直到合计长度达到 budget 或覆盖全文。

    截断时保证命中区间完整：若从窗口起点截 budget 字会裁掉紧贴窗口尾部的
    命中段落，则把窗口整体右移，以窗口内最后一个命中区间的右端为锚截取。
    """
    def _cap(s, e):
        if e - s <= budget:
            return (s, e)
        # spans 的右端为含端点，换算为切片右界需 +1
        hit_end = max(se + 1 for ss, se in spans if ss < e and se >= s)
        ns = max(s, hit_end - budget)
        return (ns, min(e, ns + budget))

    radius = 0
    while True:
        windows = []
        for s, e in spans:
            windows.append((max(0, s - radius), min(text_len, e + radius)))
        windows.sort()
        merged = [list(windows[0])]
        for s, e in windows[1:]:
            if s <= merged[-1][1]:
                merged[-1][1] = max(merged[-1][1], e)
            else:
                merged.append([s, e])
        total_len = sum(e - s for s, e in merged)
        if total_len >= budget or (merged[0][0] == 0 and merged[-1][1] == text_len):
            return [_cap(s, e) for s, e in merged]
        radius += 120


def build_context_with_evidence(doc_names: list, chunks: list) -> str:
    """证据感知版上下文：对有召回切片的文档，以命中切片位置为中心取窗口。

    chunks: 召回切片列表，每项至少含 source 与 snippet（均已去 wiki 链接）。
    - 命中可定位：围绕命中位置取窗口，保证相关段落进入上下文；
    - 命中无法定位：直接把切片文本作为证据纳入，再补文档头部；
    - 无切片证据的文档：退化为文档头部（与 build_context 一致）。
    """
    # 按来源归组证据，保持出现顺序
    evidence = {}
    for c in chunks or []:
        src = c.get("source")
        snip = c.get("snippet")
        if not src or not snip:
            continue
        evidence.setdefault(src, []).append(snip)

    parts, total = [], 0
    for name in doc_names:
        p = SOURCE_DIR / name
        text = strip_links(p.read_text(encoding="utf-8")) if p.exists() else ""
        if not text:
            continue

        anchors = evidence.get(name, [])
        body_parts = []
        if anchors:
            spans = _locate_spans(text, anchors)
            if spans:
                windows = _windows_within_budget(spans, len(text), MAX_DOC_CHARS)
                body_parts = [text[s:e] for s, e in windows]
            else:
                # 定位失败：切片文本本身即为有效证据
                body_parts = list(dict.fromkeys(anchors))

        body = "\n…\n".join(body_parts) if body_parts else text[:MAX_DOC_CHARS]
        if len(body) > MAX_DOC_CHARS:
            body = body[:MAX_DOC_CHARS]

        block = f"--- 文档：{name} ---\n{body}\n"
        if total + len(block) > MAX_TOTAL_CONTEXT:
            block = block[:MAX_TOTAL_CONTEXT - total]
        parts.append(block)
        total += len(block)
        if total >= MAX_TOTAL_CONTEXT:
            break
    return "\n".join(parts)
