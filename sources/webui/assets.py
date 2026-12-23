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
"""webui.assets — 会话资产目录：读取、安全路径解析、文件树、索引状态。"""

import errno
import os
import shutil
from pathlib import Path

from pypinyin import lazy_pinyin

from sources.core import fs_atomic
from sources.core import vector_store
from sources.kb import build_index_db
from sources.docproc import doc_deleter
from sources.docproc import doc_rebuilder
from sources.mediaops.naming import natural_key

from .sessions import ASSETS_DIR, assets_dir_lock, get_session_assets_dir

# ============================== 文件资产目录 ==============================

def _assets_root(sid: str) -> Path | None:
    """返回会话的资产目录根路径，不存在则创建；会话无资产目录时返回 None。

    与改名为同一把锁：改名窗口内不得按旧目录名建目录，否则改名后会残留空目录。
    """
    with assets_dir_lock():
        dir_name = get_session_assets_dir(sid)
        if not dir_name:
            return None
        root = ASSETS_DIR / dir_name
        root.mkdir(parents=True, exist_ok=True)
        return root


def _safe_assets_path(root: Path, rel: str) -> Path | None:
    """将相对路径解析为根目录内的安全绝对路径，越界返回 None。"""
    rel = (rel or "").strip().strip('/')
    if not rel:
        return root
    target = (root / rel).resolve()
    try:
        target.relative_to(root.resolve())
    except ValueError:
        return None
    return target


def _pinyin_natural_key(name: str):
    """中文按拼音、数字按数值生成排序键，其他字符原样保留。"""
    text = "".join(lazy_pinyin(str(name or ""), errors=lambda chars: list(chars)))
    return natural_key(text)


def _tree_sort_key(entry: Path):
    """文件树排序键：目录在前，同类按中文拼音与数字自然序比较文件名。

    文件先比主名再比扩展名，保证「调色.png」排在其编号副本「调色2.png」之前，
    且「调色2」排在「调色10」之前。拼音相同的名称再以原名兜底，保证顺序稳定。
    """
    fallback = (entry.name.casefold(), entry.name)
    if entry.is_dir():
        return (0, _pinyin_natural_key(entry.name), (), *fallback)
    return (1, _pinyin_natural_key(entry.stem), _pinyin_natural_key(entry.suffix), *fallback)


def _build_tree(path: Path) -> list:
    """递归构建文件树（目录优先、按文件名自然排序、跳过隐藏文件）。"""
    result = []
    try:
        for entry in sorted(path.iterdir(), key=_tree_sort_key):
            if entry.name.startswith('.'):
                continue
            if entry.is_dir():
                result.append({"name": entry.name, "type": "dir", "children": _build_tree(entry)})
            else:
                result.append({"name": entry.name, "type": "file"})
    except (PermissionError, OSError):
        pass
    return result


# ============================== 资产复制（Option/Ctrl+拖拽） ==============================

_COPY_SUFFIX = " 副本"


def _copy_unique_dest(dest_dir: Path, name: str, is_dir: bool) -> Path:
    """在 dest_dir 下为 name 生成「原名 副本」形式且不冲突的目标路径。

    - 文件：副本标识插在扩展名前（a.md → a 副本.md）；无扩展名文件直接追加；
    - 目录：名字整体追加（目录名里的点不视为扩展名，v1.2 → v1.2 副本）；
    - 已存在时递增：a 副本 2.md、a 副本 3.md……
    """
    if is_dir:
        first = dest_dir / f"{name}{_COPY_SUFFIX}"
        if not first.exists():
            return first
        i = 2
        while True:
            cand = dest_dir / f"{name}{_COPY_SUFFIX} {i}"
            if not cand.exists():
                return cand
            i += 1
    p = Path(name)
    first = dest_dir / f"{p.stem}{_COPY_SUFFIX}{p.suffix}"
    if not first.exists():
        return first
    i = 2
    while True:
        cand = dest_dir / f"{p.stem}{_COPY_SUFFIX} {i}{p.suffix}"
        if not cand.exists():
            return cand
        i += 1


def copy_asset_paths(root: Path, rel_paths, target_rel: str):
    """把一组资产文件/目录复制到 target_rel 目录（空串=资产根）。

    命名规则（对齐 Finder/资源管理器的拖拽复制）：
      - 释放到源所在的同一目录：每个副本在扩展名前加「 副本」；
      - 释放到不同目录：保留原名直接复制；目标已存在同名项时退化为「 副本」
        命名，绝不覆盖已有文件；
      - 目录复制为递归深拷贝，禁止复制到自身子目录。

    返回 (created_rel_posix_list, errors_list)。
    """
    created, errors = [], []
    root = root.resolve()
    dest_dir = _safe_assets_path(root, target_rel or "")
    if dest_dir is None or not dest_dir.exists() or not dest_dir.is_dir():
        return created, ["目标目录不存在"]
    for raw in rel_paths:
        rel = raw.strip().strip('/') if isinstance(raw, str) else ""
        src = _safe_assets_path(root, rel)
        if src is None or not src.exists():
            errors.append(f"{raw}: 不存在")
            continue
        if src == root:
            errors.append("不能复制根目录")
            continue
        is_dir = src.is_dir()
        same_dir = src.parent.resolve() == dest_dir.resolve()
        # 跨目录时禁止把目录复制进自身子目录（同目录复制生成的是同级「副本」目录，不受影响）
        if not same_dir and is_dir:
            try:
                dest_dir.resolve().relative_to(src.resolve())
                errors.append(f"{rel}: 不能复制到自身子目录")
                continue
            except ValueError:
                pass
        if same_dir:
            dest = _copy_unique_dest(dest_dir, src.name, is_dir)
        else:
            dest = dest_dir / src.name
            if dest.exists():
                dest = _copy_unique_dest(dest_dir, src.name, is_dir)
        try:
            # 先在与目标同卷的暂存区完成完整复制，再原子改名到目标；磁盘写满时
            # 目标位置不会出现半个目录/半截文件。
            dest.parent.mkdir(parents=True, exist_ok=True)
            op_id = fs_atomic.new_op_id()
            staging = dest.parent / f".staging-{op_id}"
            staging.mkdir(parents=True, exist_ok=True)
            staged = staging / ("tree" if is_dir else "file")
            try:
                if is_dir:
                    shutil.copytree(src, staged)
                else:
                    shutil.copy2(src, staged)
                os.replace(staged, dest)
            finally:
                shutil.rmtree(staging, ignore_errors=True)
            created.append(dest.relative_to(root).as_posix())
        except Exception as e:  # 单项失败不中断整批
            errors.append(f"{src.name}: {e}")
    return created, errors


def move_asset_paths(root: Path, rel_paths, target_rel: str):
    """把一组资产文件/目录移动到 target_rel 目录（空串=资产根）。

    与复制不同，移动**不做自动改名**：
      - 目标已存在同名项 → 跳过并报错（绝不覆盖、不静默合并）；
      - 源本来就在目标目录中（同目录"移动"）→ 跳过并报错；
      - 目录移入自身或自身子目录 → 拒绝；
      - 单项失败收集进 errors，不中断整批。

    返回 (moved_rel_posix_list, errors_list)。
    """
    moved, errors = [], []
    root = root.resolve()
    dest_dir = _safe_assets_path(root, target_rel or "")
    if dest_dir is None or not dest_dir.exists() or not dest_dir.is_dir():
        return moved, ["目标目录不存在"]
    for raw in rel_paths:
        rel = raw.strip().strip('/') if isinstance(raw, str) else ""
        src = _safe_assets_path(root, rel)
        if src is None or not src.exists():
            errors.append(f"{raw}: 不存在")
            continue
        if src == root:
            errors.append("不能移动根目录")
            continue
        if src.resolve() == dest_dir.resolve():
            continue  # 源目录与目标目录是同一个，无意义，静默跳过
        if src.parent.resolve() == dest_dir.resolve():
            errors.append(f"{src.name}: 已在目标目录中")
            continue
        if src.is_dir():
            try:
                dest_dir.resolve().relative_to(src.resolve())
                errors.append(f"{rel}: 不能移入自身子目录")
                continue
            except ValueError:
                pass
        dest = dest_dir / src.name
        if dest.exists():
            errors.append(f"{src.name}: 目标已存在同名项")
            continue
        try:
            try:
                os.replace(src, dest)   # 同卷原子改名，不复制数据
            except OSError as exc:
                if getattr(exc, "errno", None) != errno.EXDEV:
                    raise
                # 跨卷：先完整复制到目标同卷暂存，再原子改名，最后删源
                dest.parent.mkdir(parents=True, exist_ok=True)
                op_id = fs_atomic.new_op_id()
                staging = dest.parent / f".staging-{op_id}"
                staging.mkdir(parents=True, exist_ok=True)
                staged = staging / ("tree" if src.is_dir() else "file")
                try:
                    if src.is_dir():
                        shutil.copytree(src, staged)
                    else:
                        shutil.copy2(src, staged)
                    os.replace(staged, dest)
                finally:
                    shutil.rmtree(staging, ignore_errors=True)
                if src.is_dir():
                    shutil.rmtree(src)
                else:
                    src.unlink()
            moved.append(dest.relative_to(root).as_posix())
        except Exception as e:
            errors.append(f"{src.name}: {e}")
    return moved, errors


def _index_status_map(files):
    """判断每个 Raw 文件的索引是否已完整建立。

    完整 = 全部派生源文档存在，且都在 SQLite documents 表中，且都在向量库
    中有切片；源文档均为空文本（无可切片内容）时也视为完整。
    任何一步查不到（如向量库缺失）都按"未完全建索引"处理。
    返回 {文件名: bool}。
    """
    # SQLite 已登记的源文档名
    doc_names = set()
    try:
        conn = build_index_db.connect_db()
        build_index_db.init_db(conn)
        doc_names = {r[0] for r in conn.execute("SELECT name FROM documents")}
        conn.close()
    except Exception:
        pass
    # 向量库中已有切片的 source 名（用运行时缓存；删除/重建后会失效重载）
    vec_sources = set()
    try:
        store = vector_store.get_vector_store()
        vec_sources = {d.metadata.get("source", "") for d in store.docstore._dict.values()}
    except Exception:
        pass

    source_dir = doc_rebuilder.SOURCE_DIR
    result = {}
    for name in files:
        try:
            derived = [p.name for p in doc_deleter._derive_source_files(name, source_dir)]
        except Exception:
            derived = []
        ok = bool(derived) and all(s in doc_names for s in derived)
        if ok and not all(s in vec_sources for s in derived):
            # 无向量切片：仅当源文档全是空文本（无可切片内容）才算完整
            try:
                ok = all(not (source_dir / s).read_text(encoding="utf-8").strip()
                         for s in derived)
            except OSError:
                ok = False
        result[name] = ok
    return result
