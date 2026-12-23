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
"""webui.api_editor — 资产文件可视化编辑模式接口（按会话隔离）。

接口一览（均需 session_id，保证多会话并发时不串扰）：
  GET  /api/editor/poll?session_id=X   轮询：待刷新 pending / 外部变更 / 当前文件 / 被删除关闭信号 / 未保存路径
  GET  /api/editor/dirty_sessions      存在未保存内容的全部会话 ID
  POST /api/editor/open                打开/切换当前文件，或更新编辑状态
  POST /api/editor/dirty               上报编辑框改动（写内存，标记未保存）
  POST /api/editor/save                存档（写磁盘并清除未保存标记）
  POST /api/editor/close               关闭面板（清除当前文件记录，保留未保存内容）
  POST /api/editor/discard             放弃某文件的未保存改动
"""

import json

from urllib.parse import parse_qs, unquote, urlparse

from sources.core import editor_state

from .assets import _assets_root, _safe_assets_path


class EditorApiMixin:
    # ---------- GET ----------
    def _route_get_editor(self, path):
        """GET /api/editor/poll | /api/editor/dirty_sessions"""
        if path == "/api/editor/poll":
            qs = parse_qs(urlparse(self.path).query)
            sid = unquote(qs.get("session_id", [""])[0]).strip()
            if not sid:
                self._send_json({"ok": False, "error": "缺少 session_id"}, 400)
                return True
            self._send_json({
                "ok": True,
                "pending": editor_state.pop_pending(sid),
                "external": editor_state.check_external_change(sid),
                "current": editor_state.get_current(sid),
                "closed": editor_state.pop_closed(sid),
                "dirty_paths": editor_state.dirty_paths(sid),
                "dirty_sessions": editor_state.dirty_sessions(),
            })
        elif path == "/api/editor/dirty_sessions":
            self._send_json({"ok": True, "sessions": editor_state.dirty_sessions()})
        else:
            return False
        return True

    # ---------- POST ----------
    def _route_post_editor(self, path, body):
        """POST /api/editor/{open,dirty,save,close,discard}"""
        if not path.startswith("/api/editor/"):
            return False
        action = path[len("/api/editor/"):]
        try:
            data = json.loads(body.decode("utf-8")) if body else {}
        except Exception:
            data = {}
        if not isinstance(data, dict):
            data = {}
        # 退出前「保存全部」：跨会话全局存档，无需 session_id
        if action == "save_all":
            res = editor_state.save_all()
            self._send_json(res, 200 if res.get("ok") else 500)
            return True
        sid = (data.get("session_id") or "").strip()
        if not sid:
            self._send_json({"ok": False, "error": "缺少 session_id"}, 400)
            return True

        if action == "open":
            rel = (data.get("path") or "").strip().strip("/")
            if not rel:
                self._send_json({"ok": False, "error": "缺少文件路径"}, 400)
                return True
            root = _assets_root(sid)
            if root is None:
                self._send_json({"ok": False, "error": "会话不存在"}, 404)
                return True
            target = _safe_assets_path(root, rel)
            if target is None:
                self._send_json({"ok": False, "error": "路径不合法"}, 400)
                return True
            editor_state.set_current(
                sid, rel, target.name, bool(data.get("editing")), target)
            dirty = editor_state.get_dirty(sid, rel)
            self._send_json({"ok": True, "dirty": dirty is not None,
                             "content": dirty})
        elif action == "editing":
            editor_state.set_editing(sid, bool(data.get("editing")))
            self._send_json({"ok": True})
        elif action == "dirty":
            rel = (data.get("path") or "").strip().strip("/")
            content = data.get("content")
            root = _assets_root(sid)
            target = _safe_assets_path(root, rel) if root is not None else None
            if target is None or not isinstance(content, str):
                self._send_json({"ok": False, "error": "参数不合法"}, 400)
                return True
            version = editor_state.mark_dirty(sid, rel, content, target)
            self._send_json({"ok": True, "version": version})
        elif action == "save":
            rel = (data.get("path") or "").strip().strip("/") or None
            content = data.get("content")
            if content is not None and not isinstance(content, str):
                self._send_json({"ok": False, "error": "内容不合法"}, 400)
                return True
            res = editor_state.save(sid, rel, content=content)
            if res.get("ok"):
                status = 200
            elif res.get("code") == "disk_full":
                status = 507
            else:
                status = 400
            self._send_json(res, status)
        elif action == "close":
            editor_state.clear_current(sid)
            self._send_json({"ok": True})
        elif action == "discard":
            rel = (data.get("path") or "").strip().strip("/")
            editor_state.clear_dirty(sid, rel)
            editor_state.clear_pending(sid, rel)
            self._send_json({"ok": True})
        else:
            return False
        return True
