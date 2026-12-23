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
"""parallel_utils.py — pipeline 各阶段共享的并行执行工具

pipeline 的耗时几乎都在 I/O（LLM / 嵌入 API 调用、文件读写），
ThreadPoolExecutor 即可获得并行收益（阻塞期间释放 GIL），且线程间共享
内存便于聚合。本模块提供统一的有界线程池执行器：

  - run_ordered(items, worker, ...)  并行执行，按输入顺序返回结果
  - log(msg)                        带锁打印，避免多线程输出交错

并发安全约定：
  - worker 必须是无共享可变状态的纯任务：只操作自己的入参与自己的输出文件；
  - 跨任务的聚合一律在并行结束后由主线程完成，或在 worker 中通过锁保护；
  - 线程池有界（默认 8，可用环境变量 PIPELINE_MAX_WORKERS 调整），
    作为对外部 API 的总节流闸门，避免并发失控触发限流。
"""

import os
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed

# 全 pipeline 默认最大并发数（有界线程池 = 对外 API 的节流边界）
DEFAULT_MAX_WORKERS = int(os.getenv("PIPELINE_MAX_WORKERS", "8"))

_print_lock = threading.Lock()


def log(msg: str):
    """线程安全的日志打印"""
    with _print_lock:
        print(msg, flush=True)


def run_ordered(items, worker, max_workers=None, label: str = ""):
    """用有界线程池并行执行 worker(item)，按 items 原顺序返回结果列表。

    worker 内部抛出的异常会被捕获、记录，对应位置返回 None（不中断其他任务）。
    返回与 items 等长的结果列表。
    """
    items = list(items)
    n = len(items)
    if n == 0:
        return []
    workers = max_workers or min(DEFAULT_MAX_WORKERS, n)
    if label:
        log(f"[{label}] 并行处理 {n} 个任务（{workers} 线程）")

    results = [None] * n
    with ThreadPoolExecutor(max_workers=workers) as pool:
        future_to_idx = {
            pool.submit(worker, item): idx for idx, item in enumerate(items)
        }
        for future in as_completed(future_to_idx):
            idx = future_to_idx[future]
            try:
                results[idx] = future.result()
            except Exception as e:
                log(f"  [任务失败] {items[idx]!r}: {type(e).__name__}: {e}")
                results[idx] = None
    return results
