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
"""batch_translator.py — 文本批量翻译服务

职责单一：批量为文档中的非中文文本附中文翻译（DashScope 云端按候选模型
列表依次尝试，本地部署走 OpenAI 兼容路由），成功译文按 md5 缓存；失败或
原样回显不写缓存，下次重建自动重试。
由 word_to_md 的文档转换链路消费。
"""

import hashlib
import json
import re
import threading
from pathlib import Path

import dashscope
from dashscope import Generation

from sources.core import app_core
from sources.core import prompts
from sources.docproc.image_describer import call_with_retry

TRANSLATE_MODELS = ["qwen-flash", "qwen-turbo"]

# 含连续英文字母、日文假名或韩文即视为需翻译
FOREIGN_RE = re.compile(r"[A-Za-z]{2,}|[぀-ヿ]|[가-힯]")


class BatchTranslator:
    """批量为文本中的非中文内容附中文翻译，结果按 md5 缓存。

    多线程共享单例：translate_all 整体加锁。翻译是"收集-批量"模式，
    串行执行可保证缓存文件与分批逻辑不竞争；最耗时的图片描述已在锁外并行。
    """

    def __init__(self, cache_path):
        self.cache_path = Path(cache_path)
        self.cache = {}
        if self.cache_path.exists():
            try:
                self.cache = json.loads(self.cache_path.read_text(encoding="utf-8"))
            except Exception:
                self.cache = {}
        self._lock = threading.Lock()

    @staticmethod
    def needs_translation(text):
        return bool(FOREIGN_RE.search(text))

    def _cached(self, text):
        """返回有效缓存；与原样回显（失败时写入的恒等映射）区分开，后者视为未命中。"""
        hit = self.cache.get(hashlib.md5(text.encode()).hexdigest())
        return hit if hit and hit != text else None

    def translate_all(self, texts):
        """texts: 需要去重前的原文列表，返回 {原文: 附翻译后的文本}。"""
        with self._lock:
            uniq = list(dict.fromkeys(t for t in texts if t and self.needs_translation(t)))
            if not uniq:
                return {}
            if not dashscope.api_key:
                print("  [警告] 未设置 DASHSCOPE_API_KEY，跳过文本翻译")
                return {}

            todo = [t for t in uniq if self._cached(t) is None]
            # 按条数与总长度分批，尽量少的调用次数
            batches, cur, cur_len = [], [], 0
            for t in todo:
                if cur and (len(cur) >= 25 or cur_len + len(t) > 2500):
                    batches.append(cur)
                    cur, cur_len = [], 0
                cur.append(t)
                cur_len += len(t)
            if cur:
                batches.append(cur)

            for i, batch in enumerate(batches, 1):
                print(f"  [翻译批次 {i}/{len(batches)}] {len(batch)} 条")
                self._translate_batch(batch)
            if todo:
                self.cache_path.write_text(
                    json.dumps(self.cache, ensure_ascii=False, indent=2), encoding="utf-8"
                )
            return {t: self._cached(t) for t in uniq if self._cached(t)}

    def _translate_batch(self, batch):
        # 第一遍：常规「单词/短语后附中文」提示词
        got = self._request(batch, prompts.TRANSLATE_PROMPT) or [None] * len(batch)
        # 整句纯外文时模型可能原样回显：只对回显项用整句翻译提示词再试一次
        pending = [i for i, src in enumerate(batch)
                   if got[i] == src and self.needs_translation(src)]
        if pending:
            again = self._request([batch[i] for i in pending],
                                  prompts.TRANSLATE_FULL_PROMPT) or []
            for i, anno in zip(pending, again):
                if anno and anno != batch[i]:
                    got[i] = anno
        failed = 0
        for orig, anno in zip(batch, got):
            # 失败与原样回显都不写缓存，避免把未翻译结果永久固化，下次继续重试
            if not anno or anno == orig:
                failed += 1
                continue
            self.cache[hashlib.md5(orig.encode()).hexdigest()] = anno
        if failed:
            print(f"  [警告] 翻译失败，{failed} 条文本保留原文（未缓存，下次重试）")

    def _request(self, batch, template):
        """按配置路由调用模型，返回与 batch 等长的字符串数组或 None。"""
        prompt = template + json.dumps(batch, ensure_ascii=False)
        # 本地部署 LLM：走统一的 OpenAI 兼容路由，直接使用设置页配置的模型
        if app_core.get_llm_config()["provider"] == "local":
            content = app_core.call_llm([{"role": "user", "content": prompt}])
            arr = self._parse_json_array(content) if content else None
            return arr if arr is not None and len(arr) == len(batch) else None
        return self._request_dashscope(batch, prompt)

    def _request_dashscope(self, batch, prompt):
        """DashScope 云端：按候选模型列表依次尝试。"""
        for model in TRANSLATE_MODELS:
            try:
                resp = call_with_retry(lambda: Generation.call(
                    model=model,
                    messages=[{"role": "user", "content": prompt}],
                    result_format="message",
                ))
            except Exception:
                continue
            if resp.status_code != 200:
                continue
            arr = self._parse_json_array(resp.output.choices[0].message.content)
            if arr is not None and len(arr) == len(batch):
                return arr
        return None

    @staticmethod
    def _parse_json_array(content):
        content = content.strip()
        m = re.search(r"\[.*\]", content, re.DOTALL)
        if not m:
            return None
        try:
            arr = json.loads(m.group(0))
        except json.JSONDecodeError:
            return None
        return arr if isinstance(arr, list) and all(isinstance(x, str) for x in arr) else None


# 文本翻译器进程内单例（缓存文件全局共享，必须共用同一实例）
_translator = None
_singleton_lock = threading.Lock()


def get_translator():
    from sources.core.paths import BASE

    global _translator
    if _translator is None:
        with _singleton_lock:
            if _translator is None:
                _translator = BatchTranslator(
                    BASE / "Workspace" / "Wiki" / "source" / ".translate_cache.json")
    return _translator
