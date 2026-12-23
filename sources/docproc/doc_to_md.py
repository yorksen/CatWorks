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
"""doc_to_md.py — Word 文档（.doc / .docx）转换为 Markdown

与 md_to_word.py 配对的独立转换模块，仅依赖项目已有的 python-docx，
不调用任何大模型 API，适合上传场景下的批量转换。

支持的元素：
  - 标题（Heading 1-6 / 标题 1-6 / outlineLvl / Title）
  - 段落、粗体、斜体、粗斜体、删除线、行内代码
  - 超链接
  - 无序/有序列表（含缩进嵌套）
  - 表格（管道表）
  - 图片（转为占位文字）
  - 代码块（等宽字体段落）
  - 引用块（缩进段落）

.doc（旧二进制 OLE 格式）无法被 python-docx 直接读取，本模块按以下顺序处理：
  1. 先按文件头魔数判断真实格式——扩展名是 .doc 但内容为 ZIP 的文件
     （常见于网上下载的伪 .doc）实为 .docx，直接用 python-docx 解析；
     反之扩展名是 .docx 但内容为 OLE 的文件按魔数走下方 .doc 转换/兜底链；
  2. 真正的 OLE 二进制 .doc 优先调用系统工具转为 .docx：
       - macOS：textutil -convert docx
       - Linux/Windows：soffice（LibreOffice）--headless --convert-to docx
  3. 系统工具均不可用时（典型：未装 Office/LibreOffice 的 Windows），
     用纯 Python（olefile 解析 FIB/piece table）抽取纯文本兜底入库，
     该路径仅保留文本，无图片与表格结构；macOS 始终有 textutil，不走兜底。

用法：
  python doc_to_md.py a.docx b.doc -o outdir
"""

import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from docx import Document
from docx.oxml.ns import qn
from docx.table import Table, _Cell
from docx.text.paragraph import Paragraph


# 与 md_to_word.py 约定的"围栏语言"隐藏标记：导出 docx 时，在代码块中写入一个
# 带 w:vanish（Word 隐藏文字）的 run，文本为 @@FENCE_LANG::<lang>@@；
# 导入时据此还原 ```<lang> 围栏（如 mermaid），实现 Mermaid 图表的往返保真。
_FENCE_LANG_PREFIX = "@@FENCE_LANG::"
_FENCE_LANG_MARKER_RE = re.compile(r"@@FENCE_LANG::(.*)@@", re.DOTALL)


# ---------------------------------------------------------------- 工具

def _iter_block_items(doc):
    """按文档顺序产出 Paragraph / Table 块。"""
    for child in doc.element.body.iterchildren():
        if child.tag == qn("w:p"):
            yield Paragraph(child, doc)
        elif child.tag == qn("w:tbl"):
            yield Table(child, doc)


def _heading_level(para):
    """返回标题级别 1-6，非标题返回 None。"""
    name = (para.style.name or "") if para.style is not None else ""
    m = re.match(r"(?:Heading|标题)\s*(\d+)", name, re.IGNORECASE)
    if m:
        return min(int(m.group(1)), 6)
    if name in ("Title", "标题"):
        return 1
    pPr = para._p.pPr
    if pPr is not None:
        ol = pPr.find(qn("w:outlineLvl"))
        if ol is not None:
            return min(int(ol.get(qn("w:val"), 0)) + 1, 6)
    return None


def _run_format(r):
    """获取 run 的粗体/斜体/删除线/等宽属性。"""
    bold = italic = strike = False
    mono = False
    rpr = r.find(qn("w:rPr"))
    if rpr is not None:
        b = rpr.find(qn("w:b"))
        i = rpr.find(qn("w:i"))
        s = rpr.find(qn("w:strike"))
        rfonts = rpr.find(qn("w:rFonts"))
        if b is not None:
            bold = b.get(qn("w:val")) not in ("0", "false")
        if i is not None:
            italic = i.get(qn("w:val")) not in ("0", "false")
        if s is not None:
            strike = s.get(qn("w:val")) not in ("0", "false")
        if rfonts is not None:
            for attr in (qn("w:ascii"), qn("w:hAnsi"), qn("w:eastAsia")):
                fn = rfonts.get(attr, "")
                if fn and any(k in fn.lower() for k in ("consolas", "courier", "mono", "monaco")):
                    mono = True
    return bold, italic, strike, mono


def _paragraph_text(para):
    """提取段落内联文本，保留粗体/斜体/删除线/代码标记。"""
    parts = []
    # 遍历所有 w:r（含超链接内的 run）
    for r in para._p.iter(qn("w:r")):
        text = "".join(t.text or "" for t in r.iter(qn("w:t")))
        if not text:
            continue
        bold, italic, strike, mono = _run_format(r)
        if mono:
            parts.append(f"`{text}`")
            continue
        if bold and italic:
            parts.append(f"***{text}***")
        elif bold:
            parts.append(f"**{text}**")
        elif italic:
            parts.append(f"*{text}*")
        elif strike:
            parts.append(f"~~{text}~~")
        else:
            parts.append(text)
    # 拼接后压缩空白
    result = "".join(parts)
    result = re.sub(r"[ \t]+", " ", result)
    return result


def _paragraph_has_image(para):
    """判断段落是否含图片。w:drawing / w:pict 通常嵌套在 w:r 等后代节点内，
    需遍历整棵段落子树，不能用仅查直接子节点的 find。"""
    image_tags = (qn("w:drawing"), qn("w:pict"))
    for el in para._p.iter():
        if el.tag in image_tags:
            return True
    return False


def _read_code_block(para):
    """若段落是围栏代码块，返回 (lang, 源码行列表)；否则返回 None。

    识别规则：
      1) 含带 w:vanish 的隐藏标记 run（@@FENCE_LANG::<lang>@@）→ 取回围栏语言
         （md_to_word 导出的代码块），Mermaid 据此还原为 ```mermaid；
      2) 否则，若所有"含文字的 run"均为等宽字体，也视为代码块（兼容外部
         docx 的普通代码块），语言为空串。
    仅含 w:br 的换行空 run 不参与等宽判定，避免被误判为非代码块。
    源码行通过把 w:br 还原为换行、w:t 顺序拼接后切分得到，精确保留多行内容。
    """
    lang = ""
    has_marker = False
    text_run_count = 0
    mono_run_count = 0
    parts = []

    for r in para._p.iter(qn("w:r")):
        rpr = r.find(qn("w:rPr"))
        hidden = rpr is not None and rpr.find(qn("w:vanish")) is not None
        rtext = "".join(t.text or "" for t in r.iter(qn("w:t")))
        if hidden:
            m = _FENCE_LANG_MARKER_RE.fullmatch(rtext)
            if m:
                has_marker = True
                lang = m.group(1)
                continue  # 标记 run 不计入源码
        # 顺序记录 run 内的换行与文本（w:rPr 等其它节点忽略）
        for node in r:
            if node.tag == qn("w:br"):
                parts.append("\n")
            elif node.tag == qn("w:t"):
                parts.append(node.text or "")
        if rtext:
            text_run_count += 1
            if _run_format(r)[3]:
                mono_run_count += 1

    if has_marker:
        return lang, "".join(parts).split("\n")
    if text_run_count and mono_run_count == text_run_count:
        return "", "".join(parts).split("\n")
    return None


def _is_quote_paragraph(para):
    """判断是否为引用段落（左缩进）。"""
    if para.style is not None:
        name = para.style.name or ""
        if "quote" in name.lower() or "引用" in name or "Intense Quote" in name:
            return True
    pPr = para._p.pPr
    if pPr is not None:
        ind = pPr.find(qn("w:ind"))
        if ind is not None:
            left = ind.get(qn("w:left")) or ind.get(qn("w:start"))
            if left and int(left) >= 720:  # 约 0.5 英寸
                return True
    return False


def _list_info(para):
    """返回 (is_list, is_ordered, level) 或 None。"""
    pPr = para._p.pPr
    if pPr is None:
        return None
    numPr = pPr.find(qn("w:numPr"))
    if numPr is None:
        return None
    ilvl = numPr.find(qn("w:ilvl"))
    numId = numPr.find(qn("w:numId"))
    level = int(ilvl.get(qn("w:val"), 0)) if ilvl is not None else 0
    num_id_val = numId.get(qn("w:val")) if numId is not None else None
    # 通过文档 numbering 判断有序/无序；若无法判断，默认无序
    is_ordered = False
    try:
        numbering = para.part.numbering_part.element
        for num in numbering.findall(qn("w:num")):
            if num.get(qn("w:numId")) == num_id_val:
                abs_id = num.find(qn("w:abstractNumId"))
                if abs_id is not None:
                    abs_val = abs_id.get(qn("w:val"))
                    for absnum in numbering.findall(qn("w:abstractNum")):
                        if absnum.get(qn("w:abstractNumId")) == abs_val:
                            lvl = absnum.find(qn("w:lvl"))
                            if lvl is not None:
                                fmt = lvl.find(qn("w:numFmt"))
                                if fmt is not None and fmt.get(qn("w:val")) not in ("bullet", "none"):
                                    is_ordered = True
                            break
                break
    except Exception:
        pass
    return True, is_ordered, level


def _table_to_markdown(table):
    """表格转为 GitHub 风格管道表。"""
    rows = []
    for row in table.rows:
        cells = []
        for cell in row.cells:
            text = cell.text.strip().replace("\n", " ").replace("|", "\\|")
            cells.append(text)
        rows.append(cells)
    if not rows:
        return ""
    ncols = max(len(r) for r in rows)
    # 补齐列数
    rows = [r + [""] * (ncols - len(r)) for r in rows]
    lines = ["| " + " | ".join(rows[0]) + " |"]
    lines.append("| " + " | ".join(["---"] * ncols) + " |")
    for r in rows[1:]:
        lines.append("| " + " | ".join(r) + " |")
    return "\n".join(lines)


# ------------------------------------------------ 格式嗅探 / soffice 定位 / OLE 兜底

# Word 97+ 二进制复合文档（OLE2）文件头
_OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"


def sniff_word_format(doc_path):
    """按文件头魔数判断真实格式（扩展名可能不可信）。

    返回 'docx'（ZIP 容器，python-docx 可直接读，含伪 .doc）、
    'ole'（旧版二进制 .doc）或 None（无法识别）。
    """
    try:
        with open(doc_path, "rb") as f:
            head = f.read(8)
    except OSError:
        return None
    if head[:4] == b"PK\x03\x04":
        return "docx"
    if head == _OLE_MAGIC:
        return "ole"
    return None


def find_soffice():
    """定位 LibreOffice 可执行文件：PATH 优先，再查各平台常见安装路径；找不到返回 None。"""
    found = shutil.which("soffice") or shutil.which("libreoffice")
    if found:
        return found
    for candidate in (
        "/Applications/LibreOffice.app/Contents/MacOS/soffice",
        r"C:\Program Files\LibreOffice\program\soffice.exe",
        r"C:\Program Files (x86)\LibreOffice\program\soffice.exe",
    ):
        if Path(candidate).exists():
            return candidate
    return None


def _clean_ole_text(text):
    """把 WordDocument piece table 抽出的原始文本整理为适合入库的 Markdown 纯文本。"""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = text.replace("\x0b", "\n")       # 换行符
    text = text.replace("\x0c", "\n\n")     # 分页符
    text = text.replace("\x07", "\n")       # 表格单元格/行结束符：换行避免文字粘连
    lines = []
    for line in text.split("\n"):
        # 去掉其他不可见控制符（保留制表符）
        line = "".join(ch for ch in line if ch == "\t" or ord(ch) >= 0x20)
        # 原版式带来的连续空白折叠为单空格，提升切片质量
        line = re.sub(r"[ \t]{2,}", " ", line).strip()
        lines.append(line)
    text = "\n".join(lines)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip() + "\n"


def extract_ole_doc_text(doc_path):
    """无系统转换器时的兜底：用 olefile 解析 Word97+ FIB/piece table 抽纯文本。

    仅提取文本（无图片/表格结构），用于知识库 RAG 入库。需要 olefile 包；
    遇到无法解析的格式抛 RuntimeError，由调用方决定提示方式。跨平台，
    但 macOS 因 textutil 始终可用而不会走到这里。
    """
    import struct
    try:
        import olefile
    except ImportError as e:
        raise RuntimeError(
            "解析旧版 .doc 需要 olefile（pip install olefile），"
            "或安装 LibreOffice 后重试；也可先将文件另存为 .docx。"
        ) from e

    try:
        ole = olefile.OleFileIO(str(doc_path))
    except Exception as e:
        raise RuntimeError(f"无法打开 .doc（OLE）文件：{e}") from e
    try:
        if not ole.exists("WordDocument"):
            raise RuntimeError("不是受支持的 Word 二进制文档（缺少 WordDocument 流）")
        wd = ole.openstream("WordDocument").read()
        # FIB 中 fWhichTblStm 位决定正文分片表在 0Table 还是 1Table
        flags = struct.unpack_from("<H", wd, 0x000A)[0]
        tbl_name = "1Table" if (flags & 0x0200) else "0Table"
        if not ole.exists(tbl_name):
            tbl_name = "1Table" if ole.exists("1Table") else "0Table"
        if not ole.exists(tbl_name):
            raise RuntimeError("缺少表格流，无法解析该 .doc")
        tbl = ole.openstream(tbl_name).read()
        fc_clx, lcb_clx = struct.unpack_from("<II", wd, 0x01A2)
        if lcb_clx == 0:
            raise RuntimeError("文档无文本分片表（可能是过旧的 Word 格式）")
        clx = tbl[fc_clx:fc_clx + lcb_clx]
        # CLX 中前若干项为 Prc(clxt=0x01)，随后是 Pcdt(clxt=0x02)
        i = 0
        while i < len(clx) and clx[i] == 0x01:
            cb = struct.unpack_from("<H", clx, i + 1)[0]
            i += 3 + cb
        if i >= len(clx) or clx[i] != 0x02:
            raise RuntimeError("无法定位文本分片表（Pcdt）")
        lcb = struct.unpack_from("<I", clx, i + 1)[0]
        plc = clx[i + 5:i + 5 + lcb]
        n = (lcb - 4) // 12          # PlcPcd = (n+1) 个 CP + n 个 8 字节 PCD
        if n <= 0:
            raise RuntimeError("文本分片为空")
        cps = struct.unpack_from("<%dI" % (n + 1), plc, 0)
        pcd_off = 4 * (n + 1)
        chunks = []
        for k in range(n):
            fc = struct.unpack_from("<I", plc, pcd_off + k * 8 + 2)[0]
            cplen = cps[k + 1] - cps[k]
            if fc & 0x40000000:      # 压缩分片：CP1252，1 字节/字符
                off = (fc & 0x3FFFFFFF) // 2
                chunks.append(wd[off:off + cplen].decode("cp1252", "replace"))
            else:                    # Unicode 分片：UTF-16LE，2 字节/字符
                chunks.append(wd[fc:fc + cplen * 2].decode("utf-16-le", "replace"))
    except RuntimeError:
        raise
    except Exception as e:
        raise RuntimeError(f"解析 .doc 失败：{type(e).__name__}: {e}") from e
    finally:
        ole.close()
    return _clean_ole_text("".join(chunks))


# ---------------------------------------------------------------- .doc -> .docx

def _convert_doc_to_docx(doc_path):
    """将旧版 .doc 转为临时 .docx，返回 .docx 路径。无任何转换器时抛 RuntimeError。"""
    tmpdir = Path(tempfile.mkdtemp(prefix="doc2md_"))
    out = tmpdir / (Path(doc_path).stem + ".docx")
    # macOS textutil
    if shutil.which("textutil"):
        try:
            subprocess.run(
                ["textutil", "-convert", "docx", str(doc_path),
                 "-output", str(out)],
                check=True, capture_output=True,
            )
            return str(out)
        except subprocess.CalledProcessError:
            pass
    # LibreOffice soffice（PATH 或各平台常见安装目录）
    soffice = find_soffice()
    if soffice:
        try:
            subprocess.run(
                [soffice, "--headless", "--convert-to", "docx",
                 "--outdir", str(tmpdir), str(doc_path)],
                check=True, capture_output=True,
            )
            converted = list(tmpdir.glob("*.docx"))
            if converted:
                return str(converted[0])
        except subprocess.CalledProcessError:
            pass
    raise RuntimeError(
        "无法转换 .doc 文件：系统未安装 textutil（macOS）或 LibreOffice（soffice）。"
    )


# ---------------------------------------------------------------- 主转换

def convert_docx_to_md(docx_path):
    """将 .docx 文件转换为 Markdown 文本。"""
    doc = Document(str(docx_path))
    lines = []
    # 列表状态：各级别有序列表的计数器
    ordered_counters = {}

    for block in _iter_block_items(doc):
        if isinstance(block, Paragraph):
            text = _paragraph_text(block)
            if not text and not _paragraph_has_image(block):
                # 空段落
                if lines and lines[-1] != "":
                    lines.append("")
                continue

            if _paragraph_has_image(block):
                lines.append("")
                lines.append("> [图片]")
                lines.append("")
                continue

            level = _heading_level(block)
            if level is not None:
                # 标题文字可能自带粗体标记，去掉外层 **
                t = text.strip()
                t = re.sub(r"^\*+(.*?)\*+$", r"\1", t)
                lines.append("")
                lines.append("#" * level + " " + t)
                lines.append("")
                continue

            code_block = _read_code_block(block)
            if code_block is not None:
                code_lang, code_src = code_block
                lines.append("")
                lines.append("```" + code_lang)
                lines.extend(code_src)
                lines.append("```")
                lines.append("")
                continue

            if _is_quote_paragraph(block):
                lines.append("")
                lines.append("> " + text.strip())
                lines.append("")
                continue

            info = _list_info(block)
            # 回退：若 numbering 未识别但文本以列表符号开头，视为列表
            if not info:
                t_stripped = text.strip()
                if t_stripped[:1] in ("•", "·", "▪", "◦", "‣"):
                    info = (True, False, 0)
                    text = t_stripped[1:].strip()
                elif re.match(r"^[-*+]\s+", t_stripped):
                    info = (True, False, 0)
                    text = re.sub(r"^[-*+]\s+", "", t_stripped)
                elif re.match(r"^\d+[.)、]\s+", t_stripped):
                    info = (True, True, 0)
                    text = re.sub(r"^\d+[.)、]\s+", "", t_stripped)
            if info:
                _, is_ordered, lvl = info
                if is_ordered:
                    ordered_counters[lvl] = ordered_counters.get(lvl, 0) + 1
                    # 重置更低级别
                    for k in list(ordered_counters):
                        if k > lvl:
                            del ordered_counters[k]
                    idx = ordered_counters[lvl]
                    lines.append("  " * lvl + f"{idx}. {text.strip()}")
                else:
                    lines.append("  " * lvl + f"- {text.strip()}")
                continue

            # 普通段落
            if text.strip():
                lines.append(text.strip())
            else:
                if lines and lines[-1] != "":
                    lines.append("")
        elif isinstance(block, Table):
            md = _table_to_markdown(block)
            if md:
                lines.append("")
                lines.append(md)
                lines.append("")

    # 清理多余空行
    result = "\n".join(lines)
    result = re.sub(r"\n{3,}", "\n\n", result).strip() + "\n"
    return result


def convert_doc_to_md(doc_path, md_path=None):
    """将 .doc / .docx 文件转换为 Markdown。

    Args:
        doc_path: 输入的 .doc 或 .docx 文件路径
        md_path: 输出 .md 路径；为 None 时在同目录生成（扩展名改为 .md）

    Returns:
        输出 .md 文件的路径字符串
    """
    doc_path = Path(doc_path)
    suffix = doc_path.suffix.lower()
    if suffix not in (".doc", ".docx"):
        raise ValueError(f"不支持的文件类型: {suffix}")

    # 先按魔数看真实格式：伪 .doc（实为 ZIP/docx）直读；伪 .docx（实为 OLE）
    # 走系统转换器，失败再用 olefile 纯文本兜底（见模块说明）。
    fmt = sniff_word_format(doc_path)
    if fmt == "docx" or (fmt is None and suffix == ".docx"):
        md_text = convert_docx_to_md(doc_path)
    else:
        try:
            docx_tmp = _convert_doc_to_docx(doc_path)
            md_text = convert_docx_to_md(docx_tmp)
        except (RuntimeError, subprocess.SubprocessError, OSError):
            md_text = extract_ole_doc_text(doc_path)

    if md_path is None:
        md_path = doc_path.with_suffix(".md")
    md_path = Path(md_path)
    md_path.parent.mkdir(parents=True, exist_ok=True)
    md_path.write_text(md_text, encoding="utf-8")
    return str(md_path)


# ---------------------------------------------------------------- CLI

if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Word(.doc/.docx) 转 Markdown")
    parser.add_argument("inputs", nargs="+", help="输入的 .doc/.docx 文件")
    parser.add_argument("-o", "--outdir", help="输出目录（默认同目录）")
    args = parser.parse_args()

    for inp in args.inputs:
        inp = Path(inp)
        if args.outdir:
            out = Path(args.outdir) / (inp.stem + ".md")
        else:
            out = inp.with_suffix(".md")
        try:
            convert_doc_to_md(inp, out)
            print(f"OK: {inp} -> {out}")
        except Exception as e:
            print(f"FAIL: {inp}: {e}")
