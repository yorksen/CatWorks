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
"""资产静态直出缓存策略测试（api_pages.PageApiMixin._route_get_pages）。

覆盖《会话资产管理》验收标准：同名替换资产图片后，再次打开必须拿到新文件内容。
回归：此前 `/assets/{sid}/{path}` 用 `public, max-age=3600` 缓存且无校验器，
替换同名图片后一小时内的图片预览仍显示旧图。
"""

from io import BytesIO

import pytest

from sources.core.paths import STATIC_DIR
from sources.webui import api_pages


@pytest.fixture()
def pages_env(tmp_path, monkeypatch):
    root = tmp_path / "assets"
    (root / "Emilia").mkdir(parents=True)
    img = root / "Emilia" / "a.png"
    img.write_bytes(b"OLD-IMAGE")
    monkeypatch.setattr(api_pages, "_assets_root",
                        lambda sid: root if sid == "s1" else None)

    class Handler(api_pages.PageApiMixin):
        def __init__(self, path, if_none_match=None):
            self.path = path
            self.headers = ({"If-None-Match": if_none_match}
                            if if_none_match else {})
            self.status = None
            self.headers_sent = {}
            self.wfile = BytesIO()

        def send_response(self, status):
            self.status = status

        def send_header(self, key, value):
            self.headers_sent[key] = value

        def end_headers(self):
            pass

        @property
        def body(self):
            return self.wfile.getvalue()

    return root, img, Handler


URL = "/assets/s1/Emilia/a.png"


def test_asset_served_with_revalidating_cache(pages_env):
    _root, _img, Handler = pages_env
    h = Handler(URL)
    assert h._route_get_pages(URL) is True
    assert h.status == 200
    assert h.body == b"OLD-IMAGE"
    # 不允许直接用 1 小时内的旧缓存，必须复验
    assert h.headers_sent["Cache-Control"] == "no-cache"
    assert h.headers_sent["ETag"]


def test_replaced_same_name_asset_returns_new_bytes(pages_env):
    """同名替换后再打开：旧 ETag 不再匹配，返回新内容而不是 304。"""
    _root, img, Handler = pages_env
    first = Handler(URL)
    first._route_get_pages(URL)
    old_etag = first.headers_sent["ETag"]

    img.write_bytes(b"NEW-IMAGE-CONTENT")        # 同名覆盖，内容与大小都变
    second = Handler(URL, if_none_match=old_etag)
    second._route_get_pages(URL)
    assert second.status == 200
    assert second.body == b"NEW-IMAGE-CONTENT"
    assert second.headers_sent["ETag"] != old_etag


def test_frontend_busts_asset_image_cache_on_open():
    """双击资产图片打开预览时换版本 URL，避免 WebView 内存缓存一直显示旧图。"""
    js = (STATIC_DIR / "imgviewer.js").read_text(encoding="utf-8")
    assert "function cacheBustUrl(src, force)" in js
    assert "probe.src = cacheBustUrl(src, true);" in js
    assert "node.src = cacheBustUrl(el.currentSrc || el.src," in js


def test_doc_view_versions_asset_images_by_checksum():
    """文档内嵌图片按资产 checksum 追加版本参数，同名替换后立即换 URL。"""
    view = (STATIC_DIR / "doc-view.js").read_text(encoding="utf-8")
    assert "window.assetCacheVersion" in view
    assert "assetUrl(resolvePath(url), true)" in view
    assert "assetUrl(url, true)" in view
    sidebar = (STATIC_DIR / "assets-sidebar.js").read_text(encoding="utf-8")
    assert "window.assetCacheVersion = function" in sidebar


def test_chat_bubble_media_urls_append_cache_version():
    """聊天气泡图片/媒体卡片同样追加版本参数：资产按 checksum、临时按渲染时刻。"""
    core = (STATIC_DIR / "app-core.js").read_text(encoding="utf-8")
    assert "function withCacheVersion(url, ver)" in core
    # 资产：checksum 变化即换 URL；临时：每次渲染换 URL
    assert "window.assetCacheVersion() || Date.now()" in core
    assert core.count("'&key=' + encodeURIComponent(rel), Date.now()") == 2


def test_preview_busts_temp_image_and_media_cache():
    """预览会话临时图片/媒体时也换版本 URL，避免 WebView 命中旧文件缓存。"""
    js = (STATIC_DIR / "imgviewer.js").read_text(encoding="utf-8")
    assert "s.startsWith('/api/session_ext_image')" in js
    assert "s.startsWith('/api/session_ext_media')" in js
    assert "node.src = cacheBustUrl(src, true);" in js


def test_unchanged_asset_revalidates_with_304(pages_env):
    _root, _img, Handler = pages_env
    first = Handler(URL)
    first._route_get_pages(URL)
    etag = first.headers_sent["ETag"]

    again = Handler(URL, if_none_match=etag)
    again._route_get_pages(URL)
    assert again.status == 304
    assert again.body == b""                      # 304 不重复传输文件
