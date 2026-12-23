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
"""clarify.py — 普通聊天（非任务模式）的结构化提问工具。

任务模式沿用 sources/tasks/controller.py 的 ask_user（写入任务白板、进入
waiting_for_user）。普通聊天没有任务白板，由本模块提供同名工具：问题写入请求级
上下文，react_agent 在本轮收尾时下发 chat_question 事件，聊天窗口据此渲染
带选项按钮的确认卡片；用户点选或输入答复后作为下一条用户消息继续对话。
"""

from langchain_core.tools import tool

from sources.agents.agent_context import _get_chat_question, _set_chat_question
from sources.tasks import question as question_mod


@tool
def ask_user(question_type: str, question: str, options: list = None,
             allow_free_text: bool = True) -> str:
    """需要用户做决定或补充信息时，提出一个结构化问题并结束本轮，等待用户答复。

    适用场景：在若干方案中让用户选择、需要用户回答「是/否」、或缺少只有用户
    才能提供的信息。让用户点按钮比在正文里罗列选项更清楚。

    question_type：
      - "yes_no"：是否继续/是否执行，固定「是 / 否」；
      - "choice"：在 2-6 个方案中选择，options 传方案文本数组；
      - "open"：需要用户补充文字，无可枚举选项。
    question：给用户看的完整问题，不超过 200 字。
    一次只允许一个待答复问题；调用后本轮立即结束。
    不要用它询问可以通过工具或已有信息自行确认的事情。
    """
    if _get_chat_question() is not None:
        return "错误：本轮已提出待答复的问题，请等待用户答复"
    if question_type == "choice" and isinstance(options, str):
        options = options.replace("，", ",").replace("、", ",").split(",")
    entry, err = question_mod.normalize_question(
        question_type, question, options, allow_free_text=allow_free_text)
    if entry is None:
        return "错误：" + err
    entry["source"] = "tool"
    _set_chat_question(entry)
    return "已向用户提出该问题，本轮到此结束；等待用户答复后再继续。"


CHAT_ASK_TOOL = ask_user
