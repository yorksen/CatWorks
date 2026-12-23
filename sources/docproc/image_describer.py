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
"""image_describer.py — 图片多模态识别服务

职责单一：调用视觉模型（DashScope 云端或本地 OpenAI 兼容接口）描述图片 /
识别框图生成 Mermaid 源码，结果按 md5 缓存避免重复调用。
由 word_to_md 的文档转换链路消费（md_parser 亦通过单例工厂取用）。
"""

import base64
import hashlib
import json
import threading
import time
from pathlib import Path

import dashscope
from dashscope import MultiModalConversation

from sources.core import app_core
from sources.core import prompts

IMAGE_MODEL = "qwen3-vl-plus"


def call_with_retry(func, retries=3, base_delay=5):
    """LLM 调用重试封装：网络超时/异常时指数退避重试。"""
    last_err = None
    for attempt in range(retries):
        try:
            return func()
        except Exception as e:
            last_err = e
            if attempt < retries - 1:
                delay = base_delay * (2 ** attempt)
                print(f"  [重试] 调用失败（{type(e).__name__}），{delay}s 后重试 "
                      f"({attempt + 1}/{retries - 1})")
                time.sleep(delay)
    raise last_err


class ImageDescriber:
    """调用多模态模型描述图片，按 md5 缓存避免重复调用。

    多线程共享单例：缓存字典与缓存文件的"读-改-写"用锁保护；
    LLM 调用在锁外执行（耗时操作不阻塞其他线程），写入前二次检查。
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

    def describe(self, image_path, blob, prompt=None):
        """识别图片，返回文字描述或 Mermaid 源码块（结构图）。

        模型与提供方由设置页"视觉模型"配置决定（每次调用实时读取，
        修改配置后无需重启即生效）：
          - DashScope 云端：dashscope 原生 MultiModalConversation 协议；
          - 本地部署：OpenAI 兼容 vision 接口（image_url + base64 dataURL）。
        按 md5 缓存避免重复调用；失败返回带星号的说明文字，不写缓存。
        """
        key = hashlib.md5(blob).hexdigest()
        with self._lock:
            if key in self.cache:
                print(f"  [图片缓存命中] {image_path.name}")
                return self.cache[key]
        prompt = prompt or prompts.IMAGE_PROMPT
        vc = app_core.get_vision_config()
        model = vc.get("model") or IMAGE_MODEL
        print(f"  [调用 {model}（{vc['provider']}）] {image_path.name}")
        if vc["provider"] == "local":
            ok, text = self._call_local_vision(vc, image_path, blob, prompt)
        else:
            ok, text = self._call_dashscope_vision(vc, image_path, blob, prompt)
        if not ok:
            return text  # 失败说明（带星号），不写缓存
        desc = text
        with self._lock:
            if key in self.cache:  # 其他线程可能已写入同一图片
                return self.cache[key]
            self.cache[key] = desc
            self._flush()
        return desc

    @staticmethod
    def _call_dashscope_vision(vc, image_path, blob, prompt):
        """DashScope 云端视觉模型：返回 (是否成功, 文本)。

        图片以 base64 data URL 内联上传：云端服务无法读取本地 file:// 路径，
        直接传本地 URI 会报 "The file ... is not exists"。
        """
        if not (vc.get("api_key") or dashscope.api_key):
            return False, "*（未设置 DASHSCOPE_API_KEY，无法生成图片描述）*"
        dashscope.api_key = vc["api_key"] or dashscope.api_key
        mime = ImageDescriber._MIME_TYPES.get(
            Path(image_path).suffix.lower(), "image/png")
        data_url = f"data:{mime};base64,{base64.b64encode(blob).decode('ascii')}"

        def _call():
            return MultiModalConversation.call(
                model=vc["model"],
                messages=[{
                    "role": "user",
                    "content": [
                        {"image": data_url},
                        {"text": prompt},
                    ],
                }],
            )

        try:
            resp = call_with_retry(_call)
        except Exception as e:
            return False, f"*（图片描述生成失败：{type(e).__name__}: {e}）*"
        if resp.status_code != 200:
            return False, f"*（图片描述生成失败：{resp.code} {resp.message}）*"
        return True, resp.output.choices[0].message.content[0]["text"].strip()

    # 本地视觉接口支持的图片 MIME 类型
    _MIME_TYPES = {
        ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
        ".gif": "image/gif", ".bmp": "image/bmp", ".webp": "image/webp",
        ".tif": "image/tiff", ".tiff": "image/tiff",
    }

    @classmethod
    def _call_local_vision(cls, vc, image_path, blob, prompt):
        """本地部署 OpenAI 兼容 vision 接口（base64 dataURL）。

        返回 (是否成功, 文本)。
        """
        if not vc.get("base_url"):
            return False, "*（未设置本地视觉模型接口地址，无法生成图片描述）*"
        mime = cls._MIME_TYPES.get(Path(image_path).suffix.lower(), "image/png")
        data_url = (
            f"data:{mime};base64,"
            f"{base64.b64encode(blob).decode('ascii')}"
        )
        messages = [{
            "role": "user",
            "content": [
                {"type": "image_url", "image_url": {"url": data_url}},
                {"type": "text", "text": prompt},
            ],
        }]

        def _call():
            from openai import OpenAI
            from sources.core import app_config as _ac

            client = OpenAI(base_url=vc["base_url"], api_key=vc["api_key"],
                            timeout=180)
            return client.chat.completions.create(
                model=vc["model"], messages=messages, max_tokens=2048,
                temperature=float(_ac.get("vision_temperature") or 0.2),
            )

        try:
            resp = call_with_retry(_call)
        except Exception as e:
            return False, f"*（图片描述生成失败：{type(e).__name__}: {e}）*"
        content = resp.choices[0].message.content
        return True, (content or "").strip()

    def _flush(self):
        """调用方须已持锁。"""
        self.cache_path.write_text(
            json.dumps(self.cache, ensure_ascii=False, indent=2), encoding="utf-8"
        )


# 图片描述器进程内单例（缓存文件全局共享，必须共用同一实例）
_image_describer = None
_singleton_lock = threading.Lock()


def get_image_describer():
    from sources.core.paths import BASE

    global _image_describer
    if _image_describer is None:
        with _singleton_lock:
            if _image_describer is None:
                _image_describer = ImageDescriber(
                    BASE / "Workspace" / "Wiki" / "source" / ".image_desc_cache.json"
                )
    return _image_describer
