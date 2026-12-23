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
"""md_parser.py — Markdown 文件解析器

pipeline 解析步骤的 md 分支：将 Raw 下的 .md 文件透传到 Wiki/source，
处理流程与 Word 文档导入（word_to_md.py）对齐：
  - 正文/表格      结构原样保留，不做章节清洗；非中文外文附中文翻译
                   （与 doc/docx/pdf 同一口径，代码块/网址/图片引用不翻译）
  - 本地图片引用   解析 ![alt](路径)，把图片复制到 images/<文档名>/ 并改写
                   引用路径，调用视觉模型（设置页可配置）生成文字描述或
                   Mermaid 图表（结构图），追加在图片引用之后（带 md5 缓存）
  - 网络图片/缺失文件 引用原样保留，不做处理

与其他格式解析器并列，统一暴露：
  - SUPPORTED_EXTENSIONS  本解析器负责的扩展名
  - convert_all(raw_dir)  批量解析，返回 (成功数, 失败文件名列表)

也可单独运行：python md_parser.py [raw目录]
"""

import hashlib
import os
import re
import shutil
import sys
from pathlib import Path

from sources.core.fs_atomic import atomic_write_text

from sources.core import parallel_utils
from sources.core.paths import BASE
from sources.docproc import image_describer
from sources.docproc import word_to_md

RAW_DIR = BASE / "Workspace" / "Raw"
OUT_DIR = BASE / "Workspace" / "Wiki" / "source"
IMAGES_ROOT = BASE / "Workspace" / "Wiki" / "images"  # 提取图片根目录（按文档分子目录）

SUPPORTED_EXTENSIONS = (".md",)

# 行内图片引用：![alt](src "title")
# src 可含空白（资产库导出的绝对路径含空格），以右括号结束；title 为末尾 "..." 部分。
_IMAGE_REF_RE = re.compile(r"!\[([^\]]*)\]\(([^)]+)\)")
# 远程/内联数据引用：不处理，原样保留
_REMOTE_RE = re.compile(r"^(https?|ftp|data|file):", re.IGNORECASE)
# 视为图片文件的扩展名
_IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp", ".tif", ".tiff", ".svg"}
# 匹配引用内容末尾的 "title" 部分（前面必须有空白）
_REF_TITLE_RE = re.compile(r'\s+"([^"]*)"$')


def _split_image_ref(raw: str):
    """将 ![alt](raw) 括号内的 raw 拆分为 (path, title)。

    title 为末尾被空白分隔的 "..." 部分；path 可含空白。
    """
    raw = raw.strip()
    m = _REF_TITLE_RE.search(raw)
    if m:
        return raw[:m.start()].strip(), m.group(1)
    return raw, None


def _unique_target(images_dir: Path, name: str, src_path: Path) -> Path:
    """确定复制目标：同名且内容相同视为同一图片（重复导入幂等，直接复用）；
    同名不同内容才追加序号，避免相互覆盖。"""
    target = images_dir / name
    if not target.exists():
        return target
    try:
        if hashlib.md5(target.read_bytes()).hexdigest() == \
                hashlib.md5(src_path.read_bytes()).hexdigest():
            return target
    except OSError:
        pass
    stem, suffix = target.stem, target.suffix
    for i in range(2, 1000):
        cand = images_dir / f"{stem}_{i}{suffix}"
        if not cand.exists():
            return cand
    return target


def process_images(text, resolve_image, make_src):
    """逐行处理 Markdown 图片引用，返回 (新文本, 成功处理的引用数)。

    resolve_image(src) -> Path | None：把引用 src 解析为「已就位、可读取」的
        图片路径；返回 None 表示原样保留（远程/内联/缺失/非图片）。
    make_src(src, target) -> str：为解析成功的图片生成改写后的引用地址。

    与知识库 pipeline 的 md 分支行为一致：对每张图片调用视觉模型生成描述，
    结构图追加 Mermaid 代码块，其余追加引用块描述（保留 alt 与 title）。
    """
    describer = image_describer.get_image_describer()
    pending = []

    def _rewrite(m):
        alt = m.group(1)
        src, title = _split_image_ref(m.group(2))
        if _REMOTE_RE.match(src):
            return m.group(0)
        target = resolve_image(src)
        if target is None:
            return m.group(0)  # 引用文件不存在/不是图片：原样保留
        blob = Path(target).read_bytes()
        desc = describer.describe(target, blob)
        # 改写引用路径（保留 alt 与 title）
        new_ref = f"![{alt}]({make_src(src, target)}"
        if title:
            new_ref += f' "{title}"'
        new_ref += ")"
        pending.append((alt or Path(target).name, desc))
        return new_ref

    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    out_lines = []
    count = 0
    for line in lines:
        pending.clear()
        new_line = _IMAGE_REF_RE.sub(_rewrite, line)
        out_lines.append(new_line)
        for alt, desc in pending:
            code = word_to_md.extract_mermaid_code(desc)
            if code is not None:
                out_lines.append("")
                out_lines.append(f"> **{alt}**（结构图，视觉模型识别，已转换为 Mermaid 图表，原图见上）：")
                out_lines.append("")
                out_lines.append("```mermaid")
                out_lines.extend(code.split("\n"))
                out_lines.append("```")
            else:
                out_lines.append("")
                out_lines.append(
                    word_to_md.quote_block(f"**图片描述**（{alt}）：{desc}"))
        count += len(pending)
    return "\n".join(out_lines), count


def process_one(md_file):
    """处理单个 md 文件并写入 source，返回输出文件名。

    纯文件任务：每个输入对应同名输出，图片复制到 images/<stem>/（stem 唯一），
    任务间无共享可写状态；视觉模型描述器为共享单例（内部带锁），可安全并行。
    """
    md_file = Path(md_file)
    content = md_file.read_text(encoding="utf-8")
    # 与 doc/docx/pdf 一致：先对正文/表格做非中文附译，再处理图片引用
    content = word_to_md.translate_markdown(content)

    stem = md_file.stem
    images_dir = IMAGES_ROOT / stem
    # 输出 md 位于 OUT_DIR，图片引用需改为输出文件到图片目录的相对路径
    img_rel_prefix = Path(os.path.relpath(images_dir, OUT_DIR)).as_posix()

    copied = {}  # 源图路径 -> 已复制的目标（同一图片多次引用只复制/识别一次）

    def _resolve(src):
        src_path = (md_file.parent / src).resolve()
        if not (src_path.is_file() and src_path.suffix.lower() in _IMAGE_SUFFIXES):
            return None
        images_dir.mkdir(parents=True, exist_ok=True)
        if src_path in copied:
            return copied[src_path]
        target = _unique_target(images_dir, src_path.name, src_path)
        if not target.exists():
            _atomic_copy(src_path, target)
        copied[src_path] = target
        return target

    new_text, _count = process_images(
        content, _resolve, lambda _src, target: f"{img_rel_prefix}/{target.name}")

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    atomic_write_text(OUT_DIR / md_file.name, new_text)
    return md_file.name


def _atomic_copy(src, target):
    """复制图片到目标：同目录临时文件写完再原子替换，磁盘写满不留半截图。"""
    tmp = target.with_name("." + target.name + ".part")
    try:
        with open(src, "rb") as rf, open(tmp, "wb") as wf:
            shutil.copyfileobj(rf, wf, 1024 * 1024)
            wf.flush()
            os.fsync(wf.fileno())
        os.replace(tmp, target)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def convert_all(raw_dir=RAW_DIR):
    """并行处理 raw_dir 下全部 .md 文件，输出到 Wiki/source。

    返回 (成功数, 失败文件名列表)。
    """
    files = sorted(
        p for p in Path(raw_dir).iterdir()
        if p.is_file()
        and p.suffix.lower() in SUPPORTED_EXTENSIONS
        and not p.name.startswith(("~$", "."))
    )
    if not files:
        print(f"未在 {raw_dir} 找到 md 文件")
        return 0, []

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    results = parallel_utils.run_ordered(files, process_one, label="md")
    failed = [f.name for f, r in zip(files, results) if r is None]
    ok = len(files) - len(failed)
    print(f"md 文件处理完成，成功 {ok}，失败 {len(failed)}")
    return ok, failed


if __name__ == "__main__":
    raw = sys.argv[1] if len(sys.argv) > 1 else RAW_DIR
    _, failed = convert_all(raw)
    sys.exit(1 if failed else 0)
