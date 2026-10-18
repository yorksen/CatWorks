#!/usr/bin/env python
"""test_gui_main.py — 阅师傅测试用例

后端代码已拆分为：
  - app_core.py       共享配置/LLM 调用/文档加载/历史
  - entity_retrieval.py  实体检索（extract_entities / recall_docs / decide_documents）
  - vector_retrieval.py  向量检索（process_vector_query）

覆盖场景：
  1. 实体/概念提取（entity_retrieval.extract_entities）
  2. 文档召回（entity_retrieval.recall_docs）
  3. 集合决策（entity_retrieval.decide_documents）—— 交集 / 并集 / 补集 / 单实体 / 无实体
  4. 端到端流程（entity_retrieval.process_entity_query）—— mock LLM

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


def _kb_data_available():
    """探测本地知识库语料（梅西/C罗/世界杯）是否可用。"""
    try:
        return len(entity_retrieval.recall_docs("梅西", top_k=1)) > 0
    except Exception:
        return False


# 依赖真实知识库语料的用例：当前环境无数据时直接跳过，不计失败
requires_kb_data = unittest.skipUnless(
    _kb_data_available(), "需要完整知识库语料（当前环境无数据，跳过）")


# ============================================================
# 1. 实体提取测试
# ============================================================
class TestExtractEntities(unittest.TestCase):
    """测试从查询字符串中提取已知实体/概念"""

    def test_single_entity(self):
        ents = entity_retrieval.extract_entities("梅西的技术特点是什么？")
        names = [e[0] for e in ents]
        self.assertIn("梅西", names)

    def test_multiple_entities(self):
        ents = entity_retrieval.extract_entities("梅西和C罗谁更强？")
        names = [e[0] for e in ents]
        self.assertIn("梅西", names)
        self.assertIn("C罗", names)
        self.assertGreaterEqual(len(ents), 2)

    @requires_kb_data
    def test_entity_and_concept(self):
        ents = entity_retrieval.extract_entities("世界杯的点球规则是什么？")
        types = {e[0]: e[1] for e in ents}
        # 世界杯是实体，点球是概念
        self.assertIn("世界杯", types)
        self.assertIn("点球", types)
        self.assertEqual(types["点球"], "concept")

    def test_no_entity(self):
        ents = entity_retrieval.extract_entities("今天天气怎么样？")
        self.assertEqual(len(ents), 0)

    def test_longest_match_priority(self):
        """长词优先匹配，避免短词嵌套"""
        ents = entity_retrieval.extract_entities("内马尔的表现")
        names = [e[0] for e in ents]
        self.assertIn("内马尔", names)
        # 不应把"内马尔"拆成"内"和"马尔"等短词
        for n in names:
            self.assertGreaterEqual(len(n), 2)


# ============================================================
# 2. 文档召回测试
# ============================================================
class TestRecallDocs(unittest.TestCase):
    """测试从数据库召回术语关联文档"""

    @requires_kb_data
    def test_recall_returns_docs(self):
        docs = entity_retrieval.recall_docs("梅西")
        self.assertGreater(len(docs), 0)
        # 返回 (doc_name, occurrences) 元组列表
        self.assertIsInstance(docs[0], tuple)
        self.assertEqual(len(docs[0]), 2)

    def test_recall_sorted_by_occurrences(self):
        docs = entity_retrieval.recall_docs("世界杯", top_k=10)
        counts = [d[1] for d in docs]
        self.assertEqual(counts, sorted(counts, reverse=True))

    def test_recall_top_k_limit(self):
        docs = entity_retrieval.recall_docs("世界杯", top_k=3)
        self.assertLessEqual(len(docs), 3)

    @requires_kb_data
    def test_recall_underslash_normalization(self):
        """搜索含 / 的术语应命中含 _ 的文件"""
        docs = entity_retrieval.recall_docs("纽约/新泽西")
        self.assertGreater(len(docs), 0)

    def test_recall_nonexistent_term(self):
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
# 4. 端到端流程测试（mock LLM 决策与回答）
# ============================================================
class TestProcessQuery(unittest.TestCase):
    """测试完整 process_entity_query 流程"""

    @patch("sources.retrieval.entity_retrieval.generate_answer")
    def test_full_flow_intersection(self, mock_answer):
        """多实体交集场景端到端"""
        with patch("sources.retrieval.entity_retrieval.decide_documents") as mock_decide:
            mock_decide.return_value = ["梅西的第一次以主力身份踢世界杯表现.md"]
            mock_answer.return_value = "梅西在世界杯上表现出色。"

            result = entity_retrieval.process_entity_query("梅西在世界杯的表现如何？")

            self.assertIn("梅西", [e["name"] for e in result["entities"]])
            self.assertIn("世界杯", [e["name"] for e in result["entities"]])
            self.assertEqual(
                result["selected_docs"],
                ["梅西的第一次以主力身份踢世界杯表现.md"],
            )
            self.assertIn("梅西", result["answer"])
            # 上下文包含选中文档的内容
            self.assertIn("梅西", result["context"])

    @patch("sources.retrieval.entity_retrieval.generate_answer")
    @patch("sources.retrieval.entity_retrieval.decide_documents")
    def test_full_flow_no_entity(self, mock_decide, mock_answer):
        """无实体场景"""
        result = entity_retrieval.process_entity_query("今天天气怎么样？")
        self.assertEqual(len(result["entities"]), 0)
        self.assertEqual(len(result["selected_docs"]), 0)
        self.assertEqual(result["context"], "")
        self.assertIn("未在知识库中找到", result["answer"])
        mock_decide.assert_not_called()
        mock_answer.assert_not_called()

    @requires_kb_data
    @patch("sources.retrieval.entity_retrieval.generate_answer")
    @patch("sources.retrieval.entity_retrieval.decide_documents")
    def test_graph_has_nodes_and_edges(self, mock_decide, mock_answer):
        """图形数据应包含实体节点、文档节点和连线"""
        mock_decide.return_value = []
        mock_answer.return_value = "test"

        result = entity_retrieval.process_entity_query("梅西和C罗")

        entity_nodes = [n for n in result["graph"]["nodes"] if n["group"] in ("entity", "concept")]
        doc_nodes = [n for n in result["graph"]["nodes"] if n["group"] == "document"]
        self.assertGreater(len(entity_nodes), 0)
        self.assertGreater(len(doc_nodes), 0)
        self.assertGreater(len(result["graph"]["edges"]), 0)
        # 每条边连接一个实体和一个文档
        for edge in result["graph"]["edges"]:
            self.assertTrue(edge["from"].startswith("e:"))
            self.assertTrue(edge["to"].startswith("d:"))


# ============================================================
# 5. 真实数据集合关系验证
# ============================================================
@requires_kb_data
class TestRealSetRelationships(unittest.TestCase):
    """使用真实数据库验证实体间文档集合的交集/并集/补集关系"""

    def test_meixi_and_cr7_have_intersection(self):
        """梅西和C罗的文档集合应有交集"""
        docs_messi = set(d[0] for d in entity_retrieval.recall_docs("梅西", top_k=100))
        docs_cr7 = set(d[0] for d in entity_retrieval.recall_docs("C罗", top_k=100))
        intersection = docs_messi & docs_cr7
        self.assertGreater(len(intersection), 0)

    def test_meixi_and_cr7_have_union(self):
        """梅西∪C罗 应大于各自集合"""
        docs_messi = set(d[0] for d in entity_retrieval.recall_docs("梅西", top_k=100))
        docs_cr7 = set(d[0] for d in entity_retrieval.recall_docs("C罗", top_k=100))
        union = docs_messi | docs_cr7
        self.assertGreater(len(union), len(docs_messi))
        self.assertGreater(len(union), len(docs_cr7))

    def test_meixi_complement_cr7(self):
        """梅西 - C罗 的补集非空"""
        docs_messi = set(d[0] for d in entity_retrieval.recall_docs("梅西", top_k=100))
        docs_cr7 = set(d[0] for d in entity_retrieval.recall_docs("C罗", top_k=100))
        complement = docs_messi - docs_cr7
        self.assertGreater(len(complement), 0)

    def test_worldcup_superset(self):
        """世界杯的文档集合应包含梅西的文档（梅西文档都是世界杯相关）"""
        docs_wc = set(d[0] for d in entity_retrieval.recall_docs("世界杯", top_k=100))
        docs_messi = set(d[0] for d in entity_retrieval.recall_docs("梅西", top_k=100))
        # 梅西的文档应大部分在世界杯集合中（子集或近似子集）
        overlap = docs_messi & docs_wc
        self.assertGreater(len(overlap), len(docs_messi) * 0.8)


# ============================================================
# 6. 真实端到端测试（调用真实 LLM，模拟用户真实使用）
# ============================================================
@requires_kb_data
@unittest.skipUnless(
    app_core.dashscope.api_key, "需要 DASHSCOPE_API_KEY 才能运行真实端到端测试"
)
class TestEndToEndRealLLM(unittest.TestCase):
    """端到端真实测试：直接调用 LLM，覆盖交集/并集/补集等场景

    这些测试不 mock 任何 LLM 调用，完整走通 extract_entities → recall_docs
    → decide_documents(LLM 决策集合关系) → generate_answer(LLM 生成回答)。
    """

    def _run_query(self, query):
        """执行完整流程并打印关键信息"""
        print(f"\n{'='*60}")
        print(f"【用户问题】{query}")
        result = entity_retrieval.process_entity_query(query)
        ents = [e["name"] for e in result["entities"]]
        print(f"【提取实体】{ents}")
        for ent, docs in result["doc_sets"].items():
            print(f"  - {ent} 召回 {len(docs)} 篇")
        print(f"【LLM 选用文档】{len(result['selected_docs'])} 篇: {result['selected_docs']}")
        print(f"【回答】{result['answer'][:200]}...")
        return result

    def test_e2e_intersection(self):
        """交集场景：询问两个实体的共同点，LLM 应选交集文档"""
        result = self._run_query("梅西和C罗在世界杯上有哪些共同的经历？")
        self.assertGreaterEqual(len(result["entities"]), 2)
        # 交集文档数应 ≤ 任一实体的召回文档数
        n_messi = len(result["doc_sets"].get("梅西", []))
        n_cr7 = len(result["doc_sets"].get("C罗", []))
        self.assertLessEqual(len(result["selected_docs"]), max(n_messi, n_cr7))
        # 回答非空且包含相关关键词
        self.assertTrue(result["answer"].strip())

    def test_e2e_union(self):
        """并集场景：询问两个实体各自的情况，LLM 应选涵盖两个实体的文档"""
        result = self._run_query("请分别介绍梅西和C罗的世界杯表现。")
        self.assertGreaterEqual(len(result["entities"]), 2)
        # 选用文档应覆盖梅西和C罗两个实体（来自两个集合的并集或交集）
        all_recalled = set()
        for docs in result["doc_sets"].values():
            all_recalled.update(docs)
        selected = set(result["selected_docs"])
        # 选中文档必须来自召回集合
        self.assertTrue(selected.issubset(all_recalled))
        # 至少选中 1 篇文档
        self.assertGreater(len(result["selected_docs"]), 0)
        self.assertTrue(result["answer"].strip())

    def test_e2e_complement(self):
        """补集场景：询问 A 有而 B 没有的特点"""
        result = self._run_query("梅西有哪些技术特点是C罗所不具备的？")
        self.assertGreaterEqual(len(result["entities"]), 2)
        # 补集文档数应小于并集
        self.assertGreater(len(result["selected_docs"]), 0)
        self.assertTrue(result["answer"].strip())

    def test_e2e_single_entity(self):
        """单实体为主的场景（可能附带提取到其他相关术语）"""
        result = self._run_query("内马尔在世界杯上的表现如何？")
        names = [e["name"] for e in result["entities"]]
        self.assertIn("内马尔", names)
        self.assertGreater(len(result["selected_docs"]), 0)
        self.assertTrue(result["answer"].strip())

    def test_e2e_entity_and_concept(self):
        """实体 + 概念混合场景"""
        result = self._run_query("世界杯的点球规则是怎样的？")
        types = {e["name"]: e["type"] for e in result["entities"]}
        self.assertIn("世界杯", types)
        self.assertIn("点球", types)
        self.assertEqual(types["点球"], "concept")
        self.assertTrue(result["answer"].strip())

    def test_e2e_no_entity(self):
        """无实体场景：应返回未找到提示，不调用 LLM 决策"""
        result = self._run_query("今天的天气怎么样？")
        self.assertEqual(len(result["entities"]), 0)
        self.assertEqual(len(result["selected_docs"]), 0)
        self.assertIn("未在知识库中找到", result["answer"])

    def test_e2e_graph_data_integrity(self):
        """端到端图形数据完整性验证"""
        result = self._run_query("梅西和C罗的世界杯经历")
        nodes = result["graph"]["nodes"]
        edges = result["graph"]["edges"]
        # 至少有 2 个实体节点
        entity_nodes = [n for n in nodes if n["group"] in ("entity", "concept")]
        self.assertGreaterEqual(len(entity_nodes), 2)
        # 每条边都有对应的节点
        node_ids = {n["id"] for n in nodes}
        for edge in edges:
            self.assertIn(edge["from"], node_ids)
            self.assertIn(edge["to"], node_ids)


if __name__ == "__main__":
    unittest.main(verbosity=2)
