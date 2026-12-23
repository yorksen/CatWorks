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
"""txt_to_md：纯文本编码识别与转 Markdown。

覆盖 spec《文档解析与格式转换.md》中 .txt 的转换口径：.txt 无图片/表格，
只做编码识别与换行归一化，转换为 .md 文本。
"""

from sources.docproc import txt_to_md


class TestDecodeText:
    def test_utf8_with_bom(self):
        data = "\ufeff第一行\r\n第二行\r\n".encode("utf-8")
        assert txt_to_md.convert_txt_to_md(data) == "第一行\n第二行\n"

    def test_gb18030_fallback(self):
        data = "中文内容".encode("gb18030")
        assert txt_to_md.convert_txt_to_md(data) == "中文内容"

    def test_utf16_bom(self):
        data = "第一行\r\n第二行".encode("utf-16")
        assert txt_to_md.convert_txt_to_md(data) == "第一行\n第二行"

    def test_empty(self):
        assert txt_to_md.convert_txt_to_md(b"") == ""

    def test_crlf_and_trailing_spaces_normalized(self):
        data = b"  Hello  \r\nworld\t\r\n"
        assert txt_to_md.convert_txt_to_md(data) == "  Hello\nworld\n"
