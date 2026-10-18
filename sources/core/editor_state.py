"""editor_state.py — 资产文件编辑状态、未保存内容与外部变更检测的全局状态。

「可视化编辑模式（协同模式）」相关：

- 记录每个会话当前打开的资产文件（含编辑/浏览状态）；
- 记录编辑状态下产生、尚未存档的内存内容（未保存内容）；
- 记录 LLM 在编辑态写入、待前端刷新到编辑框的内容（pending）；
- 记录已打开文件的磁盘 mtime，用于检测外部变更。

并发安全：服务端为 ThreadingHTTPServer，多会话问答在各自线程并发执行，
故所有共享容器统一由一把 RLock 保护（键为 "session_id::path"；会话间文件
无交集，临界区仅字典单键读/写，极短，不按会话分锁）。

磁盘 I/O 一律在锁外执行：save() 先在锁内取出内容并清除未保存标记，再落盘，
避免持锁 I/O 阻塞其他会话的 LLM 操作。
"""

import threading
from pathlib import Path


def _key(session_id, path):
    """内存字典键：会话 ID + 文件相对路径（会话间无交集）。"""
    return f"{session_id}::{path}"


def _split_key(k):
    """从键中还原 (session_id, path)。"""
    sid, _, path = k.partition("::")
    return sid, path


def _mtime_of(abs_path):
    """读取文件的 mtime_ns；不存在或不可读返回 None。"""
    if not abs_path:
        return None
    try:
        return Path(abs_path).stat().st_mtime_ns
    except OSError:
        return None


class EditorState:
    _lock = threading.RLock()
    # session_id → {path, filename, editing, abs}
    _current = {}
    # "sid::path" → {"content": str, "abs": str, "version": int}
    _dirty = {}
    # session_id → {"path": str, "content": str}  待前端刷新到编辑框
    _pending = {}
    # "sid::path" → mtime_ns  上次已知磁盘 mtime（外部变更检测基线）
    _mtimes = {}
    # session_id → {"path": str, "is_dir": bool}  当前打开文件被删除的一次性信号（待前端关闭面板）
    _closed = {}

    # ---------------- 当前打开的文件 ----------------

    @classmethod
    def set_current(cls, session_id, path, filename, editing, abs_path):
        """记录会话当前打开的资产文件；切换文件时重置 mtime 基线。

        editing 变化（同文件）不重置基线——这样编辑期间发生的外部变更在
        退出编辑态后仍能被检测到。
        """
        if not session_id or not path:
            return
        abs_str = str(abs_path) if abs_path else None
        with cls._lock:
            prev = cls._current.get(session_id)
            same = bool(prev) and prev.get("path") == path
            cls._current[session_id] = {
                "path": path,
                "filename": filename or Path(path).name,
                "editing": bool(editing),
                "abs": abs_str,
            }
            k = _key(session_id, path)
            if not same:
                cls._mtimes[k] = _mtime_of(abs_str)

    @classmethod
    def set_editing(cls, session_id, editing):
        """仅更新当前文件的编辑状态（不重置 mtime 基线）。"""
        with cls._lock:
            cur = cls._current.get(session_id)
            if cur:
                cur["editing"] = bool(editing)

    @classmethod
    def clear_current(cls, session_id):
        """关闭面板：清除当前文件记录（未保存内容保留）。"""
        with cls._lock:
            cls._current.pop(session_id, None)

    @classmethod
    def purge_session(cls, session_id):
        """删除会话时清理该会话的全部编辑器状态（current/dirty/pending/mtimes/closed）。

        会话的资产目录随会话一并删除，内存中按 sid 隔离的所有条目都成为孤儿，
        必须整体清除：既避免内存泄漏，也防止任何残留的「当前文件」被工具读到。
        """
        if not session_id:
            return
        prefix = f"{session_id}::"
        with cls._lock:
            cls._current.pop(session_id, None)
            cls._pending.pop(session_id, None)
            cls._closed.pop(session_id, None)
            for k in [k for k in cls._dirty if k.startswith(prefix)]:
                cls._dirty.pop(k, None)
            for k in [k for k in cls._mtimes if k.startswith(prefix)]:
                cls._mtimes.pop(k, None)

    @classmethod
    def on_deleted(cls, session_id, path, is_dir=False):
        """文件/目录被删除后同步编辑器状态（用户菜单删除与 LLM 删除共用）。

        - 若当前打开的文件正是被删文件（或位于被删目录下），清除当前文件记录，
          并置一次性 closed 信号，供前端轮询后关闭对应面板；
        - 清除被删文件（或被删目录下所有文件）的未保存内容、pending、mtime 基线，
          避免内存泄漏。

        返回被清除的、需要前端关闭的文件相对路径列表（无则空列表）。
        """
        if not session_id or not path:
            return []
        prefix = path.rstrip('/') + '/'

        def _hit(p):
            return p == path or (is_dir and p.startswith(prefix))

        with cls._lock:
            # 收集受影响的文件路径（current / dirty / mtimes）
            affected = set()
            cur = cls._current.get(session_id)
            if cur and _hit(cur.get("path") or ""):
                affected.add(cur["path"])
            for k in list(cls._dirty.keys()):
                sid, p = _split_key(k)
                if sid == session_id and _hit(p):
                    affected.add(p)
            for k in list(cls._mtimes.keys()):
                sid, p = _split_key(k)
                if sid == session_id and _hit(p):
                    affected.add(p)
            for p in affected:
                cls._dirty.pop(_key(session_id, p), None)
                cls._mtimes.pop(_key(session_id, p), None)
            pend = cls._pending.get(session_id)
            if pend and _hit(pend.get("path") or ""):
                cls._pending.pop(session_id, None)
            # 当前打开文件被删除 → 清 current，并置 closed 信号（仅首次）
            if cur and _hit(cur.get("path") or ""):
                cls._current.pop(session_id, None)
                cls._closed[session_id] = {"path": cur["path"], "is_dir": is_dir}
                return [cur["path"]]
            return []

    @classmethod
    def rename(cls, session_id, old_path, new_path, new_abs_path=None):
        """文件重命名时迁移编辑器状态：current / dirty / pending / mtime 基线。

        若被重命名的文件正好是当前打开的文件，同步更新其 path/filename/abs；
        dirty/pending/mtime 的键从 old_path 迁移到 new_path，避免未保存内容
        因路径变更而变成孤儿状态。
        """
        if not session_id or not old_path or not new_path:
            return
        old_key = _key(session_id, old_path)
        new_key = _key(session_id, new_path)
        new_filename = Path(new_path).name
        new_abs_str = str(new_abs_path) if new_abs_path else None
        with cls._lock:
            cur = cls._current.get(session_id)
            if cur and cur.get("path") == old_path:
                cur["path"] = new_path
                cur["filename"] = new_filename
                if new_abs_str:
                    cur["abs"] = new_abs_str
            if old_key in cls._dirty:
                cls._dirty[new_key] = cls._dirty.pop(old_key)
                cls._dirty[new_key]["abs"] = new_abs_str or cls._dirty[new_key].get("abs")
            if old_key in cls._mtimes:
                cls._mtimes[new_key] = cls._mtimes.pop(old_key)
            pend = cls._pending.get(session_id)
            if pend and pend.get("path") == old_path:
                pend["path"] = new_path

    @classmethod
    def rename_dir(cls, session_id, old_dir, new_dir, old_abs_dir=None, new_abs_dir=None):
        """目录重命名/移动时批量迁移编辑器状态：将所有以 old_dir/ 为前缀的
        current / dirty / pending / mtime 条目迁移到 new_dir/ 前缀下。

        提供 old_abs_dir/new_abs_dir 时，同步把 current/dirty 中的绝对路径
        （abs）改写为新位置——目录移动后旧绝对路径已失效，不改写会导致未保存
        内容无法写回新路径。"""
        if not session_id or not old_dir or not new_dir:
            return
        old_prefix = old_dir.rstrip('/') + '/'
        new_prefix = new_dir.rstrip('/') + '/'
        old_abs_prefix = str(old_abs_dir).rstrip('/') + '/' if old_abs_dir else None
        new_abs_prefix = str(new_abs_dir).rstrip('/') + '/' if new_abs_dir else None

        def _swap_abs(abs_str):
            if not (abs_str and old_abs_prefix):
                return abs_str
            # Windows 下 str(Path) 为反斜杠，与 rstrip('/')+'/' 拼出的前缀
            # 分隔符不一致会导致 startswith 失配，统一按正斜杠比较
            norm_abs = abs_str.replace("\\", "/")
            norm_old = old_abs_prefix.replace("\\", "/")
            if norm_abs.startswith(norm_old):
                return new_abs_prefix + norm_abs[len(norm_old):]
            return abs_str

        with cls._lock:
            cur = cls._current.get(session_id)
            if cur and cur.get("path", "").startswith(old_prefix):
                cur["path"] = new_prefix + cur["path"][len(old_prefix):]
                cur["filename"] = Path(cur["path"]).name
                cur["abs"] = _swap_abs(cur.get("abs"))
            for old_key in list(cls._dirty.keys()):
                sid, p = _split_key(old_key)
                if sid == session_id and p.startswith(old_prefix):
                    new_path = new_prefix + p[len(old_prefix):]
                    entry = cls._dirty.pop(old_key)
                    entry["abs"] = _swap_abs(entry.get("abs"))
                    cls._dirty[_key(sid, new_path)] = entry
            for old_key in list(cls._mtimes.keys()):
                sid, p = _split_key(old_key)
                if sid == session_id and p.startswith(old_prefix):
                    new_path = new_prefix + p[len(old_prefix):]
                    cls._mtimes[_key(sid, new_path)] = cls._mtimes.pop(old_key)
            pend = cls._pending.get(session_id)
            if pend and pend.get("path", "").startswith(old_prefix):
                pend["path"] = new_prefix + pend["path"][len(old_prefix):]

    @classmethod
    def get_current(cls, session_id):
        """返回当前文件的展示信息（含 dirty 标记）；无则 None。"""
        with cls._lock:
            cur = cls._current.get(session_id)
            if not cur:
                return None
            dirty = _key(session_id, cur["path"]) in cls._dirty
            return {
                "path": cur["path"],
                "filename": cur["filename"],
                "editing": cur["editing"],
                "dirty": dirty,
            }

    # ---------------- 未保存内容 ----------------

    @classmethod
    def mark_dirty(cls, session_id, path, content, abs_path=None, expect_version=None):
        """记录未保存内容并递增内容版本；返回新版本号，版本冲突返回 None。"""
        with cls._lock:
            k = _key(session_id, path)
            prev = cls._dirty.get(k)
            if expect_version is not None and prev is not None \
                    and prev.get("version") != expect_version:
                return None
            version = (prev.get("version", 0) if prev else 0) + 1
            abs_str = str(abs_path) if abs_path else (
                prev.get("abs") if prev else None)
            cls._dirty[k] = {"content": content, "abs": abs_str, "version": version}
            return version

    @classmethod
    def get_dirty(cls, session_id, path):
        """取指定文件的未保存内容；无则返回 None。"""
        with cls._lock:
            entry = cls._dirty.get(_key(session_id, path))
            return entry.get("content") if entry else None

    @classmethod
    def clear_dirty(cls, session_id, path):
        with cls._lock:
            cls._dirty.pop(_key(session_id, path), None)

    @classmethod
    def dirty_paths(cls, session_id):
        """某会话下所有存在未保存内容的文件相对路径列表。"""
        prefix = f"{session_id}::"
        with cls._lock:
            return sorted(_split_key(k)[1] for k in cls._dirty if k.startswith(prefix))

    @classmethod
    def dirty_dirs(cls, session_id):
        """包含未保存文件的目录相对路径集合（含根目录，以空串表示）。

        对每个未保存文件路径，收集其所有祖先目录，用于资产目录树中将
        未保存文件的上层目录标红（spec §3.11）。空串代表资产根目录。
        """
        dirs = set()
        for file_path in cls.dirty_paths(session_id):
            p = file_path
            while True:
                idx = p.rfind("/")
                if idx <= 0:
                    dirs.add("")  # 根目录
                    break
                p = p[:idx]
                dirs.add(p)
        return dirs

    @classmethod
    def dirty_sessions(cls):
        """存在未保存内容的所有会话 ID 列表（供会话列表红点/星号）。"""
        with cls._lock:
            return sorted({_split_key(k)[0] for k in cls._dirty})

    @classmethod
    def has_any_dirty(cls):
        """是否存在任何未保存内容（退出应用确认用；锁内快照判断）。"""
        with cls._lock:
            return bool(cls._dirty)

    # ---------------- pending（LLM 编辑态写入待前端刷新） ----------------

    @classmethod
    def set_pending(cls, session_id, path, content):
        with cls._lock:
            cls._pending[session_id] = {"path": path, "content": content}

    @classmethod
    def pop_pending(cls, session_id):
        """取出并清除该会话的待刷新内容；无则返回 None。"""
        with cls._lock:
            return cls._pending.pop(session_id, None)

    @classmethod
    def clear_pending(cls, session_id, path=None):
        """清除待刷新内容；path 非空时仅当路径匹配才清除。"""
        with cls._lock:
            p = cls._pending.get(session_id)
            if p and (path is None or p.get("path") == path):
                cls._pending.pop(session_id, None)

    @classmethod
    def pop_closed(cls, session_id):
        """取出并清除「当前打开文件被删除」的一次性信号；无则返回 None。"""
        with cls._lock:
            return cls._closed.pop(session_id, None)

    # ---------------- 外部变更检测 ----------------

    @classmethod
    def check_external_change(cls, session_id):
        """比对该会话当前文件的磁盘 mtime 与基线，返回 {path, changed, editing}。

        信号消费规则：
        - 非编辑态：检测到变化即推进基线——changed 是一次性信号，前端刷新一次；
        - 编辑态：检测到变化时**不推进基线**。编辑态前端会忽略刷新，信号对
          UI 无效，若此时消费，用户放弃编辑回到浏览态后将再也收不到本次变更、
          持续显示旧内容。保留基线后，编辑态轮询持续得到 changed=true（被忽略），
          一旦退出编辑态，下一次轮询即以 changed=true/editing=false 触发刷新；
          用户选择保存时 save() 会显式把基线刷新为写入后的 mtime。
        """
        with cls._lock:
            cur = cls._current.get(session_id)
            if not cur:
                return None
            path = cur["path"]
            editing = cur["editing"]
            k = _key(session_id, path)
            prev = cls._mtimes.get(k)
            now = _mtime_of(cur.get("abs"))
            changed = (now is not None and prev is not None and now != prev)
            if now is not None and not (changed and editing):
                cls._mtimes[k] = now
            return {"path": path, "changed": changed, "editing": editing}

    # ---------------- 内容写入（LLM 协同编辑分流） ----------------

    @classmethod
    def update_content(cls, session_id, path, content, abs_path, editing):
        """LLM 修改内容：编辑态→写内存 + 置 pending；非编辑态→直接落盘。

        非编辑态即时存档，不产生未保存状态；写盘后**不同步** mtime 基线，
        使前端的外部变更检测能感知本次写入并刷新显示。
        """
        if editing:
            cls.mark_dirty(session_id, path, content, abs_path)
            cls.set_pending(session_id, path, content)
            return {"saved": False, "length": len(content)}
        Path(abs_path).write_text(content, encoding="utf-8")
        with cls._lock:
            cls.clear_pending(session_id, path)
        return {"saved": True, "length": len(content)}

    # ---------------- 存档 ----------------

    @classmethod
    def save(cls, session_id, path=None, content=None, expect_version=None):
        """把未保存内容写入磁盘。

        path 为空时使用当前打开的文件。content 非空时先作为最新内容写入内存
        （用户点击「完成」时前端传来的编辑框文本）。返回
        {ok, path, saved, version} 或 {ok: False, error}。

        是否真正写盘以后端比对磁盘内容为唯一权威：内存内容与磁盘一致时
        （用户改了又改回原样、LLM 在编辑态写回与磁盘相同的文本），不写盘，
        但必须清除未保存标记，返回 saved=False / unchanged=True——否则前端
        会残留红色星号。写盘在锁外执行：先在锁内取出内容并清除标记，落盘
        失败时按版本回填。
        """
        with cls._lock:
            if path is None:
                cur = cls._current.get(session_id)
                path = cur.get("path") if cur else None
            if not path:
                return {"ok": False, "error": "没有打开的文件"}
            if content is not None:
                # 用户点击「完成」时前端传来编辑框文本：写入内存前必须带上 abs 路径，
                # 否则后续取 entry["abs"] 为空会报"文件路径未知"。
                # abs 从当前文件记录或已有 dirty 条目中获取。
                cur = cls._current.get(session_id)
                abs_path = (cur or {}).get("abs")
                if not abs_path:
                    existing = cls._dirty.get(_key(session_id, path))
                    abs_path = existing.get("abs") if existing else None
                cls.mark_dirty(session_id, path, content, abs_path)
            k = _key(session_id, path)
            entry = cls._dirty.get(k)
            if entry is None:
                # 内存无未保存内容：无需写盘（视为已是最新）
                return {"ok": True, "path": path, "saved": False, "version": 0}
            if expect_version is not None and entry.get("version") != expect_version:
                return {"ok": False, "error": "内容版本已变化，拒绝覆盖"}
            payload = entry.get("content")
            abs_str = entry.get("abs")
            version = entry.get("version", 0)
            # 锁内取出内容并清除未保存标记，磁盘比对/写盘放到锁外
            cls._dirty.pop(k, None)
            cls.clear_pending(session_id, path)

        if not abs_str:
            # 无绝对路径（异常情况）：回填后报错（回填时也带上 abs）
            with cls._lock:
                cls.mark_dirty(session_id, path, payload, abs_str)
            return {"ok": False, "error": "文件路径未知"}

        try:
            disk_text = Path(abs_str).read_text(encoding="utf-8")
        except OSError:
            disk_text = None
        if disk_text is not None and disk_text == payload:
            # 内容与磁盘一致：无需写盘，标记已在上文清除，刷新基线避免误报外部变更
            with cls._lock:
                cls._mtimes[_key(session_id, path)] = _mtime_of(abs_str)
            return {"ok": True, "path": path, "saved": False,
                    "unchanged": True, "version": version}

        try:
            Path(abs_str).write_text(payload, encoding="utf-8")
        except Exception as e:
            # 写盘失败：按版本回填未保存内容（若期间已被更新的版本覆盖则不覆盖）
            cls.mark_dirty(session_id, path, payload, abs_str, expect_version=None)
            return {"ok": False, "error": f"{type(e).__name__}: {e}"}

        with cls._lock:
            cls._mtimes[_key(session_id, path)] = _mtime_of(abs_str)
        return {"ok": True, "path": path, "saved": True, "version": version}

    @classmethod
    def save_all(cls):
        """把全部会话的所有未保存内容写入磁盘（退出前「保存全部」）。

        逐文件串行调用 save()（各自锁内取内容、锁外写盘）。循环处理以覆盖
        保存期间新上报的未保存内容（如前端刚 flush 的编辑框文本），最多 5 轮
        防死循环；写盘失败的条目由 save() 回填保留在 _dirty 中，最终以
        remaining 反映。返回 {ok, saved, unchanged, failed, remaining}。
        """
        saved = 0
        unchanged = 0
        failed = {}  # key → {session_id, path, error}，同键保留最后一次错误
        for _ in range(5):
            with cls._lock:
                keys = list(cls._dirty.keys())
            if not keys:
                break
            for k in keys:
                sid, path = _split_key(k)
                res = cls.save(sid, path)
                if not res.get("ok"):
                    failed[k] = {"session_id": sid, "path": path,
                                 "error": res.get("error", "未知错误")}
                elif res.get("saved"):
                    saved += 1
                    failed.pop(k, None)
                else:
                    unchanged += 1
                    failed.pop(k, None)
        with cls._lock:
            remaining = len(cls._dirty)
        failures = list(failed.values())
        return {"ok": not failures and remaining == 0,
                "saved": saved, "unchanged": unchanged,
                "failed": failures, "remaining": remaining}

    # ---------------- 测试辅助 ----------------

    @classmethod
    def reset(cls):
        """清空全部状态（供测试隔离使用）。"""
        with cls._lock:
            cls._current.clear()
            cls._dirty.clear()
            cls._pending.clear()
            cls._mtimes.clear()
            cls._closed.clear()


# ---------------- 模块级便捷函数 ----------------
# 调用方（react_agent / webui.api_editor / launcher）统一以 editor_state.xxx() 使用；
# 此处薄封装转发到 EditorState，避免调用方关心类名。

def set_current(session_id, path, filename, editing, abs_path):
    return EditorState.set_current(session_id, path, filename, editing, abs_path)


def get_current(session_id):
    return EditorState.get_current(session_id)


def set_editing(session_id, editing):
    return EditorState.set_editing(session_id, editing)


def clear_current(session_id):
    return EditorState.clear_current(session_id)


def purge_session(session_id):
    return EditorState.purge_session(session_id)


def on_deleted(session_id, path, is_dir=False):
    return EditorState.on_deleted(session_id, path, is_dir)


def pop_closed(session_id):
    return EditorState.pop_closed(session_id)


def rename(session_id, old_path, new_path, new_abs_path=None):
    return EditorState.rename(session_id, old_path, new_path, new_abs_path)


def rename_dir(session_id, old_dir, new_dir, old_abs_dir=None, new_abs_dir=None):
    return EditorState.rename_dir(
        session_id, old_dir, new_dir, old_abs_dir, new_abs_dir)


def mark_dirty(session_id, path, content, abs_path=None, expect_version=None):
    return EditorState.mark_dirty(session_id, path, content, abs_path, expect_version)


def get_dirty(session_id, path):
    return EditorState.get_dirty(session_id, path)


def clear_dirty(session_id, path):
    return EditorState.clear_dirty(session_id, path)


def dirty_paths(session_id):
    return EditorState.dirty_paths(session_id)


def dirty_dirs(session_id):
    return EditorState.dirty_dirs(session_id)


def dirty_sessions():
    return EditorState.dirty_sessions()


def has_any_dirty():
    return EditorState.has_any_dirty()


def set_pending(session_id, path, content):
    return EditorState.set_pending(session_id, path, content)


def pop_pending(session_id):
    return EditorState.pop_pending(session_id)


def clear_pending(session_id, path=None):
    return EditorState.clear_pending(session_id, path)


def check_external_change(session_id):
    return EditorState.check_external_change(session_id)


def update_content(session_id, path, content, abs_path, editing):
    return EditorState.update_content(session_id, path, content, abs_path, editing)


def save(session_id, path=None, content=None, expect_version=None):
    return EditorState.save(session_id, path, content, expect_version)


def save_all():
    return EditorState.save_all()


def reset():
    return EditorState.reset()
