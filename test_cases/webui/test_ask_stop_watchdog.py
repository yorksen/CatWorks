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
