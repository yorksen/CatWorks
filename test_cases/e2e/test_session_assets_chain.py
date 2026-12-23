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
"""e2e 链路 3：会话资产生命周期。

覆盖 spec：《会话资产管理.md》《附件与引用上下文.md》
《外部附件落盘与文档标题标识.md》《会话管理.md》。

链路：创建会话 → multipart 上传 .md（直存）与 python-docx 现场生成的 .docx
（真实转换链路落盘为同名 .md）→ 资产树/内容读取（文档标题标识）
→ 以 ref 引用资产文件发起流式问答（resolve_ref_docs 真实注入引用上下文）
→ /api/context/parse 外部附件解析并落盘 SessionFiles（key 回读）
→ 删除会话后资产目录 / SessionFiles / 会话日志全部清理。
"""

import io
import json

import pytest

from sources.webui import sessions as sessions_mod
from sources.webui import uploads as uploads_mod


def _make_docx_bytes(paragraphs):
    """用 python-docx 现场生成一个真实 .docx 的字节内容。"""
    from docx import Document

    doc = Document()
    for p in paragraphs:
        doc.add_paragraph(p)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


# ---- 资产生命周期全链路 ----

def test_会话资产生命周期(e2e_ws, helpers, agent_stub):
    # 1) 创建会话
    sid = helpers.post_json("/api/sessions", {"name": "旅行"}).json["session"]["id"]
    assets_dir = e2e_ws.assets / "旅行"
    assert assets_dir.is_dir()

    # 2) 上传 .md（直存）与 .docx（真实转换为 .md 落盘）
    note_text = "# 旅行笔记\n\n杭州西湖风景优美，四季皆宜。\n"
    docx_bytes = _make_docx_bytes(["年度报告", "营收增长百分之二十。"])
    h = helpers.post_multipart(
        f"/api/assets/{sid}/upload",
        [("笔记.md", note_text.encode("utf-8")),
         ("报告.docx", docx_bytes)],
        fields={"task_id": "e2e-upload-1"})
    res = h.result
    assert res["ok"] is True
    assert res["skipped"] == []
    assert sorted(res["uploaded"]) == ["报告.md", "笔记.md"]
    assert (assets_dir / "笔记.md").read_text(encoding="utf-8") == note_text
    # docx 经真实转换链路落盘为同名 .md
    md_report = (assets_dir / "报告.md").read_text(encoding="utf-8")
    assert "年度报告" in md_report and "营收增长百分之二十" in md_report

    # 3) 资产树与内容读取（文档标题标识：按名读取返回 name + md）
    h = helpers.get_json(f"/api/assets/{sid}/tree")
    names = {n["name"] for n in h.json["tree"]}
    assert names == {"笔记.md", "报告.md"}
    h = helpers.get_json(f"/api/assets/{sid}/content?path=笔记.md")
    assert h.json["ok"] is True
    assert h.json["name"] == "笔记.md" and h.json["md"] == note_text

    # 4) 以 ref 引用资产文件发起流式问答：引用上下文被真实解析注入
    h = helpers.post_json("/api/ask/stream", {
        "query": "笔记里推荐了哪里",
        "session_id": sid,
        "external_docs": [{"name": "笔记.md", "ref": True, "kind": "asset"}],
        "msg_attachments": [{"name": "笔记.md", "kind": "asset"}],
    })
    assert h.status == 200
    call = agent_stub["stream"][0]
    ext_docs = call["external_docs"]
    assert len(ext_docs) == 1
    assert ext_docs[0]["name"] == "笔记.md"
    assert ext_docs[0]["ref"] is True
    assert "杭州西湖风景优美" in ext_docs[0]["text"]   # 内容来自资产目录现读
    # 附件元信息随 user 日志落盘（气泡恢复依据）
    entries = sessions_mod.read_session_log(sid)
    assert entries[0]["type"] == "user"
    assert entries[0]["attachments"] == ["笔记.md"]
    # 消息持久化携带附件元信息
    sess = sessions_mod.get_session(sid)
    assert sess["messages"][0]["attachments"] == [
        {"name": "笔记.md", "kind": "asset"}]

    # 5) 外部附件：/api/context/parse 解析并落盘 SessionFiles，key 可回读引用
    guide_text = "西湖十景包括苏堤春晓、断桥残雪。"
    h = helpers.post_multipart(
        "/api/context/parse",
        [("攻略.md", guide_text.encode("utf-8"))],
        fields={"session_id": sid, "task_id": "e2e-parse-1"})
    events = helpers.parse_ndjson(h.wfile.getvalue())
    result = [e for e in events if e["type"] == "result"][-1]
    assert result["ok"] is True
    assert result["docs"][0]["name"] == "攻略.md"
    assert result["docs"][0]["text"] == guide_text
    key = result["docs"][0]["key"]
    ext_dir = e2e_ws.session_files / sid
    assert (ext_dir / key).is_file()
    assert (ext_dir / key).read_text(encoding="utf-8") == guide_text

    # 以 ext + key 引用该外部附件再次提问：内容按 key 从落盘副本解析
    h = helpers.post_json("/api/ask/stream", {
        "query": "攻略里有哪些景点",
        "session_id": sid,
        "external_docs": [{"name": "攻略.md", "ref": True, "kind": "ext",
                           "key": key}],
    })
    ext_docs = agent_stub["stream"][1]["external_docs"]
    assert ext_docs[0]["text"] == guide_text

    # 6) 删除会话：资产目录 / SessionFiles / 会话日志全部清理，自动补建空会话
    # 自动命名在后台线程执行：先等资产目录被重命名带走，再做删除断言
    assert helpers.wait_until(
        lambda: sessions_mod.get_session(sid)["assets_dir"] != "旅行")
    current_name = sessions_mod.get_session(sid)["name"]  # 首条问答后已被自动命名
    named_assets = e2e_ws.assets / sessions_mod.get_session(sid)["assets_dir"]
    assert named_assets.is_dir()
    log_file = e2e_ws.session_logs / f"{sid}.jsonl"
    assert log_file.is_file()

    h = helpers.post_json(f"/api/sessions/{sid}/delete", {})
    assert h.json["ok"] is True
    assert h.json["new_session"]["name"] == sessions_mod.EMPTY_SESSION_NAME
    assert not named_assets.exists()
    assert not ext_dir.exists()
    assert not log_file.exists()
    # 上传时的原始目录名已被重命名带走，同样不存在残留
    assert not assets_dir.exists()
    assert sessions_mod.get_session(sid) is None


# ---- 上传边界：重名自动追加后缀 ----

def test_上传重名文件自动加后缀(e2e_ws, helpers):
    sid = helpers.post_json("/api/sessions", {}).json["session"]["id"]
    for i in range(2):
        h = helpers.post_multipart(
            f"/api/assets/{sid}/upload", [("a.md", "内容".encode("utf-8"))],
            fields={"task_id": f"dup-{i}"})
    assert sorted(h.result["uploaded"]) == ["a (1).md"]
    root = e2e_ws.assets / sessions_mod.get_session(sid)["assets_dir"]
    assert (root / "a.md").is_file() and (root / "a (1).md").is_file()
