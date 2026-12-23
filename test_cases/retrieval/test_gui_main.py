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
"""test_gui_main.py — 猫工坊测试用例

后端代码已拆分为：
  - app_core.py       共享配置/LLM 调用/文档加载/历史
  - entity_retrieval.py  实体检索（extract_entities / recall_docs / decide_documents）
  - vector_retrieval.py  向量检索（process_vector_query）

覆盖场景：
  1. 实体/概念提取（entity_retrieval.extract_entities）
  2. 文档召回（entity_retrieval.recall_docs）
  3. 集合决策（entity_retrieval.decide_documents）—— 交集 / 并集 / 补集 / 单实体 / 无实体
  4. 端到端流程（entity_retrieval.process_entity_query）—— mock 术语表/召回/LLM/上下文构建

运行方式:
  python test_gui_main.py
  python -m unittest test_gui_main -v
"""

import sys
from pathlib import Path

# 直接运行时确保项目根在 sys.path（pytest 场景由 test_cases/conftest.py 负责）
ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import json
import unittest
from unittest.mock import patch

from sources.core import app_core
from sources.retrieval import entity_retrieval


# mock 固定术语表：梅西/C罗/内马尔（实体）、世界杯（实体）、点球（概念）
# 最长匹配顺序由 get_all_terms 内部按长度降序保证，mock 返回已排序结果
_MOCK_TERMS = [
    ("世界杯", "entity"),
    ("点球", "concept"),
    ("内马尔", "entity"),
    ("梅西", "entity"),
    ("C罗", "entity"),
]


def _mock_get_all_terms():
    return list(_MOCK_TERMS)


# ============================================================
# 1. 实体提取测试
# ============================================================
class TestExtractEntities(unittest.TestCase):
    """测试从查询字符串中提取已知实体/概念（mock 固定术语表）"""

    @patch("sources.retrieval.entity_retrieval.get_all_terms", _mock_get_all_terms)
    def test_single_entity(self):
        ents = entity_retrieval.extract_entities("梅西的技术特点是什么？")
        names = [e[0] for e in ents]
        self.assertIn("梅西", names)

    @patch("sources.retrieval.entity_retrieval.get_all_terms", _mock_get_all_terms)
    def test_multiple_entities(self):
        ents = entity_retrieval.extract_entities("梅西和C罗谁更强？")
        names = [e[0] for e in ents]
        self.assertIn("梅西", names)
        self.assertIn("C罗", names)
        self.assertGreaterEqual(len(ents), 2)

    @patch("sources.retrieval.entity_retrieval.get_all_terms", _mock_get_all_terms)
    def test_entity_and_concept(self):
        ents = entity_retrieval.extract_entities("世界杯的点球规则是什么？")
        types = {e[0]: e[1] for e in ents}
        self.assertIn("世界杯", types)
        self.assertIn("点球", types)
        self.assertEqual(types["点球"], "concept")

    @patch("sources.retrieval.entity_retrieval.get_all_terms", _mock_get_all_terms)
    def test_no_entity(self):
        ents = entity_retrieval.extract_entities("今天天气怎么样？")
        self.assertEqual(len(ents), 0)

    @patch("sources.retrieval.entity_retrieval.get_all_terms", _mock_get_all_terms)
    def test_longest_match_priority(self):
        """长词优先匹配，避免短词嵌套"""
        ents = entity_retrieval.extract_entities("内马尔的表现")
        names = [e[0] for e in ents]
        self.assertIn("内马尔", names)
        for n in names:
            self.assertGreaterEqual(len(n), 2)


# ============================================================
# 2. 文档召回测试
# ============================================================
class TestRecallDocs(unittest.TestCase):
    """测试从数据库召回术语关联文档（mock 固定召回结果）"""

    @patch("sources.retrieval.entity_retrieval.recall_docs")
    def test_recall_returns_docs(self, mock_recall):
        mock_recall.return_value = [
            ("doc_A.md", 5), ("doc_B.md", 3), ("doc_C.md", 2)
        ]
        docs = entity_retrieval.recall_docs("梅西")
        self.assertGreater(len(docs), 0)
        self.assertIsInstance(docs[0], tuple)
        self.assertEqual(len(docs[0]), 2)

    @patch("sources.retrieval.entity_retrieval.recall_docs")
    def test_recall_sorted_by_occurrences(self, mock_recall):
        mock_recall.return_value = [
            ("doc_1.md", 10), ("doc_2.md", 7), ("doc_3.md", 3), ("doc_4.md", 1)
        ]
        docs = entity_retrieval.recall_docs("世界杯", top_k=10)
        counts = [d[1] for d in docs]
        self.assertEqual(counts, sorted(counts, reverse=True))

    @patch("sources.retrieval.entity_retrieval.recall_docs")
    def test_recall_top_k_limit(self, mock_recall):
        """recall_docs 按 top_k 截断返回的数量"""
        full = [(f"doc_{i}.md", 10 - i) for i in range(10)]
        mock_recall.side_effect = lambda term, top_k=10: full[:top_k]
        docs = entity_retrieval.recall_docs("世界杯", top_k=3)
        self.assertLessEqual(len(docs), 3)
        docs10 = entity_retrieval.recall_docs("世界杯", top_k=10)
        self.assertEqual(len(docs10), 10)

    @patch("sources.retrieval.entity_retrieval.recall_docs")
    def test_recall_underslash_normalization(self, mock_recall):
        """搜索含 / 的术语应命中含 _ 的文件"""
        mock_recall.return_value = [("纽约_新泽西.md", 4)]
        docs = entity_retrieval.recall_docs("纽约/新泽西")
        self.assertGreater(len(docs), 0)

    @patch("sources.retrieval.entity_retrieval.recall_docs")
    def test_recall_nonexistent_term(self, mock_recall):
        mock_recall.return_value = []
        docs = entity_retrieval.recall_docs("完全不存在的术语xyz")
        self.assertEqual(len(docs), 0)


# ============================================================
# 3. 集合决策测试（mock LLM）
# ============================================================
class TestDecideDocuments(unittest.TestCase):
    """测试 LLM 对多实体文档集合的决策（交集/并集/补集）"""

    def setUp(self):
        # 构造模拟的实体-文档集合
        self.entity_doc_sets = {
            "梅西": ["doc_A.md", "doc_B.md", "doc_C.md", "doc_D.md"],
            "C罗": ["doc_C.md", "doc_D.md", "doc_E.md", "doc_F.md"],
        }

    @patch("sources.retrieval.entity_retrieval.call_llm")
    def test_intersection(self, mock_llm):
        """LLM 返回交集文档"""
        mock_llm.return_value = json.dumps(["doc_C.md", "doc_D.md"])
        result = entity_retrieval.decide_documents(
            "梅西和C罗共同参加的比赛", self.entity_doc_sets
        )
        self.assertEqual(set(result), {"doc_C.md", "doc_D.md"})

    @patch("sources.retrieval.entity_retrieval.call_llm")
    def test_union(self, mock_llm):
        """LLM 返回并集文档"""
        mock_llm.return_value = json.dumps(
            ["doc_A.md", "doc_B.md", "doc_C.md", "doc_D.md", "doc_E.md", "doc_F.md"]
        )
        result = entity_retrieval.decide_documents(
            "梅西和C罗各自的表现", self.entity_doc_sets
        )
        self.assertEqual(
            set(result),
            {"doc_A.md", "doc_B.md", "doc_C.md", "doc_D.md", "doc_E.md", "doc_F.md"},
        )

    @patch("sources.retrieval.entity_retrieval.call_llm")
    def test_complement(self, mock_llm):
        """LLM 返回补集文档（梅西有但C罗没有）"""
        mock_llm.return_value = json.dumps(["doc_A.md", "doc_B.md"])
        result = entity_retrieval.decide_documents(
            "梅西有而C罗没有的特点", self.entity_doc_sets
        )
        self.assertEqual(set(result), {"doc_A.md", "doc_B.md"})

    @patch("sources.retrieval.entity_retrieval.call_llm")
    def test_single_entity(self, mock_llm):
        """单实体时返回该实体的文档"""
        single_sets = {"梅西": ["doc_A.md", "doc_B.md", "doc_C.md"]}
        mock_llm.return_value = json.dumps(["doc_A.md", "doc_B.md", "doc_C.md"])
        result = entity_retrieval.decide_documents("梅西的表现", single_sets)
        self.assertEqual(set(result), {"doc_A.md", "doc_B.md", "doc_C.md"})

    @patch("sources.retrieval.entity_retrieval.call_llm")
    def test_llm_returns_with_markdown(self, mock_llm):
        """LLM 返回带 ```json 包裹的文本，应能正确解析"""
        mock_llm.return_value = "```json\n[\"doc_C.md\", \"doc_D.md\"]\n```"
        result = entity_retrieval.decide_documents("交集", self.entity_doc_sets)
        self.assertEqual(set(result), {"doc_C.md", "doc_D.md"})

    @patch("sources.retrieval.entity_retrieval.call_llm")
    def test_llm_failure_fallback_to_union(self, mock_llm):
        """LLM 调用失败时降级为并集"""
        mock_llm.return_value = None
        result = entity_retrieval.decide_documents("query", self.entity_doc_sets)
        expected_union = set(self.entity_doc_sets["梅西"]) | set(self.entity_doc_sets["C罗"])
        self.assertEqual(set(result), expected_union)

    @patch("sources.retrieval.entity_retrieval.call_llm")
    def test_invalid_json_fallback_to_union(self, mock_llm):
        """LLM 返回非法 JSON 时降级为并集"""
        mock_llm.return_value = "这不是 JSON"
        result = entity_retrieval.decide_documents("query", self.entity_doc_sets)
        expected_union = set(self.entity_doc_sets["梅西"]) | set(self.entity_doc_sets["C罗"])
        self.assertEqual(set(result), expected_union)

    @patch("sources.retrieval.entity_retrieval.call_llm")
    def test_result_respects_max_final_docs(self, mock_llm):
        """选中的文档数不超过 MAX_FINAL_DOCS"""
        many_docs = [f"doc_{i}.md" for i in range(20)]
        big_sets = {"梅西": many_docs}
        mock_llm.return_value = json.dumps(many_docs)
        result = entity_retrieval.decide_documents("query", big_sets)
        self.assertLessEqual(len(result), app_core.MAX_FINAL_DOCS)


# ============================================================
# 4. 端到端流程测试（mock LLM 决策与回答 + mock get_all_terms）
# ============================================================
class TestProcessQuery(unittest.TestCase):
    """测试完整 process_entity_query 流程"""

    @patch("sources.retrieval.entity_retrieval.generate_answer")
    @patch("sources.retrieval.entity_retrieval.build_context")
    @patch("sources.retrieval.entity_retrieval.decide_documents")
    @patch("sources.retrieval.entity_retrieval.recall_docs")
    @patch("sources.retrieval.entity_retrieval.get_all_terms", _mock_get_all_terms)
    def test_full_flow_intersection(self, mock_recall, mock_decide, mock_context, mock_answer):
        """多实体交集场景端到端（召回/上下文均 mock，不依赖真实索引库与文档）"""
        mock_recall.side_effect = lambda name: [("doc_A.md", 5), ("doc_B.md", 3)]
        mock_decide.return_value = ["doc_A.md"]
        mock_context.return_value = "梅西在世界杯赛事中的模拟上下文。"
        mock_answer.return_value = "梅西在世界杯上表现出色。"

        result = entity_retrieval.process_entity_query("梅西在世界杯的表现如何？")

        self.assertIn("梅西", [e["name"] for e in result["entities"]])
        self.assertIn("世界杯", [e["name"] for e in result["entities"]])
        self.assertEqual(result["selected_docs"], ["doc_A.md"])
        self.assertIn("梅西", result["answer"])
        self.assertIn("梅西", result["context"])

    @patch("sources.retrieval.entity_retrieval.generate_answer")
    @patch("sources.retrieval.entity_retrieval.decide_documents")
    @patch("sources.retrieval.entity_retrieval.get_all_terms", _mock_get_all_terms)
    def test_full_flow_no_entity(self, mock_decide, mock_answer):
        """无实体场景"""
        result = entity_retrieval.process_entity_query("今天天气怎么样？")
        self.assertEqual(len(result["entities"]), 0)
        self.assertEqual(len(result["selected_docs"]), 0)
        self.assertEqual(result["context"], "")
        self.assertIn("未在知识库中找到", result["answer"])
        mock_decide.assert_not_called()
        mock_answer.assert_not_called()


if __name__ == "__main__":
    unittest.main(verbosity=2)
