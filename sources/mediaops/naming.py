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
