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
"""chat_history.py — 提问历史记录的读写

职责单一：维护 Wiki 工作区下的提问历史 JSON 文件
（去重、最近在前、上限保留）。
"""

import json
from sources.core.paths import BASE

HISTORY_FILE = BASE / "Workspace" / "Wiki" / "query_history.json"
MAX_HISTORY = 30


def load_history() -> list:
    """加载历史提问列表（去重，最近在前）"""
    if not HISTORY_FILE.exists():
        return []
    try:
        data = json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
        if isinstance(data, list):
            return [str(x) for x in data if str(x).strip()]
    except Exception:
        pass
    return []


def save_history(history: list):
    """保存历史提问列表到 JSON 文件"""
    HISTORY_FILE.write_text(json.dumps(history, ensure_ascii=False, indent=2), encoding="utf-8")


def add_history(query: str) -> list:
    """添加一条提问到历史（去重，最近在前，保留最近 MAX_HISTORY 条）"""
    query = query.strip()
    if not query:
        return load_history()
    history = load_history()
    # 去重：移除已有的相同提问
    history = [q for q in history if q != query]
    history.insert(0, query)
    history = history[:MAX_HISTORY]
    save_history(history)
    return history


def delete_history(index: int) -> list:
    """删除指定索引的历史提问，返回更新后的列表"""
    history = load_history()
    if 0 <= index < len(history):
        del history[index]
        save_history(history)
    return history
