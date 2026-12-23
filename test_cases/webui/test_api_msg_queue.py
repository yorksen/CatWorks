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
"""webui.api_msg_queue 消息队列接口测试。

覆盖 specs/done/消息排队与强行插入.md 的验收标准：
- 入队/列表（顺序稳定）/重排/删除/取出；
- 取出时 ext 附件副本移回 SessionFiles/<sid>/ 并生成新 key，旧 key 不受影响；
- 知识库/资产失效时 take 返回 409 且条目保留；
- sid/item_id 校验与路径穿越防护；
- 队列随会话目录持久化，可跨请求恢复。
"""

import json
import re
import sys
import types
from pathlib import Path
from urllib.parse import urlparse

import pytest

try:
    import sources.webui.api_msg_queue as mq
except ModuleNotFoundError:
    # 本地开发环境可能缺少 dashscope 等可选依赖，导致 webui 包 __init__ 的重量级
    # 导入链失败；这里补空模块并绕过包 __init__ 直接加载本模块（CI 依赖齐全时不会走到这里）。
    for _name in ("dashscope",):
        if _name not in sys.modules:
            sys.modules[_name] = types.ModuleType(_name)
    _root = Path(__file__).resolve().parents[2]
    if "sources.webui" not in sys.modules:
        _pkg = types.ModuleType("sources.webui")
        _pkg.__path__ = [str(_root / "sources" / "webui")]
        sys.modules["sources.webui"] = _pkg
    import sources.webui.api_msg_queue as mq


class Handler(mq.MsgQueueApiMixin):
    def __init__(self, path="/"):
        self.path = path
        self.responses = []

    def _send_json(self, obj, status=200):
        self.responses.append((obj, status))

    def call(self, path, body=None):
        # 模拟真实 Handler：self.path 保留查询串（供 _parsed_query 使用），
        # 路由匹配只用 urlparse 后的 path 部分。
        self.path = path
        p = urlparse(path).path
        data = json.dumps(body or {}).encode("utf-8")
        if p == "/api/msg_queue":
            self._route_get_msg_queue(p)
        else:
            self._route_post_msg_queue(p, data)
        return self.responses[-1]


@pytest.fixture()
def env(tmp_path, monkeypatch):
    root = tmp_path / "SessionFiles"
    src = tmp_path / "Wiki" / "source"
    assets = tmp_path / "Wiki" / "assets"
    for p in (root, src, assets):
        p.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(mq, "SESSION_FILES_DIR", root)
    monkeypatch.setattr(mq, "_source_dir", lambda: src)
    monkeypatch.setattr(mq, "_asset_exists", lambda sid, name: (assets / sid / name).exists())
    monkeypatch.setattr(mq, "_get_session", lambda sid: {"id": sid} if sid in ("s1", "s2") else None)
    monkeypatch.setattr(mq, "_ext_key_re",
                        lambda: re.compile(r'^[^\\/:*?"<>|\s]{1,160}$'))
    monkeypatch.setattr(mq, "_atomic_write_text", _write_text)
    monkeypatch.setattr(mq, "_session_ext_dir", lambda sid: _ensure(root / sid))
    monkeypatch.setattr(mq, "_save_session_ext_file", _fake_save(root))
    (assets / "s1").mkdir(parents=True, exist_ok=True)
    return {"root": root, "src": src, "assets": assets}


def _ensure(path):
    path.mkdir(parents=True, exist_ok=True)
    return path


def _write_text(path, text):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(text, encoding="utf-8")


def _fake_save(root):
    def save(sid, name, text):
        d = _ensure(root / sid)
        key = f"{Path(name).stem}.abcd1234.md"
        (d / key).write_text(text, encoding="utf-8")
        return key
    return save


def add(h, text="", attachments=None, sid="s1", options=None):
    obj, status = h.call("/api/msg_queue/items", {
        "sid": sid, "text": text, "attachments": attachments or [],
        "options": options or {"mode": "vector", "web_search": True, "deep_think": "high"},
    })
    assert status == 200 and obj["ok"], obj
    return obj["item"]["id"]


def listing(h, sid="s1"):
    obj, status = h.call(f"/api/msg_queue?sid={sid}")
    assert status == 200 and obj["ok"], obj
    return obj["items"]


def test_add_list_reorder_delete(env):
    h = Handler()
    a = add(h, "第一条")
    b = add(h, "第二条")
    c = add(h, "第三条")
    items = listing(h)
    assert [i["text"] for i in items] == ["第一条", "第二条", "第三条"]
    assert items[0]["options"] == {"mode": "vector", "web_search": True, "deep_think": "high"}

    obj, status = h.call("/api/msg_queue/reorder", {"sid": "s1", "ids": [c, a, b]})
    assert status == 200 and obj["ok"]
    assert [i["text"] for i in listing(h)] == ["第三条", "第一条", "第二条"]

    h.path = f"/api/msg_queue/items?sid=s1&id={a}"
    assert h._route_delete_msg_queue("/api/msg_queue/items") is True
    assert [i["text"] for i in listing(h)] == ["第三条", "第二条"]


def test_take_ext_copies_back_with_new_key(env):
    sid = "s1"
    src_dir = _ensure(env["root"] / sid)
    key = "报告.abcd1234.md"
    src = src_dir / key
    src.write_text("# 标题\n正文内容", encoding="utf-8")

    h = Handler()
    item_id = add(h, "看下这个", [{"name": "报告.md", "kind": "ext", "key": key, "text": "# 标题\n正文内容"}])
    queue_file = mq._queue_root(sid) / item_id / "files" / key
    assert queue_file.is_file(), "入队时应复制 ext 副本"

    obj, status = h.call(f"/api/msg_queue/items/{item_id}/take", {"sid": sid})
    assert status == 200 and obj["ok"], obj
    att = obj["attachments"][0]
    assert att["name"] == "报告.md" and att["kind"] == "ext"
    assert att["key"] != key, "取出必须生成新 key，避免与历史引用互相影响"
    assert "正文内容" in att["text"]
    assert src.is_file(), "原文件不应被移动或删除"
    assert (src_dir / att["key"]).is_file()
    assert not (mq._queue_root(sid) / item_id).exists()
    assert listing(h) == []


def test_take_missing_asset_keeps_item(env):
    h = Handler()
    item_id = add(h, "看图", [{"name": "不存在.png", "kind": "asset", "image": True}])
    obj, status = h.call(f"/api/msg_queue/items/{item_id}/take", {"sid": "s1"})
    assert status == 409 and not obj["ok"]
    assert obj["missing"][0]["name"] == "不存在.png"
    assert [i["id"] for i in listing(h)] == [item_id], "失效附件不得静默丢弃条目"


def test_kb_missing_on_take(env):
    h = Handler()
    item_id = add(h, "", [{"name": "缺失知识库.md", "kind": "in"}])
    obj, status = h.call(f"/api/msg_queue/items/{item_id}/take", {"sid": "s1"})
    assert status == 409 and obj["missing"][0]["kind"] == "in"


def test_kb_reference_no_copy_and_rename_fails_take(env):
    """ST-MQ-15：知识库附件只存引用不复制；删除/改名后再取出返回 409 且条目保留。"""
    sid = "s1"
    kb = env["src"] / "b.md"
    kb.write_text("知识库正文", encoding="utf-8")
    h = Handler()
    item_id = add(h, "看知识库", [{"name": "b.md", "kind": "in"}])

    meta = json.loads((mq._queue_root(sid) / item_id / "meta.json").read_text(encoding="utf-8"))
    assert meta["attachments"][0]["kind"] == "in"
    assert not (mq._queue_root(sid) / item_id / "files").exists(), "知识库附件不得复制副本"

    kb.rename(env["src"] / "b-renamed.md")   # 删除或改名等价于引用失效
    obj, status = h.call(f"/api/msg_queue/items/{item_id}/take", {"sid": sid})
    assert status == 409 and not obj["ok"]
    assert obj["missing"] == [{"name": "b.md", "kind": "in", "orig": "ext"}]
    assert [i["id"] for i in listing(h)] == [item_id], "失效附件不得静默丢弃条目"


def test_asset_reference_no_copy_and_delete_fails_take(env):
    """ST-MQ-16：资产附件只存名称引用不复制；源文件删除后再取出返回 409 且条目保留。"""
    sid = "s1"
    asset = env["assets"] / sid / "报告.md"
    asset.write_text("资产正文", encoding="utf-8")
    h = Handler()
    item_id = add(h, "看资产", [{"name": "报告.md", "kind": "asset"}])

    meta = json.loads((mq._queue_root(sid) / item_id / "meta.json").read_text(encoding="utf-8"))
    assert meta["attachments"][0]["kind"] == "asset"
    assert not (mq._queue_root(sid) / item_id / "files").exists(), "资产附件不得复制副本"

    asset.unlink()
    obj, status = h.call(f"/api/msg_queue/items/{item_id}/take", {"sid": sid})
    assert status == 409 and not obj["ok"]
    assert obj["missing"] == [{"name": "报告.md", "kind": "asset", "orig": "ext"}]
    assert [i["id"] for i in listing(h)] == [item_id], "失效附件不得静默丢弃条目"


def test_asset_folder_roundtrip(env):
    h = Handler()
    _ensure(env["assets"] / "s1" / "folder")
    files = [{"name": "a.md", "path": "folder/a.md", "md": "# A", "type": "text", "size": 3}]
    item_id = add(h, "", [{"name": "folder", "kind": "asset-folder", "files": files}])
    obj, status = h.call(f"/api/msg_queue/items/{item_id}/take", {"sid": "s1"})
    assert status == 200 and obj["ok"], obj
    assert obj["attachments"][0]["files"][0]["md"] == "# A"


def test_take_for_edit_bypasses_execution_lock(env, monkeypatch):
    """排队消息尚未执行：会话执行期间仍可取出编辑；发送路径仍返回 409 busy。"""
    h = Handler()
    item_id = add(h, "排队中")
    fake = types.ModuleType("sources.webui.execution_lock")
    fake.is_locked = lambda sid: True
    monkeypatch.setitem(sys.modules, "sources.webui.execution_lock", fake)

    # 发送/强行插入：保留执行权预检，冲突时条目与附件不丢
    obj, status = h.call(f"/api/msg_queue/items/{item_id}/take", {"sid": "s1"})
    assert status == 409 and obj["code"] == "busy"
    assert [i["id"] for i in listing(h)] == [item_id]

    # 编辑：只取回输入框、不发起请求，不应被会话执行状态拦截
    obj, status = h.call(f"/api/msg_queue/items/{item_id}/take",
                         {"sid": "s1", "purpose": "edit"})
    assert status == 200 and obj["ok"], obj
    assert obj["text"] == "排队中"
    assert listing(h) == []


def test_invalid_params_and_traversal(env):
    h = Handler()
    obj, status = h.call("/api/msg_queue/items", {"sid": "../x", "text": "hi"})
    assert status == 400
    obj, status = h.call("/api/msg_queue?sid=s1")
    assert status == 200
    obj, status = h.call("/api/msg_queue/items/..%2f..%2fx/take", {"sid": "s1"})
    assert status == 400
    h.path = "/api/msg_queue/items?sid=s1&id=" + "a" * 8
    assert h._route_delete_msg_queue("/api/msg_queue/items") is True
    assert h.responses[-1][1] == 404


def test_order_persisted_on_disk(env):
    h = Handler()
    a = add(h, "A")
    b = add(h, "B")
    order_file = mq._queue_root("s1") / "order.json"
    assert json.loads(order_file.read_text(encoding="utf-8")) == [a, b]
    # 新的 Handler（模拟重启后再次读取）仍返回同一顺序
    h2 = Handler()
    assert [i["id"] for i in listing(h2)] == [a, b]


def test_resend_ref_attachments_round_trip(env):
    """气泡「重发」入队的 ref 附件：知识库/资产只存引用，外部文件复制并换 key。"""
    h = Handler()
    (env["src"] / "知识库文档.md").write_text("kb", encoding="utf-8")
    (env["assets"] / "s1" / "报告.md").write_text("asset", encoding="utf-8")
    ext_dir = _ensure(env["root"] / "s1")
    (ext_dir / "外部.md").write_text("正文", encoding="utf-8")
    item = add(h, "重发问题", attachments=[
        {"name": "知识库文档.md", "kind": "ref", "orig": "in"},
        {"name": "报告.md", "kind": "ref", "orig": "asset"},
        {"name": "外部.md", "kind": "ref", "orig": "ext", "key": "外部.md"},
    ])
    obj, status = h.call(f"/api/msg_queue/items/{item}/take", {"sid": "s1"})
    assert status == 200 and obj["ok"], obj
    got = {(a["name"], a["kind"], a.get("orig")): a for a in obj["attachments"]}
    assert got[("知识库文档.md", "ref", "in")]
    assert got[("报告.md", "ref", "asset")]
    ext_att = got[("外部.md", "ref", "ext")]
    # 外部文件被复制到队列后又移回会话目录，key 换成新名，正文不变
    assert ext_att["key"] != "外部.md"
    assert (ext_dir / ext_att["key"]).read_text(encoding="utf-8") == "正文"


def test_resend_ref_attachment_missing_keeps_item(env):
    """重发的引用附件已失效时返回 409，条目保留在队列中。"""
    h = Handler()
    item = add(h, "重发问题", attachments=[
        {"name": "已删除文档.md", "kind": "ref", "orig": "in"},
    ])
    obj, status = h.call(f"/api/msg_queue/items/{item}/take", {"sid": "s1"})
    assert status == 409 and not obj["ok"]
    assert [i["id"] for i in listing(h)] == [item]
