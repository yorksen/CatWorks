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
"""历史对话压缩：前端入口与样式检查（源码断言，不跑浏览器）。

覆盖 specs/doing/历史对话自动压缩.md 第 7、11 节：
- 移除前端 40 条历史硬截断，history 携带 mid 供后端校验摘要；
- 压缩事件（start/done/failed）渲染为气泡内灰色小字，同一 cid 原地更新；
- 压缩期间等待队列的「强行插入」按钮变为圆圈等待态并禁用，Enter 入队给出提示；
- 设置页新增「历史对话压缩最长等待时间」下拉（5~30 分钟，默认 5）。
"""

from sources.core.paths import BASE


def _read(name: str) -> str:
    return (BASE / "static" / name).read_text(encoding="utf-8")


def test_history_no_longer_truncated_at_40():
    js = _read("app-core.js")
    assert "length > 40" not in js
    assert "chatHistory.splice(0" not in js
    assert "rec.hist.splice(0" not in js


def test_history_payload_carries_mid():
    js = _read("app-core.js")
    assert "mid: h.mid" in js


def test_compaction_events_rendered_as_gray_line():
    js = _read("app-core.js")
    for token in ("history_compaction_start", "history_compaction_done",
                  "history_compaction_failed", "applyCompactionEvent",
                  "msg-compaction", "COMPACTION_UI_GRACE", "rec.compacting",
                  "_compactionSpinner", "compaction-spinner"):
        assert token in js
    # 同一 cid 原地更新，不重复插行
    assert "dataset.cid" in js


def test_queue_disables_insert_while_compacting():
    js = _read("msg-queue.js")
    assert "rec.compacting" in js
    assert "mq-wait" in js
    assert "正在压缩历史对话，消息已加入等待发送队列" in js

    css = _read("app.css")
    for token in (".msg-compaction", ".msg-compaction .compaction-spinner",
                  ".mq-act.mq-wait", "mq-spin"):
        assert token in css


def test_settings_has_compaction_timeout_dropdown():
    html = _read("index.html")
    assert 'id="cfgCompactionTimeout"' in html
    # 已并入「最大对话轮数」卡片，不再有独立标题卡片；下拉位于最大对话轮数之后
    assert "历史对话压缩最长等待时间" not in html
    assert "<h2>最大对话轮数</h2>" in html
    assert "压缩最长等待时间" in html
    assert html.index("cfgMaxTurns") < html.index("cfgCompactionTimeout")
    js = _read("settings.js")
    for token in ("cfgCompactionTimeout", "agent_compaction_timeout_min",
                  "COMPACTION_TIMEOUT_CHOICES", "fmtMinuteChoice"):
        assert token in js
