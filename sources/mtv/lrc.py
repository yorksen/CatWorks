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
"""lrc.py — 歌词时间文件（.md）解析与 MTV 分段（纯函数，无 I/O 依赖）。

设计要点：
- 接口层只接受 ``.md``；文件内容可以是原始 LRC 文本，也可以是带表格的转换版，
  两者都用 ``[mm:ss.xx]`` 行级时间戳。解析器只抽取时间戳行，因此原始 ``.lrc``
  改后缀后无需改动内容即可直接使用，避免维护两套解析逻辑。
- 制作信息行（作词/作曲/编曲…）与元数据标签（[ti:]/[ar:]…）一律过滤；
  间奏靠「估计演唱时长 + 静默空档 > 阈值」判定，避免把正常换气/乐句间隙误判成间奏。
- 所有时间单位为秒（float），调用方负责与 ffmpeg / 视频帧换算。
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field, asdict
from typing import List, Optional

# 行级时间戳：[mm:ss.xx] 或 [mm:ss]，允许一行多个时间戳（取最后一个）
_TS_RE = re.compile(r"\[(\d{1,2}):(\d{1,2})(?:[.:](\d{1,3}))?\]")
# 元数据标签：[ti:xxx] [ar:xxx] [al:xxx] [by:xxx] [id:xxx] [length:xxx]
_META_RE = re.compile(r"^\s*\[(ti|ar|al|by|id|length|offset|re|ve|tool|su):",
                      re.IGNORECASE)
# 制作信息行：开头是 作词/作曲/编曲/演唱/和声/制作人/监制/混音/录音/母带/乐器 等
_CREDIT_RE = re.compile(
    r"^\s*(作词|作曲|编曲|演唱|和声|制作人|监制|混音|录音|母带|"
    r"吉他|贝斯|鼓|键盘|钢琴|弦乐|和声编写|OP|SP)\s*[:：]")

# 元数据中真正需要提取的标题 / 全局偏移
_TI_RE = re.compile(r"\[ti:([^\]]*)\]")
_OFFSET_RE = re.compile(r"\[offset:([+-]?\d+(?:\.\d+)?)\]", re.IGNORECASE)

# 一个中文/英文字符大致演唱秒数 + 句尾留白，用于估计单句演唱时长
_SECONDS_PER_CHAR = 0.34
_LINE_TAIL = 0.9
_MAX_LINE_SING = 9.0


@dataclass
class LyricLine:
    index: int            # 1-based
    start: float          # 秒
    text: str             # 歌词原文（已去时间戳）
    end: float = 0.0      # 估计演唱结束时间（秒）
    sing_seconds: float = 0.0


@dataclass
class LyricDoc:
    title: str
    offset: float
    lines: List[LyricLine] = field(default_factory=list)
    instrumental_ranges: List[List[float]] = field(default_factory=list)


@dataclass
class Segment:
    segment_id: str
    start: float
    end: float
    lyrics: str
    is_instrumental: bool
    line_indexes: List[int] = field(default_factory=list)


def _parse_timestamp(tag: str) -> Optional[float]:
    m = _TS_RE.search(tag)
    if not m:
        return None
    minute = int(m.group(1))
    second = int(m.group(2))
    frac = m.group(3)
    frac_seconds = int(frac.ljust(3, "0")) / 1000.0 if frac else 0.0
    return minute * 60 + second + frac_seconds


def _line_sing_seconds(text: str) -> float:
    """根据歌词字数粗略估计该句演唱时长（秒）。"""
    chars = [c for c in (text or "") if not c.isspace()]
    n = max(1, len(chars))
    return min(_MAX_LINE_SING, _SECONDS_PER_CHAR * n + _LINE_TAIL)


def parse_lrc_text(content: str, gap_threshold: float = 8.0) -> LyricDoc:
    """从文本内容解析歌词时间文档，返回结构化歌词文档。

    gap_threshold：演唱结束到下一句开始之间的静默空档超过该值（秒）判为间奏。
    默认 8 秒：通俗歌曲正常乐句间隙多在 2~7 秒，真正的前奏/间奏/尾奏通常 >8 秒；
    快歌可下调、慢歌可上调，由调用方按曲目调整。
    """
    title = ""
    offset = 0.0
    raw: List[tuple] = []  # (start, text)
    for raw_line in (content or "").splitlines():
        # 提取标题 / 偏移（即便这些行最终不进歌词行）
        if not title:
            m = _TI_RE.search(raw_line)
            if m:
                title = m.group(1).strip()
        m_off = _OFFSET_RE.search(raw_line)
        if m_off:
            try:
                offset = float(m_off.group(1)) / 1000.0  # LRC offset 单位毫秒
            except ValueError:
                pass
        # 找该行所有时间戳；取最后一个（兼容 [00:00.00][00:05.00]重复行）
        timestamps = _TS_RE.findall(raw_line)
        if not timestamps:
            continue
        # 去掉所有时间戳后剩下的才是歌词正文
        text = _TS_RE.sub("", raw_line).strip()
        # 过滤元数据标签行（[ti:] 等）与制作信息行
        if _META_RE.match(raw_line) or _CREDIT_RE.match(text or raw_line):
            continue
        if not text:
            continue
        # 一行多个时间戳：每个都生成一行（同一歌词重复出现）
        for ts in timestamps:
            minute = int(ts[0]); second = int(ts[1])
            frac = ts[2]
            frac_s = int(frac.ljust(3, "0")) / 1000.0 if frac else 0.0
            start = minute * 60 + second + frac_s
            raw.append((start, text))
    # 去重（同时间同文本）并排序
    raw = sorted(set(raw), key=lambda x: x[0])
    lines: List[LyricLine] = []
    for i, (start, text) in enumerate(raw, start=1):
        lines.append(LyricLine(index=i, start=start, text=text))
    doc = LyricDoc(title=title, offset=offset, lines=lines)
    if lines:
        _estimate_ends_and_interludes(doc, gap_threshold)
    return doc


def _estimate_ends_and_interludes(doc: LyricDoc, gap_threshold: float) -> None:
    """为每行估计演唱结束时间，并标注间奏区间。"""
    lines = doc.lines
    n = len(lines)
    for i, line in enumerate(lines):
        sing = _line_sing_seconds(line.text)
        line.sing_seconds = sing
        if i + 1 < n:
            next_start = lines[i + 1].start
            line.end = min(line.start + sing, next_start)
        else:
            line.end = line.start + sing
    # 间奏区间：上一句演唱结束 → 下一句开始 的空档
    ranges: List[List[float]] = []
    # 前奏：0 → 第一句开始（若足够长）
    if lines[0].start > gap_threshold:
        ranges.append([0.0, round(lines[0].start, 2)])
    for i in range(n - 1):
        silence = lines[i + 1].start - lines[i].end
        if silence > gap_threshold:
            ranges.append([round(lines[i].end, 2), round(lines[i + 1].start, 2)])
    doc.instrumental_ranges = ranges


def doc_to_dict(doc: LyricDoc) -> dict:
    return {
        "title": doc.title,
        "offset": doc.offset,
        "lines": [asdict(ln) for ln in doc.lines],
        "instrumental_ranges": doc.instrumental_ranges,
    }


def _is_interlude_gap(prev_end: float, next_start: float, gap_threshold: float) -> bool:
    return (next_start - prev_end) > gap_threshold


# ComfyUI 参考音频单段硬上限 15 秒；切片留 0.1 秒余量，避免边界被拒
_AUDIO_HARD_CAP = 14.9


def _split_range(start: float, end: float, max_len: float):
    """把 [start, end] 均分成若干段，每段不超过 max_len（最后一段不补零）。"""
    dur = end - start
    if dur <= max_len + 0.01:
        yield round(start, 2), round(end, 2)
        return
    n = max(2, int(math.ceil(dur / max_len)))
    step = dur / n
    for k in range(n):
        s = start + step * k
        e = end if k == n - 1 else start + step * (k + 1)
        yield round(s, 2), round(e, 2)


def segmentize(doc: LyricDoc, audio_duration: float,
               min_seconds: float = 2.0, max_seconds: float = 10.0,
               gap_threshold: float = 8.0) -> List[Segment]:
    """把歌词文档切成 MTV 段：演唱段 + 间奏段。

    规则：
    - 段边界对齐 LRC 句首；相邻句合并到不超过 max_seconds；
    - 静默空档 > gap_threshold 时，不跨空档合并，并在两段之间插入间奏段；
    - 间奏段 is_instrumental=True、无歌词；音频切片由 prepare_mtv_segments 处理；
    - 模板由设置页全局配置决定，段清单不绑定具体模板。
    """
    lines = doc.lines
    segments: List[Segment] = []
    if not lines:
        return segments
    n = len(lines)
    seg_idx = 0

    def _next_id():
        nonlocal seg_idx
        seg_idx += 1
        return f"seg_{seg_idx:03d}"

    def _emit_interlude(start, end):
        """把一段间奏均分成不超过 max_seconds 的 B-roll 子段，逐段入栈。"""
        if end - start <= 0.2:
            return
        for s, e in _split_range(start, end, max_seconds):
            segments.append(Segment(
                segment_id=_next_id(), start=s, end=e,
                lyrics="", is_instrumental=True))

    i = 0
    # 前奏间奏
    if lines[0].start > gap_threshold:
        _emit_interlude(0.0, round(lines[0].start, 2))

    while i < n:
        # 按最终无缝边界估算组合段长：普通句间留白会并入演唱段，不能只看唱词 end。
        group = [i]
        j = i + 1
        while j < n:
            gap = lines[j].start - lines[j - 1].end
            if gap > gap_threshold:
                break
            candidate = lines[j]
            if j + 1 < n:
                next_start = lines[j + 1].start
                if _is_interlude_gap(candidate.end, next_start, gap_threshold):
                    projected_end = candidate.end + 0.2
                else:
                    projected_end = next_start - 0.1
            elif audio_duration - candidate.end > gap_threshold:
                projected_end = candidate.end + 0.2
            else:
                projected_end = audio_duration
            projected = projected_end - (lines[i].start - 0.1)
            if projected > max_seconds + 2.0:
                break
            group.append(j)
            j += 1
        first = lines[group[0]]
        last = lines[group[-1]]
        start = max(0.0, round(first.start - 0.1, 2))
        # 段尾包含 0.2 秒留白；普通句间空隙并入本段，长间奏单独切段。
        if group[-1] + 1 < n:
            next_start = lines[group[-1] + 1].start
            if _is_interlude_gap(last.end, next_start, gap_threshold):
                end = last.end + 0.2
            else:
                end = next_start - 0.1
        elif audio_duration - last.end > gap_threshold:
            end = last.end + 0.2
        else:
            end = audio_duration
        end = min(audio_duration, end, start + _AUDIO_HARD_CAP)
        end = max(start + 0.1, round(end, 2))
        lyrics = " ".join(lines[k].text for k in group)
        segments.append(Segment(
            segment_id=_next_id(), start=start, end=end, lyrics=lyrics,
            is_instrumental=False, line_indexes=[lines[k].index for k in group]))
        # 本组之后的长间奏从段尾留白之后开始，避免尾奏被截掉。
        if group[-1] + 1 < n:
            next_line = lines[group[-1] + 1]
            if _is_interlude_gap(last.end, next_line.start, gap_threshold):
                _emit_interlude(round(last.end + 0.2, 2), round(next_line.start, 2))
        i = j

    # 尾奏：最后一句段尾留白 → 音频结束（若足够长）
    if lines and audio_duration - lines[-1].end > gap_threshold:
        _emit_interlude(round(lines[-1].end + 0.2, 2), round(audio_duration, 2))

    # 无缝拼接：每段结尾 = 下一段开头，最后一段结尾 = 音频结束。
    # 保证 [0, audio_duration] 被完整覆盖、段间无空隙无重叠（合并后音轨连续）。
    for k in range(len(segments) - 1):
        segments[k].end = round(segments[k + 1].start, 2)
    if segments:
        segments[-1].end = round(audio_duration, 2)
        # 拼接后仍守 15 秒硬上限（理论上不会触发，防御式）
        for k, s in enumerate(segments):
            if s.end - s.start > _AUDIO_HARD_CAP:
                s.end = round(s.start + _AUDIO_HARD_CAP, 2)
                if k + 1 < len(segments):
                    segments[k + 1].start = s.end

    return segments


def segments_to_dict(segments: List[Segment]) -> dict:
    return {"segments": [asdict(s) for s in segments]}
