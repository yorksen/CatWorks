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
"""任务确认问题：归类、精简、选项生成与答复校验（AC-1 至 AC-4）。"""

from sources.tasks import question as q


def test_yes_no_options_are_fixed():
    entry, err = q.normalize_question("yes_no", "是否继续生成第二张图？",
                                      options=["随便传的"])
    assert err == ""
    assert [o["id"] for o in entry["options"]] == ["yes", "no"]
    assert [o["label"] for o in entry["options"]] == ["是", "否"]
    assert entry["title"]
    assert entry["allow_free_text"] is True


def test_choice_dedupes_and_truncates():
    entry, err = q.normalize_question(
        "choice", "请选择一个方案",
        options=["方案甲", "方案甲", "  ", "方案乙", "方案丙"])
    assert err == ""
    assert [o["id"] for o in entry["options"]] == ["a", "b", "c"]
    assert [o["label"] for o in entry["options"]] == ["方案甲", "方案乙", "方案丙"]


def test_choice_requires_two_to_six_options():
    entry, err = q.normalize_question("choice", "选哪个", options=["只有一个"])
    assert entry is None and "选项" in err
    entry, err = q.normalize_question(
        "choice", "选哪个", options=["1", "2", "3", "4", "5", "6", "7"])
    assert entry is None and "选项" in err


def test_open_ignores_options_and_forces_free_text():
    entry, err = q.normalize_question("open", "请补充文件路径", options=["a", "b"],
                                      allow_free_text=False)
    assert err == ""
    assert entry["options"] == []
    assert entry["allow_free_text"] is True


def test_invalid_type_and_empty_question_rejected():
    assert q.normalize_question("unknown", "问")[0] is None
    assert q.normalize_question("yes_no", "   ")[0] is None


def test_long_question_is_truncated_but_summary_keeps_semantics():
    text = "是否继续" + "很长的说明" * 100
    entry, err = q.normalize_question("yes_no", text)
    assert err == ""
    assert entry["title"].endswith("…")
    assert len(entry["title"]) <= q.MAX_TITLE_CHARS + 1
    assert entry["summary"].endswith("…")
    assert len(entry["summary"]) <= q.MAX_QUESTION_CHARS + 1


def test_detect_yes_no_choice_and_open():
    assert q.detect_question("任务需要确认：是否继续执行下一步？")["question_type"] == "yes_no"
    d = q.detect_question("请选择：方案A 还是 方案B")
    assert d["question_type"] == "choice"
    assert d["options"] == ["A", "B"]
    d = q.detect_question("请确认文件保存路径")
    assert d["question_type"] == "open"
    assert q.detect_question("任务已经全部完成，结果如下。") is None
    # 普通回答里以问号结尾的句子不误判为等待确认
    assert q.detect_question("这是为什么呢？") is None
    assert q.detect_question("") is None


def test_validate_answer_for_options_and_free_text():
    entry, _ = q.normalize_question("yes_no", "是否继续")
    answer, err = q.validate_answer(entry, option_id="yes")
    assert err == "" and answer["answer"] == "是"
    assert q.validate_answer(entry, option_id="x")[0] is None
    answer, err = q.validate_answer(entry, text="先不要继续")
    assert err == "" and answer["option_id"] == "" and answer["answer"] == "先不要继续"
    assert q.validate_answer(entry)[0] is None


def test_validate_open_requires_text():
    entry, _ = q.normalize_question("open", "请补充说明")
    assert q.validate_answer(entry, text="")[0] is None
    answer, err = q.validate_answer(entry, text="补充内容")
    assert err == "" and answer["text"] == "补充内容"


def test_question_event_strips_internal_fields():
    entry, _ = q.normalize_question("yes_no", "是否继续")
    ev = q.question_event(entry)
    assert ev["question_type"] == "yes_no"
    assert "asked_at" not in ev
    assert "ai_decision" not in ev
