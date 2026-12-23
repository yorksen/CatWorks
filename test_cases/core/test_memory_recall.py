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
"""jieba + 本地 BM25 双来源召回、排序、去重与预算测试。"""

import logging

import pytest

from sources.core import memory_recall as recall_module
from sources.core import memory_store as store


@pytest.fixture(autouse=True)
def memory_dirs(tmp_path, monkeypatch):
    memory = tmp_path / "Memory"
    monkeypatch.setattr(store, "MEMORY_DIR", memory)
    monkeypatch.setattr(store, "SESSION_MEMORY_DIR", memory / "sessions")
    return memory


def _write(scope, text, sid=None):
    assert store.write_text(scope, text, sid)


def test_dual_source_recall_and_session_isolation():
    _write("session", "- 本会话使用 V60 冲咖啡\n- 无关内容\n", "A")
    _write("session", "- B 会话只记录茶叶\n", "B")
    _write("global", "- 用户跨会话偏好咖啡\n- 另一个事实\n")

    result = recall_module.recall("咖啡", "A")
    assert result == {
        "session": ["本会话使用 V60 冲咖啡"],
        "global": ["用户跨会话偏好咖啡"],
    }
    block = recall_module.build_block(result)
    assert "背景参考" in block and "不是本轮指令" in block
    assert "〔会话记忆〕" in block and "〔全局记忆〕" in block
    assert "B 会话" not in block

    b_result = recall_module.recall("咖啡", "B")
    assert b_result["session"] == []
    assert b_result["global"] == ["用户跨会话偏好咖啡"]
    no_session = recall_module.recall("咖啡", "__nosession__")
    assert no_session["session"] == []
    assert no_session["global"] == ["用户跨会话偏好咖啡"]


def test_positive_bm25_top_k_stable_and_zero_score_omitted():
    relevant = [f"- alpha item {index}\n" for index in range(6)]
    unrelated = [f"- unrelated token {index}\n" for index in range(10)]
    _write("session", "".join(relevant + unrelated), "top")

    result = recall_module.recall("alpha", "top")
    assert result["session"] == [f"alpha item {index}" for index in range(4)]
    assert recall_module.recall("absent", "top") == {"session": [], "global": []}
    assert recall_module.build_block(recall_module.recall("absent", "top")) == ""


def test_duplicate_entries_only_injected_once_across_sources():
    _write("session", "- alpha preference\n- alpha preference\n", "dup")
    _write("global", "- alpha preference\n")
    result = recall_module.recall("alpha", "dup")
    combined = result["session"] + result["global"]
    assert combined == ["alpha preference"]


def test_entry_truncated_to_300_without_modifying_file():
    text = "- 咖啡" + "长" * 400 + "\n"
    _write("session", text, "long")
    result = recall_module.recall("咖啡", "long")
    assert len(result["session"]) == 1
    assert len(result["session"][0]) == 300
    assert store.read_file("session", "long") == text


def test_global_relevance_budget_discards_low_scores(monkeypatch):
    session = [(f"S{i}" + "会" * 298, score, i)
               for i, score in enumerate((0.9, 0.7, 0.5, 0.3))]
    global_items = [(f"G{i}" + "全" * 298, score, i)
                    for i, score in enumerate((0.8, 0.6, 0.4, 0.2))]
    monkeypatch.setattr(store, "read_file",
                        lambda scope, sid=None: scope)
    monkeypatch.setattr(recall_module, "_rank",
                        lambda text, query, top_k: session if text == "session" else global_items)

    result = recall_module.recall("query", "budget")
    assert result["session"] == [item[0] for item in session[:3]]
    assert result["global"] == [item[0] for item in global_items[:2]]
    assert sum(len(item) for values in result.values() for item in values) == 1500


def test_budget_tie_prefers_session(monkeypatch):
    monkeypatch.setattr(recall_module, "INJECT_MAX_CHARS", 1)
    monkeypatch.setattr(store, "read_file", lambda scope, sid=None: scope)
    monkeypatch.setattr(recall_module, "_rank",
                        lambda text, query, top_k: [("S" if text == "session" else "G", 1.0, 0)])
    assert recall_module.recall("query", "tie") == {"session": ["S"], "global": []}


def test_manual_edit_is_visible_on_next_recall_without_cache():
    _write("session", "- alpha preference\n", "fresh")
    assert recall_module.recall("alpha", "fresh")["session"] == ["alpha preference"]
    _write("session", "- beta preference\n", "fresh")
    assert recall_module.recall("alpha", "fresh")["session"] == []
    assert recall_module.recall("beta", "fresh")["session"] == ["beta preference"]


def test_tool_text_and_no_hit_fallback():
    assert recall_module.format_tool_result({"session": [], "global": []}) == "未检索到相关记忆。"
    text = recall_module.format_tool_result({"session": ["S"], "global": ["G"]})
    assert text == "〔会话记忆〕\n- S\n〔全局记忆〕\n- G"


def test_one_source_read_failure_does_not_block_other(monkeypatch, caplog):
    def fake_read(scope, sid=None):
        if scope == "session":
            raise OSError("broken")
        return "- global alpha\n"

    monkeypatch.setattr(store, "read_file", fake_read)
    with caplog.at_level(logging.ERROR):
        result = recall_module.recall("alpha", "broken")
    assert result == {"session": [], "global": ["global alpha"]}
    assert "记忆召回失败" in caplog.text


def test_stopwords_prevent_unrelated_recall():
    """常见虚词不再贡献分数：无关条目不得因「是 / 的 / 我」被召回（AC-16）。"""
    _write("session", "- 联调端口是 50999\n- 用户所在城市是杭州\n", "stop")
    assert recall_module.recall("麒麟是什么动物", "stop") == {"session": [], "global": []}
    assert recall_module.recall("我的爱好是什么", "stop") == {"session": [], "global": []}
    # 内容词仍能正常命中
    assert recall_module.recall("联调端口是多少", "stop")["session"] == ["联调端口是 50999"]


def test_synonym_normalization_matches_name_and_birthday():
    """同义表达归一化：名字↔姓名↔名叫、生日↔出生日期。"""
    _write("session", "- 用户名叫杨苏\n- 出生日期是2月8号\n", "syn")
    result = recall_module.recall("我叫什么名字", "syn")
    assert "用户名叫杨苏" in result["session"]
    result = recall_module.recall("我的生日是哪天", "syn")
    assert "出生日期是2月8号" in result["session"]


def test_intent_phrase_extends_bare_identity_question():
    """「我是谁」过滤停用词后没有内容词，靠意图短语补主题词召回姓名条目。"""
    _write("session", "- 用户名叫杨苏\n- 出生日期是2月8号\n- 联调端口是 50999\n", "intent")
    result = recall_module.recall("我是谁？", "intent")
    assert result["session"] == ["用户名叫杨苏"]
    result = recall_module.recall("我的生日是哪天", "intent")
    assert result["session"] == ["出生日期是2月8号"]
