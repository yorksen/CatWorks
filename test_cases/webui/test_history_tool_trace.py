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
"""跨轮历史携带工具轨迹（specs/done/真实图片搜索与百科配图.md）。

前端历史上只保存 role/content，模型在下一轮无法确认上一轮是否调用过
search_images / generate_image，会把真实引用误判为编造并重复搜索。
这里校验工具轨迹摘要的生成与两处历史写入点。
"""

from sources.core.paths import STATIC_DIR


def _read(name: str) -> str:
    return (STATIC_DIR / name).read_text(encoding="utf-8")


def test_tool_trace_summary_built_from_events():
    js = _read("app-core.js")
    assert "function toolTraceSummary(events)" in js
    assert "[系统附注·上一轮工具结果" in js
    # 只保留可复用的图片引用/资产路径，避免历史膨胀
    assert "TRACE_MAX_CHARS" in js
    assert "includes('![')" in js


def test_completed_turn_history_appends_trace_as_system_message():
    js = _read("app-core.js")
    # 轨迹独立成 system 条目，绝不能拼进 assistant 正文（否则模型会照抄成回答格式）
    assert "const trace = toolTraceSummary(rec.events);" in js
    assert "rec.hist.push({role: 'system', content: trace})" in js
    assert "rec.ansRaw.trim() + toolTraceSummary" not in js


def test_restored_session_history_appends_trace_as_system_message():
    js = _read("sessions.js")
    assert "toolTraceSummary(m.events)" in js
    assert "out.push({role: 'system', content: trace})" in js
    # 重建时 assistant 正文只保留原文，不再拼接轨迹
    assert "m.content + (typeof toolTraceSummary" not in js
