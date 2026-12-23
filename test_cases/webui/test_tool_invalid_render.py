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
"""参数解析失败的工具调用渲染测试（static/app-core.js / app.css）。

覆盖 specs/done/长文档读写不截断.md AC-12：
本地模型输出被截断时，patch_file 等工具的参数不可用、调用不会执行，前端必须
明确提示「未执行」，不能渲染成普通摘要让用户误以为文件已被修改。
"""

from sources.core.paths import STATIC_DIR


def _js() -> str:
    return (STATIC_DIR / "app-core.js").read_text(encoding="utf-8")


def _css() -> str:
    return (STATIC_DIR / "app.css").read_text(encoding="utf-8")


def test_invalid_tool_call_rendered_as_failed():
    js = _js()
    # 后端打标的 invalid 事件与「patch_file 缺 diffs」两种来源都要提示未执行
    assert "ev.invalid" in js
    assert "PATCH_TOOL_NAMES.has(ev.tool) && !!ev.input && !hasPatch" in js
    assert "参数解析失败，未执行" in js
    assert "tool-call-invalid" in js


def test_invalid_tool_call_has_error_style():
    """失败提示用红色，和普通灰色工具摘要行区分。"""
    assert ".tool-call-line.tool-call-invalid" in _css()
