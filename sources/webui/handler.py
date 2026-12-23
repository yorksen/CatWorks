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
"""webui.handler — HTTP 请求处理器（各功能域 Mixin 组装 + 路由调度）。

do_GET/do_POST 按功能域分发到各 Mixin 的 _route_* 方法；
各路由前缀互斥，分发顺序不影响语义（与拆分前的 elif 链等价）。
"""

import json
import re
from http.server import BaseHTTPRequestHandler
from urllib.parse import quote, unquote, urlparse

from .api_ask import AskApiMixin
from .api_assets import AssetsApiMixin
from .api_config import ConfigApiMixin
from .api_editor import EditorApiMixin
from .api_files import FilesApiMixin
from .api_memory import MemoryApiMixin
from .api_misc import MiscApiMixin
from .api_msg_queue import MsgQueueApiMixin
from .api_pages import PageApiMixin
from .api_sessions import SessionsApiMixin
from .api_tasks import TasksApiMixin
from .api_tts import TtsApiMixin


class Handler(
    PageApiMixin,
    SessionsApiMixin,
    ConfigApiMixin,
    MemoryApiMixin,
    TtsApiMixin,
    AssetsApiMixin,
    EditorApiMixin,
    AskApiMixin,
    MsgQueueApiMixin,
    TasksApiMixin,
    FilesApiMixin,
    MiscApiMixin,
    BaseHTTPRequestHandler,
):
    # 需要流式解析 multipart 的上传入口（文件直接写暂存，不整体读入内存）
    _STREAM_ASSET_UPLOAD = re.compile(r"^/api/assets/[^/]+/upload$")

    def _is_stream_multipart(self, path):
        return bool(self._STREAM_ASSET_UPLOAD.match(path)) or path in (
            "/api/context/parse", "/api/raw_files/upload",
            "/api/sessions/import_start")

    def _handle_stream_multipart(self, path, length, ctype):
        """流式读取 multipart 到暂存目录，再交给对应路由处理。"""
        from sources.core import fs_atomic
        from .multipart import parse_multipart_stream

        op_id = fs_atomic.new_op_id()
        staging = fs_atomic.staging_dir(op_id)
        try:
            try:
                files, fields = parse_multipart_stream(
                    self.rfile, ctype, length, staging)
            except Exception as exc:
                if fs_atomic.is_disk_full(exc):
                    self._send_json({"ok": False, "code": "disk_full",
                                     "error": f"磁盘空间不足，未创建任何文件（{exc}）"}, 507)
                else:
                    self._send_json({"ok": False,
                                     "error": f"上传数据解析失败：{exc}"}, 400)
                return
            try:
                if self._STREAM_ASSET_UPLOAD.match(path):
                    self._route_post_assets(path, b"", staged_files=files, fields=fields)
                elif path == "/api/context/parse":
                    self._route_post_ask(path, b"", staged_files=files, fields=fields)
                elif path == "/api/sessions/import_start":
                    self._route_post_sessions(path, b"", staged_files=files, fields=fields)
                else:
                    self._route_post_files(path, b"", staged_files=files, fields=fields)
            except Exception:
                import traceback
                traceback.print_exc()
                try:
                    self._send_json({"ok": False, "error": "服务器内部错误"}, 500)
                except Exception:
                    pass
        finally:
            fs_atomic.cleanup_staging(op_id)

    def log_message(self, format, *args):
        pass  # 静默日志

    def _send_json(self, data, code=200):
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.end_headers()
        self.wfile.write(json.dumps(data, ensure_ascii=False).encode("utf-8"))

    def _send_download(self, data=None, filename=None,
                       content_type="application/octet-stream",
                       filepath=None, size=None):
        """以附件形式返回二进制内容，触发浏览器下载（适配远程部署）。

        中文文件名同时给出 ASCII 回退名与 RFC 5987 编码名（filename*）。

        两种传参方式：
          - 旧：data=bytes, filename=str  —— 一次性把 data 塞进 socket
          - 新：filepath=str|Path, size=int, filename=str  —— 从磁盘临时文件
            分块读写 socket，避免大 zip 全塞内存导致进程 OOM 或 swap freeze。
        """
        ascii_name = filename.encode("ascii", "ignore").decode("ascii").strip()
        # 纯中文名去掉非 ASCII 后只剩扩展名（如 ".md"），回退为通用英文名；
        # 现代浏览器均优先使用下方 filename* 的 UTF-8 中文名。
        m_ext = re.search(r"\.([A-Za-z0-9]+)$", ascii_name)
        stem_part = ascii_name[:m_ext.start()] if m_ext else ascii_name
        if not re.search(r"[A-Za-z0-9]", stem_part):
            ascii_name = {".md": "download.md", ".docx": "download.docx",
                          ".zip": "download.zip"}.get(
                m_ext.group(0).lower() if m_ext else "", "download")
        disposition = (
            f"attachment; filename=\"{ascii_name}\"; "
            f"filename*=UTF-8''{quote(filename, safe='')}"
        )
        if filepath is not None:
            # 磁盘流式：先拿 size 填 Content-Length 让浏览器/前端能算进度
            if size is None:
                size = os.path.getsize(str(filepath))
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Disposition", disposition)
            self.send_header("Content-Length", str(size))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            with open(str(filepath), "rb") as fh:
                while True:
                    chunk = fh.read(65536)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
        else:
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Disposition", disposition)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

    def do_GET(self):
        path = urlparse(self.path).path
        try:
            if self._route_get_pages(path):
                return
            if self._route_get_sessions(path):
                return
            if self._route_get_config(path):
                return
            if self._route_get_memory(path):
                return
            if self._route_get_tts(path):
                return
            if self._route_get_assets(path):
                return
            if self._route_get_editor(path):
                return
            if self._route_get_msg_queue(path):
                return
            if self._route_get_tasks(path):
                return
            if self._route_get_files(path):
                return
            if self._route_get_wiki(path):
                return
            self._route_get_misc(path)
        except Exception:
            import traceback
            traceback.print_exc()
            try:
                self._send_json({"ok": False, "error": "服务器内部错误"}, 500)
            except Exception:
                pass  # 连接可能已断

    def do_POST(self):
        path = urlparse(self.path).path
        length = int(self.headers.get("Content-Length", 0) or 0)
        ctype = self.headers.get("Content-Type", "")
        if length and ctype.startswith("multipart/form-data") \
                and self._is_stream_multipart(path):
            self._handle_stream_multipart(path, length, ctype)
            return
        body = self.rfile.read(length) if length else b""
        try:
            if self._route_post_sessions(path, body):
                return
            if self._route_post_config(path, body):
                return
            if self._route_post_memory(path, body):
                return
            if self._route_post_tts(path, body):
                return
            if self._route_post_assets(path, body):
                return
            if self._route_post_editor(path, body):
                return
            if self._route_post_ask(path, body):
                return
            if self._route_post_msg_queue(path, body):
                return
            if self._route_post_files(path, body):
                return
            self._route_post_misc(path, body)
        except Exception:
            import traceback
            traceback.print_exc()
            try:
                self._send_json({"ok": False, "error": "服务器内部错误"}, 500)
            except Exception:
                pass  # 连接可能已断

    def do_PUT(self):
        path = urlparse(self.path).path
        length = int(self.headers.get("Content-Length", 0) or 0)
        body = self.rfile.read(length) if length else b""
        try:
            if self._route_put_memory(path, body):
                return
            self.send_response(404)
            self.end_headers()
        except Exception:
            import traceback
            traceback.print_exc()
            try:
                self._send_json({"ok": False, "error": "服务器内部错误"}, 500)
            except Exception:
                pass

    def do_DELETE(self):
        path = urlparse(self.path).path
        try:
            if self._route_delete_msg_queue(path):
                return
            if self._route_delete_tasks(path):
                return
            if self._route_delete_files(path):
                return
            if self._route_delete_history(path):
                return
            if self._route_delete_config(path):
                return
            self.send_response(404)
            self.end_headers()
        except Exception:
            import traceback
            traceback.print_exc()
            try:
                self._send_json({"ok": False, "error": "服务器内部错误"}, 500)
            except Exception:
                pass
