"""资产 API 路由与功能测试。

覆盖《会话资产管理》的验收标准：
- tree 接口目录排在文件前，. 开头项不出现；
- checksum 在资产任何增删改后变化；
- content 接口对 md/docx/doc/pdf 均能返回可读文本；目录递归返回子文件；
- 路径穿越（../、绝对路径）请求被拒绝；
- 上传重名文件自动追加 (N) 后缀，不覆盖已有文件；
- 删除正在编辑的文件后，前端编辑区收到 closed 信号并退出编辑态；
- save 接口拒绝非 .md 文件；
- 下载 output_dir 仅允许单级相对目录，防止路径穿越；
- docx 下载中 md_texts 覆盖注入（Mermaid 图以 PNG 嵌入的前置条件）。

HTTP 重命名/移动路由（用户右键菜单/拖拽）不迁移 editor_state：未保存内容仍留在
旧路径键下（spec §1.10 已如实记录该行为，疑似实现缺口）。相关用例断言当前实际
行为。
"""

import json
import sys
import zipfile
from io import BytesIO
from unittest.mock import MagicMock

import pytest

from sources.webui import api_assets


@pytest.fixture()
def assets_api_env(tmp_path, monkeypatch):
    """AssetsApiMixin Handler 替身，资产根指向临时目录。"""
    root = tmp_path / "assets"
    root.mkdir()

    def fake_assets_root(sid):
        return root if sid == "s1" else None

    monkeypatch.setattr(api_assets, "_assets_root", fake_assets_root)

    class Handler(api_assets.AssetsApiMixin):
        def __init__(self, path="/"):
            self.path = path
            self.headers = {}
            self.responses = []
            self.downloads = []

        def _send_json(self, obj, status=200):
            self.responses.append((obj, status))

        def _send_download(self, payload, name, ctype):
            self.downloads.append((payload, name, ctype))

    return root, Handler


def _post(h, action, payload):
    body = json.dumps(payload).encode("utf-8")
    return h._route_post_assets(f"/api/assets/s1/{action}", body)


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


# ---- tree：目录优先、跳过隐藏项

def test_tree_dirs_before_files_and_skip_hidden(assets_api_env):
    root, Handler = assets_api_env
    (root / "z.md").write_text("a", encoding="utf-8")
    (root / "sub").mkdir()
    (root / "sub" / "b.md").write_text("b", encoding="utf-8")
    (root / ".hidden").write_text("h", encoding="utf-8")
    h = Handler("/api/assets/s1/tree")
    h._route_get_assets("/api/assets/s1/tree")
    obj, status = h.responses[-1]
    assert status == 200 and obj["ok"] is True
    tree = obj["tree"]
    assert tree[0]["name"] == "sub" and tree[0]["type"] == "dir"
    assert tree[1]["name"] == "z.md" and tree[1]["type"] == "file"
    assert ".hidden" not in [n["name"] for n in tree]


def test_tree_unknown_session_404(assets_api_env):
    _, Handler = assets_api_env
    h = Handler("/api/assets/zzz/tree")
    h._route_get_assets("/api/assets/zzz/tree")
    obj, status = h.responses[-1]
    assert status == 404 and obj["ok"] is False


# ---- checksum：增删改后变化

def test_checksum_empty_dir_stable(assets_api_env):
    """空目录 checksum 稳定（md5 空串），作为轮询基线。"""
    _, Handler = assets_api_env
    h = Handler("/api/assets/s1/checksum")
    h._route_get_assets("/api/assets/s1/checksum")
    obj = h.responses[-1][0]
    assert obj["ok"] is True and isinstance(obj["checksum"], str) and obj["checksum"]
    h2 = Handler("/api/assets/s1/checksum")
    h2._route_get_assets("/api/assets/s1/checksum")
    assert h2.responses[-1][0]["checksum"] == obj["checksum"]


def test_checksum_changes_on_create_modify_delete(assets_api_env):
    root, Handler = assets_api_env
    h1 = Handler("/api/assets/s1/checksum")
    h1._route_get_assets("/api/assets/s1/checksum")
    c0 = h1.responses[-1][0]["checksum"]

    (root / "a.md").write_text("v1", encoding="utf-8")
    h2 = Handler("/api/assets/s1/checksum")
    h2._route_get_assets("/api/assets/s1/checksum")
    c1 = h2.responses[-1][0]["checksum"]
    assert c1 != c0

    import time
    time.sleep(0.001)
    (root / "a.md").write_text("v2", encoding="utf-8")
    h3 = Handler("/api/assets/s1/checksum")
    h3._route_get_assets("/api/assets/s1/checksum")
    c2 = h3.responses[-1][0]["checksum"]
    assert c2 != c1

    (root / "a.md").unlink()
    h4 = Handler("/api/assets/s1/checksum")
    h4._route_get_assets("/api/assets/s1/checksum")
    assert h4.responses[-1][0]["checksum"] == c0


# ---- content：多类型读取与路径穿越

def test_content_md_direct(assets_api_env):
    root, Handler = assets_api_env
    (root / "a.md").write_text("正文", encoding="utf-8")
    h = Handler("/api/assets/s1/content?path=a.md")
    h._route_get_assets("/api/assets/s1/content")
    obj, status = h.responses[-1]
    assert status == 200 and obj["ok"] is True
    assert obj["md"] == "正文" and obj["type"] == "md"


def test_content_docx_converted(assets_api_env, monkeypatch):
    root, Handler = assets_api_env
    (root / "b.docx").write_bytes(b"fake")
    monkeypatch.setattr(api_assets.doc_to_md, "convert_docx_to_md", lambda p: "docx文本")
    h = Handler("/api/assets/s1/content?path=b.docx")
    h._route_get_assets("/api/assets/s1/content")
    assert h.responses[-1][0]["md"] == "docx文本"


def test_content_doc_via_libreoffice_fallback(assets_api_env, monkeypatch):
    """真 OLE .doc：LibreOffice 转 docx → convert_docx_to_md；失败时 olefile 兜底。"""
    root, Handler = assets_api_env
    (root / "c.doc").write_bytes(b"fake")
    monkeypatch.setattr(api_assets.doc_to_md, "sniff_word_format", lambda p: "doc")
    monkeypatch.setattr(api_assets.doc_to_md, "extract_ole_doc_text", lambda p: "doc文本")
    h = Handler("/api/assets/s1/content?path=c.doc")
    h._route_get_assets("/api/assets/s1/content")
    assert h.responses[-1][0]["md"] == "doc文本"


def test_content_pdf_via_pdfminer(assets_api_env, monkeypatch):
    """PDF 读取复用 pdf_to_md.extract_pdf_text（魔数校验 + 统一错误提示）。"""
    root, Handler = assets_api_env
    (root / "d.pdf").write_bytes(b"%PDF-1.4\n")
    monkeypatch.setattr(api_assets.pdf_to_md, "extract_pdf_text",
                        lambda p: "pdf文本")
    h = Handler("/api/assets/s1/content?path=d.pdf")
    h._route_get_assets("/api/assets/s1/content")
    assert h.responses[-1][0]["md"] == "pdf文本"


def test_content_directory_recursive(assets_api_env):
    root, Handler = assets_api_env
    (root / "sub").mkdir()
    (root / "sub" / "x.md").write_text("inner", encoding="utf-8")
    (root / "sub" / "y.md").write_text("inner2", encoding="utf-8")
    h = Handler("/api/assets/s1/content?path=sub")
    h._route_get_assets("/api/assets/s1/content")
    obj, status = h.responses[-1]
    assert status == 200 and obj["type"] == "dir"
    assert {f["name"] for f in obj["files"]} == {"sub/x.md", "sub/y.md"}


def test_content_traversal_rejected(assets_api_env):
    _, Handler = assets_api_env
    for rel in ("../evil.md", "/abs.md", "..%2Fevil.md"):
        h = Handler(f"/api/assets/s1/content?path={rel}")
        h._route_get_assets("/api/assets/s1/content")
        assert h.responses[-1][1] == 400, rel


def test_content_unknown_session_404(assets_api_env):
    _, Handler = assets_api_env
    h = Handler("/api/assets/zzz/content?path=a.md")
    h._route_get_assets("/api/assets/zzz/content")
    assert h.responses[-1][1] == 404


# ---- create / rename / delete / save

def test_create_file_and_dir(assets_api_env):
    root, Handler = assets_api_env
    h = Handler()
    _post(h, "create", {"path": "a.md"})
    assert (root / "a.md").is_file()
    _post(h, "create", {"path": "sub", "is_dir": True})
    assert (root / "sub").is_dir()


def test_create_existing_conflict(assets_api_env):
    root, Handler = assets_api_env
    (root / "a.md").write_text("x", encoding="utf-8")
    h = Handler()
    _post(h, "create", {"path": "a.md"})
    assert h.responses[-1][1] == 409


def test_create_traversal_rejected(assets_api_env):
    _, Handler = assets_api_env
    h = Handler()
    _post(h, "create", {"path": "../evil.md"})
    assert h.responses[-1][1] == 400


def test_rename_success(assets_api_env):
    root, Handler = assets_api_env
    (root / "old.md").write_text("x", encoding="utf-8")
    h = Handler()
    _post(h, "rename", {"path": "old.md", "new_name": "new.md"})
    assert h.responses[-1][0]["ok"] is True
    assert (root / "new.md").is_file()
    assert not (root / "old.md").exists()


def test_rename_illegal_name_rejected(assets_api_env):
    root, Handler = assets_api_env
    (root / "a.md").write_text("x", encoding="utf-8")
    h = Handler()
    _post(h, "rename", {"path": "a.md", "new_name": "b/c.md"})
    assert h.responses[-1][1] == 400
    assert (root / "a.md").exists()


def test_rename_conflict_rejected(assets_api_env):
    root, Handler = assets_api_env
    (root / "a.md").write_text("x", encoding="utf-8")
    (root / "b.md").write_text("y", encoding="utf-8")
    h = Handler()
    _post(h, "rename", {"path": "a.md", "new_name": "b.md"})
    assert h.responses[-1][1] == 409


def test_delete_file_triggers_editor_closed(assets_api_env, editor_state_module):
    root, Handler = assets_api_env
    (root / "a.md").write_text("x", encoding="utf-8")
    es = editor_state_module.EditorState
    es.set_current("s1", "a.md", "a.md", True, root / "a.md")
    es.mark_dirty("s1", "a.md", "未保存", root / "a.md")
    h = Handler()
    _post(h, "delete", {"path": "a.md"})
    assert h.responses[-1][0]["ok"] is True
    assert es.get_current("s1") is None
    assert es.get_dirty("s1", "a.md") is None
    assert es.pop_closed("s1") == {"path": "a.md", "is_dir": False}


def test_delete_root_rejected(assets_api_env):
    _, Handler = assets_api_env
    h = Handler()
    _post(h, "delete", {"path": ""})
    assert h.responses[-1][1] == 400


def test_save_rejects_non_md(assets_api_env):
    root, Handler = assets_api_env
    (root / "a.txt").write_text("x", encoding="utf-8")
    h = Handler()
    _post(h, "save", {"path": "a.txt", "content": "y"})
    assert h.responses[-1][1] == 400
    assert (root / "a.txt").read_text(encoding="utf-8") == "x"


def test_save_writes_md(assets_api_env):
    root, Handler = assets_api_env
    (root / "a.md").write_text("old", encoding="utf-8")
    h = Handler()
    _post(h, "save", {"path": "a.md", "content": "new"})
    assert (root / "a.md").read_text(encoding="utf-8") == "new"


def test_save_missing_file_404(assets_api_env):
    _, Handler = assets_api_env
    h = Handler()
    _post(h, "save", {"path": "no.md", "content": "x"})
    assert h.responses[-1][1] == 404


# ---- upload

def test_upload_md_with_unique_suffix(assets_api_env):
    root, Handler = assets_api_env
    (root / "a.md").write_text("old", encoding="utf-8")
    body, ctype = _multipart(files=[("a.md", "new")])
    h = Handler()
    h.headers["Content-Type"] = ctype
    h._route_post_assets("/api/assets/s1/upload", body)
    obj = h.responses[-1][0]
    assert obj["ok"] is True
    assert "a (1).md" in obj["uploaded"]
    assert (root / "a (1).md").read_text(encoding="utf-8") == "new"


def test_upload_target_dir_subdir(assets_api_env):
    root, Handler = assets_api_env
    (root / "sub").mkdir()
    body, ctype = _multipart(fields={"target_dir": "sub"}, files=[("a.md", "text")])
    h = Handler()
    h.headers["Content-Type"] = ctype
    h._route_post_assets("/api/assets/s1/upload", body)
    assert (root / "sub" / "a.md").read_text(encoding="utf-8") == "text"


def test_upload_docx_converted_to_md(assets_api_env, monkeypatch):
    root, Handler = assets_api_env
    monkeypatch.setattr(api_assets.doc_to_md, "convert_docx_to_md", lambda p: "docx文本")
    body, ctype = _multipart(files=[("report.docx", b"fake")])
    h = Handler()
    h.headers["Content-Type"] = ctype
    h._route_post_assets("/api/assets/s1/upload", body)
    obj = h.responses[-1][0]
    assert "report.md" in obj["uploaded"]
    assert (root / "report.md").read_text(encoding="utf-8") == "docx文本"


def test_asset_upload_pdf(assets_api_env, make_pdf):
    """资产上传 .pdf：接受并按物理页轻量解析为同名 .md（不落盘图片、不调用模型）。"""
    root, Handler = assets_api_env
    pdf = make_pdf([{"texts": [(72, 700, 10, "First page body")]},
                    {"texts": [(72, 700, 10, "Second page body")]}])
    body, ctype = _multipart(files=[(pdf.name, pdf.read_bytes())])
    h = Handler()
    h.headers["Content-Type"] = ctype
    h._route_post_assets("/api/assets/s1/upload", body)
    obj = h.responses[-1][0]

    assert pdf.stem + ".md" in obj["uploaded"]
    text = (root / (pdf.stem + ".md")).read_text(encoding="utf-8")
    assert "First page body" in text and "Second page body" in text
    # 轻量档位：不在资产目录下产生图片文件
    assert list(root.rglob("*.png")) == []


def test_asset_upload_fake_pdf_skipped(assets_api_env):
    """伪装 .pdf（非 %PDF- 内容）：明确失败并告知原因，不产出空文档。"""
    _, Handler = assets_api_env
    body, ctype = _multipart(files=[("fake.pdf", b"not a pdf")])
    h = Handler()
    h.headers["Content-Type"] = ctype
    h._route_post_assets("/api/assets/s1/upload", body)
    obj = h.responses[-1][0]
    assert obj["uploaded"] == []
    assert any("%PDF-" in s["reason"] for s in obj["skipped"])


def test_upload_unsupported_type_skipped(assets_api_env):
    _, Handler = assets_api_env
    body, ctype = _multipart(files=[("a.png", b"data")])
    h = Handler()
    h.headers["Content-Type"] = ctype
    h._route_post_assets("/api/assets/s1/upload", body)
    obj = h.responses[-1][0]
    assert any("不支持" in s["reason"] for s in obj["skipped"])


def test_upload_zip_restores_structure(assets_api_env):
    root, Handler = assets_api_env
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("x.md", "zip内容")
        zf.writestr("sub/y.md", "nested")
    body, ctype = _multipart(files=[("pkg.zip", buf.getvalue())])
    h = Handler()
    h.headers["Content-Type"] = ctype
    h._route_post_assets("/api/assets/s1/upload", body)
    obj = h.responses[-1][0]
    assert any("pkg" in u for u in obj["uploaded"])
    assert (root / "pkg" / "x.md").read_text(encoding="utf-8") == "zip内容"
    assert (root / "pkg" / "sub" / "y.md").read_text(encoding="utf-8") == "nested"


def test_upload_requires_multipart(assets_api_env):
    _, Handler = assets_api_env
    h = Handler()
    h.headers["Content-Type"] = "application/json"
    h._route_post_assets("/api/assets/s1/upload", b"{}")
    assert h.responses[-1][1] == 400


# ---- download

def test_download_md_single_direct(assets_api_env):
    root, Handler = assets_api_env
    (root / "a.md").write_text("hello", encoding="utf-8")
    h = Handler()
    _post(h, "download", {"paths": ["a.md"], "format": "md"})
    payload, name, ctype = h.downloads[-1]
    assert name == "a.md"
    assert payload == b"hello"


def test_download_md_multi_zip(assets_api_env):
    root, Handler = assets_api_env
    (root / "a.md").write_text("x", encoding="utf-8")
    (root / "b.md").write_text("y", encoding="utf-8")
    h = Handler()
    _post(h, "download", {"paths": ["a.md", "b.md"], "format": "md"})
    payload, name, ctype = h.downloads[-1]
    assert name.endswith(".zip") and ctype == "application/zip"
    with zipfile.ZipFile(BytesIO(payload)) as zf:
        assert set(zf.namelist()) >= {"a.md", "b.md"}


def test_download_docx_md_texts_override(assets_api_env, monkeypatch):
    """md_texts 覆盖注入：下载 docx 时使用前端预渲染的 md 文本而非磁盘原文。"""
    root, Handler = assets_api_env
    (root / "a.md").write_text("disk", encoding="utf-8")
    received = {}

    def fake_convert(text, out_buf, source_dir):
        received["text"] = text
        out_buf.write(b"DOCX")

    monkeypatch.setattr(api_assets.md_to_word, "convert_md_text", fake_convert)
    h = Handler()
    _post(h, "download", {
        "paths": ["a.md"], "format": "docx", "md_texts": {"a.md": "override"}
    })
    assert received["text"] == "override"


def test_download_output_dir_traversal_rejected(assets_api_env):
    _, Handler = assets_api_env
    h = Handler()
    _post(h, "download", {"paths": ["a.md"], "format": "md", "output_dir": "../evil"})
    assert h.responses[-1][1] == 400

    h2 = Handler()
    _post(h2, "download", {"paths": ["a.md"], "format": "md", "output_dir": "a/b"})
    assert h2.responses[-1][1] == 400


# ---- HTTP 重命名/移动路由不迁移编辑态（当前实际行为，spec §1.10 已记录）

def test_rename_does_not_migrate_editor_dirty_state(assets_api_env, editor_state_module):
    """HTTP 重命名路由未调用 editor_state.rename：未保存内容仍留在旧路径键下。"""
    root, Handler = assets_api_env
    (root / "old.md").write_text("x", encoding="utf-8")
    es = editor_state_module.EditorState
    es.mark_dirty("s1", "old.md", "未保存", root / "old.md")
    h = Handler()
    _post(h, "rename", {"path": "old.md", "new_name": "new.md"})
    assert es.get_dirty("s1", "old.md") == "未保存"
    assert es.get_dirty("s1", "new.md") is None


def test_move_does_not_migrate_editor_dirty_state(assets_api_env, editor_state_module):
    """HTTP 移动路由未调用 editor_state.rename/rename_dir：未保存内容仍留在旧路径键下。"""
    root, Handler = assets_api_env
    (root / "A").mkdir()
    (root / "A" / "a.md").write_text("x", encoding="utf-8")
    (root / "B").mkdir()
    es = editor_state_module.EditorState
    es.mark_dirty("s1", "A/a.md", "未保存", root / "A" / "a.md")
    h = Handler()
    _post(h, "move", {"paths": ["A/a.md"], "target_dir": "B"})
    assert es.get_dirty("s1", "A/a.md") == "未保存"
    assert es.get_dirty("s1", "B/a.md") is None
