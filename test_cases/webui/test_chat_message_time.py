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
"""聊天消息时间分隔测试。

覆盖 specs/done/问答与流式输出.md 第 10 节与验收标准：
- 相邻消息间隔严格超过 5 分钟（或无上一条消息）时，在新消息上方显示时间；
- 时间文案：当天 HH:MM、1~6 天前 周X HH:MM、7 天及以上 YYYY年M月D日；
- 消息 ts 随 sessions.json 持久化，历史重放把 m.ts 传给 appendMsg / replayMsg；
- 时间分隔位于消息容器内部，删除消息时一并移除；
- 用户消息发送时把 msg_ts 回传后端，助手消息在 done 时刷新完成时刻。
"""

import json
import shutil
import subprocess

import pytest

from sources.core.paths import STATIC_DIR

NODE = shutil.which("node")


def _read(name: str) -> str:
    return (STATIC_DIR / name).read_text(encoding="utf-8")


# ---- 前端结构：时间戳入参、历史重放与样式

def test_append_msg_accepts_ts_and_renders_divider_inside_message():
    """appendMsg 接受 ts 并把时间分隔拼在消息内容之前（容器内部）。"""
    src = _read("app-core.js")
    assert ("function appendMsg(role, text, tools, msgId, attachments, extAttachments, "
            "reasoningContent, options, ts)") in src
    assert "wrap.dataset.ts = String(ts)" in src
    assert "msgTimeDivHtml(list.lastElementChild, Number(ts) || 0) + html" in src


def test_ai_bubble_accepts_ts():
    """appendAiBubble 接受 ts，新会话重放/实时回答都能显示助手消息时间。"""
    src = _read("app-core.js")
    assert "function appendAiBubble(msgId, ts)" in src
    assert "msgTimeDivHtml(list.lastElementChild, nts)" in src


def test_ask_sends_msg_ts_and_refreshes_ai_time():
    """用户消息生成 ts 并随请求回传；助手消息在 done 时刷新为完成时刻。"""
    src = _read("app-core.js")
    assert "const userTs = Date.now()" in src
    assert "msg_ts: userTs" in src
    assert "rec.aiTs = Date.now()" in src
    assert "refreshMsgTime(rec.bubble && rec.bubble.closest('.msg'), rec.aiTs)" in src


def test_history_replay_passes_persisted_ts():
    """历史重放把持久化的 m.ts 传给 appendMsg 与 replayMsg。"""
    src = _read("sessions.js")
    assert "function replayMsg(msgId, events, ts)" in src
    assert "appendAiBubble(msgId, ts)" in src
    assert "m.options, m.ts)" in src
    assert "replayMsg(m.mid, m.events, m.ts)" in src
    assert "m.reasoning_content, undefined, m.ts)" in src


def test_time_divider_style_centered_and_owned_by_message():
    """时间分隔居中灰色小字；.msg 允许换行，使时间独占一行不挤压气泡。"""
    css = _read("app.css")
    assert ".msg { display: flex; flex-wrap: wrap;" in css
    rule = css.split(".msg-time {", 1)[1].split("}", 1)[0]
    assert "width: 100%" in rule
    assert "text-align: center" in rule
    assert "color: #9aa1ad" in rule


# ---- 时间格式化与 5 分钟阈值：直接执行前端函数

def test_time_format_and_gap_rules_via_node():
    """用 Node 执行前端真实函数，验证文案规则与 5 分钟严格阈值。"""
    if not NODE:
        pytest.skip("未安装 Node.js，跳过前端时间函数行为测试")
    script = r"""
const fs = require('fs');
const src = fs.readFileSync(process.argv[1], 'utf8');
const startMarker = '// ===== 聊天消息时间分隔 =====';
const endMarker = '// 向聊天列表追加一条消息';
const start = src.indexOf(startMarker);
const end = src.indexOf(endMarker, start);
if (start < 0 || end < 0) throw new Error('未找到消息时间分隔代码块');
const api = eval(src.slice(start, end) + '\n;({formatMsgTime, shouldShowMsgTime, MSG_TIME_GAP_MS});');
function eq(got, want) {
  if (got !== want) throw new Error(JSON.stringify(got) + ' != ' + JSON.stringify(want));
}
const now = new Date(2026, 11, 11, 16, 30, 0).getTime();
// 当天、1~6 天前、7 天及以上
eq(api.formatMsgTime(new Date(2026, 11, 11, 14, 30).getTime(), now), '14:30');
eq(api.formatMsgTime(new Date(2026, 11, 9, 14, 30).getTime(), now), '周三 14:30');
eq(api.formatMsgTime(new Date(2026, 11, 5, 14, 30).getTime(), now), '周六 14:30');
eq(api.formatMsgTime(new Date(2026, 11, 4, 14, 30).getTime(), now), '2026年12月4日');
eq(api.formatMsgTime('bad', now), '');
// 5 分钟规则：无上一条显示；恰好 5 分钟不显示；超过 1ms 显示
eq(api.shouldShowMsgTime(0, now), true);
eq(api.shouldShowMsgTime(now - 5 * 60 * 1000, now), false);
eq(api.shouldShowMsgTime(now - 5 * 60 * 1000 - 1, now), true);
eq(api.shouldShowMsgTime(now - 60 * 1000, now), false);
eq(api.MSG_TIME_GAP_MS, 300000);
console.log('ok');
"""
    res = subprocess.run(
        [NODE, "-e", script, str(STATIC_DIR / "app-core.js")],
        capture_output=True, text=True, timeout=20,
    )
    assert res.returncode == 0, res.stderr
    assert res.stdout.strip() == "ok"


# ---- 后端契约：请求体 msg_ts 透传

def test_api_ask_passes_msg_ts_to_persistence():
    """请求体 msg_ts 作为 user_ts 传给 _persist_session_messages。"""
    src = (STATIC_DIR.parent / "sources" / "webui" / "api_ask.py").read_text(encoding="utf-8")
    assert 'int(data.get("msg_ts") or 0)' in src
    assert "user_ts=_user_ts" in src
    # 三处持久化（正常完成 / 手动停止 / 强行插入）都带上用户时间戳
    assert src.count("user_ts=_user_ts") == 3
