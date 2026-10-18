#!/usr/bin/env python
"""batch_translator.py — 文本批量翻译服务

职责单一：批量为文档中的非中文文本附中文翻译（DashScope 云端按候选模型
列表依次尝试，本地部署走 OpenAI 兼容路由），结果按 md5 缓存。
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

    def translate_all(self, texts):
        """texts: 需要去重前的原文列表，返回 {原文: 附翻译后的文本}。"""
        with self._lock:
            uniq = list(dict.fromkeys(t for t in texts if t and self.needs_translation(t)))
            if not uniq:
                return {}
            if not dashscope.api_key:
                print("  [警告] 未设置 DASHSCOPE_API_KEY，跳过文本翻译")
                return {}

            todo = [t for t in uniq if hashlib.md5(t.encode()).hexdigest() not in self.cache]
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
            return {t: self.cache[hashlib.md5(t.encode()).hexdigest()] for t in uniq}

    def _translate_batch(self, batch):
        prompt = prompts.TRANSLATE_PROMPT + json.dumps(batch, ensure_ascii=False)
        # 本地部署 LLM：走统一的 OpenAI 兼容路由，直接使用设置页配置的模型
        if app_core.get_llm_config()["provider"] == "local":
            content = app_core.call_llm([{"role": "user", "content": prompt}])
            arr = self._parse_json_array(content) if content else None
            if arr is not None and len(arr) == len(batch):
                for orig, anno in zip(batch, arr):
                    self.cache[hashlib.md5(orig.encode()).hexdigest()] = anno
                return
        else:
            self._translate_batch_dashscope(batch, prompt)
            return
        print(f"  [警告] 翻译失败，{len(batch)} 条文本保留原文")
        for orig in batch:
            self.cache[hashlib.md5(orig.encode()).hexdigest()] = orig

    def _translate_batch_dashscope(self, batch, prompt):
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
            content = resp.output.choices[0].message.content
            arr = self._parse_json_array(content)
            if arr is not None and len(arr) == len(batch):
                for orig, anno in zip(batch, arr):
                    self.cache[hashlib.md5(orig.encode()).hexdigest()] = anno
                return
        print(f"  [警告] 翻译失败，{len(batch)} 条文本保留原文")
        for orig in batch:
            self.cache[hashlib.md5(orig.encode()).hexdigest()] = orig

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
