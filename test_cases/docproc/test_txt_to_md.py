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
