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
"""记忆编辑保存时的 LLM 整理及原文降级测试（AC-32/33）。"""

import pytest

from sources.core import memory_formatter as formatter
from sources.core import prompts


def test_format_success_uses_single_timeout_call_and_returns_formatted(monkeypatch):
    calls = []

    def fake_llm(messages, **kwargs):
        calls.append((messages, kwargs))
        return "  # 会话记忆\n\n## 其他\n- 保留事实\n  "

    monkeypatch.setattr(formatter.app_core, "call_llm", fake_llm)
    original = "散文：保留事实\n- 保留事实\n"
    result, formatted = formatter.format_memory(original, "session")
    assert formatted is True
    assert result == "# 会话记忆\n\n## 其他\n- 保留事实"
    assert len(calls) == 1
    messages, kwargs = calls[0]
    assert kwargs == {"attempts": 1, "timeout": formatter.FORMAT_TIMEOUT}
    assert messages[0]["content"] == prompts.MEMORY_FORMAT_SYSTEM
    assert original in messages[1]["content"]
    assert "会话记忆" in messages[1]["content"]


@pytest.mark.parametrize("response", [None, "", "   \n", RuntimeError("boom"), TimeoutError("timeout")])
def test_format_failure_or_empty_never_blocks_original_save(monkeypatch, response):
    def fake_llm(*args, **kwargs):
        if isinstance(response, Exception):
            raise response
        return response

    monkeypatch.setattr(formatter.app_core, "call_llm", fake_llm)
    original = "缺小节的原样文本\n- 原有条目\n"
    assert formatter.format_memory(original, "global") == (original, False)


def test_format_prompt_constrains_facts_and_global_scope(monkeypatch):
    seen = []

    def fake_llm(messages, **kwargs):
        seen.append(messages)
        return None

    monkeypatch.setattr(formatter.app_core, "call_llm", fake_llm)
    original = "唯一事实"
    assert formatter.format_memory(original, "global") == (original, False)
    system = seen[0][0]["content"]
    assert "不得新增事实" in system
    assert "不得删除有信息量的内容" in system
    assert "不得改变条目语义" in system
    assert "只输出整理后的 Markdown 全文" in system
    assert "全局记忆" in seen[0][1]["content"]
    assert len(seen) == 1  # 整理写回不会递归触发另一次整理。
