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
"""sources/mtv/lrc.py 纯函数测试。

覆盖 MTV 方案 AC-1 / AC-2 / AC-3：
- LRC/MD 解析：过滤元数据与制作信息行、行级时间排序、offset 叠加；
- 间奏判定：默认 8 秒阈值、阈值可调；
- 分段：段号升序、间奏段被均分到 ≤max_seconds、段间无重叠无空隙、单段 ≤ 15 秒硬上限、空文档安全。
"""

import json

import pytest

from sources.mtv import lrc

SIMPLE_LRC = """\
[ti:猜不透]
[ar:丁当]
[al:专辑]
[by:制作]
[id:123]
[00:00.00]作词 : 黄婷
[00:00.50]作曲 : 林迈可
[00:27.47]猜不透
[00:31.57]你最近时好时坏的沉默
[00:38.64]我也不想去追问太多
[00:45.57]让试探为彼此的心上了锁
[01:05.00]间奏后的第一句
"""


def test_parse_filters_metadata_and_credits():
    doc = lrc.parse_lrc_text(SIMPLE_LRC)
    texts = [ln.text for ln in doc.lines]
    assert "猜不透" in texts
    # 元数据标签与制作信息行必须被过滤
    assert not any("作词" in t for t in texts)
    assert not any("作曲" in t for t in texts)
    assert all(t for t in texts)  # 无空文本行
    assert len(doc.lines) == 5
    # 时间升序
    starts = [ln.start for ln in doc.lines]
    assert starts == sorted(starts)
    assert doc.title == "猜不透"


def test_parse_timestamps_and_offsets():
    doc = lrc.parse_lrc_text(SIMPLE_LRC)
    first = doc.lines[0]
    assert first.index == 1
    assert abs(first.start - 27.47) < 1e-6
    assert first.text == "猜不透"
    # 每行 end 为估计演唱结束，且不超过下一行 start
    for i, ln in enumerate(doc.lines[:-1]):
        assert ln.end <= doc.lines[i + 1].start + 1e-6


def test_interlude_detection_default_8s():
    doc = lrc.parse_lrc_text(SIMPLE_LRC)
    # 前奏 0→27.47（>8s）为间奏；0:45.57→1:05.00 空档约 19s（末句演唱结束后）为间奏
    ranges = doc.instrumental_ranges
    assert [0.0, 27.47] in ranges
    # 45.57 那句唱完到 65s 的空档应被检出
    assert any(abs(a - doc.lines[-2].end) < 1e-6 and b == 65.0 for a, b in ranges)


def test_gap_threshold_tunable():
    # 阈值降到 2 秒：0:31.57→0:38.64 之间若空档够大也会被判间奏
    doc_low = lrc.parse_lrc_text(SIMPLE_LRC, gap_threshold=2.0)
    doc_high = lrc.parse_lrc_text(SIMPLE_LRC, gap_threshold=30.0)
    assert len(doc_low.instrumental_ranges) >= len(doc_high.instrumental_ranges)
    # 阈值 30s 应只剩前奏（27s < 30，故连前奏都不算）→ 0 个
    assert doc_high.instrumental_ranges == []


def test_offset_is_parsed_not_auto_applied():
    """parse_lrc_text 只解析 [offset:] 并存入 doc.offset；真正套用是 parse_lrc 工具的职责，
    这样同一份歌词文档可被不同 offset 复用而不破坏原始时间。"""
    doc = lrc.parse_lrc_text(SIMPLE_LRC)
    shifted = lrc.parse_lrc_text("[offset:1000]\n" + SIMPLE_LRC)  # LRC offset 单位 ms
    assert abs(shifted.offset - 1.0) < 1e-6
    assert abs(doc.offset) < 1e-6
    # 解析阶段不自动平移行时间
    for a, b in zip(doc.lines, shifted.lines):
        assert abs(b.start - a.start) < 1e-6


def test_md_round_trip_matches_lrc():
    """转换后的 .md（表格 + 原始 LRC 代码块）应与纯 LRC 文本解析结果一致。"""
    md = """\
# 猜不透 — 歌词时间文档

| 序号 | 开始(s) | 结束(s) | 歌词 |
| --- | --- | --- | --- |
| 1 | 27.47 | 31.57 | 猜不透 |
| 2 | 31.57 | 38.64 | 你最近时好时坏的沉默 |

```lrc
[ti:猜不透]
[00:27.47]猜不透
[00:31.57]你最近时好时坏的沉默
```
"""
    doc_md = lrc.parse_lrc_text(md)
    doc_lrc = lrc.parse_lrc_text("[ti:猜不透]\n[00:27.47]猜不透\n[00:31.57]你最近时好时坏的沉默\n")
    assert [(ln.start, ln.text) for ln in doc_md.lines] == \
           [(ln.start, ln.text) for ln in doc_lrc.lines]


def test_segmentize_singing_and_interlude():
    doc = lrc.parse_lrc_text(SIMPLE_LRC)
    segs = lrc.segmentize(doc, audio_duration=80.0)
    assert segs
    # 段号升序连续
    ids = [s.segment_id for s in segs]
    assert ids == [f"seg_{i:03d}" for i in range(1, len(ids) + 1)]
    # 模板由设置页/用户选择，纯分段层不绑定具体模板
    for s in segs:
        if s.is_instrumental:
            assert s.lyrics == ""
        else:
            assert s.lyrics
    # 段间无重叠、无空隙（相邻段首尾相接，容差 0.2s 内）
    for a, b in zip(segs, segs[1:]):
        assert abs(b.start - a.end) < 0.25
    # 单段不超 15 秒硬上限
    assert all((s.end - s.start) <= 15.0 for s in segs)
    # 序列化可用
    payload = lrc.segments_to_dict(segs)
    json.dumps(payload, ensure_ascii=False)
    assert payload["segments"][0]["segment_id"] == "seg_001"


def test_segmentize_target_uses_final_seamless_boundaries():
    """句间留白也会并入演唱段，不能在无缝拼接后才撑破目标段长。"""
    content = """\
[00:27.47]猜不透
[00:31.57]你最近时好时坏的沉默
[00:38.64]我也不想去追问太多
[00:45.57]让试探为彼此的心上了锁
[00:55.02]猜不透
[00:59.16]相处会比分开还寂寞
"""
    doc = lrc.parse_lrc_text(content)
    segs = lrc.segmentize(doc, audio_duration=80.0)
    singing = [s for s in segs if not s.is_instrumental]
    for seg in singing:
        first = doc.lines[seg.line_indexes[0] - 1]
        assert seg.start == round(first.start - 0.1, 2)
        if len(seg.line_indexes) > 1:
            assert seg.end - seg.start <= 12.0 + 1e-6
    for a, b in zip(segs, segs[1:]):
        assert a.end == b.start


def test_segmentize_splits_long_interlude():
    # 构造一段 30 秒的前奏间奏，应被均分成 ≤10 秒的子段
    lrc_text = "[00:30.00]第一句歌词\n[00:35.00]第二句歌词\n"
    doc = lrc.parse_lrc_text(lrc_text)
    segs = lrc.segmentize(doc, audio_duration=40.0, max_seconds=10.0)
    intro = [s for s in segs if s.is_instrumental and s.start < 30.0]
    assert len(intro) >= 3  # 30s / 10s = 3 段
    assert all((s.end - s.start) <= 10.0 + 0.01 for s in intro)
    # 尾奏 35→40（5s < 8 阈值）不算间奏；但音频结束在 40，最后一句唱完到 40 的空档
    # 这里不强制，只保证不崩溃且段长合规


def test_segmentize_empty_doc():
    doc = lrc.parse_lrc_text("[ti:空]\n[ar:谁]\n")
    assert doc.lines == []
    assert lrc.segmentize(doc, audio_duration=10.0) == []


def test_segmentize_respects_hard_cap():
    # 单句超长：即便 max_seconds 很大，段尾也不得超过 start+14.9
    lrc_text = "[00:00.00]" + "字" * 200 + "\n"
    doc = lrc.parse_lrc_text(lrc_text)
    segs = lrc.segmentize(doc, audio_duration=200.0, max_seconds=100.0)
    for s in segs:
        if not s.is_instrumental:
            assert (s.end - s.start) <= 14.9 + 1e-6
