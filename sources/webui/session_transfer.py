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
"""webui.session_transfer — 会话导出 / 导入（zip）核心逻辑。

设计目标（对应 specs/doing/会话导入导出.md）：
- 导出：把一个会话的全部信息（元数据与消息、交互日志、资产目录、外部临时附件）
  打包成 zip；采用「异步任务注册中心 + 后台线程 + 前端轮询进度」模式，与
  api_assets 的资产下载保持一致；逐文件流式写 zip，避免大文件全量读入内存。
- 导入：校验 zip 是否为合法会话包 → 解压到暂存目录 → 以新 sid 还原会话骨架、
  资产、临时附件与日志 → 写入 SQLite 会话库；支持取消与失败回滚。
- 可靠性：所有暂存放在 Workspace/.staging 下（同卷 os.replace 原子提交）；
  导入骨架带 .importing 标记，进程重启后由 reconcile_import_markers 清理。

路径安全：打包与解压均校验相对路径，拒绝绝对路径与 `..`，防止 zip slip。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import threading
import time
import uuid
import zipfile
from pathlib import Path

from sources.core import fs_atomic
from sources.core import memory_store
from sources.core.paths import BASE

from . import sessions as sessions_mod
from . import uploads as uploads_mod

# ============================== 常量 ==============================

SCHEMA_VERSION = 1
# 任务超过 TTL 未被访问即清理（与资产下载保持一致）
TASK_TTL = 300.0
# 卡死任务的统一兜底阈值（导出打包与导入还原共用）：本地流式处理正常为
# 秒级到分钟级，30 分钟已留数十倍冗余；超时视为线程卡死，回收任务与暂存目录。
STUCK_TASK_TTL = 1800.0

_ARC_SESSION = "session.json"
_ARC_LOG = "session_log.jsonl"
_ARC_ASSETS = "assets"
_ARC_SESSION_FILES = "session_files"

# 导入骨架标记：目录内的 .importing 文件表示「该会话正处于导入事务中」
IMPORT_MARKER = ".importing"

# zip 内非文本类后缀（沿用资产下载策略：媒体/归档不压缩，直接 STORED）
_STORED_EXTS = frozenset(
    ".mp4 .mov .mkv .avi .wmv .flv .webm .m4v .mpeg .mpg .ts .wav .mp3 .flac .m4a "
    ".ogg .aac .wma .opus .jpg .jpeg .png .webp .gif .bmp .tiff .tif .psd .heic "
    ".pdf .docx .pptx .xlsx .odt .ods .odp "
    ".zip .7z .rar .bz2 .gz .xz .iso".split()
)

# ============================== 任务注册中心 ==============================

EXPORT_TASKS: dict[str, dict] = {}   # task_id -> 导出任务
IMPORT_TASKS: dict[str, dict] = {}   # task_id -> 导入任务
_TASKS_LOCK = threading.RLock()

_BAD_NAME_CHARS = re.compile(r'[\\/:*?"<>|\x00-\x1f]+')


class _Cancelled(Exception):
    """导入被用户取消。"""


def _app_version() -> str:
    try:
        from sources import __version__ as v  # type: ignore
        return str(v)
    except Exception:
        return ""


def _compression_for(path_like) -> int:
    """按文件后缀选压缩方式：文本 DEFLATED，媒体/归档 STORED。"""
    try:
        ext = Path(str(path_like)).suffix.lower()
    except Exception:
        ext = ""
    return zipfile.ZIP_STORED if ext in _STORED_EXTS else zipfile.ZIP_DEFLATED


def export_zip_name(name: str) -> str:
    """导出文件名：<会话名>_导出_YYYYMMDD_HHMMSS.zip（清洗非法字符）。"""
    safe = _BAD_NAME_CHARS.sub("_", name or "会话").strip().strip(". ")
    safe = (safe or "会话")[:80]
    return f"{safe}_导出_{time.strftime('%Y%m%d_%H%M%S')}.zip"


# ============================== 导出 ==============================

def _iter_files(root: Path):
    """递归列出目录下全部文件（跳过目录本身），按相对路径排序保证稳定。"""
    if not root.is_dir():
        return []
    return [p for p in sorted(root.rglob("*")) if p.is_file()]


def _collect_export_items(sid: str, sess: dict) -> dict:
    """收集导出内容：session.json 字节 + [(zip 内路径, 源文件)] 列表。"""
    payload = {
        "schema_version": SCHEMA_VERSION,
        "session": sess,
        "exported_at": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime()),
        "app_version": _app_version(),
    }
    # 历史对话压缩摘要：作为顶层可选字段携带，不改动 session 自身结构；
    # 旧版本导入时忽略未知字段。
    summary = sessions_mod.get_session_summary(sid)
    if summary:
        payload["summary"] = summary
    # 会话记忆作为可选顶层字段全文携带；全局记忆不随会话包导出。
    try:
        session_memory = memory_store.read_file("session", sid, max_bytes=None)
    except Exception as e:
        print(f"[会话导出] 读取会话记忆失败：{type(e).__name__}: {e}")
        session_memory = ""
    if session_memory:
        payload["session_memory"] = session_memory
    session_bytes = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")

    files = []
    log_path = sessions_mod.SESSION_LOGS_DIR / f"{sid}.jsonl"
    if log_path.is_file():
        files.append((_ARC_LOG, log_path))

    assets_dir_name = str(sess.get("assets_dir") or "")
    if assets_dir_name:
        assets_root = sessions_mod.ASSETS_DIR / assets_dir_name
        for p in _iter_files(assets_root):
            rel = p.relative_to(assets_root).as_posix()
            files.append((f"{_ARC_ASSETS}/{rel}", p))

    session_files_root = uploads_mod.SESSION_FILES_DIR / sid
    for p in _iter_files(session_files_root):
        rel = p.relative_to(session_files_root).as_posix()
        files.append((f"{_ARC_SESSION_FILES}/{rel}", p))

    total = len(session_bytes) + sum(_safe_size(p) for _, p in files)
    return {"session_bytes": session_bytes, "files": files, "total": total}


def _safe_size(p: Path) -> int:
    try:
        return p.stat().st_size
    except OSError:
        return 0


def _tidy_tasks():
    """清理超时任务与残留文件（不在热路径上，每次访问顺带执行）。"""
    now = time.time()
    with _TASKS_LOCK:
        for tid, t in list(EXPORT_TASKS.items()):
            if t.get("status") == "packing":
                # 打包中不按 TTL 清理：大会话打包可能超过 5 分钟，按 created_at
                # 回收会删掉正在写入的暂存目录、任务出注册表，前端轮询拿到 404，
                # 把本来正常的导出误判为失败。卡死打包线程由 STUCK_TASK_TTL 兜底回收。
                if now - t.get("created_at", 0) <= STUCK_TASK_TTL:
                    continue
            else:
                # 终态从打包完成时刻起算下载窗口：打包耗时不会侵占 ready 后的
                # 5 分钟，长打包完成后用户仍有完整时间触发下载。
                if now - (t.get("finished_at") or t.get("created_at", 0)) <= TASK_TTL:
                    continue
            EXPORT_TASKS.pop(tid, None)
            _cleanup_export_staging(tid, t.get("ready_path"))
        for tid, t in list(IMPORT_TASKS.items()):
            status = t.get("status")
            if status in ("done", "error", "cancelled"):
                if now - t.get("finished_at", t.get("created_at", 0)) > TASK_TTL:
                    IMPORT_TASKS.pop(tid, None)
            elif now - t.get("created_at", 0) > STUCK_TASK_TTL:  # 卡死任务兜底，与导出一致
                try:
                    t.get("cancel").set()
                except Exception:
                    pass
                IMPORT_TASKS.pop(tid, None)


def reap_stale_transfers():
    """在会话列表/删除等常规请求路径顺带回收到期传输暂存。

    此前 _tidy_tasks 只在导入/导出接口被访问时执行：用户导出后不再触碰这些接口，
    ready 未下载的导出包会一直躺在 Workspace/.staging（可达数 GB，挤占备份）；
    进程重启后内存任务丢失，则只能等启动时 sweep_staging 的超龄兜底。
    把本函数挂到高频入口后：未重启时导出包超 TASK_TTL 即可回收；
    已重启的孤儿暂存按目录年龄由 sweep_staging 回收。任何清理失败不影响主流程。
    """
    try:
        _tidy_tasks()
    except Exception:
        pass
    try:
        fs_atomic.sweep_staging()
    except Exception:
        pass


def _cleanup_export_staging(task_id: str, ready_path=None):
    if ready_path:
        try:
            os.remove(ready_path)
        except OSError:
            pass
    shutil.rmtree(fs_atomic.STAGING_ROOT / task_id, ignore_errors=True)


def start_export(sid: str) -> dict:
    """启动导出任务，立即返回 task_id。"""
    _tidy_tasks()
    sess = sessions_mod.get_session(sid)
    if sess is None:
        return {"ok": False, "error": "会话不存在"}
    with _TASKS_LOCK:
        for t in EXPORT_TASKS.values():
            if t.get("sid") == sid and t.get("status") == "packing":
                return {"ok": False, "error": "正在导出中，请稍候"}
    items = _collect_export_items(sid, sess)
    try:
        fs_atomic.ensure_free_space(BASE / "Workspace", items["total"])
    except fs_atomic.DiskFull as exc:
        return {"ok": False, "code": "disk_full",
                "error": f"磁盘空间不足，无法导出会话（{exc}）"}

    task_id = fs_atomic.new_op_id()
    task = {
        "sid": sid,
        "status": "packing",
        "total_bytes": max(items["total"], 1),
        "packed_bytes": 0,
        "created_at": time.time(),
        "finished_at": None,
        "ready_path": None,
        "dl_name": export_zip_name(sess.get("name") or "会话"),
        "error": None,
    }
    with _TASKS_LOCK:
        EXPORT_TASKS[task_id] = task
    threading.Thread(
        target=_pack_export, args=(task_id, items),
        name="session-export", daemon=True,
    ).start()
    return {"ok": True, "task_id": task_id,
            "total_bytes": items["total"], "dl_name": task["dl_name"]}


def _pack_export(task_id: str, items: dict):
    """后台线程：逐文件流式写入临时 zip，实时更新进度。"""
    task = EXPORT_TASKS.get(task_id)
    if task is None:
        return
    staging = fs_atomic.staging_dir(task_id)
    part = staging / "export.zip.part"
    final = staging / "export.zip"
    packed = 0
    try:
        with zipfile.ZipFile(part, "w", allowZip64=True) as zf:
            data = items["session_bytes"]
            zi = zipfile.ZipInfo(_ARC_SESSION)
            zi.compress_type = zipfile.ZIP_DEFLATED
            zf.writestr(zi, data)
            packed += len(data)
            task["packed_bytes"] = packed
            for arc, src in items["files"]:
                zi = zipfile.ZipInfo(arc)
                zi.compress_type = _compression_for(src)
                with zf.open(zi, "w", force_zip64=True) as dst, open(src, "rb") as fh:
                    while True:
                        chunk = fh.read(1024 * 1024)
                        if not chunk:
                            break
                        dst.write(chunk)
                        packed += len(chunk)
                        task["packed_bytes"] = packed
        try:
            with open(part, "rb+") as f:
                os.fsync(f.fileno())
        except OSError:
            pass
        os.replace(part, final)
        task["ready_path"] = str(final)
        task["packed_bytes"] = task["total_bytes"]
        task["status"] = "ready"
        task["finished_at"] = time.time()
    except Exception as e:
        task["status"] = "error"
        task["error"] = f"{type(e).__name__}: {e}"
        task["finished_at"] = time.time()
        _cleanup_export_staging(task_id, str(part))


def export_status(task_id: str):
    """查询导出进度；任务不存在返回 None。"""
    _tidy_tasks()
    task = EXPORT_TASKS.get(task_id)
    if task is None:
        return None
    total = max(int(task.get("total_bytes") or 1), 1)
    return {
        "status": task.get("status"),
        "pct": int(int(task.get("packed_bytes") or 0) * 100 / total),
        "packed_bytes": task.get("packed_bytes", 0),
        "total_bytes": task.get("total_bytes", 0),
        "dl_name": task.get("dl_name"),
        "error": task.get("error"),
    }


def take_export_task(task_id: str):
    """取出 ready 的导出任务并移出注册表；未 ready 时返回状态信息。"""
    with _TASKS_LOCK:
        task = EXPORT_TASKS.get(task_id)
        if task is None:
            return None
        if task.get("status") != "ready" or not task.get("ready_path"):
            return {"status": task.get("status"), "error": task.get("error")}
        EXPORT_TASKS.pop(task_id, None)
        return task


def cleanup_export_path(task_id: str, ready_path=None):
    """下发完成后清理临时 zip 与暂存目录。"""
    _cleanup_export_staging(task_id, ready_path)


# ============================== 导入：校验 ==============================

def _safe_arc_parts(name: str):
    """把 zip 条目名拆成安全路径段；绝对路径 / `..` / 空段返回 None。"""
    norm = str(name or "").replace("\\", "/")
    if not norm or norm.startswith("/") or re.match(r"^[A-Za-z]:", norm):
        return None
    parts = [p for p in norm.split("/") if p]
    if not parts or any(p in (".", "..") or "\x00" in p for p in parts):
        return None
    return parts


def validate_zip(path) -> tuple[dict | None, str | None]:
    """校验是否为合法会话导出包，返回 (meta, 错误文案)。"""
    try:
        zf = zipfile.ZipFile(path)
    except (zipfile.BadZipFile, OSError):
        return None, "所选文件不是有效的压缩包"
    try:
        infos = zf.infolist()
        names = {i.filename.replace("\\", "/") for i in infos}
        if _ARC_SESSION not in names:
            return None, "所选文件不是有效的会话导出包"
        # 路径安全：任何条目都不允许绝对路径或 `..`
        for info in infos:
            if info.is_dir():
                continue
            if _safe_arc_parts(info.filename) is None:
                return None, "会话包包含非法路径，已拒绝导入"
        try:
            raw = zf.read(_ARC_SESSION)
            payload = json.loads(raw.decode("utf-8"))
        except Exception:
            return None, "会话包格式损坏，无法读取"
        if not isinstance(payload, dict):
            return None, "会话包格式损坏，无法读取"
        version = payload.get("schema_version")
        session_data = payload.get("session")
        if not isinstance(version, int) or not isinstance(session_data, dict) \
                or not isinstance(session_data.get("name"), str):
            return None, "会话包格式损坏，无法读取"
        if version > SCHEMA_VERSION:
            return None, f"该会话导出包版本过高（v{version}），请升级应用后重试"
        if version < 1:
            return None, "会话包格式损坏，无法读取"
        total = sum(i.file_size for i in infos if not i.is_dir())
        summary = payload.get("summary")
        return {
            "version": version,
            "session": session_data,
            "name": session_data.get("name") or "导入会话",
            "total": max(total, 1),
            "summary": summary if isinstance(summary, dict) else None,
            "session_memory": payload.get("session_memory"),
        }, None
    finally:
        try:
            zf.close()
        except Exception:
            pass


def is_name_importing(name: str) -> bool:
    """是否有同名会话正在导入（用于删除交叉检查与重复导入防护）。"""
    target = (name or "").strip()
    if not target:
        return False
    with _TASKS_LOCK:
        return any(
            t.get("target_name") == target and t.get("status") == "importing"
            for t in IMPORT_TASKS.values()
        )


# ============================== 导入：执行 ==============================

def start_import(staged_path) -> dict:
    """校验并启动导入任务；staged_path 为流式上传落盘的 zip 路径。"""
    _tidy_tasks()
    meta, err = validate_zip(staged_path)
    if err:
        return {"ok": False, "error": err}
    name = meta["name"]
    with _TASKS_LOCK:
        for t in IMPORT_TASKS.values():
            if t.get("target_name") == name and t.get("status") == "importing":
                return {"ok": False, "error": "该会话正在导入中，请稍候"}

    task_id = fs_atomic.new_op_id()
    staging = fs_atomic.staging_dir(task_id)
    zip_path = staging / "import.zip"
    try:
        os.replace(str(staged_path), str(zip_path))
    except OSError:
        # 跨卷回退：复制后删除源
        try:
            shutil.copyfile(str(staged_path), str(zip_path))
            os.remove(str(staged_path))
        except OSError as exc:
            shutil.rmtree(staging, ignore_errors=True)
            return {"ok": False, "error": f"保存导入文件失败：{exc}"}

    try:
        fs_atomic.ensure_free_space(BASE / "Workspace", meta["total"])
    except fs_atomic.DiskFull as exc:
        shutil.rmtree(staging, ignore_errors=True)
        return {"ok": False, "code": "disk_full",
                "error": f"磁盘空间不足，无法导入会话（{exc}）"}

    task = {
        "target_name": name,
        "status": "importing",
        "pct": 0,
        "created_at": time.time(),
        "finished_at": None,
        "error": None,
        "session_id": None,
        "cancel": threading.Event(),
    }
    with _TASKS_LOCK:
        IMPORT_TASKS[task_id] = task
    threading.Thread(
        target=_run_import, args=(task_id, meta, zip_path, staging),
        name="session-import", daemon=True,
    ).start()
    return {"ok": True, "task_id": task_id, "target_name": name}


def import_status(task_id: str):
    _tidy_tasks()
    task = IMPORT_TASKS.get(task_id)
    if task is None:
        return None
    status = task.get("status")
    pct = int(task.get("pct") or 0)
    if status == "importing":
        phase = "unpacking" if pct < 25 else "restoring"
    elif status == "done":
        phase = "done"
    else:
        phase = status
    return {
        "status": status,
        "phase": phase,
        "pct": pct,
        "target_name": task.get("target_name"),
        "session_id": task.get("session_id"),
        "error": task.get("error"),
    }


def cancel_import(task_id: str) -> dict:
    with _TASKS_LOCK:
        task = IMPORT_TASKS.get(task_id)
        if task is None:
            return {"ok": False, "error": "任务不存在或已结束"}
        if task.get("status") != "importing":
            return {"ok": False, "error": "任务已结束"}
        task["cancel"].set()
    return {"ok": True}


def _extract_entry(zf: zipfile.ZipFile, info: zipfile.ZipInfo, target: Path, cancel):
    """把单个条目流式解压到 target（临时文件 + fsync + 原子替换）。"""
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name("." + target.name + ".part")
    try:
        with zf.open(info) as src, open(tmp, "wb") as dst:
            while True:
                if cancel.is_set():
                    raise _Cancelled()
                chunk = src.read(1024 * 1024)
                if not chunk:
                    break
                dst.write(chunk)
            dst.flush()
            os.fsync(dst.fileno())
        os.replace(tmp, target)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


def _extract_zip(zip_path: Path, dest: Path, cancel, task) -> None:
    """解压会话包到 dest，仅提取已知条目；进度映射到 0~25%。"""
    with zipfile.ZipFile(zip_path) as zf:
        infos = [i for i in zf.infolist() if not i.is_dir()]
        total = max(sum(i.file_size for i in infos), 1)
        done = 0
        for info in infos:
            if cancel.is_set():
                raise _Cancelled()
            parts = _safe_arc_parts(info.filename)
            if parts is None:
                raise ValueError("会话包包含非法路径")
            top = parts[0]
            target = None
            if top in (_ARC_ASSETS, _ARC_SESSION_FILES) and len(parts) >= 2:
                target = dest.joinpath(*parts)
            elif top == _ARC_LOG and len(parts) == 1:
                target = dest / _ARC_LOG
            elif top == _ARC_SESSION:
                pass  # session.json 只读校验，不落盘
            if target is not None:
                _extract_entry(zf, info, target, cancel)
            done += info.file_size
            task["pct"] = int(25 * done / total)
        task["pct"] = 25


def _copy_file_atomic(src: Path, dst: Path, cancel=None):
    """流式复制单文件，临时文件 + fsync + os.replace 原子落盘。"""
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name("." + dst.name + ".part")
    try:
        with open(src, "rb") as s, open(tmp, "wb") as d:
            while True:
                if cancel is not None and cancel.is_set():
                    raise _Cancelled()
                chunk = s.read(1024 * 1024)
                if not chunk:
                    break
                d.write(chunk)
            d.flush()
            os.fsync(d.fileno())
        os.replace(tmp, dst)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


def _copy_tree(src_root: Path, dst_root: Path, cancel, task,
               base: float, span: float) -> int:
    """把 src_root 下全部文件复制到 dst_root，进度映射到 base~base+span。"""
    files = _iter_files(src_root)
    if not files:
        return 0
    total = max(sum(_safe_size(p) for p in files), 1)
    done = 0
    for p in files:
        if cancel.is_set():
            raise _Cancelled()
        rel = p.relative_to(src_root)
        _copy_file_atomic(p, dst_root / rel, cancel)
        done += _safe_size(p)
        task["pct"] = int(base + span * done / total)
    return len(files)


def _count_files(root: Path, skip_marker: bool = False) -> int:
    """统计目录内文件数；skip_marker 时忽略导入事务标记本身。"""
    return sum(1 for p in _iter_files(root)
               if not (skip_marker and p.name == IMPORT_MARKER))


def _replace_strings(obj, old: str, new: str):
    """递归替换会话数据中出现的旧 sid（路径/引用里的 sid 不能沿用）。"""
    if isinstance(obj, dict):
        return {k: _replace_strings(v, old, new) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_replace_strings(v, old, new) for v in obj]
    if isinstance(obj, str):
        return obj.replace(old, new)
    return obj


def _build_session(session_data: dict, new_sid: str, assets_dir: str, old_sid: str) -> dict:
    """以解压出的原始会话数据构造新会话记录（新 sid / 新资产目录）。"""
    data = json.loads(json.dumps(session_data))
    if old_sid and old_sid != new_sid:
        data = _replace_strings(data, old_sid, new_sid)
    data["id"] = new_sid
    data["assets_dir"] = assets_dir
    return data


def _restore_summary(summary, sid: str, session: dict) -> bool:
    """导入时校验并复用包内摘要；任一条件不满足则整份忽略（不报错）。

    校验：covered_rounds == len(covered_user_mids)，且该 mid 序列仍是还原后
    消息中 user mid 的前缀（导入保留原 mid、只替换 sid）。
    """
    if not isinstance(summary, dict):
        return False
    text = str(summary.get("summary") or "").strip()
    mids = summary.get("covered_user_mids")
    if not text or not isinstance(mids, list) or not mids:
        return False
    try:
        covered = int(summary.get("covered_rounds") or 0)
    except (TypeError, ValueError):
        return False
    if covered != len(mids) or covered <= 0:
        return False
    restored = [str(m.get("mid")) for m in (session.get("messages") or [])
                if isinstance(m, dict) and m.get("role") == "user"
                and m.get("mid") is not None]
    if len(mids) > len(restored):
        return False
    for idx, mid in enumerate(mids):
        if str(mid) != restored[idx]:
            return False
    try:
        return sessions_mod.save_session_summary(sid, {
            "summary": text,
            "covered_rounds": covered,
            "covered_user_mids": mids,
            "watermark_mid": summary.get("watermark_mid") or 0,
            "source_chars": summary.get("source_chars") or 0,
            "summary_chars": summary.get("summary_chars") or len(text),
            "model": summary.get("model") or "",
            "updated_at": summary.get("updated_at") or "",
        })
    except Exception as e:
        print(f"[会话导入] 复用摘要失败：{type(e).__name__}: {e}")
        return False


def _rollback_import(new_sid: str, assets_dir: str, added: bool):
    """回滚一次未完成的导入：删记录、资产目录、SessionFiles 与日志。"""
    if added:
        try:
            sessions_mod.remove_session_record(new_sid)
        except Exception:
            pass
    if assets_dir:
        shutil.rmtree(sessions_mod.ASSETS_DIR / assets_dir, ignore_errors=True)
    shutil.rmtree(uploads_mod.SESSION_FILES_DIR / new_sid, ignore_errors=True)
    try:
        (sessions_mod.SESSION_LOGS_DIR / f"{new_sid}.jsonl").unlink(missing_ok=True)
    except OSError:
        pass


def _run_import(task_id: str, meta: dict, zip_path: Path, staging: Path):
    """后台线程：解压 → 还原骨架/资产/临时附件/日志 → 写入会话库。"""
    task = IMPORT_TASKS.get(task_id)
    if task is None:
        return
    cancel = task["cancel"]
    new_sid = uuid.uuid4().hex
    assets_dir = ""
    added = False
    try:
        extract_dir = staging / "extract"
        extract_dir.mkdir(parents=True, exist_ok=True)
        _extract_zip(zip_path, extract_dir, cancel, task)
        if cancel.is_set():
            raise _Cancelled()

        session_data = meta["session"]
        name = (session_data.get("name") or "导入会话").strip() or "导入会话"
        assets_path = sessions_mod._unique_assets_dir(name)
        assets_path.mkdir(parents=True, exist_ok=True)
        assets_dir = assets_path.name
        uploads_mod.session_ext_dir(new_sid)

        # 导入事务标记：进程若在此后被杀死，启动对账据此清理半拉子会话
        marker = assets_path / IMPORT_MARKER
        marker.write_text(json.dumps({"sid": new_sid, "assets_dir": assets_dir},
                                     ensure_ascii=False), encoding="utf-8")

        old_sid = str(session_data.get("id") or "")
        restored = _build_session(session_data, new_sid, assets_dir, old_sid)
        task["pct"] = 30

        _copy_tree(extract_dir / _ARC_ASSETS, assets_path, cancel, task, 30, 35)
        _copy_tree(extract_dir / _ARC_SESSION_FILES,
                   uploads_mod.SESSION_FILES_DIR / new_sid, cancel, task, 65, 25)

        log_src = extract_dir / _ARC_LOG
        if log_src.is_file():
            log_dst = sessions_mod.SESSION_LOGS_DIR / f"{new_sid}.jsonl"
            sessions_mod.SESSION_LOGS_DIR.mkdir(parents=True, exist_ok=True)
            _copy_file_atomic(log_src, log_dst, cancel)
        task["pct"] = 95
        if cancel.is_set():
            raise _Cancelled()

        # 完整性校验：文件数量与解压结果一致
        a_src = _count_files(extract_dir / _ARC_ASSETS)
        a_dst = _count_files(assets_path, skip_marker=True)
        s_src = _count_files(extract_dir / _ARC_SESSION_FILES)
        s_dst = _count_files(uploads_mod.SESSION_FILES_DIR / new_sid)
        if a_src != a_dst or s_src != s_dst:
            raise ValueError("会话文件还原不完整")

        sessions_mod.add_imported_session(restored)
        added = True
        # 会话记忆按新 sid 原样还原，不做格式整理；旧包或非法字段静默忽略。
        session_memory = meta.get("session_memory")
        if isinstance(session_memory, str) and session_memory:
            memory_store.write_text("session", session_memory, new_sid)
        # 包内摘要：校验通过则直接复用（下一轮不触发压缩），否则静默忽略
        _restore_summary(meta.get("summary"), new_sid, restored)
        try:
            marker.unlink(missing_ok=True)
        except OSError:
            pass
        task["session_id"] = new_sid
        task["pct"] = 100
        task["status"] = "done"
        task["finished_at"] = time.time()
        shutil.rmtree(staging, ignore_errors=True)
    except _Cancelled:
        _rollback_import(new_sid, assets_dir, added)
        task["status"] = "cancelled"
        task["finished_at"] = time.time()
        shutil.rmtree(staging, ignore_errors=True)
    except Exception as e:
        _rollback_import(new_sid, assets_dir, added)
        task["status"] = "error"
        task["error"] = f"{type(e).__name__}: {e}"
        task["finished_at"] = time.time()
        shutil.rmtree(staging, ignore_errors=True)


# ============================== 启动对账 ==============================

def reconcile_import_markers() -> int:
    """清理进程重启后遗留的 `.importing` 导入骨架。

    - 标记里的 sid 已在会话库：说明元数据已写、文件未还原完，
      删除该会话记录、资产目录、SessionFiles 与日志；
    - sid 不在会话库：直接删除骨架目录即可。
    """
    assets_root = sessions_mod.ASSETS_DIR
    if not assets_root.is_dir():
        return 0
    removed = 0
    try:
        entries = list(assets_root.iterdir())
    except OSError:
        return 0
    for d in entries:
        if not d.is_dir():
            continue
        marker = d / IMPORT_MARKER
        if not marker.is_file():
            continue
        sid = ""
        try:
            info = json.loads(marker.read_text(encoding="utf-8"))
            sid = str(info.get("sid") or "")
        except Exception:
            sid = ""
        if sid and sessions_mod.session_exists(sid):
            try:
                sessions_mod.remove_session_record(sid)
            except Exception:
                pass
        if sid:
            memory_store.delete_session(sid)
            shutil.rmtree(uploads_mod.SESSION_FILES_DIR / sid, ignore_errors=True)
            try:
                (sessions_mod.SESSION_LOGS_DIR / f"{sid}.jsonl").unlink(missing_ok=True)
            except OSError:
                pass
        shutil.rmtree(d, ignore_errors=True)
        removed += 1
    return removed
