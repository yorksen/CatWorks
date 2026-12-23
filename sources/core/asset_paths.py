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
"""asset_paths.py — 资产/临时目录的路径解析与独占创建公共实现

职责单一：把「用户传参 → 安全落盘路径 → 独占创建写入」这条规则集中一处，
供图像生成（imggen）与视频生成（video）共用，避免两套路径规则各写一遍。

- 路径越界（绝对路径、反斜杠、..）一律拒绝；
- 后缀与内容家族不符时按实际后缀补齐；
- 同名已存在时追加 " (1)"、" (2)"，绝不覆盖；
- 写入失败删除半成品。
"""

import re
from datetime import datetime
from pathlib import Path

from sources.core.paths import SESSION_FILES_DIR

# 绝对路径判定（POSIX 以 / 开头；Windows 盘符/UNC 也一并拒绝）
_ABS_RE = re.compile(r"^(?:[/\\]|[A-Za-z]:)")

# 语义文件名主干的最大长度：兼顾可读性与跨平台路径长度限制
SLUG_MAX_LEN = 24


def semantic_slug(text, max_len=SLUG_MAX_LEN, fallback="") -> str:
    """从提示词 / 搜索词提取可读的文件名主干。

    保留中英文与数字，其余字符（空白、标点、emoji 等）统一折叠为单个 "-"，
    去掉首尾分隔符；超长截断；提取不到有效内容时返回 fallback。
    生成的名称可直接用于图片/视频临时产物，替代无意义的纯时间戳命名。
    """
    parts, buf = [], []
    for ch in str(text or ""):
        if ch.isalnum():
            buf.append(ch)
        elif buf:
            parts.append("".join(buf))
            buf = []
    if buf:
        parts.append("".join(buf))
    slug = "-".join(p for p in parts if p)
    if len(slug) > max_len:
        slug = slug[:max_len].rstrip("-")
    return slug or (fallback or "")


def normalize_rel(path) -> tuple:
    """把用户传入的相对路径归一为分段列表，返回 (parts, 错误文案)。

    空串返回 ([], None)；绝对路径 / 反斜杠 / .. 返回 (None, 错误文案)。
    """
    raw = (path or "").strip()
    if not raw:
        return [], None
    if _ABS_RE.match(raw) or "\\" in raw:
        return None, "错误：路径不合法或越界。"
    parts = [p for p in raw.split("/") if p not in ("", ".")]
    if any(p == ".." for p in parts):
        return None, "错误：路径不合法或越界。"
    return parts, None


def resolve_output_target(root, path, *, default_dir, default_prefix, suffix,
                          allowed_suffixes, families=None, default_stem="",
                          append_stamp=True):
    """解析目标落盘路径（允许不存在），返回 (目标 Path, 错误文案)。

    - path 为空 → <default_dir>/<default_stem 或 default_prefix>[-<时间戳>]<suffix>
    - path 以 / 结尾或已是目录 → 目录内生成默认文件名
    - 后缀不在 allowed_suffixes / 与内容家族不符 → 按 suffix 补齐
    - 越界（..、绝对路径、反斜杠）→ 错误

    default_stem 通常是按提示词/搜索词生成的语义主干（见 semantic_slug），
    为空时回退 default_prefix，避免产物出现「图片-时间戳」这类无意义名称。
    append_stamp=False 时不再追加时间戳（如把已有文件复制到目录时沿用原主名）。
    """
    raw = (path or "").strip()
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    stem = semantic_slug(default_stem, SLUG_MAX_LEN) or default_prefix
    default_name = f"{stem}{'-' + stamp if append_stamp else ''}{suffix}"
    parts, err = normalize_rel(raw)
    if err:
        return None, err
    target = Path(root)
    for p in parts or []:
        target = target / p
    try:
        target.relative_to(Path(root))
    except ValueError:
        return None, "错误：路径不合法或越界。"
    if not parts or raw.endswith("/") or target.is_dir():
        if not parts and default_dir:
            target = target / default_dir
        if not target.exists():
            try:
                target.mkdir(parents=True, exist_ok=True)
            except Exception as e:
                return None, f"错误：创建目录失败：{type(e).__name__}: {e}"
        return target / default_name, None
    ext = target.suffix.lower()
    canon = (families or {}).get(ext, ext)
    if ext not in (allowed_suffixes or ()) or canon != suffix:
        target = target.with_suffix(suffix) if ext else Path(str(target) + suffix)
    return target, None


def unique_path(target):
    """返回尚未被占用的目标路径；同名已存在时追加 " (1)"、" (2)"…，绝不覆盖。"""
    target = Path(target)
    parent, stem, suffix = target.parent, target.stem, target.suffix
    candidate = target
    for i in range(50):
        if i:
            candidate = parent / f"{stem} ({i}){suffix}"
        if not candidate.exists():
            return candidate
    return target


def open_exclusive(root, target):
    """独占创建打开目标文件（"xb"），返回 (文件句柄, 最终 Path, 错误文案)。

    同名已存在时追加 " (1)"、" (2)" 重试，最多 50 次；绝不覆盖已有文件。
    调用方负责关闭句柄；写入失败需自行删除 final 半成品。
    """
    parent = Path(target).parent
    try:
        parent.mkdir(parents=True, exist_ok=True)
    except Exception as e:
        return None, None, f"错误：创建目录失败：{type(e).__name__}: {e}"
    stem, suffix = Path(target).stem, Path(target).suffix
    candidate = Path(target)
    for i in range(50):
        if i:
            candidate = parent / f"{stem} ({i}){suffix}"
        try:
            fh = open(candidate, "xb")
            return fh, candidate, None
        except FileExistsError:
            continue
        except Exception as e:
            return None, None, f"错误：创建文件失败：{type(e).__name__}: {e}"
    return None, None, "错误：同名文件过多，无法写入。"


def write_exclusive_bytes(root, target, data):
    """独占创建写入字节，返回 (最终 Path, 错误文案)。写入异常删除半成品。"""
    fh, final, err = open_exclusive(root, target)
    if err:
        return None, err
    try:
        with fh:
            fh.write(data)
        return final, None
    except Exception as e:
        try:
            final.unlink()
        except OSError:
            pass
        return None, f"错误：写入文件失败：{type(e).__name__}: {e}"


def rel_posix(root, path):
    """返回 path 相对 root 的 POSIX 形式；失败时返回原始字符串。"""
    try:
        return Path(path).resolve().relative_to(Path(root).resolve()).as_posix()
    except Exception:
        return str(path)


def resolve_reference(ref, root, registry):
    """按顺序解析参考素材：资产根相对路径 → 会话临时相对路径 → 外部 key → 外部原名。

    root 通常是资产根（assets_root）或当前工具选定的根；若 root 下没找到，
    会自动回退到当前会话的临时目录（session_temp_root）。
    """
    token = (ref or "").strip().strip("/")
    if not token:
        return None, "参考路径为空"
    tried = []  # 记录尝试过的根目录，便于 available_refs 提示
    for r in (root, _session_temp_root_safe()):
        if r is None:
            continue
        try:
            target = (Path(r) / token).resolve()
            target.relative_to(Path(r))
            if target.is_file():
                return target, None
            tried.append(str(r))
        except (ValueError, OSError):
            pass
    reg = registry or {}
    for bucket in ("assets", "keys", "names"):
        p = (reg.get(bucket) or {}).get(token)
        if p:
            return Path(p), None

    # 兜底：只给了文件名（聊天附件显示名、抽帧产物名等）时，在资产根与会话临时目录
    # 内按同名唯一匹配；多个同名必须要求完整相对路径，避免猜错文件。
    name = Path(token).name
    found = []
    for r in (root, _session_temp_root_safe()):
        if r is None:
            continue
        try:
            for p in Path(r).rglob("*"):
                try:
                    if p.is_file() and p.name == name:
                        found.append(p)
                except OSError:
                    continue
        except (OSError, ValueError):
            continue
    # 同一文件可能被多个根覆盖，按绝对路径去重后判断唯一性
    unique = list(dict.fromkeys(str(p.resolve()) for p in found))
    if len(unique) == 1:
        return Path(unique[0]), None
    if len(unique) > 1:
        shown = "、".join(unique[:3])
        return None, f"「{ref}」匹配到多个文件（{shown}…），请传入完整相对路径"

    hint = f"（已在 {tried[0]} 尝试）" if tried else ""
    return None, f"找不到「{ref}」{hint}"


def _session_temp_root_safe():
    """返回当前会话临时目录（Path）；无会话或失败返回 None。"""
    try:
        from sources.agents.agent_context import _get_session_id
        sid = _get_session_id()
        if not sid:
            return None
        root, err = session_temp_root(sid)
        if err:
            return None
        return root
    except Exception:
        return None


def available_refs(root, registry, suffixes, label="参考图"):
    """错误提示用：当前可用素材清单（资产文件最多 20 条 + 外部素材名称）。"""
    lines = []
    try:
        n = 0
        for p in sorted(Path(root).rglob("*")):
            if n >= 20:
                break
            if p.is_file() and p.suffix.lower() in (suffixes or ()):
                try:
                    rel = p.resolve().relative_to(Path(root).resolve()).as_posix()
                except ValueError:
                    continue
                lines.append(f"  - {rel}")
                n += 1
    except Exception:
        pass
    names = sorted((registry or {}).get("names") or {})
    for name in names[:20]:
        lines.append(f"  - {name}（外部拖入）")
    if not lines:
        return f"当前没有可用{label}。"
    return f"当前可用{label}：\n" + "\n".join(lines)


def session_temp_root(session_id):
    """当前会话临时根 SessionFiles/<sid>（自动创建），返回 (Path, 错误文案)。

    图像/视频的默认产物都写在这里，随会话删除整体清理。
    """
    sid = str(session_id or "").strip()
    if not sid:
        return None, "错误：当前没有会话 ID，无法写入会话临时目录。"
    root = SESSION_FILES_DIR / sid
    try:
        root.mkdir(parents=True, exist_ok=True)
        return root, None
    except Exception as e:
        return None, f"错误：创建会话临时目录失败：{type(e).__name__}: {e}"
