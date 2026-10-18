#!/usr/bin/env python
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
