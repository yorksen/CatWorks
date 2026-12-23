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
"""记忆召回词表（memory_lexicon）测试。

覆盖 specs/done/长期记忆机制.md 的召回扩展约定：
- 同义短语双向归一、长词优先
- 问法意图按业务场景扩充主题词（天气、知识库、文档审核、图文、图片、视频、
  MTV、超分、日常问答等）
"""

from sources.core import memory_lexicon


# ---------- 同义归一 ----------


def test_synonyms_normalize_both_directions():
    """名字/名叫/昵称 与 姓名、出生日期 与 生日 归一一致。"""
    assert memory_lexicon.normalize("我叫什么名字") == "我叫什么姓名"
    assert memory_lexicon.normalize("用户名叫杨苏") == "用户姓名杨苏"
    assert memory_lexicon.normalize("昵称是小苏") == "姓名是小苏"
    assert memory_lexicon.normalize("出生日期是2月8号") == "生日是2月8号"
    assert memory_lexicon.normalize("主人的生辰") == "主人的生日"


def test_longest_phrase_wins():
    """长词优先，避免「出生日期」被更短短语抢先替换。"""
    assert memory_lexicon.normalize("出生年月") == "生日"
    assert memory_lexicon.normalize("出生日期") == "生日"
    # 「手机号码」整词归一，不会残留「号码」
    assert memory_lexicon.normalize("手机号码") == "联系方式"
    assert memory_lexicon.normalize("手机号") == "联系方式"


def test_normalize_is_idempotent():
    """规范词已是目标词时再归一不变。"""
    once = memory_lexicon.normalize("用户所在城市是杭州，电话是 123")
    assert memory_lexicon.normalize(once) == once


# ---------- 问法意图扩写 ----------


def test_intent_phrases_cover_personal_and_weather():
    """个人信息与天气问法能补充可匹配的主题词。"""
    assert "姓名" in memory_lexicon.expand_query_phrases("我是谁？")
    assert "生日" in memory_lexicon.expand_query_phrases("我的生日是哪天")
    assert "城市" in memory_lexicon.expand_query_phrases("我住哪")
    assert "天气" in memory_lexicon.expand_query_phrases("今天天气怎么样")
    assert "降雨" in memory_lexicon.expand_query_phrases("明天会下雨吗，要带伞吗")
    assert "温度" in memory_lexicon.expand_query_phrases("现在气温多少")


def test_intent_phrases_cover_task_scenarios():
    """知识库、文档审核、图文、图片、视频、MTV、超分、日常问答各有覆盖。"""
    cases = {
        "帮我查文档里的报销标准": "知识库",
        "审核这份合同有没有问题": "文档审核",
        "帮我写一篇公众号推文": "文案撰写",
        "生成图片，海边的橘猫": "图片生成",
        "把这张图换背景": "图片编辑",
        "生成视频，猫咪的一天": "视频生成",
        "给这个视频加字幕": "视频编辑",
        "用这首歌做个音乐视频": "MTV",
        "把这个视频超分到 4K": "超分",
        "你还记得我之前说过什么吗": "记忆",
    }
    for query, expected in cases.items():
        assert expected in memory_lexicon.expand_query_phrases(query), query


def test_intent_expansion_is_case_insensitive_and_deduplicated():
    """英文缩写大小写不敏感，且主题词不重复。"""
    assert memory_lexicon.expand_query_phrases("做个 mv 吧") == ["MTV"]
    assert memory_lexicon.expand_query_phrases("MTV 音乐视频") == ["MTV"]
    assert memory_lexicon.expand_query_phrases("今天天气如何") == ["天气"]


def test_unrelated_query_expands_nothing():
    """无匹配问法时不补词，避免引入无关命中。"""
    assert memory_lexicon.expand_query_phrases("麒麟是什么动物") == []


def test_lexicon_tables_are_well_formed():
    """两张表均为 (短语, 规范词) 二元组、短语非空、无自反项。"""
    for phrase, canonical in memory_lexicon.SYNONYM_PHRASES:
        assert phrase and canonical
        assert phrase != canonical, f"同义表存在无意义自反项：{phrase}"
    for phrase, canonical in memory_lexicon.INTENT_PHRASES:
        assert phrase and canonical
        assert phrase != canonical, f"意图表存在无意义自反项：{phrase}"
