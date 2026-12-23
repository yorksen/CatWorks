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
"""test_chat_history.py — 提问历史记录（specs/提问历史记录.md）

覆盖验收标准：
- 提问成功后问题出现在历史顶部（add_history 最新在前并持久化）
- 重复提问同一文本只保留一条且位于顶部（先移除旧条目再插入队首）
- 历史超过 30 条时最旧条目被丢弃（MAX_HISTORY 裁剪）
- 删除后刷新（重新加载）该条不再出现（delete_history 持久化）
- 历史文件损坏（非法 JSON）时返回空列表、不影响问答主流程

纯前端条目（历史面板渲染、点击回填发送、x 按钮阻止冒泡）不在 pytest 覆盖范围。
"""

import json

import pytest

from sources.core import chat_history


@pytest.fixture()
def history_module(tmp_path, monkeypatch):
    """把历史文件重定向到临时目录，避免读写真实 Workspace。"""
    wiki = tmp_path / "Wiki"
    wiki.mkdir(parents=True)
    monkeypatch.setattr(chat_history, "HISTORY_FILE", wiki / "query_history.json")
    return chat_history


# ---- 加载 ----

def test_load_returns_empty_when_file_missing(history_module):
    """历史文件不存在时返回空列表。"""
    assert history_module.load_history() == []


def test_load_returns_empty_on_corrupted_json(history_module):
    """历史文件损坏（非法 JSON）时返回空列表，不影响主流程。"""
    history_module.HISTORY_FILE.write_text("{这不是合法JSON", encoding="utf-8")
    assert history_module.load_history() == []


def test_load_returns_empty_on_non_list_json(history_module):
    """历史文件内容不是 JSON 数组时返回空列表。"""
    history_module.HISTORY_FILE.write_text('{"a": 1}', encoding="utf-8")
    assert history_module.load_history() == []


def test_load_filters_blank_entries_and_coerces_str(history_module):
    """加载时过滤空白条目，非字符串条目转为字符串。"""
    history_module.HISTORY_FILE.write_text(
        json.dumps(["  ", "问题一", "", 123], ensure_ascii=False), encoding="utf-8")
    assert history_module.load_history() == ["问题一", "123"]


# ---- 追加（最新在前 / 去重 / 容量裁剪）----

def test_add_inserts_at_front(history_module):
    """新提问插入队首，最新问题在最前。"""
    history_module.add_history("问题一")
    history = history_module.add_history("问题二")
    assert history == ["问题二", "问题一"]


def test_add_persists_to_file(history_module):
    """追加后写入磁盘，重新加载结果一致（提问成功后出现在历史面板顶部）。"""
    history_module.add_history("问题一")
    assert history_module.load_history() == ["问题一"]
    data = json.loads(history_module.HISTORY_FILE.read_text(encoding="utf-8"))
    assert data == ["问题一"]


def test_add_deduplicates_and_moves_to_top(history_module):
    """重复提问同一文本只保留一条且位于顶部。"""
    history_module.add_history("问题一")
    history_module.add_history("问题二")
    history = history_module.add_history("问题一")
    assert history == ["问题一", "问题二"]
    assert history_module.load_history().count("问题一") == 1


def test_add_ignores_blank_query(history_module):
    """空白问题不写入历史，仅返回当前列表。"""
    history_module.add_history("问题一")
    assert history_module.add_history("   ") == ["问题一"]
    assert history_module.add_history("") == ["问题一"]
    assert history_module.load_history() == ["问题一"]


def test_add_strips_whitespace(history_module):
    """问题文本首尾空白被去除后再入库。"""
    history = history_module.add_history("  问题一  \n")
    assert history == ["问题一"]


def test_add_truncates_to_max_history(history_module):
    """历史超过 30 条时最旧条目被丢弃，最新条目保留在顶部。"""
    for i in range(history_module.MAX_HISTORY + 5):
        history_module.add_history(f"问题{i}")
    history = history_module.load_history()
    assert len(history) == history_module.MAX_HISTORY
    assert history[0] == f"问题{history_module.MAX_HISTORY + 4}"
    # 最旧的 5 条已被丢弃
    for i in range(5):
        assert f"问题{i}" not in history


# ---- 删除 ----

def test_delete_removes_by_index_and_persists(history_module):
    """按数组下标删除单条，删除后重新加载该条不再出现。"""
    history_module.add_history("问题一")
    history_module.add_history("问题二")
    history_module.add_history("问题三")
    history = history_module.delete_history(1)
    assert history == ["问题三", "问题一"]
    # 模拟刷新页面（重开应用）：重新加载后该条不再出现
    assert history_module.load_history() == ["问题三", "问题一"]


def test_delete_out_of_range_keeps_list(history_module):
    """越界索引（负数 / 超界）不改动历史。"""
    history_module.add_history("问题一")
    assert history_module.delete_history(-1) == ["问题一"]
    assert history_module.delete_history(99) == ["问题一"]
    assert history_module.load_history() == ["问题一"]


def test_delete_on_empty_history_is_noop(history_module):
    """空历史上删除任何索引均为空操作。"""
    assert history_module.delete_history(0) == []
    assert not history_module.HISTORY_FILE.exists()
