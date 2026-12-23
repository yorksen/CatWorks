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
"""工具中文名映射（static/app-core.js `TOOL_LABELS`）测试。

覆盖 specs/问答与流式输出.md 的验收标准：
- 所有注册给大模型的工具都应有中文显示名（未映射者前端会回退显示英文工具名）；
- 三类读取工具需区分显示：读取外部文件 / 读取知识库文件 / 读取资产文件。
"""

import re

from sources.core.paths import STATIC_DIR
from sources.agents import react_agent


def _tool_labels():
    """解析 app-core.js 中的 TOOL_LABELS 映射为 {工具名: 中文名}。"""
    src = (STATIC_DIR / "app-core.js").read_text(encoding="utf-8")
    m = re.search(r"const TOOL_LABELS = \{(.*?)\};", src, re.S)
    assert m, "app-core.js 中未找到 TOOL_LABELS 映射"
    return dict(re.findall(r"([A-Za-z_][\w]*)\s*:\s*'([^']*)'", m.group(1)))


def _registered_tool_names():
    """agent 实际会注册给大模型的全部工具名（含任务模式工具与按配置动态构造的联网搜索）。"""
    names = {t.name for t in react_agent.TOOLS}
    names |= {t.name for t in react_agent.TASK_TOOLS}  # 任务模式额外注册的工具
    names.add("tavily_search")  # 配置 Tavily Key 后才注册，但显示名应始终存在
    return names


def test_all_registered_tools_have_label():
    labels = _tool_labels()
    missing = sorted(n for n in _registered_tool_names() if n not in labels)
    assert not missing, f"以下工具缺少中文显示名：{missing}"


def test_task_mode_tools_have_chinese_labels():
    """任务模式页签里的工具也要中文名，不能裸露 write_todos / ask_user。"""
    labels = _tool_labels()
    assert labels.get("write_todos") == "更新任务清单"
    assert labels.get("ask_user") == "向用户提问"
    for name in ("write_todos", "ask_user"):
        assert re.search(r"[\u4e00-\u9fff]", labels[name])


def test_read_tools_have_distinct_labels():
    labels = _tool_labels()
    assert labels.get("read_file") == "读取资产文件"
    assert labels.get("read_ext_file") == "读取外部文件"
    assert labels.get("read_kb_file") == "读取知识库文件"
    # 三类读取必须互不相同，避免用户无法区分来源
    assert len({labels["read_file"], labels["read_ext_file"], labels["read_kb_file"]}) == 3
