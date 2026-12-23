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
"""长期记忆文件存储：路径、骨架、宽容读取与原子写入。"""

from __future__ import annotations

import logging
import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path

from sources.core.paths import BASE

logger = logging.getLogger(__name__)

MEMORY_DIR = BASE / "Workspace" / "Memory"
SESSION_MEMORY_DIR = MEMORY_DIR / "sessions"
MEMORY_FILE_MAX_BYTES = 256 * 1024
SECTION_NAMES = ("用户偏好与反馈", "项目背景与决策", "环境与工具事实", "其他")

_SID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_UNSET = object()


@dataclass
class MemorySnapshot:
    text: str
    mtime_ns: int | None
    exists: bool
    size: int


def memory_path(scope: str, sid: str | None = None) -> Path:
    if scope == "global":
        return MEMORY_DIR / "global.md"
    if scope != "session":
        raise ValueError(f"未知记忆作用域：{scope}")
    if not isinstance(sid, str) or not _SID_RE.fullmatch(sid) or sid == "__nosession__":
        raise ValueError("非法会话 ID")
    return SESSION_MEMORY_DIR / f"{sid}.md"


def skeleton(scope: str = "session") -> str:
    if scope not in ("session", "global"):
        raise ValueError(f"未知记忆作用域：{scope}")
    title = "会话记忆" if scope == "session" else "全局记忆"
    parts = [f"# {title}"]
    parts.extend(f"## {name}" for name in SECTION_NAMES)
    return "\n\n".join(parts) + "\n"


def ensure_file(scope: str, sid: str | None = None) -> Path:
    path = memory_path(scope, sid)
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        write_text(scope, skeleton(scope), sid)
    return path


def snapshot(scope: str, sid: str | None = None,
             max_bytes: int | None = MEMORY_FILE_MAX_BYTES) -> MemorySnapshot:
    path = memory_path(scope, sid)
    try:
        with path.open("rb") as handle:
            size = path.stat().st_size
            limited = max_bytes is not None and size > max_bytes
            data = handle.read(max(0, max_bytes) if limited else None)
            stat = path.stat()
        if limited:
            logger.warning("记忆文件超过读取上限，仅读取前 %s 字节：%s", max_bytes, path)
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            logger.warning("记忆文件含非 UTF-8 字节，已用替换字符解码：%s", path)
            text = data.decode("utf-8", errors="replace")
        return MemorySnapshot(
            text=text,
            mtime_ns=stat.st_mtime_ns,
            exists=True,
            size=size,
        )
    except FileNotFoundError:
        return MemorySnapshot("", None, False, 0)


def read_file(scope: str, sid: str | None = None,
              max_bytes: int | None = MEMORY_FILE_MAX_BYTES) -> str:
    return snapshot(scope, sid, max_bytes).text


def _mtime_matches(path: Path, expected) -> bool:
    try:
        current = path.stat().st_mtime_ns
    except FileNotFoundError:
        return expected is None
    return expected is not None and current == expected


def write_text(scope: str, text: str, sid: str | None = None,
               expected_mtime_ns=_UNSET) -> bool:
    path = memory_path(scope, sid)
    path.parent.mkdir(parents=True, exist_ok=True)
    # 省略参数 = 不校验；显式 None = 要求文件仍不存在，保护新建时的并发写入。
    if expected_mtime_ns is not _UNSET and not _mtime_matches(path, expected_mtime_ns):
        return False

    data = str(text).encode("utf-8")
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        if expected_mtime_ns is not _UNSET and not _mtime_matches(path, expected_mtime_ns):
            return False
        os.replace(tmp_name, path)
        return True
    finally:
        try:
            os.unlink(tmp_name)
        except FileNotFoundError:
            pass


def clear_session(sid: str) -> Path:
    write_text("session", "", sid)
    return memory_path("session", sid)


def delete_session(sid: str) -> None:
    try:
        memory_path("session", sid).unlink()
    except FileNotFoundError:
        pass


def parse_entries(text: str) -> list[str]:
    entries: list[str] = []
    in_fence = False
    for line in str(text or "").splitlines():
        if line.lstrip().startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence or not line.startswith("- "):
            continue
        entry = line[2:].strip()
        if entry:
            entries.append(entry)
    return entries
