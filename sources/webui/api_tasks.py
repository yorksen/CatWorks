"""webui.api_tasks — 任务白板只读查询接口。

GET /api/tasks/active?session_id=<sid>
GET /api/tasks/runs/{run_id}?session_id=<sid>
"""

import re
from urllib.parse import parse_qs

from sources.tasks import board as task_board

_SID_RE = re.compile(r'^[A-Za-z0-9_-]{1,64}$')
_RUN_ROUTE_RE = re.compile(r'^/api/tasks/runs/([A-Za-z0-9_-]{1,64})$')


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
        self._send_json({"ok": True,
                         "task_run": task_board.board_snapshot(board) if board else None})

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
        self._send_json({"ok": True, "task_run": task_board.board_snapshot(board)})
