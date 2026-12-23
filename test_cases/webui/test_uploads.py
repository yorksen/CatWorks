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
"""uploads 转换链路、zip 解压与 context/parse 路由测试。

覆盖以下两份 spec 的验收标准：

《附件与引用上下文》：
- doc/docx/pdf 轻量转换链路（_extract_context_file_text，enhance=False）；
- context/parse 拒绝非 .md/.doc/.docx/.pdf、超过 20MB 的文件，并在响应中给出 error；
- 正文超 20000 字符截断（外部附件落盘 spec 沿用此既有约束）；
- 落盘重名文件自动追加 (N) 后缀（_unique_path）。

《附件上传解析进度反馈》：
- context/parse 为 task_id 必填的流式 NDJSON：progress(15/30/50/70/90) + result/aborted/error；
- 新增 context/parse/cancel：设置停止标记（幂等），删除已落盘半成品；
- _extract_context_file_text 支持 progress 回调与 should_stop 停止检查点。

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
    text, image_sub = uploads._extract_context_file_text(
        "笔记.md", "中文正文".encode("utf-8"), d)
    assert text == "中文正文"
    assert image_sub is None


def test_extract_md_translate_when_enabled(tmp_path, monkeypatch):
    """开启上传解析（translate=True）时 .md 正文/表格附译，代码块不翻译。"""
    from sources.docproc import word_to_md

    class FakeTranslator:
        def translate_all(self, texts):
            return {t: t.replace("Hello", "Hello（你好）") for t in texts}

    monkeypatch.setattr(word_to_md, "get_translator", lambda: FakeTranslator())
    d = tmp_path / "w"
    d.mkdir()
    payload = ("# Hello\n\n| A | B |\n| --- | --- |\n| Hello | 中文 |\n"
               "\n```\nHello\n```\n").encode("utf-8")
    text, _ = uploads._extract_context_file_text(
        "note.md", payload, d, translate=True)
    assert "# Hello（你好）" in text
    assert "| Hello（你好） | 中文 |" in text
    assert "<table" not in text          # 管道表格不转 HTML
    assert "```\nHello\n```" in text     # 代码块原样


def test_extract_md_no_translate_when_disabled(tmp_path):
    """关闭上传解析时 .md 保持原文，不调用翻译。"""
    d = tmp_path / "w"
    d.mkdir()
    text, _ = uploads._extract_context_file_text(
        "note.md", b"# Hello\n", d, translate=False)
    assert text == "# Hello\n"


def test_extract_lrc_parsed_as_plain_text_without_translation(tmp_path, monkeypatch):
    """LRC 开启上传解析也不翻译、不转换：只做编码识别与换行归一化。"""
    from sources.docproc import word_to_md

    def forbidden(*_args, **_kwargs):
        raise AssertionError("LRC 不应进入翻译链路")

    monkeypatch.setattr(word_to_md, "translate_markdown", forbidden)
    d = tmp_path / "w"
    d.mkdir()
    payload = "[00:01.00]Hello\r\n[00:05.00]世界\r\n".encode("utf-8")
    text, image_sub = uploads._extract_context_file_text(
        "theme.lrc", payload, d, translate=True)
    assert text == "[00:01.00]Hello\n[00:05.00]世界\n"
    assert image_sub is None


def test_context_extensions_include_lrc():
    """外部临时上下文允许 .lrc，与 .json 一样按纯文本接收。"""
    assert ".lrc" in uploads.CONTEXT_EXTENSIONS


def test_enhance_asset_md_translates_body(tmp_path, monkeypatch):
    """资产面板开启上传解析：无图片引用的 md 也执行正文附译。"""
    from sources.docproc import image_describer, word_to_md

    class FakeTranslator:
        def translate_all(self, texts):
            return {t: t.replace("Hello", "Hello（你好）") for t in texts}

    class FakeDescriber:
        def describe(self, path, blob):
            return "描述"

    monkeypatch.setattr(word_to_md, "get_translator", lambda: FakeTranslator())
    monkeypatch.setattr(image_describer, "get_image_describer",
                        lambda: FakeDescriber())
    root = tmp_path / "assets"
    root.mkdir()
    md = root / "a.md"
    md.write_text("# Hello\n", encoding="utf-8")
    new_text, n = uploads.enhance_asset_md_images(
        md.read_text(encoding="utf-8"), "a.md", md, root)
    assert n == 0
    assert new_text == "# Hello（你好）\n"


def test_extract_txt_normalized_text(tmp_path):
    """.txt 按纯文本读取并归一化换行（不再转换扩展名）。"""
    d = tmp_path / "w"
    d.mkdir()
    text, image_sub = uploads._extract_context_file_text(
        "note.txt", "第一行\r\n第二行".encode("utf-8"), d)
    assert text == "第一行\n第二行"
    assert image_sub is None


def test_extract_txt_translated_when_enabled(tmp_path, monkeypatch):
    """开启上传解析时 .txt 同样做非中文附译。"""
    from sources.docproc import word_to_md

    class FakeTranslator:
        def translate_all(self, texts):
            return {t: t.replace("Hello", "Hello（你好）") for t in texts}

    monkeypatch.setattr(word_to_md, "get_translator", lambda: FakeTranslator())
    d = tmp_path / "w"
    d.mkdir()
    text, _ = uploads._extract_context_file_text(
        "note.txt", b"# Hello\r\n", d, translate=True)
    assert text == "# Hello（你好）\n"


def test_extract_txt_no_translate_when_disabled(tmp_path):
    d = tmp_path / "w"
    d.mkdir()
    text, _ = uploads._extract_context_file_text(
        "note.txt", b"# Hello\r\n", d, translate=False)
    assert text == "# Hello\n"


def test_extract_json_kept_as_text(tmp_path):
    """.json 按纯文本读取（仅编码识别与换行归一化），不做结构转换。"""
    text, image_sub = uploads._extract_context_file_text(
        "segments.json", '{"a": 1}\r\n'.encode("utf-8"), tmp_path)
    assert text == '{"a": 1}\n'
    assert image_sub is None


def test_extract_json_not_translated_when_enabled(tmp_path, monkeypatch):
    """即使开启「上传解析」，JSON 也不做翻译（避免改写键值）。"""
    from sources.docproc import word_to_md

    def _boom():
        raise AssertionError("JSON 不应触发翻译")

    monkeypatch.setattr(word_to_md, "get_translator", _boom)
    text, _ = uploads._extract_context_file_text(
        "segments.json", b'{"Hello": "world"}\n', tmp_path, translate=True)
    assert text == '{"Hello": "world"}\n'


def test_extract_docx_calls_convert_with_enhance_false(tmp_path, monkeypatch):
    """.docx 走 word_to_md.convert_word_to_md，轻量档位（save_images=False,
    translate=False），按页序拼接。"""
    d = tmp_path / "w"
    d.mkdir()
    captured = {}

    def fake_convert(raw_path, out_dir=None, images_root=None, convert_dir=None,
                     save_images=False, translate=False, progress=None):
        captured["save_images"] = save_images
        captured["translate"] = translate
        captured["out_dir"] = out_dir
        captured["images_root"] = images_root
        captured["convert_dir"] = convert_dir
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "page_2.md").write_text("第二页", encoding="utf-8")
        (out_dir / "page_1.md").write_text("第一页", encoding="utf-8")
        return [out_dir / "page_1.md", out_dir / "page_2.md"]

    monkeypatch.setattr(uploads.word_to_md, "convert_word_to_md", fake_convert)
    text, image_sub = uploads._extract_context_file_text("报告.docx", b"fake", d)
    assert text == "第一页\n\n第二页"
    assert image_sub is None
    assert captured["save_images"] is False
    assert captured["translate"] is False
    assert captured["out_dir"] == d / "md"
    assert captured["images_root"] == d / "images"
    assert captured["convert_dir"] == d / "convert"


def test_extract_pdf_light_conversion(tmp_path, monkeypatch):
    """AC-10：.pdf 走 pdf_to_md.convert_pdf_to_md，轻量档位，按页序拼接。"""
    d = tmp_path / "w"
    d.mkdir()
    captured = {}

    def fake_convert(raw_path, out_dir=None, images_root=None,
                     save_images=False, translate=False, progress=None):
        captured.update(save_images=save_images, translate=translate,
                        out_dir=out_dir, images_root=images_root)
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "x_page_002.md").write_text("第二页", encoding="utf-8")
        (out_dir / "x_page_001.md").write_text("第一页", encoding="utf-8")
        # 故意乱序返回，验证按页码排序拼接
        return [out_dir / "x_page_002.md", out_dir / "x_page_001.md"]

    monkeypatch.setattr(uploads.pdf_to_md, "convert_pdf_to_md", fake_convert)
    text, image_sub = uploads._extract_context_file_text(
        "报告.pdf", b"%PDF-1.4", d)

    assert text == "第一页\n\n第二页"
    assert image_sub is None
    assert captured["save_images"] is False
    assert captured["translate"] is False
    assert captured["out_dir"] == d / "md"
    assert captured["images_root"] == d / "images"


def test_extract_unsupported_extension_raises(tmp_path):
    d = tmp_path / "w"
    d.mkdir()
    with pytest.raises(ValueError, match="不支持的扩展名"):
        uploads._extract_context_file_text("a.rtf", b"x", d)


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
        zf.writestr("a.rtf", b"data")
    uploads._process_zip_upload(buf.getvalue(), dest, skipped)
    assert len(skipped) == 1
    assert "不支持" in skipped[0]["reason"]


def test_process_zip_should_stop_halts_remaining_members(tmp_path):
    """取消（should_stop 命中）后停止解压后续成员，并记录已产出的文件供清理。"""
    skipped = []
    created = []
    dest = tmp_path / "dest"
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("a.md", "a")
        zf.writestr("b.md", "b")
    calls = {"n": 0}

    def stop():
        calls["n"] += 1
        return calls["n"] > 2   # 入口 + 第一个成员放行，第二个成员前停止

    uploads._process_zip_upload(buf.getvalue(), dest, skipped,
                                should_stop=stop, created=created)

    assert created == [dest / "a.md"]
    assert (dest / "a.md").read_text(encoding="utf-8") == "a"
    assert not (dest / "b.md").exists()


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

    def fake_convert(raw_path, out_dir=None, images_root=None,
                     save_images=False, translate=False, progress=None):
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


def test_txt_session_ext_key_preserves_extension(sess_files):
    """.txt 临时附件落盘保留 .txt 扩展名，可按 key 与按名回读。"""
    key = uploads.save_session_ext_file("s1", "说明.txt", "第一行\n第二行")
    assert key.startswith("说明.") and key.endswith(".txt")
    assert (uploads.SESSION_FILES_DIR / "s1" / key).is_file()
    assert uploads.load_session_ext_file("s1", key) == "第一行\n第二行"
    text, matched_key, ambiguous = uploads.load_session_ext_by_name("s1", "说明.txt")
    assert (text, matched_key, ambiguous) == ("第一行\n第二行", key, False)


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


# ---- context/parse 路由契约（task_id 必填的流式 NDJSON）

@pytest.fixture()
def parse_env(tmp_path, monkeypatch):
    """AskApiMixin Handler 替身（流式 NDJSON 响应），限制调小便于测试。"""
    import sources.webui.api_ask as mod
    monkeypatch.setattr(uploads, "SESSION_FILES_DIR", tmp_path / "SessionFiles")
    monkeypatch.setattr(mod, "CONTEXT_MAX_UPLOAD_BYTES", 10)
    monkeypatch.setattr(mod, "CONTEXT_MAX_TEXT_CHARS", 5)

    class Handler(mod.AskApiMixin):
        def __init__(self):
            self.path = "/api/context/parse"
            self.headers = {}
            self.responses = []        # 前置校验的 JSON 错误响应
            self.wfile = BytesIO()     # 流式 NDJSON 响应体
            self.status = None
            self.headers_sent = {}

        def _send_json(self, obj, status=200):
            self.responses.append((obj, status))

        def send_response(self, status):
            self.status = status

        def send_header(self, key, value):
            self.headers_sent[key] = value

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
            """流式响应中的 result 事件（业务结果载体，替代旧一次性 JSON）。"""
            for ev in reversed(self.events):
                if ev.get("type") == "result":
                    return ev
            return None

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


def test_parse_requires_task_id(parse_env):
    """task_id 必填：缺失或非法时返回 400，旧的一次性 JSON 调用方式不再接受。"""
    _, _, Handler = parse_env
    h = Handler()
    body, ctype = _multipart(files=[("a.md", "hi")])
    h.headers["Content-Type"] = ctype
    h._route_post_ask("/api/context/parse", body)
    obj, status = h.responses[-1]
    assert status == 400 and obj["ok"] is False
    assert "task_id" in obj["error"]
    # 未进入流式响应
    assert h.events == []


def test_parse_progress_events_in_order(parse_env):
    """A~E 检查点进度事件按序推送（15/30/50/70/90），随后 result 事件收尾。"""
    _, _, Handler = parse_env
    h = Handler()
    body, ctype = _multipart(
        fields={"task_id": "t1", "session_id": "s1"},
        files=[("note.md", "hi")],
    )
    h.headers["Content-Type"] = ctype
    h._route_post_ask("/api/context/parse", body)
    assert h.headers_sent["Content-Type"].startswith("application/x-ndjson")
    pcts = [e["pct"] for e in h.events if e["type"] == "progress"]
    assert pcts == [15, 30, 50, 70, 90]
    assert all(e["task_id"] == "t1" for e in h.events)
    assert h.events[-1]["type"] == "result"


def test_parse_rejects_bad_extension(parse_env):
    _, _, Handler = parse_env
    h = Handler()
    body, ctype = _multipart(fields={"task_id": "t1"}, files=[("a.rtf", "hi")])
    h.headers["Content-Type"] = ctype
    h._route_post_ask("/api/context/parse", body)
    obj = h.result
    assert obj["ok"] is True
    assert len(obj["docs"]) == 0
    assert any("不支持" in s["reason"] for s in obj["skipped"])


def test_parse_accepts_json(parse_env):
    """JSON 作为聊天框临时上下文：不报不支持，按原文返回文本。"""
    _, uploads_mod, Handler = parse_env
    assert ".json" in uploads_mod.CONTEXT_EXTENSIONS
    h = Handler()
    body, ctype = _multipart(fields={"task_id": "t1"},
                             files=[("segments.json", "[1]")])
    h.headers["Content-Type"] = ctype
    h._route_post_ask("/api/context/parse", body)
    obj = h.result
    assert obj["ok"] is True
    assert obj["skipped"] == []
    assert obj["docs"][0]["name"] == "segments.json"
    assert obj["docs"][0]["text"] == "[1]"


def test_parse_rejects_oversize(parse_env):
    mod, _, Handler = parse_env
    h = Handler()
    body, ctype = _multipart(
        fields={"task_id": "t1"},
        files=[("big.md", "x" * (mod.CONTEXT_MAX_UPLOAD_BYTES + 1))])
    h.headers["Content-Type"] = ctype
    h._route_post_ask("/api/context/parse", body)
    obj = h.result
    assert any("超过 20MB" in s["reason"] for s in obj["skipped"])


def test_parse_rejects_empty_file(parse_env):
    _, _, Handler = parse_env
    h = Handler()
    body, ctype = _multipart(fields={"task_id": "t1"}, files=[("empty.md", "")])
    h.headers["Content-Type"] = ctype
    h._route_post_ask("/api/context/parse", body)
    obj = h.result
    assert any("空文件" in s["reason"] for s in obj["skipped"])


def test_parse_truncates_long_text(parse_env):
    """正文超过 20000 字符时截断而非拒绝（沿用既有约束）。"""
    mod, _, Handler = parse_env
    h = Handler()
    body, ctype = _multipart(fields={"task_id": "t1"}, files=[("long.md", "1234567890")])
    h.headers["Content-Type"] = ctype
    h._route_post_ask("/api/context/parse", body)
    doc = h.result["docs"][0]
    assert len(doc["text"]) == mod.CONTEXT_MAX_TEXT_CHARS
    assert doc["text"] == "12345"


def test_parse_dedup_same_content(parse_env):
    """同内容重复上传：按 key 去重，只保留 1 个，skipped 提示原因。"""
    _, _, Handler = parse_env
    h = Handler()
    body, ctype = _multipart(
        fields={"task_id": "t1", "session_id": "s1"},
        files=[("a.md", "same"), ("a.md", "same")],
    )
    h.headers["Content-Type"] = ctype
    h._route_post_ask("/api/context/parse", body)
    obj = h.result
    assert len(obj["docs"]) == 1
    assert any("与已添加的附件内容相同" in s["reason"] for s in obj["skipped"])


def test_parse_with_session_id_saves_key_and_file(parse_env):
    """带 session_id：解析文本落盘到 SessionFiles/<sid>/，返回 key。"""
    _, uploads_mod, Handler = parse_env
    h = Handler()
    body, ctype = _multipart(
        fields={"task_id": "t1", "session_id": "s1"},
        files=[("note.md", "hello")],
    )
    h.headers["Content-Type"] = ctype
    h._route_post_ask("/api/context/parse", body)
    doc = h.result["docs"][0]
    assert doc["key"].startswith("note.") and doc["key"].endswith(".md")
    assert (uploads_mod.SESSION_FILES_DIR / "s1" / doc["key"]).is_file()


def test_parse_txt_with_session_id_keeps_txt_key(parse_env):
    """聊天临时附件 .txt：落盘保留 .txt 扩展名，可直接回读/下载。"""
    _, uploads_mod, Handler = parse_env
    h = Handler()
    body, ctype = _multipart(
        fields={"task_id": "t2", "session_id": "s1"},
        files=[("note.txt", "hi\r\n")],
    )
    h.headers["Content-Type"] = ctype
    h._route_post_ask("/api/context/parse", body)
    doc = h.result["docs"][0]
    assert doc["key"].startswith("note.") and doc["key"].endswith(".txt")
    path = uploads_mod.SESSION_FILES_DIR / "s1" / doc["key"]
    assert path.is_file()
    assert uploads.load_session_ext_file("s1", doc["key"]) == "hi\n"


def test_parse_without_session_id_no_key(parse_env):
    """无 session_id：不落盘，不返回 key，退回按文件名去重。"""
    _, _, Handler = parse_env
    h = Handler()
    body, ctype = _multipart(
        fields={"task_id": "t1"},
        files=[("note.md", "hello"), ("note.md", "hello")])
    h.headers["Content-Type"] = ctype
    h._route_post_ask("/api/context/parse", body)
    obj = h.result
    assert len(obj["docs"]) == 1
    assert "key" not in obj["docs"][0]
    assert any("同名文件重复" in s["reason"] for s in obj["skipped"])


def test_parse_save_failure_returns_doc_without_key(parse_env, monkeypatch):
    """落盘失败不影响附件解析结果返回与正常问答。"""
    mod, _, Handler = parse_env
    monkeypatch.setattr(mod, "save_session_ext_file", lambda *a, **k: None)
    h = Handler()
    body, ctype = _multipart(
        fields={"task_id": "t1", "session_id": "s1"},
        files=[("note.md", "hello")],
    )
    h.headers["Content-Type"] = ctype
    h._route_post_ask("/api/context/parse", body)
    obj = h.result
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
    body, ctype = _multipart(
        fields={"task_id": "t1"},
        files=[(pdf.name, pdf.read_bytes())])
    h.headers["Content-Type"] = ctype
    h._route_post_ask("/api/context/parse", body)
    obj = h.result

    assert obj["ok"] is True
    assert obj["skipped"] == []
    doc = obj["docs"][0]
    assert doc["name"] == pdf.name
    assert "First page body" in doc["text"]
    assert "Second page body" in doc["text"]


def test_parse_no_doc_count_limit(parse_env):
    """附件数量不设应用上限：超过 20 个也全部解析，不再出现「最多 N 个」。"""
    mod, _, Handler = parse_env
    h = Handler()
    files = [(f"f{i}.md", str(i)) for i in range(25)]
    body, ctype = _multipart(fields={"task_id": "t1"}, files=files)
    h.headers["Content-Type"] = ctype
    h._route_post_ask("/api/context/parse", body)
    obj = h.result
    assert len(obj["docs"]) == 25
    assert not any("最多" in s["reason"] for s in obj["skipped"])


# ---- 取消与中止（task_id 机制）

def test_cancel_idempotent(parse_env):
    """cancel 对不存在/非法的 task_id 幂等返回 ok。"""
    _, _, Handler = parse_env
    h = Handler()
    h._route_post_ask("/api/context/parse/cancel",
                      json.dumps({"task_id": "nope"}).encode("utf-8"))
    assert h.responses[-1][0] == {"ok": True}
    # 非法请求体同样幂等
    h._route_post_ask("/api/context/parse/cancel", b"not-json")
    assert h.responses[-1][0] == {"ok": True}


def test_parse_abort_via_cancel(parse_env, monkeypatch):
    """解析中调用 cancel：停止标记在检查点命中，推送 aborted，不落盘不留 result。"""
    mod, uploads_mod, Handler = parse_env

    def fake_extract(name, payload, work_dir, progress=None, should_stop=None,
                     **kwargs):
        # 模拟解析到一半用户点 ×：通过 cancel 路由设置停止标记
        h2 = Handler()
        h2._route_post_ask("/api/context/parse/cancel",
                           json.dumps({"task_id": "t1"}).encode("utf-8"))
        assert h2.responses[-1][0]["ok"] is True
        if should_stop is not None and should_stop():
            raise uploads.ParseAborted(name)
        raise AssertionError("停止标记未生效")

    monkeypatch.setattr(mod, "_extract_context_file_text", fake_extract)
    h = Handler()
    body, ctype = _multipart(
        fields={"task_id": "t1", "session_id": "s1"},
        files=[("a.md", "hello")],
    )
    h.headers["Content-Type"] = ctype
    h._route_post_ask("/api/context/parse", body)
    types = [e["type"] for e in h.events]
    assert types == ["aborted"]
    assert h.events[0]["task_id"] == "t1"
    # 半成品不落盘
    assert not (uploads_mod.SESSION_FILES_DIR / "s1").exists()
    # 任务结束后从注册表移除
    assert "t1" not in mod._PARSE_TASKS


def test_cancel_deletes_saved_partial(parse_env):
    """任务已落盘的半成品 key 在 cancel 时被删除，停止标记被设置。"""
    import threading
    mod, uploads_mod, Handler = parse_env
    key = uploads_mod.save_session_ext_file("s1", "a.md", "内容")
    assert (uploads_mod.SESSION_FILES_DIR / "s1" / key).is_file()
    with mod._parse_tasks_lock:
        mod._PARSE_TASKS["t9"] = {"stop": threading.Event(), "keys": [key], "sid": "s1"}
    h = Handler()
    h._route_post_ask("/api/context/parse/cancel",
                      json.dumps({"task_id": "t9"}).encode("utf-8"))
    assert h.responses[-1][0]["ok"] is True
    assert not (uploads_mod.SESSION_FILES_DIR / "s1" / key).exists()
    assert mod._PARSE_TASKS["t9"]["stop"].is_set()
    mod._PARSE_TASKS.pop("t9", None)


def test_parse_all_files_skipped_still_returns_ok_true(parse_env):
    """全部文件被跳过（空 + 不支持 + 超限）→ result 事件 ok=True，docs=[]，skipped 全有。"""
    mod, _, Handler = parse_env
    h = Handler()
    body, ctype = _multipart(
        fields={"task_id": "t-allskip"},
        files=[("empty.md", b""), ("bad.rtf", b"hi"), ("big.md", ("x" * (mod.CONTEXT_MAX_UPLOAD_BYTES + 1)).encode("utf-8"))],
    )
    h.headers["Content-Type"] = ctype
    h._route_post_ask("/api/context/parse", body)
    obj = h.result
    assert obj["ok"] is True
    assert obj["docs"] == []
    assert len(obj["skipped"]) == 3
    reasons = {s["reason"] for s in obj["skipped"]}
    assert "空文件" in reasons
    assert any("不支持" in r for r in reasons)
    assert any("超过" in r for r in reasons)


def test_parse_path_traversal_filename_rejected(parse_env):
    """文件名含 `../` 穿越段 → 被 Path(...).name 安全化为合法文件名，正常解析。"""
    mod, _, Handler = parse_env
    h = Handler()
    # fixture 的 CONTEXT_MAX_TEXT_CHARS=5，内容会被截断为前 5 字符
    body, ctype = _multipart(
        fields={"task_id": "t-safe"},
        files=[("../../evil.md", b"hello")],  # 5 字节 < fixture 的 10 字节上限
    )
    h.headers["Content-Type"] = ctype
    h._route_post_ask("/api/context/parse", body)
    obj = h.result
    # Path("../../evil.md").name == "evil.md"，安全化后应能正常处理
    assert obj["ok"] is True
    assert len(obj["docs"]) == 1, f"skipped={obj.get('skipped')}"
    assert obj["docs"][0]["text"] == "hello"   # 刚好 5 字符，截断后还是自己


def test_parse_mixed_valid_and_invalid_files(parse_env):
    """多文件混合：1 个有效 md + 1 个 oversize + 1 个不支持扩展名 → 有效文件正常落盘。"""
    mod, _, Handler = parse_env
    h = Handler()
    body, ctype = _multipart(
        fields={"task_id": "t-mix", "session_id": "s1"},
        files=[
            ("good.md", b"ok"),                   # 2 字节 < 10 字节上限 → 通过
            ("big.md", ("x" * (mod.CONTEXT_MAX_UPLOAD_BYTES + 1)).encode("utf-8")),
            ("bad.exe", b"\x00\x01\x02"),
        ],
    )
    h.headers["Content-Type"] = ctype
    h._route_post_ask("/api/context/parse", body)
    obj = h.result
    assert obj["ok"] is True
    assert len(obj["docs"]) == 1, f"skipped={obj.get('skipped')}"
    assert obj["docs"][0]["text"] == "ok"
    assert len(obj["skipped"]) == 2


def test_parse_error_event_format(parse_env, monkeypatch):
    """最外层异常（work_root 创建失败）→ 发 NDJSON error 事件而非崩溃。"""
    mod, _, Handler = parse_env

    # 单文件异常会被 except Exception 捕获并转为 skipped（L148），
    # 要触发全局 error 事件必须 mock 循环外的代码。
    # 直接 mock tempfile.mkdtemp 会炸掉 pytest fixture 本身（fixture 初始化也会调用），
    # 所以用 prefix 判断只拦截 api_ask.py 里 "wiki_ctx_" 前缀的那次调用
    import tempfile as tf

    orig_mkdtemp = tf.mkdtemp

    def guarded_mkdtemp(suffix=None, prefix=None, dir=None):
        if prefix and "wiki_ctx" in str(prefix):
            raise OSError("临时目录创建失败")
        return orig_mkdtemp(suffix=suffix, prefix=prefix, dir=dir)

    monkeypatch.setattr(tf, "mkdtemp", guarded_mkdtemp)

    h = Handler()
    body, ctype = _multipart(
        fields={"task_id": "t-err", "session_id": "s1"},
        files=[("note.md", b"hi")],
    )
    h.headers["Content-Type"] = ctype
    h._route_post_ask("/api/context/parse", body)

    ev_types = [e["type"] for e in h.events]
    assert "error" in ev_types, f"events={h.events}"
    err_ev = next(e for e in h.events if e["type"] == "error")
    assert err_ev["task_id"] == "t-err"
    assert "OSError" in err_ev["error"]
    # error 事件不应伴随 result
    assert "result" not in ev_types


def test_extract_progress_checkpoints_and_stop(tmp_path):
    """_extract_context_file_text 的 progress 回调与 should_stop 检查点行为。"""
    pcts = []
    text, image_sub = uploads._extract_context_file_text(
        "a.md", "你好".encode("utf-8"), tmp_path, progress=pcts.append)
    assert text == "你好"
    assert image_sub is None
    assert pcts == [15, 30, 50, 70]
    # 停止标记命中即抛 ParseAborted
    with pytest.raises(uploads.ParseAborted):
        uploads._extract_context_file_text(
            "a.md", b"hi", tmp_path, should_stop=lambda: True)


# ---- 中断安全落盘（spec《上传中断安全与残留清理》AC-1/2）

def test_atomic_write_bytes_creates_file_without_part(tmp_path):
    """原子写入成功：目标内容完整，同目录不残留 .part。"""
    target = tmp_path / "note.md"
    uploads.atomic_write_bytes(target, b"hello")
    assert target.read_bytes() == b"hello"
    assert not list(tmp_path.glob("*.part"))
    assert [p.name for p in tmp_path.iterdir()] == ["note.md"]


def test_atomic_write_text_replaces_existing_atomically(tmp_path):
    """原子写入覆盖旧文件：旧内容整体被替换，不产生 .part 残留。"""
    target = tmp_path / "note.md"
    target.write_text("旧内容", encoding="utf-8")
    uploads.atomic_write_text(target, "新内容")
    assert target.read_text(encoding="utf-8") == "新内容"
    assert not list(tmp_path.glob("*.part"))


def test_atomic_write_failure_leaves_no_part_and_keeps_old(tmp_path, monkeypatch):
    """写入途中失败：目标保持旧内容，临时 .part 被清理，异常原样抛出。"""
    target = tmp_path / "note.md"
    target.write_text("旧内容", encoding="utf-8")

    def boom(src, dst):
        raise OSError("磁盘已满")

    monkeypatch.setattr(uploads.os, "replace", boom)
    with pytest.raises(OSError):
        uploads.atomic_write_text(target, "新内容")
    assert target.read_text(encoding="utf-8") == "旧内容"
    assert not list(tmp_path.glob("*.part"))


def test_atomic_write_failure_on_new_file_leaves_nothing(tmp_path, monkeypatch):
    """写新文件时失败：目标文件不存在，也不留 .part。"""
    monkeypatch.setattr(uploads.os, "replace",
                        lambda src, dst: (_ for _ in ()).throw(OSError("失败")))
    target = tmp_path / "new.md"
    with pytest.raises(OSError):
        uploads.atomic_write_bytes(target, b"data")
    assert not target.exists()
    assert not list(tmp_path.glob("*.part"))


def test_save_session_ext_file_atomic(tmp_path, monkeypatch):
    """会话扩展上下文落盘无 .part 残留（AC-3）。"""
    monkeypatch.setattr(uploads, "SESSION_FILES_DIR", tmp_path / "SessionFiles")
    key = uploads.save_session_ext_file("s1", "笔记.md", "正文内容")
    p = uploads.session_ext_dir("s1") / key
    assert p.read_text(encoding="utf-8") == "正文内容"
    assert not list(uploads.SESSION_FILES_DIR.rglob("*.part"))


def test_zip_extract_members_atomic(tmp_path):
    """zip 解压产物原子落盘，目录中无 .part 残留（AC-5）。"""
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("docs/a.md", "甲")
        zf.writestr("docs/b.md", "乙")
    out = tmp_path / "out"
    out.mkdir()
    skipped = []
    uploads._process_zip_upload(buf.getvalue(), out, skipped)
    assert skipped == []
    assert not list(out.rglob("*.part"))
    assert (out / "docs" / "a.md").read_text(encoding="utf-8") == "甲"


# ---- 启动残留清理（spec AC-6/7/8/12）

@pytest.fixture()
def cleanup_env(tmp_path, monkeypatch):
    """隔离三类扫描根：系统临时目录、资产库、SessionFiles。"""
    import time

    temp_root = tmp_path / "temp"
    assets_root = tmp_path / "assets"
    sess_root = tmp_path / "SessionFiles"
    for d in (temp_root, assets_root, sess_root):
        d.mkdir()
    monkeypatch.setattr(uploads.tempfile, "gettempdir", lambda: str(temp_root))
    monkeypatch.setattr(uploads, "ASSETS_DIR", assets_root)
    monkeypatch.setattr(uploads, "SESSION_FILES_DIR", sess_root)
    return uploads, temp_root, assets_root, sess_root, time


def test_cleanup_removes_stale_parse_temp_dirs(cleanup_env):
    """超过年龄阈值的 wiki_ctx_* / wiki_asset_* 目录被删除（AC-6）。"""
    mod, temp_root, _, _, time = cleanup_env
    old = temp_root / "wiki_ctx_abc"
    old2 = temp_root / "wiki_asset_xyz"
    keep = temp_root / "unrelated_dir"
    for d in (old, old2, keep):
        d.mkdir()
        (d / "x.png").write_bytes(b"1")
    past = time.time() - 7200
    for d in (old, old2, keep):
        os.utime(d, (past, past))

    removed = mod.cleanup_stale_artifacts()
    assert removed == 2
    assert not old.exists() and not old2.exists()
    assert keep.exists()


def test_cleanup_keeps_fresh_parse_temp_dirs(cleanup_env):
    """未超过阈值的目录保留（可能是另一实例正在使用，AC-7）。"""
    mod, temp_root, _, _, _ = cleanup_env
    fresh = temp_root / "wiki_ctx_new"
    fresh.mkdir()
    (fresh / "x.png").write_bytes(b"1")

    assert mod.cleanup_stale_artifacts() == 0
    assert fresh.exists()


def test_cleanup_removes_stale_part_files(cleanup_env):
    """资产库与 SessionFiles 中过期的隐藏 .part 被删除（AC-8）。"""
    mod, _, assets_root, sess_root, time = cleanup_env
    a_part = assets_root / "sub" / ".note.md.part"
    s_part = sess_root / "s1" / ".ext.md.part"
    fresh_part = assets_root / ".fresh.md.part"
    normal = assets_root / "sub" / "note.md"
    for p in (a_part, s_part, fresh_part, normal):
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"x")
    past = time.time() - 7200
    for p in (a_part, s_part):
        os.utime(p, (past, past))

    removed = mod.cleanup_stale_artifacts()
    assert removed == 2
    assert not a_part.exists() and not s_part.exists()
    assert fresh_part.exists()          # 阈值内保留
    assert normal.exists()              # 正常资产不受影响


def test_cleanup_ignores_non_hidden_part(cleanup_env):
    """非隐藏的 *.part（用户自己命名的文件）不被当残留删除。"""
    mod, _, assets_root, _, time = cleanup_env
    keep = assets_root / "manual.part"
    keep.write_bytes("用户文件".encode("utf-8"))
    past = time.time() - 7200
    os.utime(keep, (past, past))

    assert mod.cleanup_stale_artifacts() == 0
    assert keep.exists()


def test_cleanup_is_idempotent_and_tolerant(cleanup_env, monkeypatch):
    """重复调用不抛异常；单个条目删除失败不影响其他条目（AC-12）。"""
    mod, temp_root, assets_root, _, time = cleanup_env
    bad = temp_root / "wiki_ctx_bad"
    good = temp_root / "wiki_ctx_good"
    for d in (bad, good):
        d.mkdir()
    past = time.time() - 7200
    for d in (bad, good):
        os.utime(d, (past, past))

    real_rmtree = mod.shutil.rmtree

    def flaky_rmtree(path, *args, **kwargs):
        if Path(path).name == "wiki_ctx_bad":
            raise OSError("占用中")
        return real_rmtree(path, *args, **kwargs)

    monkeypatch.setattr(mod.shutil, "rmtree", flaky_rmtree)
    removed = mod.cleanup_stale_artifacts()
    assert removed == 1                  # good 被删，bad 失败但不影响
    assert good.exists() is False
    assert bad.exists() is True
    # 再跑一次不抛异常
    mod.cleanup_stale_artifacts() is not None


# ---- Markdown 图片引用扫描与改写 ----

from sources.webui.uploads import scan_md_local_image_refs, rewrite_md_image_refs


def test_scan_local_image_refs_filters_remote_and_non_image():
    """只返回本地图片引用，过滤远程、内联 dataURL、非图片扩展名。"""
    md = (
        "![本地](images/a.png)\n"
        "![远程](https://example.com/b.jpg)\n"
        "![内联](data:image/png;base64,xxx)\n"
        "![非图](doc.pdf)\n"
        "![本地2](./pic.gif)\n"
    )
    refs = scan_md_local_image_refs(md)
    assert refs == ["images/a.png", "./pic.gif"]


def test_scan_local_image_refs_dedup_keeps_order():
    """重复引用去重，保持首次出现顺序。"""
    md = "![a](x.png)\n![b](y.png)\n![c](x.png)"
    assert scan_md_local_image_refs(md) == ["x.png", "y.png"]


def test_rewrite_image_refs_replaces_only_mapped():
    """只改写 rewrite_map 中的引用，其余原样保留。"""
    md = "![a](x.png)\n![b](y.png)\n![c](z.png)"
    out = rewrite_md_image_refs(md, {"x.png": "images/d/x.png", "y.png": "images/d/y.png"})
    assert "images/d/x.png" in out
    assert "images/d/y.png" in out
    assert "z.png" in out  # 未映射，原样保留


def test_rewrite_image_refs_preserves_alt_and_title():
    """改写时保留 alt 文本和 title 属性。"""
    md = '![我的图](pic.png "标题")'
    out = rewrite_md_image_refs(md, {"pic.png": "images/d/pic.png"})
    assert out == '![我的图](images/d/pic.png "标题")'


def test_rewrite_image_refs_empty_map_returns_original():
    """空映射表直接返回原文。"""
    md = "![a](x.png)"
    assert rewrite_md_image_refs(md, {}) == md


def test_scan_absolute_path_with_spaces():
    """资产库导出的绝对路径含空格（如 LLM 猫工坊）时仍能正确提取。"""
    md = '![](/Users/xx/LLM 猫工坊/assets/sess/images/5.jpg)'
    refs = scan_md_local_image_refs(md)
    assert len(refs) == 1
    assert refs[0].endswith('/5.jpg')
    assert 'LLM 猫工坊' in refs[0]


def test_rewrite_absolute_path_with_spaces():
    """带空格的绝对路径引用可被改写为相对路径。"""
    abs_path = '/Users/xx/LLM 猫工坊/assets/sess/images/5.jpg'
    md = f'![]({abs_path})'
    out = rewrite_md_image_refs(md, {abs_path: 'images/doc/5.jpg'})
    assert out == '![](images/doc/5.jpg)'
