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
"""multipart/form-data 解析测试。

覆盖《外部附件落盘与文档标题标识》spec 涉及的 multipart.py：
- parse_multipart 返回 (files, fields)；
- 文件名优先取 RFC5987 filename*（URL 编码）；
- filename= 无引号兜底；
- 无 boundary 返回 ([], {})；
- 空 filename 的 part 不被视为文件（归入普通字段）；
- 同名字段取第一个值。
"""

from sources.webui.multipart import parse_multipart


def _body(*parts, boundary="BOUND"):
    body = b""
    for p in parts:
        body += f"--{boundary}\r\n".encode("utf-8") + p + b"\r\n"
    body += f"--{boundary}--\r\n".encode("utf-8")
    return body, f"multipart/form-data; boundary={boundary}"


# ---- 基本解析

def test_basic_file_and_field():
    part1 = b'Content-Disposition: form-data; name="session_id"\r\n\r\nabc'
    part2 = b'Content-Disposition: form-data; name="file"; filename="a.md"\r\n\r\nhello'
    body, ctype = _body(part1, part2)
    files, fields = parse_multipart(body, ctype)
    assert fields == {"session_id": "abc"}
    assert files == [("a.md", b"hello")]


def test_multiple_files_and_fields():
    parts = [
        b'Content-Disposition: form-data; name="k1"\r\n\r\nv1',
        b'Content-Disposition: form-data; name="file"; filename="a.md"\r\n\r\nA',
        b'Content-Disposition: form-data; name="file"; filename="b.md"\r\n\r\nB',
    ]
    body, ctype = _body(*parts)
    files, fields = parse_multipart(body, ctype)
    assert files == [("a.md", b"A"), ("b.md", b"B")]
    assert fields == {"k1": "v1"}


# ---- filename*（RFC5987）优先

def test_rfc5987_filename_star_preferred():
    part = (
        b"Content-Disposition: form-data; name=\"file\"; "
        b"filename*=utf-8''%E4%B8%AD%E6%96%87.md\r\n\r\ndata"
    )
    body, ctype = _body(part)
    files, fields = parse_multipart(body, ctype)
    assert files == [("中文.md", b"data")]


def test_rfc5987_star_wins_over_plain_filename():
    part = (
        b"Content-Disposition: form-data; name=\"file\"; "
        b"filename=\"fallback.txt\"; filename*=utf-8''%E4%B8%AD%E6%96%87.md\r\n\r\ndata"
    )
    body, ctype = _body(part)
    files, _ = parse_multipart(body, ctype)
    assert files == [("中文.md", b"data")]


# ---- filename= 无引号兜底

def test_unquoted_filename_fallback():
    part = b'Content-Disposition: form-data; name="file"; filename=a.txt\r\n\r\nx'
    body, ctype = _body(part)
    files, _ = parse_multipart(body, ctype)
    assert files == [("a.txt", b"x")]


# ---- 边界与异常

def test_no_boundary_returns_empty():
    assert parse_multipart(b"some body", "multipart/form-data") == ([], {})


def test_empty_filename_part_dropped():
    """空 filename 的 part 既不算文件也不算字段，被整体丢弃。"""
    part = b'Content-Disposition: form-data; name="file"; filename=""\r\n\r\nx'
    body, ctype = _body(part)
    files, fields = parse_multipart(body, ctype)
    assert files == []
    assert fields == {}


def test_same_name_field_takes_first_value():
    p1 = b'Content-Disposition: form-data; name="k"\r\n\r\nv1'
    p2 = b'Content-Disposition: form-data; name="k"\r\n\r\nv2'
    body, ctype = _body(p1, p2)
    files, fields = parse_multipart(body, ctype)
    assert fields == {"k": "v1"}


def test_part_without_separator_skipped():
    part = b"no separator here"
    body, ctype = _body(part)
    files, fields = parse_multipart(body, ctype)
    assert files == []
    assert fields == {}
