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
"""webui.api_msg_queue — 会话消息队列（等待发送）持久化接口。

存储布局（随会话临时目录一起清理）::

    SessionFiles/<sid>/msg_queue/order.json
    SessionFiles/<sid>/msg_queue/<item_id>/meta.json
    SessionFiles/<sid>/msg_queue/<item_id>/files/<key>   # ext / ref(ext) 附件副本

设计要点：
  - ext key 只允许扁平文件名（见 uploads._EXT_KEY_RE），所以取出（take）时把
    附件副本移回 SessionFiles/<sid>/ 根下并生成新 key，再交给普通发送流程；
  - 知识库文件与资产只存引用，不复制，take 时校验存在性；
  - 队列仅在明确删除/取出时清理，删除会话时随会话目录整体删除。
"""

import json
import re
import shutil
import time
import uuid
from pathlib import Path
from urllib.parse import parse_qs

from sources.core.paths import SESSION_FILES_DIR

_SID_RE = re.compile(r'^[A-Za-z0-9_-]{1,64}$')
_ITEM_ID_RE = re.compile(r'^[A-Za-z0-9_-]{1,32}$')
_TAKE_ROUTE_RE = re.compile(r'^/api/msg_queue/items/([^/]+)/take$')
_QUEUE_DIRNAME = "msg_queue"


class _MissingAttachment(Exception):
    def __init__(self, missing):
        super().__init__("部分附件已失效")
        self.missing = missing


def _valid_sid(sid):
    return isinstance(sid, str) and bool(_SID_RE.match(sid)) and '..' not in sid


def _queue_root(sid):
    return SESSION_FILES_DIR / sid / _QUEUE_DIRNAME


def _get_session(sid):
    """会话存在性判断（主键命中，不读取消息；调用方只做真值判断）。"""
    from .sessions import session_exists
    return session_exists(sid)


def _ext_key_re():
    from .uploads import _EXT_KEY_RE
    return _EXT_KEY_RE


def _atomic_write_text(path, text):
    from .uploads import atomic_write_text
    return atomic_write_text(path, text)


def _save_session_ext_file(sid, name, text):
    from .uploads import save_session_ext_file
    return save_session_ext_file(sid, name, text)


def _session_ext_dir(sid):
    from .uploads import session_ext_dir
    return session_ext_dir(sid)


def _read_json(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return default


def _load_order(root):
    raw = _read_json(root / "order.json", [])
    if not isinstance(raw, list):
        return []
    out = []
    for i in raw:
        if isinstance(i, str) and _ITEM_ID_RE.match(i) and i not in out:
            out.append(i)
    return out


def _save_order(root, ids):
    root.mkdir(parents=True, exist_ok=True)
    _atomic_write_text(root / "order.json", json.dumps(ids, ensure_ascii=False))


def _item_dir(root, item_id):
    return root / item_id


def _unique_key(key):
    """为取出的附件生成新的扁平 key（保留原 stem 以便按名回溯）。"""
    p = Path(key)
    stem = p.stem[:110]
    suffix = p.suffix if 0 < len(p.suffix) <= 12 else ""
    return f"{stem}.{uuid.uuid4().hex[:8]}{suffix}"


def _clean_files(value):
    """清洗 asset-folder 的 files 元数据（仅保留前端重建胶囊所需字段）。"""
    out = []
    if not isinstance(value, list):
        return out
    for f in value:
        if not isinstance(f, dict):
            continue
        name = str(f.get("name") or "").strip()
        if not name:
            continue
        entry = {"name": name, "md": str(f.get("md") or "")}
        if isinstance(f.get("size"), (int, float)):
            entry["size"] = int(f["size"])
        if f.get("type"):
            entry["type"] = str(f["type"])
        rel = str(f.get("path") or "").strip()
        if rel:
            entry["path"] = rel
        out.append(entry)
    return out


def _stage_attachment(sid, item_dir, att):
    """把一条附件写入队列目录，返回 meta 条目；文件缺失时抛 _MissingAttachment。"""
    kind = str(att.get("kind") or "ext").strip()
    name = str(att.get("name") or "").strip()
    meta = {"name": name, "kind": kind}
    if isinstance(att.get("size"), (int, float)) and att["size"] >= 0:
        meta["size"] = int(att["size"])
    if att.get("media"):
        meta["media"] = True
    if att.get("image"):
        meta["image"] = True
    if kind == "ref":
        meta["orig"] = str(att.get("orig") or "ext").strip() or "ext"
    if kind == "in":
        return meta
    if kind == "asset-folder":
        meta["files"] = _clean_files(att.get("files"))
        return meta
    if kind == "asset":
        text = att.get("text")
        if isinstance(text, str) and text:
            meta["text"] = text
        return meta

    key = str(att.get("key") or "").strip()
    text = att.get("text") if isinstance(att.get("text"), str) else ""
    orig = meta.get("orig") or "ext"
    # 引用型且来源不是外部文件：只存引用，不复制
    if kind == "ref" and orig != "ext":
        if key and _ext_key_re().match(key):
            meta["key"] = key
        return meta

    src_dir = _session_ext_dir(sid)
    src = src_dir / key if key and _ext_key_re().match(key) else None
    if src is not None and not src.is_file():
        src = None
    if src is None:
        # 无可用落盘副本时尝试用携带文本重建（部分粘贴/解析结果没有 key）
        if text.strip():
            newkey = _save_session_ext_file(sid, name or "附件", text)
            if not newkey:
                raise _MissingAttachment([{"name": name, "kind": kind}])
            key, src = newkey, src_dir / newkey
        else:
            raise _MissingAttachment([{"name": name, "kind": kind}])
    dst = item_dir / "files" / key
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)
    meta["key"] = key
    if key.lower().endswith(".md"):
        meta["has_text"] = True
    return meta


def _source_dir():
    """知识库源目录（延迟导入，避免接口层拉起沉重依赖）。"""
    from sources.core.app_core import SOURCE_DIR
    return SOURCE_DIR


def _asset_exists(sid, name):
    """校验资产引用是否仍存在（延迟导入，避免接口层拉起沉重依赖）。"""
    from .assets import _assets_root
    root = _assets_root(sid)
    return bool(root) and (root / name).exists()


def _check_attachment(sid, item_dir, meta, missing):
    """take 前的存在性校验（不改动任何文件）。返回 True 表示可用。"""
    kind = str(meta.get("kind") or "ext")
    name = str(meta.get("name") or "")
    orig = str(meta.get("orig") or "ext")
    if kind == "in" or (kind == "ref" and orig == "in"):
        if not (_source_dir() / name).is_file():
            missing.append({"name": name, "kind": kind, "orig": orig})
            return False
        return True
    if kind in ("asset", "asset-folder") or (kind == "ref" and orig in ("asset", "asset-folder")):
        if not _asset_exists(sid, name):
            missing.append({"name": name, "kind": kind, "orig": orig})
            return False
        return True
    key = str(meta.get("key") or "")
    if key and not (item_dir / "files" / key).is_file():
        missing.append({"name": name, "kind": kind, "orig": orig})
        return False
    return True


def _restore_attachment(sid, item_dir, meta):
    """把一条附件恢复成前端发送载荷（ext 副本移动到会话根目录并换新 key）。"""
    kind = str(meta.get("kind") or "ext")
    out = {"name": meta.get("name", ""), "kind": kind}
    for k in ("size", "media", "image", "orig"):
        if k in meta:
            out[k] = meta[k]
    if kind == "in":
        return out
    if kind == "asset-folder":
        out["files"] = meta.get("files") or []
        return out
    if kind == "asset":
        if meta.get("text"):
            out["text"] = meta["text"]
        return out
    orig = str(meta.get("orig") or "ext")
    if kind == "ref" and orig != "ext":
        if meta.get("key"):
            out["key"] = meta["key"]
        return out
    key = str(meta.get("key") or "")
    if not key:
        return out
    src = item_dir / "files" / key
    if src.is_file():
        newkey = _unique_key(key)
        shutil.move(str(src), str(_session_ext_dir(sid) / newkey))
        out["key"] = newkey
        if meta.get("has_text"):
            try:
                out["text"] = (_session_ext_dir(sid) / newkey).read_text(encoding="utf-8")
            except Exception:
                out["text"] = ""
    else:
        out["key"] = key
    if meta.get("text"):
        out["text"] = meta["text"]
    return out


def _summary(item_id, meta):
    atts = []
    for a in meta.get("attachments") or []:
        if not isinstance(a, dict):
            continue
        entry = {"name": a.get("name", ""), "kind": a.get("kind", "ext")}
        if "size" in a:
            entry["size"] = a["size"]
        if "orig" in a:
            entry["orig"] = a["orig"]
        atts.append(entry)
    options = meta.get("options") if isinstance(meta.get("options"), dict) else {}
    return {
        "id": item_id,
        "text": str(meta.get("text") or ""),
        "options": {
            "mode": str(options.get("mode") or "auto"),
            "web_search": bool(options.get("web_search")),
            "deep_think": str(options.get("deep_think") or "off"),
        },
        "attachments": atts,
        "created_at": meta.get("created_at") or 0,
    }


class MsgQueueApiMixin:
    def _route_get_msg_queue(self, path):
        if path != "/api/msg_queue":
            return False
        sid = (parse_qs(self._parsed_query()).get("sid") or [""])[0]
        if not _valid_sid(sid) or not _get_session(sid):
            self._send_json({"ok": False, "error": "缺少或非法的 sid"}, 400)
            return True
        root = _queue_root(sid)
        order = _load_order(root)
        items = []
        keep = []
        for item_id in order:
            meta = _read_json(_item_dir(root, item_id) / "meta.json", None)
            if not isinstance(meta, dict):
                shutil.rmtree(_item_dir(root, item_id), ignore_errors=True)
                continue
            keep.append(item_id)
            items.append(_summary(item_id, meta))
        # 清理不在 order 中的残留目录（异常退出遗留）
        if root.is_dir():
            for child in root.iterdir():
                if child.is_dir() and child.name not in keep:
                    shutil.rmtree(child, ignore_errors=True)
        if keep != order:
            _save_order(root, keep)
        self._send_json({"ok": True, "items": items})
        return True

    def _route_post_msg_queue(self, path, body):
        if path == "/api/msg_queue/items":
            self._queue_add(body)
            return True
        m = _TAKE_ROUTE_RE.match(path)
        if m:
            self._queue_take(body, m.group(1))
            return True
        if path == "/api/msg_queue/reorder":
            self._queue_reorder(body)
            return True
        return False

    def _route_delete_msg_queue(self, path):
        if path != "/api/msg_queue/items":
            return False
        q = parse_qs(self._parsed_query())
        sid = (q.get("sid") or [""])[0]
        item_id = (q.get("id") or [""])[0]
        if not _valid_sid(sid) or not _get_session(sid):
            self._send_json({"ok": False, "error": "缺少或非法的 sid"}, 400)
            return True
        if not _ITEM_ID_RE.match(item_id or ""):
            self._send_json({"ok": False, "error": "缺少或非法的 id"}, 400)
            return True
        root = _queue_root(sid)
        order = _load_order(root)
        if item_id not in order:
            self._send_json({"ok": False, "error": "消息不存在"}, 404)
            return True
        shutil.rmtree(_item_dir(root, item_id), ignore_errors=True)
        _save_order(root, [i for i in order if i != item_id])
        self._send_json({"ok": True})
        return True

    def _queue_add(self, body):
        data = _read_json_body(body)
        sid = str(data.get("sid") or "").strip()
        if not _valid_sid(sid) or not _get_session(sid):
            self._send_json({"ok": False, "error": "缺少或非法的 sid"}, 400)
            return
        text = str(data.get("text") or "")
        raw_atts = data.get("attachments")
        if not isinstance(raw_atts, list):
            raw_atts = []
        if not text.strip() and not raw_atts:
            self._send_json({"ok": False, "error": "消息为空"}, 400)
            return
        opts = data.get("options") if isinstance(data.get("options"), dict) else {}
        root = _queue_root(sid)
        item_id = uuid.uuid4().hex[:16]
        item_dir = _item_dir(root, item_id)
        item_dir.mkdir(parents=True, exist_ok=True)
        try:
            metas = [_stage_attachment(sid, item_dir, a)
                     for a in raw_atts if isinstance(a, dict)]
        except _MissingAttachment as e:
            shutil.rmtree(item_dir, ignore_errors=True)
            self._send_json({"ok": False, "error": "部分附件已失效",
                             "missing": e.missing}, 400)
            return
        meta = {
            "id": item_id,
            "text": text,
            "options": {
                "mode": str(opts.get("mode") or "auto"),
                "web_search": bool(opts.get("web_search")),
                "deep_think": str(opts.get("deep_think") or "off"),
            },
            "attachments": metas,
            "created_at": int(time.time() * 1000),
        }
        _atomic_write_text(item_dir / "meta.json", json.dumps(meta, ensure_ascii=False))
        order = _load_order(root)
        order.append(item_id)
        _save_order(root, order)
        self._send_json({"ok": True, "item": _summary(item_id, meta)})

    def _queue_take(self, body, item_id):
        data = _read_json_body(body)
        sid = str(data.get("sid") or "").strip()
        # purpose: send（默认，自动续发/强行插入）| edit（仅取回输入框）
        purpose = str(data.get("purpose") or "send").strip()
        if not _valid_sid(sid) or not _get_session(sid):
            self._send_json({"ok": False, "error": "缺少或非法的 sid"}, 400)
            return
        if not _ITEM_ID_RE.match(item_id or ""):
            self._send_json({"ok": False, "error": "缺少或非法的 id"}, 400)
            return
        root = _queue_root(sid)
        item_dir = _item_dir(root, item_id)
        meta = _read_json(item_dir / "meta.json", None)
        if not isinstance(meta, dict):
            self._send_json({"ok": False, "error": "消息不存在"}, 404)
            return
        # 执行权预检：仅真正发送（自动续发/强行插入）需要占用执行权；
        # 编辑只是把尚未执行的排队消息取回输入框、不发起任何请求，必须允许在会话执行期间
        # 取出编辑，否则用户无法在等待回复时修改排队消息。删除接口本身不占用执行权。
        if purpose != "edit":
            from .execution_lock import is_locked
            if is_locked(sid):
                self._send_json({"ok": False, "code": "busy",
                                 "error": "该会话正在执行其他请求，消息已保留在队列"}, 409)
                return
        atts = [a for a in (meta.get("attachments") or []) if isinstance(a, dict)]
        missing = []
        for a in atts:
            _check_attachment(sid, item_dir, a, missing)
        if missing:
            self._send_json({"ok": False, "error": "部分附件已失效",
                             "missing": missing}, 409)
            return
        restored = [_restore_attachment(sid, item_dir, a) for a in atts]
        shutil.rmtree(item_dir, ignore_errors=True)
        order = [i for i in _load_order(root) if i != item_id]
        _save_order(root, order)
        self._send_json({"ok": True, "text": str(meta.get("text") or ""),
                         "options": _summary(item_id, meta)["options"],
                         "attachments": restored})

    def _queue_reorder(self, body):
        data = _read_json_body(body)
        sid = str(data.get("sid") or "").strip()
        ids = data.get("ids")
        if not _valid_sid(sid) or not _get_session(sid):
            self._send_json({"ok": False, "error": "缺少或非法的 sid"}, 400)
            return
        if not isinstance(ids, list) or not all(
                isinstance(i, str) and _ITEM_ID_RE.match(i) for i in ids):
            self._send_json({"ok": False, "error": "ids 非法"}, 400)
            return
        root = _queue_root(sid)
        order = _load_order(root)
        if sorted(ids) != sorted(order):
            self._send_json({"ok": False, "error": "ids 与队列不一致"}, 400)
            return
        _save_order(root, ids)
        self._send_json({"ok": True})

    def _parsed_query(self):
        return self.path.split("?", 1)[1] if "?" in self.path else ""


def _read_json_body(body):
    try:
        data = json.loads(body.decode("utf-8")) if body else {}
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}
