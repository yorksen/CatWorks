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
"""SessionFiles 会话外部文件落盘：哈希去重共存、按 key 回读、引用解析回退。

覆盖 webui.uploads 的 save/load/drop_session_ext_file、session_ext_dir、
store_session_docs（key 优先）与 resolve_ref_docs（磁盘回退）。
"""

import os

import pytest

from sources.webui import uploads


@pytest.fixture()
def sess_files(tmp_path, monkeypatch):
    """把 SessionFiles 目录指向临时路径，返回 uploads 模块。"""
    monkeypatch.setattr(uploads, "SESSION_FILES_DIR", tmp_path / "SessionFiles")
    return uploads


# ---------------------------------------------------------------- 落盘与去重

def test_save_same_name_same_content_reuses_key(sess_files):
    key1 = uploads.save_session_ext_file("sid1", "报告.md", "内容A")
    key2 = uploads.save_session_ext_file("sid1", "报告.md", "内容A")
    assert key1 == key2
    assert key1 == "报告.%s.md" % key1.split(".")[1]   # 形如 原名.<hash8>.md
    files = list((uploads.SESSION_FILES_DIR / "sid1").iterdir())
    assert len(files) == 1                              # 同内容只存一份


def test_save_same_name_diff_content_coexists(sess_files):
    """同名不同内容的文件：哈希不同 → 两个 key 各自落盘共存。"""
    key1 = uploads.save_session_ext_file("sid1", "报告.md", "版本一")
    key2 = uploads.save_session_ext_file("sid1", "报告.md", "版本二")
    assert key1 != key2
    assert uploads.load_session_ext_file("sid1", key1) == "版本一"
    assert uploads.load_session_ext_file("sid1", key2) == "版本二"


def test_save_docx_uses_md_body_and_orig_stem(sess_files):
    key = uploads.save_session_ext_file("sid1", "总结.docx", "解析后的md文本")
    assert key.startswith("总结.") and key.endswith(".md")
    assert uploads.load_session_ext_file("sid1", key) == "解析后的md文本"


def test_session_ext_dir_lazy_create_and_workspace_bootstrap(sess_files, tmp_path):
    # 主目录不存在时随会话子目录一并懒创建（模拟全新 Workspace）
    d = uploads.session_ext_dir("abc123")
    assert d.is_dir()
    assert d == uploads.SESSION_FILES_DIR / "abc123"


def test_session_ext_dir_rejects_bad_sid(sess_files):
    for bad in ("", "../evil", "a/b", None, "x" * 65):
        with pytest.raises(ValueError):
            uploads.session_ext_dir(bad)


# ---------------------------------------------------------------- 音频切片联动删除

def test_delete_temp_audio_cascades_splits(sess_files):
    """删除会话临时音频时，联动删除 audio_split/<源key无后缀>/ 整个目录。"""
    session_dir = sess_files.SESSION_FILES_DIR / "sid1"
    session_dir.mkdir(parents=True, exist_ok=True)
    audio = session_dir / "music.mp3"
    audio.write_bytes(b"ID3")
    split_dir = session_dir / "audio_split" / "music"
    split_dir.mkdir(parents=True)
    (split_dir / "seg_001.wav").write_bytes(b"RIFF")
    assert sess_files.delete_session_ext_file("sid1", "music.mp3") is True
    assert not audio.exists()
    assert not split_dir.exists()


def test_delete_temp_audio_keeps_other_splits(sess_files):
    """只清理被删音频自己的切片目录，其他音频的切片不受影响。"""
    session_dir = sess_files.SESSION_FILES_DIR / "sid1"
    session_dir.mkdir(parents=True, exist_ok=True)
    (session_dir / "a.mp3").write_bytes(b"ID3")
    (session_dir / "b.mp3").write_bytes(b"ID3")
    keep = session_dir / "audio_split" / "b"
    keep.mkdir(parents=True)
    (keep / "seg_001.wav").write_bytes(b"RIFF")
    assert sess_files.delete_session_ext_file("sid1", "a.mp3") is True
    assert keep.exists() and (keep / "seg_001.wav").is_file()


def test_delete_non_audio_does_not_touch_splits(sess_files):
    session_dir = sess_files.SESSION_FILES_DIR / "sid1"
    session_dir.mkdir(parents=True, exist_ok=True)
    (session_dir / "notes.md").write_text("x", encoding="utf-8")
    split_dir = session_dir / "audio_split"
    split_dir.mkdir(parents=True, exist_ok=True)
    (split_dir / "keep.wav").write_bytes(b"RIFF")
    assert sess_files.delete_session_ext_file("sid1", "notes.md") is True
    assert (split_dir / "keep.wav").is_file()


# ---------------------------------------------------------------- 回读与安全

def test_load_rejects_traversal_and_missing(sess_files):
    assert uploads.load_session_ext_file("sid1", "../sessions.json") is None
    assert uploads.load_session_ext_file("sid1", "nope.md") is None
    assert uploads.load_session_ext_file("../evil", "a.md") is None
    assert uploads.load_session_ext_file("", "a.md") is None
    assert uploads.load_session_ext_file(None, "a.md") is None


# 回归：文件名净化会保留全角标点（如（）），旧 key 校验 ^[\w.-]{1,160}$ 却拒绝它，
# 造成「能落盘却读不回」——落盘 key 必须能被同一套规则读回。

_FULLWIDTH_NAME = "基于USB接口的卫星云图接收板上层应用的集成与开发（Last）.docx"


def test_save_fullwidth_punct_name_key_is_readable(sess_files):
    """带全角括号的文件名：落盘后能按 key 与按名回读（回归「读不回」）。"""
    key = uploads.save_session_ext_file("sid1", _FULLWIDTH_NAME, "正文" * 500)
    assert "（Last）" in key
    assert uploads.load_session_ext_file("sid1", key) == "正文" * 500
    text, matched_key, ambiguous = uploads.load_session_ext_by_name("sid1", _FULLWIDTH_NAME)
    assert text == "正文" * 500 and matched_key == key and ambiguous is False


def test_fullwidth_key_can_be_deleted(sess_files):
    """带全角括号的 key 也能被正常删除（否则点 x 移除会产生孤儿文件）。"""
    key = uploads.save_session_ext_file("sid1", _FULLWIDTH_NAME, "正文")
    assert uploads.load_session_ext_file("sid1", key) == "正文"
    assert uploads.delete_session_ext_file("sid1", key) is True
    assert uploads.load_session_ext_file("sid1", key) is None


def test_relaxed_key_regex_still_rejects_unsafe(sess_files):
    """放宽 key 校验后仍拒绝含路径分隔符/穿越/空白的 key。"""
    for bad in ("报告/段.md", "报告\\段.md", "../报告.md", "报告 ..md", "报告 稿.md", ""):
        assert uploads.load_session_ext_file("sid1", bad) is None


def test_long_ext_file_reads_full_text_not_context_copy(sess_files):
    """长文档落盘的是完整正文，只有返回给前端的上下文副本按上限截断。

    浏览预览必须按 key 回读完整副本，否则长文档只能看到前半段（回归用例）。
    """
    body = "".join(f"第{i}段内容。" for i in range(6000))
    assert len(body) > uploads.CONTEXT_MAX_TEXT_CHARS
    key = uploads.save_session_ext_file("sid1", "长文档.md", body)
    full = uploads.load_session_ext_file("sid1", key)
    assert full == body
    assert len(full) > uploads.CONTEXT_MAX_TEXT_CHARS


def test_parse_external_docs_keeps_fullwidth_key(sess_files):
    """请求体里带全角标点的 key 不再被丢弃（旧校验会丢弃 → 引用解析退回内存缓存）。"""
    key = "报告（终稿）.abcd1234.md"
    out = uploads._parse_external_docs({"external_docs": [
        {"name": "报告（终稿）.docx", "text": "x", "key": key}]})
    assert out[0].get("key") == key


def test_resolve_fullwidth_key_falls_back_to_disk(sess_files):
    """带全角标点的引用：内存缓存为空时仍能按 key 从落盘文件回读。"""
    key = uploads.save_session_ext_file("sid1", _FULLWIDTH_NAME, "磁盘全角内容")
    out = uploads.resolve_ref_docs("sid1", [
        {"name": _FULLWIDTH_NAME, "ref": True, "kind": "ext", "key": key}])
    assert out[0]["text"] == "磁盘全角内容"


def test_drop_session_ext_dir(sess_files):
    uploads.save_session_ext_file("sid1", "a.md", "x")
    assert (uploads.SESSION_FILES_DIR / "sid1").is_dir()
    uploads.drop_session_ext_dir("sid1")
    assert not (uploads.SESSION_FILES_DIR / "sid1").exists()
    uploads.drop_session_ext_dir("不存在")   # 不抛错


# ---------------------------------------------------------------- 引用解析

def test_store_and_resolve_by_key(sess_files):
    key1 = uploads.save_session_ext_file("sid1", "同名.md", "第一份")
    key2 = uploads.save_session_ext_file("sid1", "同名.md", "第二份")
    docs = [{"name": "同名.md", "text": "第一份", "key": key1},
            {"name": "同名.md", "text": "第二份", "key": key2}]
    uploads.store_session_docs("sid1", docs)
    refs = [{"name": "同名.md", "ref": True, "kind": "ext", "key": key1},
            {"name": "同名.md", "ref": True, "kind": "ext", "key": key2}]
    out = uploads.resolve_ref_docs("sid1", refs)
    assert out[0]["text"] == "第一份"                   # 同名两份互不串
    assert out[1]["text"] == "第二份"


def test_resolve_ext_falls_back_to_disk(sess_files):
    """内存缓存为空（如应用重启后）：带 key 的引用从落盘文件回读。"""
    key = uploads.save_session_ext_file("sid1", "笔记.md", "磁盘内容")
    refs = [{"name": "笔记.md", "ref": True, "kind": "ext", "key": key}]
    out = uploads.resolve_ref_docs("sid1", refs)        # _SESSION_DOC_CACHE 为空
    assert out[0]["text"] == "磁盘内容"
    assert out[0]["ref"] is True                        # 保留 ref 标记


def test_resolve_ext_without_key_keeps_legacy_path(sess_files):
    """无 key（旧数据）：仍按文件名查内存缓存，命中即用。"""
    uploads.store_session_docs("sid1", [{"name": "旧.md", "text": "内存里"}])
    out = uploads.resolve_ref_docs("sid1", [
        {"name": "旧.md", "ref": True, "kind": "ext"}])
    assert out[0]["text"] == "内存里"


def test_resolve_ext_unresolved_gets_placeholder(sess_files):
    out = uploads.resolve_ref_docs("sid1", [
        {"name": "幽灵.md", "ref": True, "kind": "ext", "key": "幽灵.00000000.md"}])
    assert "暂不可用" in out[0]["text"]


def test_store_session_docs_key_takes_precedence(sess_files):
    """内存缓存键：带 key 用 key，无 key 退回文件名（兼容旧数据）。"""
    uploads.store_session_docs("sid1", [
        {"name": "a.md", "text": "带key", "key": "a.11111111.md"},
        {"name": "b.md", "text": "无key"}])
    bucket = uploads._SESSION_DOC_CACHE["sid1"]
    assert bucket["a.11111111.md"] == "带key"
    assert bucket["b.md"] == "无key"


# ---------------------------------------------------------------- 同名共存去重

def test_parse_external_docs_same_name_diff_key_kept(sess_files):
    """同名不同内容（key 不同）的条目共存；同 key 去重。"""
    docs = [
        {"name": "同名.md", "text": "甲", "key": "同名.11111111.md"},
        {"name": "同名.md", "text": "乙", "key": "同名.22222222.md"},
        {"name": "同名.md", "text": "甲重复", "key": "同名.11111111.md"},
    ]
    out = uploads._parse_external_docs({"external_docs": docs})
    assert len(out) == 2
    assert [d["key"] for d in out] == ["同名.11111111.md", "同名.22222222.md"]


def test_parse_external_docs_same_name_no_key_dedup(sess_files):
    """无 key（旧数据）仍按文件名去重，且非法 key 被丢弃。"""
    out = uploads._parse_external_docs({"external_docs": [
        {"name": "a.md", "text": "一"},
        {"name": "a.md", "text": "二"},
        {"name": "b.md", "text": "x", "key": "../evil.md"},
    ]})
    assert [d["name"] for d in out] == ["a.md", "b.md"]
    assert all("key" not in d for d in out)


# -------------------------------------------- 无 key 历史引用的按名兜底回读

def test_find_by_name_unique(sess_files):
    """修复前丢失 key 的引用：会话目录中仅一份同名文件时唯一命中。"""
    key = uploads.save_session_ext_file("sid1", "通报.docx", "只有一份")
    found = uploads.find_session_ext_by_name("sid1", "通报.docx")
    assert found == [key]
    text, matched_key, ambiguous = uploads.load_session_ext_by_name("sid1", "通报.docx")
    assert (text, matched_key, ambiguous) == ("只有一份", key, False)


def test_find_by_name_multiple_returns_ambiguous(sess_files):
    """同名不同内容多份共存时：按名兜底返回最新修改的一份，并以 ambiguous 标记歧义。"""
    k1 = uploads.save_session_ext_file("sid1", "迪士尼.docx", "4.4KB版内容")
    k2 = uploads.save_session_ext_file("sid1", "迪士尼.docx", "36.8KB版内容")
    found = uploads.find_session_ext_by_name("sid1", "迪士尼.docx")
    assert len(found) == 2
    # 显式设定 mtime 顺序，保证「最新」判定确定（避免同 tick 写入顺序抖动）
    d = uploads.session_ext_dir("sid1")
    os.utime(d / k1, (1000, 1000))
    os.utime(d / k2, (2000, 2000))
    text, matched_key, ambiguous = uploads.load_session_ext_by_name("sid1", "迪士尼.docx")
    assert (text, matched_key, ambiguous) == ("36.8KB版内容", k2, True)


def test_find_by_name_none_and_bad_sid(sess_files):
    uploads.save_session_ext_file("sid1", "存在.md", "x")
    assert uploads.find_session_ext_by_name("sid1", "不存在.md") == []
    assert uploads.find_session_ext_by_name("../evil", "存在.md") == []
    assert uploads.find_session_ext_by_name("sid1", "") == []
    text, _, ambiguous = uploads.load_session_ext_by_name("sid1", "不存在.md")
    assert text is None and ambiguous is False


def test_find_by_name_stem_matches_only_hash_suffix(sess_files):
    """兜底扫描只认「stem.<8位hex>.md」，不匹配目录内其他同名手工文件。"""
    uploads.save_session_ext_file("sid1", "笔记.md", "正文")
    d = uploads.session_ext_dir("sid1")
    (d / "笔记.md").write_text("手工放入的干扰文件", encoding="utf-8")
    (d / "笔记.backup.md").write_text("干扰2", encoding="utf-8")
    found = uploads.find_session_ext_by_name("sid1", "笔记.md")
    assert len(found) == 1 and found[0].startswith("笔记.")


def test_resolve_keyless_ref_falls_back_to_disk_unique(sess_files):
    """无 key 历史引用、内存缓存也空：磁盘唯一同名文件时兜底解析成功。"""
    uploads.save_session_ext_file("sid1", "旧引用.docx", "磁盘唯一内容")
    out = uploads.resolve_ref_docs("sid1", [
        {"name": "旧引用.docx", "ref": True, "kind": "ext"}])
    assert out[0]["text"] == "磁盘唯一内容"


def test_resolve_keyless_ref_ambiguous_returns_newest(sess_files):
    """无 key 且磁盘有多份同名内容：按最新修改版本解析，不再硬失败。"""
    k1 = uploads.save_session_ext_file("sid1", "迪士尼.docx", "版本甲")
    k2 = uploads.save_session_ext_file("sid1", "迪士尼.docx", "版本乙")
    d = uploads.session_ext_dir("sid1")
    os.utime(d / k1, (1000, 1000))
    os.utime(d / k2, (2000, 2000))
    out = uploads.resolve_ref_docs("sid1", [
        {"name": "迪士尼.docx", "ref": True, "kind": "ext"}])
    assert out[0]["text"] == "版本乙"


def test_resolve_two_same_name_refs_keeps_both_keys(sess_files):
    """两个同名不同 key 的 ext 引用：解析后两条都在、各自带 key 与对应正文。

    build_pinned_context 靠 key 区分身份；resolve 丢 key 会让第二份再次被吞。
    """
    k1 = uploads.save_session_ext_file("sid1", "报告.docx", "正文版本甲")
    k2 = uploads.save_session_ext_file("sid1", "报告.docx", "正文版本乙")
    assert k1 != k2
    out = uploads.resolve_ref_docs("sid1", [
        {"name": "报告.docx", "ref": True, "kind": "ext", "key": k1},
        {"name": "报告.docx", "ref": True, "kind": "ext", "key": k2}])
    assert len(out) == 2
    assert {e["key"] for e in out} == {k1, k2}
    bodies = {e["text"] for e in out}
    assert bodies == {"正文版本甲", "正文版本乙"}
    assert all(e["ref"] is True for e in out)


def test_parse_external_docs_passes_asset_kind():
    """普通资产文件条目的 kind='asset' 透传；ext/缺省不带 kind。"""
    out = uploads._parse_external_docs({"external_docs": [
        {"name": "资产/notes.md", "text": "a", "kind": "asset"},
        {"name": "外部.md", "text": "b", "kind": "ext", "key": "外部.abcd1234.md"},
        {"name": "缺省.md", "text": "c"},
    ]})
    by_name = {d["name"]: d for d in out}
    assert by_name["资产/notes.md"].get("kind") == "asset"
    assert "kind" not in by_name["外部.md"]
    assert "kind" not in by_name["缺省.md"]
    assert by_name["外部.md"]["key"] == "外部.abcd1234.md"


def test_parse_external_docs_asset_cross_source_same_name():
    """资产与外部/知识库同名不互吞；不同目录同名资产共存；同路径完整+引用去重。"""
    # 根目录同名：asset（无 key）与 legacy 无 key ext 是不同来源，都保留
    out = uploads._parse_external_docs({"external_docs": [
        {"name": "report.md", "text": "资产正文", "kind": "asset"},
        {"name": "report.md", "text": "外部正文"},
    ]})
    assert [(d["name"], d.get("kind", "ext")) for d in out] == [
        ("report.md", "asset"), ("report.md", "ext")]

    # 不同父目录同名资产：路径身份不同，共存
    out = uploads._parse_external_docs({"external_docs": [
        {"name": "A/r.md", "text": "a", "kind": "asset"},
        {"name": "B/r.md", "text": "b", "kind": "asset"},
    ]})
    assert len(out) == 2

    # 同路径的资产完整附件与资产引用视为同一身份，去重
    out = uploads._parse_external_docs({"external_docs": [
        {"name": "n.md", "text": "全文", "kind": "asset"},
        {"name": "n.md", "text": "", "ref": True, "kind": "asset"},
    ]})
    assert len(out) == 1 and out[0]["text"] == "全文"


# -------------------------------------------- 点 x 移除：引用计数删盘

def test_delete_session_ext_file_removes_and_idempotent(sess_files):
    key = uploads.save_session_ext_file("sid1", "a.md", "正文")
    p = uploads.SESSION_FILES_DIR / "sid1" / key
    assert p.is_file()
    assert uploads.delete_session_ext_file("sid1", key) is True
    assert not p.exists()
    assert uploads.load_session_ext_file("sid1", key) is None
    # 再删一次（文件已不存在）视为成功，幂等
    assert uploads.delete_session_ext_file("sid1", key) is True


def test_delete_session_ext_file_rejects_illegal(sess_files):
    key = uploads.save_session_ext_file("sid1", "a.md", "正文")
    p = uploads.SESSION_FILES_DIR / "sid1" / key
    # 临时视频落在 videos/ 子目录，需要支持嵌套 key；其余穿越/空值仍应拒绝
    for bad_sid, bad_key in (("../evil", key), ("sid1", "../evil.md"),
                             ("sid1", ""), ("", key)):
        assert uploads.delete_session_ext_file(bad_sid, bad_key) is False
    assert p.is_file()                              # 非法请求一律未动盘


def test_delete_session_ext_media_nested_key(sess_files):
    """AC-45：videos/ 下的临时视频可按嵌套 key 删除。"""
    d = uploads.session_ext_dir("sid1") / "videos"
    d.mkdir(parents=True)
    target = d / "视频-1.mp4"
    target.write_bytes(b"\x00\x00\x00\x18ftypmp42")
    assert uploads.delete_session_ext_file("sid1", "videos/视频-1.mp4") is True
    assert not target.exists()


@pytest.fixture()
def sessions_data(tmp_path, monkeypatch):
    """sessions.json 指向临时文件，返回写入助手。"""
    from sources.webui import sessions
    monkeypatch.setattr(sessions, "_SESSIONS_FILE", tmp_path / "sessions.json")

    def _write(sess_list):
        sessions._save_sessions({"sessions": sess_list})

    return sessions, _write


def _sess(sid, attachments=None, assets_dir="d"):
    """构造最小会话（assets_dir 字段防止 _load_sessions 迁移触碰真实资产目录）。"""
    msgs = []
    if attachments is not None:
        msgs.append({"mid": 1, "role": "user", "content": "q",
                     "attachments": attachments})
    return {"id": sid, "name": sid, "created_at": "", "updated_at": "",
            "messages": msgs, "assets_dir": assets_dir}


def test_key_referenced_when_message_has_key(sessions_data):
    sessions, _write = sessions_data
    key = "报告.abc12345.md"
    _write([_sess("sid1", [{"name": "报告.docx", "kind": "ext", "key": key}])])
    assert sessions.is_session_ext_key_referenced("sid1", key) is True


def test_key_not_referenced_by_other_session(sessions_data):
    """同 key 只存在于别的会话：本会话目录下的文件可删（SessionFiles 按会话隔离）。"""
    sessions, _write = sessions_data
    key = "报告.abc12345.md"
    _write([_sess("sid1"),
            _sess("sid2", [{"name": "报告.docx", "kind": "ext", "key": key}])])
    assert sessions.is_session_ext_key_referenced("sid1", key) is False


def test_key_not_referenced_legacy_keyless_and_empty(sessions_data):
    sessions, _write = sessions_data
    # 历史消息附件只有 name（无 key）：无法证明引用该落盘文件，按未引用处理
    _write([_sess("sid1", [{"name": "旧.docx", "kind": "ext"}])])
    assert sessions.is_session_ext_key_referenced("sid1", "旧.12345678.md") is False
    # 会话不存在 / 空参数
    assert sessions.is_session_ext_key_referenced("nope", "x.md") is False
    assert sessions.is_session_ext_key_referenced("", "x.md") is False
    assert sessions.is_session_ext_key_referenced("sid1", "") is False


# -------------------------------------------- unlink 路由契约

import json  # noqa: E402


@pytest.fixture()
def unlink_env(tmp_path, monkeypatch):
    """最小 Handler 替身驱动 FilesApiMixin._route_post_files 的 unlink 分支。"""
    import sources.webui.api_files as mod

    monkeypatch.setattr(uploads, "SESSION_FILES_DIR", tmp_path / "SessionFiles")
    sess_file = tmp_path / "sessions.json"
    import sources.webui.sessions as sessions_mod
    monkeypatch.setattr(sessions_mod, "_SESSIONS_FILE", sess_file)

    class Handler(mod.FilesApiMixin):
        def __init__(self):
            self.responses = []

        def _send_json(self, obj, status=200):
            self.responses.append((obj, status))

    def mark_referenced(sid, key):
        sessions_mod._save_sessions({"sessions": [
            _sess(sid, [{"name": "a.docx", "kind": "ext", "key": key}])]})

    return Handler, mark_referenced


def _post_unlink(h, payload):
    body = json.dumps(payload).encode("utf-8")
    assert h._route_post_files("/api/session_ext_file/unlink", body) is True
    return h.responses[-1]


def test_route_unlink_unreferenced_deletes(unlink_env):
    Handler, _mark = unlink_env
    key = uploads.save_session_ext_file("sid1", "a.md", "正文")
    obj, status = _post_unlink(Handler(), {"sid": "sid1", "key": key})
    assert status == 200 and obj["ok"] is True and obj["deleted"] is True
    assert uploads.load_session_ext_file("sid1", key) is None


def test_route_unlink_referenced_keeps_file(unlink_env):
    Handler, mark_referenced = unlink_env
    key = uploads.save_session_ext_file("sid1", "a.md", "正文")
    mark_referenced("sid1", key)
    obj, status = _post_unlink(Handler(), {"sid": "sid1", "key": key})
    assert status == 200 and obj["deleted"] is False
    assert obj["reason"] == "referenced"
    # 历史气泡仍可回读
    assert uploads.load_session_ext_file("sid1", key) == "正文"


def test_route_unlink_missing_params_400(unlink_env):
    Handler, _mark = unlink_env
    obj, status = _post_unlink(Handler(), {"sid": "sid1"})
    assert status == 400 and obj["ok"] is False
