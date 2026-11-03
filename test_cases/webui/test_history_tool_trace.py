"""跨轮历史携带工具轨迹（specs/done/真实图片搜索与百科配图.md）。

前端历史上只保存 role/content，模型在下一轮无法确认上一轮是否调用过
search_images / generate_image，会把真实引用误判为编造并重复搜索。
这里校验工具轨迹摘要的生成与两处历史写入点。
"""

from sources.core.paths import STATIC_DIR


def _read(name: str) -> str:
    return (STATIC_DIR / name).read_text(encoding="utf-8")


def test_tool_trace_summary_built_from_events():
    js = _read("app-core.js")
    assert "function toolTraceSummary(events)" in js
    assert "[上轮工具调用记录" in js
    # 只保留可复用的图片引用/资产路径，避免历史膨胀
    assert "TRACE_MAX_CHARS" in js
    assert "includes('![')" in js


def test_completed_turn_history_appends_trace():
    js = _read("app-core.js")
    assert "content: rec.ansRaw.trim() + toolTraceSummary(rec.events)" in js


def test_restored_session_history_appends_trace():
    js = _read("sessions.js")
    assert "toolTraceSummary(m.events)" in js
