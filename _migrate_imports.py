#!/usr/bin/env python
"""_migrate_imports.py — 批量重写项目内部 import 引用（一次性工具，用后删除）

用法: python _migrate_imports.py <规则集>
规则集:
  core      — paths/app_config/app_core/editor_state/parallel_utils/prompts/prompt_enhancers
  docproc   — doc_to_md/word_to_md/md_to_word/md_parser/doc_rebuilder/doc_deleter
  retrieval — auto_retrieval/entity_retrieval/vector_retrieval/hybrid_retrieval
  agents    — react_agent/simple_agent
  kb        — pipeline/ingest_raw/extract_terms/link_terms/gen_index/build_index_db/build_vector_db
  webui     — webui 包整体
  entry     — launcher/gui_main

仅匹配行首（允许前导空白）的 import 语句，避免误替换。
"""

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent

PKGS = {
    "core": ["paths", "app_config", "app_core", "editor_state", "parallel_utils", "prompts", "prompt_enhancers"],
    "docproc": ["doc_to_md", "word_to_md", "md_to_word", "md_parser", "doc_rebuilder", "doc_deleter"],
    "retrieval": ["auto_retrieval", "entity_retrieval", "vector_retrieval", "hybrid_retrieval"],
    "agents": ["react_agent", "simple_agent"],
    "kb": ["pipeline", "ingest_raw", "extract_terms", "link_terms", "gen_index", "build_index_db", "build_vector_db"],
    "entry": ["launcher", "gui_main"],
}

EXCLUDE_DIRS = {"venv", "venv-win", "dist", "build", ".git", "__pycache__", ".trae", ".obsidian"}


def build_rules(pkg: str):
    """生成 (正则, 替换模板) 列表。\1 保留前导空白。"""
    rules = []
    if pkg == "webui":
        # webui 包子模块: from webui.xxx import / import webui.xxx / from webui import
        rules.append((r"^(\s*)from webui import\b", r"\1from sources.webui import"))
        rules.append((r"^(\s*)from webui\.", r"\1from sources.webui."))
        rules.append((r"^(\s*)import webui\.", r"\1import sources.webui."))
        rules.append((r"^(\s*)import webui\b", r"\1from sources import webui"))
        return rules
    mods = PKGS[pkg]
    for mod in mods:
        # from X import → from sources.<pkg>.X import
        rules.append((rf"^(\s*)from {mod} import\b", rf"\1from sources.{pkg}.{mod} import"))
        # import X（整行）→ from sources.<pkg> import X
        rules.append((rf"^(\s*)import {mod}\b", rf"\1from sources.{pkg} import {mod}"))
    return rules


def iter_py_files():
    for p in ROOT.rglob("*.py"):
        rel = p.relative_to(ROOT)
        if any(part in EXCLUDE_DIRS for part in rel.parts):
            continue
        yield p


def main():
    pkg = sys.argv[1]
    rules = [(re.compile(pat, re.MULTILINE), tmpl) for pat, tmpl in build_rules(pkg)]
    total_files = 0
    total_hits = 0
    for f in iter_py_files():
        text = f.read_text(encoding="utf-8")
        new_text = text
        hits = 0
        for rx, tmpl in rules:
            new_text, n = rx.subn(tmpl, new_text)
            hits += n
        if new_text != text:
            f.write_text(new_text, encoding="utf-8")
            total_files += 1
            total_hits += hits
            print(f"  {f.relative_to(ROOT)}: {hits} 处")
    print(f"[{pkg}] 共修改 {total_files} 个文件，{total_hits} 处引用")


if __name__ == "__main__":
    main()
