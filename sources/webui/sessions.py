"""webui.sessions — 会话持久化、交互日志与会话资产目录分配。

所有会话以 JSON 形式存放在 Workspace/sessions.json，结构：
{ "sessions": [ {id, name, created_at, updated_at, messages:[...]} ] }
"""

import json
import os
import re
import shutil
import threading
import time
import uuid
from pathlib import Path
from urllib.parse import unquote

from sources.core.paths import BASE, SESSION_FILES_DIR
from sources.core import app_core
from sources.core import prompts

# ============================== 会话持久化 ==============================

# ---------- 会话持久化 ----------
# 所有会话以 JSON 形式存放在 Workspace/sessions.json，结构：
# { "sessions": [ {id, name, created_at, updated_at, messages:[{mid,role,content}]} ] }
_SESSIONS_FILE = BASE / "Workspace" / "sessions.json"
_sessions_lock = __import__('threading').RLock()  # RLock：允许 _load_sessions 内部调用 _save_sessions（迁移补建 assets_dir）

# ===== 会话交互日志 =====
# 每个会话单独维护一份日志：Workspace/session_logs/{sid}.jsonl（每行一个 JSON 对象，
# 按时间顺序追加），记录用户输入 / 大模型回答 / 工具选择 / 工具执行结果。
# 会话删除时，对应的日志文件一并删除。
SESSION_LOGS_DIR = BASE / "Workspace" / "session_logs"
_session_logs_lock = __import__('threading').RLock()

# ===== 文件资产目录 =====
ASSETS_DIR = BASE / "Workspace" / "Wiki" / "assets"
# 目录名中不允许出现的字符（跨平台安全）
_BAD_DIR_CHARS = re.compile(r'[\\/:*?"<>|]')


def _sanitize_dir_name(name: str) -> str:
    """将会话名清洗为合法目录名。"""
    safe = _BAD_DIR_CHARS.sub('_', name or "未命名").strip().strip('.')
    return (safe or "未命名")[:80]


def _unique_assets_dir(name: str, current: str = "") -> Path:
    """为会话名生成唯一的资产目录路径（重名时追加数字后缀）。
    current: 该会话当前的目录名（重命名时排除自身，避免误判冲突）。"""
    ASSETS_DIR.mkdir(parents=True, exist_ok=True)
    safe = _sanitize_dir_name(name)
    candidate = ASSETS_DIR / safe
    if not candidate.exists() or safe == current:
        return candidate
    i = 2
    while True:
        candidate = ASSETS_DIR / f"{safe} ({i})"
        if not candidate.exists() or candidate.name == current:
            return candidate
        i += 1


# Windows 下整目录改名会因目录内文件正被预览/播放（未共享删除权限）而失败；
# 先短重试等待句柄释放，仍失败则降级为「复制到新目录 + 尽力删除旧目录」，
# 避免静默失败后 assets_dir 已指向新名、旧资产却留在原目录导致资产"消失"。
_RENAME_RETRIES = 6
_RENAME_RETRY_DELAY = 0.25


def _move_assets_dir(old_path: Path, new_path: Path) -> bool:
    """把会话资产目录迁移到新路径，成功返回 True。"""
    for _ in range(_RENAME_RETRIES):
        try:
            old_path.rename(new_path)
            return True
        except OSError:
            time.sleep(_RENAME_RETRY_DELAY)
    try:
        shutil.copytree(old_path, new_path)
    except OSError as e:
        print(f"[会话] 资产目录迁移失败：{e}")
        shutil.rmtree(new_path, ignore_errors=True)
        return False
    # 旧目录可能因个别文件仍被占用而删不干净：尽力清理，残留不影响新目录使用
    shutil.rmtree(old_path, ignore_errors=True)
    return True


def _load_sessions() -> dict:
    """从磁盘加载全部会话（带锁）。"""
    with _sessions_lock:
        if not _SESSIONS_FILE.exists():
            return {"sessions": []}
        try:
            data = json.loads(_SESSIONS_FILE.read_text(encoding="utf-8"))
        except Exception as e:
            print(f"[会话] 读取 sessions.json 失败：{e}")
            return {"sessions": []}
        # 迁移：为没有 assets_dir 的旧会话补建资产目录
        changed = False
        for s in data.get("sessions", []):
            if not s.get("assets_dir"):
                d = _unique_assets_dir(s.get("name", "未命名"))
                d.mkdir(parents=True, exist_ok=True)
                s["assets_dir"] = d.name
                changed = True
        if changed:
            _save_sessions(data)
        return data


def _save_sessions(data: dict):
    """原子写回会话数据（带锁）：临时文件 + fsync + 原子替换。"""
    with _sessions_lock:
        _SESSIONS_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = _SESSIONS_FILE.with_suffix(".json.tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(json.dumps(data, ensure_ascii=False, indent=2))
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, _SESSIONS_FILE)


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime())


def list_sessions() -> list:
    """返回会话摘要列表（不含消息正文），按 updated_at 倒序。"""
    data = _load_sessions()
    items = [
        {"id": s["id"], "name": s.get("name", "新会话"),
         "created_at": s.get("created_at", ""),
         "updated_at": s.get("updated_at", ""),
         "msg_count": len(s.get("messages", []))}
        for s in data.get("sessions", [])
    ]
    # updated_at 历史上存在字符串与毫秒整数两种写法：统一转字符串排序，避免混合类型报错
    items.sort(key=lambda x: str(x.get("updated_at") or ""), reverse=True)
    return items


def get_session(sid: str) -> dict | None:
    data = _load_sessions()
    for s in data.get("sessions", []):
        if s["id"] == sid:
            return s
    return None


def get_session_ui_prefs(sid: str) -> dict | None:
    """读取会话保存的输入区配置；未保存过时返回 None。"""
    sess = get_session(sid)
    if not sess:
        return None
    prefs = sess.get("ui_prefs")
    return prefs if isinstance(prefs, dict) else None


def update_session_ui_prefs(sid: str, prefs: dict) -> bool:
    """覆盖保存会话的输入区配置。

    不更新 updated_at：切换输入区开关不属于会话内容变化，不应改变会话排序。
    """
    if not isinstance(prefs, dict):
        return False
    data = _load_sessions()
    for s in data.get("sessions", []):
        if s["id"] == sid:
            s["ui_prefs"] = prefs
            _save_sessions(data)
            return True
    return False


EMPTY_SESSION_NAME = "空会话"


def create_session(name: str = "新会话", sid: str | None = None) -> dict:
    """创建会话；sid 缺省时随机生成，传入时按指定 id 补建（问答路由自动补建用）。

    事务语义：资产目录与 sessions.json 记录要么同时存在，要么同时不存在。
    目录内先放 .creating 标记，元数据写成功后才删除；进程若在中间被杀，
    下次启动对账会把「有标记且无记录」的孤儿目录清掉。
    """
    data = _load_sessions()
    sid = sid or uuid.uuid4().hex
    now = _now_iso()
    sess = {"id": sid, "name": name, "created_at": now, "updated_at": now, "messages": []}
    # 创建与会话名对应的资产目录（_unique_assets_dir 保证是新建目录）
    assets_dir = _unique_assets_dir(name)
    assets_dir.mkdir(parents=True, exist_ok=True)
    marker = assets_dir / ".creating"
    created = True
    try:
        marker.touch()
        sess["assets_dir"] = assets_dir.name
        # 创建会话外部临时文件子目录（Workspace/SessionFiles/<sid>/，拖入的外部
        # 文件解析文本存放处；Workspace 不存在时随 parents 一并创建）
        try:
            from .uploads import session_ext_dir
            session_ext_dir(sid)
        except Exception:
            pass
        data.setdefault("sessions", []).append(sess)
        _save_sessions(data)
        marker.unlink(missing_ok=True)
    except BaseException:
        # 元数据未落盘：回滚刚建的资产目录，避免孤儿目录
        if created:
            shutil.rmtree(assets_dir, ignore_errors=True)
        raise
    return sess


def reconcile_creating_dirs(data: dict | None = None) -> int:
    """清理「有 .creating 标记且 sessions.json 无记录」的孤儿资产目录。

    有记录的目录保留并删除标记（说明元数据已写成功，只是清理标记前被中断）。
    """
    data = data if isinstance(data, dict) else _load_sessions()
    known = {s.get("assets_dir") for s in data.get("sessions", [])}
    removed = 0
    try:
        entries = list(ASSETS_DIR.iterdir())
    except OSError:
        return 0
    for d in entries:
        if not d.is_dir():
            continue
        marker = d / ".creating"
        if not marker.exists():
            continue
        if d.name in known:
            marker.unlink(missing_ok=True)
            continue
        shutil.rmtree(d, ignore_errors=True)
        removed += 1
    return removed


def rename_session(sid: str, name: str) -> bool:
    data = _load_sessions()
    for s in data.get("sessions", []):
        if s["id"] == sid:
            s["name"] = (name or "新会话").strip()[:60] or "新会话"
            s["updated_at"] = _now_iso()
            # 同步重命名资产目录
            old_dir = s.get("assets_dir", "")
            if old_dir:
                old_path = ASSETS_DIR / old_dir
                if old_path.exists():
                    new_path = _unique_assets_dir(s["name"], current=old_dir)
                    if new_path != old_path and not _move_assets_dir(old_path, new_path):
                        # 迁移失败时不落盘会话名，保持会话名与资产目录一致，
                        # 避免资产从列表中"消失"（返回 False 由前端提示重试）
                        print(f"[会话] 重命名失败：资产目录被占用 {old_path}")
                        return False
                    s["assets_dir"] = new_path.name
                else:
                    # 目录不存在（可能被手动删除），重新创建
                    new_path = _unique_assets_dir(s["name"])
                    new_path.mkdir(parents=True, exist_ok=True)
                    s["assets_dir"] = new_path.name
            _save_sessions(data)
            return True
    return False


def delete_session(sid: str) -> dict:
    """删除指定会话；删完后若一个会话都不剩，则自动补建一个「空会话」。
    返回 {"ok": bool, "new_session": dict|None}。"""
    data = _load_sessions()
    target = None
    remaining = []
    for s in data.get("sessions", []):
        if s["id"] == sid:
            target = s
        else:
            remaining.append(s)
    data["sessions"] = remaining
    new_session = None
    if target is not None:
        # 删除对应的资产目录
        assets_dir_name = target.get("assets_dir", "")
        if assets_dir_name:
            assets_path = ASSETS_DIR / assets_dir_name
            if assets_path.exists():
                shutil.rmtree(assets_path, ignore_errors=True)
        # 删除该会话单独维护的交互日志
        delete_session_log(sid)
        # 清理该会话的引用解析缓存与外部文件子目录（SessionFiles/<sid>/）
        try:
            from .uploads import drop_session_docs, drop_session_ext_dir
            drop_session_docs(sid)
            drop_session_ext_dir(sid)
        except Exception:
            pass
        if not data["sessions"]:
            now = _now_iso()
            ns = {"id": uuid.uuid4().hex, "name": EMPTY_SESSION_NAME,
                  "created_at": now, "updated_at": now, "messages": []}
            ns_dir = _unique_assets_dir(EMPTY_SESSION_NAME)
            ns_dir.mkdir(parents=True, exist_ok=True)
            ns["assets_dir"] = ns_dir.name
            data["sessions"].append(ns)
            new_session = ns
        _save_sessions(data)
        return {"ok": True, "new_session": ({"id": new_session["id"], "name": new_session["name"]}
                                            if new_session else None)}
    return {"ok": False, "new_session": None}


def add_imported_session(session: dict) -> bool:
    """把还原好的会话记录写入 sessions.json（导入专用）。

    调用方保证：资产目录、SessionFiles/<sid>/、交互日志均已就绪，
    记录内 id / assets_dir 已替换为新值。返回是否写入成功。
    """
    with _sessions_lock:
        data = _load_sessions()
        data.setdefault("sessions", []).append(session)
        _save_sessions(data)
        return True


def remove_session_record(sid: str) -> bool:
    """仅从 sessions.json 移除指定会话记录（导入回滚 / 重启对账用）。

    与 delete_session 的区别：不做资产目录与 SessionFiles 清理，也不在
    删空时补建「空会话」——此时会话可能只写了一半，需要保留整体一致状态。
    """
    with _sessions_lock:
        data = _load_sessions()
        sessions_list = data.get("sessions", [])
        remaining = [s for s in sessions_list if s.get("id") != sid]
        if len(remaining) == len(sessions_list):
            return False
        data["sessions"] = remaining
        _save_sessions(data)
        return True


# ---------- 会话交互日志 ----------
def _log_ts() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime())


def _session_log_path(sid: str) -> Path:
    return SESSION_LOGS_DIR / f"{sid}.jsonl"


def append_session_log(sid: str, entry_type: str, **fields) -> None:
    """向指定会话的日志追加一条记录（自动补时间戳），按时间顺序逐行写入 JSONL。"""
    if not sid or not entry_type:
        return
    entry = {"ts": _log_ts(), "type": entry_type}
    for k, v in fields.items():
        entry[k] = v
    line = json.dumps(entry, ensure_ascii=False)
    with _session_logs_lock:
        SESSION_LOGS_DIR.mkdir(parents=True, exist_ok=True)
        with open(_session_log_path(sid), "a", encoding="utf-8") as f:
            f.write(line + "\n")


def read_session_log(sid: str) -> list:
    """读取指定会话的全部日志条目（按写入先后顺序）；文件不存在或坏行则跳过。"""
    path = _session_log_path(sid)
    if not path.exists():
        return []
    entries = []
    with _session_logs_lock:
        for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
            raw = raw.strip()
            if not raw:
                continue
            try:
                obj = json.loads(raw)
            except Exception:
                continue
            if isinstance(obj, dict) and obj.get("type"):
                entries.append(obj)
    return entries


def delete_session_log(sid: str) -> None:
    """删除指定会话的日志文件（在删除会话时一并调用）。"""
    with _session_logs_lock:
        path = _session_log_path(sid)
        if path.exists():
            try:
                path.unlink()
            except OSError:
                pass


def append_session_messages(sid: str, messages: list) -> bool:
    """向指定会话追加若干条消息（{role, content, events, ts}），并更新 updated_at。

    ts 为消息发出时刻的毫秒级时间戳（epoch ms），用于聊天窗口的时间分隔；
    调用方未提供时按当前时刻补齐，旧消息保持无 ts 以兼容历史数据。
    """
    if not messages:
        return False
    data = _load_sessions()
    now_ms = int(time.time() * 1000)
    for s in data.get("sessions", []):
        if s["id"] == sid:
            msgs = s.setdefault("messages", [])
            next_mid = max((m.get("mid", 0) for m in msgs), default=0)
            for m in messages:
                next_mid += 1
                entry = {"mid": next_mid, "role": m["role"], "content": m.get("content", "")}
                entry["ts"] = int(m["ts"]) if m.get("ts") else now_ms
                if m.get("events"):
                    entry["events"] = m["events"]
                if m.get("attachments"):
                    entry["attachments"] = m["attachments"]
                if m.get("reasoning_content"):
                    entry["reasoning_content"] = m["reasoning_content"]
                # 本轮配置快照（检索模式/联网/深度思考）：重发与恢复历史时复用
                if m.get("options"):
                    entry["options"] = m["options"]
                msgs.append(entry)
            s["updated_at"] = _now_iso()
            _save_sessions(data)
            return True
    return False


def is_session_ext_key_referenced(sid: str, key: str) -> bool:
    """该 SessionFiles key 是否被会话中任一已持久化消息的附件引用。

    输入框外部附件点 x 移除时据此决定能否删盘：只要历史气泡（含同名同内容
    被重复拖入发送）还引用该 key，文件必须保留，否则历史气泡双击无法回读。
    内存中的未发送芯片不参与判定——点 x 时前端已先行移除该芯片。
    """
    if not sid or not key:
        return False
    data = _load_sessions()
    for s in data.get("sessions", []):
        if s.get("id") != sid:
            continue
        for m in s.get("messages", []):
            for a in (m.get("attachments") or []):
                if isinstance(a, dict) and a.get("key") == key:
                    return True
        return False
    return False


def mark_missing_session_media(sess: dict) -> None:
    """为会话消息事件中的媒体项补充 missing 标记（磁盘上已不存在）。

    只修改本次请求的响应副本，不写回磁盘：前端据此跳过实际媒体加载，
    避免打开历史大会话时对已删除文件发起大量必然 404 的图片/视频请求。
    同一路径只做一次存在性判断。
    """
    if not isinstance(sess, dict):
        return
    sid = sess.get("id") or ""
    dir_name = sess.get("assets_dir") or ""
    asset_root = (ASSETS_DIR / dir_name) if dir_name else None
    seen = {}
    for m in sess.get("messages", []):
        if not isinstance(m, dict):
            continue
        for ev in (m.get("events") or []):
            meta = ev.get("metadata") if isinstance(ev, dict) else None
            if not isinstance(meta, dict):
                continue
            for field in ("images", "videos", "audios"):
                for it in (meta.get(field) or []):
                    if not isinstance(it, dict):
                        continue
                    rel = it.get("path")
                    if not isinstance(rel, str) or not rel:
                        continue
                    if rel.startswith("/") or ".." in rel:
                        continue
                    base = (SESSION_FILES_DIR / sid if it.get("storage") == "temp"
                            else asset_root)
                    if base is None:
                        continue
                    key = (str(base), rel)
                    ok = seen.get(key)
                    if ok is None:
                        try:
                            ok = (base / rel).is_file()
                        except OSError:
                            ok = False
                        seen[key] = ok
                    if not ok:
                        it["missing"] = True


def _message_temp_media_keys(m: dict) -> set:
    """消息事件里所有 storage=temp 的生成结果路径。"""
    keys = set()
    for ev in (m.get("events") or []):
        if not isinstance(ev, dict):
            continue
        meta = ev.get("metadata")
        if not isinstance(meta, dict):
            continue
        for field in ("images", "videos", "audios"):
            for item in (meta.get(field) or []):
                if (isinstance(item, dict) and item.get("path")
                        and item.get("storage") == "temp"):
                    keys.add(str(item["path"]))
    return keys


def _message_references_key(m: dict, key: str) -> bool:
    """消息是否仍引用某个 SessionFiles key（附件 / 临时结果 / 输出 / 正文）。"""
    for a in (m.get("attachments") or []):
        if isinstance(a, dict) and a.get("key") == key:
            return True
    if key in _message_temp_media_keys(m):
        return True
    for ev in (m.get("events") or []):
        if isinstance(ev, dict) and key in unquote(str(ev.get("output") or "")):
            return True
    return key in unquote(str(m.get("content") or ""))


def is_temp_media_key_referenced(sid: str, key: str) -> bool:
    """该临时媒体 key 是否仍被会话中任一持久化消息引用。"""
    if not sid or not key:
        return False
    data = _load_sessions()
    for s in data.get("sessions", []):
        if s.get("id") != sid:
            continue
        for m in s.get("messages", []):
            if _message_references_key(m, key):
                return True
        return False
    return False


def remove_messages_referencing_temp_keys(sid: str, keys) -> int:
    """删除引用指定临时媒体 key 的 assistant 消息，返回移除条数。

    只处理 role=assistant 且事件里存在 storage=temp 的命中结果；
    用户消息与资产结果（storage=asset）一律保留。用于删除聊天气泡后，
    避免重开会话时仍渲染指向已删文件的失效卡片。
    """
    key_set = {str(k).strip() for k in (keys or []) if str(k).strip()}
    if not sid or not key_set:
        return 0
    with _sessions_lock:
        data = _load_sessions()
        removed = 0
        for s in data.get("sessions", []):
            if s.get("id") != sid:
                continue
            kept = []
            for m in s.get("messages", []):
                if (m.get("role") == "assistant"
                        and (_message_temp_media_keys(m) & key_set)):
                    removed += 1
                    continue
                kept.append(m)
            if removed:
                s["messages"] = kept
                s["updated_at"] = _now_iso()
                _save_sessions(data)
            break
        return removed


def generate_session_name(user_text: str, ai_text: str) -> str:
    """调用 LLM 根据首条对话生成简洁的会话标题（不超过 20 字）。失败时用用户问题截断。"""
    try:
        messages = [
            {"role": "system", "content": prompts.SESSION_TITLE_SYSTEM},
            {"role": "user", "content": prompts.session_title_user_prompt(user_text, ai_text)},
        ]
        name = (app_core.call_llm(messages, max_tokens=64) or "").strip()
        name = name.strip('"\'《》「』').splitlines()[0].strip()
        return (name[:20]) if name else (user_text[:20] or "新会话")
    except Exception as e:
        print(f"[会话] 自动命名失败：{e}")
        return (user_text[:20] or "新会话")


def _persist_session_messages(session_id, query, answer_text, events=None, attachments=None,
                              reasoning_content="", allow_empty_answer=False, options=None,
                              auto_name=True, user_ts=None):
    """把一轮问答持久化到会话；若是首条对话则用 LLM 自动命名。

    自动命名在后台线程执行（见 _auto_name_session）：本地慢模型调用可能耗时
    数十秒，不得阻塞调用方（流式事件循环）或推迟本轮 done。

    allow_empty_answer：用户停止本轮时没有完整回答，仍需把用户消息写入会话，
    保证下一轮（以及重启后）仍能带上被中断问题的上下文；此时不写 assistant 消息、
    也不触发自动命名，避免把空回答当成完整回复。
    options：本轮生效的检索模式/联网搜索/深度思考配置快照，随用户消息存储，
    供气泡「重发」或恢复历史后原样复用。
    user_ts：用户消息发出时刻的毫秒级时间戳（前端 Date.now()）；缺省取当前时刻。
    助手消息的 ts 取本轮持久化时刻（即回答结束时刻），供聊天窗口时间分隔使用。
    auto_name：手动停止的轮次虽有部分输出，但不适合据此生成会话标题，
    调用方传 False 跳过首次自动命名。
    """
    if not session_id or not query.strip():
        return
    if not answer_text and not allow_empty_answer:
        return
    sess = get_session(session_id)
    # 以「是否已有完整回答」判断首轮：被停止的轮次只落了用户消息，
    # 不能因此跳过首次自动命名，否则该会话会长期停留在「新会话」。
    was_first_answer = (sess is not None) and not any(
        m.get("role") == "assistant" for m in sess.get("messages", []))
    now_ms = int(time.time() * 1000)
    user_msg = {"role": "user", "content": query,
                "ts": int(user_ts) if user_ts else now_ms}
    if attachments:
        user_msg["attachments"] = attachments
    if options:
        user_msg["options"] = options
    msgs = [user_msg]
    if answer_text:
        ai_msg = {"role": "assistant", "content": answer_text, "events": events or [],
                  "ts": now_ms}
        if reasoning_content:
            ai_msg["reasoning_content"] = reasoning_content
        msgs.append(ai_msg)
    append_session_messages(session_id, msgs)
    if auto_name and was_first_answer and answer_text:
        # 自动命名要再调一次 LLM：本地慢模型可能耗时数十秒甚至更久，
        # 必须在后台线程执行——既不能阻塞共享的流式事件循环，也不能推迟本轮 done。
        threading.Thread(
            target=_auto_name_session,
            args=(session_id, query, answer_text),
            name="session-auto-name",
            daemon=True,
        ).start()


def _auto_name_session(session_id, query, answer_text):
    """后台线程：调用 LLM 生成会话标题并重命名（失败仅打印，不影响问答收尾）。"""
    try:
        new_name = generate_session_name(query, answer_text)
        if new_name:
            rename_session(session_id, new_name)
            print(f"[会话] 自动命名：{new_name}")
    except Exception as e:
        print(f"[会话] 自动命名失败：{type(e).__name__}: {e}")
