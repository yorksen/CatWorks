#!/usr/bin/env python
"""test_paths_workspace.py — Workspace 根目录解析与打包资源目录
（specs/工作区目录与跨平台兼容.md，对 test_paths_characterization.py 的差距补充）

覆盖验收标准：
- 项目旁存在 Workspace 时优先使用，否则使用 ~/YueShiFu
- 仅存在旧目录 ~/DocSmith 时自动迁移为 ~/YueShiFu，数据不丢失；迁移失败回退新建
- 首次运行（Workspace 不存在）时自动创建既定子目录骨架
- 打包（frozen）模式下资源目录走 PyInstaller _MEIPASS，BASE 从可执行文件上溯

静态资源路径穿越、文件名净化、safe_print 等条目涉及 webui 层，不在本文件覆盖。
"""

import sys
from pathlib import Path

import pytest

from sources.core import paths


@pytest.fixture()
def source_mode(monkeypatch):
    """保证非 frozen 模式，并隔离 PROJECT_ROOT 的改动。"""
    monkeypatch.delattr(sys, "frozen", raising=False)
    return paths


def _set_home(monkeypatch, home: Path) -> Path:
    """把 Path.home() 重定向到临时目录，返回该目录。"""
    home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    return home


# ---- 源码运行：BASE 解析优先级 ----

def test_workspace_beside_project_takes_precedence(source_mode, tmp_path, monkeypatch):
    """项目旁存在 Workspace 时优先使用项目目录作为 BASE。"""
    fake_root = tmp_path / "proj"
    (fake_root / "Workspace").mkdir(parents=True)
    home = _set_home(monkeypatch, tmp_path / "home")
    monkeypatch.setattr(paths, "PROJECT_ROOT", fake_root)

    assert paths._resolve_base() == fake_root
    # 不触碰用户主目录
    assert not (home / "YueShiFu").exists()


def test_fallback_to_home_yueshifu_with_scaffold(source_mode, tmp_path, monkeypatch):
    """项目旁无 Workspace 时落到 ~/YueShiFu，并自动创建子目录骨架。"""
    fake_root = tmp_path / "proj"
    fake_root.mkdir(parents=True)
    home = _set_home(monkeypatch, tmp_path / "home")
    monkeypatch.setattr(paths, "PROJECT_ROOT", fake_root)

    base = paths._resolve_base()
    assert base == home / "YueShiFu"
    for rel in paths.WORKSPACE_SUBDIRS:
        assert (base / "Workspace" / rel).is_dir(), f"缺少子目录: {rel}"


def test_existing_yueshifu_workspace_not_rescaffolded(source_mode, tmp_path, monkeypatch):
    """~/YueShiFu/Workspace 已存在时不重复搭建骨架，已有内容保留。"""
    fake_root = tmp_path / "proj"
    fake_root.mkdir(parents=True)
    home = _set_home(monkeypatch, tmp_path / "home")
    marker = home / "YueShiFu" / "Workspace" / "marker.txt"
    marker.parent.mkdir(parents=True)
    marker.write_text("已有数据", encoding="utf-8")
    monkeypatch.setattr(paths, "PROJECT_ROOT", fake_root)

    base = paths._resolve_base()
    assert base == home / "YueShiFu"
    assert marker.read_text(encoding="utf-8") == "已有数据"


# ---- 旧版目录 ~/DocSmith 自动迁移 ----

def test_legacy_docsmith_migrated_to_yueshifu(source_mode, tmp_path, monkeypatch):
    """仅存在旧目录 ~/DocSmith 时自动迁移为 ~/YueShiFu，数据不丢失。"""
    fake_root = tmp_path / "proj"
    fake_root.mkdir(parents=True)
    home = _set_home(monkeypatch, tmp_path / "home")
    legacy_data = home / "DocSmith" / "Workspace" / "config.json"
    legacy_data.parent.mkdir(parents=True)
    legacy_data.write_text('{"k": "v"}', encoding="utf-8")
    monkeypatch.setattr(paths, "PROJECT_ROOT", fake_root)

    base = paths._resolve_base()
    assert base == home / "YueShiFu"
    assert not (home / "DocSmith").exists()
    # 数据不丢失
    migrated = home / "YueShiFu" / "Workspace" / "config.json"
    assert migrated.read_text(encoding="utf-8") == '{"k": "v"}'


def test_no_migration_when_yueshifu_already_exists(source_mode, tmp_path, monkeypatch):
    """~/YueShiFu 已存在时不再迁移旧目录，DocSmith 保持原样。"""
    fake_root = tmp_path / "proj"
    fake_root.mkdir(parents=True)
    home = _set_home(monkeypatch, tmp_path / "home")
    (home / "YueShiFu" / "Workspace").mkdir(parents=True)
    (home / "DocSmith").mkdir()
    monkeypatch.setattr(paths, "PROJECT_ROOT", fake_root)

    assert paths._resolve_base() == home / "YueShiFu"
    assert (home / "DocSmith").is_dir()


def test_legacy_migration_failure_falls_back_to_fresh_dir(source_mode, tmp_path, monkeypatch):
    """旧目录迁移失败（OSError）时回退为新建 ~/YueShiFu，不抛异常。"""
    fake_root = tmp_path / "proj"
    fake_root.mkdir(parents=True)
    home = _set_home(monkeypatch, tmp_path / "home")
    (home / "DocSmith").mkdir()
    monkeypatch.setattr(paths, "PROJECT_ROOT", fake_root)

    def _boom(self, target):
        raise OSError("跨设备重命名失败")

    monkeypatch.setattr(Path, "rename", _boom)
    base = paths._resolve_base()
    assert base == home / "YueShiFu"
    assert (home / "YueShiFu" / "Workspace").is_dir()


# ---- 打包（frozen）模式 ----

def test_frozen_base_resolved_from_executable(tmp_path, monkeypatch):
    """打包模式下 BASE 从可执行文件向上四级查找 Workspace。"""
    exe = tmp_path / "MyApp.app" / "Contents" / "MacOS" / "YueShiFu"
    exe.parent.mkdir(parents=True)
    (tmp_path / "Workspace").mkdir()
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(exe))

    assert paths._resolve_base() == tmp_path


def test_frozen_resource_dir_uses_meipass(tmp_path, monkeypatch):
    """打包模式下资源目录走 PyInstaller _MEIPASS。"""
    meipass = tmp_path / "meipass"
    meipass.mkdir()
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(meipass), raising=False)

    assert paths._resolve_resource_dir() == meipass


def test_frozen_resource_dir_fallback_without_meipass(tmp_path, monkeypatch):
    """打包模式缺少 _MEIPASS 时兜底为 .app/Contents/Resources。"""
    exe = tmp_path / "MyApp.app" / "Contents" / "MacOS" / "YueShiFu"
    exe.parent.mkdir(parents=True)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.delattr(sys, "_MEIPASS", raising=False)
    monkeypatch.setattr(sys, "executable", str(exe))

    expected = exe.resolve().parent.parent / "Resources"
    assert paths._resolve_resource_dir() == expected


def test_source_mode_resource_dir_is_project_root(source_mode, tmp_path, monkeypatch):
    """源码运行时资源目录即项目根目录。"""
    fake_root = tmp_path / "proj"
    fake_root.mkdir()
    monkeypatch.setattr(paths, "PROJECT_ROOT", fake_root)
    assert paths._resolve_resource_dir() == fake_root


# ---- 骨架搭建 ----

def test_scaffold_workspace_is_idempotent(tmp_path):
    """scaffold_workspace 重复调用不抛异常（已存在则跳过）。"""
    target = tmp_path / "Workspace"
    paths.scaffold_workspace(target)
    paths.scaffold_workspace(target)
    for rel in paths.WORKSPACE_SUBDIRS:
        assert (target / rel).is_dir()
