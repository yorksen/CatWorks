"""uploads 转换链路、zip 解压与 context/parse 路由测试。

覆盖以下两份 spec 的验收标准：

《附件与引用上下文》：
- doc/docx/pdf 轻量转换链路（_extract_context_file_text，enhance=False）；
- context/parse 拒绝非 .md/.doc/.docx/.pdf、超过 20MB 的文件，并在响应中给出 error；
- 正文超 20000 字符截断（外部附件落盘 spec 沿用此既有约束）；
- 落盘重名文件自动追加 (N) 后缀（_unique_path）。

《外部附件落盘与文档标题标识》：
- zip 上传完整还原目录结构，嵌套 zip 被继续解压，恶意路径条目被拦截；
- 同名不同内容共存（key 含哈希）；
- 中文文件名（含空格/特殊字符）可正常落盘、回读；
- 落盘失败不影响附件解析结果返回与正常问答。
"""

import json
import os
import sys
import zipfile
from io import BytesIO
from pathlib import Path

import pytest

from sources.webui import uploads


@pytest.fixture()
def sess_files(tmp_path, monkeypatch):
    """把 SessionFiles 目录指向临时路径。"""
    monkeypatch.setattr(uploads, "SESSION_FILES_DIR", tmp_path / "SessionFiles")
    return uploads


# ---- _extract_context_file_text：轻量转换链路

def test_extract_md_direct_utf8(tmp_path):
    """ .md 直接按 UTF-8 解码。"""
    d = tmp_path / "w"
    d.mkdir()
    text = uploads._extract_context_file_text("笔记.md", "中文正文".encode("utf-8"), d)
    assert text == "中文正文"


def test_extract_docx_calls_convert_with_enhance_false(tmp_path, monkeypatch):
    """.docx 走 word_to_md.convert_word_to_md，enhance=False，按页序拼接。"""
    d = tmp_path / "w"
    d.mkdir()
    captured = {}

    def fake_convert(raw_path, out_dir, images_root, convert_dir, enhance):
        captured["enhance"] = enhance
        captured["out_dir"] = out_dir
        captured["images_root"] = images_root
        captured["convert_dir"] = convert_dir
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "page_2.md").write_text("第二页", encoding="utf-8")
        (out_dir / "page_1.md").write_text("第一页", encoding="utf-8")
        return [out_dir / "page_1.md", out_dir / "page_2.md"]

    monkeypatch.setattr(uploads.word_to_md, "convert_word_to_md", fake_convert)
    text = uploads._extract_context_file_text("报告.docx", b"fake", d)
    assert text == "第一页\n\n第二页"
    assert captured["enhance"] is False
    assert captured["out_dir"] == d / "md"
    assert captured["images_root"] == d / "images"
    assert captured["convert_dir"] == d / "convert"


def test_extract_pdf_light_conversion(tmp_path, monkeypatch):
    """AC-10：.pdf 走 pdf_to_md.convert_pdf_to_md，enhance=False，按页序拼接。"""
    d = tmp_path / "w"
    d.mkdir()
    captured = {}

    def fake_convert(raw_path, out_dir, images_root, enhance):
        captured.update(enhance=enhance, out_dir=out_dir, images_root=images_root)
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "x_page_002.md").write_text("第二页", encoding="utf-8")
        (out_dir / "x_page_001.md").write_text("第一页", encoding="utf-8")
        # 故意乱序返回，验证按页码排序拼接
        return [out_dir / "x_page_002.md", out_dir / "x_page_001.md"]

    monkeypatch.setattr(uploads.pdf_to_md, "convert_pdf_to_md", fake_convert)
    text = uploads._extract_context_file_text("报告.pdf", b"%PDF-1.4", d)

    assert text == "第一页\n\n第二页"
    assert captured["enhance"] is False
    assert captured["out_dir"] == d / "md"
    assert captured["images_root"] == d / "images"


def test_extract_unsupported_extension_raises(tmp_path):
    d = tmp_path / "w"
    d.mkdir()
    with pytest.raises(ValueError, match="不支持的扩展名"):
        uploads._extract_context_file_text("a.txt", b"x", d)


# ---- _unique_path：重名追加 (N) 后缀

def test_unique_path_appends_counter(tmp_path):
    (tmp_path / "a.md").write_text("x", encoding="utf-8")
    assert uploads._unique_path(tmp_path, "a.md").name == "a (1).md"
    (tmp_path / "a (1).md").write_text("x", encoding="utf-8")
    assert uploads._unique_path(tmp_path, "a.md").name == "a (2).md"
    assert uploads._unique_path(tmp_path, "b.md").name == "b.md"


# ---- _safe_upload_rel_path：路径穿越防护

def test_safe_upload_rel_path_keeps_subdirs(tmp_path):
    target, rel = uploads._safe_upload_rel_path("A/B/c.md", tmp_path)
    assert target == tmp_path / "A" / "B" / "c.md"
    assert rel == "A/B/c.md"


def test_safe_upload_rel_path_rejects_traversal(tmp_path):
    assert uploads._safe_upload_rel_path("../evil.md", tmp_path) == (None, None)
    assert uploads._safe_upload_rel_path("a/../../b.md", tmp_path) == (None, None)
    # 前导斜杠被剥落后仍在 target_dir 内，不算越界
    target, rel = uploads._safe_upload_rel_path("/abs.md", tmp_path)
    assert target == tmp_path / "abs.md" and rel == "abs.md"


def test_safe_upload_rel_path_strips_dot_segments(tmp_path):
    target, rel = uploads._safe_upload_rel_path("./A//b.md", tmp_path)
    assert rel == "A/b.md"


# ---- _process_zip_upload：还原结构、嵌套解压、恶意拦截

def test_process_zip_restores_structure(tmp_path):
    skipped = []
    dest = tmp_path / "dest"
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("a.md", "hello")
        zf.writestr("sub/b.md", "nested")
    uploads._process_zip_upload(buf.getvalue(), dest, skipped)
    assert (dest / "a.md").read_text(encoding="utf-8") == "hello"
    assert (dest / "sub" / "b.md").read_text(encoding="utf-8") == "nested"
    assert skipped == []


def test_process_zip_nested_zip_extracted(tmp_path):
    skipped = []
    dest = tmp_path / "dest"
    inner = BytesIO()
    with zipfile.ZipFile(inner, "w") as zf:
        zf.writestr("c.md", "nested")
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("archive.zip", inner.getvalue())
    uploads._process_zip_upload(buf.getvalue(), dest, skipped)
    assert (dest / "archive" / "c.md").read_text(encoding="utf-8") == "nested"
    assert skipped == []


def test_process_zip_malicious_path_intercepted(tmp_path):
    """前导 ../ 的 Zip Slip 条目被中性化：不会逃逸到 dest_dir 之外。"""
    skipped = []
    dest = tmp_path / "dest"
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("../../evil.md", "bad")
    uploads._process_zip_upload(buf.getvalue(), dest, skipped)
    # dest_dir 之外不产生文件（前导 ../ 被剥离，落到 dest 内）
    assert not (tmp_path / "evil.md").exists()
    assert (dest / "evil.md").read_text(encoding="utf-8") == "bad"


def test_process_zip_mid_path_traversal_rejected(tmp_path):
    """路径中间含 .. 的条目越界，进 skipped 且不写盘。"""
    skipped = []
    dest = tmp_path / "dest"
    dest.mkdir()
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("a/../../evil.md", "bad")
    uploads._process_zip_upload(buf.getvalue(), dest, skipped)
    assert len(skipped) == 1
    assert "路径越界" in skipped[0]["reason"]
    assert not (tmp_path / "evil.md").exists()


def test_process_zip_unsupported_type_skipped(tmp_path):
    skipped = []
    dest = tmp_path / "dest"
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("a.png", b"data")
    uploads._process_zip_upload(buf.getvalue(), dest, skipped)
    assert len(skipped) == 1
    assert "不支持" in skipped[0]["reason"]


def test_process_zip_bad_zip_reported(tmp_path):
    skipped = []
    uploads._process_zip_upload(b"not a zip", tmp_path / "dest", skipped)
    assert len(skipped) == 1
    assert "不是有效的 ZIP" in skipped[0]["reason"]


def test_process_zip_docx_converted_to_md(tmp_path, monkeypatch):
    """zip 中的 docx 转换为 .md 写入。"""
    skipped = []
    dest = tmp_path / "dest"
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("report.docx", b"fake")
    monkeypatch.setattr(uploads.doc_to_md, "convert_docx_to_md",
                        lambda p: "转换后的md")
    uploads._process_zip_upload(buf.getvalue(), dest, skipped)
    assert skipped == []
    assert (dest / "report.md").read_text(encoding="utf-8") == "转换后的md"


def test_process_zip_pdf_converted_to_md(tmp_path, monkeypatch):
    """zip 中的 pdf 按物理页解析后拼接为单个 .md 写入。"""
    skipped = []
    dest = tmp_path / "dest"
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("manual.pdf", b"%PDF-1.4")

    def fake_convert(raw_path, out_dir, images_root, enhance):
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "manual_page_001.md").write_text("第一页", encoding="utf-8")
        (out_dir / "manual_page_002.md").write_text("第二页", encoding="utf-8")
        return [out_dir / "manual_page_001.md", out_dir / "manual_page_002.md"]

    monkeypatch.setattr(uploads.pdf_to_md, "convert_pdf_to_md", fake_convert)
    uploads._process_zip_upload(buf.getvalue(), dest, skipped)

    assert skipped == []
    assert (dest / "manual.md").read_text(encoding="utf-8") == "第一页\n\n第二页"


# ---- sanitize_upload_name_for_os：平台净化

@pytest.mark.skipif(sys.platform != "win32", reason="Windows 文件名净化专属")
def test_sanitize_upload_name_win32():
    assert uploads.sanitize_upload_name_for_os("a<b>.txt") == "a_b_.txt"
    assert uploads.sanitize_upload_name_for_os("CON.txt") == "_CON.txt"
    assert uploads.sanitize_upload_name_for_os("file.") == "file"
    # 仅去除尾部点/空格，前导空格保留
    assert uploads.sanitize_upload_name_for_os("  file.txt") == "  file.txt"
    assert uploads.sanitize_upload_name_for_os("a/b.txt") == "a_b.txt"


@pytest.mark.skipif(sys.platform == "win32", reason="macOS/Linux 原样返回")
def test_sanitize_upload_name_non_win32():
    assert uploads.sanitize_upload_name_for_os("a<b>.txt") == "a<b>.txt"


# ---- 中文文件名（含空格/特殊字符）落盘回读

def test_chinese_filename_with_spaces_roundtrip(sess_files):
    """中文文件名（含空格）可正常落盘、回读。"""
    key = uploads.save_session_ext_file("s1", "我的 报告.md", "正文内容")
    assert key.startswith("我的_报告.")
    assert uploads.load_session_ext_file("s1", key) == "正文内容"


def test_chinese_filename_with_brackets_roundtrip(sess_files):
    """含全角括号的文件名：落盘后按 key 与按名均可正常回读。

    回归：旧 key 校验正则 ^[\\w.-]{1,160}$ 不匹配全角括号等 Unicode 标点，导致此类
    文件名落盘成功但 key 被视为非法、回读返回 None。已放宽校验使其与文件名净化
    保持同一字符集，本用例固定修复后的行为。
    """
    key = uploads.save_session_ext_file("s1", "报告（终稿）.md", "内容")
    assert key is not None
    assert key.startswith("报告（终稿）.") and key.endswith(".md")
    # 文件已写盘且可按 key 回读
    assert (uploads.SESSION_FILES_DIR / "s1" / key).is_file()
    assert uploads.load_session_ext_file("s1", key) == "内容"
    # 按名兜底同样可回读
    text, matched_key, ambiguous = uploads.load_session_ext_by_name("s1", "报告（终稿）.md")
    assert (text, matched_key, ambiguous) == ("内容", key, False)


# ---- context/parse 路由契约

@pytest.fixture()
def parse_env(tmp_path, monkeypatch):
    """AskApiMixin Handler 替身，限制调小便于测试。"""
    import sources.webui.api_ask as mod
    monkeypatch.setattr(uploads, "SESSION_FILES_DIR", tmp_path / "SessionFiles")
    monkeypatch.setattr(mod, "CONTEXT_MAX_UPLOAD_BYTES", 10)
    monkeypatch.setattr(mod, "CONTEXT_MAX_TEXT_CHARS", 5)
    monkeypatch.setattr(mod, "CONTEXT_MAX_DOCS", 2)

    class Handler(mod.AskApiMixin):
        def __init__(self):
            self.path = "/api/context/parse"
            self.headers = {}
            self.responses = []

        def _send_json(self, obj, status=200):
            self.responses.append((obj, status))

    return mod, uploads, Handler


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


def test_parse_rejects_non_multipart(parse_env):
    mod, _, Handler = parse_env
    h = Handler()
    h.headers["Content-Type"] = "application/json"
    h._route_post_ask("/api/context/parse", b"{}")
    obj, status = h.responses[-1]
    assert status == 400 and obj["ok"] is False


def test_parse_rejects_bad_extension(parse_env):
    _, _, Handler = parse_env
    h = Handler()
    body, ctype = _multipart(files=[("a.txt", "hi")])
    h.headers["Content-Type"] = ctype
    h._route_post_ask("/api/context/parse", body)
    obj = h.responses[-1][0]
    assert obj["ok"] is True
    assert len(obj["docs"]) == 0
    assert any("不支持" in s["reason"] for s in obj["skipped"])


def test_parse_rejects_oversize(parse_env):
    mod, _, Handler = parse_env
    h = Handler()
    body, ctype = _multipart(files=[("big.md", "x" * (mod.CONTEXT_MAX_UPLOAD_BYTES + 1))])
    h.headers["Content-Type"] = ctype
    h._route_post_ask("/api/context/parse", body)
    obj = h.responses[-1][0]
    assert any("超过 20MB" in s["reason"] for s in obj["skipped"])


def test_parse_rejects_empty_file(parse_env):
    _, _, Handler = parse_env
    h = Handler()
    body, ctype = _multipart(files=[("empty.md", "")])
    h.headers["Content-Type"] = ctype
    h._route_post_ask("/api/context/parse", body)
    obj = h.responses[-1][0]
    assert any("空文件" in s["reason"] for s in obj["skipped"])


def test_parse_truncates_long_text(parse_env):
    """正文超过 20000 字符时截断而非拒绝（沿用既有约束）。"""
    mod, _, Handler = parse_env
    h = Handler()
    body, ctype = _multipart(files=[("long.md", "1234567890")])
    h.headers["Content-Type"] = ctype
    h._route_post_ask("/api/context/parse", body)
    doc = h.responses[-1][0]["docs"][0]
    assert len(doc["text"]) == mod.CONTEXT_MAX_TEXT_CHARS
    assert doc["text"] == "12345"


def test_parse_dedup_same_content(parse_env):
    """同内容重复上传：按 key 去重，只保留 1 个，skipped 提示原因。"""
    _, _, Handler = parse_env
    h = Handler()
    body, ctype = _multipart(
        fields={"session_id": "s1"},
        files=[("a.md", "same"), ("a.md", "same")],
    )
    h.headers["Content-Type"] = ctype
    h._route_post_ask("/api/context/parse", body)
    obj = h.responses[-1][0]
    assert len(obj["docs"]) == 1
    assert any("与已添加的附件内容相同" in s["reason"] for s in obj["skipped"])


def test_parse_with_session_id_saves_key_and_file(parse_env):
    """带 session_id：解析文本落盘到 SessionFiles/<sid>/，返回 key。"""
    _, uploads_mod, Handler = parse_env
    h = Handler()
    body, ctype = _multipart(
        fields={"session_id": "s1"},
        files=[("note.md", "hello")],
    )
    h.headers["Content-Type"] = ctype
    h._route_post_ask("/api/context/parse", body)
    doc = h.responses[-1][0]["docs"][0]
    assert doc["key"].startswith("note.") and doc["key"].endswith(".md")
    assert (uploads_mod.SESSION_FILES_DIR / "s1" / doc["key"]).is_file()


def test_parse_without_session_id_no_key(parse_env):
    """无 session_id：不落盘，不返回 key，退回按文件名去重。"""
    _, _, Handler = parse_env
    h = Handler()
    body, ctype = _multipart(files=[("note.md", "hello"), ("note.md", "hello")])
    h.headers["Content-Type"] = ctype
    h._route_post_ask("/api/context/parse", body)
    obj = h.responses[-1][0]
    assert len(obj["docs"]) == 1
    assert "key" not in obj["docs"][0]
    assert any("同名文件重复" in s["reason"] for s in obj["skipped"])


def test_parse_save_failure_returns_doc_without_key(parse_env, monkeypatch):
    """落盘失败不影响附件解析结果返回与正常问答。"""
    mod, _, Handler = parse_env
    monkeypatch.setattr(mod, "save_session_ext_file", lambda *a, **k: None)
    h = Handler()
    body, ctype = _multipart(
        fields={"session_id": "s1"},
        files=[("note.md", "hello")],
    )
    h.headers["Content-Type"] = ctype
    h._route_post_ask("/api/context/parse", body)
    obj = h.responses[-1][0]
    assert obj["ok"] is True
    doc = obj["docs"][0]
    assert doc["name"] == "note.md"
    assert "key" not in doc


def test_upload_accepts_pdf(parse_env, make_pdf, monkeypatch):
    """AC-1：外部拖入 / 「+」菜单选择的 .pdf 被接受并解析为文本。"""
    mod, uploads_mod, Handler = parse_env
    monkeypatch.setattr(mod, "CONTEXT_MAX_UPLOAD_BYTES", 20 * 1024 * 1024)
    monkeypatch.setattr(mod, "CONTEXT_MAX_TEXT_CHARS", 20000)
    assert ".pdf" in uploads_mod.UPLOAD_EXTENSIONS
    assert ".pdf" in uploads_mod.CONTEXT_EXTENSIONS

    pdf = make_pdf([{"texts": [(72, 700, 10, "First page body")]},
                    {"texts": [(72, 700, 10, "Second page body")]}])
    h = Handler()
    body, ctype = _multipart(files=[(pdf.name, pdf.read_bytes())])
    h.headers["Content-Type"] = ctype
    h._route_post_ask("/api/context/parse", body)
    obj = h.responses[-1][0]

    assert obj["ok"] is True
    assert obj["skipped"] == []
    doc = obj["docs"][0]
    assert doc["name"] == pdf.name
    assert "First page body" in doc["text"]
    assert "Second page body" in doc["text"]


def test_parse_max_docs_limit(parse_env):
    """一次最多 CONTEXT_MAX_DOCS 个，超出部分 skipped。"""
    mod, _, Handler = parse_env
    h = Handler()
    files = [(f"f{i}.md", str(i)) for i in range(mod.CONTEXT_MAX_DOCS + 1)]
    body, ctype = _multipart(files=files)
    h.headers["Content-Type"] = ctype
    h._route_post_ask("/api/context/parse", body)
    obj = h.responses[-1][0]
    assert len(obj["docs"]) == mod.CONTEXT_MAX_DOCS
    assert any("最多" in s["reason"] for s in obj["skipped"])
