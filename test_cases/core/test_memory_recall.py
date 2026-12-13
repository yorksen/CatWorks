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
