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
"""聊天输入框外部参考图片的落盘 / 回读 / 取消 / 引用解析测试。

覆盖《图片资产与图片参考》：
- AC-13 / AC-14 拖入图片解析后落盘 key 形态、同内容复用、同名不同内容共存；
- AC-15 取消解析/断连时清理已落盘图片；
- AC-16 / AC-17 外部图片回读路由与 unlink 引用保护；
- AC-23 load_session_ext_file 不会把图片读成文本；
- AC-24 扩展名与内容不一致的拖入图片被跳过；
- AC-26 外部拖入图片 10MB 上限；
- AC-27 / AC-29 会话隔离；
- resolve_ref_docs 图片分支（image-ext / image-asset / asset-folder）。
"""

import json
import re
from io import BytesIO
from urllib.parse import quote as urlquote

import pytest

import sources.webui.api_files as api_files_mod
import sources.webui.api_ask as api_ask_mod
from sources.webui import uploads


@pytest.fixture()
def session_env(tmp_path, monkeypatch):
    """Files/Ask Mixin 的 Handler 替身，SessionFiles 隔离到临时目录。"""
    monkeypatch.setattr(uploads, "SESSION_FILES_DIR", tmp_path / "SessionFiles")

    class Handler(api_files_mod.FilesApiMixin, api_ask_mod.AskApiMixin):
        def __init__(self, path="/", wfile=None):
            self.path = path
            self.headers = {}
            self.responses = []
            self.wfile = wfile if wfile is not None else BytesIO()
            self.status = None
            self.headers_sent = {}
            self.written = []

        def _send_json(self, obj, status=200):
            self.responses.append((obj, status))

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
                if ev.get("type") in ("result", "aborted", "error"):
                    return ev
            return None

    return uploads, Handler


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


def _parse(h, sid, files, task_id="t1"):
    body, ctype = _multipart(fields={"session_id": sid, "task_id": task_id},
                             files=files)
    h.headers["Content-Type"] = ctype
    return h._route_post_ask("/api/context/parse", body)


class _FailingStream:
    """第 fail_at 次写入起抛 BrokenPipeError，模拟前端取消/断连。"""

    def __init__(self, fail_at=2):
        self.fail_at = fail_at
        self.calls = 0
        self.buf = BytesIO()

    def write(self, data):
        self.calls += 1
        if self.calls >= self.fail_at:
            raise BrokenPipeError("client gone")
        self.buf.write(data)

    def flush(self):
        pass

    def getvalue(self):
        return self.buf.getvalue()


# ---- AC-13 / AC-14 落盘与 key 形态

def test_parse_image_saves_with_hash_key(session_env, png_bytes):
    uploads_mod, Handler = session_env
    h = Handler()
    _parse(h, "s1", [("cat.png", png_bytes)])
    res = h.result
    assert res["ok"] is True
    doc = res["docs"][0]
    assert doc["image"] is True and doc["size"] == len(png_bytes)
    assert re.match(r"^cat\.[0-9a-f]{8}\.png$", doc["key"])
    saved = uploads_mod.SESSION_FILES_DIR / "s1" / doc["key"]
    assert saved.read_bytes() == png_bytes
    # 进度事件包含 15/60/90
    pcts = [e["pct"] for e in h.events if e.get("type") == "progress"]
    assert pcts[:3] == [15, 60, 90]


def test_parse_same_content_reuses_key(session_env, png_bytes):
    uploads_mod, Handler = session_env
    h1 = Handler()
    _parse(h1, "s1", [("cat.png", png_bytes)])
    key1 = h1.result["docs"][0]["key"]
    h2 = Handler()
    _parse(h2, "s1", [("cat.png", png_bytes)])
    key2 = h2.result["docs"][0]["key"]
    assert key1 == key2
    files = list((uploads_mod.SESSION_FILES_DIR / "s1").iterdir())
    assert len(files) == 1


def test_parse_same_name_diff_content_coexist(session_env, png_bytes, jpeg_bytes):
    uploads_mod, Handler = session_env
    h1 = Handler()
    _parse(h1, "s1", [("pic.png", png_bytes)])
    h2 = Handler()
    _parse(h2, "s1", [("pic.png", png_bytes + b"\x00")])
    key1, key2 = h1.result["docs"][0]["key"], h2.result["docs"][0]["key"]
    assert key1 != key2
    assert (uploads_mod.SESSION_FILES_DIR / "s1" / key1).is_file()
    assert (uploads_mod.SESSION_FILES_DIR / "s1" / key2).is_file()


# ---- AC-24 / AC-26 校验

def test_parse_extension_mismatch_skipped(session_env, jpeg_bytes):
    uploads_mod, Handler = session_env
    h = Handler()
    _parse(h, "s1", [("wrong.png", jpeg_bytes)])
    res = h.result
    assert res["ok"] is True and res["docs"] == []
    assert res["skipped"][0]["reason"] == "扩展名与图片内容不一致"
    d = uploads_mod.SESSION_FILES_DIR / "s1"
    assert not d.exists() or not list(d.iterdir())


def test_parse_image_over_reference_limit_skipped(session_env, png_bytes, monkeypatch):
    from sources.imggen import image_io
    uploads_mod, Handler = session_env
    monkeypatch.setattr(image_io, "MAX_REFERENCE_IMAGE_BYTES", 16)
    h = Handler()
    _parse(h, "s1", [("cat.png", png_bytes)])
    res = h.result
    assert res["docs"] == []
    assert res["skipped"][0]["reason"] == "参考图片超过 10MB"


# ---- AC-15 取消清理

def test_parse_broken_pipe_cleans_saved_image(session_env, png_bytes):
    uploads_mod, Handler = session_env
    stream = _FailingStream(fail_at=2)   # 15% 写出后、60% 时断连
    h = Handler(wfile=stream)
    _parse(h, "s1", [("cat.png", png_bytes)], task_id="t9")
    d = uploads_mod.SESSION_FILES_DIR / "s1"
    assert not d.exists() or not list(d.iterdir())


# ---- AC-23 文本回读守卫

def test_load_session_ext_file_rejects_image_key(session_env, png_bytes):
    uploads_mod, _Handler = session_env
    key = uploads_mod.save_session_ext_image("s1", "cat.png", png_bytes)
    assert key and uploads_mod.load_session_ext_file("s1", key) is None
    assert uploads_mod.load_session_ext_image("s1", key) is not None


# ---- AC-16 / AC-17 回读路由

def _image_get(Handler, qs, if_none_match=None):
    h = Handler(f"/api/session_ext_image?{qs}")
    if if_none_match:
        h.headers["If-None-Match"] = if_none_match
    h._route_get_files("/api/session_ext_image")
    return h


def test_session_ext_image_returns_bytes(session_env, png_bytes):
    uploads_mod, Handler = session_env
    key = uploads_mod.save_session_ext_image("s1", "cat.png", png_bytes)
    h = _image_get(Handler, f"sid=s1&key={key}")
    assert h.status == 200
    assert h.headers_sent["Content-Type"] == "image/png"
    # 临时图片可能被外部工具覆盖：不允许 max-age 直接命中旧缓存，必须复验
    assert h.headers_sent["Cache-Control"] == "no-cache"
    assert h.headers_sent["ETag"]
    assert h.wfile.getvalue() == png_bytes


def test_session_ext_image_replaced_returns_new_bytes(session_env, png_bytes):
    """同名临时图片被外部覆盖后：旧 ETag 不再匹配，返回新内容而不是 304。"""
    uploads_mod, Handler = session_env
    key = uploads_mod.save_session_ext_image("s1", "cat.png", png_bytes)
    first = _image_get(Handler, f"sid=s1&key={key}")
    old_etag = first.headers_sent["ETag"]

    (uploads_mod.SESSION_FILES_DIR / "s1" / key).write_bytes(png_bytes + b"\x00")
    second = _image_get(Handler, f"sid=s1&key={key}", if_none_match=old_etag)
    assert second.status == 200
    assert second.wfile.getvalue() == png_bytes + b"\x00"
    assert second.headers_sent["ETag"] != old_etag
    # 内容未变时仍可 304 复用
    again = _image_get(Handler, f"sid=s1&key={key}",
                       if_none_match=second.headers_sent["ETag"])
    assert again.status == 304 and again.wfile.getvalue() == b""


def test_session_ext_image_missing_or_illegal_404(session_env, png_bytes):
    uploads_mod, Handler = session_env
    uploads_mod.save_session_ext_image("s1", "cat.png", png_bytes)
    for qs in ("sid=s1&key=cat.00000000.png", "sid=../evil&key=x.png",
               "sid=s1&key=../x.png"):
        h = _image_get(Handler, qs)
        assert h.responses[-1][1] == 404, qs


def test_session_ext_image_survives_restart(session_env, png_bytes):
    """AC-17：落盘 key 重新按 sid+key 回读（模拟重启后重新解析）。"""
    uploads_mod, Handler = session_env
    key = uploads_mod.save_session_ext_image("s1", "cat.png", png_bytes)
    # 清空内存态不影响落盘回读
    uploads._SESSION_DOC_CACHE.clear()
    h = _image_get(Handler, f"sid=s1&key={key}")
    assert h.wfile.getvalue() == png_bytes


# ---- AC-16 / AC-29 unlink

def _unlink(h, sid, key):
    return h._route_post_files("/api/session_ext_file/unlink",
                                json.dumps({"sid": sid, "key": key}).encode())


def test_unlink_deletes_unreferenced_image(session_env, png_bytes, monkeypatch):
    uploads_mod, Handler = session_env
    monkeypatch.setattr(api_files_mod, "is_session_ext_key_referenced",
                        lambda sid, key: False)
    key = uploads_mod.save_session_ext_image("s1", "cat.png", png_bytes)
    h = Handler()
    _unlink(h, "s1", key)
    assert h.responses[-1][0]["deleted"] is True
    assert not (uploads_mod.SESSION_FILES_DIR / "s1" / key).exists()


def test_unlink_keeps_referenced_image(session_env, png_bytes, monkeypatch):
    uploads_mod, Handler = session_env
    monkeypatch.setattr(api_files_mod, "is_session_ext_key_referenced",
                        lambda sid, key: True)
    key = uploads_mod.save_session_ext_image("s1", "cat.png", png_bytes)
    h = Handler()
    _unlink(h, "s1", key)
    obj = h.responses[-1][0]
    assert obj["ok"] is True and obj["deleted"] is False
    assert obj["reason"] == "referenced"
    assert (uploads_mod.SESSION_FILES_DIR / "s1" / key).is_file()


def test_unlink_in_session_a_keeps_session_b(session_env, png_bytes, monkeypatch):
    """AC-29：A 会话删除芯片不影响 B 会话中同内容图片。"""
    uploads_mod, Handler = session_env
    monkeypatch.setattr(api_files_mod, "is_session_ext_key_referenced",
                        lambda sid, key: False)
    ka = uploads_mod.save_session_ext_image("s1", "cat.png", png_bytes)
    kb = uploads_mod.save_session_ext_image("s2", "cat.png", png_bytes)
    assert ka == kb   # key 按内容哈希，两个会话同名同内容 key 相同
    h = Handler()
    _unlink(h, "s1", ka)
    assert not (uploads_mod.SESSION_FILES_DIR / "s1" / ka).exists()
    assert (uploads_mod.SESSION_FILES_DIR / "s2" / kb).is_file()


# ---- AC-27 会话隔离

def test_two_sessions_parse_same_image_isolated(session_env, png_bytes):
    uploads_mod, Handler = session_env
    h1, h2 = Handler(), Handler()
    _parse(h1, "s1", [("cat.png", png_bytes)], task_id="a")
    _parse(h2, "s2", [("cat.png", png_bytes)], task_id="b")
    k1 = h1.result["docs"][0]["key"]
    k2 = h2.result["docs"][0]["key"]
    assert (uploads_mod.SESSION_FILES_DIR / "s1" / k1).is_file()
    assert (uploads_mod.SESSION_FILES_DIR / "s2" / k2).is_file()


# ---- 无 key 时按原名兜底

def test_find_session_ext_by_name_image_suffix(session_env, png_bytes):
    uploads_mod, _Handler = session_env
    key = uploads_mod.save_session_ext_image("s1", "cat.png", png_bytes)
    hits = uploads_mod.find_session_ext_by_name("s1", "cat.png", ".png")
    assert hits == [key]


# ---- resolve_ref_docs 图片分支

def test_resolve_ref_ext_image_returns_image_path(session_env, png_bytes, tmp_path):
    uploads_mod, _Handler = session_env
    key = uploads_mod.save_session_ext_image("s1", "cat.png", png_bytes)
    out = uploads_mod.resolve_ref_docs(
        "s1", [{"name": "cat.png", "ref": True, "kind": "ext", "key": key}])
    assert out[0]["kind"] == "image-ext"
    assert out[0]["image_path"] == str(uploads_mod.load_session_ext_image("s1", key))
    assert "edit_image" in out[0]["text"] and "cat.png" in out[0]["text"]
    assert "text" in out[0] and not out[0]["text"].startswith("（引用的文件")


def test_resolve_ref_ext_image_missing_placeholder(session_env):
    uploads_mod, _Handler = session_env
    out = uploads_mod.resolve_ref_docs(
        "s1", [{"name": "gone.png", "ref": True, "kind": "ext",
                "key": "gone.00000000.png"}])
    assert out[0]["kind"] == "image-ext"
    assert "image_path" not in out[0]
    assert "重新拖入" in out[0]["text"]


def test_resolve_ref_asset_image(session_env, png_bytes, tmp_path):
    uploads_mod, _Handler = session_env
    root = tmp_path / "assets"
    root.mkdir()
    (root / "pic.png").write_bytes(png_bytes)
    out = uploads_mod.resolve_ref_docs(
        "s1", [{"name": "pic.png", "ref": True, "kind": "asset"}],
        assets_root=str(root))
    assert out[0]["kind"] == "image-asset"
    assert out[0]["image_path"] == str((root / "pic.png").resolve())
    assert "pic.png" in out[0]["text"]


def test_resolve_ref_asset_folder_mixes_text_and_images(session_env, png_bytes, tmp_path):
    uploads_mod, _Handler = session_env
    root = tmp_path / "assets"
    (root / "album").mkdir(parents=True)
    (root / "album" / "a.png").write_bytes(png_bytes)
    (root / "album" / "note.md").write_text("正文", encoding="utf-8")
    out = uploads_mod.resolve_ref_docs(
        "s1", [{"name": "album", "ref": True, "kind": "asset-folder"}],
        assets_root=str(root))
    entry = out[0]
    assert entry["text"] == "正文"
    assert [i["name"] for i in entry["image_paths"]] == ["album/a.png"]
    # 图片二进制未混入文本
    assert "PNG" not in entry["text"]


def test_resolve_ref_asset_folder_images_only_text_empty(session_env, png_bytes, tmp_path):
    uploads_mod, _Handler = session_env
    root = tmp_path / "assets"
    (root / "album").mkdir(parents=True)
    (root / "album" / "a.png").write_bytes(png_bytes)
    out = uploads_mod.resolve_ref_docs(
        "s1", [{"name": "album", "ref": True, "kind": "asset-folder"}],
        assets_root=str(root))
    assert out[0]["text"] == ""
    assert out[0]["image_paths"][0]["name"] == "album/a.png"


# ---- 富解析嵌套图片回读（外部附件「点击打开」查看链路）

def _mk_nested_image(uploads_mod, sub="报告.1234abcd", name="img.png",
                     data=None, sid="s1"):
    d = uploads_mod.SESSION_FILES_DIR / sid / "images" / sub
    d.mkdir(parents=True, exist_ok=True)
    (d / name).write_bytes(data if data is not None else b"PNGDATA")
    return f"images/{sub}/{name}"


def test_load_session_ext_rel_image_returns_nested_path(session_env):
    uploads_mod, _Handler = session_env
    rel = _mk_nested_image(uploads_mod)
    p = uploads_mod.load_session_ext_rel_image("s1", rel)
    assert p is not None and p.is_file() and p.name == "img.png"


def test_load_session_ext_rel_image_supports_spaced_subdir(session_env):
    """子目录名含空格/括号（资产重名后缀风格）：路由 unquote 后按原始名命中。"""
    uploads_mod, _Handler = session_env
    rel = _mk_nested_image(uploads_mod, sub="报告 (1)")
    p = uploads_mod.load_session_ext_rel_image("s1", rel)
    assert p is not None and p.is_file() and p.name == "img.png"


def test_load_session_ext_rel_image_rejects_illegal(session_env):
    uploads_mod, _Handler = session_env
    _mk_nested_image(uploads_mod)
    for rel in ("images/../x.png",                    # 穿越段
                "images/./img.png",                   # 当前段
                "images//img.png",                    # 空段
                "images/报告.1234abcd/img.txt",       # 非图片扩展名
                "notes/报告.1234abcd/img.png",        # 非 images/ 前缀
                "images/报告.1234abcd/none.png"):     # 文件不存在
        assert uploads_mod.load_session_ext_rel_image("s1", rel) is None, rel
    # 反斜杠被归一化为路径分隔符（resolve + relative_to 仍约束在 images 根内）
    p = uploads_mod.load_session_ext_rel_image("s1", "images/报告.1234abcd\\img.png")
    assert p is not None and p.name == "img.png"
    # 非法 sid 与非字符串入参
    assert uploads_mod.load_session_ext_rel_image(
        "../s1", "images/报告.1234abcd/img.png") is None
    assert uploads_mod.load_session_ext_rel_image("s1", None) is None


def test_session_ext_image_nested_key_serves_bytes(session_env, png_bytes):
    """富解析 md 的 images/<子目录>/<文件> 引用经回读路由正常出图。"""
    uploads_mod, Handler = session_env
    rel = _mk_nested_image(uploads_mod, data=png_bytes)
    h = _image_get(Handler, "sid=s1&key=" + urlquote(rel, safe=""))
    assert h.status == 200
    assert h.headers_sent["Content-Type"] == "image/png"
    assert h.wfile.getvalue() == png_bytes


def test_session_ext_image_nested_key_missing_404(session_env):
    uploads_mod, Handler = session_env
    _mk_nested_image(uploads_mod)
    h = _image_get(Handler, "sid=s1&key="
                   + urlquote("images/报告.1234abcd/none.png", safe=""))
    assert h.responses[-1][1] == 404


def test_session_ext_image_nested_key_skips_assets_fallback(session_env, tmp_path,
                                                            monkeypatch):
    """嵌套 key 不走资产目录平铺兜底（布局不对应，直接 404），平铺 key 兜底不受影响。"""
    uploads_mod, Handler = session_env
    _mk_nested_image(uploads_mod)
    root = tmp_path / "assets"
    root.mkdir()
    (root / "images").mkdir()
    (root / "images" / "flat.png").write_bytes(b"ASSET")
    import sources.webui.api_files as af
    monkeypatch.setattr(af, "_assets_root", lambda sid: root)
    # 嵌套 key：SessionFiles 缺文件 → 404，不落到资产目录
    h = _image_get(Handler, "sid=s1&key="
                   + urlquote("images/报告.1234abcd/none.png", safe=""))
    assert h.responses[-1][1] == 404
    # 平铺 key：SessionFiles 缺文件 → 资产目录 images/<key> 兜底命中
    h2 = _image_get(Handler, "sid=s1&key=flat.png")
    assert h2.status == 200 and h2.wfile.getvalue() == b"ASSET"
