#!/usr/bin/env python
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
"""multipart.py — multipart/form-data 请求体解析（纯标准库）

职责单一：HTTP 协议层的表单解析，不含任何业务逻辑：
  - parse_multipart        返回 (files, fields)
  - parse_multipart_files  仅返回文件 part
纯标准库实现，无额外依赖。
"""

import io
import re
from pathlib import Path
from urllib.parse import unquote


def parse_multipart(body, content_type):
    """解析 multipart/form-data，返回 (files, fields)。

    files  : [(filename, bytes), ...]   带 filename 的文件 part
    fields : {name: value}              普通表单字段（取第一个值）

    文件名优先取 RFC5987 filename*（URL 编码），否则取 filename=。
    """
    m = re.search(r'boundary="?([^";]+)"?', content_type)
    if not m:
        return [], {}
    delim = b"--" + m.group(1).encode("latin-1")
    files, fields = [], {}
    for part in body.split(delim)[1:]:
        if part.startswith(b"--"):
            break
        if part.startswith(b"\r\n"):
            part = part[2:]
        if part.endswith(b"\r\n"):
            part = part[:-2]
        sep = part.find(b"\r\n\r\n")
        if sep == -1:
            continue
        headers = part[:sep].decode("utf-8", "replace")
        payload = part[sep + 4:]
        # 提取字段名
        name = None
        for line in headers.split("\r\n"):
            if line.lower().startswith("content-disposition"):
                nm = re.search(r'name="([^"]*)"', line)
                if nm:
                    name = nm.group(1)
                break
        fname = None
        for line in headers.split("\r\n"):
            if not line.lower().startswith("content-disposition"):
                continue
            star = re.search(r"filename\*=(?:utf-8|UTF-8)''([^;\r\n]+)", line)
            if star:
                fname = unquote(star.group(1)).strip('"')
            else:
                fm = re.search(r'filename="([^"]*)"', line)
                if fm is None:
                    fm = re.search(r"filename=([^;\r\n]+)", line)
                if fm:
                    fname = fm.group(1).strip('"')
        if fname is not None:
            if fname:  # 有文件名的 part 视为文件
                files.append((fname, payload))
        elif name is not None and name not in fields:
            fields[name] = payload.decode("utf-8", "replace")
    return files, fields


def parse_multipart_files(body, content_type):
    """解析 multipart/form-data 请求体，返回 [(filename, bytes), ...]。

    仅取带 filename 的 part（浏览器 <input type=file> 上传字段）；
    文件名优先取 RFC5987 filename*（URL 编码，跨网络客户端通用），
    否则取 filename= 的原始 UTF-8 值。纯标准库实现，无额外依赖。
    """
    files, _ = parse_multipart(body, content_type)
    return files


class _StreamReader:
    """按 Content-Length 从 rfile 分块读取，维护一个可搜索的滚动缓冲。"""

    def __init__(self, rfile, length, chunk_size=64 * 1024):
        self.rfile = rfile
        self.remaining = max(0, int(length))
        self.chunk_size = chunk_size
        self.buf = b""

    def _fill(self):
        if self.remaining <= 0:
            return False
        chunk = self.rfile.read(min(self.chunk_size, self.remaining))
        if not chunk:
            self.remaining = 0
            return False
        self.remaining -= len(chunk)
        self.buf += chunk
        return True

    def read_until(self, delim, limit):
        """读到 delim（不含）为止；超过 limit 未找到则报错。"""
        while True:
            idx = self.buf.find(delim)
            if idx >= 0:
                out = self.buf[:idx]
                self.buf = self.buf[idx + len(delim):]
                return out
            if len(self.buf) > limit:
                raise ValueError("multipart 分段过大")
            if not self._fill():
                out, self.buf = self.buf, b""
                return out

    def copy_until(self, delim, sink):
        """把 delim 之前的数据分块写入 sink，内存只保留 delim 长度的尾巴。"""
        keep = len(delim) - 1
        while True:
            idx = self.buf.find(delim)
            if idx >= 0:
                sink.write(self.buf[:idx])
                self.buf = self.buf[idx + len(delim):]
                return True
            if len(self.buf) > keep:
                sink.write(self.buf[:-keep])
                self.buf = self.buf[-keep:]
            if not self._fill():
                raise ValueError("multipart 请求体不完整")


def _part_identity(headers):
    """从 part 头中提取 (name, filename)，与 parse_multipart 的规则保持一致。"""
    name, fname = None, None
    for line in headers.split("\r\n"):
        if not line.lower().startswith("content-disposition"):
            continue
        nm = re.search(r'name="([^"]*)"', line)
        if nm:
            name = nm.group(1)
        star = re.search(r"filename\*=(?:utf-8|UTF-8)''([^;\r\n]+)", line)
        if star:
            fname = unquote(star.group(1)).strip('"')
        else:
            fm = re.search(r'filename="([^"]*)"', line)
            if fm is None:
                fm = re.search(r"filename=([^;\r\n]+)", line)
            if fm:
                fname = fm.group(1).strip('"')
        break
    return name, fname


def parse_multipart_stream(rfile, content_type, length, staging_dir,
                           field_limit=64 * 1024 * 1024):
    """流式解析 multipart/form-data，文件 part 直接写入 staging_dir。

    返回 (files, fields)：
      files  : [(filename, staged_path, size), ...] 带 filename 的文件 part
      fields : {name: value} 普通表单字段

    内存占用与文件数量无关：每个文件分块写入磁盘，只有单个表单字段会读入内存。
    文件名规则与 parse_multipart 完全一致。
    """
    m = re.search(r'boundary="?([^";]+)"?', content_type)
    if not m:
        return [], {}
    delim = b"--" + m.group(1).encode("latin-1")
    part_delim = b"\r\n" + delim
    reader = _StreamReader(rfile, length)
    staging = Path(staging_dir)
    staging.mkdir(parents=True, exist_ok=True)
    files, fields = [], {}

    # 第一个 boundary 之前可能有 preamble，直接丢弃
    reader.read_until(delim, limit=1024 * 1024)
    index = 0
    while True:
        tail = reader.read_until(b"\r\n", limit=2)
        if tail == b"--":
            break
        headers_raw = reader.read_until(b"\r\n\r\n", limit=64 * 1024)
        headers = headers_raw.decode("utf-8", "replace")
        name, fname = _part_identity(headers)
        if fname:
            staged = staging / f"part-{index}"
            index += 1
            with open(staged, "wb") as sink:
                reader.copy_until(part_delim, sink)
            files.append((fname, staged, staged.stat().st_size))
        else:
            buf = io.BytesIO()
            reader.copy_until(part_delim, buf)
            value = buf.getvalue()
            if len(value) > field_limit:
                raise ValueError("multipart 表单字段过大")
            if name is not None and name not in fields:
                fields[name] = value.decode("utf-8", "replace")
    return files, fields
