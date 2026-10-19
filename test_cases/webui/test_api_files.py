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
    raw.mkdir(parents=True)
    source.mkdir(parents=True)
    monkeypatch.setattr(doc_rebuilder, "RAW_DIR", raw)
    monkeypatch.setattr(doc_rebuilder, "SOURCE_DIR", source)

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
    """回归：.md 仍按 Raw 原文返回。"""
    raw, _source, Handler = files_api_env
    (raw / "笔记.md").write_text("# 笔记\n正文", encoding="utf-8")

    obj, _ = _get(Handler, "笔记.md")
    assert obj["type"] == "md"
    assert obj["md"] == "# 笔记\n正文"


def test_source_view_pdf_page(files_api_env):
    """src=1：召回文档双击，直接读取分页 source md。"""
    _raw, source, Handler = files_api_env
    (source / "白皮书_page_001.md").write_text("第一页内容", encoding="utf-8")

    obj, _ = _get(Handler, "白皮书_page_001.md", src=1)
    assert obj["type"] == "source"
    assert obj["md"] == "第一页内容"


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
