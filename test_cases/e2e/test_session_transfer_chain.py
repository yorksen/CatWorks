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
"""会话导入导出 e2e：启动真实 webapp HTTP 服务（ThreadingHTTPServer + Handler），
走真实 socket 与 handler.py 的流式 multipart 解析，验证导入导出全链路。

对应：specs/done/会话导入导出.md 的 AC-E/E4/E10、AC-I2~I11/I14、AC-R1/R2，
以及 ST 测试清单中「[自动]」标注的用例。
"""

import io
import json
import threading
import time
import zipfile
from http.server import ThreadingHTTPServer
from urllib import request as urlrequest
from urllib.error import HTTPError

import pytest

from sources.core import fs_atomic
from sources.webui import session_transfer, sessions, uploads
from sources.webui.handler import Handler


# ----------------------------- HTTP 工具 -----------------------------

def _get(base, path, timeout=30):
    req = urlrequest.Request(base + path, method="GET")
    try:
        with urlrequest.urlopen(req, timeout=timeout) as r:
            return r.status, r.read(), dict(r.headers)
    except HTTPError as e:
        return e.code, e.read(), dict(e.headers)


def _post_json(base, path, payload=None, timeout=30):
    data = json.dumps(payload or {}, ensure_ascii=False).encode("utf-8")
    req = urlrequest.Request(
        base + path, data=data,
        headers={"Content-Type": "application/json; charset=utf-8"}, method="POST")
    try:
        with urlrequest.urlopen(req, timeout=timeout) as r:
            return r.status, r.read()
    except HTTPError as e:
        return e.code, e.read()


_BOUNDARY = "----E2ECHAINBOUNDARY"


def _post_multipart(base, path, filename, payload, timeout=60):
    head = (
        f"--{_BOUNDARY}\r\n"
        f'Content-Disposition: form-data; name="file"; filename="{filename}"\r\n'
        f"Content-Type: application/zip\r\n\r\n"
    ).encode("utf-8")
    tail = f"\r\n--{_BOUNDARY}--\r\n".encode("utf-8")
    body = head + payload + tail
    req = urlrequest.Request(
        base + path, data=body,
        headers={"Content-Type": f"multipart/form-data; boundary={_BOUNDARY}"},
        method="POST")
    try:
        with urlrequest.urlopen(req, timeout=timeout) as r:
            return r.status, r.read()
    except HTTPError as e:
        return e.code, e.read()


def _poll(base, path, predicate, timeout=30.0):
    end = time.time() + timeout
    last = None
    while time.time() < end:
        status, body, _ = _get(base, path)
        try:
            last = json.loads(body.decode("utf-8"))
        except Exception:
            last = body
        if predicate(status, last):
            return last
        time.sleep(0.05)
    raise AssertionError(f"poll 超时: {path} last={last!r}")


def _poll_export_ready(base, sid, task_id):
    return _poll(base, f"/api/sessions/{sid}/export_status?task_id={task_id}",
                 lambda s, j: isinstance(j, dict) and j.get("status") in ("ready", "error"))


def _poll_import(base, task_id, terminal=("done", "error", "cancelled")):
    return _poll(base, f"/api/sessions/import_status?task_id={task_id}",
                 lambda s, j: isinstance(j, dict) and j.get("status") in terminal)


def _count_files(root):
    if not root.is_dir():
        return 0
    return sum(1 for p in root.rglob("*") if p.is_file())


def _wait_until(predicate, timeout=10.0, interval=0.05):
    end = time.time() + timeout
    while time.time() < end:
        if predicate():
            return True
        time.sleep(interval)
    return False


def _staging_clean(root):
    st = root / ".staging"
    return (not st.exists()) or (not any(st.iterdir()))


# ----------------------------- 启动真实 webapp -----------------------------

@pytest.fixture()
def webapp(e2e_ws, monkeypatch):
    # e2e_ws 已隔离 sessions / uploads / api_sessions.BASE；这里再补齐
    # session_transfer 用到的统一暂存目录与进程级任务注册表。
    monkeypatch.setattr(fs_atomic, "STAGING_ROOT", e2e_ws.root / ".staging")
    monkeypatch.setattr(session_transfer, "EXPORT_TASKS", {})
    monkeypatch.setattr(session_transfer, "IMPORT_TASKS", {})

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    time.sleep(0.15)
    base = f"http://127.0.0.1:{port}"
    try:
        yield base
    finally:
        server.shutdown()
        server.server_close()


def _build_rich_session(e2e_ws):
    """创建一个含消息 / 资产 / 临时附件 / 交互日志的完整会话。"""
    sess = sessions.create_session("e2e 完整会话")
    sid = sess["id"]
    sessions.append_session_messages(sid, [
        {"role": "user", "content": [
            {"type": "text", "text": f"看这张图 Workspace/SessionFiles/{sid}/pic.png"}]},
        {"role": "assistant", "content": [{"type": "text", "text": "收到，已分析。"}],
         "attachments": [{"type": "file", "storage": "temp",
                          "path": f"Workspace/SessionFiles/{sid}/pic.png"}],
         "reasoning_content": "推理内容",
         "options": {"temperature": 0.3}},
    ])
    # 资产
    assets_dir = e2e_ws.assets / sess["assets_dir"]
    (assets_dir / "note.txt").write_text("资产笔记", encoding="utf-8")
    (assets_dir / "sub").mkdir(parents=True, exist_ok=True)
    (assets_dir / "sub" / "data.bin").write_bytes(b"\x00\x01\x02\x03")
    # 临时附件
    sf_dir = e2e_ws.session_files / sid
    sf_dir.mkdir(parents=True, exist_ok=True)
    (sf_dir / "pic.png").write_bytes(b"PNGDATA" * 100)
    # 交互日志
    e2e_ws.session_logs.mkdir(parents=True, exist_ok=True)
    (e2e_ws.session_logs / f"{sid}.jsonl").write_text(
        json.dumps({"role": "user", "text": "你好"}) + "\n", encoding="utf-8")
    return sid, sess


# ============================== 导出 ==============================

def test_export_download_zip_and_cleanup(webapp, e2e_ws):
    """[ST-E3/E4] 真实 HTTP 导出 → 下载 zip → 校验结构 → 临时文件清理。"""
    sid, sess = _build_rich_session(e2e_ws)

    code, body = _post_json(webapp, f"/api/sessions/{sid}/export_start")
    assert code == 200, body
    start = json.loads(body)
    assert start["ok"] and start["task_id"]
    assert start["total_bytes"] > 0
    task_id = start["task_id"]

    info = _poll_export_ready(webapp, sid, task_id)
    assert info["status"] == "ready", info

    code, data, headers = _get(webapp, f"/api/sessions/{sid}/export_result?task_id={task_id}")
    assert code == 200
    assert "application/zip" in headers.get("Content-Type", "")
    cd = headers.get("Content-Disposition", "")
    assert "attachment" in cd and ".zip" in cd
    # total_bytes 是未压缩文件大小之和（进度估算用）；zip 可能因压缩而更小，
    # 也可能因压缩开销而略大，故这里只校验下载内容非空，结构由下方 zip 校验保证
    assert len(data) > 0

    # zip 结构校验
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        names = set(zf.namelist())
        assert "session.json" in names
        assert "session_log.jsonl" in names
        meta = json.loads(zf.read("session.json"))
        assert meta["schema_version"] == 1
        assert meta["session"]["name"] == "e2e 完整会话"
        assert any(n.startswith("assets/") for n in names)
        assert any(n.startswith("session_files/") for n in names)
        assert zf.read("session_log.jsonl").strip()

    # 下载后任务与临时文件已清理（清理在请求 finally 中同步执行）
    assert session_transfer.export_status(task_id) is None
    code, body, _ = _get(webapp, f"/api/sessions/{sid}/export_status?task_id={task_id}")
    assert code == 404
    assert _wait_until(lambda: _staging_clean(e2e_ws.root), timeout=5.0)


# ============================== 导入校验错误 ==============================

def _zip_bytes(entries):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


def test_import_rejects_non_zip(webapp):
    """[ST-I2] 非 zip → 精确错误文案。"""
    code, body = _post_multipart(webapp, "/api/sessions/import_start", "a.txt", b"not a zip")
    assert code == 400
    assert "所选文件不是有效的压缩包" in body.decode("utf-8")


def test_import_rejects_missing_session_json(webapp):
    """[ST-I3] 缺 session.json → 精确错误文案。"""
    data = _zip_bytes({"readme.txt": "hi"})
    code, body = _post_multipart(webapp, "/api/sessions/import_start", "x.zip", data)
    assert code == 400
    assert "所选文件不是有效的会话导出包" in body.decode("utf-8")


def test_import_rejects_version_too_high(webapp):
    """[ST-I4] schema_version 过高 → 精确错误文案。"""
    sess = {"id": "oldx", "name": "v高", "messages": []}
    data = _zip_bytes({"session.json": json.dumps(
        {"schema_version": 99, "session": sess})})
    code, body = _post_multipart(webapp, "/api/sessions/import_start", "x.zip", data)
    assert code == 400
    msg = body.decode("utf-8")
    assert "版本过高" in msg and "99" in msg and "升级应用" in msg


def test_import_rejects_path_traversal(webapp, e2e_ws):
    """[ST-I5] 含 ../ 条目 → 拒绝，目标文件系统无任何写入。"""
    sess = {"id": "oldx", "name": "穿越", "messages": []}
    data = _zip_bytes({
        "session.json": json.dumps({"schema_version": 1, "session": sess}),
        "../evil.txt": "pwn",
        "assets/../escape.txt": "pwn2",
    })
    code, body = _post_multipart(webapp, "/api/sessions/import_start", "x.zip", data)
    assert code == 400
    assert "非法路径" in body.decode("utf-8") or "拒绝" in body.decode("utf-8")
    # 未创建任何会话 / 资产 / 附件
    assert sessions.list_sessions() == []
    assert not (e2e_ws.assets.parent / "evil.txt").exists()
    assert _count_files(e2e_ws.root / "Wiki") == 0 if (e2e_ws.root / "Wiki").exists() else True


# ============================== 端到端：导出→导入 还原 ==============================

def _export_zip(webapp, sid):
    code, body = _post_json(webapp, f"/api/sessions/{sid}/export_start")
    assert code == 200, body
    task_id = json.loads(body)["task_id"]
    _poll_export_ready(webapp, sid, task_id)
    code, data, _ = _get(webapp, f"/api/sessions/{sid}/export_result?task_id={task_id}")
    assert code == 200
    return data


def test_roundtrip_full_session(webapp, e2e_ws):
    """[ST-R1 / ST-I9/I10/I11] 导出完整会话 → 导入 → 还原完整性 + sid 替换。"""
    old_sid, old_sess = _build_rich_session(e2e_ws)
    # create_session 返回的是快照，append 后需重新读取才能拿到最新 messages
    old = sessions.get_session(old_sid)
    zip_bytes = _export_zip(webapp, old_sid)

    code, body = _post_multipart(webapp, "/api/sessions/import_start",
                                 "会话包.zip", zip_bytes)
    assert code == 200, body
    res = json.loads(body)
    assert res["ok"] and res["target_name"] == "e2e 完整会话"
    task_id = res["task_id"]

    info = _poll_import(webapp, task_id)
    assert info["status"] == "done", info
    new_sid = info["session_id"]
    assert new_sid and new_sid != old_sid

    # 通过真实 HTTP 列会话确认出现
    code, body, _ = _get(webapp, "/api/sessions")
    assert code == 200
    listed = json.loads(body)["sessions"]
    assert any(s["id"] == new_sid for s in listed)

    new = sessions.get_session(new_sid)
    assert new["name"] == old["name"]
    # 消息数量与内容完整
    assert len(new["messages"]) == len(old["messages"])
    assert new["messages"][0]["content"][0]["text"] == \
        f"看这张图 Workspace/SessionFiles/{new_sid}/pic.png"
    # 旧 sid 引用已全部替换为新 sid
    blob = json.dumps(new, ensure_ascii=False)
    assert old_sid not in blob
    assert f"Workspace/SessionFiles/{new_sid}/pic.png" in blob
    assert new["messages"][1]["reasoning_content"] == "推理内容"
    assert new["messages"][1]["options"]["temperature"] == 0.3

    # 资产完整还原
    new_assets = e2e_ws.assets / new["assets_dir"]
    assert (new_assets / "note.txt").read_text(encoding="utf-8") == "资产笔记"
    assert (new_assets / "sub" / "data.bin").read_bytes() == b"\x00\x01\x02\x03"
    assert _count_files(new_assets) == 2
    # 临时附件完整还原
    new_sf = e2e_ws.session_files / new_sid
    assert (new_sf / "pic.png").read_bytes() == b"PNGDATA" * 100
    assert _count_files(new_sf) == 1
    # 交互日志还原
    log = e2e_ws.session_logs / f"{new_sid}.jsonl"
    assert log.is_file()
    assert json.loads(log.read_text(encoding="utf-8"))["text"] == "你好"
    # 无导入事务标记残留
    assert not (new_assets / session_transfer.IMPORT_MARKER).exists()
    # 原会话仍保留（导入不删除原会话）
    assert sessions.get_session(old_sid) is not None


def test_roundtrip_empty_session(webapp, e2e_ws):
    """[ST-R2] 仅基本消息、无资产无附件的空会话也能正常还原。"""
    sess = sessions.create_session("空会话 e2e")
    sid = sess["id"]
    sessions.append_session_messages(sid, [
        {"role": "user", "content": [{"type": "text", "text": "hi"}]}],
    )
    zip_bytes = _export_zip(webapp, sid)

    code, body = _post_multipart(webapp, "/api/sessions/import_start", "e.zip", zip_bytes)
    assert code == 200, body
    task_id = json.loads(body)["task_id"]
    info = _poll_import(webapp, task_id)
    assert info["status"] == "done", info
    new_sid = info["session_id"]
    assert new_sid != sid
    new = sessions.get_session(new_sid)
    assert new["name"] == "空会话 e2e"
    assert new["messages"][0]["content"][0]["text"] == "hi"
    # 无资产/附件目录也不报错
    assert _count_files(e2e_ws.session_files / new_sid) == 0


# ============================== 取消与对账 ==============================

def test_import_cancel_cleans_up(webapp, e2e_ws, monkeypatch):
    """[ST-I13] 导入进行中取消 → 停止、回滚，无半拉子会话 / 无 .importing 残留。"""
    real_copy = session_transfer._copy_file_atomic

    def slow_copy(src, dst, cancel=None):
        time.sleep(0.03)
        return real_copy(src, dst, cancel)

    monkeypatch.setattr(session_transfer, "_copy_file_atomic", slow_copy)

    # 构造含大量小资产文件的 zip，拉长还原窗口，确保取消能命中
    sess = {"id": "oldcancel", "name": "取消测试", "messages": [
        {"role": "user", "content": [{"type": "text", "text": "x"}]}]}
    entries = {"session.json": json.dumps({"schema_version": 1, "session": sess})}
    for i in range(200):
        entries[f"assets/file{i:04d}.txt"] = f"v{i}".encode()
    data = _zip_bytes(entries)

    code, body = _post_multipart(webapp, "/api/sessions/import_start", "big.zip", data)
    assert code == 200, body
    task_id = json.loads(body)["task_id"]
    # 立即取消
    _post_json(webapp, f"/api/sessions/import_cancel?task_id={task_id}")
    info = _poll_import(webapp, task_id)
    assert info["status"] in ("cancelled", "done")

    # 状态置为 cancelled 后，后台线程才执行 rmtree(staging)，需等待清理完成
    assert _wait_until(lambda: _staging_clean(e2e_ws.root), timeout=10.0), \
        f".staging 未清理: {info}"
    # 无论取消还是恰好完成：系统终态必须干净——无 .importing 标记、无半拉子会话
    for d in (e2e_ws.assets.iterdir() if e2e_ws.assets.is_dir() else []):
        if d.is_dir():
            assert not (d / session_transfer.IMPORT_MARKER).exists()
    if info["status"] == "cancelled":
        assert sessions.get_session(info.get("session_id") or "__none__") is None


def test_reconcile_cleans_crashed_import(webapp, e2e_ws):
    """[ST-I14] 模拟导入中途崩溃 → reconcile_import_markers 清理骨架。"""
    e2e_ws.assets.mkdir(parents=True, exist_ok=True)
    ghost_dir = e2e_ws.assets / "ghostdir"
    ghost_dir.mkdir()
    ghost_sid = "ghostsid0123456789"
    (ghost_dir / session_transfer.IMPORT_MARKER).write_text(
        json.dumps({"sid": ghost_sid, "assets_dir": "ghostdir"}), encoding="utf-8")
    (ghost_dir / "partial.txt").write_text("half", encoding="utf-8")
    # 半截会话记录已写入会话库
    sessions.add_imported_session({"id": ghost_sid, "name": "幽灵", "messages": [],
                                   "assets_dir": "ghostdir"})
    assert sessions.get_session(ghost_sid) is not None

    removed = session_transfer.reconcile_import_markers()
    assert removed >= 1
    assert sessions.get_session(ghost_sid) is None
    assert not ghost_dir.exists()


def test_reconcile_cleans_marker_without_record(webapp, e2e_ws):
    """[ST-I14 分支] .importing 标记存在但会话库无记录 → 仅清目录。"""
    e2e_ws.assets.mkdir(parents=True, exist_ok=True)
    orphan = e2e_ws.assets / "orphandir"
    orphan.mkdir()
    (orphan / session_transfer.IMPORT_MARKER).write_text(
        json.dumps({"sid": "orphansid", "assets_dir": "orphandir"}), encoding="utf-8")
    assert session_transfer.reconcile_import_markers() >= 1
    assert not orphan.exists()
