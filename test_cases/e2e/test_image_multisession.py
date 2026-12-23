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
"""e2e 链路：图片资产、外部参考图与多会话隔离。

覆盖 spec：《图片资产与图片参考.md》《图像生成与编辑工具.md》。

链路：创建会话 → 上传图片资产（原样落盘 + 资产树 + /content 图片元信息）
→ 拖入外部图片（/api/context/parse 落盘 SessionFiles + /api/session_ext_image 回读）
→ 以 image-asset / image-ext 引用发起流式问答（resolve_ref_docs 得 image_path）
→ 两会话并发上传与解析互不影响。仅 mock react_agent.stream_query。
"""

import json
import threading

from sources.agents import react_agent
from sources.webui import sessions as sessions_mod


def _upload_image(helpers, sid, name, data, task_id):
    return helpers.post_multipart(
        f"/api/assets/{sid}/upload",
        [(name, data)],
        fields={"task_id": task_id})


def test_图片资产与外部参考图全链路(e2e_ws, helpers, agent_stub, png_bytes):
    png = png_bytes
    sid = helpers.post_json("/api/sessions", {"name": "画画"}).json["session"]["id"]

    # 1) 上传图片资产：原样落盘、资产树可见、/content 返回 type=image
    h = _upload_image(helpers, sid, "cat.png", png, "e2e-img-1")
    assert h.result["ok"] is True
    assert h.result["uploaded"] == ["cat.png"]
    root = e2e_ws.assets / sessions_mod.get_session(sid)["assets_dir"]
    assert (root / "cat.png").read_bytes() == png

    h = helpers.get_json(f"/api/assets/{sid}/tree")
    assert [n["name"] for n in h.json["tree"]] == ["cat.png"]

    h = helpers.get_json(f"/api/assets/{sid}/content?path=cat.png")
    assert h.json["type"] == "image" and "md" not in h.json
    assert h.json["size"] == len(png)

    # 2) 拖入外部图片：解析落盘 SessionFiles，按 sid+key 回读原始字节
    h = helpers.post_multipart(
        "/api/context/parse",
        [("ref.png", png)],
        fields={"session_id": sid, "task_id": "e2e-parse-img"})
    res = helpers.parse_ndjson(h.wfile.getvalue())[-1]
    key = res["docs"][0]["key"]
    assert res["docs"][0]["image"] is True
    ext_dir = e2e_ws.session_files / sid
    assert (ext_dir / key).read_bytes() == png

    h = helpers.get_json(f"/api/session_ext_image?sid={sid}&key={key}")
    assert ("Content-Type", "image/png") in h.headers_sent
    assert h.wfile.getvalue() == png

    # 3) 引用图片发起流式问答：resolve_ref_docs 产出 image_path（不读正文）
    h = helpers.post_json("/api/ask/stream", {
        "query": "把猫换成狗",
        "session_id": sid,
        "external_docs": [
            {"name": "cat.png", "ref": True, "kind": "asset"},
            {"name": "ref.png", "ref": True, "kind": "ext", "key": key},
        ],
        "msg_attachments": [
            {"name": "cat.png", "kind": "asset"},
            {"name": "ref.png", "kind": "ext", "key": key},
        ],
    })
    assert h.status == 200
    docs = agent_stub["stream"][0]["external_docs"]
    kinds = {d["kind"] for d in docs}
    assert kinds == {"image-asset", "image-ext"}
    for d in docs:
        assert d["image_path"]
        assert "PNG" not in d["text"]

    # 首条问答触发自动命名（后台线程执行），资产被整体迁移到新目录，图片仍随行
    assert helpers.wait_until(
        lambda: sessions_mod.get_session(sid)["assets_dir"] != "画画")
    sess = sessions_mod.get_session(sid)
    new_root = e2e_ws.assets / sess["assets_dir"]
    assert (new_root / "cat.png").read_bytes() == png
    assert not root.exists()

    # 4) 附件元信息随消息持久化（图片 chip 恢复依据）
    assert sess["messages"][0]["attachments"][0]["name"] == "cat.png"
    assert sess["messages"][0]["attachments"][1]["key"] == key


def test_两会话并发上传与解析互相隔离(e2e_ws, helpers, png_bytes):
    png = png_bytes
    sid_a = helpers.post_json("/api/sessions", {"name": "甲"}).json["session"]["id"]
    sid_b = helpers.post_json("/api/sessions", {"name": "乙"}).json["session"]["id"]
    assert sid_a != sid_b

    barrier = threading.Barrier(2)
    errors = []

    def work(sid, tag):
        try:
            barrier.wait()
            _upload_image(helpers, sid, "same.png", png, f"up-{tag}")
            h = helpers.post_multipart(
                "/api/context/parse", [("same.png", png)],
                fields={"session_id": sid, "task_id": f"parse-{tag}"})
            assert helpers.parse_ndjson(h.wfile.getvalue())[-1]["docs"][0]["image"] is True
        except Exception as e:  # pragma: no cover
            errors.append(e)

    ts = [threading.Thread(target=work, args=(sid, t))
          for sid, t in ((sid_a, "a"), (sid_b, "b"))]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert not errors

    root_a = e2e_ws.assets / sessions_mod.get_session(sid_a)["assets_dir"]
    root_b = e2e_ws.assets / sessions_mod.get_session(sid_b)["assets_dir"]
    assert (root_a / "same.png").read_bytes() == png
    assert (root_b / "same.png").read_bytes() == png
    # 资产树与 SessionFiles 均按会话隔离
    names_a = [n["name"] for n in helpers.get_json(
        f"/api/assets/{sid_a}/tree").json["tree"]]
    names_b = [n["name"] for n in helpers.get_json(
        f"/api/assets/{sid_b}/tree").json["tree"]]
    assert names_a == ["same.png"] and names_b == ["same.png"]
    assert any((e2e_ws.session_files / sid_a).iterdir())
    assert any((e2e_ws.session_files / sid_b).iterdir())


def test_流式回答图片事件只属于本会话(e2e_ws, helpers, monkeypatch):
    """AC-32：A、B 两会话各自流式返回的事件互不串台。"""
    # 禁止后台自动命名线程在 fixture 撤销路径后写入真实 Workspace
    monkeypatch.setattr(sessions_mod, "_auto_name_session", lambda *a, **k: None)
    sid_a = helpers.post_json("/api/sessions", {"name": "A会话"}).json["session"]["id"]
    sid_b = helpers.post_json("/api/sessions", {"name": "B会话"}).json["session"]["id"]

    async def fake_stream_query(query, **kwargs):
        tag = kwargs.get("session_id")
        yield {"type": "tool_call", "tool": "generate_image", "input": "小狗"}
        yield {"type": "tool_result", "tool": "generate_image",
               "output": f"已生成图片：images/{tag}.png",
               "metadata": {"tool": "generate_image",
                            "images": [{"path": f"images/{tag}.png"}]}}
        yield {"type": "finalize_answer", "text": f"完成 {tag}"}
        yield {"type": "done", "metadata": [{"tool": "generate_image"}],
               "file_ops": [f"images/{tag}.png"], "token_usage": {}}

    monkeypatch.setattr(react_agent, "stream_query", fake_stream_query)

    out = {}

    def ask(sid):
        h = helpers.post_json("/api/ask/stream",
                              {"query": "画一只狗", "session_id": sid, "mode": "none"})
        out[sid] = helpers.parse_sse(h.wfile.getvalue())

    ts = [threading.Thread(target=ask, args=(sid,)) for sid in (sid_a, sid_b)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()

    for sid in (sid_a, sid_b):
        events = out[sid]
        images = [img["path"] for e in events if e["type"] == "tool_result"
                  for img in (e["metadata"] or {}).get("images", [])]
        assert images == [f"images/{sid}.png"]
        done = [e for e in events if e["type"] == "done"][0]
        assert done["file_ops"] == [f"images/{sid}.png"]
        # 会话日志只记录本会话的工具事件
        log_entries = sessions_mod.read_session_log(sid)
        assert {e.get("result") for e in log_entries if e["type"] == "tool_result"} \
            == {f"已生成图片：images/{sid}.png"}
