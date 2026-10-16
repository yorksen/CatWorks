#!/usr/bin/env python
"""auto_retrieval.py — 自动判断检索方式后端流程

用户不指定具体检索方式时：
  1. 将问题交给 LLM，由其判断在三种检索方式中选择最匹配的一种：
       entity  实体检索（SQLite 实体/概念索引 + LLM 集合决策）
       vector  向量检索（FAISS 语义检索 + 多查询改写）
       hybrid  BM25向量检索（BM25 词面 + 向量语义加权融合）
  2. 按选择调用对应模块的处理函数
  3. 在返回结果中标注 LLM 实际选择的方式（auto_choice），供页面呈现

前端根据 data.mode（实际所选方式）决定展示实体关系图还是改写问题。
"""

import re

from app_core import call_llm
import entity_retrieval
import vector_retrieval
import hybrid_retrieval

VALID_METHODS = ("entity", "vector", "hybrid")
METHOD_LABELS = {
    "entity": "实体检索",
    "vector": "向量检索",
    "hybrid": "BM25向量检索",
}
DEFAULT_METHOD = "hybrid"   # LLM 判断失败时的兜底（词面+语义覆盖最全）


def choose_retrieval_method(query: str) -> str:
    """让 LLM 根据问题选择最佳检索方式，返回 entity/vector/hybrid。"""
    prompt = f"""你是一个检索路由助手。根据用户问题，判断应使用以下三种检索方式中的哪一种：

【entity 实体检索】基于知识库中已抽取的具体实体/概念（人名、公司、产品、术语等）与其关联文档的精确索引。
  适用：问题明确指向一个或几个具体名称，询问这些实体的情况、实体间对比、共同经历、集合关系等。
  例：「华为和小米在折叠屏手机市场的销量如何？」「阿里云的核心产品有哪些？」

【vector 向量检索】基于文本语义相似度检索，不依赖问题里出现知识库中的准确名称。
  适用：问题表述宽泛、描述性强、只给出场景或特征而没有明确实体名，需要按语义理解召回。
  例：「有哪些产品发布后口碑出现了反转？」「介绍一下分布式系统中常见的缓存策略」

【hybrid BM25向量检索】同时综合 BM25 词面关键词匹配与向量语义相似度。
  适用：问题既包含明确的关键词/专有名词，又可能需要语义扩展；或难以判断精确名称是否齐全时，兼顾准确与覆盖。
  例：「大模型微调阶段的学习率和批次大小如何设置？」「核心工程师离职之后项目架构有什么变化？」

用户问题：{query}

只输出一个词（entity / vector / hybrid），不要输出任何其他内容。"""
    messages = [
        {"role": "system", "content": "你是检索路由助手，只输出 entity、vector 或 hybrid 中的一个词。"},
        {"role": "user", "content": prompt},
    ]
    text = call_llm(messages, max_tokens=32)
    if text:
        # 在返回文本中查找合法方式名（容忍大小写、标点或多余措辞）
        t = text.strip().lower()
        if t in VALID_METHODS:
            return t
        m = re.search(r"\b(entity|vector|hybrid)\b", t)
        if m:
            return m.group(1)
    return DEFAULT_METHOD


def process_auto_query(query: str) -> dict:
    """自动判断完整流程：选择方式 → 执行对应检索 → 标注选择结果"""
    choice = choose_retrieval_method(query)
    print(f"  自动判断选择: {METHOD_LABELS[choice]} ({choice})")

    if choice == "entity":
        result = entity_retrieval.process_entity_query(query)
    elif choice == "vector":
        result = vector_retrieval.process_vector_query(query)
    else:
        result = hybrid_retrieval.process_hybrid_query(query)

    # 标注自动判断信息（data.mode 已是实际执行方式，供前端决定展示哪类卡片）
    result["auto_choice"] = choice
    result["auto_choice_label"] = METHOD_LABELS[choice]
    return result
