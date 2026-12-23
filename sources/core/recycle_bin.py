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
"""资产移动到系统回收站（Windows / macOS）。

桌面端删除资产时优先移动到系统回收站，给用户一次误删找回的机会。本模块只负责
「判定机制是否可用」与「把目标移入回收站」，不负责降级策略（是否改为直接删除
由调用方决定）。

错误分两类，调用方据此决定后续动作：

- ``TrashUnavailable``：机制级不可用（平台不支持、依赖缺失、卷类型不支持、
  系统级权限/不支持错误），应由前端弹一次降级确认框；
- ``TrashFailed``：单个目标自身原因（被占用、共享冲突、路径过长、无法识别的
  其它异常），按普通失败处理，不诱导用户永久删除。

实现采用 Send2Trash（纯 Python，Windows 走原生 IFileOperation / SHFileOperation，
macOS 走原生废纸篓调用），无需 pywin32 / pyobjc 额外原生依赖。
"""

from __future__ import annotations

import errno
import os
import sys

try:  # 依赖缺失也要能导入本模块，由 check_trash_available 统一报不可用
    from send2trash import send2trash as _send2trash
    from send2trash.exceptions import TrashPermissionError
except Exception:  # pragma: no cover - 依赖缺失分支
    _send2trash = None

    class TrashPermissionError(Exception):
        """依赖缺失时的占位异常：任何真实异常都不会被误判为权限错误。"""


class TrashUnavailable(Exception):
    """回收站机制不可用（平台 / 依赖 / 卷类型 / 系统级权限）。"""


class TrashFailed(Exception):
    """单个目标无法移入回收站（占用、路径过长等），按普通失败处理。"""


# Windows GetDriveTypeW 返回值：只有本地固定磁盘允许移入回收站。
_DRIVE_FIXED = 3

# Windows 下判定为「机制级不可用」的错误码：ERROR_ACCESS_DENIED(5)、
# ERROR_NOT_SUPPORTED(50)、ERROR_WRITE_PROTECT(19)。
_WIN_UNAVAILABLE_ERRORS = frozenset({5, 19, 50})

# POSIX 下判定为「机制级不可用」的 errno：权限不足与不支持 / 只读卷。
_ERRNO_UNAVAILABLE = frozenset({
    errno.EACCES,
    errno.EPERM,
    errno.EROFS,
    errno.ENOTSUP,
    getattr(errno, "EOPNOTSUPP", errno.ENOTSUP),
})


def _platform() -> str:
    """当前平台标识（独立成函数便于测试替换）。"""
    return sys.platform


def _windows_drive_type(path) -> int | None:
    """返回 Windows 目标所在卷的类型；UNC / 无盘符路径返回 None。"""
    import ctypes

    drive = os.path.splitdrive(os.path.abspath(str(path)))[0]
    if not drive or drive.startswith(("\\\\", "//")):
        return None
    root = drive + "\\"
    return int(ctypes.windll.kernel32.GetDriveTypeW(root))


def _check_windows_volume(path) -> None:
    try:
        drive_type = _windows_drive_type(path)
    except Exception:
        # 无法识别卷类型时保守判定不可用，避免静默永久删除
        raise TrashUnavailable(
            "该位置不是本地固定磁盘，Windows 回收站不可用")
    if drive_type != _DRIVE_FIXED:
        raise TrashUnavailable(
            "该位置不是本地固定磁盘，Windows 回收站不可用")


def check_trash_available(path) -> None:
    """在调用系统删除 API 之前做机制级预检，不可用抛 TrashUnavailable。"""
    if _send2trash is None:
        raise TrashUnavailable("回收站组件不可用")
    platform = _platform()
    if platform == "darwin":
        return
    if platform.startswith("win"):
        _check_windows_volume(path)
        return
    raise TrashUnavailable("当前系统不支持回收站")


def _classify_error(exc: Exception) -> Exception:
    """把移入失败的异常分类为 TrashUnavailable 或 TrashFailed。"""
    if isinstance(exc, TrashPermissionError):
        return TrashUnavailable("没有权限移动到系统回收站")
    winerror = getattr(exc, "winerror", None)
    if winerror in _WIN_UNAVAILABLE_ERRORS:
        if winerror == 19:
            return TrashUnavailable("该位置为只读，无法移动到回收站")
        return TrashUnavailable("系统限制，无法移动到系统回收站")
    if getattr(exc, "errno", None) in _ERRNO_UNAVAILABLE:
        if getattr(exc, "errno", None) == errno.EROFS:
            return TrashUnavailable("该位置为只读，无法移动到回收站")
        return TrashUnavailable("系统限制，无法移动到系统回收站")
    # 保守归类：无法识别的异常按单项失败处理，不弹降级框引导永久删除
    return TrashFailed(f"移动失败：{exc}")


def move_to_trash(path) -> None:
    """把文件 / 目录移动到系统回收站。

    预检不可用抛 ``TrashUnavailable``；单项失败抛 ``TrashFailed``。
    异常抛出后先复核目标是否仍存在：若目标已不存在（如被外部进程删除），
    按成功处理（不抛异常）。
    """
    check_trash_available(path)
    target = str(path)
    try:
        _send2trash(target)
    except Exception as exc:
        # 目标已不存在：视为成功，交给调用方返回最新资产树
        if not os.path.exists(target):
            return
        raise _classify_error(exc) from exc
    # 防御性复核：调用返回但目标仍在原位置，说明并未真正移入回收站，
    # 按单项失败处理，避免界面显示已删除而文件仍存在
    if os.path.exists(target):
        raise TrashFailed("目标仍保留在原位置，未能移入回收站")
