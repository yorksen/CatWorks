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
"""纯文本（.txt）转 Markdown。

.txt 不含格式信息：既没有可提取的图片，也没有需要解析的表格。这里只做
编码识别与换行归一化，转换为 .md 后与 Markdown 导入共用同一套解析/翻译流程
（知识库入库解析与「上传解析」富解析均由 md 链路完成）。
"""

_TEXT_ENCODINGS = ("utf-8-sig", "gb18030")


def decode_text(data):
    """识别文本编码：UTF-16 BOM → UTF-8（含 BOM）→ GB18030 → UTF-8 替换兜底。"""
    raw = bytes(data or b"")
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return raw.decode("utf-16")
    for enc in _TEXT_ENCODINGS:
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def convert_txt_to_md(data):
    """把 .txt 字节转换为 Markdown 文本：统一换行为 LF，去掉行尾空白。"""
    text = decode_text(data)
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    return "\n".join(line.rstrip() for line in lines)
