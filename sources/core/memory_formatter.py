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
"""记忆编辑保存时的一次性格式整理，失败始终回退用户原文。"""

from __future__ import annotations

import logging

from sources.core import app_core, prompts

logger = logging.getLogger(__name__)

FORMAT_TIMEOUT = 60


def format_memory(text: str, scope: str = "session") -> tuple[str, bool]:
    original = str(text or "")
    try:
        formatted = app_core.call_llm(
            [
                {"role": "system", "content": prompts.MEMORY_FORMAT_SYSTEM},
                {"role": "user", "content": prompts.memory_format_user_prompt(original, scope)},
            ],
            attempts=1,
            timeout=FORMAT_TIMEOUT,
        )
        if isinstance(formatted, str) and formatted.strip():
            return formatted.strip(), True
    except Exception:
        logger.exception("记忆格式整理失败，改为保存用户原文：scope=%s", scope)
    return original, False
