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
"""长期记忆文件的固定路径读写接口。"""

import json
import re

from sources.core import memory_formatter, memory_store


_MEMORY_SESSION_RE = re.compile(
    r"^/api/memory/sessions/([A-Za-z0-9_-]{1,64})(/clear)?$")
_MISSING = object()


def _target(path, suffix=""):
    """把固定路由解析为 (scope, sid)；非法或越界路径返回 None。"""
    if path == "/api/memory/global" and not suffix:
        return "global", None
    match = _MEMORY_SESSION_RE.fullmatch(path)
    if not match or (match.group(2) or "") != suffix:
        return None
    sid = match.group(1)
    if sid == "__nosession__":
        return None
    return "session", sid


def _payload(path, scope, sid, content, formatted=None):
    stat = memory_store.memory_path(scope, sid).stat()
    data = {
        "ok": True,
        "scope": scope,
        "content": content,
        # 以字符串返回：纳秒时间戳超过 JS 安全整数（2^53），走 JSON 数字会在前端丢精度，
        # 回传时与磁盘 mtime 不等，导致保存永远返回 409。
        "mtime_ns": str(stat.st_mtime_ns),
    }
    if sid is not None:
        data["session_id"] = sid
    if formatted is not None:
        data["formatted"] = bool(formatted)
    return data


class MemoryApiMixin:
    def _route_get_memory(self, path):
        target = _target(path)
        if target is None:
            return False
        scope, sid = target
        memory_store.ensure_file(scope, sid)
        snap = memory_store.snapshot(scope, sid, max_bytes=None)
        self._send_json({
            "ok": True, "scope": scope, "content": snap.text,
            "mtime_ns": str(snap.mtime_ns),
            **({"session_id": sid} if sid is not None else {}),
        })
        return True

    def _route_put_memory(self, path, body):
        target = _target(path)
        if target is None:
            return False
        scope, sid = target
        try:
            data = json.loads(body.decode("utf-8")) if body else {}
        except (UnicodeDecodeError, json.JSONDecodeError):
            data = {}
        if not isinstance(data, dict) or not isinstance(data.get("content"), str):
            self._send_json({"ok": False, "error": "content 必须是字符串"}, 400)
            return True
        content = data["content"]
        expected = data.get("mtime_ns", _MISSING)
        if expected is not _MISSING and expected is not None:
            try:
                expected = int(expected)
            except (TypeError, ValueError):
                self._send_json({"ok": False, "error": "mtime_ns 非法"}, 400)
                return True

        before = memory_store.snapshot(scope, sid, max_bytes=None)
        # 文件被外部删除时允许按固定路径重建；其它版本不一致说明已有更新。
        if (expected is not _MISSING and before.exists
                and expected != before.mtime_ns):
            self._send_json({"ok": False, "error": "记忆文件已被更新，请重新加载后再保存"}, 409)
            return True

        final_text, formatted = memory_formatter.format_memory(content, scope)
        written = memory_store.write_text(
            scope, final_text, sid, expected_mtime_ns=before.mtime_ns)
        # 整理期间文件被外部删除：仅当路径仍不存在时安全重建；并发新建则仍报冲突。
        if not written and not memory_store.memory_path(scope, sid).exists():
            written = memory_store.write_text(
                scope, final_text, sid, expected_mtime_ns=None)
        if not written:
            self._send_json({"ok": False, "error": "保存期间记忆文件已被更新，请重新加载"}, 409)
            return True
        self._send_json(_payload(path, scope, sid, final_text, formatted))
        return True

    def _route_post_memory(self, path, body):
        if path == "/api/memory/global/clear":
            # 清空全局记忆：保留空文件（不删除），仅内容清空并刷新 mtime。
            memory_store.write_text("global", "")
            self._send_json(_payload(path, "global", None, ""))
            return True
        target = _target(path, "/clear")
        if target is None:
            return False
        _, sid = target
        memory_store.clear_session(sid)
        self._send_json(_payload(path, "session", sid, ""))
        return True
