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
"""test_parallel_utils.py — pipeline 并行执行工具
（specs/知识库重建流水线.md 相关基础设施）

覆盖行为：
- run_ordered 并行执行且按输入顺序返回结果（与完成顺序无关）
- worker 异常被捕获、对应位置返回 None，不中断其他任务
- 空输入返回空列表
- log 线程安全打印（输出完整消息）
"""

import time

from sources.core import parallel_utils as pu


# ---- run_ordered ----

def test_run_ordered_preserves_input_order():
    """完成顺序被打乱时，结果仍按输入顺序返回。"""
    def worker(x):
        # 前面的任务睡眠更久，保证完成顺序与输入顺序相反
        time.sleep((5 - x) * 0.01)
        return x * 10

    assert pu.run_ordered([0, 1, 2, 3, 4], worker) == [0, 10, 20, 30, 40]


def test_run_ordered_exception_returns_none_per_item():
    """单个任务异常时对应位置返回 None，其余任务正常完成。"""
    def worker(x):
        if x == 2:
            raise ValueError("任务失败")
        return x * 10

    assert pu.run_ordered([0, 1, 2, 3], worker) == [0, 10, None, 30]


def test_run_ordered_all_exceptions_yield_all_none():
    """全部任务异常时返回全 None 列表，不抛异常。"""
    def worker(x):
        raise RuntimeError("全部失败")

    assert pu.run_ordered([1, 2], worker) == [None, None]


def test_run_ordered_empty_input():
    """空输入返回空列表。"""
    assert pu.run_ordered([], lambda x: x) == []


def test_run_ordered_accepts_iterables():
    """接受任意可迭代输入并转为列表处理。"""
    assert pu.run_ordered(range(3), lambda x: x + 1) == [1, 2, 3]


# ---- log ----

def test_log_prints_message(capsys):
    """log 输出完整消息。"""
    pu.log("[测试] 并行日志消息")
    out = capsys.readouterr().out
    assert "[测试] 并行日志消息" in out
