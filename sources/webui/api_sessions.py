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
"""webui.api_sessions — 会话 / 历史 / 布局 / UI 偏好路由。"""

import json
import os

from urllib.parse import parse_qs, unquote, urlparse

from sources.core import chat_history
from sources.core import editor_state
from sources.core.paths import BASE

from . import session_transfer
from .sessions import (
    create_session, delete_session, get_session, get_session_meta, list_sessions,
    mark_missing_session_media, read_session_log, rename_session,
)
from .uiprefs import (
    load_session_prefs, save_last_session_id, save_session_prefs,
)


def _query_one(raw_path, key):
    """从请求路径的查询串中取单个参数值。"""
    try:
        vals = parse_qs(urlparse(raw_path).query).get(key) or [""]
        return vals[0]
    except Exception:
        return ""


class SessionsApiMixin:
    def _route_get_sessions(self, path):
        """GET /api/history | /api/layout | /api/scroll | /api/sessions[/<sid>[/log]]"""
        if path == "/api/history":
            self._send_json({"history": chat_history.load_history()})
        elif path == "/api/layout":
            # 布局持久化（边栏宽度、聊天输入框高度）
            layout_file = BASE / "Workspace" / "layout.json"
            if not layout_file.exists():
                self._send_json({})
            else:
                try:
                    self._send_json(json.loads(layout_file.read_text("utf-8")))
                except Exception:
                    self._send_json({})
        elif path == "/api/scroll":
            # 会话滚动位置持久化（sid -> 位置记录），兼容 .app 打包后 WKWebView 无 localStorage
            scroll_file = BASE / "Workspace" / "scroll_pos.json"
            if not scroll_file.exists():
                self._send_json({})
            else:
                try:
                    self._send_json(json.loads(scroll_file.read_text("utf-8")))
                except Exception:
                    self._send_json({})
        elif path == "/api/sessions":
            # 高频入口顺带回收导出/导入暂存，避免未下载的导出包长期占盘
            session_transfer.reap_stale_transfers()
            self._send_json({"sessions": list_sessions()})
        elif path == "/api/sessions/import_status":
            task_id = _query_one(self.path, "task_id")
            info = session_transfer.import_status(task_id)
            if info is None:
                self._send_json({"ok": False, "error": "导入任务不存在或已结束"}, 404)
            else:
                info["ok"] = True
                self._send_json(info)
        elif path.startswith("/api/sessions/"):
            _rest = path[len("/api/sessions/"):]
            _parts = _rest.split("/", 1)
            sid = unquote(_parts[0])
            _sub = _parts[1] if len(_parts) > 1 else ""
            if _sub == "log":
                # 读取该会话单独维护的交互日志（用户输入/模型回答/工具调用/工具结果）
                _meta = get_session_meta(sid)
                if _meta is None:
                    self._send_json({"ok": False, "error": "会话不存在"}, 404)
                else:
                    self._send_json({"ok": True, "name": _meta.get("name", ""),
                                     "entries": read_session_log(sid)})
            elif _sub == "export_status":
                task_id = _query_one(self.path, "task_id")
                info = session_transfer.export_status(task_id)
                if info is None:
                    self._send_json({"ok": False, "error": "导出任务不存在或已结束"}, 404)
                else:
                    info["ok"] = True
                    self._send_json(info)
            elif _sub == "export_result":
                task_id = _query_one(self.path, "task_id")
                task = session_transfer.take_export_task(task_id)
                if task is None:
                    self._send_json({"ok": False, "error": "导出任务不存在或已结束"}, 404)
                elif task.get("status") != "ready" or not task.get("ready_path"):
                    self._send_json({"ok": False, "error": "会话包尚未就绪"}, 409)
                else:
                    ready = task["ready_path"]
                    try:
                        size = os.path.getsize(ready)
                        self._send_download(
                            filepath=ready,
                            filename=task.get("dl_name") or "会话导出.zip",
                            content_type="application/zip", size=size)
                    finally:
                        # 无论下发成功与否都清理临时 zip 与暂存目录
                        session_transfer.cleanup_export_path(task_id, ready)
            else:
                sess = get_session(sid)
                if sess:
                    # 标记磁盘上已不存在的媒体，前端据此跳过加载（避免打开大会话时大量 404）
                    mark_missing_session_media(sess)
                    self._send_json({"ok": True, "session": sess})
                else:
                    self._send_json({"ok": False, "error": "会话不存在"}, 404)
        else:
            return False
        return True
    def _route_post_sessions(self, path, body, staged_files=None, fields=None):
        """POST /api/ui_prefs | /api/sessions（新建）| /api/sessions/<sid>/{rename,delete,export_start}
        | /api/sessions/{import_start,import_cancel} | /api/layout | /api/scroll"""
        if path == "/api/sessions/import_start":
            # 会话导入：zip 由流式 multipart 落盘到暂存目录，这里只取路径
            if not staged_files:
                self._send_json({"ok": False, "error": "未收到会话导出包文件"}, 400)
            else:
                res = session_transfer.start_import(staged_files[0][1])
                self._send_json(res, 200 if res.get("ok") else 400)
            return True
        if path == "/api/sessions/import_cancel":
            task_id = _query_one(self.path, "task_id")
            res = session_transfer.cancel_import(task_id)
            self._send_json(res, 200 if res.get("ok") else 400)
            return True
        if path == "/api/ui_prefs":
            # 保存「当前会话」与（可选）该会话的输入区配置
            try:
                payload = json.loads(body.decode("utf-8")) if body else {}
            except Exception:
                payload = {}
            if not isinstance(payload, dict):
                payload = {}
            sid = payload.get("sessionId") or payload.get("session_id")
            sid = sid if isinstance(sid, str) and sid else None
            if sid and payload.get("activate") is not False:
                save_last_session_id(sid)
            prefs = payload.get("prefs")
            if sid and isinstance(prefs, dict):
                prefs = save_session_prefs(sid, prefs)
            else:
                prefs = load_session_prefs(sid)
            self._send_json({"ok": True, "sessionId": sid, "prefs": prefs})
        elif path == "/api/sessions":
            # 新建会话（可选 body {"name": "..."}，默认「新会话」）
            init_name = "新会话"
            try:
                payload = json.loads(body.decode("utf-8")) if body else {}
                if isinstance(payload, dict) and str(payload.get("name", "")).strip():
                    init_name = str(payload["name"]).strip()[:60]
            except Exception:
                pass
            sess = create_session(init_name)
            self._send_json({"ok": True, "session": {
                "id": sess["id"], "name": sess["name"],
                "created_at": sess["created_at"], "updated_at": sess["updated_at"],
            }})
        elif path.startswith("/api/sessions/"):
            rest = path[len("/api/sessions/"):]
            parts = rest.split("/", 1)
            sid = unquote(parts[0])
            sub = parts[1] if len(parts) > 1 else ""
            if sub == "rename":
                try:
                    data = json.loads(body.decode("utf-8"))
                except Exception:
                    data = {}
                name = (data.get("name") or "").strip()
                ok = rename_session(sid, name)
                if ok:
                    self._send_json({"ok": True})
                else:
                    self._send_json({"ok": False, "error": (
                        "重命名失败：会话不存在，或资产目录正被预览/播放占用，"
                        "请关闭相关文件后重试")})
            elif sub == "export_start":
                res = session_transfer.start_export(sid)
                self._send_json(res, 200 if res.get("ok") else 400)
            elif sub == "delete":
                target = get_session_meta(sid)
                if target is not None and session_transfer.is_name_importing(
                        target.get("name") or ""):
                    # 同名会话正在导入：拒绝删除，避免破坏导入事务
                    self._send_json({"ok": False,
                                     "error": "该会话正在导入中，无法删除，请稍候"}, 409)
                else:
                    res = delete_session(sid)
                    if res.get("ok"):
                        # 资产目录随会话删除：兜底清理该会话的全部编辑器内存状态，
                        # 防止残留的「当前打开文件」/未保存内容成为孤儿并干扰工具
                        editor_state.purge_session(sid)
                        session_transfer.reap_stale_transfers()
                    self._send_json(res)
            else:
                self._send_json({"ok": False, "error": "不支持的操作"}, 404)
        elif path == "/api/layout":
            # 布局持久化（边栏宽度、聊天输入框高度）
            try:
                data = json.loads(body.decode("utf-8")) if body else {}
            except Exception:
                data = {}
            layout_file = BASE / "Workspace" / "layout.json"
            try:
                layout_file.parent.mkdir(parents=True, exist_ok=True)
                layout_file.write_text(json.dumps(data, ensure_ascii=False), "utf-8")
            except Exception:
                pass
            self._send_json({"ok": True})
        elif path == "/api/scroll":
            # 会话滚动位置持久化（sid -> 位置记录），兼容 .app 打包后 WKWebView 无 localStorage
            try:
                data = json.loads(body.decode("utf-8")) if body else {}
            except Exception:
                data = {}
            if not isinstance(data, dict):
                data = {}
            scroll_file = BASE / "Workspace" / "scroll_pos.json"
            try:
                scroll_file.parent.mkdir(parents=True, exist_ok=True)
                scroll_file.write_text(json.dumps(data, ensure_ascii=False), "utf-8")
            except Exception:
                pass
            self._send_json({"ok": True})
        elif path == "/api/history":
            try:
                data = json.loads(body.decode("utf-8"))
                query = data.get("query", "")
            except Exception:
                query = ""
            self._send_json({"history": chat_history.add_history(query)})
        else:
            return False
        return True
    def _route_delete_history(self, path):
        """DELETE /api/history/<index>：删除单条历史"""
        if path.startswith("/api/history/"):
            try:
                index = int(path.rsplit("/", 1)[-1])
            except ValueError:
                index = -1
            self._send_json({"history": chat_history.delete_history(index)})
        else:
            return False
        return True
