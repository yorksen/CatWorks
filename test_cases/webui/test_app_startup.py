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
