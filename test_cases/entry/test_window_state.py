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
"""test_window_state.py — 主窗口状态持久化与屏幕可见性校验测试

覆盖 specs/桌面应用壳与窗口生命周期.md 第 3 节的验收标准：
- 状态存取 Workspace/window_state.json（此处重定向到临时目录）：x/y/width/height，
  Windows 额外存 maximized
- 恢复前做屏幕可见性校验：窗口中心不在任何屏幕内（如拔掉外接屏）则丢弃旧状态
- 最大化状态由 set_maximized 缓存实时维护：保存时读缓存而非 WinForms
  WindowState（规避关闭瞬间被复位成 Normal 的时机问题）
- 最大化时保存：保留上次非最大化坐标，仅更新 maximized=true
- 最大化窗口必然在屏幕内：跳过屏幕校验
- macOS 不存 maximized（系统自维护）

平台分支通过 monkeypatch sys.platform 模拟；涉及真实 Win32 ctypes 的用例
加 skipif(win32)，macOS 分支注入假 AppKit 模块（跨平台可跑，另加一条
skipif(darwin) 的真机冒烟）。
"""

import json
import sys
import types
from types import SimpleNamespace

import pytest

from sources.entry import window_state


@pytest.fixture()
def state_file(tmp_path, monkeypatch):
    """把 window_state.json 重定向到临时目录，并复位最大化缓存。"""
    p = tmp_path / "window_state.json"
    monkeypatch.setattr(window_state, "_state_path", lambda: p)
    window_state._maximized[0] = False
    yield p
    window_state._maximized[0] = False


def _window(x=100, y=100, width=1280, height=800):
    return SimpleNamespace(x=x, y=y, width=width, height=height)


def _write_state(p, **kw):
    data = {"x": 100, "y": 100, "width": 1280, "height": 800}
    data.update(kw)
    p.write_text(json.dumps(data), encoding="utf-8")


# ---- 读取 ----

class TestLoad:
    def test_missing_file_returns_none(self, state_file):
        assert window_state.load_window_state() is None

    def test_corrupt_json_returns_none(self, state_file):
        state_file.write_text("{不是合法json", encoding="utf-8")
        assert window_state.load_window_state() is None

    def test_too_small_window_rejected(self, state_file):
        _write_state(state_file, width=399, height=800)
        assert window_state.load_window_state() is None
        _write_state(state_file, width=1280, height=299)
        assert window_state.load_window_state() is None

    def test_valid_state_loaded(self, state_file, monkeypatch):
        monkeypatch.setattr(window_state, "_is_on_screen", lambda *a: True)
        _write_state(state_file, x=10, y=20, width=1024, height=768)
        state = window_state.load_window_state()
        assert state["x"] == 10 and state["y"] == 20
        assert state["width"] == 1024 and state["height"] == 768

    def test_offscreen_state_discarded(self, state_file, monkeypatch):
        """拔掉外接屏：窗口中心不在任何屏幕内 → 丢弃旧状态用默认值。"""
        monkeypatch.setattr(sys, "platform", "win32")
        monkeypatch.setattr(window_state, "_is_on_screen", lambda *a: False)
        _write_state(state_file, x=-30000, y=100)
        assert window_state.load_window_state() is None

    def test_maximized_skips_screen_check(self, state_file, monkeypatch):
        """最大化窗口必然在屏幕内：不做屏幕校验直接恢复。"""
        monkeypatch.setattr(sys, "platform", "win32")
        monkeypatch.setattr(window_state, "_is_on_screen",
                            lambda *a: pytest.fail("最大化不应做屏幕校验"))
        _write_state(state_file, maximized=True)
        state = window_state.load_window_state()
        assert state["maximized"] is True

    def test_windows_returns_maximized_field(self, state_file, monkeypatch):
        monkeypatch.setattr(sys, "platform", "win32")
        monkeypatch.setattr(window_state, "_is_on_screen", lambda *a: True)
        _write_state(state_file, maximized=False)
        state = window_state.load_window_state()
        assert state["maximized"] is False

    def test_macos_never_returns_maximized(self, state_file, monkeypatch):
        """macOS 不恢复 maximized（系统自维护），即使状态文件里有该字段。"""
        monkeypatch.setattr(sys, "platform", "darwin")
        monkeypatch.setattr(window_state, "_is_on_screen", lambda *a: True)
        _write_state(state_file, maximized=True)
        state = window_state.load_window_state()
        assert state is not None
        assert "maximized" not in state

    def test_linux_passthrough_without_screen_check(self, state_file, monkeypatch):
        monkeypatch.setattr(sys, "platform", "linux")
        _write_state(state_file)
        state = window_state.load_window_state()
        assert state is not None and "maximized" not in state


# ---- 保存 ----

class TestSave:
    def test_save_normal_state_windows(self, state_file, monkeypatch):
        monkeypatch.setattr(sys, "platform", "win32")
        window_state.save_window_state(_window(x=1, y=2, width=1000, height=700))
        d = json.loads(state_file.read_text(encoding="utf-8"))
        assert d == {"x": 1, "y": 2, "width": 1000, "height": 700,
                     "maximized": False}

    def test_save_uses_maximized_cache_not_native_window_state(
            self, state_file, monkeypatch):
        """最大化判定读 set_maximized 缓存，而非窗口原生状态（关闭瞬间已被复位）。"""
        monkeypatch.setattr(sys, "platform", "win32")
        monkeypatch.setattr(window_state, "_is_on_screen", lambda *a: True)
        win = _window()
        win.native = SimpleNamespace(WindowState=0)  # WinForms 已复位为 Normal
        window_state.set_maximized(True)              # 但缓存仍是最大化
        window_state.save_window_state(win)
        d = json.loads(state_file.read_text(encoding="utf-8"))
        assert d["maximized"] is True

    def test_save_while_maximized_keeps_previous_geometry(
            self, state_file, monkeypatch):
        """连续两次最大化关闭：保留上次（非最大化）坐标，仅更新 maximized=true。"""
        monkeypatch.setattr(sys, "platform", "win32")
        monkeypatch.setattr(window_state, "_is_on_screen", lambda *a: True)
        _write_state(state_file, x=50, y=60, width=1024, height=768, maximized=True)
        # 最大化状态下读到的坐标是屏幕工作区坐标（无恢复意义），不得覆盖旧值
        window_state.set_maximized(True)
        window_state.save_window_state(_window(x=0, y=0, width=1920, height=1040))
        d = json.loads(state_file.read_text(encoding="utf-8"))
        assert (d["x"], d["y"], d["width"], d["height"]) == (50, 60, 1024, 768)
        assert d["maximized"] is True

    def test_first_maximized_close_marks_maximized(self, state_file, monkeypatch):
        """上次非最大化、本次最大化关闭：记录 maximized=true，下次直接最大化恢复
        （恢复走 maximized 分支忽略坐标，故坐标字段不参与断言）。"""
        monkeypatch.setattr(sys, "platform", "win32")
        monkeypatch.setattr(window_state, "_is_on_screen", lambda *a: True)
        window_state.save_window_state(_window(x=50, y=60, width=1024, height=768))
        window_state.set_maximized(True)
        window_state.save_window_state(_window(x=0, y=0, width=1920, height=1040))
        d = json.loads(state_file.read_text(encoding="utf-8"))
        assert d["maximized"] is True
        # 下次启动：load 返回 maximized=True 且跳过屏幕校验
        monkeypatch.setattr(window_state, "_is_on_screen",
                            lambda *a: pytest.fail("最大化不应做屏幕校验"))
        assert window_state.load_window_state()["maximized"] is True

    def test_save_macos_omits_maximized(self, state_file, monkeypatch):
        monkeypatch.setattr(sys, "platform", "darwin")
        window_state.set_maximized(True)  # macOS 分支忽略缓存
        window_state.save_window_state(_window())
        d = json.loads(state_file.read_text(encoding="utf-8"))
        assert "maximized" not in d

    def test_save_failure_swallowed(self, state_file):
        """窗口属性不可读等异常不影响退出流程。"""
        window_state.save_window_state(object())  # 无 x/y/... 属性
        assert not state_file.exists()

    def test_set_maximized_toggles_cache(self):
        window_state.set_maximized(True)
        assert window_state._maximized[0] is True
        window_state.set_maximized(False)
        assert window_state._maximized[0] is False


# ---- 平台屏幕校验（真实/仿真）----

@pytest.mark.skipif(not sys.platform.startswith("win"), reason="Windows 特有（Win32 EnumDisplayMonitors）")
class TestIsOnScreenWindowsReal:
    """真实 Win32 枚举显示器（离线系统调用，无网络）。"""

    def test_primary_monitor_area_is_on_screen(self):
        assert window_state._is_on_screen_windows(0, 0, 200, 200) is True

    def test_far_away_point_is_off_screen(self):
        assert window_state._is_on_screen_windows(-100000, -100000, 200, 200) is False


class TestIsOnScreenMacosSimulated:
    """注入假 AppKit 模块，跨平台仿真 NSScreen 判定。"""

    def _fake_appkit(self, monkeypatch, frames):
        def make_frame(x, y, w, h):
            return SimpleNamespace(origin=SimpleNamespace(x=x, y=y),
                                   size=SimpleNamespace(width=w, height=h))

        class NSScreen:
            @staticmethod
            def screens():
                return [SimpleNamespace(visibleFrame=lambda: make_frame(*f))
                        for f in frames]

        monkeypatch.setitem(sys.modules, "AppKit",
                            types.SimpleNamespace(NSScreen=NSScreen))

    def test_center_inside_screen(self, monkeypatch):
        self._fake_appkit(monkeypatch, [(0, 0, 1920, 1080)])
        assert window_state._is_on_screen_macos(100, 100, 800, 600) is True

    def test_center_outside_all_screens(self, monkeypatch):
        self._fake_appkit(monkeypatch, [(0, 0, 1920, 1080)])
        assert window_state._is_on_screen_macos(5000, 100, 800, 600) is False

    def test_detection_failure_defaults_true(self, monkeypatch):
        """无法检测（无 AppKit）时默认通过，避免误判丢状态。"""
        monkeypatch.delitem(sys.modules, "AppKit", raising=False)
        assert window_state._is_on_screen_macos(5000, 100, 800, 600) is True


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS 真机冒烟（真实 NSScreen）")
class TestIsOnScreenMacosReal:
    def test_origin_area_visible(self):
        assert window_state._is_on_screen_macos(0, 0, 400, 300) is True
