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
- docx 下载中 md_texts 覆盖注入（Mermaid 图以 PNG 嵌入的前置条件）；
- 「上传解析」开启时 md 的图片引用富解析（同批/资产已有/基名兜底/降级/关闭回归）；
- 「上传解析」开启时 zip 内 md 的递归富解析（图片复制/改写/描述，关闭时原样）。

HTTP 重命名/移动路由（用户右键菜单/拖拽）不迁移 editor_state：未保存内容仍留在
旧路径键下（spec §1.10 已如实记录该行为，疑似实现缺口）。相关用例断言当前实际
行为。
"""

import json
import sys
import threading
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
            self.wfile = BytesIO()     # 流式 NDJSON 响应体
            self.status = None
            self.headers_sent = {}

        def _send_json(self, obj, status=200):
            self.responses.append((obj, status))

        def _send_download(self, payload=None, name=None, ctype=None,
                           filepath=None, size=None,
                           filename=None, content_type=None):
            # 兼容两种签名：旧位置参数 (payload, name, ctype)，新关键字 filepath=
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


def test_checksum_ignores_part_residue(assets_api_env):
    """原子写残留的隐藏 .part 不影响指纹（spec《上传中断安全与残留清理》AC-10）。"""
    root, Handler = assets_api_env
    (root / "a.md").write_text("v1", encoding="utf-8")
    h1 = Handler("/api/assets/s1/checksum")
    h1._route_get_assets("/api/assets/s1/checksum")
    c0 = h1.responses[-1][0]["checksum"]

    (root / ".a.md.part").write_text("半成品", encoding="utf-8")
    h2 = Handler("/api/assets/s1/checksum")
    h2._route_get_assets("/api/assets/s1/checksum")
    assert h2.responses[-1][0]["checksum"] == c0

    (root / ".a.md.part").unlink()
    h3 = Handler("/api/assets/s1/checksum")
    h3._route_get_assets("/api/assets/s1/checksum")
    assert h3.responses[-1][0]["checksum"] == c0


def test_tree_ignores_part_residue(assets_api_env):
    """资产树不列出 .part 残留，只显示正常资产（AC-9）。"""
    root, Handler = assets_api_env
    (root / "note.md").write_text("正文", encoding="utf-8")
    (root / ".note.md.part").write_text("半成品", encoding="utf-8")
    h = Handler("/api/assets/s1/tree")
    h._route_get_assets("/api/assets/s1/tree")
    obj, status = h.responses[-1]
    assert status == 200
    assert [n["name"] for n in obj["tree"]] == ["note.md"]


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


def test_create_auto_suffix_file(assets_api_env):
    """界面新建：同名文件自动追加 (1)，保留扩展名。"""
    root, Handler = assets_api_env
    (root / "新文件.md").write_text("x", encoding="utf-8")
    h = Handler()
    _post(h, "create", {"path": "新文件.md", "auto_suffix": True})
    obj, status = h.responses[-1]
    assert status == 200 and obj["ok"] is True
    assert obj["path"] == "新文件(1).md" and obj["renamed"] is True
    assert (root / "新文件(1).md").is_file()
    assert (root / "新文件.md").read_text(encoding="utf-8") == "x"  # 原文件不动


def test_create_auto_suffix_dir(assets_api_env):
    """界面新建：同名目录自动追加 (1)，目录名整体追加。"""
    root, Handler = assets_api_env
    (root / "新目录").mkdir()
    h = Handler()
    _post(h, "create", {"path": "新目录", "is_dir": True, "auto_suffix": True})
    obj, status = h.responses[-1]
    assert status == 200 and obj["path"] == "新目录(1)" and obj["renamed"] is True
    assert (root / "新目录(1)").is_dir()


def test_create_auto_suffix_increments(assets_api_env):
    """连续新建同名：依次得到 (1)、(2)。"""
    root, Handler = assets_api_env
    h = Handler()
    _post(h, "create", {"path": "a.txt", "auto_suffix": True})
    _post(h, "create", {"path": "a.txt", "auto_suffix": True})
    _post(h, "create", {"path": "a.txt", "auto_suffix": True})
    names = sorted(p.name for p in root.iterdir())
    assert names == ["a(1).txt", "a(2).txt", "a.txt"]
    assert h.responses[-1][0]["path"] == "a(2).txt"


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


def test_save_accepts_txt_and_rejects_non_text(assets_api_env):
    root, Handler = assets_api_env
    (root / "a.txt").write_text("x", encoding="utf-8")
    h = Handler()
    _post(h, "save", {"path": "a.txt", "content": "y"})
    assert h.responses[-1][1] == 200
    assert (root / "a.txt").read_text(encoding="utf-8") == "y"
    (root / "b.pdf").write_bytes(b"%PDF-1.4")
    h2 = Handler()
    _post(h2, "save", {"path": "b.pdf", "content": "z"})
    assert h2.responses[-1][1] == 400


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
    body, ctype = _multipart(fields={"task_id": "t1"}, files=[("a.md", "new")])
    h = Handler()
    h.headers["Content-Type"] = ctype
    h._route_post_assets("/api/assets/s1/upload", body)
    obj = h.result
    assert obj["ok"] is True
    assert "a (1).md" in obj["uploaded"]
    assert (root / "a (1).md").read_text(encoding="utf-8") == "new"


def test_upload_target_dir_subdir(assets_api_env):
    root, Handler = assets_api_env
    (root / "sub").mkdir()
    body, ctype = _multipart(fields={"task_id": "t2", "target_dir": "sub"}, files=[("a.md", "text")])
    h = Handler()
    h.headers["Content-Type"] = ctype
    h._route_post_assets("/api/assets/s1/upload", body)
    assert (root / "sub" / "a.md").read_text(encoding="utf-8") == "text"
    # 原子写落盘：成功后不残留隐藏 .part（spec《上传中断安全与残留清理》AC-4）
    assert not list(root.rglob("*.part"))


def test_upload_docx_converted_to_md(assets_api_env, monkeypatch):
    """docx 走统一的 _extract_context_file_text（word_to_md 链路），转换产物落为同名 .md。"""
    root, Handler = assets_api_env
    import sources.docproc.word_to_md as w2m

    def fake_convert(src, out_dir=None, images_root=None, convert_dir=None,
                     save_images=False, translate=False, progress=None):
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "page_1.md").write_text("docx文本", encoding="utf-8")
        return [out_dir / "page_1.md"]

    monkeypatch.setattr(w2m, "convert_word_to_md", fake_convert)
    body, ctype = _multipart(fields={"task_id": "t3"}, files=[("report.docx", b"fake")])
    h = Handler()
    h.headers["Content-Type"] = ctype
    h._route_post_assets("/api/assets/s1/upload", body)
    obj = h.result
    assert obj["ok"] is True, obj["skipped"]
    assert "report.md" in obj["uploaded"]
    assert (root / "report.md").read_text(encoding="utf-8") == "docx文本"


def test_upload_txt_kept_as_txt(assets_api_env):
    """资产上传 .txt：保留 .txt 原扩展名，换行归一化；不翻译。"""
    root, Handler = assets_api_env
    body, ctype = _multipart(fields={"task_id": "t4"},
                            files=[("notes.txt", "Hello\r\n第二行\r\n")])
    h = Handler()
    h.headers["Content-Type"] = ctype
    h._route_post_assets("/api/assets/s1/upload", body)
    obj = h.result
    assert obj["ok"] is True, obj["skipped"]
    assert "notes.txt" in obj["uploaded"]
    assert (root / "notes.txt").read_text(encoding="utf-8") == "Hello\n第二行\n"
    assert not (root / "notes.md").exists()


def test_upload_txt_enhance_translates(assets_api_env, monkeypatch):
    """enhance=true 时 .txt 保留扩展名的同时做非中文附译。"""
    root, Handler = assets_api_env
    import sources.docproc.word_to_md as w2m

    class FakeTranslator:
        def translate_all(self, texts):
            return {t: t.replace("Hello", "Hello（你好）") for t in texts}

    monkeypatch.setattr(w2m, "get_translator", lambda: FakeTranslator())
    obj = _upload(Handler(), root, {"task_id": "t5", "enhance": "true"},
                  [("notes.txt", "Hello\r\n")])
    assert "notes.txt" in obj["uploaded"]
    assert (root / "notes.txt").read_text(encoding="utf-8") == "Hello（你好）\n"


def test_asset_upload_pdf(assets_api_env, make_pdf):
    """资产上传 .pdf：接受并按物理页轻量解析为同名 .md（不落盘图片、不调用模型）。"""
    root, Handler = assets_api_env
    pdf = make_pdf([{"texts": [(72, 700, 10, "First page body")]},
                    {"texts": [(72, 700, 10, "Second page body")]}])
    body, ctype = _multipart(fields={"task_id": "t4"}, files=[(pdf.name, pdf.read_bytes())])
    h = Handler()
    h.headers["Content-Type"] = ctype
    h._route_post_assets("/api/assets/s1/upload", body)
    obj = h.result

    assert pdf.stem + ".md" in obj["uploaded"]
    text = (root / (pdf.stem + ".md")).read_text(encoding="utf-8")
    assert "First page body" in text and "Second page body" in text
    # 轻量档位：不在资产目录下产生图片文件
    assert list(root.rglob("*.png")) == []


def test_asset_upload_fake_pdf_skipped(assets_api_env):
    """伪装 .pdf（非 %PDF- 内容）：明确失败并告知原因，不产出空文档。"""
    _, Handler = assets_api_env
    body, ctype = _multipart(fields={"task_id": "t5"}, files=[("fake.pdf", b"not a pdf")])
    h = Handler()
    h.headers["Content-Type"] = ctype
    h._route_post_assets("/api/assets/s1/upload", body)
    obj = h.result
    assert obj["uploaded"] == []
    assert any("%PDF-" in s["reason"] for s in obj["skipped"])


def test_asset_upload_json_kept_as_json(assets_api_env):
    """资产上传 .json：校验通过后按原文保存，不转 .md，内容字节一致。"""
    root, Handler = assets_api_env
    payload = '{"segments": [{"id": 1, "text": "你好"}]}'
    body, ctype = _multipart(fields={"task_id": "t5j"},
                             files=[("分段清单/segments.json", payload)])
    h = Handler()
    h.headers["Content-Type"] = ctype
    h._route_post_assets("/api/assets/s1/upload", body)
    obj = h.result

    assert "分段清单/segments.json" in obj["uploaded"]
    target = root / "分段清单" / "segments.json"
    assert target.read_text(encoding="utf-8") == payload
    assert not (root / "分段清单" / "segments.md").exists()


def test_asset_upload_invalid_json_skipped(assets_api_env):
    """非法 JSON：明确失败并给出原因，不落盘半成品。"""
    root, Handler = assets_api_env
    body, ctype = _multipart(fields={"task_id": "t5k"},
                             files=[("bad.json", '{"a": ')])
    h = Handler()
    h.headers["Content-Type"] = ctype
    h._route_post_assets("/api/assets/s1/upload", body)
    obj = h.result

    assert obj["uploaded"] == []
    assert any("JSON" in s["reason"] for s in obj["skipped"])
    assert not (root / "bad.json").exists()


def test_asset_upload_lrc_kept_raw(assets_api_env):
    """资产上传 .lrc：校验为 UTF-8 文本后按原文保存，不转 .md、不解析。"""
    root, Handler = assets_api_env
    payload = "[00:01.00]第一句\r\n[00:05.50]第二句\r\n"
    body, ctype = _multipart(fields={"task_id": "t5l"},
                             files=[("歌词/theme.lrc", payload)])
    h = Handler()
    h.headers["Content-Type"] = ctype
    h._route_post_assets("/api/assets/s1/upload", body)
    obj = h.result

    assert "歌词/theme.lrc" in obj["uploaded"]
    target = root / "歌词" / "theme.lrc"
    assert target.read_bytes() == payload.encode("utf-8")
    assert not (root / "歌词" / "theme.md").exists()


def test_asset_upload_invalid_utf8_lrc_skipped(assets_api_env):
    """非 UTF-8 的 .lrc：明确失败并给出原因，不落盘半成品。"""
    root, Handler = assets_api_env
    body, ctype = _multipart(fields={"task_id": "t5lb"},
                             files=[("bad.lrc", b"\xff\xfe\xff")])
    h = Handler()
    h.headers["Content-Type"] = ctype
    h._route_post_assets("/api/assets/s1/upload", body)
    obj = h.result

    assert obj["uploaded"] == []
    assert any("LRC" in s["reason"] for s in obj["skipped"])
    assert not (root / "bad.lrc").exists()


def test_upload_empty_dirs_created(assets_api_env):
    """目录上传即使没有任何文件，也按 dirs 清单创建根目录与空子目录。"""
    root, Handler = assets_api_env
    body, ctype = _multipart(
        fields={"task_id": "t0d",
                "dirs": json.dumps(["空目录", "空目录/子目录"], ensure_ascii=False)},
        files=[])
    h = Handler()
    h.headers["Content-Type"] = ctype
    h._route_post_assets("/api/assets/s1/upload", body)
    obj = h.result

    assert obj["ok"] is True
    assert obj["dirs_created"] == 2
    assert (root / "空目录" / "子目录").is_dir()


def test_upload_empty_dirs_under_target(assets_api_env):
    """目标目录下的空目录按 target_dir 相对路径创建。"""
    root, Handler = assets_api_env
    (root / "已有").mkdir()
    body, ctype = _multipart(
        fields={"task_id": "t0e", "target_dir": "已有",
                "dirs": json.dumps(["空A"], ensure_ascii=False)},
        files=[])
    h = Handler()
    h.headers["Content-Type"] = ctype
    h._route_post_assets("/api/assets/s1/upload", body)
    obj = h.result

    assert obj["ok"] is True
    assert obj["dirs_created"] == 1
    assert (root / "已有" / "空A").is_dir()


def test_upload_dirs_field_rejects_escape(assets_api_env):
    """dirs 清单同样做目录穿越校验，越界项被忽略。"""
    root, Handler = assets_api_env
    body, ctype = _multipart(
        fields={"task_id": "t0f", "dirs": json.dumps(["../逃逸"], ensure_ascii=False)},
        files=[])
    h = Handler()
    h.headers["Content-Type"] = ctype
    h._route_post_assets("/api/assets/s1/upload", body)
    obj = h.result

    assert obj["dirs_created"] == 0
    assert not (root.parent / "逃逸").exists()


def test_upload_unsupported_type_skipped(assets_api_env):
    _, Handler = assets_api_env
    body, ctype = _multipart(fields={"task_id": "t6"}, files=[("a.rtf", b"data")])
    h = Handler()
    h.headers["Content-Type"] = ctype
    h._route_post_assets("/api/assets/s1/upload", body)
    obj = h.result
    assert any("不支持" in s["reason"] for s in obj["skipped"])


def test_upload_zip_restores_structure(assets_api_env):
    root, Handler = assets_api_env
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("x.md", "zip内容")
        zf.writestr("sub/y.md", "nested")
    body, ctype = _multipart(fields={"task_id": "t7"}, files=[("pkg.zip", buf.getvalue())])
    h = Handler()
    h.headers["Content-Type"] = ctype
    h._route_post_assets("/api/assets/s1/upload", body)
    obj = h.result
    assert any("pkg" in u for u in obj["uploaded"])
    assert (root / "pkg" / "x.md").read_text(encoding="utf-8") == "zip内容"
    assert (root / "pkg" / "sub" / "y.md").read_text(encoding="utf-8") == "nested"


def test_zip_upload_json_kept_as_json(assets_api_env):
    """zip 内 .json 成员按原文保存（保留子目录结构），不转 .md。"""
    root, Handler = assets_api_env
    zdata = _zip_bytes({"cfg/segments.json": '{"a": 1}'})
    body, ctype = _multipart(fields={"task_id": "t8j"},
                             files=[("pkg.zip", zdata)])
    h = Handler()
    h.headers["Content-Type"] = ctype
    h._route_post_assets("/api/assets/s1/upload", body)
    obj = h.result
    assert obj["ok"] is True, obj["skipped"]
    assert (root / "pkg" / "cfg" / "segments.json").read_text(encoding="utf-8") == '{"a": 1}'
    assert not (root / "pkg" / "cfg" / "segments.md").exists()


def test_zip_upload_lrc_kept_raw(assets_api_env):
    """zip 内 .lrc 成员按原文保存（保留子目录结构），不转 .md。"""
    root, Handler = assets_api_env
    raw = "[00:01.00]歌词\r\n"
    zdata = _zip_bytes({"cfg/theme.lrc": raw})
    body, ctype = _multipart(fields={"task_id": "t8l"},
                             files=[("pkg.zip", zdata)])
    h = Handler()
    h.headers["Content-Type"] = ctype
    h._route_post_assets("/api/assets/s1/upload", body)
    obj = h.result
    assert obj["ok"] is True, obj["skipped"]
    assert (root / "pkg" / "cfg" / "theme.lrc").read_bytes() == raw.encode("utf-8")
    assert not (root / "pkg" / "cfg" / "theme.md").exists()


def test_zip_upload_txt_kept_as_txt(assets_api_env):
    """zip 内 .txt 成员保留 .txt（保留子目录结构）。"""
    root, Handler = assets_api_env
    zdata = _zip_bytes({"a.txt": "Hello\r\n", "sub/b.txt": "第二行"})
    body, ctype = _multipart(fields={"task_id": "t8"},
                            files=[("pkg.zip", zdata)])
    h = Handler()
    h.headers["Content-Type"] = ctype
    h._route_post_assets("/api/assets/s1/upload", body)
    obj = h.result
    assert obj["ok"] is True, obj["skipped"]
    assert (root / "pkg" / "a.txt").read_text(encoding="utf-8") == "Hello\n"
    assert (root / "pkg" / "sub" / "b.txt").read_text(encoding="utf-8") == "第二行"
    assert not (root / "pkg" / "a.md").exists()


def test_upload_requires_multipart(assets_api_env):
    _, Handler = assets_api_env
    h = Handler()
    h.headers["Content-Type"] = "application/json"
    h._route_post_assets("/api/assets/s1/upload", b"{}")
    assert h.responses[-1][1] == 400


# ---- 「上传解析」对 md 生效（spec《上传解析开关与富解析链路》AC-26）

class _FakeDescriber:
    """视觉模型替身：记录调用并返回固定描述。"""

    def __init__(self, result="一只猫坐在窗台上", error=None):
        self.calls = []
        self.result = result
        self.error = error

    def describe(self, path, blob):
        self.calls.append(str(path))
        if self.error:
            raise self.error
        return self.result


def _patch_describer(monkeypatch, fake):
    from sources.docproc import image_describer
    monkeypatch.setattr(image_describer, "get_image_describer", lambda: fake)


def _upload(h, root, fields, files):
    body, ctype = _multipart(fields=fields, files=files)
    h.headers["Content-Type"] = ctype
    h._route_post_assets("/api/assets/s1/upload", body)
    return h.result


def test_upload_md_enhance_same_batch_image(assets_api_env, png_bytes, monkeypatch):
    """enhance=true：同批拖入的图片被复制到 images/<md stem>/，引用改写并追加描述。"""
    root, Handler = assets_api_env
    fake = _FakeDescriber()
    _patch_describer(monkeypatch, fake)
    md = "正文\n\n![图](pic.png)"
    obj = _upload(Handler(), root, {"task_id": "m1", "enhance": "true"},
                  [("md/笔记.md", md), ("md/pic.png", png_bytes)])

    assert obj["ok"] is True
    assert "md/笔记.md" in obj["uploaded"]
    text = (root / "md" / "笔记.md").read_text(encoding="utf-8")
    assert "![图](images/笔记/pic.png)" in text
    assert "> **图片描述**（图）：一只猫坐在窗台上" in text
    assert (root / "md" / "images" / "笔记" / "pic.png").read_bytes() == png_bytes
    assert len(fake.calls) == 1


def test_upload_md_enhance_existing_asset_image(assets_api_env, png_bytes, monkeypatch):
    """enhance=true：引用资产目录中已存在的图片同样解析，无需再随 md 上传。"""
    root, Handler = assets_api_env
    _patch_describer(monkeypatch, _FakeDescriber("已有图片"))
    (root / "pic.png").write_bytes(png_bytes)

    obj = _upload(Handler(), root, {"task_id": "m2", "enhance": "true"},
                  [("笔记.md", "![a](pic.png)")])

    assert "笔记.md" in obj["uploaded"]
    text = (root / "笔记.md").read_text(encoding="utf-8")
    assert "![a](images/笔记/pic.png)" in text
    assert "已有图片" in text
    assert (root / "images" / "笔记" / "pic.png").exists()


def test_upload_md_enhance_basename_fallback(assets_api_env, png_bytes, monkeypatch):
    """enhance=true：目录对不上时按同批图片基名兜底匹配。"""
    root, Handler = assets_api_env
    _patch_describer(monkeypatch, _FakeDescriber("兜底命中"))
    obj = _upload(Handler(), root, {"task_id": "m3", "enhance": "true"},
                  [("docs/a.md", "![x](pics/cat.png)"), ("other/cat.png", png_bytes)])

    assert "docs/a.md" in obj["uploaded"]
    text = (root / "docs" / "a.md").read_text(encoding="utf-8")
    assert "![x](images/a/cat.png)" in text
    assert (root / "docs" / "images" / "a" / "cat.png").exists()


def test_upload_md_without_enhance_keeps_raw(assets_api_env, png_bytes, monkeypatch):
    """enhance 关闭：md 仍原样直存，不落 images 目录、不调用视觉模型。"""
    root, Handler = assets_api_env
    fake = _FakeDescriber()
    _patch_describer(monkeypatch, fake)
    md = "正文\n\n![图](pic.png)"
    obj = _upload(Handler(), root, {"task_id": "m4"},
                  [("md/笔记.md", md), ("md/pic.png", png_bytes)])

    assert "md/笔记.md" in obj["uploaded"]
    assert (root / "md" / "笔记.md").read_text(encoding="utf-8") == md
    assert not (root / "md" / "images").exists()
    assert fake.calls == []


def test_upload_md_enhance_degrades_on_error(assets_api_env, png_bytes, monkeypatch):
    """视觉模型异常：降级保留原样 md，文件仍算上传成功，不阻塞整批。"""
    root, Handler = assets_api_env
    _patch_describer(monkeypatch, _FakeDescriber(error=RuntimeError("boom")))
    md = "![图](pic.png)"
    obj = _upload(Handler(), root, {"task_id": "m5", "enhance": "true"},
                  [("笔记.md", md), ("pic.png", png_bytes)])

    assert obj["ok"] is True
    assert "笔记.md" in obj["uploaded"]
    assert obj["skipped"] == []
    assert (root / "笔记.md").read_text(encoding="utf-8") == md


# ---- zip 内 md 的递归富解析（spec《上传解析开关与富解析链路》4.3）

def _zip_bytes(members):
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in members.items():
            zf.writestr(name, data)
    return buf.getvalue()


def test_zip_upload_md_enhance_parses_images(assets_api_env, png_bytes, monkeypatch):
    """enhance=true：zip 内 md 的图片引用同样被复制、改写并生成描述。"""
    root, Handler = assets_api_env
    fake = _FakeDescriber("zip 内图片")
    _patch_describer(monkeypatch, fake)
    zdata = _zip_bytes({
        "images/图.png": png_bytes,
        "说明.md": "正文\n\n![图](images/图.png)",
    })

    obj = _upload(Handler(), root, {"task_id": "z1", "enhance": "true"},
                  [("资料.zip", zdata)])

    assert obj["ok"] is True
    text = (root / "资料" / "说明.md").read_text(encoding="utf-8")
    assert "![图](images/说明/图.png)" in text
    assert "> **图片描述**（图）：zip 内图片" in text
    assert (root / "资料" / "images" / "说明" / "图.png").read_bytes() == png_bytes
    assert len(fake.calls) == 1


def test_zip_upload_nested_md_enhance(assets_api_env, png_bytes, monkeypatch):
    """enhance=true：嵌套 zip 内的 md 同样参与整包富解析。"""
    root, Handler = assets_api_env
    fake = _FakeDescriber("嵌套命中")
    _patch_describer(monkeypatch, fake)
    inner = _zip_bytes({"图片/a.png": png_bytes, "笔记.md": "![图](图片/a.png)"})
    outer = _zip_bytes({"包/内层.zip": inner})

    obj = _upload(Handler(), root, {"task_id": "z3", "enhance": "true"},
                  [("资料.zip", outer)])

    assert obj["ok"] is True
    md = root / "资料" / "包" / "内层" / "笔记.md"
    assert "![图](images/笔记/a.png)" in md.read_text(encoding="utf-8")
    assert (md.parent / "images" / "笔记" / "a.png").read_bytes() == png_bytes
    assert len(fake.calls) == 1


def test_zip_upload_md_without_enhance_keeps_raw(assets_api_env, png_bytes, monkeypatch):
    """enhance 关闭：zip 内 md 原样解压，不改写引用、不生成 images 子目录。"""
    root, Handler = assets_api_env
    fake = _FakeDescriber()
    _patch_describer(monkeypatch, fake)
    md = "正文\n\n![图](images/图.png)"
    zdata = _zip_bytes({"images/图.png": png_bytes, "说明.md": md})

    obj = _upload(Handler(), root, {"task_id": "z2"},
                  [("资料.zip", zdata)])

    assert obj["ok"] is True
    assert (root / "资料" / "说明.md").read_text(encoding="utf-8") == md
    assert not (root / "资料" / "images" / "说明").exists()
    assert fake.calls == []


# ---- 上传中按文件取消（删除上传占位行）

def test_cancel_upload_route_preregisters_and_skips_file(assets_api_env):
    """取消请求早于上传 handler 注册（读 body 期间）也能生效：只跳过指定文件。"""
    root, Handler = assets_api_env
    h = Handler()
    _post(h, "cancel_upload", {"task_id": "c1", "files": ["a.md"]})
    assert h.responses[-1][0]["ok"] is True

    obj = _upload(Handler(), root, {"task_id": "c1"},
                  [("a.md", "被取消"), ("b.md", "保留")])

    assert obj["ok"] is True
    assert not (root / "a.md").exists()
    assert (root / "b.md").read_text(encoding="utf-8") == "保留"
    assert obj["uploaded"] == ["b.md"]
    assert obj["skipped"] == [{"name": "a.md", "reason": "已取消"}]
    assert "c1" not in api_assets._UPLOAD_CANCELS


def test_cancel_upload_route_sets_running_task(assets_api_env):
    """上传 handler 已注册任务时，取消请求直接写入其 cancel 集合。"""
    _, Handler = assets_api_env
    task_id = "c2"
    task = {"stop": threading.Event(), "sid": "s1", "cancel": set()}
    with api_assets._parse_tasks_lock:
        api_assets._PARSE_TASKS[task_id] = task
    try:
        h = Handler()
        _post(h, "cancel_upload", {"task_id": task_id, "files": ["x.pdf"]})
        assert h.responses[-1][0]["ok"] is True
        assert "x.pdf" in task["cancel"]
    finally:
        with api_assets._parse_tasks_lock:
            api_assets._PARSE_TASKS.pop(task_id, None)


def test_cancel_upload_route_rejects_bad_request(assets_api_env):
    """缺少 task_id 或 files 时返回 400。"""
    _, Handler = assets_api_env
    h = Handler()
    _post(h, "cancel_upload", {"task_id": "", "files": ["a.md"]})
    assert h.responses[-1][1] == 400
    h2 = Handler()
    _post(h2, "cancel_upload", {"task_id": "c4", "files": []})
    assert h2.responses[-1][1] == 400


def test_upload_cancel_enhanced_md_skips_parse(
        assets_api_env, png_bytes, monkeypatch):
    """开启上传解析时取消 md：延迟落盘阶段直接跳过，不复制图片、不调视觉模型。"""
    root, Handler = assets_api_env
    fake = _FakeDescriber()
    _patch_describer(monkeypatch, fake)
    h = Handler()
    _post(h, "cancel_upload", {"task_id": "c3", "files": ["a.md"]})

    obj = _upload(Handler(), root, {"task_id": "c3", "enhance": "true"},
                  [("a.md", "![x](pic.png)"), ("pic.png", png_bytes)])

    assert not (root / "a.md").exists()
    assert not (root / "images" / "a").exists()
    assert fake.calls == []
    assert obj["uploaded"] == ["pic.png"]


def test_upload_cancel_during_md_enhance_is_honored(assets_api_env, monkeypatch):
    """md 富解析进行中取消：解析返回后不再落盘（延迟落盘的取消检查）。"""
    root, Handler = assets_api_env

    def fake_enhance(*args, **kwargs):
        # 模拟用户在 md 富解析期间删除占位行
        with api_assets._parse_tasks_lock:
            for t in api_assets._PARSE_TASKS.values():
                t.setdefault("cancel", set()).add("a.md")
        return args[0], 0

    monkeypatch.setattr(api_assets, "enhance_asset_md_images", fake_enhance)
    obj = _upload(Handler(), root, {"task_id": "c5", "enhance": "true"},
                  [("a.md", "![x](p.png)")])

    assert not (root / "a.md").exists()
    assert obj["skipped"] == [{"name": "a.md", "reason": "已取消"}]


def test_upload_requires_task_id(assets_api_env):
    """task_id 必填：缺失时返回 400，不走流式。"""
    _, Handler = assets_api_env
    body, ctype = _multipart(files=[("a.md", "text")])
    h = Handler()
    h.headers["Content-Type"] = ctype
    h._route_post_assets("/api/assets/s1/upload", body)
    obj, status = h.responses[-1]
    assert status == 400 and obj["ok"] is False
    assert "task_id" in obj["error"]
    assert h.events == []


def test_upload_multiple_files_progress(assets_api_env):
    """多文件上传：progress 事件按文件份额折算为 30-100% 的合并进度。"""
    _, Handler = assets_api_env
    body, ctype = _multipart(
        fields={"task_id": "t-multi"},
        files=[("a.md", "hello"), ("b.md", "world")],
    )
    h = Handler()
    h.headers["Content-Type"] = ctype
    h._route_post_assets("/api/assets/s1/upload", body)
    pcts = [e["pct"] for e in h.events if e["type"] == "progress"]
    # 每个 md 直存跳过解析份额，但起点都是 30%（预留上传阶段），
    # 第一个文件完成后跳到 base+share（约 30+35=65），第二个完成跳到 100
    assert len(pcts) >= 1
    assert 30 <= pcts[0] <= 70
    assert pcts[-1] == 100
    assert h.result["ok"] is True
    assert len(h.result["uploaded"]) == 2


# ---- upload 失败场景

def test_upload_empty_file_skipped(assets_api_env):
    """空文件 → skipped 列表，不写盘。"""
    root, Handler = assets_api_env
    body, ctype = _multipart(fields={"task_id": "te1"}, files=[("empty.md", b"")])
    h = Handler()
    h.headers["Content-Type"] = ctype
    h._route_post_assets("/api/assets/s1/upload", body)
    assert h.result["ok"] is True          # 整体成功（只是部分文件被跳过）
    assert h.result["uploaded"] == []
    assert len(h.result["skipped"]) == 1
    assert h.result["skipped"][0]["reason"] == "空文件"
    assert not list(root.rglob("*"))


def test_upload_oversize_file_skipped(assets_api_env, monkeypatch):
    """超过单文件上限 → skipped。monkeypatch 模块常量到 10 字节，避免构造真实大文件。"""
    _, Handler = assets_api_env
    from sources.webui import api_assets
    monkeypatch.setattr(api_assets, "ASSET_MAX_UPLOAD_BYTES", 10)
    body, ctype = _multipart(
        fields={"task_id": "te2"},
        files=[("big.md", b"0123456789A")],  # 11 字节 > 10
    )
    h = Handler()
    h.headers["Content-Type"] = ctype
    h._route_post_assets("/api/assets/s1/upload", body)
    assert h.result["uploaded"] == []
    assert any("超过" in s["reason"] for s in h.result["skipped"])


def test_upload_no_file_count_limit(assets_api_env):
    """文件数量不设应用上限：一次 7 个文件全部处理，不再按 10000 截断。"""
    _, Handler = assets_api_env

    files = [(f"f{i}.md", f"内容{i}".encode("utf-8")) for i in range(7)]
    body, ctype = _multipart(fields={"task_id": "te3"}, files=files)
    h = Handler()
    h.headers["Content-Type"] = ctype
    h._route_post_assets("/api/assets/s1/upload", body)
    res = h.result
    assert len(res["uploaded"]) == 7
    assert res["skipped"] == []
    assert not any("最多" in s["reason"] for s in res["skipped"])


def test_upload_path_traversal_filename_rejected(assets_api_env):
    """文件名含 `../` 穿越段 → skipped（不会写到资产目录外）。"""
    root, Handler = assets_api_env
    body, ctype = _multipart(
        fields={"task_id": "te4"},
        files=[("../../escape.md", "坏文件".encode("utf-8"))],
    )
    h = Handler()
    h.headers["Content-Type"] = ctype
    h._route_post_assets("/api/assets/s1/upload", body)
    assert h.result["uploaded"] == []
    assert any("路径不合法" in s["reason"] for s in h.result["skipped"])
    # 资产根目录下不应出现任何文件
    assert not list(root.rglob("escape*"))


def test_upload_invalid_target_dir_rejected(assets_api_env):
    """非法 target_dir（包含 `..`）→ 400 JSON，不走流式。"""
    _, Handler = assets_api_env
    body, ctype = _multipart(
        fields={"task_id": "te5", "target_dir": "../outside"},
        files=[("a.md", b"hi")],
    )
    h = Handler()
    h.headers["Content-Type"] = ctype
    h._route_post_assets("/api/assets/s1/upload", body)
    obj, status = h.responses[-1]
    assert status == 400 and obj["ok"] is False
    assert "路径" in obj["error"]
    assert h.events == []


def test_upload_target_dir_not_directory(assets_api_env):
    """target_dir 指向一个已存在的文件而非目录 → 400。"""
    root, Handler = assets_api_env
    (root / "a.md").write_text("already", encoding="utf-8")
    body, ctype = _multipart(
        fields={"task_id": "te6", "target_dir": "a.md"},
        files=[("b.md", b"hi")],
    )
    h = Handler()
    h.headers["Content-Type"] = ctype
    h._route_post_assets("/api/assets/s1/upload", body)
    obj, status = h.responses[-1]
    assert status == 400 and obj["ok"] is False
    assert "不是目录" in obj["error"]


def test_upload_cancel_aborts_ndjson(assets_api_env):
    """cancel 接口共享 _PARSE_TASKS 注册表：预先注册已 stop 的 task，资产上传循环一开始就 abort。"""
    import threading
    from sources.webui.api_ask import _PARSE_TASKS, _parse_tasks_lock

    _, Handler = assets_api_env
    task_id = "te-cancel-1"

    # cancel 模拟：先在共享注册表里注册 task 并 set stop（对应 /api/context/parse/cancel
    # 已经被前端调用的竞态场景）
    stop_ev = threading.Event()
    stop_ev.set()
    with _parse_tasks_lock:
        _PARSE_TASKS[task_id] = {"stop": stop_ev, "sid": "s1"}

    # 发起资产上传：它会注册同一个 task_id，但会检测到已有 stop 已被 set → 保留 stop 状态
    body, ctype = _multipart(
        fields={"task_id": task_id},
        files=[("a.md", b"hello")],
    )
    h = Handler()
    h.headers["Content-Type"] = ctype
    h._route_post_assets("/api/assets/s1/upload", body)

    ev_types = [e["type"] for e in h.events]
    assert "aborted" in ev_types
    # aborted 事件不应伴随 result
    assert "result" not in ev_types


def test_upload_docx_conversion_exception_skipped(assets_api_env, monkeypatch):
    """DOCX 解析链路抛异常 → skipped 列表带原因，不崩溃。"""
    _, Handler = assets_api_env
    import sources.docproc.word_to_md as w2m

    def fake_crash(*args, **kwargs):
        raise RuntimeError("docx 文件损坏")

    monkeypatch.setattr(w2m, "convert_word_to_md", fake_crash)
    body, ctype = _multipart(fields={"task_id": "te8"}, files=[("broken.docx", b"fake")])
    h = Handler()
    h.headers["Content-Type"] = ctype
    h._route_post_assets("/api/assets/s1/upload", body)
    assert h.result["uploaded"] == []
    assert any("转换失败" in s["reason"] and "RuntimeError" in s["reason"]
               for s in h.result["skipped"])


def test_upload_corrupt_zip_skipped(assets_api_env):
    """损坏的 zip → skipped 带明确原因。"""
    _, Handler = assets_api_env
    body, ctype = _multipart(fields={"task_id": "te9"}, files=[("bad.zip", b"not a zip")])
    h = Handler()
    h.headers["Content-Type"] = ctype
    h._route_post_assets("/api/assets/s1/upload", body)
    assert h.result["uploaded"] == []
    assert any("ZIP" in s["reason"] or "zip" in s["reason"]
               for s in h.result["skipped"])


def test_upload_mixed_success_and_failure(assets_api_env):
    """多文件：a.md 成功 + logo.rtf 不支持 → result 同时有 uploaded 和 skipped。"""
    root, Handler = assets_api_env
    body, ctype = _multipart(
        fields={"task_id": "te10"},
        files=[("note.md", "笔记正文".encode("utf-8")),
               ("logo.rtf", b"data")],
    )
    h = Handler()
    h.headers["Content-Type"] = ctype
    h._route_post_assets("/api/assets/s1/upload", body)
    res = h.result
    assert res["ok"] is True
    assert res["uploaded"] == ["note.md"]
    assert len(res["skipped"]) == 1
    assert "logo.rtf" in res["skipped"][0]["name"]
    assert "不支持" in res["skipped"][0]["reason"]
    assert (root / "note.md").read_text(encoding="utf-8") == "笔记正文"


def test_upload_empty_files_list(assets_api_env):
    """files=[] → 直接返回 ok=True + 空列表 + 当前资产树。"""
    root, Handler = assets_api_env
    (root / "existing.md").write_text("已存在", encoding="utf-8")
    body, ctype = _multipart(fields={"task_id": "te11"}, files=[])
    h = Handler()
    h.headers["Content-Type"] = ctype
    h._route_post_assets("/api/assets/s1/upload", body)
    res = h.result
    assert res["ok"] is True
    assert res["uploaded"] == []
    assert res["skipped"] == []
    names = {n["name"] for n in res["tree"]}
    assert names == {"existing.md"}


def test_upload_writes_progress_events_before_each_file_result(assets_api_env):
    """每个文件处理完都会先 emit progress（该文件的 base+share），再 emit file_result。"""
    _, Handler = assets_api_env
    body, ctype = _multipart(
        fields={"task_id": "te12"},
        files=[("a.md", b"hello"), ("b.md", b"world")],
    )
    h = Handler()
    h.headers["Content-Type"] = ctype
    h._route_post_assets("/api/assets/s1/upload", body)
    # 事件顺序：progress(base+share for f0) → file_result(ok) → progress(base+share for f1) →
    # progress(100) → result
    events = [(e["type"], e.get("pct")) for e in h.events]
    file_result_indices = [i for i, (t, _) in enumerate(events) if t == "file_result"]
    progress_before = []
    for fi in file_result_indices:
        # 每个 file_result 前应有至少一个 progress 事件（对应文件的 base+share 阶段）
        prev_progress = any(t == "progress" for t, _ in events[:fi])
        progress_before.append(prev_progress)
    assert all(progress_before)
    # 最后有 100% progress
    assert any(t == "progress" and p == 100 for t, p in events)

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


def test_download_json_single_preserves_original_bytes(assets_api_env):
    """单个 JSON 直接下载：文件名、扩展名与原始字节均不变。"""
    root, Handler = assets_api_env
    raw = b'{\r\n  "text": "\\u4f60\\u597d",\r\n  "items": [1, 2]\r\n}\r\n'
    (root / "segments.json").write_bytes(raw)
    h = Handler()
    _post(h, "download", {"paths": ["segments.json"], "format": "md"})
    payload, name, ctype = h.downloads[-1]
    assert name == "segments.json"
    assert ctype == "application/json"
    assert payload == raw


def test_download_lrc_single_preserves_original_bytes(assets_api_env):
    """单个 LRC 直接下载：文件名、扩展名与原始字节均不变。"""
    root, Handler = assets_api_env
    raw = "[00:01.00]第一句\r\n[00:05.50]第二句\r\n".encode("utf-8")
    (root / "theme.lrc").write_bytes(raw)
    h = Handler()
    _post(h, "download", {"paths": ["theme.lrc"], "format": "md"})
    payload, name, _ctype = h.downloads[-1]
    assert name == "theme.lrc"
    assert payload == raw


def test_download_json_lrc_multi_zip_preserves_original_bytes(assets_api_env):
    """JSON 与 LRC 混合多选同样原样打入 ZIP，不转 Markdown。"""
    root, Handler = assets_api_env
    raws = {"a.json": b'{"a":1}', "sub/theme.LRC": b"[00:01.00]hi\r\n"}
    for rel, raw in raws.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(raw)
    h = Handler()
    _post(h, "download", {"paths": list(raws), "format": "md"})
    payload, name, ctype = h.downloads[-1]
    assert name.endswith(".zip") and ctype == "application/zip"
    with zipfile.ZipFile(BytesIO(payload)) as zf:
        for rel, raw in raws.items():
            assert zf.read(rel) == raw


def test_download_json_multi_zip_preserves_original_bytes(assets_api_env):
    """多个 JSON 原样打入 ZIP，不转 Markdown，也不格式化 JSON。"""
    root, Handler = assets_api_env
    raws = {"a.json": b'{"a":1}', "sub/b.JSON": b'{\r\n  "b": 2\r\n}'}
    for rel, raw in raws.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(raw)
    h = Handler()
    _post(h, "download", {"paths": list(raws), "format": "md"})
    payload, name, ctype = h.downloads[-1]
    assert name.endswith(".zip") and ctype == "application/zip"
    with zipfile.ZipFile(BytesIO(payload)) as zf:
        for rel, raw in raws.items():
            assert zf.read(rel) == raw


@pytest.mark.parametrize("paths", [["cfg/a.json", "note.md"], ["bundle"]])
def test_download_json_mixed_or_directory_zip_preserves_bytes(assets_api_env, paths):
    """混合类型或目录下载沿用通用 ZIP 流程，其中 JSON 成员保持原字节。"""
    root, Handler = assets_api_env
    json_raw = b'{"markdown_like":"![x](images/x.png)",\r\n"n":1}'
    for rel, raw in (
        ("cfg/a.json", json_raw),
        ("note.md", b"# note"),
        ("bundle/nested/data.json", json_raw),
        ("bundle/picture.png", b"PNG-BYTES"),
    ):
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(raw)
    h = Handler()
    _post(h, "download", {"paths": paths, "format": "md"})
    payload, name, ctype = h.downloads[-1]
    assert name.endswith(".zip") and ctype == "application/zip"
    expected = "cfg/a.json" if "note.md" in paths else "bundle/nested/data.json"
    with zipfile.ZipFile(BytesIO(payload)) as zf:
        assert zf.read(expected) == json_raw
        if "note.md" in paths:
            assert zf.read("note.md") == b"# note"
        else:
            assert zf.read("bundle/picture.png") == b"PNG-BYTES"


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


# ---- 资产面板合并视频进度（前端接线） ----

def test_frontend_merge_video_polls_progress():
    """AC-42：合并视频轮询视频进度注册表，toast 就地刷新百分比与已用时。"""
    from pathlib import Path
    src = (Path(__file__).resolve().parents[2] / "static" / "assets-sidebar.js").read_text(
        encoding="utf-8")
    assert "_startMergeProgressPoll" in src
    assert "/api/video/progress?key=" in src
    assert "'#assets'" in src
    assert "正在合并视频 " in src
