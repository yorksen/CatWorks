#!/usr/bin/env python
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
"""window_state.py — 主窗口状态持久化与屏幕可见性校验

职责单一：窗口几何状态（位置/尺寸/最大化）的读写与跨平台校验：
  - 读取上次状态时校验窗口是否落在任一屏幕内（换显示器/拔外接屏防护）；
  - 保存时处理"最大化状态下坐标是屏幕工作区坐标"的恢复怪位置问题；
  - 屏幕可见性检测按平台隔离：macOS 用 NSScreen，Windows 用 Win32
    EnumDisplayMonitors（仅标准库 ctypes，不新增依赖）。

最大化状态缓存由 launcher 的事件回调通过 set_maximized 实时维护，
避免关闭时读 WinForms Form 的 WindowState 已被自动复位的时机问题。
"""

import json
import sys


def _state_path():
    from sources.core.paths import BASE

    return BASE / "Workspace" / "window_state.json"


def _is_on_screen_macos(x, y, w, h):
    """macOS：用 NSScreen 判断窗口中心点是否落在任一屏幕内。"""
    try:
        import AppKit
        cx, cy = x + w / 2, y + h / 2
        for screen in AppKit.NSScreen.screens():
            f = screen.visibleFrame()
            # NSScreen 坐标系原点在左下角，y 向上为正；
            # pywebview 的 y 是窗口左上角 y，向下为正，需换算。
            screen_bottom = f.origin.y
            screen_top = f.origin.y + f.size.height
            screen_left = f.origin.x
            screen_right = f.origin.x + f.size.width
            # 把窗口中心 y（左上角+y偏移）换算成屏幕坐标系
            # 简单处理：只要中心 x 在屏幕横向范围内，且窗口在屏幕纵向范围内即可
            if screen_left <= cx <= screen_right:
                win_bottom_in_screen = screen_top - (y + h)
                win_top_in_screen = screen_top - y
                if win_bottom_in_screen <= screen_top and win_top_in_screen >= screen_bottom:
                    return True
        return False
    except Exception:
        return True  # 无法检测时默认通过，避免误判


def _is_on_screen_windows(x, y, w, h):
    """Windows：用 Win32 枚举显示器判断窗口中心是否落在任一显示器工作区内。

    防止换显示器/拔掉外接屏后窗口落在屏幕外（表现为窗口"打不开"）。
    仅用标准库 ctypes 调用系统 API（与 mac 的 NSScreen 对应），不新增依赖。
    """
    try:
        import ctypes

        class RECT(ctypes.Structure):
            _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                        ("right", ctypes.c_long), ("bottom", ctypes.c_long)]

        class MONITORINFO(ctypes.Structure):
            _fields_ = [("cbSize", ctypes.c_ulong), ("rcMonitor", RECT),
                        ("rcWork", RECT), ("dwFlags", ctypes.c_ulong)]

        user32 = ctypes.windll.user32

        # 与 pywebview(winforms) 一致：窗口坐标上报的是缩放前的逻辑值，
        # 需乘以系统缩放比例换算到显示器物理坐标后再比较。
        try:
            scale = ctypes.windll.shcore.GetScaleFactorForDevice(0) / 100.0
        except Exception:
            scale = 1.0
        if not scale or scale <= 0:
            scale = 1.0
        cx = (x + w / 2) * scale
        cy = (y + h / 2) * scale

        hit = []
        MONITORENUMPROC = ctypes.WINFUNCTYPE(
            ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p,
            ctypes.POINTER(RECT), ctypes.c_void_p)

        def _cb(hmon, hdc, lprc, lparam):
            mi = MONITORINFO()
            mi.cbSize = ctypes.sizeof(MONITORINFO)
            if user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
                r = mi.rcWork
                if r.left <= cx <= r.right and r.top <= cy <= r.bottom:
                    hit.append(True)
            return 1

        user32.EnumDisplayMonitors(None, None, MONITORENUMPROC(_cb), None)
        return bool(hit)
    except Exception:
        return True  # 无法检测时默认通过，避免误判


def _is_on_screen(x, y, w, h):
    """按操作系统分别判断窗口中心点是否落在屏幕内（防止换显示器后窗口在屏幕外）。"""
    if sys.platform == "darwin":
        return _is_on_screen_macos(x, y, w, h)
    if sys.platform.startswith("win"):
        return _is_on_screen_windows(x, y, w, h)
    return True


def set_maximized(flag: bool):
    """记录当前窗口最大化状态（Windows 专属；由 launcher 事件回调维护）。"""
    _maximized[0] = bool(flag)


# Windows 最大化状态缓存：由 events.maximized / events.restored 实时维护
_maximized = [False]


def load_window_state():
    """读取上次窗口状态；不存在或异常时返回 None（用默认值）。

    Windows 额外返回 maximized 字段：上次关闭时窗口若处于最大化，
    下次打开直接 maximize() 恢复，忽略坐标校验（最大化窗口必然在屏幕内）。
    """
    p = _state_path()
    try:
        if not p.is_file():
            return None
        d = json.loads(p.read_text(encoding="utf-8"))
        x = int(d.get("x"))
        y = int(d.get("y"))
        w = int(d.get("width"))
        h = int(d.get("height"))
        # 基本合理性校验
        if w < 400 or h < 300:
            return None
        maximized = bool(d.get("maximized", False)) if sys.platform.startswith("win") else False
        # 最大化窗口必然在屏幕内，跳过屏幕外检测
        if not maximized and not _is_on_screen(x, y, w, h):
            return None
        state = {"x": x, "y": y, "width": w, "height": h}
        if sys.platform.startswith("win"):
            state["maximized"] = maximized
        return state
    except Exception:
        return None


def save_window_state(window):
    """保存当前窗口位置、大小及最大化状态（Windows 专属最大化）。

    Windows 下用 _maximized 缓存判断最大化（由 set_maximized 实时维护），
    避免 closing 回调里读 WinForms Form 时 WindowState 已被自动复位成
    Normal 的时机问题。

    关闭时若窗口处于最大化，x/y/width/height 保留「上次非最大化时的值」，
    只新增 maximized=true 字段——因为最大化状态下读取的坐标是屏幕工作区
    坐标，下次打开用这个坐标恢复会出现怪位置。下次非最大化关闭时再刷新
    这四个字段。macOS 路径不存 maximized（系统 NSWindow 自己维护）。
    """
    try:
        # Windows 专属：读缓存的最大化状态，而不是读 WinForms Form
        is_max = _maximized[0] if sys.platform.startswith("win") else False

        prev = load_window_state() or {}
        if is_max and prev.get("maximized"):
            # 还在最大化：保留上次非最大化时的 x/y/w/h
            x = int(prev.get("x", window.x))
            y = int(prev.get("y", window.y))
            w = int(prev.get("width", window.width))
            h = int(prev.get("height", window.height))
        else:
            x = int(window.x)
            y = int(window.y)
            w = int(window.width)
            h = int(window.height)

        d = {"x": x, "y": y, "width": w, "height": h}
        if sys.platform.startswith("win"):
            d["maximized"] = is_max
        _state_path().write_text(
            json.dumps(d, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass  # 保存失败不影响退出
