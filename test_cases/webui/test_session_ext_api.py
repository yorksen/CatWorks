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
"""GET /api/session_ext_file 回读路由测试。

覆盖《外部附件落盘与文档标题标识》的跨启动读取验收标准：
- key 精确匹配 200；
- name 兜底唯一命中 200；
- 无匹配 404「文件不存在或已过期」；
- 非法 sid/key（路径穿越）404，不读到 SessionFiles 之外的文件；
- 已删除会话的 sid+key 请求返回 404；
- 同名多份：返回 200 + ambiguous=True，取修改时间最新的一份。
"""

import os

import pytest

from sources.webui import uploads


@pytest.fixture()
def ext_env(tmp_path, monkeypatch):
    """FilesApiMixin Handler 替身，SessionFiles 隔离到临时目录。"""
    import sources.webui.api_files as mod

    monkeypatch.setattr(uploads, "SESSION_FILES_DIR", tmp_path / "SessionFiles")

    class Handler(mod.FilesApiMixin):
        def __init__(self, path="/api/session_ext_file"):
            self.path = path
            self.responses = []

        def _send_json(self, obj, status=200):
            self.responses.append((obj, status))

    return uploads, Handler


# ---- key 精确回读

def test_get_by_key_exact(ext_env):
    uploads_mod, Handler = ext_env
    key = uploads_mod.save_session_ext_file("s1", "报告.md", "正文内容")
    h = Handler(f"/api/session_ext_file?sid=s1&key={key}")
    h._route_get_files("/api/session_ext_file")
    obj, status = h.responses[-1]
    assert status == 200 and obj["ok"] is True
    assert obj["text"] == "正文内容"
    assert obj["name"] == key
    assert obj["ambiguous"] is False


# ---- name 兜底

def test_get_by_name_fallback_unique(ext_env):
    uploads_mod, Handler = ext_env
    key = uploads_mod.save_session_ext_file("s1", "笔记.docx", "版本一")
    h = Handler("/api/session_ext_file?sid=s1&name=笔记.docx")
    h._route_get_files("/api/session_ext_file")
    obj, status = h.responses[-1]
    assert status == 200 and obj["ok"] is True
    assert obj["text"] == "版本一"
    assert obj["name"] == key
    assert obj["ambiguous"] is False


# ---- 404 场景

def test_get_missing_returns_404(ext_env):
    uploads_mod, Handler = ext_env
    h = Handler("/api/session_ext_file?sid=s1&key=不存在.md")
    h._route_get_files("/api/session_ext_file")
    obj, status = h.responses[-1]
    assert status == 404
    assert "不存在或已过期" in obj["error"]


def test_get_deleted_session_returns_404(ext_env):
    uploads_mod, Handler = ext_env
    key = uploads_mod.save_session_ext_file("s1", "a.md", "x")
    uploads_mod.drop_session_ext_dir("s1")
    h = Handler(f"/api/session_ext_file?sid=s1&key={key}")
    h._route_get_files("/api/session_ext_file")
    obj, status = h.responses[-1]
    assert status == 404


def test_get_illegal_sid_or_key_returns_404(ext_env):
    uploads_mod, Handler = ext_env
    uploads_mod.save_session_ext_file("s1", "a.md", "x")
    for qs in ("?sid=../evil&key=a.md", "?sid=s1&key=../evil.md",
               "?sid=..&key=a.md", "?sid=s1&key=a/b.md"):
        h = Handler(f"/api/session_ext_file{qs}")
        h._route_get_files("/api/session_ext_file")
        assert h.responses[-1][1] == 404, qs


# ---- 同名多份

def test_get_ambiguous_name_returns_latest_with_flag(ext_env):
    """同名多份时返回最新修改的那份，ambiguous=True。"""
    uploads_mod, Handler = ext_env
    k1 = uploads_mod.save_session_ext_file("s1", "同名.md", "甲")
    k2 = uploads_mod.save_session_ext_file("s1", "同名.md", "乙")
    d = uploads_mod.session_ext_dir("s1")
    os.utime(d / k1, (1000, 1000))
    os.utime(d / k2, (2000, 2000))
    h = Handler("/api/session_ext_file?sid=s1&name=同名.md")
    h._route_get_files("/api/session_ext_file")
    obj, status = h.responses[-1]
    assert status == 200 and obj["ok"] is True
    assert obj["text"] == "乙"
    assert obj["ambiguous"] is True
