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
"""e2e 链路 4：编辑器协同冒烟。

覆盖 spec：《可视化编辑模式特性说明.md》《文档浏览与编辑.md》。

链路：创建会话 → 上传资产文件 → 打开（注册当前文件）→ 进入编辑态
→ dirty 上报（仅写内存，磁盘不变）→ 轮询拿到 dirty_paths/dirty_sessions
→ 退出编辑态后磁盘被外部改写，poll 检出 external.changed
→ 存档落盘（内容写盘、脏标记清除）→ 关闭面板 → 重开取回磁盘内容
→ 删除会话后编辑器内存状态被 purge_session 兜底清理。

说明：编辑器各动作在 core/agents 已被大量单测覆盖，本条链路专注穿越
webui api_editor + editor_state + 真实文件系统的端到端协同。
"""

import os
import time

from sources.webui import sessions as sessions_mod


def test_编辑器协同全链路(e2e_ws, helpers, editor_state_module):
    es = editor_state_module

    # 1) 创建会话并上传资产文件
    sid = helpers.post_json("/api/sessions", {"name": "编辑"}).json["session"]["id"]
    h = helpers.post_multipart(
        f"/api/assets/{sid}/upload", [("a.md", "磁盘原文".encode("utf-8"))],
        fields={"task_id": "editor-1"})
    assert h.result["uploaded"] == ["a.md"]
    doc = e2e_ws.assets / "编辑" / "a.md"

    # 2) 打开文件：注册当前文件（浏览态，无未保存内容）
    h = helpers.post_json("/api/editor/open",
                          {"session_id": sid, "path": "a.md"})
    assert h.json == {"ok": True, "dirty": False, "content": None}

    # 3) 轮询：当前文件在册，无外部变更
    h = helpers.get_json(f"/api/editor/poll?session_id={sid}")
    assert h.json["current"] == {
        "path": "a.md", "filename": "a.md", "editing": False, "dirty": False}
    assert h.json["external"] == {"path": "a.md", "changed": False, "editing": False}

    # 4) 进入编辑态并上报改动：仅写内存，磁盘保持原文
    h = helpers.post_json("/api/editor/editing",
                          {"session_id": sid, "editing": True})
    assert h.json["ok"] is True
    h = helpers.post_json("/api/editor/dirty",
                          {"session_id": sid, "path": "a.md", "content": "内存版本"})
    assert h.json == {"ok": True, "version": 1}
    assert doc.read_text(encoding="utf-8") == "磁盘原文"

    # 5) 轮询：dirty_paths 与会话级未保存列表都包含本会话
    h = helpers.get_json(f"/api/editor/poll?session_id={sid}")
    assert h.json["dirty_paths"] == ["a.md"]
    assert h.json["current"]["dirty"] is True
    assert h.json["dirty_sessions"] == [sid]
    h = helpers.get_json("/api/editor/dirty_sessions")
    assert h.json["sessions"] == [sid]

    # 6) 退出编辑态后磁盘被外部改写：poll 检出 external.changed（一次性信号）
    helpers.post_json("/api/editor/editing", {"session_id": sid, "editing": False})
    doc.write_text("外部改写", encoding="utf-8")
    future = time.time() + 10
    os.utime(doc, (future, future))
    h = helpers.get_json(f"/api/editor/poll?session_id={sid}")
    assert h.json["external"] == {"path": "a.md", "changed": True, "editing": False}
    # 未保存内容不因外部变更丢失
    assert es.EditorState.get_dirty(sid, "a.md") == "内存版本"

    # 7) 存档：编辑框内容落盘，脏标记清除
    h = helpers.post_json("/api/editor/save",
                          {"session_id": sid, "path": "a.md", "content": "内存版本"})
    assert h.json["ok"] is True and h.json["saved"] is True
    assert doc.read_text(encoding="utf-8") == "内存版本"
    h = helpers.get_json(f"/api/editor/poll?session_id={sid}")
    assert h.json["dirty_paths"] == []
    assert h.json["current"]["dirty"] is False

    # 8) 关闭面板后重开：无未保存内容，回退到磁盘内容（dirty=False）
    helpers.post_json("/api/editor/close", {"session_id": sid})
    assert es.EditorState.get_current(sid) is None
    h = helpers.post_json("/api/editor/open",
                          {"session_id": sid, "path": "a.md"})
    assert h.json == {"ok": True, "dirty": False, "content": None}

    # 9) 删除会话：编辑器内存状态被兜底清理（资产删除 closed 信号也随之清除）
    es.EditorState.set_current(sid, "a.md", "a.md", True, doc)
    es.EditorState.mark_dirty(sid, "a.md", "又改了", doc)
    h = helpers.post_json(f"/api/sessions/{sid}/delete", {})
    assert h.json["ok"] is True
    assert es.EditorState.get_current(sid) is None
    assert es.EditorState.get_dirty(sid, "a.md") is None
    assert es.EditorState.dirty_sessions() == []
