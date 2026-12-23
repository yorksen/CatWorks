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
"""前端跨轮工具轨迹与 retract 事件的结构测试。

覆盖 specs/done/工具调用真实性约束.md 的：
- AC-2 轨迹摘要不再断言「真实执行过」，成功/失败分别标注，标题为系统附注且禁止复述；
- AC-4 前端支持 retract 事件清空已流出的虚假回答。
"""

from pathlib import Path

CORE_JS = Path(__file__).resolve().parents[2] / "static" / "app-core.js"


def _src() -> str:
    return CORE_JS.read_text(encoding="utf-8")


def test_trace_summary_no_unverified_claim():
    src = _src()
    assert "真实执行过，请勿怀疑为编造，也勿重复调用" not in src
    assert "系统附注·上一轮工具结果" in src
    assert "禁止在正文复述本段" in src


def test_trace_summary_marks_success_and_failure():
    src = _src()
    assert "function toolResultFailed" in src
    assert "- 成功 ${ev.tool}" in src
    assert "- 失败 ${ev.tool}" in src
    # 只有拿到 tool_result 才记录，避免把「仅有调用」写成已执行
    assert "pendingInputs[ev.tool]" in src


def test_retract_event_clears_current_block():
    src = _src()
    idx = src.find("case 'retract':")
    assert idx != -1
    seg = src[idx:idx + 400]
    assert "rec.curBlock.textContent = ''" in seg
    assert "rec.streamedText = ''" in seg
