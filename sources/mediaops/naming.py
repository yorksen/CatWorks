#!/usr/bin/env python
"""naming.py — 子音频/子视频编号命名与自然排序

职责单一：定义全链路唯一的编号规则（seg_NNN）与「按文件名编号升序」
的自然排序算法，供切分、逐段生成、合并、右键菜单共用。

规则：
- 子音频固定命名 seg_001.wav、seg_002.wav…（三位补零，超过 999 自然扩展）；
- 自然排序把文件名切成数字段与非数字段，数字按数值比较（seg_2 < seg_010）；
- 无数字时退化为文件名字典序；排序只看文件名，不看目录。
"""

import re
from pathlib import Path

_DIGIT_SPLIT_RE = re.compile(r"(\d+)")
# 合并输出名去掉末尾编号（如 舞剑_seg_001 / 舞剑_001 / 舞剑-1）
_TRAILING_NUMBER_RE = re.compile(r"(?:[_\-\s]*(?:seg[_\-\s]*)?)\d+$", re.IGNORECASE)


def natural_key(name):
    """返回用于自然排序的元组：数字段按数值，文本段按小写字典序。"""
    text = str(name or "")
    return tuple(int(part) if part.isdigit() else part.lower()
                 for part in _DIGIT_SPLIT_RE.split(text))


def natural_sort(paths):
    """按文件名（不含目录）自然排序，返回新列表。"""
    return sorted(paths, key=lambda p: natural_key(Path(str(p)).name or str(p)))


def seg_filename(index):
    """子音频文件名：1 → seg_001.wav；1000 → seg_1000.wav。"""
    return f"seg_{int(index):03d}.wav"


def stem_without_number(stem):
    """去掉文件名末尾的编号（seg_001 / _001 / -1），用于合并结果命名。"""
    text = str(stem or "")
    stripped = _TRAILING_NUMBER_RE.sub("", text).strip("_- ")
    return stripped or text


def merged_name(first_path, suffix=".mp4"):
    """按首个源文件推导合并结果名：<主题>_合并<suffix>。"""
    return f"{stem_without_number(Path(str(first_path)).stem)}_合并{suffix}"
