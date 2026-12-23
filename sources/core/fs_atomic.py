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
"""fs_atomic.py — 磁盘写满安全的原子落盘、暂存与空间预检工具。

目标：任何对象最终要么完整存在，要么完全不存在；磁盘写满（ENOSPC）时不得留下
半截文件、半个目录或无法回收的中间产物。所有暂存目录统一放在 Workspace 下，
与最终目标同卷，保证 os.replace 是原子改名而不是跨卷复制。
"""

from __future__ import annotations

import errno
import os
import shutil
import time
import uuid
from pathlib import Path

from sources.core.paths import BASE

# 统一暂存根目录（与所有业务目标同卷）
STAGING_ROOT = BASE / "Workspace" / ".staging"

_PART_SUFFIX = ".part"

# 空间预检保留量：至少 64MB，且不少于卷容量的 1%，留给目录项/元数据/并发写入
RESERVE_FLOOR = 64 * 1024 * 1024
RESERVE_RATIO = 0.01

# 暂存目录默认保留时长：更旧的目录视为上次进程遗留，可安全清理。
# 与传输任务卡死兜底同为 30 分钟：本机上传/下载/打包正常为秒级到分钟级，
# 进行中的操作会持续刷新目录 mtime，不会误伤。
STAGING_MIN_AGE = 1800.0


class DiskFull(OSError):
    """磁盘空间不足。携带可用空间与所需空间，便于返回可读提示。"""

    def __init__(self, available: int, required: int, message: str | None = None):
        self.available = int(available)
        self.required = int(required)
        if message is None:
            message = (
                f"磁盘空间不足（可用 {format_size(self.available)}，"
                f"需要约 {format_size(self.required)}）"
            )
        super().__init__(errno.ENOSPC, message)


def format_size(num_bytes: int) -> str:
    """把字节数格式化为便于提示的 MB/GB 文本。"""
    value = float(max(0, int(num_bytes)))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024.0
    return f"{value:.1f} TB"


def is_disk_full(exc: BaseException) -> bool:
    """判断异常是否为磁盘写满（兼容 Windows 的 winerror 39/112）。"""
    if isinstance(exc, DiskFull):
        return True
    if not isinstance(exc, OSError):
        return False
    if getattr(exc, "errno", None) == errno.ENOSPC:
        return True
    if getattr(exc, "winerror", None) in (39, 112):
        return True
    edquot = getattr(errno, "EDQUOT", None)
    return edquot is not None and getattr(exc, "errno", None) == edquot


def _existing_dir(path: Path) -> Path:
    """返回 path 或其最近的存在祖先目录，用于 disk_usage。"""
    current = Path(path)
    while not current.exists() and current != current.parent:
        current = current.parent
    return current


def reserve_bytes_for(path: Path) -> int:
    """按目标卷容量计算预检保留量。"""
    try:
        usage = shutil.disk_usage(str(_existing_dir(Path(path))))
    except OSError:
        return RESERVE_FLOOR
    return max(RESERVE_FLOOR, int(usage.total * RESERVE_RATIO))


def ensure_free_space(path: Path, need_bytes: int, reserve_bytes: int | None = None) -> None:
    """在提交前做尽力而为的空间预检；不足时抛 DiskFull。

    预检存在 TOCTOU，不能替代暂存 + 原子提交，只用于减少无谓写入与给出友好提示。
    """
    need = max(0, int(need_bytes))
    if need <= 0:
        return
    try:
        usage = shutil.disk_usage(str(_existing_dir(Path(path))))
    except OSError:
        return
    reserve = reserve_bytes_for(path) if reserve_bytes is None else int(reserve_bytes)
    if usage.free < need + reserve:
        raise DiskFull(usage.free, need + reserve)


def new_op_id() -> str:
    """生成一次操作的唯一暂存标识。"""
    return uuid.uuid4().hex


def staging_dir(op_id: str) -> Path:
    """创建并返回一次操作的暂存目录。"""
    path = STAGING_ROOT / op_id
    path.mkdir(parents=True, exist_ok=True)
    return path


def cleanup_staging(op_id: str) -> None:
    """删除一次操作的暂存目录；失败不抛错（下次启动还会清）。"""
    shutil.rmtree(STAGING_ROOT / op_id, ignore_errors=True)


def sweep_staging(min_age: float = STAGING_MIN_AGE) -> int:
    """清理超龄的暂存目录，返回清理数量。"""
    if not STAGING_ROOT.is_dir():
        return 0
    now = time.time()
    removed = 0
    try:
        entries = list(STAGING_ROOT.iterdir())
    except OSError:
        return 0
    for entry in entries:
        try:
            if not entry.is_dir():
                continue
            if now - entry.stat().st_mtime < min_age:
                continue
            shutil.rmtree(entry, ignore_errors=True)
            removed += 1
        except OSError:
            continue
    return removed


def atomic_write_bytes(path, data: bytes) -> Path:
    """原子写入字节：同目录隐藏临时文件 → fsync → os.replace。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name("." + path.name + _PART_SUFFIX)
    try:
        with open(tmp, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise
    return path


def atomic_write_text(path, text: str, encoding: str = "utf-8") -> Path:
    """原子写入文本：编码后复用 atomic_write_bytes。"""
    return atomic_write_bytes(path, text.encode(encoding))


def commit_staged_file(staged, target) -> Path:
    """把已校验的暂存文件原子改名到目标位置（同卷，不复制数据）。"""
    staged = Path(staged)
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    os.replace(staged, target)
    return target


def swap_file(next_path, live_path, retries: int = 3, delay: float = 0.05) -> Path:
    """用已校验的新文件替换正式文件；Windows 句柄占用时短暂重试。"""
    next_path = Path(next_path)
    live_path = Path(live_path)
    for attempt in range(retries):
        try:
            os.replace(next_path, live_path)
            return live_path
        except PermissionError:
            if attempt >= retries - 1:
                raise
            time.sleep(delay)
    return live_path


def swap_directory(next_dir, live_dir, retries: int = 3, delay: float = 0.05) -> Path:
    """用已完整构建并校验的目录替换正式目录；失败时恢复旧目录。

    先 live → .old，再 next → live，最后删除 .old。任何一步失败都把旧目录
    换回原位，保证不会出现「旧库已删、新库未成」。
    """
    next_dir = Path(next_dir)
    live_dir = Path(live_dir)
    backup = live_dir.with_name(live_dir.name + ".old")
    shutil.rmtree(backup, ignore_errors=True)
    moved_old = False
    try:
        if live_dir.exists():
            os.replace(live_dir, backup)
            moved_old = True
        swap_file(next_dir, live_dir, retries=retries, delay=delay)
    except BaseException:
        if moved_old and backup.exists() and not live_dir.exists():
            os.replace(backup, live_dir)
        raise
    shutil.rmtree(backup, ignore_errors=True)
    return live_dir
