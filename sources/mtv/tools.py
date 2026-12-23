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
"""tools.py — MTV / 音乐短片 @tool：LRC 解析与按歌词分段切片。

与 mediaops/tools.py 同级，专门服务 MTV 生成链路：
- parse_lrc：把 .md 歌词时间文件解析成行级时间 + 间奏区间；
- prepare_mtv_segments：按 LRC 行边界切出本段人声切片，产出 segments.json，
  作为后续逐段 generate_video_references 的唯一顺序与音源依据。

路径与落盘规则复用 sources.core.asset_paths 与 sources.mediaops.resolve，
不引入新的路径体系。
"""

from __future__ import annotations

import json
from pathlib import Path

from langchain_core.tools import tool

from sources.agents.agent_context import (
    _flag_file_ops,
    _get_assets_root,
    _get_session_id,
)
from sources.core import asset_paths
from sources.mediaops import ffmpeg
from sources.mediaops.resolve import (
    AUDIO_SUFFIXES,
    resolve_media_source,
)
from sources.mtv import lrc as _lrc

_LRC_SUFFIXES = (".md",)


def _session_root_or_error():
    return asset_paths.session_temp_root(_get_session_id())


def _asset_root_or_error():
    root = _get_assets_root()
    if root is None:
        return None, "错误：当前没有可用的会话资产目录。请先建立会话后再试。"
    try:
        return Path(root).resolve(), None
    except Exception:
        return None, "错误：当前没有可用的会话资产目录。请先建立会话后再试。"


def _read_text(path: Path) -> str:
    """读取文本，优先 utf-8-sig（去 BOM），失败回退 utf-8 / gbk。"""
    for enc in ("utf-8-sig", "utf-8", "gbk"):
        try:
            return Path(path).read_text(encoding=enc)
        except (UnicodeDecodeError, OSError):
            continue
    return Path(path).read_text(encoding="utf-8", errors="ignore")


def _resolve_lrc_source(source: str):
    media, err = resolve_media_source(source, _LRC_SUFFIXES, "歌词")
    if err and str(source or "").strip().lower().endswith(".lrc"):
        return None, "错误：歌词文件仅支持 .md 格式；请先把 .lrc 文件的后缀改为 .md 后再使用。"
    return media, err


def _seg_out_dir(media, path):
    """解析分段输出目录，返回 (目录, 归属根, storage, 错误文案)。"""
    if path:
        asset_root, err = _asset_root_or_error()
        if err:
            return None, None, None, err
        parts, err = asset_paths.normalize_rel(path)
        if err:
            return None, None, None, f"错误：分段输出目录不合法（{path}）。"
        # 非空 path 且 parts 为空（如 "."）表示资产根目录
        out_dir = Path(asset_root).joinpath(*parts) if parts else Path(asset_root)
        try:
            out_dir.resolve().relative_to(Path(asset_root).resolve())
        except (ValueError, OSError):
            return None, None, None, f"错误：分段输出目录越界（{path}）。"
        return out_dir, Path(asset_root), "asset", None
    temp_root, err = _session_root_or_error()
    if err:
        return None, None, None, err
    parts, _ = asset_paths.normalize_rel(media["ref"])
    parts = list(parts or [media["path"].name])
    parts[-1] = Path(parts[-1]).stem
    return Path(temp_root) / "mtv_segments" / Path(*parts), Path(temp_root), "temp", None


def _apply_offset(doc: _lrc.LyricDoc, offset: float) -> None:
    """把全局偏移（秒）叠加到所有行时间与间奏区间。"""
    total = (doc.offset or 0.0) + float(offset or 0.0)
    if not total:
        return
    for ln in doc.lines:
        ln.start = round(ln.start + total, 2)
        ln.end = round(ln.end + total, 2)
    doc.instrumental_ranges = [
        [round(a + total, 2), round(b + total, 2)]
        for a, b in doc.instrumental_ranges
    ]


@tool
def parse_lrc(source: str, offset: float = 0, gap_threshold: float = 8.0) -> str:
    """解析 .md 歌词时间文件，输出每行的开始/结束时间、歌词原文与间奏区间。

    参数：
      source        歌词文件引用：资产相对路径或会话临时文件，仅支持 .md
                    （原始 .lrc 文件请先把后缀改为 .md，内容无需改动）
      offset        可选，全局时间偏移（秒），正数延后、负数提前；叠加在 LRC
                    自带 [offset:] 之上。用于修正歌词与音频整体错位。
      gap_threshold 间奏判定阈值（秒）；一句演唱结束到下一句开始的静默空档
                    超过该值即判为间奏。默认 8 秒（通俗歌曲乐句间隙多在 2~7 秒，
                    真前奏/间奏通常 >8 秒）；快歌可下调、慢歌可上调。

    会自动过滤 [ti:]/[ar:] 等元数据标签与「作词/作曲/编曲」等制作信息行，
    只保留实际演唱歌词。返回内容包含一个 ```json 代码块，可供核对与后续分段。
    """
    media, err = _resolve_lrc_source(source)
    if err:
        return err
    try:
        content = _read_text(media["path"])
    except OSError as e:
        return f"错误：歌词文件读取失败：{type(e).__name__}: {e}"
    try:
        gap = float(gap_threshold)
    except (TypeError, ValueError):
        gap = 4.0
    doc = _lrc.parse_lrc_text(content, gap_threshold=gap)
    try:
        _apply_offset(doc, float(offset or 0))
    except (TypeError, ValueError):
        return "错误：offset 必须是数字（秒）。"
    data = _lrc.doc_to_dict(doc)
    lines = []
    title = doc.title or Path(media["ref"]).stem
    lines.append(f"已解析歌词：{title}（共 {len(doc.lines)} 行，"
                 f"间奏 {len(doc.instrumental_ranges)} 段，偏移 {round(doc.offset + float(offset or 0), 2)} 秒）")
    if doc.lines:
        lines.append("首句：%.2fs「%s」  末句：%.2fs「%s」" % (
            doc.lines[0].start, doc.lines[0].text,
            doc.lines[-1].start, doc.lines[-1].text))
    if doc.instrumental_ranges:
        lines.append("间奏区间：" + "；".join(
            f"{a:.2f}s–{b:.2f}s" for a, b in doc.instrumental_ranges))
    lines.append("行级时间：")
    for ln in doc.lines:
        lines.append(f"  {ln.index:>3}. {ln.start:>7.2f}s–{ln.end:>7.2f}s  {ln.text}")
    lines.append("```json")
    lines.append(json.dumps(data, ensure_ascii=False, indent=2))
    lines.append("```")
    return "\n".join(lines)


def _cut_vocal_slice(src, out_path, start, end):
    dur = max(0.1, round(end - start, 2))
    ffmpeg.clip_media(src, out_path, start, dur, audio_codec="pcm_s16le")
    return out_path


@tool
def prepare_mtv_segments(source: str, lrc: str, vocal_source: str = "",
                         min_seconds: float = 2, max_seconds: float = 10,
                         gap_threshold: float = 8, path: str = "") -> str:
    """按 LRC 行边界把歌曲切成本段人声切片，输出 segments.json，供逐段生成 MTV。

    参数：
      source         歌曲原曲音频引用（wav/mp3/m4a/aac）；用于探测总时长与兜底切片
      lrc            歌词时间文件引用（仅支持 .md；原始 .lrc 请先改后缀为 .md）
      vocal_source   可选，已分离的人声音频引用；提供时演唱段切片取自人声，
                     口型锁源更干净；留空则演唱段切片直接取自 source（全混音）
      min_seconds    目标段长下限（秒），默认 2
      max_seconds    目标段长上限（秒），默认 10；单段不得超过模型音频上限（15 秒）
      gap_threshold  间奏判定阈值（秒），默认 8
      path           可选，资产相对目录；传 "." 表示资产根目录；留空 = 写到会话临时
                     目录 mtv_segments/<源>/，随会话清理；需要长期保留时传目录名

    输出：
      <dir>/音频片段/seg_NNN.wav   每段音频切片，段号与 segments.json 一致
                                   （演唱段：人声或原曲；间奏段：原曲伴奏）
      <dir>/分段清单/segments.json 段清单（segment_id / start / end / lyrics /
                                   is_instrumental / vocal_path）

    所有段都会切出音频，间奏段 is_instrumental=true、vocal_path 为原曲伴奏切片；
    模板由设置页当前选中的 MTV 模板决定（内置或用户上传均可）。
    返回正文按段号升序列出清单，
    作为后续逐段 generate_video_references 的唯一顺序依据。
    """
    try:
        mn = float(min_seconds); mx = float(max_seconds); gap = float(gap_threshold)
    except (TypeError, ValueError):
        return "错误：min_seconds / max_seconds / gap_threshold 必须是数字。"
    if not (0 < mn <= mx):
        return "错误：min_seconds 必须 > 0 且 ≤ max_seconds。"
    if mx > 15.0:
        return "错误：max_seconds 不能超过 15 秒（参考音频单段上限）。"
    if gap <= 0:
        return "错误：gap_threshold 必须 > 0。"

    src_media, err = resolve_media_source(source, AUDIO_SUFFIXES, "歌曲音频")
    if err:
        return err
    lrc_media, err = _resolve_lrc_source(lrc)
    if err:
        return err
    vocal_media = None
    if (vocal_source or "").strip():
        vocal_media, err = resolve_media_source(vocal_source, AUDIO_SUFFIXES, "人声音频")
        if err:
            return err

    try:
        content = _read_text(lrc_media["path"])
    except OSError as e:
        return f"错误：歌词文件读取失败：{type(e).__name__}: {e}"
    doc = _lrc.parse_lrc_text(content, gap_threshold=gap)
    if not doc.lines:
        return "错误：歌词文件中没有解析到任何演唱行，请确认 LRC 格式。"

    try:
        audio_duration = ffmpeg.probe_duration(src_media["path"])
    except ffmpeg.FFmpegError as e:
        return f"错误：无法读取歌曲音频时长：{e}"

    out_dir, root, storage, err = _seg_out_dir(src_media, path)
    if err:
        return err
    audio_dir = out_dir / "音频片段"
    manifest_dir = out_dir / "分段清单"
    try:
        if audio_dir.is_dir():
            for stale in audio_dir.glob("seg_*.wav"):
                stale.unlink()
        audio_dir.mkdir(parents=True, exist_ok=True)
        manifest_dir.mkdir(parents=True, exist_ok=True)
        out_dir.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        return f"错误：输出目录创建失败：{e}"

    segments = _lrc.segmentize(doc, audio_duration, min_seconds=mn,
                               max_seconds=mx, gap_threshold=gap)
    cut_source = vocal_media["path"] if vocal_media else src_media["path"]
    manifest = []
    try:
        for seg in segments:
            entry = {
                "segment_id": seg.segment_id,
                "start": seg.start,
                "end": seg.end,
                "duration": round(seg.end - seg.start, 2),
                "lyrics": seg.lyrics,
                "is_instrumental": seg.is_instrumental,
                "vocal_path": "",
                "original_path": "",
                "line_indexes": seg.line_indexes,
            }
            if seg.is_instrumental:
                # 间奏段也切出原曲伴奏，直接走 MTV 模板，避免中途切换模板
                out = audio_dir / f"{seg.segment_id}.wav"
                _cut_vocal_slice(src_media["path"], out, seg.start, seg.end)
                entry["vocal_path"] = asset_paths.rel_posix(root, out)
            else:
                out = audio_dir / f"{seg.segment_id}.wav"
                _cut_vocal_slice(cut_source, out, seg.start, seg.end)
                entry["vocal_path"] = asset_paths.rel_posix(root, out)
                if vocal_media:
                    # 同时保留一段原曲切片，便于后期核对/兜底
                    orig = audio_dir / f"{seg.segment_id}_original.wav"
                    _cut_vocal_slice(src_media["path"], orig, seg.start, seg.end)
                    entry["original_path"] = asset_paths.rel_posix(root, orig)
            manifest.append(entry)
    except ffmpeg.FFmpegError as e:
        return f"错误：音频片段生成失败：{e}"
    except Exception as e:
        return f"错误：分段切片失败：{type(e).__name__}: {e}"

    seg_file = manifest_dir / "segments.json"
    payload = {
        "source": src_media["ref"],
        "vocal_source": vocal_media["ref"] if vocal_media else "",
        "audio_duration": round(audio_duration, 2),
        "min_seconds": mn, "max_seconds": mx, "gap_threshold": gap,
        "segments": manifest,
    }
    try:
        seg_file.write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                            encoding="utf-8")
    except OSError as e:
        return f"错误：segments.json 写入失败：{e}"

    if storage == "asset":
        _flag_file_ops({"tool": "prepare_mtv_segments",
                        "path": asset_paths.rel_posix(root, out_dir)})

    dir_rel = asset_paths.rel_posix(root, out_dir)
    where = (f"输出位置：资产目录 {dir_rel}（已落盘，计入资产）" if storage == "asset"
             else f"输出位置：会话临时目录 {dir_rel}（未写入资产，随会话清理）")
    n_sing = sum(1 for s in manifest if not s["is_instrumental"])
    n_inst = len(manifest) - n_sing
    source_desc = ("隔离人声" if vocal_media else
                   "原曲全混音（未使用人声分离，口型效果可能打折）")
    lines = [
        f"已按 LRC 分段：{lrc}（共 {len(manifest)} 段，演唱 {n_sing} 段 / 间奏 {n_inst} 段，"
        f"音源：{source_desc}）",
        where,
        f"段清单：{asset_paths.rel_posix(root, seg_file)}",
        "逐段生成使用设置页当前选中的 MTV 模板（内置或用户上传均可），并传本段同号 vocal_path；"
        "模板由用户决定，工具不自动切换：",
    ]
    for s in manifest:
        tag = "间奏" if s["is_instrumental"] else "演唱"
        vocal = f"  audio={s['vocal_path']}"
        tpl = "  template=设置页选中模板"
        lines.append(f"  {s['segment_id']} [{tag}] {s['start']:.2f}s–{s['end']:.2f}s"
                     f"（{s['duration']:.2f}s）{tpl}{vocal}  {s['lyrics']}")
    return "\n".join(lines)


MTV_TOOLS = [parse_lrc, prepare_mtv_segments]
