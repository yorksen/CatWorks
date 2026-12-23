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
"""打包配置的依赖完整性护栏（launcher.spec / launcher_win.spec）。

背景：PyInstaller 的 collect_* 对「不在环境里」的包不抛错，只打 WARNING 并返回空，
构建仍显示成功，产物却在启动 import 阶段抛 ModuleNotFoundError（曾因缺 pypinyin
导致 .app 无法启动）。两个 spec 因此在收集前逐个校验包可导入，缺包直接失败。

覆盖：
- 缺包时打包在 Analysis 之前中止，并给出安装依赖的提示；
- macOS spec 的元包白名单（pyobjc / pyobjc_core / Framework）不被误判为缺失；
- 当前 venv 里 macOS spec 的收集项（白名单除外）全部可导入，作为打包前回归网；
- Windows spec 保留「部分收集失败仅警告、全部失败才中止」的容错语义。
"""

import ast
import importlib.util
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
MAC_SPEC = ROOT / "launcher.spec"
WIN_SPEC = ROOT / "launcher_win.spec"
MISSING_PKG = "definitely_missing_pkg_xyz"


def _source(path):
    return path.read_text(encoding="utf-8")


def _collect_packages(path):
    tree = ast.parse(_source(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and any(
                getattr(t, "id", "") == "COLLECT_PACKAGES" for t in node.targets):
            return ast.literal_eval(node.value)
    raise AssertionError(f"{path.name} 缺少 COLLECT_PACKAGES")


def _non_importable(path):
    tree = ast.parse(_source(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and any(
                getattr(t, "id", "") == "NON_IMPORTABLE" for t in node.targets):
            return set(ast.literal_eval(node.value))
    return set()


def _run_build_with_missing_pkg(spec_path, tmp_path, monkeypatch):
    """把缺包注入到 COLLECT_PACKAGES 后执行打包，返回 CompletedProcess。"""
    text = _source(spec_path)
    text = text.replace('    "faiss",', f'    "faiss",\n    "{MISSING_PKG}",', 1)
    assert MISSING_PKG in text, "注入缺包失败：COLLECT_PACKAGES 结构已变化"
    probe = tmp_path / spec_path.name
    probe.write_text(text, encoding="utf-8")
    return subprocess.run(
        [sys.executable, "-m", "PyInstaller", str(probe), "--noconfirm"],
        cwd=str(tmp_path), capture_output=True, text=True, timeout=180)


def test_mac_spec_aborts_before_analysis_when_package_missing(tmp_path):
    proc = _run_build_with_missing_pkg(MAC_SPEC, tmp_path, None)
    assert proc.returncode != 0
    out = proc.stdout + proc.stderr
    assert "[build][FAIL]" in out
    assert MISSING_PKG in out
    assert "pip install -r requirements.txt" in out


def test_win_spec_aborts_before_analysis_when_package_missing(tmp_path):
    proc = _run_build_with_missing_pkg(WIN_SPEC, tmp_path, None)
    assert proc.returncode != 0
    out = proc.stdout + proc.stderr
    assert "[build][FAIL]" in out
    assert MISSING_PKG in out
    assert "requirements_win.txt" in out


def test_mac_spec_allowlists_meta_packages():
    """元包/分发名条目不能被当成缺包，否则正常环境也会被误拦。"""
    allow = _non_importable(MAC_SPEC)
    assert {"pyobjc", "pyobjc_core", "Framework"} <= allow
    pkgs = _collect_packages(MAC_SPEC)
    unimportable = [p for p in pkgs if importlib.util.find_spec(p) is None]
    assert set(unimportable) <= allow


@pytest.mark.skipif(sys.platform != "darwin", reason="校验的是 macOS venv")
def test_mac_spec_packages_installed_in_venv():
    """打包前回归网：曾有 pypinyin 未安装导致产物启动即崩。"""
    missing = [p for p in _collect_packages(MAC_SPEC)
               if p not in _non_importable(MAC_SPEC)
               and importlib.util.find_spec(p) is None]
    assert missing == []


def test_mac_spec_fails_on_any_collect_error():
    src = _source(MAC_SPEC)
    assert "collect_errors.append((pkg, exc))" in src
    assert "if collect_errors:" in src
    # 失败信息里要说明产物缺数据/二进制，便于定位
    assert "产物可能缺少其数据文件或二进制" in src


def test_win_spec_only_aborts_when_all_collectors_fail():
    src = _source(WIN_SPEC)
    assert "if len(failed) == 3:" in src
    assert "[build][WARN]" in src
    assert "if failed_all:" in src
    # 逐个收集器的容错不能被移除（clr 等动态模块会让 collect_submodules 抛错）
    assert "except Exception as exc:" in src


def test_both_specs_share_guard_shape():
    for path in (MAC_SPEC, WIN_SPEC):
        src = _source(path)
        assert "importlib.util.find_spec(pkg) is None" in src
        assert "raise SystemExit" in src
        assert re.search(r"构建期护栏", src)