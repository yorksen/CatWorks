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
"""删除审计日志 — 记录「因回收站不可用而直接删除」的操作，便于事后回溯。

桌面端删除资产时优先移入系统回收站；只有回收站机制不可用（平台不支持、
依赖缺失、卷类型不支持、系统级权限/不支持错误）才会降级为直接删除。降级直删
不会进入系统回收站、用户无法找回，因此必须留痕。

日志为 JSONL（每行一个 JSON 对象），默认写入 ``<BASE>/logs/deletions.log``：
- 源码运行：项目根目录 ``logs/deletions.log``；
- 打包运行：``~/MaoGongFang/logs/deletions.log``。

写日志失败只吞掉异常，绝不影响删除主流程。
"""

from __future__ import annotations

import json
import time
from pathlib import Path

from .paths import BASE

# 日志文件路径（独立成模块级变量，便于测试替换）
LOG_PATH = BASE / "logs" / "deletions.log"


def log_direct_delete(path, reason: str, *, tool: str = "",
                      session_id: str = "") -> None:
    """追加一条「降级直接删除」审计记录。

    path：被删除目标的绝对路径；reason：回收站不可用的原因（TrashUnavailable 文案）；
    tool：触发删除的工具名（如 delete_file）；session_id：所属会话。
    """
    entry = {
        "ts": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime()),
        "event": "asset_delete_direct",
        "tool": tool,
        "path": str(path),
        "session_id": session_id,
        "reason": str(reason),
    }
    try:
        LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except OSError:
        pass
