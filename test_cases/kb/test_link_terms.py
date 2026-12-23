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
"""test_link_terms.py — 术语链接（sources.kb.link_terms）单元测试

覆盖 specs/索引库与向量库构建.md 的验收标准：
- 正文中的术语被 [[ ]] 包裹；已有链接不重复包裹
- 长术语优先于其子串被链接（如「机器学习」优先于「学习」）
- ASCII 词要求词边界（APP 不误匹配 Apple）
- [[[X]]] 被修正为 [[X]]，死链还原为纯文本
- 孤儿术语文件（source 中无链接指向）被清理
- 间隔符归一化（·/・‧/空格）与文件名 _→/ 变体的兼容匹配
- 代码块与图片语法内的同名文本不被链接
"""

import pytest

from sources.kb import link_terms


# ---- build_pattern / link_text：术语包裹与匹配优先级 ----

def test_link_text_wraps_terms():
    pattern = link_terms.build_pattern({"机器学习"})
    new_text, n = link_terms.link_text("机器学习是方法", pattern, {"机器学习"})
    assert new_text == "[[机器学习]]是方法"
    assert n == 1


def test_link_text_longest_first():
    """长术语优先于其子串被链接。"""
    terms = {"机器学习", "学习"}
    pattern = link_terms.build_pattern(terms)
    new_text, n = link_terms.link_text("机器学习与学习方法", pattern, terms)
    assert new_text == "[[机器学习]]与[[学习]]方法"
    assert n == 2


def test_link_text_ascii_word_boundary():
    """纯 ASCII 词要求词边界：Apple 内部的 APP 不被误裹。"""
    terms = {"APP"}
    pattern = link_terms.build_pattern(terms)
    new_text, n = link_terms.link_text("Apple 与 APP 的区别", pattern, terms)
    assert new_text == "Apple 与 [[APP]] 的区别"
    assert n == 1


def test_link_text_preserves_existing_links():
    """已有 [[...]] 链接原样保留，不二次包裹。"""
    terms = {"机器学习", "学习"}
    pattern = link_terms.build_pattern(terms)
    new_text, n = link_terms.link_text("[[机器学习]]与学习", pattern, terms)
    assert new_text == "[[机器学习]]与[[学习]]"
    assert n == 1


def test_link_text_dot_space_normalization():
    """间隔符归一化：术语「蒂姆·库克」可命中原文「蒂姆 库克」（保留原文写法）。"""
    terms = {"蒂姆·库克"}
    pattern = link_terms.build_pattern(terms)
    new_text, n = link_terms.link_text("蒂姆 库克 访华", pattern, terms)
    assert new_text == "[[蒂姆 库克]] 访华"
    assert n == 1


def test_link_text_underscore_slash_variant():
    """文件名清洗把 / 换成 _：术语文件「1_8决赛」应能链接原文「1/8决赛」。"""
    terms = {"1_8决赛"}
    pattern = link_terms.build_pattern(terms)
    new_text, n = link_terms.link_text("进入1/8决赛阶段", pattern, terms)
    assert new_text == "进入[[1/8决赛]]阶段"
    assert n == 1


# ---- 代码块 / 图片语法内的文本不应被链接 ----

def test_link_text_skips_code_block():
    terms = {"机器学习"}
    pattern = link_terms.build_pattern(terms)
    text = "```\n机器学习\n```"
    new_text, n = link_terms.link_text(text, pattern, terms)
    assert new_text == text
    assert n == 0


def test_link_text_skips_image_syntax():
    terms = {"结构图"}
    pattern = link_terms.build_pattern(terms)
    text = "![结构图](../images/a/image_1.png)"
    new_text, n = link_terms.link_text(text, pattern, terms)
    assert new_text == text
    assert n == 0


# ---- expand_brackets：已有短链接扩展为更长术语 ----

def test_expand_brackets_extends_across_bracket():
    """2023年[[云栖大会]] 命中更长术语「2023年云栖大会」时扩括号覆盖。"""
    text, n = link_terms.expand_brackets("2023年[[云栖大会]]召开", {"2023年云栖大会"})
    assert text == "[[2023年云栖大会]]召开"
    assert n == 1


def test_expand_brackets_no_match_keeps_text():
    text, n = link_terms.expand_brackets("2023年[[云栖大会]]召开", {"别的术语"})
    assert text == "2023年[[云栖大会]]召开"
    assert n == 0


def test_expand_brackets_dot_space_canonical():
    """跨括号扩展按间隔符归一化匹配，括号内重写为规范术语名。"""
    text, n = link_terms.expand_brackets("蒂姆·[[库克]]访华", {"蒂姆 库克"})
    assert text == "[[蒂姆 库克]]访华"
    assert n == 1


# ---- collect_terms：从 entity/concept 目录收集术语 stem ----

def test_collect_terms(tmp_path, monkeypatch):
    entity = tmp_path / "entity"
    concept = tmp_path / "concept"
    entity.mkdir()
    concept.mkdir()
    (entity / "华为.md").write_text("", encoding="utf-8")
    (concept / "云栖大会.md").write_text("", encoding="utf-8")
    monkeypatch.setattr(link_terms, "ENTITY_DIR", entity)
    monkeypatch.setattr(link_terms, "CONCEPT_DIR", concept)
    assert link_terms.collect_terms() == {"华为", "云栖大会"}


def test_collect_terms_missing_dirs(tmp_path, monkeypatch):
    monkeypatch.setattr(link_terms, "ENTITY_DIR", tmp_path / "无此目录")
    monkeypatch.setattr(link_terms, "CONCEPT_DIR", tmp_path / "也无此目录")
    assert link_terms.collect_terms() == set()


# ---- cleanup_dead_links：[[[X]]] 修复与死链还原 ----

def _make_term_dirs(tmp_path, monkeypatch, entities=(), concepts=()):
    entity = tmp_path / "entity"
    concept = tmp_path / "concept"
    entity.mkdir()
    concept.mkdir()
    for name in entities:
        (entity / f"{name}.md").write_text("", encoding="utf-8")
    for name in concepts:
        (concept / f"{name}.md").write_text("", encoding="utf-8")
    monkeypatch.setattr(link_terms, "ENTITY_DIR", entity)
    monkeypatch.setattr(link_terms, "CONCEPT_DIR", concept)
    return entity, concept


def test_cleanup_dead_links_restores_and_fixes_nested(tmp_path, monkeypatch):
    """[[[X]]] 修正为 [[X]]；无对应术语文件的 [[X]] 还原为纯文本。"""
    _make_term_dirs(tmp_path, monkeypatch, entities=["华为"])
    md = tmp_path / "a.md"
    md.write_text("[[华为]]和[[不存在术语]]以及[[[小米]]]", encoding="utf-8")

    n_dead, dead_terms, n_nested = link_terms.cleanup_dead_links([md])

    assert md.read_text(encoding="utf-8") == "[[华为]]和不存在术语以及小米"
    assert n_dead == 2                     # 不存在术语 + 修复嵌套后的小米（同为死链）
    assert sorted(dead_terms) == ["不存在术语", "小米"]
    assert n_nested == 1


def test_cleanup_dead_links_underscore_variant_valid(tmp_path, monkeypatch):
    """术语文件「纽约_新泽西」使 [[纽约/新泽西]] 成为活链，不被还原。"""
    _make_term_dirs(tmp_path, monkeypatch, entities=["纽约_新泽西"])
    md = tmp_path / "a.md"
    md.write_text("举办地是[[纽约/新泽西]]", encoding="utf-8")

    n_dead, dead_terms, n_nested = link_terms.cleanup_dead_links([md])

    assert md.read_text(encoding="utf-8") == "举办地是[[纽约/新泽西]]"
    assert n_dead == 0 and dead_terms == [] and n_nested == 0


# ---- cleanup_orphans：无链接指向的孤儿术语文件被删除 ----

def test_cleanup_orphans_removes_unlinked(tmp_path, monkeypatch):
    entity, concept = _make_term_dirs(
        tmp_path, monkeypatch, entities=["华为", "孤立术语"], concepts=["云栖大会"])
    md = tmp_path / "a.md"
    md.write_text("提到[[华为]]与[[云栖大会]]", encoding="utf-8")

    n_links, n_removed, removed = link_terms.cleanup_orphans([md])

    assert n_links == 2
    assert n_removed == 1
    assert removed == ["孤立术语"]
    assert (entity / "华为.md").exists()
    assert not (entity / "孤立术语.md").exists()
    assert (concept / "云栖大会.md").exists()
