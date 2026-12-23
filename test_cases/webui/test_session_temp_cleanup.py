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
"""聊天气泡删除时的临时媒体清理测试。

覆盖《图像生成与编辑工具》AC-42/AC-43 与《视频生成》AC-71：
- 只有 storage=temp 的生成结果参与引用判定，资产结果（storage=asset）不参与；
- 附件、其余消息的正文/输出（含 URL 编码）仍引用临时 key 时保留文件；
- 删除气泡接口先移除引用临时 key 的 assistant 消息，再删除已无引用的文件；
- 用户消息与资产结果消息不被移除；非法/非媒体 key 被过滤；重复调用幂等。
"""

import json
from urllib.parse import quote

import pytest

import sources.webui.api_files as api_files_mod
import sources.webui.sessions as sessions_mod
from sources.webui import uploads

PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
    "0000000a49444154789c6300010000000500010d0a2db40000000049454e44ae426082"
)
MP4 = b"\x00\x00\x00\x18ftypmp42" + b"\x01\x02\x03\x04" * 4
KEY = "images/gen.png"
VKEY = "videos/gen.mp4"


def _assistant(mid, event_meta):
    return {"mid": mid, "role": "assistant", "content": "",
            "events": [{"type": "tool_result", "output": event_meta.pop("output", ""),
                        "metadata": event_meta}]}


def _sess(sid, messages):
    return {"id": sid, "name": sid, "created_at": "", "updated_at": "",
            "messages": messages, "assets_dir": "d"}


@pytest.fixture()
def env(tmp_path, monkeypatch):
    """隔离 SessionFiles 与 sessions.json，并提供最小 Handler 替身。"""
    monkeypatch.setattr(uploads, "SESSION_FILES_DIR", tmp_path / "SessionFiles")
    sess_file = tmp_path / "sessions.json"
    monkeypatch.setattr(sessions_mod, "_SESSIONS_FILE", sess_file)

    class Handler(api_files_mod.FilesApiMixin):
        def __init__(self):
            self.responses = []

        def _send_json(self, obj, status=200):
            self.responses.append((obj, status))

    def write_sessions(messages):
        sessions_mod._save_sessions({"sessions": [_sess("s1", messages)]})

    (uploads.SESSION_FILES_DIR / "s1" / "images").mkdir(parents=True, exist_ok=True)
    (uploads.SESSION_FILES_DIR / "s1" / KEY).write_bytes(PNG)
    (uploads.SESSION_FILES_DIR / "s1" / "videos").mkdir(parents=True, exist_ok=True)
    (uploads.SESSION_FILES_DIR / "s1" / VKEY).write_bytes(MP4)
    return Handler, write_sessions


def _post_delete(Handler, keys):
    body = json.dumps({"sid": "s1", "keys": keys}).encode("utf-8")
    h = Handler()
    assert h._route_post_files("/api/session_ext_files/delete", body) is True
    return h.responses[-1]


def test_temp_media_reference_detection(env):
    """只有 storage=temp 的结果、附件与正文/输出引用才判定为仍被引用。"""
    _Handler, write_sessions = env
    write_sessions([
        _assistant(1, {"tool": "generate_image",
                       "images": [{"path": KEY, "storage": "temp"}]}),
        _assistant(2, {"tool": "generate_image",
                       "images": [{"path": "images/asset.png", "storage": "asset"}]}),
    ])
    assert sessions_mod.is_temp_media_key_referenced("s1", KEY) is True
    assert sessions_mod.is_temp_media_key_referenced("s1", "images/asset.png") is False

    write_sessions([
        {"mid": 1, "role": "user", "content": "q",
         "attachments": [{"name": "a.png", "kind": "image", "key": KEY}]},
        _assistant(2, {"tool": "generate_image",
                       "images": [{"path": "images/other.png", "storage": "temp"}],
                       "output": f"![图](/api/session_ext_image?sid=s1&key={quote(KEY)}"}),
    ])
    assert sessions_mod.is_temp_media_key_referenced("s1", KEY) is True
    assert sessions_mod.is_temp_media_key_referenced("s2", KEY) is False


def test_remove_messages_only_temp_assistant(env, monkeypatch):
    """只移除命中的 assistant 临时结果消息，用户与资产结果消息保留。"""
    _Handler, write_sessions = env
    write_sessions([
        {"mid": 1, "role": "user", "content": "画一只猫"},
        _assistant(2, {"tool": "generate_image",
                       "images": [{"path": KEY, "storage": "temp"}]}),
        _assistant(3, {"tool": "generate_image",
                       "images": [{"path": "images/asset.png", "storage": "asset"}]}),
    ])
    assert sessions_mod.remove_messages_referencing_temp_keys("s1", [KEY]) == 1
    data = sessions_mod._load_sessions()
    msgs = data["sessions"][0]["messages"]
    assert [m["role"] for m in msgs] == ["user", "assistant"]
    assert msgs[-1]["events"][0]["metadata"]["images"][0]["path"] == "images/asset.png"
    assert sessions_mod.remove_messages_referencing_temp_keys("s1", [KEY]) == 0


def test_route_delete_removes_file_and_message(env):
    """删除气泡：移除持久化消息并删除已无引用的临时图片/视频。"""
    Handler, write_sessions = env
    write_sessions([
        {"mid": 1, "role": "user", "content": "生成"},
        _assistant(2, {"tool": "generate_image",
                       "images": [{"path": KEY, "storage": "temp"}]}),
        _assistant(3, {"tool": "generate_video",
                       "videos": [{"path": VKEY, "storage": "temp"}]}),
    ])
    obj, status = _post_delete(Handler, [KEY, VKEY, "../evil.png", "notes.md"])
    assert status == 200 and obj["ok"] is True
    assert obj["removed_messages"] == 2
    assert set(obj["deleted"]) == {KEY, VKEY}
    assert not (uploads.SESSION_FILES_DIR / "s1" / KEY).exists()
    assert not (uploads.SESSION_FILES_DIR / "s1" / VKEY).exists()
    msgs = sessions_mod._load_sessions()["sessions"][0]["messages"]
    assert len(msgs) == 1 and msgs[0]["role"] == "user"


def test_route_delete_keeps_still_referenced(env):
    """仍被附件/其他消息引用（含 URL 编码）的临时文件保留。"""
    Handler, write_sessions = env
    write_sessions([
        {"mid": 1, "role": "user", "content":
         f"/api/session_ext_media?sid=s1&key={quote(VKEY)}",
         "attachments": [{"name": "a.png", "kind": "image", "key": KEY}]},
        _assistant(2, {"tool": "generate_image",
                       "images": [{"path": KEY, "storage": "temp"}]}),
        _assistant(3, {"tool": "generate_video",
                       "videos": [{"path": VKEY, "storage": "temp"}]}),
    ])
    obj, status = _post_delete(Handler, [KEY, VKEY])
    assert status == 200
    assert obj["deleted"] == []
    assert set(obj["kept"]) == {KEY, VKEY}
    assert obj["removed_messages"] == 2
    assert (uploads.SESSION_FILES_DIR / "s1" / KEY).is_file()
    assert (uploads.SESSION_FILES_DIR / "s1" / VKEY).is_file()


def test_route_delete_idempotent(env):
    """重复删除：文件已不存在时接口仍返回成功（幂等）。"""
    Handler, write_sessions = env
    write_sessions([])
    obj, status = _post_delete(Handler, [KEY])
    assert status == 200 and obj["ok"] is True
    obj2, status2 = _post_delete(Handler, [KEY])
    assert status2 == 200 and obj2["ok"] is True
