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
"""test_batch_translator.py — 非中文内容批量翻译服务测试

覆盖 specs/文档解析与格式转换.md 第 5 节的验收标准：
- 正文以非中文为主（FOREIGN_RE 触发）时调用 LLM 翻译为中文
- 分批：每批 25 条或 2500 字符
- 候选模型 qwen-flash / qwen-turbo 依次尝试
- 译文按原文 md5 缓存 .translate_cache.json，二次重建不重复翻译
- 整句纯外文被原样回显时，用整句翻译提示词兜底重试一次
- 无 API key / 翻译失败 / 原样回显时保留原文，且不写入缓存（下次自动重试）

LLM 调用（dashscope Generation / 本地 OpenAI 兼容路由）全部 mock，离线运行。
"""

import json
from types import SimpleNamespace

import pytest

from sources.core import app_core
from sources.docproc import batch_translator
from sources.docproc.batch_translator import BatchTranslator


# ---- FOREIGN_RE 检测 ----

class TestNeedsTranslation:
    @pytest.mark.parametrize("text", [
        "Hello world",          # 连续英文
        "这是 Japanese テスト",  # 日文假名
        "한국어 텍스트",          # 韩文
        "mixed 中文 and English",
    ])
    def test_foreign_text_needs_translation(self, text):
        assert BatchTranslator.needs_translation(text) is True

    @pytest.mark.parametrize("text", [
        "纯中文正文。",
        "数字 123 与标点，。",
        "单个字母 a b 不算",     # 不连续的两个以上英文字母
        "",
    ])
    def test_chinese_text_skipped(self, text):
        assert BatchTranslator.needs_translation(text) is False


# ---- 翻译主流程 ----

@pytest.fixture()
def translator(tmp_path, monkeypatch):
    """临时缓存文件 + 测试用 api_key 的翻译器。

    固定 provider=dashscope：本文件只 mock 了 DashScope 的 Generation.call。若沿用
    本机设置页写入的 local provider，请求会改走 app_core.call_llm 发起真实模型调用，
    既与「全部 mock、离线运行」的约定相悖，也会让断言随本机配置变化。
    """
    monkeypatch.setattr(batch_translator.dashscope, "api_key", "test-key")
    monkeypatch.setattr(app_core, "get_llm_config",
                        lambda: {"provider": "dashscope", "model": "qwen-flash",
                                 "api_key": "test-key", "base_url": ""})
    return BatchTranslator(tmp_path / ".translate_cache.json")


def _generation_ok(_unused):
    """构造按批次原文返回「译文：」前缀的假 Generation.call。

    提示词模板内含 [1] 等方括号，JSON 数组在末尾，故用 rindex 定位。
    """
    def call(model, messages, result_format):
        prompt = messages[0]["content"]
        batch = json.loads(prompt[prompt.rindex("["):])
        return SimpleNamespace(
            status_code=200,
            output=SimpleNamespace(choices=[SimpleNamespace(
                message=SimpleNamespace(
                    content=json.dumps(["译文:" + t for t in batch],
                                       ensure_ascii=False)))]))
    return call


class TestTranslateAll:
    def test_no_foreign_text_returns_empty(self, translator, monkeypatch):
        monkeypatch.setattr(batch_translator.Generation, "call",
                            lambda **kw: pytest.fail("纯中文不应调用模型"))
        assert translator.translate_all(["纯中文一", "纯中文二"]) == {}

    def test_missing_api_key_skips(self, tmp_path, monkeypatch):
        monkeypatch.setattr(batch_translator.dashscope, "api_key", None)
        t = BatchTranslator(tmp_path / ".translate_cache.json")
        monkeypatch.setattr(batch_translator.Generation, "call",
                            lambda **kw: pytest.fail("无密钥不应调用模型"))
        assert t.translate_all(["Hello world"]) == {}

    def test_translates_and_caches_by_md5(self, tmp_path, translator, monkeypatch):
        calls = []
        monkeypatch.setattr(
            batch_translator.Generation, "call",
            lambda **kw: (calls.append(kw), _generation_ok(None)(**kw))[1])
        out = translator.translate_all(["Hello world", "Good morning"])
        assert out == {"Hello world": "译文:Hello world",
                       "Good morning": "译文:Good morning"}
        assert len(calls) == 1
        # 缓存落盘且键为原文 md5
        cache = json.loads(
            (tmp_path / ".translate_cache.json").read_text(encoding="utf-8"))
        import hashlib
        assert hashlib.md5("Hello world".encode()).hexdigest() in cache

    def test_second_run_hits_cache_without_model_call(
            self, tmp_path, translator, monkeypatch):
        monkeypatch.setattr(batch_translator.Generation, "call",
                            _generation_ok(None))
        translator.translate_all(["Hello world"])
        # 新实例从磁盘重载缓存 → 二次重建不再调用模型
        reloaded = BatchTranslator(tmp_path / ".translate_cache.json")
        monkeypatch.setattr(batch_translator.Generation, "call",
                            lambda **kw: pytest.fail("命中缓存不应调用模型"))
        assert reloaded.translate_all(["Hello world"]) == {
            "Hello world": "译文:Hello world"}

    def test_duplicates_deduped_before_translation(self, translator, monkeypatch):
        batches = []
        monkeypatch.setattr(
            batch_translator.Generation, "call",
            lambda **kw: (batches.append(1), _generation_ok(None)(**kw))[1])
        out = translator.translate_all(["Hello", "Hello", "Hello"])
        assert len(batches) == 1                              # 去重后只翻一次
        assert out == {"Hello": "译文:Hello"}


class TestBatching:
    """分批规则：每批 ≤25 条且 ≤2500 字符。"""

    def _collect_batches(self, translator, monkeypatch):
        batches = []

        def call(model, messages, result_format):
            prompt = messages[0]["content"]
            batch = json.loads(prompt[prompt.rindex("["):])
            batches.append(batch)
            return SimpleNamespace(
                status_code=200,
                output=SimpleNamespace(choices=[SimpleNamespace(
                    message=SimpleNamespace(
                        content=json.dumps(["译文:" + t for t in batch],
                                           ensure_ascii=False)))]))

        monkeypatch.setattr(batch_translator.Generation, "call", call)
        return batches

    def test_25_items_per_batch(self, translator, monkeypatch):
        batches = self._collect_batches(translator, monkeypatch)
        translator.translate_all([f"English sentence number {i}" for i in range(30)])
        assert [len(b) for b in batches] == [25, 5]           # 25 条/批

    def test_2500_chars_per_batch(self, translator, monkeypatch):
        batches = self._collect_batches(translator, monkeypatch)
        # 每条 1200 字符 → 每批最多 2 条（2400），第 3 条进下一批
        translator.translate_all([f"{'x' * 1200}{i}" for i in range(5)])
        assert [len(b) for b in batches] == [2, 2, 1]
        for b in batches:
            assert sum(len(t) for t in b) <= 2500


class TestFallbacks:
    def test_first_model_fails_falls_back_to_second(self, translator, monkeypatch):
        models = []

        def call(model, messages, result_format):
            models.append(model)
            if model == "qwen-flash":
                raise TimeoutError("qwen-flash 不可用")
            return _generation_ok(None)(model=model, messages=messages,
                                        result_format=result_format)

        monkeypatch.setattr(batch_translator.Generation, "call", call)
        # batch_translator 复用 image_describer.call_with_retry，退避 sleep 打桩
        from sources.docproc import image_describer
        monkeypatch.setattr(image_describer.time, "sleep", lambda s: None)

        out = translator.translate_all(["Hello world"])
        assert out == {"Hello world": "译文:Hello world"}
        # 首个模型经 call_with_retry 重试 3 次后，才回退到下一个候选模型
        assert models == ["qwen-flash"] * 3 + ["qwen-turbo"]

    def test_all_models_fail_keeps_original(self, translator, monkeypatch):
        from sources.docproc import image_describer
        monkeypatch.setattr(image_describer.time, "sleep", lambda s: None)
        monkeypatch.setattr(
            batch_translator.Generation, "call",
            lambda **kw: (_ for _ in ()).throw(TimeoutError("全部失败")))
        out = translator.translate_all(["Hello world"])
        assert out == {}                       # 无译文，调用方保留原文
        assert translator.cache == {}          # 失败结果不入缓存，下次重试

    def test_bad_model_output_keeps_original(self, translator, monkeypatch):
        bad = SimpleNamespace(
            status_code=200,
            output=SimpleNamespace(choices=[SimpleNamespace(
                message=SimpleNamespace(content="这不是JSON数组"))]))
        monkeypatch.setattr(batch_translator.Generation, "call", lambda **kw: bad)
        out = translator.translate_all(["Hello world"])
        assert out == {}
        assert translator.cache == {}

    def test_length_mismatch_keeps_original(self, translator, monkeypatch):
        short = SimpleNamespace(
            status_code=200,
            output=SimpleNamespace(choices=[SimpleNamespace(
                message=SimpleNamespace(content='["只有一条"]'))]))
        monkeypatch.setattr(batch_translator.Generation, "call", lambda **kw: short)
        out = translator.translate_all(["Hello one", "Hello two"])
        assert out == {}
        assert translator.cache == {}

    def test_local_provider_routes_to_call_llm(self, translator, monkeypatch):
        monkeypatch.setattr(app_core, "get_llm_config",
                            lambda: {"provider": "local"})
        captured = []
        monkeypatch.setattr(
            app_core, "call_llm",
            lambda messages: (captured.append(messages),
                              '["译文:Hello world"]')[1])
        monkeypatch.setattr(batch_translator.Generation, "call",
                            lambda **kw: pytest.fail("本地路由不应走 DashScope"))
        out = translator.translate_all(["Hello world"])
        assert out == {"Hello world": "译文:Hello world"}
        assert len(captured) == 1


class TestIdentityEcho:
    """整句纯外文时模型可能原样回显：需用整句翻译提示词兜底重试。"""

    @staticmethod
    def _resp(batch):
        return SimpleNamespace(
            status_code=200,
            output=SimpleNamespace(choices=[SimpleNamespace(
                message=SimpleNamespace(
                    content=json.dumps(batch, ensure_ascii=False)))]))

    def test_echo_retried_with_full_prompt(self, translator, monkeypatch):
        prompts_seen = []

        def call(model, messages, result_format):
            prompt = messages[0]["content"]
            prompts_seen.append(prompt)
            batch = json.loads(prompt[prompt.rindex("["):])
            if "请把每个元素中的非中文内容翻译为中文" in prompt:
                return self._resp([t + "（这是中文译文）" for t in batch])
            return self._resp(batch)           # 第一遍原样回显

        monkeypatch.setattr(batch_translator.Generation, "call", call)
        out = translator.translate_all(["It's a very good day today."])
        assert out == {"It's a very good day today.":
                       "It's a very good day today.（这是中文译文）"}
        assert len(prompts_seen) == 2

    def test_echo_not_cached_and_retried_next_run(self, translator, monkeypatch):
        calls = []

        def echo(model, messages, result_format):
            calls.append(1)
            prompt = messages[0]["content"]
            return self._resp(json.loads(prompt[prompt.rindex("["):]))

        monkeypatch.setattr(batch_translator.Generation, "call", echo)
        assert translator.translate_all(["Hello world"]) == {}
        assert translator.cache == {}
        assert translator.translate_all(["Hello world"]) == {}
        assert len(calls) == 4                # 每轮两遍（常规 + 整句兜底），无缓存命中

    def test_identity_cache_entry_treated_as_miss(self, translator, monkeypatch):
        import hashlib
        translator.cache[hashlib.md5(b"Hello world").hexdigest()] = "Hello world"
        monkeypatch.setattr(batch_translator.Generation, "call", _generation_ok(None))
        # 旧版本把失败结果写成恒等映射：应视为未命中并重新翻译
        assert translator.translate_all(["Hello world"]) == {
            "Hello world": "译文:Hello world"}
