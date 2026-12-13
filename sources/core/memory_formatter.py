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
