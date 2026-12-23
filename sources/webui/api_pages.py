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
"""webui.api_pages — 页面 / 静态资源 / 会话资产文件直出 / wiki 图片路由。"""

import mimetypes
import os
import re

from email.utils import formatdate
from urllib.parse import unquote

from sources.docproc import doc_rebuilder
from sources.core.paths import STATIC_DIR
from sources.media import media_io

from .assets import _assets_root, _safe_assets_path
from .page import _render_index_html


class PageApiMixin:
    def _serve_asset_media(self, target):
        """资产内音频/视频直出：支持单段 Range，播放器可拖动与按需加载。"""
        try:
            size = target.stat().st_size
            fh = open(target, "rb")
        except OSError:
            self.send_response(404)
            self.end_headers()
            return
        try:
            start, end, partial = 0, size - 1, False
            rng = self.headers.get("Range", "")
            if rng.startswith("bytes=") and "," not in rng:
                m = re.match(r"bytes=(\d*)-(\d*)", rng)
                if m:
                    a, b = m.group(1), m.group(2)
                    if a:
                        start = int(a)
                        end = min(int(b), size - 1) if b else size - 1
                    elif b:
                        start = max(0, size - int(b))
                    if 0 <= start <= end < size:
                        partial = True
            length = end - start + 1
            self.send_response(206 if partial else 200)
            self.send_header("Content-Type", media_io.media_mime(target.name))
            self.send_header("Content-Length", str(length))
            self.send_header("Accept-Ranges", "bytes")
            # 资产文件可被同名替换：no-cache 让播放器每次使用前复验，避免旧内容
            self.send_header("Cache-Control", "no-cache")
            if partial:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.end_headers()
            fh.seek(start)
            remain = length
            while remain > 0:
                chunk = fh.read(min(1024 * 1024, remain))
                if not chunk:
                    break
                self.wfile.write(chunk)
                remain -= len(chunk)
        finally:
            fh.close()

    def _route_get_pages(self, path):
        """根页面 / 静态资源 / 会话资产文件直出（原 do_GET 前 3 段）"""
        if path in ("/", "/index.html"):
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
            self.end_headers()
            self.wfile.write(_render_index_html().encode("utf-8"))
        elif path.startswith("/static/"):
            # 本地静态资源（如 mermaid.min.js）
            fname = path[len("/static/"):]
            safe_fname = os.path.basename(fname)  # 防路径穿越，只允许文件名
            # 从包内只读资源目录读取（STATIC_DIR=sys._MEIPASS/static），
            # 不能用 BASE/static：.app 拷到独立目录时旁边没有 static/。
            fpath = os.path.join(str(STATIC_DIR), safe_fname)
            if os.path.isfile(fpath):
                ctype = mimetypes.guess_type(safe_fname)[0] or "application/octet-stream"
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(os.path.getsize(fpath)))
                self.send_header("Cache-Control", "public, max-age=86400")
                self.end_headers()
                with open(fpath, "rb") as f:
                    self.wfile.write(f.read())
            else:
                self.send_response(404)
                self.end_headers()
        elif path.startswith("/assets/") and path.endswith("/content") == False and "/assets/" in path:
            # 会话资产目录静态文件直出：/assets/{sid}/{relpath}
            # 不匹配 /content /tree /checksum /download 这些 API 路径
            after = path[len("/assets/"):]
            sid_end = after.find("/")
            if sid_end > 0:
                sid = unquote(after[:sid_end])
                rel = unquote(after[sid_end + 1:]).strip().strip("/")
                root = _assets_root(sid)
                if root is None or not rel:
                    self.send_response(404); self.end_headers()
                else:
                    target = _safe_assets_path(root, rel)
                    if target is None or not target.is_file():
                        self.send_response(404); self.end_headers()
                    else:
                        if target.suffix.lower() in media_io.MEDIA_SUFFIXES:
                            self._serve_asset_media(target)
                            return True
                        # mimetypes 在 macOS 上不认识 .md 等常见后缀，补一个小映射表
                        _EXTRA_CT = {
                            ".md": "text/markdown; charset=utf-8",
                            ".markdown": "text/markdown; charset=utf-8",
                            ".txt": "text/plain; charset=utf-8",
                            ".json": "application/json",
                            ".yaml": "text/yaml; charset=utf-8",
                            ".yml": "text/yaml; charset=utf-8",
                            ".csv": "text/csv; charset=utf-8",
                            ".xml": "application/xml",
                            ".html": "text/html; charset=utf-8",
                            ".htm": "text/html; charset=utf-8",
                            ".css": "text/css; charset=utf-8",
                            ".js": "application/javascript",
                            ".svg": "image/svg+xml",
                            ".webp": "image/webp",
                            ".woff2": "font/woff2",
                        }
                        ctype = _EXTRA_CT.get(target.suffix.lower()) or (mimetypes.guess_type(target.name)[0] or "application/octet-stream")
                        stat = target.stat()
                        # 资产允许同名覆盖（如替换同名图片）。用 mtime+size 生成 ETag，
                        # 并声明 no-cache：客户端每次使用前复验，文件没变回 304（省流量），
                        # 变了立即拿到新内容，不会像 max-age 缓存那样继续显示旧图。
                        etag = '"%x-%x"' % (stat.st_mtime_ns, stat.st_size)
                        if self.headers.get("If-None-Match") == etag:
                            self.send_response(304)
                            self.send_header("ETag", etag)
                            self.send_header("Cache-Control", "no-cache")
                            self.end_headers()
                            return True
                        self.send_response(200)
                        self.send_header("Content-Type", ctype)
                        self.send_header("Content-Length", str(stat.st_size))
                        self.send_header("Cache-Control", "no-cache")
                        self.send_header("ETag", etag)
                        self.send_header("Last-Modified",
                                         formatdate(stat.st_mtime, usegmt=True))
                        self.end_headers()
                        with open(target, "rb") as f:
                            self.wfile.write(f.read())
            else:
                self.send_response(404); self.end_headers()
        else:
            return False
        return True
    def _route_get_wiki(self, path):
        """文档图片静态服务：/wiki_images/<rel>（Wiki/images）与 /raw_images/<rel>（Raw/images），均防路径穿越"""
        if path.startswith("/wiki_images/"):
            rel = unquote(path[len("/wiki_images/"):])
            base = (doc_rebuilder.SOURCE_DIR.parent / "images").resolve()
        elif path.startswith("/raw_images/"):
            rel = unquote(path[len("/raw_images/"):])
            base = (doc_rebuilder.RAW_DIR / "images").resolve()
        else:
            return False
        target = (base / rel).resolve()
        if base != target and base not in target.parents:
            self.send_response(403)
            self.end_headers()
            return True
        if not target.is_file():
            self.send_response(404)
            self.end_headers()
            return True
        ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(target.stat().st_size))
        self.end_headers()
        with open(target, "rb") as f:
            self.wfile.write(f.read())
        return True
