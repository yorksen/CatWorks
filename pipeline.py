#!/usr/bin/env python
"""pipeline.py — Wiki 知识库构建总入口

按顺序执行全流程（gen_index 为可选步骤，默认不执行，仅供手动触发）：
  1. ingest_raw.py  — 按扩展名调度各格式解析器，输出到 source/
  2. extract_terms.py — 调用 LLM 提取实体/概念，生成空 .md 文件
  3. link_terms.py   — 在 source 中建立 [[链接]]，清理死链与游离文件
  [可选] gen_index.py — 调用 LLM 分类生成 index.md 总目录（给人浏览用，问答不依赖）
  4. build_index_db.py — 构建实体/概念 与 源文档 SQLite 关联索引
  5. build_vector_db.py — 源文档切片向量化，构建 FAISS 向量数据库

用法:
  python pipeline.py                  # 执行默认步骤（不含 index）
  python pipeline.py --step ingest    # 仅执行步骤 1
  python pipeline.py --step extract   # 仅执行步骤 2
  python pipeline.py --step link      # 仅执行步骤 3
  python pipeline.py --step index     # 手动单独生成 index.md 总目录
  python pipeline.py --step db        # 仅执行步骤 4
  python pipeline.py --step vector    # 仅执行步骤 5
  python pipeline.py --from extract   # 从步骤 2 执行到末尾（不含 index）
  python pipeline.py --from link --to db  # 执行步骤 3-4（跳过 index）
  python pipeline.py --from link --to index  # 显式点名 index，才会执行
  python pipeline.py --clean          # 仅清空 Wiki 输出（不执行生成步骤）
  python pipeline.py --clean -y       # 同上，跳过交互式确认（供 Web 后端调用）
"""

from sources.core.paths import BASE

import argparse
import shutil
import subprocess
import sys
import time
from pathlib import Path


PYTHON = sys.executable
WIKI_DIR = BASE / "Workspace" / "Wiki"

# 步骤定义：(步骤名, 脚本文件, 显示名称, 是否默认执行)
# index 标记为可选（False）：默认运行与普通区间运行都跳过它，
# 只有命令中显式点名 index（--step index，或 --from/--to 端点为 index）才执行。
STEPS = [
    ("ingest", "ingest_raw.py", "解析原始文档", True),
    ("extract", "extract_terms.py", "提取实体/概念", True),
    ("link", "link_terms.py", "建立文档链接", True),
    ("index", "gen_index.py", "生成索引目录（可选，问答不依赖）", False),
    ("db", "build_index_db.py", "构建关联索引数据库", True),
    ("vector", "build_vector_db.py", "构建 FAISS 向量数据库", True),
]


def clean_wiki(assume_yes: bool = False) -> bool:
    """清空 Wiki 生成产物：source/entity/concept 下的 .md 文件、index.md、索引数据库、
    向量库，以及 Word 解析产物（图片、LLM 缓存、.doc 转换临时文件）。

    assume_yes=True 时跳过交互式确认（供 Web 后端等非交互场景调用，
    二次确认由调用方负责）。"""
    targets = [WIKI_DIR / d for d in ("source", "entity", "concept")]
    files = []
    for d in targets:
        if d.is_dir():
            files.extend(d.glob("*.md"))
    # Word 解析的 LLM 缓存文件（source 下的 dotfile）
    source_dir = WIKI_DIR / "source"
    if source_dir.is_dir():
        files.extend(p for p in source_dir.glob(".*cache*.json") if p.is_file())
    # index.md
    index_file = WIKI_DIR / "index.md"
    if index_file.exists():
        files.append(index_file)
    # SQLite 索引数据库（含 WAL/SHM 伴生文件）
    for suffix in ("", "-wal", "-shm"):
        db_file = WIKI_DIR / f"wiki_index.db{suffix}"
        if db_file.exists():
            files.append(db_file)
    # FAISS 向量数据库目录（收集其中全部文件，清空后移除空目录）
    vector_dir = WIKI_DIR / "vector_db"
    if vector_dir.is_dir():
        files.extend(p for p in vector_dir.rglob("*") if p.is_file())
    # Word 解析图片目录与 .doc 转换临时目录（收集全部文件，清空后移除目录）
    extra_dirs = [WIKI_DIR / "images", WIKI_DIR / ".doc_converted"]
    for d in extra_dirs:
        if d.is_dir():
            files.extend(p for p in d.rglob("*") if p.is_file())

    if not files:
        print("[clean] 没有需要清理的文件")
        return True

    print(f"[clean] 将删除 {len(files)} 个文件：")
    print(f"  - {WIKI_DIR}/source/*.md（含 Word 解析出的分页 md）")
    print(f"  - {WIKI_DIR}/entity/*.md")
    print(f"  - {WIKI_DIR}/concept/*.md")
    print(f"  - {WIKI_DIR}/index.md")
    print(f"  - {WIKI_DIR}/wiki_index.db（及其 -wal/-shm 伴生文件）")
    print(f"  - {WIKI_DIR}/vector_db/（FAISS 向量数据库）")
    print(f"  - {WIKI_DIR}/images/ 与 {WIKI_DIR}/.doc_converted/（Word 解析产物）")
    if assume_yes:
        confirm = "y"
    else:
        try:
            confirm = input("确认清空？输入 y 继续: ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            confirm = ""
    if confirm != "y":
        print("[clean] 已取消")
        return False

    for f in files:
        f.unlink()
    # 移除已清空的目录（向量库、图片、.doc 转换临时目录，含空子目录）
    for d in [vector_dir, *extra_dirs]:
        if d.is_dir():
            shutil.rmtree(d, ignore_errors=True)
    print(f"[clean] 已删除 {len(files)} 个文件")
    return True


def run_step(name: str, script: str, desc: str) -> bool:
    """执行单个步骤，返回是否成功"""
    script_path = BASE / script
    if not script_path.exists():
        print(f"[错误] 脚本不存在: {script_path}")
        return False

    print(f"\n{'='*60}")
    print(f"  [{name}] {desc}")
    print(f"  脚本: {script}")
    print(f"{'='*60}\n")

    t0 = time.time()
    result = subprocess.run(
        [PYTHON, "-u", str(script_path)],
        cwd=str(BASE),
    )
    elapsed = time.time() - t0
    print(f"\n[{name}] 完成，耗时 {elapsed:.1f}s，退出码 {result.returncode}")
    return result.returncode == 0


def main():
    parser = argparse.ArgumentParser(
        description="Wiki 知识库构建流水线",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""\
示例:
  python pipeline.py                        # 执行默认步骤（不含 index）
  python pipeline.py --step ingest          # 仅执行原始文档解析
  python pipeline.py --step extract         # 仅执行提取
  python pipeline.py --step link            # 仅执行链接
  python pipeline.py --step index           # 手动单独生成 index.md 总目录
  python pipeline.py --step db              # 仅构建关联索引数据库
  python pipeline.py --step vector          # 仅构建 FAISS 向量数据库
  python pipeline.py --from extract         # 从提取步骤执行到末尾（不含 index）
  python pipeline.py --from link --to db    # 执行链接到数据库（跳过 index）
  python pipeline.py --from link --to index # 显式点名 index 时才执行该步
  python pipeline.py --clean                # 仅清空 Wiki 输出（不执行生成步骤）

说明:
  index（gen_index.py）是给人浏览的总目录页，问答系统不依赖它，故默认不执行；
  需要该导航页时用 --step index 手动生成。
""",
    )
    parser.add_argument(
        "--clean",
        action="store_true",
        help="仅清空 Wiki 输出（source/entity/concept 下的 .md 及 index.md），不执行任何生成步骤",
    )
    parser.add_argument(
        "-y", "--yes",
        action="store_true",
        help="配合 --clean 使用：跳过交互式确认（供 Web 后端等非交互场景调用）",
    )
    parser.add_argument(
        "--step",
        choices=[s[0] for s in STEPS],
        help="仅执行指定步骤",
    )
    parser.add_argument(
        "--from",
        dest="from_step",
        choices=[s[0] for s in STEPS],
        help="从指定步骤开始执行到末尾",
    )
    parser.add_argument(
        "--to",
        dest="to_step",
        choices=[s[0] for s in STEPS],
        help="从开头执行到指定步骤（含）",
    )
    args = parser.parse_args()

    # 互斥检查
    mode_args = [args.step, args.from_step, args.to_step, args.clean]
    specified = sum(1 for a in mode_args if a)
    if specified > 1 and not (args.from_step and args.to_step and not args.step):
        parser.error("--step / --from / --to / --clean 之间只能选一种模式")

    # 仅清空
    if args.clean:
        clean_wiki(assume_yes=args.yes)
        return

    # 确定执行范围
    step_names = [s[0] for s in STEPS]
    if args.step:
        indices = [step_names.index(args.step)]
    elif args.from_step or args.to_step:
        i_from = step_names.index(args.from_step) if args.from_step else 0
        i_to = step_names.index(args.to_step) if args.to_step else len(STEPS) - 1
        if i_from > i_to:
            parser.error(f"--from ({args.from_step}) 不能在 --to ({args.to_step}) 之后")
        indices = list(range(i_from, i_to + 1))
        # 区间运行剔除可选步骤，只有被显式作为 --from/--to 端点点名时才保留 index
        named = {args.from_step, args.to_step}
        indices = [i for i in indices if STEPS[i][3] or STEPS[i][0] in named]
    else:
        # 默认运行：仅默认步骤（不含 index）
        indices = [i for i, s in enumerate(STEPS) if s[3]]

    # 执行
    print(f"将执行步骤: {', '.join(STEPS[i][0] for i in indices)}")
    t_total = time.time()
    for i in indices:
        name, script, desc, _is_default = STEPS[i]
        ok = run_step(name, script, desc)
        if not ok:
            print(f"\n[中止] 步骤 [{name}] 失败，后续步骤不再执行")
            sys.exit(1)

    elapsed_total = time.time() - t_total
    print(f"\n{'='*60}")
    print(f"  全部完成，总耗时 {elapsed_total:.1f}s")
    print(f"{'='*60}")


if __name__ == "__main__":
    main()
