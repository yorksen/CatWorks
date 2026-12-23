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
"""公共分词/停用词模块：知识库 BM25 与记忆召回共用同一张停用词表。"""

from sources.core import memory_recall, text_tokens
from sources.retrieval import hybrid_retrieval


def test_stopwords_and_punctuation_filtered():
    tokens = text_tokens.tokenize("苹果手机的价格是多少？")
    assert "的" not in tokens and "是" not in tokens and "多少" not in tokens
    assert "？" not in tokens
    assert "苹果" in tokens and "手机" in tokens and "价格" in tokens


def test_shared_by_knowledge_base_and_memory():
    """两处必须走同一套过滤规则，避免「一边过滤、一边没过滤」的行为漂移。"""
    text = "请告诉我联调端口是多少"
    assert hybrid_retrieval._bm25_tokenize(text) == text_tokens.tokenize(text)
    # 记忆侧在同一过滤结果上额外做 lower，不再自带一份停用词表
    assert memory_recall._tokens("API 端口是多少") == [
        token.lower() for token in text_tokens.tokenize("API 端口是多少")
    ]
    assert not hasattr(memory_recall, "_STOPWORDS")
    assert not hasattr(hybrid_retrieval, "_BM25_STOPWORDS")


def test_knowledge_base_keeps_original_case():
    """知识库保持原有大小写行为（iPhone 不被 lower），由调用方自行决定是否归一。"""
    assert "iPhone" in hybrid_retrieval._bm25_tokenize("iPhone 15 发布")
