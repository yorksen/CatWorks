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
