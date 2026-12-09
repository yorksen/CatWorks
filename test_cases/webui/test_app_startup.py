"""启动期索引库补建：库缺失时自动创建空库，避免服务直接退出。"""
from sources.core import app_core
from sources.kb import build_index_db as idx
from sources.webui import app as webui_app


def test_ensure_index_db_creates_empty_db(tmp_path, monkeypatch):
    wiki = tmp_path / "Wiki"
    monkeypatch.setattr(app_core, "DB_PATH", wiki / "wiki_index.db")
    monkeypatch.setattr(idx, "WIKI_DIR", wiki)
    monkeypatch.setattr(idx, "SOURCE_DIR", wiki / "source")
    monkeypatch.setattr(idx, "ENTITY_DIR", wiki / "entity")
    monkeypatch.setattr(idx, "CONCEPT_DIR", wiki / "concept")
    monkeypatch.setattr(idx, "DB_PATH", wiki / "wiki_index.db")

    webui_app._ensure_index_db()

    assert (wiki / "wiki_index.db").exists()
    assert (wiki / "source").is_dir()


def test_ensure_index_db_noop_when_present(tmp_path, monkeypatch):
    db = tmp_path / "wiki_index.db"
    db.write_bytes(b"placeholder")
    monkeypatch.setattr(app_core, "DB_PATH", db)

    webui_app._ensure_index_db()

    assert db.read_bytes() == b"placeholder"
