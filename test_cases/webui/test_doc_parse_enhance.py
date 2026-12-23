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
"""「上传解析开关与富解析链路」链路测试。

覆盖 Spec《上传解析开关与富解析链路》验收标准：
- enhance 字段透传与向后兼容（AC-31）：缺省轻量、true 富解析；
- 聊天框链路：图片落盘 SessionFiles/<sid>/images/<stem>.<hash8>/、md 引用改写、
  同名不同内容隔离（AC-8/9/11/12）；
- 清理链路：解析中取消与解析后删除均联动清理图片子目录（AC-17~20）；
- 资产面板链路：图片落盘 <目标目录>/images/<stem>/（AC-23/24）、zip 递归（AC-27）；
- 错误降级（AC-30）与进度映射单调不回退（AC-33）；
- 偏好持久化 docParse 键（AC-3 后端部分）。
"""

import hashlib
import json
import zipfile
from io import BytesIO

import pytest

from sources.webui import api_ask, api_assets, uiprefs, uploads


# ============================== 公共辅助 ==============================

@pytest.fixture()
def sf_root(tmp_path, monkeypatch):
    """SESSION_FILES_DIR 指向临时目录（session_ext_dir 等函数读取模块全局）。"""
    d = tmp_path / "SessionFiles"
    monkeypatch.setattr(uploads, "SESSION_FILES_DIR", d)
    return d


def _fake_word_convert(monkeypatch, captured, text_by_content):
    """伪造 word_to_md.convert_word_to_md：save_images=True 时在
    images_root/<stem>/ 落一张图片并在页文本中引用 ../images/<stem>/image_1.png；
    False 时输出 [图片] 占位。text_by_content 按 payload 区分文本内容。"""

    def fake_convert(raw_path, out_dir=None, images_root=None, convert_dir=None,
                     save_images=False, translate=False, progress=None):
        captured.append({"save_images": save_images, "translate": translate})
        stem = raw_path.stem
        out_dir.mkdir(parents=True, exist_ok=True)
        payload = raw_path.read_bytes()
        body = text_by_content(payload)
        if save_images:
            img_dir = images_root / stem
            img_dir.mkdir(parents=True, exist_ok=True)
            (img_dir / "image_1.png").write_bytes(b"PNG-" + payload)
            body += f"\n\n![图片1](../images/{stem}/image_1.png)"
        else:
            body += "\n\n[图片]"
        page = out_dir / f"{stem}_page_001.md"
        page.write_text(body, encoding="utf-8")
        if progress:
            progress(0.6)
            progress(0.9)
        return [page]

    monkeypatch.setattr(uploads.word_to_md, "convert_word_to_md", fake_convert)
    return captured


# ============================== uploads 层：富解析图片落盘与引用改写 ==============================

def test_enhance_word_relocates_images_and_rewrites_refs(sf_root, tmp_path,
                                                         monkeypatch):
    """AC-8/9/11：富解析提取图片+翻译，图片落盘 images/<stem>.<hash8>/ 且引用改写。"""
    captured = _fake_word_convert(monkeypatch, [], lambda p: "正文")
    work = tmp_path / "work"
    work.mkdir()
    dest = sf_root / "s1" / "images"

    text, sub = uploads._extract_context_file_text(
        "报告.docx", b"v1", work, save_images=True, translate=True,
        images_dest_root=dest)

    assert captured == [{"save_images": True, "translate": True}]
    # 子目录名 = <stem>.<hash8>，hash8 与改写前文本哈希同源
    pre_text = "正文\n\n![图片1](../images/报告/image_1.png)"
    h8 = hashlib.md5(pre_text.encode("utf-8")).hexdigest()[:8]
    assert sub == f"报告.{h8}"
    # 图片已迁移到最终目录，引用同步改写
    assert (dest / sub / "image_1.png").read_bytes() == b"PNG-v1"
    assert f"![图片1](images/{sub}/image_1.png)" in text
    assert "../images/" not in text
    # work_dir 内临时图片目录已迁走
    assert not (work / "images" / "报告").exists()


def test_enhance_same_name_different_content_isolated(sf_root, tmp_path,
                                                      monkeypatch):
    """AC-12：同名不同内容两次上传，文本 hash8 不同，图片子目录互不覆盖。"""
    _fake_word_convert(monkeypatch, [], lambda p: f"正文-{p.decode()}")
    dest = sf_root / "s1" / "images"

    work1 = tmp_path / "w1"; work1.mkdir()
    _, sub1 = uploads._extract_context_file_text(
        "报告.docx", b"v1", work1, save_images=True, translate=True,
        images_dest_root=dest)
    work2 = tmp_path / "w2"; work2.mkdir()
    _, sub2 = uploads._extract_context_file_text(
        "报告.docx", b"v2", work2, save_images=True, translate=True,
        images_dest_root=dest)

    assert sub1 != sub2
    assert (dest / sub1 / "image_1.png").read_bytes() == b"PNG-v1"
    assert (dest / sub2 / "image_1.png").read_bytes() == b"PNG-v2"


def test_enhance_explicit_dest_name_for_assets(sf_root, tmp_path, monkeypatch):
    """AC-23/24（uploads 层）：images_dest_name 显式给出时子目录名直接使用。"""
    _fake_word_convert(monkeypatch, [], lambda p: "正文")
    work = tmp_path / "work"; work.mkdir()
    dest = sf_root / "assets" / "images"

    text, sub = uploads._extract_context_file_text(
        "报告.docx", b"v1", work, save_images=True, translate=True,
        images_dest_root=dest, images_dest_name="报告")

    assert sub == "报告"
    assert (dest / "报告" / "image_1.png").exists()
    assert "![图片1](images/报告/image_1.png)" in text


def test_relocate_ref_encodes_space_and_parens(tmp_path):
    """AC-35：资产重名后缀「 (1)」等含空格/括号的图片子目录，落盘 md 引用按
    URL 规范编码（空格→%20、括号→%28/%29），磁盘目录仍用原始名。"""
    work = tmp_path / "work"
    img_dir = work / "images" / "报告"
    img_dir.mkdir(parents=True)
    (img_dir / "image_1.png").write_bytes(b"PNG")
    text = "正文\n\n![图片1](../images/报告/image_1.png)"
    dest = tmp_path / "dest" / "images"

    new_text, sub = uploads._relocate_context_images(
        "报告.docx", work, text, dest, "报告 (1)")

    assert sub == "报告 (1)"
    assert (dest / "报告 (1)" / "image_1.png").is_file()
    assert "![图片1](images/报告%20%281%29/image_1.png)" in new_text
    assert " (1)" not in new_text


def test_encode_md_image_url_encodes_space_and_parens_only():
    """空格与括号编码为 %20/%28/%29；中文等非 ASCII 字符保留原样。"""
    assert uploads.encode_md_image_url(
        "images/报告 (1)/a.png") == "images/报告%20%281%29/a.png"
    assert uploads.encode_md_image_url("images/中文/a.png") == "images/中文/a.png"
    assert uploads.encode_md_image_url(None) is None


def test_enhance_without_dest_root_degrades_to_light(tmp_path, monkeypatch):
    """无 images_dest_root 时退化为轻量档位，避免产出悬空图片引用。"""
    captured = _fake_word_convert(monkeypatch, [], lambda p: "正文")
    work = tmp_path / "work"; work.mkdir()

    text, sub = uploads._extract_context_file_text(
        "报告.docx", b"v1", work, save_images=True, translate=True,
        images_dest_root=None)

    assert captured == [{"save_images": False, "translate": True}]
    assert sub is None
    assert "[图片]" in text


def test_enhance_fallback_on_parser_failure(tmp_path, monkeypatch):
    """AC-30：富解析失败自动降级轻量档位重试，文件仍解析成功，进度不回退。"""
    attempts = []

    def fake_convert(raw_path, out_dir=None, images_root=None, convert_dir=None,
                     save_images=False, translate=False, progress=None):
        attempts.append((save_images, translate))
        if save_images:
            raise RuntimeError("vision model down")
        out_dir.mkdir(parents=True, exist_ok=True)
        page = out_dir / f"{raw_path.stem}_page_001.md"
        page.write_text("正文\n\n[图片]", encoding="utf-8")
        return [page]

    monkeypatch.setattr(uploads.word_to_md, "convert_word_to_md", fake_convert)
    work = tmp_path / "work"; work.mkdir()
    dest = tmp_path / "dest"
    pcts = []

    text, sub = uploads._extract_context_file_text(
        "报告.docx", b"v1", work, progress=pcts.append,
        save_images=True, translate=True, images_dest_root=dest)

    assert attempts == [(True, True), (False, False)]
    assert sub is None
    assert "[图片]" in text
    assert pcts == sorted(pcts)   # 进度单调递增、不回退


def test_translate_progress_mapped_and_monotonic(tmp_path, monkeypatch):
    """AC-33：解析器 0~1 回调映射到 30~65（翻译档）/30~50（轻量），单调递增。"""
    _fake_word_convert(monkeypatch, [], lambda p: "正文")

    pcts = []
    work = tmp_path / "w1"; work.mkdir()
    uploads._extract_context_file_text(
        "报告.docx", b"v1", work, progress=pcts.append,
        save_images=True, translate=True,
        images_dest_root=tmp_path / "dest")
    assert pcts == [15, 30, 51, 62, 65, 70]
    assert pcts == sorted(pcts)

    pcts2 = []
    work2 = tmp_path / "w2"; work2.mkdir()
    uploads._extract_context_file_text(
        "报告.docx", b"v1", work2, progress=pcts2.append)
    assert pcts2 == [15, 30, 42, 48, 50, 70]
    assert pcts2 == sorted(pcts2)


# ============================== 清理链路 ==============================

def test_delete_session_ext_file_cleans_images(sf_root):
    """AC-18/20：删除富解析 .md key 联动清理 images/<stem>.<hash8>/；
    轻量 .md（目录不存在）幂等无副作用。"""
    d = uploads.session_ext_dir("s1")
    uploads.atomic_write_text(d / "报告.abc12345.md", "x")
    img_dir = d / "images" / "报告.abc12345"
    img_dir.mkdir(parents=True)
    (img_dir / "image_1.png").write_bytes(b"1")

    assert uploads.delete_session_ext_file("s1", "报告.abc12345.md") is True
    assert not (d / "报告.abc12345.md").exists()
    assert not img_dir.exists()

    uploads.atomic_write_text(d / "笔记.0000aaaa.md", "y")
    assert uploads.delete_session_ext_file("s1", "笔记.0000aaaa.md") is True
    assert not (d / "笔记.0000aaaa.md").exists()


def test_delete_session_ext_image_key_skips_cleanup(sf_root):
    """AC-19：独立图片 key 不匹配 .md 模式，不触发任何 images/ 目录清理。"""
    d = uploads.session_ext_dir("s1")
    uploads.atomic_write_bytes(d / "p.png", b"PNG")
    stray = d / "images" / "p.1234abcd"
    stray.mkdir(parents=True)
    (stray / "image_1.png").write_bytes(b"1")

    assert uploads.delete_session_ext_file("s1", "p.png") is True
    assert not (d / "p.png").exists()
    assert stray.exists()   # 同名目录不受影响


def test_save_session_ext_file_as_explicit_key(sf_root):
    """save_session_ext_file_as：按显式 key 落盘，幂等，非法 key 拒绝。"""
    assert uploads.save_session_ext_file_as("s1", "报告.abc12345.md", "内容") \
        == "报告.abc12345.md"
    p = uploads.session_ext_dir("s1") / "报告.abc12345.md"
    assert p.read_text(encoding="utf-8") == "内容"
    # 幂等：同 key 重传不覆盖
    assert uploads.save_session_ext_file_as("s1", "报告.abc12345.md", "新内容") \
        == "报告.abc12345.md"
    assert p.read_text(encoding="utf-8") == "内容"
    # 非法 key：路径穿越 / 非 .md
    assert uploads.save_session_ext_file_as("s1", "../x.md", "v") is None
    assert uploads.save_session_ext_file_as("s1", "a.png", "v") is None


# ============================== zip 递归富解析 ==============================

def test_zip_members_rich_convert(tmp_path, monkeypatch):
    """AC-27：zip 内 doc/docx/pdf 成员走富解析（save_images+translate），
    图片落盘到 md 同级 images/<stem>/；.md 成员直存不受影响。"""
    calls = []

    def fake_extract(name, payload, work_dir, **kw):
        calls.append((name, kw))
        return "富文本", None

    monkeypatch.setattr(uploads, "_extract_context_file_text", fake_extract)
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("a.docx", b"A")
        zf.writestr("sub/b.pdf", b"B")
        zf.writestr("c.md", "文本")
    skipped = []
    dest = tmp_path / "dest"
    uploads._process_zip_upload(buf.getvalue(), dest, skipped, save_images=True)

    assert skipped == []
    assert [n for n, _ in calls] == ["a.docx", "b.pdf"]
    for name, kw in calls:
        assert kw["save_images"] is True and kw["translate"] is True
        stem = name.rsplit(".", 1)[0]
        assert kw["images_dest_name"] == stem
    assert calls[0][1]["images_dest_root"] == dest / "images"
    assert calls[1][1]["images_dest_root"] == dest / "sub" / "images"
    assert (dest / "a.md").read_text(encoding="utf-8") == "富文本"
    assert (dest / "sub" / "b.md").read_text(encoding="utf-8") == "富文本"
    assert (dest / "c.md").read_text(encoding="utf-8") == "文本"


# ============================== /api/context/parse 路由 ==============================

@pytest.fixture()
def parse_env(tmp_path, monkeypatch):
    """AskApiMixin Handler 替身；SessionFiles 与常量小型化。"""
    sf = tmp_path / "SessionFiles"
    monkeypatch.setattr(uploads, "SESSION_FILES_DIR", sf)
    monkeypatch.setattr(api_ask, "CONTEXT_MAX_UPLOAD_BYTES", 1024)
    monkeypatch.setattr(api_ask, "CONTEXT_MAX_TEXT_CHARS", 500)
    monkeypatch.setattr(api_ask, "CONTEXT_EXTENSIONS",
                        {".md", ".doc", ".docx", ".pdf"})

    class Handler(api_ask.AskApiMixin):
        def __init__(self):
            self.headers = {}
            self.responses = []
            self.wfile = BytesIO()

        def _send_json(self, obj, status=200):
            self.responses.append((obj, status))

        def send_response(self, status):
            pass

        def send_header(self, *a):
            pass

        def end_headers(self):
            pass

        @property
        def events(self):
            out = []
            for line in self.wfile.getvalue().decode("utf-8").splitlines():
                line = line.strip()
                if line:
                    out.append(json.loads(line))
            return out

    return sf, Handler


def _multipart(files, fields=None, boundary="TESTBOUND"):
    body = BytesIO()
    for name, content in files:
        body.write(f"--{boundary}\r\n".encode())
        body.write(
            f'Content-Disposition: form-data; name="files"; filename="{name}"\r\n'
            "Content-Type: application/octet-stream\r\n\r\n".encode())
        body.write(content)
        body.write(b"\r\n")
    for k, v in (fields or {}).items():
        body.write(f"--{boundary}\r\n".encode())
        body.write(f'Content-Disposition: form-data; name="{k}"\r\n\r\n'.encode())
        body.write(str(v).encode())
        body.write(b"\r\n")
    body.write(f"--{boundary}--\r\n".encode())
    return body.getvalue(), f"multipart/form-data; boundary={boundary}"


def test_parse_route_enhance_default_off(parse_env, monkeypatch):
    """AC-31：enhance 字段缺省时走轻量档位（向后兼容）。"""
    sf, Handler = parse_env
    captured = {}

    def fake_extract(name, payload, work_dir, progress=None, should_stop=None,
                     **kw):
        captured.update(kw)
        return "文本", None

    monkeypatch.setattr(api_ask, "_extract_context_file_text", fake_extract)
    body, ctype = _multipart([("a.docx", b"X")],
                             {"task_id": "t1", "session_id": "s1"})
    h = Handler()
    h.headers["Content-Type"] = ctype
    h._route_post_ask("/api/context/parse", body)

    assert captured["save_images"] is False
    assert captured["translate"] is False
    assert captured["images_dest_root"] is None
    assert h.events[-1]["type"] == "result"


def test_parse_route_enhance_true_flows_and_key_hash8(parse_env, monkeypatch):
    """AC-8/9/11（路由层）：enhance=true 时富解析参数透传，key 与图片目录同名。"""
    sf, Handler = parse_env
    captured = {}

    def fake_extract(name, payload, work_dir, progress=None, should_stop=None,
                     **kw):
        captured.update(kw)
        # 模拟富解析：图片目录已迁移，返回子目录名
        sub = "a.abc12345"
        img_dir = kw["images_dest_root"] / sub
        img_dir.mkdir(parents=True, exist_ok=True)
        (img_dir / "image_1.png").write_bytes(b"PNG")
        return "正文\n\n![图片1](images/a.abc12345/image_1.png)", sub

    monkeypatch.setattr(api_ask, "_extract_context_file_text", fake_extract)
    body, ctype = _multipart(
        [("a.docx", b"X")],
        {"task_id": "t2", "session_id": "s1", "enhance": "true"})
    h = Handler()
    h.headers["Content-Type"] = ctype
    h._route_post_ask("/api/context/parse", body)

    assert captured["save_images"] is True
    assert captured["translate"] is True
    assert captured["images_dest_root"] == sf / "s1" / "images"
    # key = <stem>.<hash8>.md 落盘，与图片目录同名
    assert (sf / "s1" / "a.abc12345.md").is_file()
    assert (sf / "s1" / "images" / "a.abc12345" / "image_1.png").is_file()
    result = h.events[-1]
    assert result["type"] == "result"
    assert result["docs"][0]["key"] == "a.abc12345.md"


def test_cancel_purges_keys_and_image_dirs(parse_env, monkeypatch):
    """AC-17：解析中取消时，已落盘的 .md key 与内嵌图片子目录一并删除。"""
    sf, Handler = parse_env

    def fake_extract(name, payload, work_dir, progress=None, should_stop=None,
                     **kw):
        if name == "a.docx":
            sub = "a.deadbeef"
            img_dir = kw["images_dest_root"] / sub
            img_dir.mkdir(parents=True, exist_ok=True)
            (img_dir / "image_1.png").write_bytes(b"PNG")
            return "文本A", sub
        # 第二个文件解析中用户点 ×：走 cancel 路由设置停止标记
        h2 = Handler()
        h2._route_post_ask("/api/context/parse/cancel",
                           json.dumps({"task_id": "t3"}).encode("utf-8"))
        assert h2.responses[-1][0]["ok"] is True
        if should_stop is not None and should_stop():
            raise uploads.ParseAborted(name)
        raise AssertionError("停止标记未生效")

    monkeypatch.setattr(api_ask, "_extract_context_file_text", fake_extract)
    body, ctype = _multipart(
        [("a.docx", b"A"), ("b.md", b"B")],
        {"task_id": "t3", "session_id": "s1", "enhance": "true"})
    h = Handler()
    h.headers["Content-Type"] = ctype
    h._route_post_ask("/api/context/parse", body)

    types = [e["type"] for e in h.events]
    assert "aborted" in types
    # SessionFiles 下不留残留：key 与图片子目录都被清理
    session_dir = sf / "s1"
    remaining = [p for p in session_dir.rglob("*")] if session_dir.exists() else []
    assert remaining == []


# ============================== /api/assets/<sid>/upload 路由 ==============================

@pytest.fixture()
def assets_env(tmp_path, monkeypatch):
    """AssetsApiMixin Handler 替身，资产根指向临时目录。"""
    root = tmp_path / "assets"
    root.mkdir()
    monkeypatch.setattr(api_assets, "_assets_root",
                        lambda sid: root if sid == "s1" else None)

    class Handler(api_assets.AssetsApiMixin):
        def __init__(self):
            self.path = "/"
            self.headers = {}
            self.responses = []
            self.wfile = BytesIO()

        def _send_json(self, obj, status=200):
            self.responses.append((obj, status))

        def send_response(self, status):
            pass

        def send_header(self, *a):
            pass

        def end_headers(self):
            pass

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

    return root, Handler


def test_assets_upload_enhance_true_rich_parse(assets_env, monkeypatch):
    """AC-23/24：enhance=true 时图片落盘 <目标目录>/images/<stem>/，引用正确。"""
    root, Handler = assets_env
    captured = []

    def fake_convert(raw_path, out_dir=None, images_root=None, convert_dir=None,
                     save_images=False, translate=False, progress=None):
        captured.append((save_images, translate))
        stem = raw_path.stem
        out_dir.mkdir(parents=True, exist_ok=True)
        img_dir = images_root / stem
        img_dir.mkdir(parents=True, exist_ok=True)
        (img_dir / "image_1.png").write_bytes(b"PNG")
        page = out_dir / f"{stem}_page_001.md"
        page.write_text(f"正文\n\n![图片1](../images/{stem}/image_1.png)",
                        encoding="utf-8")
        return [page]

    monkeypatch.setattr(uploads.word_to_md, "convert_word_to_md", fake_convert)
    body, ctype = _multipart([("report.docx", b"X")],
                             {"task_id": "t1", "enhance": "true"})
    h = Handler()
    h.headers["Content-Type"] = ctype
    h._route_post_assets("/api/assets/s1/upload", body)

    obj = h.result
    assert obj["ok"] is True, obj["skipped"]
    assert captured == [(True, True)]
    assert "report.md" in obj["uploaded"]
    md = (root / "report.md").read_text(encoding="utf-8")
    assert "![图片1](images/report/image_1.png)" in md
    assert (root / "images" / "report" / "image_1.png").read_bytes() == b"PNG"


def test_assets_upload_enhance_default_off(assets_env, monkeypatch):
    """AC-22/31：enhance 缺省时轻量档位，资产目录无 images 子目录。"""
    root, Handler = assets_env
    captured = []

    def fake_convert(raw_path, out_dir=None, images_root=None, convert_dir=None,
                     save_images=False, translate=False, progress=None):
        captured.append((save_images, translate))
        out_dir.mkdir(parents=True, exist_ok=True)
        page = out_dir / f"{raw_path.stem}_page_001.md"
        page.write_text("正文\n\n[图片]", encoding="utf-8")
        return [page]

    monkeypatch.setattr(uploads.word_to_md, "convert_word_to_md", fake_convert)
    body, ctype = _multipart([("report.docx", b"X")], {"task_id": "t2"})
    h = Handler()
    h.headers["Content-Type"] = ctype
    h._route_post_assets("/api/assets/s1/upload", body)

    obj = h.result
    assert obj["ok"] is True, obj["skipped"]
    assert captured == [(False, False)]
    assert not (root / "images").exists()


# ============================== UI 偏好持久化 ==============================

def test_session_prefs_doc_parse_roundtrip(tmp_path, monkeypatch):
    """AC-3（后端部分）：docParse 随会话配置独立落盘并可回读。"""
    from sources.webui import sessions
    monkeypatch.setattr(uiprefs, "_UI_PREFS_FILE", tmp_path / "ui_prefs.json")
    monkeypatch.setattr(sessions, "_SESSIONS_FILE", tmp_path / "sessions.json")
    monkeypatch.setattr(sessions, "ASSETS_DIR", tmp_path / "assets")
    (tmp_path / "sessions.json").write_text(json.dumps({"sessions": [
        {"id": "s1", "name": "会话", "messages": []}]}), encoding="utf-8")
    assert uiprefs.load_session_prefs("s1")["docParse"] is False
    uiprefs.save_session_prefs("s1", {"docParse": True})
    assert uiprefs.load_session_prefs("s1")["docParse"] is True
    # 只更新传入字段：docParse 不被其他保存抹掉
    uiprefs.save_session_prefs("s1", {"mode": "auto"})
    prefs = uiprefs.load_session_prefs("s1")
    assert prefs["docParse"] is True
    assert prefs["mode"] == "auto"
