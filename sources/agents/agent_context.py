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
"""agent_context.py — agent 请求级上下文（contextvars）

职责单一：存放问答请求生命周期的上下文状态，按请求隔离，
支持多会话并发互不污染：
  - assets_root：当前会话资产目录（文件操作工具据此限定操作范围）
  - session_id ：当前问答所属会话（协同编辑工具据此读写该会话的资产文件）
  - file_ops   ：本次问答成功执行的文件操作列表（随 done 事件下发前端，
                 用于展示「本轮修改了哪些文件」并触发资产刷新）
  - metadata   ：工具执行时收集的元数据（实体、关系图、召回/选用文档）
  - reference_images：本条消息可用的参考图注册表（资产相对路径 / 外部落盘 key / 原名），
                      供 edit_image 解析 references
  - chat_question：普通聊天（非任务模式）中模型通过 ask_user 提出的待答复问题，
                   本轮据此提前收尾并在聊天窗口渲染选项卡片
"""

import contextvars

_ctx_assets_root = contextvars.ContextVar("assets_root", default=None)
_ctx_file_ops = contextvars.ContextVar("file_ops", default=None)
_ctx_metadata = contextvars.ContextVar("metadata", default=None)
# 当前问答所属会话 ID：协同编辑工具据此读写该会话打开的资产文件，避免串会话
_ctx_session_id = contextvars.ContextVar("session_id", default=None)
# 参考图注册表：{"keys": {落盘key: abs}, "names": {原名: abs}, "assets": {rel: abs}}
_ctx_reference_images = contextvars.ContextVar("reference_images", default=None)
# 本轮问答的取消信号：无参可调用对象，返回 True 表示已请求停止。
# 工具内的长轮询循环可主动读取，在轮询间隙尽快退出（事件边界仍由 react_agent 兜底）。
_ctx_should_stop = contextvars.ContextVar("should_stop", default=None)
# 普通聊天的待答复问题：ask_user 工具写入，react_agent 在 pass 结束时读取并下发事件
_ctx_chat_question = contextvars.ContextVar("chat_question", default=None)


def _get_assets_root():
    return _ctx_assets_root.get()


def _set_assets_root(path):
    _ctx_assets_root.set(path)


def _get_session_id():
    return _ctx_session_id.get()


def _set_session_id(session_id):
    _ctx_session_id.set(session_id)


def _reset_file_ops_ctx():
    _ctx_file_ops.set([])


def _flag_file_ops(op=None):
    """记录本轮一次成功的文件操作。

    op 为操作详情 dict（如 {"tool": "create_file", "path": "a.md"}，
    重命名/复制/移动另带 "target"）；缺省时记入空占位，保持
    「本轮是否发生过文件操作」的布尔语义不变。
    """
    lst = _ctx_file_ops.get()
    if lst is None:
        lst = []
        _ctx_file_ops.set(lst)
    lst.append(op if isinstance(op, dict) else {})


def _file_ops_flagged():
    return bool(_ctx_file_ops.get())


def _file_ops_list():
    lst = _ctx_file_ops.get()
    return list(lst) if lst is not None else []


def _reset_metadata_ctx():
    _ctx_metadata.set([])


def _append_metadata(item):
    lst = _ctx_metadata.get()
    if lst is None:
        lst = []
        _ctx_metadata.set(lst)
    lst.append(item)


def _metadata_list():
    lst = _ctx_metadata.get()
    return list(lst) if lst is not None else []


def _set_reference_images(registry):
    """设置本条消息的参考图注册表；传 None 表示清空。"""
    _ctx_reference_images.set(registry or None)


def _get_reference_images():
    """读取参考图注册表，形如 {"keys": {}, "names": {}, "assets": {}}。"""
    return _ctx_reference_images.get() or {}


def _set_should_stop(fn):
    """设置本轮取消信号（传入可调用对象；None 表示不启用取消）。"""
    _ctx_should_stop.set(fn)


def _should_stop():
    """当前轮是否已请求停止；无信号或信号异常一律视为未停止。"""
    fn = _ctx_should_stop.get()
    if not callable(fn):
        return False
    try:
        return bool(fn())
    except Exception:
        return False


def _reset_chat_question():
    """为本轮问答建立待答复问题的可变槽位（每轮开始时调用）。

    工具在子任务/线程里执行，直接写 contextvar 不会回传给调用方；这里放一个
    可变 dict，子任务继承到的是同一个对象，写入即可被本轮收尾逻辑读到。
    """
    slot = {"question": None}
    _ctx_chat_question.set(slot)
    return slot


def _set_chat_question(entry):
    slot = _ctx_chat_question.get()
    if isinstance(slot, dict):
        slot["question"] = entry
    else:
        _ctx_chat_question.set({"question": entry})


def _get_chat_question():
    slot = _ctx_chat_question.get()
    return slot.get("question") if isinstance(slot, dict) else None
