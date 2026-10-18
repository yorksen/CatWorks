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

from sources.core.app_core import call_llm
from sources.core import prompts
from sources.retrieval import entity_retrieval
from sources.retrieval import vector_retrieval
from sources.retrieval import hybrid_retrieval

VALID_METHODS = ("entity", "vector", "hybrid")
METHOD_LABELS = {
    "entity": "实体检索",
    "vector": "向量检索",
    "hybrid": "BM25向量检索",
}
DEFAULT_METHOD = "hybrid"   # LLM 判断失败时的兜底（词面+语义覆盖最全）


def choose_retrieval_method(query: str) -> str:
    """让 LLM 根据问题选择最佳检索方式，返回 entity/vector/hybrid。"""
    prompt = prompts.retrieval_route_prompt(query)
    messages = [
        {"role": "system", "content": prompts.RETRIEVAL_ROUTE_SYSTEM},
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
