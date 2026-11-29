"""资产静态直出缓存策略测试（api_pages.PageApiMixin._route_get_pages）。

覆盖《会话资产管理》验收标准：同名替换资产图片后，再次打开必须拿到新文件内容。
回归：此前 `/assets/{sid}/{path}` 用 `public, max-age=3600` 缓存且无校验器，
替换同名图片后一小时内的图片预览仍显示旧图。
"""

from io import BytesIO

import pytest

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


def test_unchanged_asset_revalidates_with_304(pages_env):
    _root, _img, Handler = pages_env
    first = Handler(URL)
    first._route_get_pages(URL)
    etag = first.headers_sent["ETag"]

    again = Handler(URL, if_none_match=etag)
    again._route_get_pages(URL)
    assert again.status == 304
    assert again.body == b""                      # 304 不重复传输文件
