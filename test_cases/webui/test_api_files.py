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
"""Raw 文件 API 路由测试（sources/webui/api_files.py）。

覆盖 spec《PDF 文档解析.md》AC-13：知识库列表双击 PDF 查看内容，展示为分页源
文档按页码顺序拼接的结果；同时回归 doc/docx 的既有拼接行为与不支持类型。

覆盖 spec《知识库文件操作重构.md》：删除路由使用 doc_rebuilder.delete_file
（永不硬拒绝，内部协作式停止 + 级联清理）。
"""

import json

import pytest

from sources.docproc import doc_deleter, doc_rebuilder
from sources.webui import api_files


@pytest.fixture()
def files_api_env(tmp_path, monkeypatch):
    """FilesApiMixin Handler 替身，Raw / Source 指向临时目录。"""
    raw = tmp_path / "Raw"
    source = tmp_path / "Wiki" / "source"
    wiki = tmp_path / "Wiki"
    raw.mkdir(parents=True)
    source.mkdir(parents=True)
    monkeypatch.setattr(doc_rebuilder, "RAW_DIR", raw)
    monkeypatch.setattr(doc_rebuilder, "SOURCE_DIR", source)
    monkeypatch.setattr(doc_deleter, "RAW_DIR", raw)
    monkeypatch.setattr(doc_deleter, "WIKI_DIR", wiki)

    class Handler(api_files.FilesApiMixin):
        def __init__(self, path="/"):
            self.path = path
            self.headers = {}
            self.responses = []

        def _send_json(self, obj, status=200):
            self.responses.append((obj, status))

    return raw, source, Handler


def _get(Handler, name, src=None):
    query = f"?name={name}" + ("&src=1" if src else "")
    h = Handler(f"/api/raw_file/content{query}")
    assert h._route_get_files("/api/raw_file/content") is True
    return h.responses[-1][0], h.responses[-1][1]


def test_session_ext_txt_download_keeps_original_extension(tmp_path, monkeypatch):
    """临时附件 .txt 支持 download=1 原文件下载。"""
    from sources.webui import uploads

    monkeypatch.setattr(uploads, "SESSION_FILES_DIR", tmp_path)
    key = uploads.save_session_ext_file("s1", "说明.txt", "第一行\n第二行\n")

    class Handler(api_files.FilesApiMixin):
        def __init__(self, path):
            self.path = path
            self.download = None

        def _send_json(self, obj, status=200):
            self.responses = [(obj, status)]

        def _send_download(self, payload, name, content_type):
            self.download = (payload, name, content_type)

    h = Handler(f"/api/session_ext_file?sid=s1&key={key}&download=1")
    assert h._route_get_files("/api/session_ext_file") is True
    assert h.download is not None
    payload, name, ctype = h.download
    assert payload == "第一行\n第二行\n".encode("utf-8")
    assert name == key and name.endswith(".txt")
    assert "text/plain" in ctype


def test_pdf_content_concatenates_pages(files_api_env):
    """PDF 双击查看：分页源文档按页码顺序拼接（并非 Raw 原文）。"""
    raw, source, Handler = files_api_env
    (raw / "白皮书.pdf").write_bytes(b"%PDF-1.4")
    (source / "白皮书_page_002.md").write_text("第二页内容", encoding="utf-8")
    (source / "白皮书_page_001.md").write_text("第一页内容", encoding="utf-8")

    obj, status = _get(Handler, "白皮书.pdf")
    assert status == 200
    assert obj["ok"] is True
    assert obj["md"] == "第一页内容\n\n第二页内容"


def test_pdf_content_rewrites_image_path(files_api_env):
    """分页 md 中的 ../images/ 相对路径改写为静态路由 /wiki_images/。"""
    raw, source, Handler = files_api_env
    (raw / "手册.pdf").write_bytes(b"%PDF-1.4")
    (source / "手册_page_001.md").write_text(
        "![图片](../images/手册/image_1.png)", encoding="utf-8")

    obj, _ = _get(Handler, "手册.pdf")
    assert "/wiki_images/手册/image_1.png" in obj["md"]
    assert "../images/" not in obj["md"]


def test_docx_content_still_concatenates_pages(files_api_env):
    """回归：docx 分页拼接行为不变。"""
    raw, source, Handler = files_api_env
    (raw / "说明.docx").write_bytes(b"PK\x03\x04")
    (source / "说明_page_001.md").write_text("A", encoding="utf-8")
    (source / "说明_page_010.md").write_text("B", encoding="utf-8")

    obj, _ = _get(Handler, "说明.docx")
    assert obj["md"] == "A\n\nB"


def test_pdf_content_without_pages_reports_empty(files_api_env):
    """尚未转换（无分页产物）时返回 empty 标记，前端提示空内容而非报错。"""
    raw, _source, Handler = files_api_env
    (raw / "未转换.pdf").write_bytes(b"%PDF-1.4")

    obj, status = _get(Handler, "未转换.pdf")
    assert status == 200
    assert obj["empty"] is True and obj["md"] == ""


def test_md_content_returns_raw_text(files_api_env):
    """回归：source 不存在时 .md 按 Raw 原文返回（type=md）。"""
    raw, _source, Handler = files_api_env
    (raw / "笔记.md").write_text("# 笔记\n正文", encoding="utf-8")

    obj, _ = _get(Handler, "笔记.md")
    assert obj["type"] == "md"
    assert obj["md"] == "# 笔记\n正文"


def test_md_content_prefers_source_when_exists(files_api_env):
    """.md 预览优先返回解析后的 source（含术语链接/图片描述），图片路径走 /wiki_images/。"""
    raw, source, Handler = files_api_env
    (raw / "中药黄精百科.md").write_text(
        "# 黄精\n![黄精植株](images/中药黄精百科/p.jpg)", encoding="utf-8")
    (source / "中药黄精百科.md").write_text(
        "# [[黄精]]\n![黄精植株](../images/中药黄精百科/p.jpg)\n\n"
        "> **图片描述**：一株开花的黄精属植物。",
        encoding="utf-8")

    obj, _ = _get(Handler, "中药黄精百科.md")
    assert obj["type"] == "source"
    assert "[[黄精]]" in obj["md"]
    assert "图片描述" in obj["md"]
    assert "/wiki_images/中药黄精百科/p.jpg" in obj["md"]
    assert "../images/" not in obj["md"]


def test_source_view_pdf_page(files_api_env):
    """src=1：召回文档双击，直接读取分页 source md。"""
    _raw, source, Handler = files_api_env
    (source / "白皮书_page_001.md").write_text("第一页内容", encoding="utf-8")

    obj, _ = _get(Handler, "白皮书_page_001.md", src=1)
    assert obj["type"] == "source"
    assert obj["md"] == "第一页内容"


def test_md_content_rewrites_image_path_to_raw_images(files_api_env):
    """.md 查看时，Raw 内 images/<stem>/<file> 引用改写为 /raw_images/<stem>/<file>。"""
    raw, _source, Handler = files_api_env
    (raw / "中药黄精百科.md").write_text(
        "![黄精植株](images/中药黄精百科/Polygonatum.jpg)\n"
        "![黄精枝叶](images/中药黄精百科/IMG_7466.jpg)",
        encoding="utf-8")

    obj, _ = _get(Handler, "中药黄精百科.md")
    assert obj["type"] == "md"
    assert "/raw_images/中药黄精百科/Polygonatum.jpg" in obj["md"]
    assert "/raw_images/中药黄精百科/IMG_7466.jpg" in obj["md"]
    assert "](images/" not in obj["md"]


def test_raw_images_route_serves_file(files_api_env):
    """/raw_images/<rel> 从 Raw/images/ 下读取图片并返回 200。"""
    raw, _source, Handler = files_api_env
    img_dir = raw / "images" / "中药黄精百科"
    img_dir.mkdir(parents=True)
    (img_dir / "Polygonatum.jpg").write_bytes(b"\xff\xd8\xff\xe0fake-jpeg")

    from sources.webui import api_pages

    class H(api_pages.PageApiMixin):
        def __init__(self):
            self._status = None
            self._headers = {}
            self._body = b""
        def send_response(self, s): self._status = s
        def send_header(self, k, v): self._headers[k] = v
        def end_headers(self): pass
        @property
        def wfile(self):
            outer = self
            class W:
                def write(self_, data): outer._body += data
            return W()

    h = H()
    assert h._route_get_wiki("/raw_images/中药黄精百科/Polygonatum.jpg") is True
    assert h._status == 200
    assert h._body == b"\xff\xd8\xff\xe0fake-jpeg"
    assert h._headers["Content-Type"] == "image/jpeg"


def test_raw_images_route_404_for_missing(files_api_env):
    """/raw_images/<rel> 文件不存在时返回 404。"""
    raw, _source, Handler = files_api_env
    (raw / "images").mkdir(parents=True, exist_ok=True)

    from sources.webui import api_pages

    class H(api_pages.PageApiMixin):
        def __init__(self):
            self._status = None
        def send_response(self, s): self._status = s
        def send_header(self, k, v): pass
        def end_headers(self): pass
        @property
        def wfile(self):
            class W:
                def write(self_, data): pass
            return W()

    h = H()
    assert h._route_get_wiki("/raw_images/不存在/xxx.jpg") is True
    assert h._status == 404


def test_raw_images_route_rejects_traversal(files_api_env):
    """/raw_images/ 防路径穿越：../ 跳出 Raw/images 时返回 403。"""
    raw, _source, Handler = files_api_env
    (raw / "images").mkdir(parents=True, exist_ok=True)

    from sources.webui import api_pages

    class H(api_pages.PageApiMixin):
        def __init__(self):
            self._status = None
        def send_response(self, s): self._status = s
        def send_header(self, k, v): pass
        def end_headers(self): pass
        @property
        def wfile(self):
            class W:
                def write(self_, data): pass
            return W()

    h = H()
    assert h._route_get_wiki("/raw_images/../../etc/passwd") is True
    assert h._status == 403


# ---- 删除路由：使用 doc_rebuilder.delete_file（永不硬拒绝）----

def _deleter_stats():
    """delete_raw_file 的返回值形状（删除成功日志会读取这些字段）。"""
    return {"source_files_removed": [], "terms_removed": [], "terms_kept": [],
            "term_document_links_removed": 0, "vectors_removed": 0}


def _patch_delete_file(monkeypatch, results_by_name):
    """按文件名返回预设结果的 delete_file mock。"""
    calls = []

    def fake_delete(name):
        calls.append(name)
        if name in results_by_name:
            return results_by_name[name]
        return {"ok": True, "stats": _deleter_stats(), "error": None}

    monkeypatch.setattr(doc_rebuilder, "delete_file", fake_delete)
    return calls


def _post_delete_batch(Handler, names):
    h = Handler("/api/raw_files/delete_batch")
    body = json.dumps({"files": names}).encode("utf-8")
    assert h._route_post_files("/api/raw_files/delete_batch", body) is True
    return h.responses[-1]


def test_delete_batch_running_file_still_deletable(files_api_env, monkeypatch):
    """running 的文件 delete_file 内部会协作式停止再清理——路由层不再硬拒绝。"""
    _raw, _source, Handler = files_api_env
    calls = _patch_delete_file(monkeypatch, {})

    obj, status = _post_delete_batch(Handler, ["大文件.pdf"])
    assert status == 200
    assert obj["succeeded"] == 1
    assert calls == ["大文件.pdf"]


def test_delete_batch_allows_failed_file(files_api_env, monkeypatch):
    """failed 的文件可立即删除。"""
    _raw, _source, Handler = files_api_env
    _patch_delete_file(monkeypatch, {})

    obj, status = _post_delete_batch(Handler, ["加密.pdf"])
    assert status == 200
    assert obj["succeeded"] == 1 and obj["failed"] == 0


def test_delete_batch_mixed_batch_reports_per_file(files_api_env, monkeypatch):
    """混合批次：每个文件独立调用 delete_file，结果逐文件报告。"""
    _raw, _source, Handler = files_api_env
    results = {
        "坏.pdf": {"ok": True, "stats": _deleter_stats(), "error": None},
        "好.md": {"ok": False, "stats": None, "error": "文件不存在"},
    }
    calls = _patch_delete_file(monkeypatch, results)

    obj, _status = _post_delete_batch(Handler, ["坏.pdf", "好.md"])
    assert obj["succeeded"] == 1 and obj["failed"] == 1
    assert calls == ["坏.pdf", "好.md"]
    by_file = {r["file"]: r for r in obj["results"]}
    assert by_file["坏.pdf"]["ok"] is True
    assert by_file["好.md"]["ok"] is False


def test_delete_batch_idle_deletes_normally(files_api_env, monkeypatch):
    """回归：非重建期间批量删除不受任何额外限制。"""
    _raw, _source, Handler = files_api_env
    calls = _patch_delete_file(monkeypatch, {})

    obj, status = _post_delete_batch(Handler, ["a.md"])
    assert status == 200 and obj["succeeded"] == 1


def test_delete_single_running_no_longer_rejected(files_api_env, monkeypatch):
    """DELETE 单文件：running 的文件不再 409 硬拒绝——delete_file 内部处理停止。"""
    _raw, _source, Handler = files_api_env
    _patch_delete_file(monkeypatch, {})

    h = Handler("/api/raw_files/排队中.md")
    assert h._route_delete_files("/api/raw_files/排队中.md") is True
    obj, status = h.responses[-1]
    assert status == 200
    assert obj["ok"] is True


def test_delete_single_unknown_returns_404(files_api_env, monkeypatch):
    """DELETE 不存在的文件：delete_file 返回 ok=False + "不存在" → 404。"""
    _raw, _source, Handler = files_api_env
    _patch_delete_file(monkeypatch, {
        "幽灵.md": {"ok": False, "stats": None, "error": "Raw 文件不存在: 幽灵.md"},
    })

    h = Handler("/api/raw_files/幽灵.md")
    assert h._route_delete_files("/api/raw_files/幽灵.md") is True
    obj, status = h.responses[-1]
    assert status == 404


def test_delete_single_failed_file_deletable(files_api_env, monkeypatch):
    """DELETE 单文件：已失败的文件直接删除成功。"""
    _raw, _source, Handler = files_api_env
    _patch_delete_file(monkeypatch, {})

    h = Handler("/api/raw_files/加密.pdf")
    assert h._route_delete_files("/api/raw_files/加密.pdf") is True
    obj, status = h.responses[-1]
    assert status == 200 and obj["ok"] is True


# ---- 上传：Markdown 图片收集与改写 ----

def _multipart_body(files, boundary="TESTBOUND"):
    """构造 multipart/form-data body，files 为 [(filename, bytes/str), ...]。"""
    body = b""
    for fname, data in files:
        if isinstance(data, str):
            data = data.encode("utf-8")
        body += (
            f'--{boundary}\r\nContent-Disposition: form-data; name="file"; '
            f'filename="{fname}"\r\n\r\n'
        ).encode("utf-8")
        body += data + b"\r\n"
    body += f'--{boundary}--\r\n'.encode("utf-8")
    return body, f"multipart/form-data; boundary={boundary}"


def _post_upload(Handler, files):
    body, ctype = _multipart_body(files)
    h = Handler("/api/raw_files/upload")
    h.headers["Content-Type"] = ctype
    assert h._route_post_files("/api/raw_files/upload", body) is True
    return h.responses[-1]


def test_upload_md_with_images_copies_and_rewrites(files_api_env):
    """上传 .md + 引用图片：图片复制到 Raw/images/<stem>/，引用改写。"""
    raw, _source, Handler = files_api_env
    md_text = "![图1](images/pic.png)\n正文"
    img_data = b"\x89PNG\r\n\x1a\nfake"
    obj, status = _post_upload(Handler, [
        ("doc.md", md_text),
        ("images/pic.png", img_data),
    ])
    assert status == 200
    assert "doc.md" in obj["saved"]
    # 图片复制到 Raw/images/doc/pic.png
    assert (raw / "images" / "doc" / "pic.png").read_bytes() == img_data
    # .md 引用被改写
    assert "images/doc/pic.png" in (raw / "doc.md").read_text(encoding="utf-8")


def test_upload_unreferenced_image_not_saved(files_api_env):
    """上传未被 .md 引用的图片：不落盘到 Raw，不污染 Raw 目录。"""
    raw, _source, Handler = files_api_env
    obj, _ = _post_upload(Handler, [
        ("doc.md", "无图片引用"),
        ("images/extra.png", b"\x89PNG"),
    ])
    assert "doc.md" in obj["saved"]
    # Raw 下不应出现 images 目录
    assert not (raw / "images").exists()


def test_upload_md_missing_image_keeps_reference(files_api_env):
    """上传 .md 引用图片不在批次中：引用原样保留，不阻断导入。"""
    raw, _source, Handler = files_api_env
    md_text = "![图](images/missing.png)\n正文"
    obj, _ = _post_upload(Handler, [("doc.md", md_text)])
    assert "doc.md" in obj["saved"]
    assert (raw / "doc.md").read_text(encoding="utf-8") == md_text


def test_upload_md_image_matched_by_basename(files_api_env):
    """上传 .md 引用 images/pic.png，批次中图片名为 pic.png（无路径）：基名匹配。"""
    raw, _source, Handler = files_api_env
    md_text = "![图](images/pic.png)"
    img_data = b"\x89PNG"
    obj, _ = _post_upload(Handler, [
        ("doc.md", md_text),
        ("pic.png", img_data),
    ])
    assert "doc.md" in obj["saved"]
    assert (raw / "images" / "doc" / "pic.png").read_bytes() == img_data
    assert "images/doc/pic.png" in (raw / "doc.md").read_text(encoding="utf-8")


def test_upload_remote_image_reference_kept(files_api_env):
    """远程图片引用不收集、不改写。"""
    raw, _source, Handler = files_api_env
    md_text = "![远程](https://example.com/pic.png)\n![本地](local.png)"
    img_data = b"\x89PNG"
    obj, _ = _post_upload(Handler, [
        ("doc.md", md_text),
        ("local.png", img_data),
    ])
    text = (raw / "doc.md").read_text(encoding="utf-8")
    # 远程引用原样保留
    assert "https://example.com/pic.png" in text
    # 本地引用被改写
    assert "images/doc/local.png" in text


def test_upload_multiple_dirs_same_image_name_matches_each_dir(files_api_env):
    """同时上传多个目录且内含同名图片：按各自目录精确匹配，不互相串图。"""
    raw, _source, Handler = files_api_env
    img_a, img_b = b"\x89PNGA", b"\x89PNGB"
    obj, status = _post_upload(Handler, [
        ("目录A/当归.md", "![图](images/pic.png)"),
        ("目录A/images/pic.png", img_a),
        ("目录B/黄精.md", "![图](images/pic.png)"),
        ("目录B/images/pic.png", img_b),
    ])
    assert status == 200
    assert set(obj["saved"]) == {"当归.md", "黄精.md"}
    assert (raw / "images" / "当归" / "pic.png").read_bytes() == img_a
    assert (raw / "images" / "黄精" / "pic.png").read_bytes() == img_b
    assert "images/当归/pic.png" in (raw / "当归.md").read_text(encoding="utf-8")
    assert "images/黄精/pic.png" in (raw / "黄精.md").read_text(encoding="utf-8")


def test_upload_txt_converted_to_md(files_api_env):
    """.txt 入库前转换为带 _txt 标记的 .md：编码识别 + 换行归一化，不落 .txt 原文件。"""
    raw, _source, Handler = files_api_env
    obj, status = _post_upload(Handler, [
        ("笔记.txt", "Hello\r\n第二行\r\n"),
    ])
    assert status == 200
    assert obj["saved"] == ["笔记_txt.md"]
    assert (raw / "笔记_txt.md").read_text(encoding="utf-8") == "Hello\n第二行\n"
    assert not (raw / "笔记.txt").exists()

    # 已有的同名 .md 不受影响：.txt 仍能入库，二者共存
    (raw / "笔记.md").write_text("原 md 内容", encoding="utf-8")
    again, _ = _post_upload(Handler, [("笔记.txt", "另一份内容")])
    assert again["saved"] == []
    assert again["skipped"][0]["reason"] == "同名文件已存在"
    assert (raw / "笔记.md").read_text(encoding="utf-8") == "原 md 内容"
    assert (raw / "笔记_txt.md").read_text(encoding="utf-8") == "Hello\n第二行\n"


# ---- 资产库 Markdown 导入 ----

def _post_import_asset(Handler, session_id, paths):
    body = json.dumps({"session_id": session_id, "paths": paths}).encode("utf-8")
    h = Handler("/api/raw_files/import_asset")
    h.headers["Content-Type"] = "application/json"
    assert h._route_post_files("/api/raw_files/import_asset", body) is True
    return h.responses[-1]


def test_import_asset_copies_md_and_images(files_api_env, monkeypatch, tmp_path):
    """资产库 .md 拖入知识库：.md 复制到 Raw，引用图片复制到 Raw/images/<stem>/。"""
    raw, _source, Handler = files_api_env
    # 构造资产目录
    asset_root = tmp_path / "assets" / "sess1"
    (asset_root / "sub").mkdir(parents=True)
    (asset_root / "sub" / "note.md").write_text("![图](img/pic.png)\n内容", encoding="utf-8")
    (asset_root / "sub" / "img").mkdir()
    img_data = b"\x89PNG\r\n\x1a\nasset"
    (asset_root / "sub" / "img" / "pic.png").write_bytes(img_data)

    monkeypatch.setattr(api_files, "_assets_root", lambda sid: asset_root if sid == "s1" else None)

    obj, status = _post_import_asset(Handler, "s1", ["sub/note.md"])
    assert status == 200
    assert "note.md" in obj["saved"]
    assert (raw / "note.md").exists()
    assert (raw / "images" / "note" / "pic.png").read_bytes() == img_data
    assert "images/note/pic.png" in (raw / "note.md").read_text(encoding="utf-8")


def test_import_asset_directory_recursive(files_api_env, monkeypatch, tmp_path):
    """拖入目录时递归导入其中所有 .md。"""
    raw, _source, Handler = files_api_env
    asset_root = tmp_path / "assets" / "sess1"
    (asset_root / "d1").mkdir(parents=True)
    (asset_root / "d1" / "a.md").write_text("A", encoding="utf-8")
    (asset_root / "d1" / "d2").mkdir()
    (asset_root / "d1" / "d2" / "b.md").write_text("B", encoding="utf-8")

    monkeypatch.setattr(api_files, "_assets_root", lambda sid: asset_root if sid == "s1" else None)

    obj, _ = _post_import_asset(Handler, "s1", ["d1"])
    assert set(obj["saved"]) == {"a.md", "b.md"}


def test_import_asset_rejects_outside_path(files_api_env, monkeypatch, tmp_path):
    """图片路径越界（..）时拒绝复制，不读取目录外文件。"""
    raw, _source, Handler = files_api_env
    asset_root = tmp_path / "assets" / "sess1"
    asset_root.mkdir(parents=True)
    # 引用资产目录外的图片
    (asset_root / "note.md").write_text("![图](../secret.png)", encoding="utf-8")
    outside = tmp_path / "secret.png"
    outside.write_bytes(b"\x89PNG")

    monkeypatch.setattr(api_files, "_assets_root", lambda sid: asset_root if sid == "s1" else None)

    obj, _ = _post_import_asset(Handler, "s1", ["note.md"])
    assert "note.md" in obj["saved"]
    # 越界图片未被复制
    assert not (raw / "images" / "note").exists()
    # 引用原样保留
    assert "../secret.png" in (raw / "note.md").read_text(encoding="utf-8")


def test_import_asset_invalid_session_returns_404(files_api_env, monkeypatch):
    """session_id 无效或无资产目录时返回 404。"""
    _raw, _source, Handler = files_api_env
    monkeypatch.setattr(api_files, "_assets_root", lambda sid: None)
    obj, status = _post_import_asset(Handler, "bad", ["x.md"])
    assert status == 404


def test_import_asset_absolute_path_with_spaces(files_api_env, monkeypatch, tmp_path):
    """资产库 .md 使用带空格的绝对路径引用图片时，图片仍被正确复制与改写。"""
    raw, _source, Handler = files_api_env
    asset_root = tmp_path / "LLM 猫工坊" / "assets" / "sess1"
    (asset_root / "images").mkdir(parents=True)
    img_data = b"\x89PNG\r\n\x1a\nasset"
    (asset_root / "images" / "5.jpg").write_bytes(img_data)
    # .md 使用绝对路径引用图片（路径含空格）
    abs_img = str(asset_root / "images" / "5.jpg")
    (asset_root / "note.md").write_text(f"![]({abs_img})\n内容", encoding="utf-8")

    monkeypatch.setattr(api_files, "_assets_root", lambda sid: asset_root if sid == "s1" else None)

    obj, _ = _post_import_asset(Handler, "s1", ["note.md"])
    assert "note.md" in obj["saved"]
    assert (raw / "images" / "note" / "5.jpg").read_bytes() == img_data
    text = (raw / "note.md").read_text(encoding="utf-8")
    assert "images/note/5.jpg" in text
    assert abs_img not in text  # 绝对路径已被改写


# ---- 删除：清理 Raw/images/<stem>/ ----

def test_delete_raw_file_cleans_images_subdir(files_api_env):
    """删除 Markdown 时，Raw/images/<stem>/ 被一并删除。"""
    raw, _source, _Handler = files_api_env
    wiki = raw.parent / "Wiki"
    (raw / "doc.md").write_text("![图](images/doc/pic.png)", encoding="utf-8")
    (raw / "images" / "doc").mkdir(parents=True)
    (raw / "images" / "doc" / "pic.png").write_bytes(b"\x89PNG")

    doc_deleter.delete_raw_file("doc.md", raw_dir=raw, wiki_dir=wiki)

    assert not (raw / "doc.md").exists()
    assert not (raw / "images" / "doc").exists()
    # Raw/images 若变空也被删除
    assert not (raw / "images").exists()


def test_delete_raw_file_keeps_other_images_subdir(files_api_env):
    """删除一个 Markdown 不影响其他 Markdown 的图片子目录。"""
    raw, _source, _Handler = files_api_env
    wiki = raw.parent / "Wiki"
    (raw / "a.md").write_text("a", encoding="utf-8")
    (raw / "b.md").write_text("b", encoding="utf-8")
    (raw / "images" / "a").mkdir(parents=True)
    (raw / "images" / "a" / "x.png").write_bytes(b"\x89PNG")
    (raw / "images" / "b").mkdir(parents=True)
    (raw / "images" / "b" / "y.png").write_bytes(b"\x89PNG")

    doc_deleter.delete_raw_file("a.md", raw_dir=raw, wiki_dir=wiki)

    assert not (raw / "a.md").exists()
    assert not (raw / "images" / "a").exists()
    # b 的图片保留
    assert (raw / "b.md").exists()
    assert (raw / "images" / "b" / "y.png").exists()


def test_delete_raw_md_cleans_wiki_images_subdir(files_api_env):
    """删除 Markdown 时，派生图片目录 Wiki/images/<stem>/ 也被清理，无残留。"""
    raw, _source, _Handler = files_api_env
    wiki = raw.parent / "Wiki"
    (raw / "当归.md").write_text("![图](images/当归/pic.png)", encoding="utf-8")
    (wiki / "images" / "当归").mkdir(parents=True, exist_ok=True)
    (wiki / "images" / "当归" / "pic.png").write_bytes(b"\x89PNG")

    doc_deleter.delete_raw_file("当归.md", raw_dir=raw, wiki_dir=wiki)

    assert not (wiki / "images" / "当归").exists()
