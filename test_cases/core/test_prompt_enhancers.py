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
"""test_prompt_enhancers.py — 提示词增强资源库
（specs/大模型资产文件操作工具.md 相关的工具参考资源）

覆盖行为：
- get_mermaid_syntax 按图型名/别名返回 通用规则 + 对应图型语法 + 自查清单
- topic 为 all / 空 / 全部 时返回全部图型分节
- 未识别图型返回可用图型列表提示
- get_file_ops_guide 返回文件操作工具指南
"""

import pytest

from sources.core import prompt_enhancers as pe


# ---- get_mermaid_syntax：图型与别名 ----

def test_query_by_chinese_name():
    """按中文图型名查询，含通用规则、该图型语法与自查清单。"""
    text = pe.get_mermaid_syntax("类图")
    assert "通用规则" in text
    assert "classDiagram" in text
    assert "输出前自查" in text
    # 不含其他图型分节（分节以【图型名 声明】形式出现；自查清单会列出全部声明名）
    assert "【时序图" not in text
    assert "【流程图" not in text


@pytest.mark.parametrize("alias", ["classdiagram", "class", "UML类图"])
def test_class_diagram_aliases(alias):
    """类图别名（英文小写、缩写、大小写混合）均映射到类图。"""
    assert "classDiagram" in pe.get_mermaid_syntax(alias)


@pytest.mark.parametrize("alias,keyword", [
    ("sequenceDiagram", "sequenceDiagram"),
    ("序列图", "sequenceDiagram"),
    ("状态机", "stateDiagram-v2"),
    ("state", "stateDiagram-v2"),
    ("flowchart", "flowchart"),
    ("泳道", "flowchart"),
    ("ER", "erDiagram"),
    ("实体关系", "erDiagram"),
    ("思维导图", "mindmap"),
    ("甘特图", "gantt"),
])
def test_alias_mapping(alias, keyword):
    """各图型别名映射到正确的语法分节。"""
    assert keyword in pe.get_mermaid_syntax(alias)


def test_query_all_returns_every_section():
    """topic 为 all / 空 / 全部 时返回全部图型分节。"""
    for topic in ("all", "", "全部", None):
        text = pe.get_mermaid_syntax(topic)
        for keyword in ("classDiagram", "sequenceDiagram", "stateDiagram-v2",
                        "flowchart", "erDiagram", "mindmap"):
            assert keyword in text, f"topic={topic!r} 缺少 {keyword}"


def test_unknown_topic_returns_hint():
    """未识别图型返回可用图型列表提示，不抛异常。"""
    text = pe.get_mermaid_syntax("饼状雷达图")
    assert "未识别的图型" in text
    assert "饼状雷达图" in text
    assert "类图" in text


# ---- get_image_ops_guide：生成前先检查已有图片 ----

def test_image_ops_guide_requires_direct_tool_call():
    """指南顶部说明触发规则：画图/改图必须直接调用工具，禁止文字占位。"""
    text = pe.get_image_ops_guide()
    assert "触发规则（必须先执行）" in text
    assert "禁止用文字描述画面" in text
    assert "临时预览" in text
    assert "分别调用" in text


def test_image_ops_guide_checks_existing_before_generate():
    """调用 generate_image 前必须先检查会话临时目录与资产目录，已有则复用、不重复生成。"""
    text = pe.get_image_ops_guide()
    assert "先检查已有图片" in text
    assert "避免重复生成" in text
    assert "list_session_files" in text and "list_directory" in text
    assert "严禁再次调用 `generate_image`" in text
    assert "edit_image" in text  # edit_image 基于已有参考图修改，不受此限


# ---- get_image_ops_guide：参考图上限动态注入、不硬编码 ----

_FORBIDDEN_HARDCODED = (
    "qwen-image 系列 3 张",
    "wan2.7-image-pro 9 张",
    "上限随模型",
    "{ref_limit_hint}",
)


def test_image_ops_guide_no_hardcoded_model_limits():
    """AC-21A：指南文案不得硬编码任何模型名对应的参考图张数，占位符必须被替换。"""
    text = pe.get_image_ops_guide()
    for bad in _FORBIDDEN_HARDCODED:
        assert bad not in text, f"指南残留硬编码文案：{bad!r}"


def test_image_ops_guide_injects_current_limit(monkeypatch):
    """AC-21A：上限数字由 _current_image_ref_limit 动态注入，切换后再次查询得到新值。"""
    monkeypatch.setattr(pe, "_current_image_ref_limit", lambda: 16)
    text = pe.get_image_ops_guide()
    assert "当前图生图参考图上限为 16 张" in text
    assert "不要自行删减" in text

    # 模拟切换到一个上限更小的模型/模板
    monkeypatch.setattr(pe, "_current_image_ref_limit", lambda: 3)
    text2 = pe.get_image_ops_guide()
    assert "当前图生图参考图上限为 3 张" in text2
    assert "16 张" not in text2


def test_image_ops_guide_limit_unknown_fallback(monkeypatch):
    """无法确定上限时回退到通用提示，仍不含硬编码模型名与残留占位符。"""
    monkeypatch.setattr(pe, "_current_image_ref_limit", lambda: None)
    text = pe.get_image_ops_guide()
    assert "参考图上限由当前提供方" in text
    assert "不要自行删减" in text
    for bad in _FORBIDDEN_HARDCODED:
        assert bad not in text


# ---- get_file_ops_guide ----

def test_file_ops_guide_covers_core_tools():
    """文件操作指南覆盖核心工具名。"""
    guide = pe.get_file_ops_guide()
    for tool in ("create_file", "write_file_content", "read_file",
                 "save_asset_file", "list_unsaved_files"):
        assert tool in guide


def test_file_ops_guide_documents_patch_file_fields():
    """批量编辑指南给出各 op 字段与字符级插入语义。"""
    guide = pe.get_file_ops_guide()
    for token in ("patch_file", "insert_after", "insert_before",
                  "replace_lines", "anchor", "content", "start", "end",
                  "JSON", "从后往前", "字符"):
        assert token in guide
