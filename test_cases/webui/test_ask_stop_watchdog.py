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
"""停止看门狗测试（static/app-core.js）。

覆盖 specs/done/问答与流式输出.md 的验收标准：
后端在长时间阻塞调用期间可能无法及时补发 stopped；前端「停止」除等待事件外，
还需在超时后强制断流并复位按钮，避免永久停在「正在停止…」。
"""

from sources.core.paths import STATIC_DIR


def _js() -> str:
    return (STATIC_DIR / "app-core.js").read_text(encoding="utf-8")


def test_stop_schedules_watchdog():
    """stopAsk 设置看门狗定时器：超时后 abort 本轮流并复位。"""
    js = _js()
    assert "STOP_WATCHDOG_MS" in js
    assert "rec.stopWatchdog = setTimeout" in js
    assert "rec.abortCtrl.abort()" in js
    # 已经结束/已切换会话时看门狗不得误伤：先校验仍属于该会话且仍在停止中
    assert "inflight.get(rec.sid) !== rec" in js


def test_watchdog_cleared_on_turn_end():
    """轮次结束时清除看门狗，避免残留定时器影响下一轮。"""
    js = _js()
    assert "clearTimeout(rec.stopWatchdog)" in js


def test_delmsg_cancels_inflight_turn_before_removing():
    """删除当前进行中轮次的气泡时，先触发 stopAsk 取消后端任务，再删 DOM。"""
    js = _js()
    # 仅当删除的是当前 inflight 轮次（mid 匹配）才停止，删除历史气泡不取消
    assert "const rec = curInflight()" in js
    assert "String(rec.mid) === String(mid)" in js
    assert "!rec.stopping" in js
    assert "stopAsk()" in js
