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
"""ingest_raw.py — 原始文档解析调度器（pipeline 第一步）

扫描 Workspace/Raw 目录，按文件扩展名把每个文件分发到对应格式解析器的
单文件处理函数，并用有界线程池跨格式并行执行。本文件只含通用调度代码，
不含任何具体格式的解析逻辑。

新增一种文件格式（如 pdf）时只需两步：
  1. 新建 xxx_to_md.py：
       - 声明 SUPPORTED_EXTENSIONS
       - 实现 process_file(file_path)（单文件任务，无共享可变状态）
       - 提供 convert_all(raw_dir)（可用 parallel_utils.run_ordered 并行）
  2. 在下方 PARSERS 注册表中加入 (模块, 单文件处理函数)

现有解析器：
  - md_parser.py   .md        process_one   清洗社交抓取噪声
  - word_to_md.py  .doc/.docx convert_word_to_md 解析为多个 md
  - pdf_to_md.py   .pdf       process_file  按物理页解析为多个 md

用法:
  python ingest_raw.py             # 解析默认 Raw 目录
  python ingest_raw.py <目录>      # 解析指定目录
"""

import sys
from pathlib import Path

from sources.docproc import md_parser
from sources.docproc import pdf_to_md
from sources.docproc import word_to_md
from sources.core.parallel_utils import run_ordered
from sources.core.paths import BASE

RAW_DIR = BASE / "Workspace" / "Raw"

# 解析器注册表：(模块, 单文件处理函数)。
# 处理函数签名 process_file(file_path) -> 结果（结果仅用于判断成功/失败）。
PARSERS = [
    (md_parser, md_parser.process_one),        # .md
    (word_to_md, word_to_md.convert_word_to_md),  # .doc / .docx
    (pdf_to_md, pdf_to_md.process_file),       # .pdf（按物理页分页）
]


def build_ext_map():
    """根据各解析器的 SUPPORTED_EXTENSIONS 构建 扩展名 -> 单文件处理函数 映射。"""
    ext_map = {}
    for module, process_func in PARSERS:
        for ext in module.SUPPORTED_EXTENSIONS:
            ext_map[ext.lower()] = process_func
    return ext_map


def ingest(raw_dir=RAW_DIR):
    """扫描 raw_dir，按扩展名跨格式并行解析，返回失败文件名列表。"""
    raw_dir = Path(raw_dir)
    if not raw_dir.is_dir():
        print(f"原始目录不存在: {raw_dir}")
        return None

    ext_map = build_ext_map()
    # 跳过隐藏文件（.DS_Store 等）与 Word 临时锁文件（~$ 开头）
    files = sorted(
        p for p in raw_dir.iterdir()
        if p.is_file() and not p.name.startswith((".", "~$"))
    )
    if not files:
        print(f"未在 {raw_dir} 找到任何文件")
        return None

    # 为每个文件绑定其解析函数；无解析器的扩展名记录后剔除
    tasks, unknown = [], set()
    for f in files:
        process_func = ext_map.get(f.suffix.lower())
        if process_func is None:
            unknown.add(f.suffix.lower() or "(无扩展名)")
        else:
            tasks.append((f, process_func))

    if unknown:
        print(f"[警告] 以下文件类型暂无解析器，将被跳过：{', '.join(sorted(unknown))}\n")
    if not tasks:
        print("没有可解析的文件")
        return None

    results = run_ordered(
        tasks, lambda task: task[1](task[0]), label="ingest"
    )
    failed = [f.name for (f, _), r in zip(tasks, results) if r is None]
    return failed


def main():
    raw_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else RAW_DIR
    failed = ingest(raw_dir)
    if failed is None:
        sys.exit(1)
    if failed:
        print(f"[失败] {len(failed)} 个文件解析失败：")
        for name in failed:
            print(f"  - {name}")
        sys.exit(1)
    print("全部解析完成，输出到 Wiki/source")


if __name__ == "__main__":
    main()
