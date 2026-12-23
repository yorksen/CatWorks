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
from sources.core.paths import BASE

import re
from pathlib import Path

from sources.core import parallel_utils


SOURCE_DIR = BASE / "Workspace" / "Wiki" / "source"
ENTITY_DIR = BASE / "Workspace" / "Wiki" / "entity"
CONCEPT_DIR = BASE / "Workspace" / "Wiki" / "concept"

# 已有 [[...]] 链接（含捕获组，切分后保留）
BRACKET_RE = re.compile(r"(\[\[[^\[\]]+?\]\])")

# 链接时需跳过的语法：围栏代码块、行内代码、图片（顺序即优先级）
_SKIP_RE = re.compile(
    r"```[\s\S]*?```"           # ``` 围栏代码块（可跨行）
    r"|`[^`\n]*`"               # `行内代码`
    r"|!\[[^\]]*\]\([^)]*\)"    # ![alt](url) 图片语法
)

# 屏蔽占位符：单个 NUL 字符，术语与括号正则均不会匹配它
_PLACEHOLDER = "\x00"


def _mask_skippable(text):
    """把代码块/行内代码/图片语法临时替换为占位符，
    返回 (屏蔽后文本, 被屏蔽片段列表)。"""
    spans = []
    masked = _SKIP_RE.sub(
        lambda m: spans.append(m.group(0)) or _PLACEHOLDER, text)
    return masked, spans


def _restore_skippable(text, spans):
    """按出现顺序把占位符还原为被屏蔽的原始片段。"""
    it = iter(spans)
    return re.sub(re.escape(_PLACEHOLDER), lambda m: next(it), text)


def collect_terms():
    """从 entity / concept 目录的文件名收集全部术语（去 .md 扩展名）"""
    terms = set()
    for d in (ENTITY_DIR, CONCEPT_DIR):
        if not d.exists():
            continue
        for f in d.glob("*.md"):
            terms.add(f.stem)
    return terms


# 间隔符归一化：匹配时容忍 ·/・‧ 与空格的相互替换
_DOT_SPACE_CHARS = "·・‧ "  # U+00B7, U+30FB, U+2027, U+0020
_DOT_SPACE_CLASS = f"[{re.escape(_DOT_SPACE_CHARS)}]"
_NORM_RE = re.compile(f"[{re.escape(_DOT_SPACE_CHARS)}]")


def _norm(s: str) -> str:
    return _NORM_RE.sub("", s)


def _cut_norm_suffix(orig: str, blen: int) -> str:
    """从 orig 末尾切除对应 blen 个"归一化字符（非·/空格）"的后缀，
    连带切除这些字符之后的尾部 ·/空格。"""
    if blen <= 0:
        return orig
    cnt = 0
    start = 0
    for j in range(len(orig) - 1, -1, -1):
        if orig[j] not in _DOT_SPACE_CHARS:
            cnt += 1
            if cnt == blen:
                start = j
                break
    if cnt < blen:
        return ""
    return orig[:start]


def _cut_norm_prefix(orig: str, alen: int) -> str:
    """从 orig 开头切除对应 alen 个"归一化字符（非·/空格）"的前缀，
    连带切除这些字符之前的头部 ·/空格。"""
    if alen <= 0:
        return orig
    cnt = 0
    end = len(orig)
    for j in range(len(orig)):
        if orig[j] not in _DOT_SPACE_CHARS:
            cnt += 1
            if cnt == alen:
                end = j + 1
                break
    if cnt < alen:
        return ""
    return orig[end:]


def _variant_to_pattern(v: str) -> str:
    """把单个术语变体转为正则：将每个间隔符字符替换为字符类，其余字符 re.escape。"""
    out = []
    for ch in v:
        if ch in _DOT_SPACE_CHARS:
            out.append(_DOT_SPACE_CLASS)
        else:
            out.append(re.escape(ch))
    return "".join(out)


def build_pattern(terms):
    """构建匹配模式：长词优先；纯 ASCII 字母数字词加边界防误匹配；
    间隔符（·/・‧/空格）以字符类匹配，以容忍原文与术语用不同符号。"""
    variants = set()
    for t in terms:
        variants.add(t)
        # 还原文件名清洗时把 / 替换成 _ 的情况（如 1/8决赛、纽约/新泽西）
        if "_" in t:
            variants.add(t.replace("_", "/"))
    # 长度降序，保证长词优先匹配，避免短词嵌套
    variants = sorted(variants, key=lambda s: (-len(s), s))

    parts = []
    for v in variants:
        pat = _variant_to_pattern(v)
        if re.fullmatch(r"[A-Za-z0-9]+", v):
            # ASCII 词前后加边界，避免匹配到更长英文词内部（如 APP 误匹配 Apple）
            parts.append(rf"(?<![A-Za-z0-9]){pat}(?![A-Za-z0-9])")
        else:
            parts.append(pat)
    return re.compile("|".join(parts))


def expand_brackets(text, terms):
    """扩展现有 [[short]] 为 [[longer]]：当 (前段后缀) + inner + (后段前缀) 拼成的更长串
    命中某个术语（按间隔符归一化匹配）时，把括号扩展到覆盖该更长术语。
    用于处理原文已有的 "2023年[[云栖大会]]"→"2023年云栖大会"、"蒂姆·[[库克]]"→"蒂姆·库克"。
    返回 (新文本, 扩展次数)。
    """
    if not terms:
        return text, 0
    # 归一化 → 规范术语（取最长，避免短词覆盖长词）
    norm_to_canonical = {}
    for t in terms:
        nt = _norm(t)
        if not nt:
            continue
        if nt not in norm_to_canonical or len(t) > len(norm_to_canonical[nt]):
            norm_to_canonical[nt] = t

    parts = BRACKET_RE.split(text)
    if len(parts) < 3:
        return text, 0
    n = 0
    i = 1  # 当前处理的括号下标（奇数）
    while i < len(parts):
        if i % 2 != 1:
            i += 1
            continue
        br = parts[i]
        inner = br[2:-2]
        before = parts[i - 1] if i >= 1 else ""
        after = parts[i + 1] if i + 1 < len(parts) else ""
        nb = _norm(before)
        na = _norm(after)
        ni = _norm(inner)
        if not ni:
            i += 2
            continue
        # 寻找最长候选：norm_candidate = (nb 的后缀) + ni + (na 的前缀)
        best = None  # (blen, alen, canonical_term)
        max_b = min(len(nb), 20)
        max_a = min(len(na), 20)
        # 按总长度降序遍历，命中即停（保证最长优先）
        for total in range(min(len(ni) + max_b + max_a, 40), len(ni), -1):
            found = False
            for blen in range(max_b, -1, -1):
                alen = total - len(ni) - blen
                if alen < 0 or alen > max_a:
                    continue
                cand = (nb[-blen:] if blen else "") + ni + (na[:alen] if alen else "")
                if cand in norm_to_canonical:
                    best = (blen, alen, norm_to_canonical[cand])
                    found = True
                    break
            if found:
                break
        if best:
            blen, alen, canonical = best
            # Raw 畸形守卫：非括号段不应含 ]]，若 after 段含 ]] 且 alen>0
            # （需从 after 取字符扩展），说明是 Raw 畸形文本（如 [[图灵奖]]奖]]），
            # 跳过扩展以避免产生 [[图灵奖奖]]+残留 ]]
            after_seg = parts[i + 1] if i + 1 < len(parts) else ""
            if alen > 0 and "]]" in after_seg:
                i += 2
                continue
            # 用归一化长度映射回原串切除（容忍 ·/空格）
            if blen:
                parts[i - 1] = _cut_norm_suffix(parts[i - 1], blen)
            if alen and i + 1 < len(parts):
                parts[i + 1] = _cut_norm_prefix(parts[i + 1], alen)
            parts[i] = f"[[{canonical}]]"
            n += 1
            # 不推进 i：当前位置可能继续与新的邻居扩展
            continue
        i += 2
    return "".join(parts), n


def link_text(text, pattern, terms):
    """先扩展现有括号（覆盖跨括号的更长术语），再把非括号段中的术语用 [[...]] 包裹。
    代码块（围栏/行内）与图片语法内的文本先被屏蔽、不参与链接，处理后原样恢复。"""
    masked, spans = _mask_skippable(text)
    masked, n_expand = expand_brackets(masked, terms)
    parts = BRACKET_RE.split(masked)
    n = n_expand
    # split 带捕获组：偶数下标为非括号段，奇数下标为已有 [[...]] 段（原样保留）
    for i in range(0, len(parts), 2):
        seg = parts[i]
        if not seg:
            continue
        new_seg, count = pattern.subn(lambda m: f"[[{m.group(0)}]]", seg)
        if count:
            parts[i] = new_seg
            n += count
    return _restore_skippable("".join(parts), spans), n


def cleanup_orphans(files):
    """清理孤儿文件：删除 entity/concept 目录中"在 source 中没有任何 [[链接]] 指向它"的术语文件。
    匹配时同时考虑文件名 stem 与 stem 中下划线还原为斜杠的变体（因文件名清洗时 / 被替换成 _）。
    返回 (剩余文件数, 删除文件数, 被删术语列表)。
    """
    # 收集 source 中所有 [[...]] 链接文本
    link_texts = set()
    for md_file in files:
        for m in BRACKET_RE.finditer(md_file.read_text(encoding="utf-8")):
            link_texts.add(m.group(0)[2:-2])

    removed = []
    for d in (ENTITY_DIR, CONCEPT_DIR):
        if not d.exists():
            continue
        for f in d.glob("*.md"):
            stem = f.stem
            # 可能的链接文本：stem 本身，或 stem 中 _ 还原为 / 的变体
            variants = {stem, stem.replace("_", "/")}
            if not (variants & link_texts):
                f.unlink()
                removed.append(stem)
    return len(link_texts), len(removed), removed


def cleanup_dead_links(files):
    """清理死链：扫描 source 中所有 [[X]]，若 X 无对应 entity/concept 文件，
    则将 [[X]] 还原为纯文本 X。同时修复 [[[X]]] → [[X]]（单括号包裹双括号的嵌套畸形）。
    返回 (清理死链数, 死链术语列表, 修复嵌套数)。
    """
    # 收集所有合法术语文件 stem（含 _ → / 变体）
    valid_stems = set()
    for d in (ENTITY_DIR, CONCEPT_DIR):
        if not d.exists():
            continue
        for f in d.glob("*.md"):
            valid_stems.add(f.stem)
            valid_stems.add(f.stem.replace("_", "/"))

    # 先修复 [[[X]]] → [[X]]（单括号包裹双括号的嵌套畸形）
    nested_re = re.compile(r"\[(\[\[[^\[\]]+?\]\])\]")
    n_nested = 0
    for md_file in files:
        text = md_file.read_text(encoding="utf-8")
        new_text, count = nested_re.subn(r"\1", text)
        if count:
            md_file.write_text(new_text, encoding="utf-8")
            n_nested += count

    # 再清理死链：[[X]] 中 X 无对应文件则还原为纯文本 X
    dead_removed = []
    for md_file in files:
        text = md_file.read_text(encoding="utf-8")

        def replace_dead(m):
            inner = m.group(0)[2:-2]
            if inner not in valid_stems:
                dead_removed.append(inner)
                return inner
            return m.group(0)

        new_text = BRACKET_RE.sub(replace_dead, text)
        if new_text != text:
            md_file.write_text(new_text, encoding="utf-8")

    return len(dead_removed), dead_removed, n_nested


def main():
    terms = collect_terms()
    if not terms:
        raise SystemExit("未在 entity/concept 目录找到术语文件")
    print(f"共加载术语 {len(terms)} 个（实体+概念）")

    pattern = build_pattern(terms)

    files = sorted(SOURCE_DIR.glob("*.md"))
    if not files:
        raise SystemExit(f"未在 {SOURCE_DIR} 找到 md 文件")

    def link_one(md_file):
        """单文件任务：扩展/新增链接并只写自己的文件，返回新增链接数。

        pattern（编译正则）与 terms（集合）在任务间只读共享，线程安全；
        每个 worker 只读写自己的 md，无文件交叉。
        """
        text = md_file.read_text(encoding="utf-8")
        new_text, n = link_text(text, pattern, terms)
        if n:
            md_file.write_text(new_text, encoding="utf-8")
        parallel_utils.log(f"{md_file.name}: 新增链接 {n}")
        return n

    # 跨文件并行链接；线程池退出即全部写完，之后再进入串行的全局清理阶段
    counts = parallel_utils.run_ordered(files, link_one, label="link")
    total = sum(c for c in counts if c)
    print(f"\n链接完成：共在 {len(files)} 个文件中新增 {total} 处 [[...]] 链接")

    # 1) 先清理死链：[[X]] 指向不存在的文件时还原为纯文本，并修复 [[[X]]] 嵌套
    n_dead, dead_terms, n_nested = cleanup_dead_links(files)
    if n_nested:
        print(f"\n修复嵌套括号 {n_nested} 处（[[[X]]] → [[X]]）")
    if n_dead:
        from collections import Counter
        freq = Counter(dead_terms)
        print(f"\n清理死链 {n_dead} 处（[[X]] 无对应文件，已还原为纯文本）：")
        for term, cnt in freq.most_common():
            print(f"  - {term} ({cnt} 次)")
    else:
        print(f"\n死链清理：无死链")

    # 2) 再清理游离文件：死链还原后，删除在 source 中已无 [[链接]] 指向的 entity/concept 文件
    n_links, n_removed, removed = cleanup_orphans(files)
    if n_removed:
        print(f"\n清理游离术语 {n_removed} 个（在 source 中无链接指向，已删除）：")
        for t in removed:
            print(f"  - {t}")
    else:
        print(f"\n游离清理：无需清理（所有 entity/concept 文件均有链接指向）")
    remaining = sum(1 for d in (ENTITY_DIR, CONCEPT_DIR) if d.exists() for _ in d.glob("*.md"))
    print(f"剩余 entity/concept 文件 {remaining} 个，source 中共 {n_links} 个不同链接文本")


if __name__ == "__main__":
    main()
