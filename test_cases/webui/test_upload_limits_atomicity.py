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
"""移除数量上限与磁盘写满原子性（spec《移除数量上限与磁盘写满原子性》）测试。

覆盖：
- AC-4：数量上限常量已删除；
- AC-6/AC-17：资产与知识库上传在空间预检失败时整批拒绝，目标目录零改动；
- AC-8：资产保存 ENOSPC 保留旧内容并返回 507 disk_full；
- AC-9/AC-10：复制目录/文件 ENOSPC 不留下半个目标，源不受影响；
- AC-11：会话创建写元数据失败时回滚资产目录；
- AC-12：启动对账清理孤儿 .creating 目录、保留有记录目录；
- AC-15 基础：swap_directory 切换失败恢复旧库；
- AC-18：流式 multipart 文件直接落暂存目录，不整体驻留内存。
"""

import errno
import io
import json

import pytest

from sources.core import fs_atomic
from sources.docproc import doc_rebuilder
from sources.kb import build_index_db
from sources.webui import api_assets, api_files, assets, multipart, sessions
from sources.webui import handler as handler_mod
from sources.webui import uploads
from sources.webui.multipart import parse_multipart_stream


def _enospc():
    return OSError(errno.ENOSPC, "No space left on device")


# ---------------------------------------------------------------- AC-4

def test_no_count_limit_constants():
    """按「个数」截断的常量必须全部删除。"""
    assert not hasattr(api_assets, "ASSET_MAX_FILES")
    assert not hasattr(uploads, "CONTEXT_MAX_DOCS")
    assert not hasattr(uploads, "_SESSION_DOC_MAX")


# ---------------------------------------------------------------- fs_atomic

def test_atomic_write_enospc_keeps_old_content(tmp_path, monkeypatch):
    """写入中途 ENOSPC：旧文件保持完整，不残留 .part。"""
    target = tmp_path / "a.md"
    target.write_text("旧内容", encoding="utf-8")

    def boom(fd):
        raise _enospc()

    monkeypatch.setattr(fs_atomic.os, "fsync", boom)
    with pytest.raises(OSError):
        fs_atomic.atomic_write_text(target, "新内容")

    assert target.read_text(encoding="utf-8") == "旧内容"
    assert not list(tmp_path.rglob("*.part"))


def test_is_disk_full_detection():
    class WinFull(OSError):
        winerror = 112

    assert fs_atomic.is_disk_full(_enospc())
    assert fs_atomic.is_disk_full(WinFull(1, "x"))
    assert not fs_atomic.is_disk_full(OSError(errno.EACCES, "denied"))


def test_ensure_free_space_raises_disk_full(tmp_path, monkeypatch):
    class Usage:
        total = 1024
        used = 924
        free = 100

    monkeypatch.setattr(fs_atomic.shutil, "disk_usage", lambda p: Usage)
    with pytest.raises(fs_atomic.DiskFull) as ei:
        fs_atomic.ensure_free_space(tmp_path, 10, reserve_bytes=200)
    assert ei.value.available == 100


def test_swap_directory_restores_old_on_enospc(tmp_path, monkeypatch):
    """切换新库失败时把旧库换回原位（AC-15 基础）。"""
    live = tmp_path / "vector_db"
    live.mkdir()
    (live / "index.faiss").write_text("旧库", encoding="utf-8")
    nxt = tmp_path / "vector_db.next"
    nxt.mkdir()
    (nxt / "index.faiss").write_text("新库", encoding="utf-8")

    real_replace = fs_atomic.os.replace

    def fail_next(src, dst):
        if str(src) == str(nxt):
            raise _enospc()
        return real_replace(src, dst)

    monkeypatch.setattr(fs_atomic.os, "replace", fail_next)
    with pytest.raises(OSError):
        fs_atomic.swap_directory(nxt, live)
    assert (live / "index.faiss").read_text(encoding="utf-8") == "旧库"


# ---------------------------------------------------------------- 流式 multipart

def test_parse_multipart_stream_stages_files(tmp_path):
    """文件 part 直接写暂存目录，返回 (filename, 暂存路径, 字节数) 与表单字段。"""
    boundary = "BOUND"
    body = (
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"task_id\"\r\n\r\nt1\r\n"
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"files\"; "
        f"filename=\"a.md\"\r\n\r\nAAA\r\n"
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"files\"; "
        f"filename=\"b.txt\"\r\n\r\nBB\r\n"
        f"--{boundary}--\r\n"
    ).encode("utf-8")
    staging = tmp_path / "stage"
    staging.mkdir()

    files, fields = parse_multipart_stream(
        io.BytesIO(body), f"multipart/form-data; boundary={boundary}", len(body), staging)

    assert fields["task_id"] == "t1"
    assert [(n, s) for n, _p, s in files] == [("a.md", 3), ("b.txt", 2)]
    for _name, path, size in files:
        assert path.parent == staging
        assert path.stat().st_size == size


def test_stream_multipart_enospc_returns_507(tmp_path, monkeypatch):
    """AC-5：流式暂存阶段写满返回 507 disk_full，目标目录零改动。"""
    root = tmp_path / "assets"
    root.mkdir()
    monkeypatch.setattr(api_assets, "_assets_root", lambda sid: root)
    monkeypatch.setattr(fs_atomic, "STAGING_ROOT", tmp_path / "staging")

    def boom(rfile, ctype, length, staging, field_limit=None):
        raise _enospc()

    monkeypatch.setattr(multipart, "parse_multipart_stream", boom)
    body, ctype = _multipart(fields={"task_id": "t3"}, files=[("a.md", "A")])

    class StreamHandler(handler_mod.Handler):
        def __init__(self):
            self.path = "/api/assets/s1/upload"
            self.command = "POST"
            self.headers = {"Content-Length": str(len(body)),
                            "Content-Type": ctype}
            self.rfile = io.BytesIO(body)
            self.wfile = io.BytesIO()
            self.status = None
            self.sent = []

        def send_response(self, code):
            self.status = code

        def send_header(self, key, value):
            self.sent.append((key, value))

        def end_headers(self):
            pass

        def log_message(self, format, *args):
            pass

    h = StreamHandler()
    h.do_POST()

    assert h.status == 507
    assert json.loads(h.wfile.getvalue().decode("utf-8"))["code"] == "disk_full"
    assert list(root.iterdir()) == []


# ---------------------------------------------------------------- 资产路由

@pytest.fixture()
def assets_env(tmp_path, monkeypatch):
    root = tmp_path / "assets"
    root.mkdir()
    monkeypatch.setattr(api_assets, "_assets_root",
                        lambda sid: root if sid == "s1" else None)

    class Handler(api_assets.AssetsApiMixin):
        def __init__(self):
            self.path = "/"
            self.headers = {}
            self.responses = []
            self.wfile = io.BytesIO()

        def _send_json(self, obj, status=200):
            self.responses.append((obj, status))

        def send_response(self, status):
            pass

        def send_header(self, key, value):
            pass

        def end_headers(self):
            pass

    return root, Handler


def _multipart(fields=None, files=None, boundary="BOUND"):
    body = b""
    for k, v in (fields or {}).items():
        body += (f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"'
                 f'\r\n\r\n{v}\r\n').encode("utf-8")
    for fname, data in (files or []):
        if isinstance(data, str):
            data = data.encode("utf-8")
        body += (f'--{boundary}\r\nContent-Disposition: form-data; name="files"; '
                 f'filename="{fname}"\r\n\r\n').encode("utf-8")
        body += data + b"\r\n"
    body += f"--{boundary}--\r\n".encode("utf-8")
    return body, f"multipart/form-data; boundary={boundary}"


def test_asset_upload_precheck_disk_full_rejects_batch(assets_env, monkeypatch):
    """AC-6/AC-17：预检不足时整批 507，不写文件、不建目录。"""
    root, Handler = assets_env

    def boom(path, need, reserve_bytes=None):
        raise fs_atomic.DiskFull(100, 200)

    monkeypatch.setattr(api_assets.fs_atomic, "ensure_free_space", boom)
    body, ctype = _multipart(fields={"task_id": "t1", "dirs": json.dumps(["sub"])},
                             files=[("a.md", "内容")])
    h = Handler()
    h.headers["Content-Type"] = ctype
    h._route_post_assets("/api/assets/s1/upload", body)

    obj, status = h.responses[-1]
    assert status == 507 and obj["code"] == "disk_full"
    assert list(root.iterdir()) == []


def test_asset_save_enospc_returns_507(assets_env, monkeypatch):
    """AC-8：保存 ENOSPC 返回 disk_full，原文件内容不变。"""
    root, Handler = assets_env
    (root / "a.md").write_text("旧内容", encoding="utf-8")

    def boom(path, text, encoding="utf-8"):
        raise _enospc()

    monkeypatch.setattr(api_assets, "atomic_write_text", boom)
    h = Handler()
    h._route_post_assets("/api/assets/s1/save",
                         json.dumps({"path": "a.md", "content": "新内容"}).encode())
    obj, status = h.responses[-1]
    assert status == 507 and obj["code"] == "disk_full"
    assert (root / "a.md").read_text(encoding="utf-8") == "旧内容"


def test_asset_upload_commit_stage_enospc_keeps_success(assets_env, monkeypatch):
    """AC-7：提交阶段写满时，已提交文件保留，失败项无残留且结果含成功/失败清单。"""
    root, Handler = assets_env
    orig = api_assets.atomic_write_bytes
    calls = {"n": 0}

    def flaky(path, data):
        calls["n"] += 1
        if calls["n"] == 2:      # 第二个文件提交时磁盘写满
            raise _enospc()
        return orig(path, data)

    monkeypatch.setattr(api_assets, "atomic_write_bytes", flaky)
    body, ctype = _multipart(fields={"task_id": "t2"},
                             files=[("a.md", "A"), ("b.md", "B")])
    h = Handler()
    h.headers["Content-Type"] = ctype
    h._route_post_assets("/api/assets/s1/upload", body)

    events = [json.loads(line) for line in
              h.wfile.getvalue().decode("utf-8").splitlines() if line.strip()]
    result = [e for e in events if e.get("type") == "result"][-1]
    assert result["uploaded"] and (root / "a.md").exists()
    assert any(s["name"] == "b.md" and s["reason"] == "磁盘空间不足"
               for s in result["skipped"])
    assert not (root / "b.md").exists()
    assert not list(root.rglob("*.part"))


# ---------------------------------------------------------------- 复制原子性

def test_copy_dir_enospc_no_partial_target(tmp_path, monkeypatch):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.md").write_text("内容", encoding="utf-8")
    (tmp_path / "dst").mkdir()

    def boom(src, dst):
        raise _enospc()

    monkeypatch.setattr(assets.shutil, "copytree", boom)
    created, errors = assets.copy_asset_paths(tmp_path, ["src"], "dst")

    assert created == [] and errors
    assert not (tmp_path / "dst" / "src").exists()
    assert (tmp_path / "src" / "a.md").read_text(encoding="utf-8") == "内容"
    assert not list((tmp_path / "dst").glob(".staging-*"))


def test_copy_file_enospc_no_partial_target(tmp_path, monkeypatch):
    (tmp_path / "a.md").write_text("内容", encoding="utf-8")
    (tmp_path / "dst").mkdir()

    def boom(src, dst):
        raise _enospc()

    monkeypatch.setattr(assets.shutil, "copy2", boom)
    created, errors = assets.copy_asset_paths(tmp_path, ["a.md"], "dst")

    assert created == [] and errors
    assert not (tmp_path / "dst" / "a.md").exists()
    assert (tmp_path / "a.md").read_text(encoding="utf-8") == "内容"


# ---------------------------------------------------------------- 知识库上传

@pytest.fixture()
def files_env(tmp_path, monkeypatch):
    raw = tmp_path / "Raw"
    raw.mkdir()
    monkeypatch.setattr(doc_rebuilder, "RAW_DIR", raw)

    class Handler(api_files.FilesApiMixin):
        def __init__(self):
            self.path = "/api/raw_files/upload"
            self.headers = {}
            self.responses = []

        def _send_json(self, obj, status=200):
            self.responses.append((obj, status))

    return raw, Handler


def test_raw_upload_precheck_disk_full(files_env, monkeypatch):
    """AC-13/AC-17：Raw 上传预检不足整批 507，旧文件与目录零改动。"""
    raw, Handler = files_env
    (raw / "a.md").write_text("旧内容", encoding="utf-8")

    def boom(path, need, reserve_bytes=None):
        raise fs_atomic.DiskFull(100, 200)

    monkeypatch.setattr(api_files.fs_atomic, "ensure_free_space", boom)
    body, ctype = _multipart(files=[("a.md", "新内容"), ("b.md", "B")])
    h = Handler()
    h.headers["Content-Type"] = ctype
    h._route_post_files("/api/raw_files/upload", body)

    obj, status = h.responses[-1]
    assert status == 507 and obj["code"] == "disk_full"
    assert sorted(p.name for p in raw.iterdir()) == ["a.md"]
    assert (raw / "a.md").read_text(encoding="utf-8") == "旧内容"


# ---------------------------------------------------------------- 会话事务

@pytest.fixture()
def sess_env(tmp_path, monkeypatch):
    monkeypatch.setattr(sessions, "_SESSIONS_FILE", tmp_path / "sessions.json")
    monkeypatch.setattr(sessions, "ASSETS_DIR", tmp_path / "Wiki" / "assets")
    monkeypatch.setattr(sessions, "SESSION_LOGS_DIR", tmp_path / "session_logs")
    monkeypatch.setattr(uploads, "SESSION_FILES_DIR", tmp_path / "SessionFiles")
    return sessions


def test_create_session_rollback_on_enospc(sess_env, monkeypatch):
    """AC-11：元数据写盘失败时回滚资产目录。"""
    def boom(data):
        raise _enospc()

    # 会话记录写入是库内的单条写事务，模拟落库失败（如磁盘写满）
    monkeypatch.setattr(sess_env, "_insert_session_record", boom)
    with pytest.raises(OSError):
        sess_env.create_session("回滚测试")
    assert not list(sess_env.ASSETS_DIR.glob("回滚测试*"))


def test_reconcile_creating_dirs(sess_env):
    """AC-12：无记录的 .creating 目录被删除，有记录的目录保留并清标记。"""
    sess_env.ASSETS_DIR.mkdir(parents=True, exist_ok=True)
    orphan = sess_env.ASSETS_DIR / "孤儿"
    orphan.mkdir()
    (orphan / ".creating").touch()
    kept = sess_env.ASSETS_DIR / "保留"
    kept.mkdir()
    (kept / ".creating").touch()
    sess_env._save_sessions({"sessions": [{"id": "s1", "assets_dir": "保留"}]})

    removed = sess_env.reconcile_creating_dirs()

    assert removed == 1
    assert not orphan.exists()
    assert kept.is_dir()
    assert not (kept / ".creating").exists()


# ---------------------------------------------------------------- 索引库 COW

@pytest.fixture()
def wiki_env(tmp_path, monkeypatch):
    wiki = tmp_path / "Wiki"
    source = wiki / "source"
    entity = wiki / "entity"
    concept = wiki / "concept"
    for d in (source, entity, concept):
        d.mkdir(parents=True)
    (source / "a.md").write_text("[[华为]]", encoding="utf-8")
    (entity / "华为.md").write_text("", encoding="utf-8")
    monkeypatch.setattr(build_index_db, "WIKI_DIR", wiki)
    monkeypatch.setattr(build_index_db, "SOURCE_DIR", source)
    monkeypatch.setattr(build_index_db, "ENTITY_DIR", entity)
    monkeypatch.setattr(build_index_db, "CONCEPT_DIR", concept)
    monkeypatch.setattr(build_index_db, "DB_PATH", wiki / "wiki_index.db")
    return wiki


def test_build_index_enospc_keeps_old_db(wiki_env, monkeypatch):
    """AC-14：重建中途 ENOSPC，正式索引库保持原样。"""
    db_path = wiki_env / "wiki_index.db"
    db_path.write_bytes(b"OLD-DB")

    def boom(*args, **kwargs):
        raise _enospc()

    monkeypatch.setattr(build_index_db, "_build_index_inner", boom)
    with pytest.raises(OSError):
        build_index_db.build_index()

    assert db_path.read_bytes() == b"OLD-DB"
