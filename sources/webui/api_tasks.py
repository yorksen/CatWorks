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
"""webui.api_tasks — 任务白板查询与手动清理接口。

GET /api/tasks/active?session_id=<sid>
GET /api/tasks/runs/{run_id}?session_id=<sid>
DELETE /api/tasks/active/tasks/{step_id}?session_id=<sid>
"""

import re
from urllib.parse import parse_qs

from sources.tasks import board as task_board

_SID_RE = re.compile(r'^[A-Za-z0-9_-]{1,64}$')
_RUN_ROUTE_RE = re.compile(r'^/api/tasks/runs/([A-Za-z0-9_-]{1,64})$')
_DELETE_TASK_ROUTE_RE = re.compile(r'^/api/tasks/active/tasks/([A-Za-z0-9_-]{1,64})$')


class TasksApiMixin:
    def _route_get_tasks(self, path):
        if path == "/api/tasks/active":
            self._tasks_active()
            return True
        m = _RUN_ROUTE_RE.match(path)
        if m:
            self._tasks_run(m.group(1))
            return True
        if path.startswith("/api/tasks/"):
            self._send_json({"ok": False, "error": "未知的任务接口"}, 404)
            return True
        return False

    def _route_delete_tasks(self, path):
        m = _DELETE_TASK_ROUTE_RE.match(path)
        if not m:
            return False
        self._tasks_delete(m.group(1))
        return True

    def _query_param(self, name):
        qs = self.path.split("?", 1)[1] if "?" in self.path else ""
        return (parse_qs(qs).get(name) or [""])[0]

    def _tasks_active(self):
        sid = self._query_param("session_id")
        if not sid or not _SID_RE.match(sid):
            self._send_json({"ok": False, "error": "缺少或非法的 session_id"}, 400)
            return
        try:
            board = task_board.find_active_run(sid)
        except task_board.BoardError as e:
            self._send_json({"ok": False, "error": str(e)}, 500)
            return
        self._send_json({"ok": True, "task_run": self._visible_run(board)})

    def _tasks_run(self, run_id):
        sid = self._query_param("session_id")
        if not sid or not _SID_RE.match(sid):
            self._send_json({"ok": False, "error": "缺少或非法的 session_id"}, 400)
            return
        try:
            board = task_board.load_board(sid, run_id)
        except task_board.BoardError as e:
            self._send_json({"ok": False, "error": str(e)}, 500)
            return
        if board is None:
            self._send_json({"ok": False, "error": "任务运行不存在"}, 404)
            return
        self._send_json({"ok": True, "task_run": self._visible_run(board)})

    @staticmethod
    def _visible_run(board):
        """展示快照：用户已手动删除的任务不再下发；全部删除时返回 None 让列表清空。"""
        if not board:
            return None
        snap = task_board.visible_snapshot(board)
        return snap if snap.get("tasks") else None

    def _tasks_delete(self, step_id):
        """手动删除一条已终态任务（清空任务列表用）；执行中/待执行任务拒绝删除。"""
        sid = self._query_param("session_id")
        if not sid or not _SID_RE.match(sid):
            self._send_json({"ok": False, "error": "缺少或非法的 session_id"}, 400)
            return
        try:
            board = task_board.find_active_run(sid)
        except task_board.BoardError as e:
            self._send_json({"ok": False, "error": str(e)}, 500)
            return
        if not board:
            self._send_json({"ok": False, "error": "任务运行不存在"}, 404)
            return
        if task_board.run_is_active(board):
            self._send_json({"ok": False, "error": "任务正在执行，暂不能删除"}, 409)
            return
        task = task_board.task_by_id(board, step_id)
        if task is None:
            self._send_json({"ok": False, "error": "任务不存在"}, 404)
            return
        if task.get("status") not in task_board.DISMISSIBLE_STATUSES:
            self._send_json({"ok": False, "error": "执行中或待执行的任务不能删除"}, 409)
            return
        task_board.dismiss_task(board, step_id)
        try:
            task_board.save_board(board, sid)
        except Exception:
            self._send_json({"ok": False, "error": "保存任务白板失败"}, 500)
            return
        self._send_json({"ok": True, "task_run": self._visible_run(board)})
