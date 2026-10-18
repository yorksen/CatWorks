#!/usr/bin/env python
"""multipart.py — multipart/form-data 请求体解析（纯标准库）

职责单一：HTTP 协议层的表单解析，不含任何业务逻辑：
  - parse_multipart        返回 (files, fields)
  - parse_multipart_files  仅返回文件 part
纯标准库实现，无额外依赖。
"""

import re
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
