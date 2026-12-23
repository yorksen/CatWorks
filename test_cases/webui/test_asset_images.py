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
"""资产图片上传 / ZIP / 下载 / content 路由测试。

覆盖《图片资产与图片参考》：
- AC-1 图片原样落盘并出现在资产树；
- AC-2 / AC-24 / AC-25 魔数、扩展名家族校验；
- AC-3 单张图片 20MB 上限；
- AC-4 同名图片第二次生成 (1) 文件名；
- AC-5 / AC-6 ZIP 上传图片保留结构与原始字节、损坏成员进 skipped；
- AC-7 / AC-8 / AC-9 下载单图、目录 ZIP、docx 导出含图片；
- AC-10 / AC-11 /content 图片返回 type=image 且不含 md；
- AC-30 两会话并发上传同内容图片互不影响。
"""

import json
import threading
import zipfile
from io import BytesIO

import pytest

from sources.imggen import image_io
from sources.webui import api_assets


@pytest.fixture()
def assets_api_env(tmp_path, monkeypatch):
    """AssetsApiMixin Handler 替身，s1/s2 各自指向独立资产根。"""
    roots = {}
    for sid in ("s1", "s2"):
        r = tmp_path / sid
        r.mkdir()
        roots[sid] = r

    def fake_assets_root(sid):
        return roots.get(sid)

    monkeypatch.setattr(api_assets, "_assets_root", fake_assets_root)

    class Handler(api_assets.AssetsApiMixin):
        def __init__(self, path="/"):
            self.path = path
            self.headers = {}
            self.responses = []
            self.downloads = []
            self.wfile = BytesIO()
            self.status = None
            self.headers_sent = {}
            self.written = []

        def _send_json(self, obj, status=200):
            self.responses.append((obj, status))

        def _send_download(self, payload=None, name=None, ctype=None,
                           filepath=None, size=None,
                           filename=None, content_type=None):
            if name is None and filename is not None:
                name = filename
            if ctype is None and content_type is not None:
                ctype = content_type
            if filepath is not None:
                with open(str(filepath), "rb") as fh:
                    payload = fh.read()
            self.downloads.append((payload, name, ctype))

        def send_response(self, status):
            self.status = status

        def send_header(self, key, value):
            self.headers_sent[key] = value

        def end_headers(self):
            pass

        def write(self, data):
            self.written.append(data)

        @property
        def events(self):
            out = []
            for line in self.wfile.getvalue().decode("utf-8").splitlines():
                line = line.strip()
                if line:
                    out.append(json.loads(line))
            return out

        @property
        def result(self):
            for ev in reversed(self.events):
                if ev.get("type") == "result":
                    return ev
            return None

    return roots, Handler


def _post(h, action, payload):
    return h._route_post_assets(
        f"/api/assets/s1/{action}", json.dumps(payload).encode("utf-8"))


def _multipart(fields=None, files=None, boundary="TESTBOUND"):
    body = b""
    for k, v in (fields or {}).items():
        body += (
            f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'
        ).encode("utf-8")
    for fname, data in (files or []):
        if isinstance(data, str):
            data = data.encode("utf-8")
        body += (
            f'--{boundary}\r\nContent-Disposition: form-data; name="file"; '
            f'filename="{fname}"\r\n\r\n'
        ).encode("utf-8")
        body += data + b"\r\n"
    body += f'--{boundary}--\r\n'.encode("utf-8")
    return body, f"multipart/form-data; boundary={boundary}"


def _upload(h, sid, files, target_dir=""):
    fields = {"task_id": "t1"}
    if target_dir:
        fields["target_dir"] = target_dir
    body, ctype = _multipart(fields=fields, files=files)
    h.headers["Content-Type"] = ctype
    return h._route_post_assets(f"/api/assets/{sid}/upload", body)


# ---- AC-1 图片原样落盘并出现在资产树

def test_upload_png_original_bytes_in_tree(assets_api_env, png_bytes):
    roots, Handler = assets_api_env
    h = Handler()
    _upload(h, "s1", [("cat.png", png_bytes)])
    obj = h.result
    assert obj["ok"] is True and obj["uploaded"] == ["cat.png"]
    assert (roots["s1"] / "cat.png").read_bytes() == png_bytes
    # 进度事件出现（解析阶段 → 100）
    pcts = [e["pct"] for e in h.events if e.get("type") == "progress"]
    assert pcts and pcts[-1] == 100

    g = Handler("/api/assets/s1/tree")
    g._route_get_assets("/api/assets/s1/tree")
    names = [n["name"] for n in g.responses[-1][0]["tree"]]
    assert names == ["cat.png"]


def test_upload_jpeg_and_jpeg_family(assets_api_env, jpeg_bytes):
    """AC-25 `.jpg` 与 `.jpeg` 都属于 jpeg 家族，正常通过校验。"""
    roots, Handler = assets_api_env
    h = Handler()
    _upload(h, "s1", [("a.jpg", jpeg_bytes), ("b.jpeg", jpeg_bytes)])
    obj = h.result
    assert obj["ok"] is True
    assert set(obj["uploaded"]) == {"a.jpg", "b.jpeg"}


# ---- AC-2 / AC-24 伪图片与扩展名不一致

def test_upload_fake_image_skipped(assets_api_env):
    roots, Handler = assets_api_env
    h = Handler()
    _upload(h, "s1", [("fake.png", b"not an image")])
    obj = h.result
    assert obj["ok"] is True and obj["uploaded"] == []
    assert obj["skipped"][0]["reason"] == "文件内容不是有效图片"
    assert not list(roots["s1"].iterdir())


def test_upload_extension_mismatch_skipped(assets_api_env, jpeg_bytes):
    """AC-24：`.png` 实为 JPEG → 扩展名与内容不一致，不写盘。"""
    roots, Handler = assets_api_env
    h = Handler()
    _upload(h, "s1", [("wrong.png", jpeg_bytes)])
    obj = h.result
    assert obj["uploaded"] == []
    assert obj["skipped"][0]["reason"] == "扩展名与图片内容不一致"
    assert not list(roots["s1"].iterdir())


# ---- AC-3 20MB 上限

def test_upload_image_over_limit_skipped(assets_api_env, png_bytes, monkeypatch):
    roots, Handler = assets_api_env
    monkeypatch.setattr(image_io, "MAX_IMAGE_BYTES", 16)
    h = Handler()
    _upload(h, "s1", [("big.png", png_bytes)])
    obj = h.result
    assert obj["uploaded"] == []
    assert obj["skipped"][0]["reason"] == "超过单张图片大小限制"
    assert not list(roots["s1"].iterdir())


# ---- AC-4 同名去重

def test_upload_same_image_twice_unique_suffix(assets_api_env, png_bytes):
    roots, Handler = assets_api_env
    _upload(Handler(), "s1", [("cat.png", png_bytes)])
    _upload(Handler(), "s1", [("cat.png", png_bytes)])
    assert (roots["s1"] / "cat.png").read_bytes() == png_bytes
    assert (roots["s1"] / "cat (1).png").read_bytes() == png_bytes


# ---- AC-5 / AC-6 ZIP 上传

def _zip_bytes(members):
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in members.items():
            zf.writestr(name, data)
    return buf.getvalue()


def test_zip_upload_images_structure(assets_api_env, png_bytes, jpeg_bytes):
    """AC-5：图片按原相对路径与原始字节解出。"""
    roots, Handler = assets_api_env
    zdata = _zip_bytes({
        "docs/note.md": b"text",
        "imgs/a.png": png_bytes,
        "imgs/sub/b.jpg": jpeg_bytes,
    })
    h = Handler()
    _upload(h, "s1", [("pack.zip", zdata)])
    obj = h.result
    assert obj["ok"] is True
    sub = roots["s1"] / "pack"
    assert (sub / "imgs" / "a.png").read_bytes() == png_bytes
    assert (sub / "imgs" / "sub" / "b.jpg").read_bytes() == jpeg_bytes
    assert (sub / "docs" / "note.md").read_text(encoding="utf-8") == "text"
    assert obj["skipped"] == []


def test_zip_upload_broken_image_skipped(assets_api_env, png_bytes, jpeg_bytes):
    """AC-6 / AC-24：ZIP 内伪图片进 skipped，其余成员正常解出。"""
    roots, Handler = assets_api_env
    zdata = _zip_bytes({
        "1.png": png_bytes,
        "2.png": b"bad bytes",
        "3.png": jpeg_bytes,
        "keep.md": b"ok",
    })
    h = Handler()
    _upload(h, "s1", [("pack.zip", zdata)])
    obj = h.result
    reasons = {s["name"]: s["reason"] for s in obj["skipped"]}
    assert reasons == {
        "2.png": "文件内容不是有效图片",
        "3.png": "扩展名与图片内容不一致",
    }
    sub = roots["s1"] / "pack"
    assert (sub / "1.png").read_bytes() == png_bytes
    assert (sub / "keep.md").read_text(encoding="utf-8") == "ok"
    assert not (sub / "2.png").exists() and not (sub / "3.png").exists()


# ---- AC-7 / AC-8 / AC-9 下载

def test_download_single_image_direct(assets_api_env, png_bytes):
    """AC-7：format=md 单图片直出原始字节，MIME 正确。"""
    roots, Handler = assets_api_env
    (roots["s1"] / "cat.png").write_bytes(png_bytes)
    h = Handler()
    _post(h, "download", {"paths": ["cat.png"], "format": "md"})
    payload, name, ctype = h.downloads[-1]
    assert payload == png_bytes
    assert name == "cat.png"
    assert ctype == "image/png"


def test_download_dir_with_images_zip(assets_api_env, png_bytes):
    """AC-8：目录含图片时打包 ZIP，保留结构且图片字节一致。"""
    roots, Handler = assets_api_env
    (roots["s1"] / "album").mkdir()
    (roots["s1"] / "album" / "a.png").write_bytes(png_bytes)
    (roots["s1"] / "album" / "notes.md").write_text("hi", encoding="utf-8")
    h = Handler()
    _post(h, "download", {"paths": ["album"], "format": "md"})
    payload, name, ctype = h.downloads[-1]
    assert ctype == "application/zip" and name.endswith(".zip")
    with zipfile.ZipFile(BytesIO(payload)) as zf:
        assert zf.read("album/a.png") == png_bytes
        assert zf.read("album/notes.md").decode("utf-8") == "hi"


def test_download_docx_keeps_images(assets_api_env, png_bytes, monkeypatch):
    """AC-9：docx 导出时 .md 转 docx，图片原样打包。"""
    roots, Handler = assets_api_env
    (roots["s1"] / "album").mkdir()
    (roots["s1"] / "album" / "a.png").write_bytes(png_bytes)
    (roots["s1"] / "album" / "notes.md").write_text("hi", encoding="utf-8")

    def fake_convert(text, out_buf, source_dir=None):
        out_buf.write(b"DOCX")

    monkeypatch.setattr(api_assets.md_to_word, "convert_md_text", fake_convert)
    h = Handler()
    _post(h, "download", {"paths": ["album"], "format": "docx"})
    payload, name, ctype = h.downloads[-1]
    assert ctype == "application/zip"
    with zipfile.ZipFile(BytesIO(payload)) as zf:
        assert zf.read("album/a.png") == png_bytes
        assert zf.read("album/notes.docx") == b"DOCX"


# ---- AC-10 / AC-11 content

def test_content_image_type_no_md(assets_api_env, png_bytes):
    roots, Handler = assets_api_env
    (roots["s1"] / "cat.png").write_bytes(png_bytes)
    h = Handler("/api/assets/s1/content?path=cat.png")
    h._route_get_assets("/api/assets/s1/content")
    obj, status = h.responses[-1]
    assert status == 200 and obj["ok"] is True
    assert obj["type"] == "image"
    assert obj["path"] == "cat.png"
    assert obj["size"] == len(png_bytes)
    assert "md" not in obj


def test_content_dir_lists_images_as_image_type(assets_api_env, png_bytes):
    roots, Handler = assets_api_env
    (roots["s1"] / "mix").mkdir()
    (roots["s1"] / "mix" / "a.png").write_bytes(png_bytes)
    (roots["s1"] / "mix" / "b.md").write_text("text", encoding="utf-8")
    h = Handler("/api/assets/s1/content?path=mix")
    h._route_get_assets("/api/assets/s1/content")
    obj = h.responses[-1][0]
    by_name = {f["name"]: f for f in obj["files"]}
    assert by_name["mix/a.png"]["type"] == "image"
    assert by_name["mix/a.png"]["path"] == "mix/a.png"
    assert "md" not in by_name["mix/a.png"]
    assert by_name["mix/b.md"]["md"] == "text"


# ---- AC-30 会话隔离并发

def test_concurrent_upload_same_image_two_sessions(assets_api_env, png_bytes):
    roots, Handler = assets_api_env
    barrier = threading.Barrier(2)
    errors = []

    def worker(sid):
        try:
            barrier.wait()
            _upload(Handler(), sid, [("same.png", png_bytes)])
        except Exception as e:  # pragma: no cover
            errors.append(e)

    ts = [threading.Thread(target=worker, args=(sid,)) for sid in ("s1", "s2")]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert not errors
    assert (roots["s1"] / "same.png").read_bytes() == png_bytes
    assert (roots["s2"] / "same.png").read_bytes() == png_bytes
