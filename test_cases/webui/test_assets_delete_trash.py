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
"""资产删除移入系统回收站（spec《资产删除移入系统回收站》）。

覆盖：
- 回收站机制预检与错误分类（TrashUnavailable / TrashFailed）；
- delete 接口的 trash 参数、两类错误响应与 busy_download 冲突；
- 下载任务登记文件绝对路径，打包结束后不再拦截；
- 路径穿越等原有校验不被 trash 参数绕过；
- 前端删除流程的静态断言（桌面判定、降级框、防重入、toast 文案）。
"""

import errno
import json

import pytest

from sources.core import recycle_bin
from sources.webui import api_assets


@pytest.fixture()
def assets_env(tmp_path, monkeypatch):
    root = tmp_path / "assets"
    root.mkdir()
    monkeypatch.setattr(api_assets, "_assets_root",
                        lambda sid: root if sid == "s1" else None)

    class Handler(api_assets.AssetsApiMixin):
        def __init__(self, path="/"):
            self.path = path
            self.headers = {}
            self.responses = []

        def _send_json(self, obj, status=200):
            self.responses.append((obj, status))

    return root, Handler


def _post(h, action, payload):
    body = json.dumps(payload).encode("utf-8")
    return h._route_post_assets(f"/api/assets/s1/{action}", body)


# ---------------------------------------------------------------- 回收站模块

def test_check_trash_unavailable_without_dependency(monkeypatch):
    monkeypatch.setattr(recycle_bin, "_send2trash", None)
    with pytest.raises(recycle_bin.TrashUnavailable, match="组件不可用"):
        recycle_bin.check_trash_available("x")


def test_check_trash_unavailable_on_unsupported_platform(monkeypatch):
    monkeypatch.setattr(recycle_bin, "_send2trash", object())
    monkeypatch.setattr(recycle_bin, "_platform", lambda: "linux")
    with pytest.raises(recycle_bin.TrashUnavailable, match="不支持回收站"):
        recycle_bin.check_trash_available("x")


def test_check_trash_rejects_non_fixed_windows_volume(monkeypatch):
    monkeypatch.setattr(recycle_bin, "_send2trash", object())
    monkeypatch.setattr(recycle_bin, "_platform", lambda: "win32")
    monkeypatch.setattr(recycle_bin, "_windows_drive_type", lambda path: 4)  # DRIVE_REMOTE
    with pytest.raises(recycle_bin.TrashUnavailable, match="不是本地固定磁盘"):
        recycle_bin.check_trash_available("Z:\\a.mp4")


def test_check_trash_accepts_fixed_windows_volume(monkeypatch):
    monkeypatch.setattr(recycle_bin, "_send2trash", object())
    monkeypatch.setattr(recycle_bin, "_platform", lambda: "win32")
    monkeypatch.setattr(recycle_bin, "_windows_drive_type", lambda path: 3)  # DRIVE_FIXED
    recycle_bin.check_trash_available("C:\\a.mp4")


def test_move_to_trash_permission_error_is_unavailable(tmp_path, monkeypatch):
    target = tmp_path / "a.md"
    target.write_text("x", encoding="utf-8")
    monkeypatch.setattr(recycle_bin, "check_trash_available", lambda path: None)

    class FakeDenied(OSError):
        winerror = 5

    def deny(path):
        raise FakeDenied("denied")

    monkeypatch.setattr(recycle_bin, "_send2trash", deny)
    with pytest.raises(recycle_bin.TrashUnavailable):
        recycle_bin.move_to_trash(target)
    assert target.exists()


def test_move_to_trash_unknown_error_is_single_item_failure(tmp_path, monkeypatch):
    target = tmp_path / "a.md"
    target.write_text("x", encoding="utf-8")
    monkeypatch.setattr(recycle_bin, "check_trash_available", lambda path: None)

    def boom(path):
        raise OSError(errno.ENOSPC, "no space")

    monkeypatch.setattr(recycle_bin, "_send2trash", boom)
    with pytest.raises(recycle_bin.TrashFailed):
        recycle_bin.move_to_trash(target)
    assert target.exists()


def test_move_to_trash_treats_disappeared_target_as_success(tmp_path, monkeypatch):
    """异常抛出后目标已不存在：按成功处理，不抛异常（AC-11）。"""
    target = tmp_path / "a.md"
    target.write_text("x", encoding="utf-8")
    monkeypatch.setattr(recycle_bin, "check_trash_available", lambda path: None)

    def remove_then_fail(path):
        target.unlink()
        raise OSError(errno.EIO, "io")

    monkeypatch.setattr(recycle_bin, "_send2trash", remove_then_fail)
    recycle_bin.move_to_trash(target)  # 不应抛异常
    assert not target.exists()


# ---------------------------------------------------------------- delete 接口

def test_delete_with_trash_moves_and_returns_tree(assets_env, monkeypatch):
    root, H = assets_env
    (root / "a.md").write_text("x", encoding="utf-8")
    moved = []

    def fake_move(path):
        moved.append(str(path))
        path.unlink()

    monkeypatch.setattr(api_assets.recycle_bin, "move_to_trash", fake_move)
    h = H()
    _post(h, "delete", {"path": "a.md", "trash": True})
    obj, status = h.responses[-1]
    assert status == 200 and obj["ok"] is True
    assert obj["tree"] == []
    assert moved and not (root / "a.md").exists()


def test_delete_trash_unavailable_keeps_target(assets_env, monkeypatch):
    root, H = assets_env
    (root / "a.md").write_text("x", encoding="utf-8")

    def unavailable(path):
        raise recycle_bin.TrashUnavailable("该位置不是本地固定磁盘")

    monkeypatch.setattr(api_assets.recycle_bin, "move_to_trash", unavailable)
    h = H()
    _post(h, "delete", {"path": "a.md", "trash": True})
    obj, status = h.responses[-1]
    assert status == 409
    assert obj == {
        "ok": False,
        "code": "trash_unavailable",
        "error": "该位置不是本地固定磁盘",
    }
    assert (root / "a.md").exists()


def test_delete_trash_failed_returns_500_without_code(assets_env, monkeypatch):
    root, H = assets_env
    (root / "a.md").write_text("x", encoding="utf-8")

    def failed(path):
        raise recycle_bin.TrashFailed("移动失败：文件被占用")

    monkeypatch.setattr(api_assets.recycle_bin, "move_to_trash", failed)
    h = H()
    _post(h, "delete", {"path": "a.md", "trash": True})
    obj, status = h.responses[-1]
    assert status == 500 and obj["ok"] is False
    assert "code" not in obj
    assert (root / "a.md").exists()


def test_delete_without_trash_keeps_direct_delete(assets_env):
    root, H = assets_env
    (root / "a.md").write_text("x", encoding="utf-8")
    h = H()
    _post(h, "delete", {"path": "a.md"})
    assert h.responses[-1][1] == 200
    assert not (root / "a.md").exists()


def test_delete_trash_cannot_bypass_traversal(assets_env):
    _, H = assets_env
    h = H()
    _post(h, "delete", {"path": "../evil.md", "trash": True})
    assert h.responses[-1][1] == 404


# ---------------------------------------------------------------- 下载打包冲突

@pytest.fixture()
def no_pack_thread(monkeypatch):
    """让 download_start 只登记任务，不起真实打包线程。"""
    monkeypatch.setattr(api_assets, "_spawn_pack_thread", lambda *a, **k: None)


def _start_download(h, paths):
    _post(h, "download_start", {"paths": paths, "format": "md"})
    obj, status = h.responses[-1]
    assert status == 200 and obj["ok"] is True
    return obj["task_id"]


def test_download_task_registers_file_paths(assets_env, no_pack_thread):
    root, H = assets_env
    (root / "a.md").write_text("x", encoding="utf-8")
    (root / "sub").mkdir()
    (root / "sub" / "b.md").write_text("y", encoding="utf-8")
    h = H()
    task_id = _start_download(h, ["a.md", "sub"])
    try:
        task = api_assets._DOWNLOAD_TASKS[task_id]
        assert set(task["files"]) == {
            str((root / "a.md").resolve()),
            str((root / "sub" / "b.md").resolve()),
        }
    finally:
        api_assets._DOWNLOAD_TASKS.pop(task_id, None)


def test_delete_blocked_by_packing_download_until_ready(
        assets_env, no_pack_thread, monkeypatch):
    root, H = assets_env
    (root / "a.md").write_text("x", encoding="utf-8")
    monkeypatch.setattr(api_assets.recycle_bin, "move_to_trash", lambda p: p.unlink())
    h = H()
    task_id = _start_download(h, ["a.md"])
    try:
        h2 = H()
        _post(h2, "delete", {"path": "a.md", "trash": True})
        obj, status = h2.responses[-1]
        assert status == 409 and obj["code"] == "busy_download"
        assert (root / "a.md").exists()

        # 打包结束后不再拦截
        with api_assets._DOWNLOAD_TASKS_LOCK:
            api_assets._DOWNLOAD_TASKS[task_id]["status"] = "ready"
        h3 = H()
        _post(h3, "delete", {"path": "a.md", "trash": True})
        assert h3.responses[-1][1] == 200
        assert not (root / "a.md").exists()
    finally:
        api_assets._DOWNLOAD_TASKS.pop(task_id, None)


def test_delete_directory_blocked_when_child_file_is_packing(
        assets_env, no_pack_thread, monkeypatch):
    root, H = assets_env
    (root / "sub").mkdir()
    (root / "sub" / "b.md").write_text("y", encoding="utf-8")
    (root / "other").mkdir()
    monkeypatch.setattr(api_assets.recycle_bin, "move_to_trash",
                        lambda p: __import__("shutil").rmtree(p) if p.is_dir() else p.unlink())
    h = H()
    task_id = _start_download(h, ["sub/b.md"])
    try:
        h2 = H()
        _post(h2, "delete", {"path": "sub", "trash": True})
        assert h2.responses[-1][0]["code"] == "busy_download"
        assert (root / "sub" / "b.md").exists()

        # 不含登记文件的目录可以正常删除
        h3 = H()
        _post(h3, "delete", {"path": "other", "trash": True})
        assert h3.responses[-1][1] == 200
    finally:
        api_assets._DOWNLOAD_TASKS.pop(task_id, None)


# ---------------------------------------------------------------- 前端静态断言

def _read_static(name):
    from pathlib import Path
    return (Path(__file__).resolve().parents[2] / "static" / name).read_text(
        encoding="utf-8")


def test_frontend_delete_uses_trash_on_desktop():
    src = _read_static("assets-sidebar.js")
    assert "window.pywebview" in src
    assert "trash: trashMode" in src
    assert "trash_unavailable" in src
    assert "busy_download" in src
    assert "系统回收站不可用" in src
    assert "直接删除" in src
    assert "可在回收站中还原" in src
    assert "_assetsDeleteBusy" in src


def test_frontend_webapp_keeps_original_delete_copy():
    src = _read_static("assets-sidebar.js")
    assert "目录内所有文件将被删除。" in src


def test_backend_imports_recycle_bin():
    from pathlib import Path
    src = (Path(__file__).resolve().parents[2] / "sources" / "webui"
           / "api_assets.py").read_text(encoding="utf-8")
    assert "from sources.core import recycle_bin" in src
    assert "recycle_bin.move_to_trash(target)" in src
