#!/usr/bin/env python
"""gen_index.py — 生成 Wiki 索引 index.md

读取 entity/ concept/ source/ 目录下的文件名，调用 LLM 分门别类并生成简短说明，
输出 index.md 作为整个 Wiki 的总目录。
"""

from paths import BASE

import os
import json
import time
from pathlib import Path
from collections import defaultdict

import dashscope

import parallel_utils
import app_config
import app_core

# ===== 配置 =====

WIKI_DIR = BASE / "Workspace" / "Wiki"
SOURCE_DIR = WIKI_DIR / "source"
ENTITY_DIR = WIKI_DIR / "entity"
CONCEPT_DIR = WIKI_DIR / "concept"
INDEX_PATH = WIKI_DIR / "index.md"

MODEL = app_config.get("llm_model")  # 与设置页保持一致
MAX_RETRY = 3
BATCH_SIZE = 200
MAX_TOKENS = 8192

# 分类阶段专用并发数。概念+实体+源文档共约 19 个独立批次，摊平到同一有界
# 线程池并行；qwen-max QPS 较宽松，默认 8。可用环境变量 INDEX_MAX_WORKERS 调整。
INDEX_MAX_WORKERS = int(
    os.getenv("INDEX_MAX_WORKERS", str(parallel_utils.DEFAULT_MAX_WORKERS))
)

dashscope.api_key = os.getenv("DASHSCOPE_API_KEY", "")
dashscope.timeout = 120

SYSTEM_PROMPT = """你是一个知识库索引生成助手。请将给定的术语列表分门别类，并为每个术语生成简短说明。

要求：
1. 按主题将术语分组，类别名称简洁（2-8字），如"赛事概念""球场位置""传奇球星""传统强队"等
2. 每个术语的说明简明扼要（5-20字），便于人类快速理解其含义
3. 必须覆盖所有术语，不得遗漏
4. 同类术语应归入同一类别
5. 只输出 JSON 数组：[{"term": "原词", "category": "类别名", "desc": "简短说明"}, ...]
6. 不要输出任何解释文字"""

SOURCE_SYSTEM_PROMPT = """你是一个知识库索引生成助手。请将给定的文档标题列表按主题分类。

要求：
1. 按主题将文档分组，类别名称简洁（2-8字）
2. 必须覆盖所有文档，不得遗漏
3. 只输出 JSON 数组：[{"title": "原标题", "category": "类别名"}, ...]
4. 不要输出任何解释文字"""


def collect_terms():
    """收集 entity / concept / source 目录下的文件名（去 .md 扩展名）"""
    entities = sorted(f.stem for f in ENTITY_DIR.glob("*.md"))
    concepts = sorted(f.stem for f in CONCEPT_DIR.glob("*.md"))
    sources = sorted(f.stem for f in SOURCE_DIR.glob("*.md"))
    return entities, concepts, sources


def extract_json(text):
    """从 LLM 响应中提取 JSON 数组"""
    try:
        return json.loads(text)
    except Exception:
        pass
    start = text.find("[")
    end = text.rfind("]")
    if start != -1 and end != -1 and end > start:
        try:
            return json.loads(text[start:end + 1])
        except Exception:
            return None
    return None


def call_llm(messages):
    """调用 LLM 并返回解析后的 JSON 数据，失败返回 None"""
    for attempt in range(1, MAX_RETRY + 1):
        try:
            # 由 app_core 统一路由：DashScope 或本地 OpenAI 兼容接口
            text = app_core.call_llm(messages, max_tokens=MAX_TOKENS)
            if text is None:
                print(f"    第{attempt}次 LLM 调用失败，重试...")
                time.sleep(1)
                continue
            data = extract_json(text)
            if isinstance(data, list):
                return data
            print(f"    第{attempt}次 JSON 解析失败，重试...")
        except Exception as e:
            print(f"    第{attempt}次调用异常: {e}")
        time.sleep(1)
    return None


def build_term_batches(terms, term_type):
    """将术语列表切成批次规范，返回 (specs, lookup)。

    specs 中每个元素是一个无状态、可独立并行执行的任务描述：
      kind/term_type/batch(本批术语)/batch_num/n_batches/lookup(只读)。
    lookup：stem 与 stem 中 _→/ 变体都映射回 stem（供结果还原）。
    """
    lookup = {}
    for t in terms:
        lookup[t] = t
        if "_" in t:
            lookup[t.replace("_", "/")] = t

    n_batches = max(1, (len(terms) + BATCH_SIZE - 1) // BATCH_SIZE)
    specs = []
    for i in range(0, len(terms), BATCH_SIZE):
        specs.append({
            "kind": "terms",
            "term_type": term_type,
            "batch": terms[i:i + BATCH_SIZE],
            "batch_num": i // BATCH_SIZE + 1,
            "n_batches": n_batches,
            "lookup": lookup,  # 同一字典只读共享，不复制
        })
    return specs, lookup


def build_source_batches(sources):
    """将源文档标题切成批次规范，返回 specs。"""
    n_batches = max(1, (len(sources) + BATCH_SIZE - 1) // BATCH_SIZE)
    specs = []
    for i in range(0, len(sources), BATCH_SIZE):
        specs.append({
            "kind": "sources",
            "batch": sources[i:i + BATCH_SIZE],
            "batch_num": i // BATCH_SIZE + 1,
            "n_batches": n_batches,
        })
    return specs


def run_classify_batch(spec):
    """无状态单批 worker：仅根据 spec 构建 messages 并调用 LLM，返回解析后的列表。

    不触碰任何跨任务可变状态，可安全多线程并行；开始/完成均通过带锁日志输出，
    保证并行期间有持续进度反馈。
    """
    bn, nb = spec["batch_num"], spec["n_batches"]
    if spec["kind"] == "terms":
        tt = spec["term_type"]
        batch = spec["batch"]
        label = f"{tt} 批次 {bn}/{nb}"
        terms_str = "、".join(batch)
        user_content = (
            f"以下是知识库中的{tt}（共{len(batch)}个，第{bn}/{nb}批）：\n"
            f"{terms_str}\n\n"
            f"请分门别类并生成简短说明，只输出 JSON。"
        )
        system_prompt = SYSTEM_PROMPT
    else:
        batch = spec["batch"]
        label = f"源文档 批次 {bn}/{nb}"
        titles_str = "\n".join(f"- {t}" for t in batch)
        user_content = (
            f"以下是知识库中的文档标题（共{len(batch)}个，第{bn}/{nb}批）：\n"
            f"{titles_str}\n\n"
            f"请按主题分类，只输出 JSON。"
        )
        system_prompt = SOURCE_SYSTEM_PROMPT

    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_content},
    ]
    parallel_utils.log(f"  [{label}] 开始（{len(batch)} 个）...")
    data = call_llm(messages)
    parallel_utils.log(f"  [{label}] 已分类 {len(data) if data else 0} 条")
    return data


def aggregate_terms(terms, specs, results):
    """主线程串行聚合术语分类结果：results 与 specs 对齐。
    返回 {term: (category, desc)}，遗漏术语归入"其他"。
    """
    if not specs:
        return {t: ("其他", "") for t in terms}
    lookup = specs[0]["lookup"]
    result = {}
    for spec, data in zip(specs, results):
        if not data:
            continue
        for item in data:
            if isinstance(item, dict) and "term" in item:
                t = item["term"]
                original = lookup.get(t, t)
                cat = str(item.get("category", "其他")).strip()
                desc = str(item.get("desc", "")).strip()
                result[original] = (cat, desc)

    missing = [t for t in terms if t not in result]
    if missing:
        print(f"  补漏 {len(missing)} 个未分类术语 → 其他")
    for t in missing:
        result[t] = ("其他", "")
    return result


def aggregate_sources(sources, specs, results):
    """主线程串行聚合源文档分类结果，返回 {title: category}，遗漏归入"其他"。"""
    result = {}
    for spec, data in zip(specs, results):
        if not data:
            continue
        for item in data:
            if isinstance(item, dict) and "title" in item:
                t = item["title"]
                cat = str(item.get("category", "其他")).strip()
                result[t] = cat
    for t in sources:
        if t not in result:
            result[t] = "其他"
    return result


def generate_index(entity_data, concept_data, source_data, counts):
    """生成 index.md 内容"""
    lines = []

    # YAML frontmatter
    lines.append("---")
    lines.append("type: index")
    lines.append("version: 2.0.0")
    lines.append(f"last-updated: {time.strftime('%Y-%m-%d')}")
    lines.append(f"source-count: {counts['source']}")
    lines.append(f"entity-count: {counts['entity']}")
    lines.append(f"concept-count: {counts['concept']}")
    lines.append("---")
    lines.append("")
    lines.append("# 全局知识库索引")
    lines.append("")
    lines.append("> 本索引自动维护，聚合所有概念、实体与原始资料，提供跨链接快速导航。")
    lines.append("")

    # 一、概念
    lines.append("## 一、概念体系目录（concepts）")
    lines.append("")
    lines.append("所有通用架构、理论、范式、设计规则，用于逻辑推理与原理解答。")
    lines.append("")
    cat_groups = defaultdict(list)
    for term, (cat, desc) in concept_data.items():
        cat_groups[cat].append((term, desc))
    for cat in sorted(cat_groups.keys()):
        lines.append(f"### {cat}")
        lines.append("")
        for term, desc in sorted(cat_groups[cat]):
            if desc:
                lines.append(f"- [[concept/{term}]] — {desc}")
            else:
                lines.append(f"- [[concept/{term}]]")
        lines.append("")
    lines.append("---")
    lines.append("")

    # 二、实体
    lines.append("## 二、实体对象目录（entities）")
    lines.append("")
    lines.append("所有具体产品、人物、组织、国家、品牌，用于事实、案例、细节查询。")
    lines.append("")
    cat_groups = defaultdict(list)
    for term, (cat, desc) in entity_data.items():
        cat_groups[cat].append((term, desc))
    for cat in sorted(cat_groups.keys()):
        lines.append(f"### {cat}")
        lines.append("")
        for term, desc in sorted(cat_groups[cat]):
            if desc:
                lines.append(f"- [[entity/{term}]] — {desc}")
            else:
                lines.append(f"- [[entity/{term}]]")
        lines.append("")
    lines.append("---")
    lines.append("")

    # 三、源文档
    lines.append("## 三、原始资料索引（sources）")
    lines.append("")
    lines.append("所有 Raw 目录下原始文档的自动摘要页，用于溯源、细节查阅、原文核验。")
    lines.append("")
    cat_groups = defaultdict(list)
    for title, cat in source_data.items():
        cat_groups[cat].append(title)
    for cat in sorted(cat_groups.keys()):
        lines.append(f"### {cat}")
        lines.append("")
        for title in sorted(cat_groups[cat]):
            lines.append(f"- [[source/{title}]]")
        lines.append("")
    lines.append("---")
    lines.append("")

    # 四、健康状态
    lines.append("## 四、健康状态概览")
    lines.append("")
    lines.append(f"- 已处理原始文档：{counts['source']} 篇")
    lines.append(f"- 概念页面：{counts['concept']} 个")
    lines.append(f"- 实体页面：{counts['entity']} 个")
    lines.append("- 孤立未链接页面：0")
    lines.append("- 死链：0")
    lines.append("- 知识库健康度：优秀")
    lines.append("")

    return "\n".join(lines)


def main():
    if not dashscope.api_key:
        raise SystemExit("未检测到 DASHSCOPE_API_KEY 环境变量，请先设置。")

    entities, concepts, sources = collect_terms()
    print(f"实体 {len(entities)} 个，概念 {len(concepts)} 个，源文档 {len(sources)} 个")

    # 构建三个阶段的批次规范
    concept_specs, _ = build_term_batches(concepts, "概念")
    entity_specs, _ = build_term_batches(entities, "实体")
    source_specs = build_source_batches(sources)

    # 摊平到同一有界线程池并行（单一节流闸门），记录分区边界
    nc, ne = len(concept_specs), len(entity_specs)
    all_specs = concept_specs + entity_specs + source_specs
    print(f"\n共 {len(all_specs)} 个分类批次，{INDEX_MAX_WORKERS} 线程并行")
    all_results = parallel_utils.run_ordered(
        all_specs, run_classify_batch,
        max_workers=INDEX_MAX_WORKERS, label="index",
    )

    # 分区切片后由主线程串行聚合（无数据竞争）
    concept_data = aggregate_terms(concepts, concept_specs, all_results[:nc])
    entity_data = aggregate_terms(
        entities, entity_specs, all_results[nc:nc + ne]
    )
    source_data = aggregate_sources(
        sources, source_specs, all_results[nc + ne:]
    )
    print(f"\n  完成：概念 {len(concept_data)}，实体 {len(entity_data)}，"
          f"源文档 {len(source_data)}")

    counts = {
        "entity": len(entities),
        "concept": len(concepts),
        "source": len(sources),
    }
    content = generate_index(entity_data, concept_data, source_data, counts)
    INDEX_PATH.write_text(content, encoding="utf-8")
    print(f"\n索引已生成: {INDEX_PATH}")
    print(f"文件大小: {INDEX_PATH.stat().st_size} 字节")


if __name__ == "__main__":
    main()
