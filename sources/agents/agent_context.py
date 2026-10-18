#!/usr/bin/env python
"""agent_context.py — agent 请求级上下文（contextvars）

职责单一：存放问答请求生命周期的上下文状态，按请求隔离，
支持多会话并发互不污染：
  - assets_root：当前会话资产目录（文件操作工具据此限定操作范围）
  - session_id ：当前问答所属会话（协同编辑工具据此读写该会话的资产文件）
  - file_ops   ：本次问答是否调用过文件工具（流式结束后用于触发资产刷新）
  - metadata   ：工具执行时收集的元数据（实体、关系图、召回/选用文档）
"""

import contextvars

_ctx_assets_root = contextvars.ContextVar("assets_root", default=None)
_ctx_file_ops = contextvars.ContextVar("file_ops", default=False)
_ctx_metadata = contextvars.ContextVar("metadata", default=None)
# 当前问答所属会话 ID：协同编辑工具据此读写该会话打开的资产文件，避免串会话
_ctx_session_id = contextvars.ContextVar("session_id", default=None)


def _get_assets_root():
    return _ctx_assets_root.get()


def _set_assets_root(path):
    _ctx_assets_root.set(path)


def _get_session_id():
    return _ctx_session_id.get()


def _set_session_id(session_id):
    _ctx_session_id.set(session_id)


def _reset_file_ops_ctx():
    _ctx_file_ops.set(False)


def _flag_file_ops():
    _ctx_file_ops.set(True)


def _file_ops_flagged():
    return _ctx_file_ops.get()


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
