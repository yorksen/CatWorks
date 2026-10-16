from paths import BASE

import os
import re
import json
import time
from pathlib import Path

import jieba.posseg as pseg
import dashscope

import parallel_utils
import app_config
import app_core

# ===== 配置 =====

SOURCE_DIR = BASE / "Workspace" / "Wiki" / "source"
ENTITY_DIR = BASE / "Workspace" / "Wiki" / "entity"
CONCEPT_DIR = BASE / "Workspace" / "Wiki" / "concept"

MODEL = app_config.get("llm_model")  # 与设置页保持一致
MAX_RETRY = 3

# jieba 名词类词性：用于生成分词候选提示（不作为最终判定）
NOUN_POS = {"n", "nr", "nr1", "nr2", "ns", "ns1", "ns2", "nt", "nz", "nrt", "vn", "eng", "j"}

# 去除 [[...]] wiki 标记，还原为纯文本（不依赖该标记判断是否提取）
WIKI_LINK_RE = re.compile(r"\[\[([^\[\]]+?)\]\]")

dashscope.api_key = os.getenv("DASHSCOPE_API_KEY", "")
dashscope.timeout = 120

SYSTEM_PROMPT = """你是一个知识图谱标注助手。从文档中提取"实体"和"概念"。适用任意领域（体育、企业、技术、政务等），请依据当前文档所属领域判断。概念要求高度抽象、广泛，宁缺毋滥——只保留真正具有概括性的领域概念。

【重要·逐字提取原则】
只能提取"原文中逐字出现的字符串"，严禁改写、补全、缩写、纠错、推断或跨标记合并。
- 若原文写的是"国家会议中心"，不得提取为"北京国家会议中心"。
- 若原文写的是"2023年云栖大会"（中间被 [[...]] 分隔的也要按纯文本看待，只看拼起来是否逐字出现），不得提取为"2023云栖大会"。
- 若原文只有"魔仙堡老妖怪"，不得单独提取"魔仙堡"作为子串。
- 完全不在原文中出现的词（如原文没有"微服务"二字）一律不得提取。
- 名称中的间隔符（如"蒂姆·库克"中的·）按原文逐字保留，不要增删。

实体(entity)：客观存在的具体事物。包括：人名、地名/地点、组织机构/部门、品牌/产品、特定事件/项目/会议、特定物品/资产、具体系统/平台/工具、特定文档/合同/报告等。
  示例（跨领域）：马斯克、北京、财务部、甲骨文公司、ERP系统、2024年度审计、合同管理系统、国家会议中心、图灵奖。

概念(concept)：高度抽象、广泛适用、用于组织知识的领域性范畴术语，而非具体事物或狭义描述词。仅限于：作为核心通用类别的业务/技术领域（如财务管理、供应链、云计算）、流程/阶段（如采购、报销、审批、上线、内测、发布）、角色/岗位（如经理、审核员、运维、架构师、产品经理）、方法/规则/模式（如预算制、敏捷开发、权限控制、微服务、负载均衡、DevOps）等。
  示例（跨领域）：财务管理、供应链、采购、审批、权限控制、敏捷开发、云计算、上线、架构师、微服务、负载均衡。

不要提取（既不是实体也不是概念）：狭义描述性普通名词（布局、餐盘、灯光、地标、版式、风格、色彩、质感）、形容词、动词、感叹词、网址、数字、OCR 噪声片段、过于零碎的词。

判定原则：
- 若是具体的人/地/物/机构/品牌/项目/系统/文档 → entity。
- 若是高度抽象、可泛化、概括性的领域范畴术语 → concept。
- 若只是描述场景或外观的普通名词 → 一律不提取。
- 边界情况宁可归为 entity 或不提取，也不要随意塞入 concept。

同一词语多次出现只提取一次；实体与概念互不重叠。
只输出 JSON：{"entity": ["...", ...], "concept": ["...", ...]}，不要任何解释。"""


def strip_wiki_markup(text: str) -> str:
    """将 [[X]] 还原为 X，得到纯文本（不依赖 wiki 标记判定候选）"""
    return WIKI_LINK_RE.sub(r"\1", text)


def sanitize_filename(name: str) -> str:
    name = name.strip()
    name = re.sub(r'[\\/:*?"<>|]', "_", name)
    name = name.strip(". ")
    # macOS APFS 文件名上限 255 字节，中文 UTF-8 每字 3 字节；保守截断为 80 字符兜底
    if len(name) > 80:
        name = name[:80]
    return name


# 术语名最大长度：超过即视为抓取垃圾（如搜索结果列表整行混入），直接丢弃
MAX_TERM_LEN = 30


def extract_json(text: str):
    try:
        return json.loads(text)
    except Exception:
        pass
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end != -1 and end > start:
        try:
            return json.loads(text[start:end + 1])
        except Exception:
            return None
    return None


def jieba_candidates(text: str, cap=150):
    """jieba 分词，取名词类词语作为候选提示（可能含残片/噪声，仅供参考）"""
    seen = []
    seen_set = set()
    for word, flag in pseg.cut(text):
        if len(word) >= 2 and flag in NOUN_POS and word not in seen_set:
            seen_set.add(word)
            seen.append(word)
            if len(seen) >= cap:
                break
    return seen


def extract_from_doc(text: str, candidates):
    """调用大模型从文档文本中提取实体与概念，返回 (entities, concepts)"""
    cand_str = "、".join(candidates) if candidates else "（无）"
    user_content = (
        f"【文档文本】\n{text}\n\n"
        f"【jieba 分词候选（仅供参考，可能含残片/噪声，请依据原文上下文判断，勿盲从）】\n{cand_str}\n\n"
        f"请从【文档文本】中提取全部实体和概念，只输出 JSON。"
    )
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": user_content},
    ]

    for attempt in range(1, MAX_RETRY + 1):
        try:
            # 由 app_core 统一路由：DashScope 或本地 OpenAI 兼容接口
            text = app_core.call_llm(messages)
            if text is None:
                print(f"    第{attempt}次 LLM 调用失败，重试...")
                time.sleep(1)
                continue
            data = extract_json(text)
            if isinstance(data, dict):
                ents = [s.strip() for s in data.get("entity", []) if isinstance(s, str) and s.strip()]
                cons = [s.strip() for s in data.get("concept", []) if isinstance(s, str) and s.strip()]
                # 去重（保持顺序）
                ents = list(dict.fromkeys(ents))
                cons = list(dict.fromkeys(cons))
                return ents, cons
            print(f"    第{attempt}次 JSON 解析失败，重试...")
        except Exception as e:
            print(f"    第{attempt}次调用异常: {e}")
        time.sleep(1)
    print("    警告：本文提取失败，跳过")
    return [], []


def main():
    if not dashscope.api_key:
        raise SystemExit("未检测到 DASHSCOPE_API_KEY 环境变量，请先设置。")

    ENTITY_DIR.mkdir(parents=True, exist_ok=True)
    CONCEPT_DIR.mkdir(parents=True, exist_ok=True)
    # 清空旧文件
    for d in (ENTITY_DIR, CONCEPT_DIR):
        for f in d.glob("*.md"):
            f.unlink()

    files = sorted(SOURCE_DIR.glob("*.md"))
    if not files:
        raise SystemExit(f"未在 {SOURCE_DIR} 找到 md 文件")

    def extract_one(md_file):
        """单文件任务：读入→分词候选→LLM 提取，返回 (文件名, ents, cons)。

        只读自己的文件、只产出自己的结果；jieba 与 dashscope 客户端线程安全。
        """
        raw = md_file.read_text(encoding="utf-8")
        text = strip_wiki_markup(raw)
        cands = jieba_candidates(text)
        parallel_utils.log(f"[提取] {md_file.name}（候选 {len(cands)}）")
        ents, cons = extract_from_doc(text, cands)
        return md_file.name, ents, cons

    # 跨文件并行 LLM 提取；聚合（集合更新）在全部完成后由主线程统一进行
    results = parallel_utils.run_ordered(files, extract_one, label="extract")

    entity_set, concept_set = set(), set()
    for r in results:
        if r is None:
            continue
        _name, ents, cons = r
        entity_set.update(ents)
        concept_set.update(cons)

    # 实体与概念去交集（同一词若同时出现，优先归为实体）
    concept_set -= entity_set

    # ===== 逐字可链接性后过滤 =====
    # 删除 LLM 改写/补全/幻觉产生的、无法在原文中逐字匹配的词。
    # 一个词"可链接"的条件（满足其一）：
    #   (1) 原文已有 [[term]] 完全相同的链接；
    #   (2) term（归一化后）作为子串出现在某个"非括号段"中；
    #   (3) term 跨越一个已有括号：term = (前段后缀) + inner + (后段前缀)，
    #       其中 inner 是某个 [[inner]] 的内部文本。这用于处理 "2023年[[云栖大会]]"→"2023年云栖大会"、
    #       "蒂姆·[[库克]]"→"蒂姆·库克" 这类被原标记切分的情况。
    # 间隔符 ·/・‧ 和空格 做归一化匹配，以容忍原文与术语用不同符号。
    DOT_SPACE = "·・‧ "  # U+00B7, U+30FB, U+2027, U+0020
    _norm_re = re.compile(f"[{re.escape(DOT_SPACE)}]")

    def norm(s: str) -> str:
        return _norm_re.sub("", s)

    # 读取"当前"的 source 文件内容（注意：此时 source 应为 ingest_raw.py 产出的干净版本）
    source_texts = [p.read_text(encoding="utf-8") for p in sorted(SOURCE_DIR.glob("*.md"))]
    norm_segs = []  # 非括号段的归一化文本
    exact_br = set()  # 已有的 [[term]] 原样集合
    spans = []  # 每个已有括号的 (前段归一化, inner, 后段归一化)
    for t in source_texts:
        parts = re.split(r"(\[\[[^\[\]]+?\]\])", t)
        for i in range(0, len(parts), 2):
            if parts[i]:
                norm_segs.append(norm(parts[i]))
        for i in range(1, len(parts), 2):
            br = parts[i]
            inner = br[2:-2]
            exact_br.add(br)
            before = parts[i - 1] if i >= 1 else ""
            after = parts[i + 1] if i + 1 < len(parts) else ""
            spans.append((norm(before), inner, norm(after)))

    def linkable(term: str) -> bool:
        if f"[[{term}]]" in exact_br:
            return True
        nt = norm(term)
        if not nt:
            return False
        # (2) 出现在某个非括号段
        if any(nt in s for s in norm_segs):
            return True
        # (3) 跨越某个已有括号
        for before_norm, inner, after_norm in spans:
            ni = norm(inner)
            if not ni or ni not in nt:
                continue
            idx = nt.find(ni)
            prefix = nt[:idx]
            suffix = nt[idx + len(ni):]
            if (not prefix or before_norm.endswith(prefix)) and \
               (not suffix or after_norm.startswith(suffix)):
                return True
        return False

    before_e, before_c = len(entity_set), len(concept_set)
    entity_set = {t for t in entity_set if linkable(t)}
    concept_set = {t for t in concept_set if linkable(t)}
    print(f"\n[后过滤] 实体 {before_e}->{len(entity_set)}，概念 {before_c}->{len(concept_set)}")

    # 写入空文件
    n_entity = n_concept = n_skip = 0
    for term in sorted(entity_set):
        if len(term) > MAX_TERM_LEN:
            n_skip += 1
            continue
        fname = sanitize_filename(term)
        if not fname:
            n_skip += 1
            continue
        (ENTITY_DIR / f"{fname}.md").write_text("", encoding="utf-8")
        n_entity += 1
    for term in sorted(concept_set):
        if len(term) > MAX_TERM_LEN:
            n_skip += 1
            continue
        fname = sanitize_filename(term)
        if not fname:
            n_skip += 1
            continue
        (CONCEPT_DIR / f"{fname}.md").write_text("", encoding="utf-8")
        n_concept += 1

    print(f"\n完成：实体 {n_entity} 个 -> {ENTITY_DIR}")
    print(f"      概念 {n_concept} 个 -> {CONCEPT_DIR}")
    if n_skip:
        print(f"      跳过 {n_skip} 个（文件名为空或超长垃圾）")


if __name__ == "__main__":
    main()
