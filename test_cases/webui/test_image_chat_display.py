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
"""聊天区图片自适应显示测试（specs/图像生成与编辑工具.md AC-37）。

图片（markdown 正文图片与生成结果卡片）必须随聊天栏宽度自适应缩小，
不得超出显示范围。静态断言 app.css 中的约束规则。
"""

from sources.core.paths import STATIC_DIR


def _css():
    return (STATIC_DIR / "app.css").read_text(encoding="utf-8")


def test_message_images_limited_to_chat_width():
    """正文图片与生成卡片均带宽度上限，随聊天栏宽度自适应。"""
    css = _css()
    assert ".msg-answer img, .msg-doc img { max-width: 100%; height: auto; }" in css
    assert "max-width: min(260px, 100%)" in css          # 缩略图：260px 上限且不超容器
    assert ".msg-image-card { position: relative" in css
    assert ".msg-images { display: flex" in css and "max-width: 100%; }" in css


def test_image_progress_uses_persisted_timestamp():
    """AC-39：计时基于事件里的开始时间戳，切走再切回会话后不归零重计。"""
    js = (STATIC_DIR / "app-core.js").read_text(encoding="utf-8")
    # 开始时间戳写入事件对象（随事件缓冲/持久化），进度计时从该时间戳起算
    assert "if (ev.imgStartAt == null) ev.imgStartAt = Date.now();" in js
    assert "_startImageProgress(rec, ev.tool, ev.imgStartAt);" in js
    assert "const t0 = startAt || Date.now();" in js


def test_image_elapsed_persisted_and_shown_after_done():
    """AC-40：生成/编辑完成后留下静态耗时行，耗时随事件持久化，切走再切回仍在。"""
    js = (STATIC_DIR / "app-core.js").read_text(encoding="utf-8")
    css = _css()
    # tool_result 结束进度圈并换成耗时行；耗时优先取服务端写入事件的 img_elapsed
    assert "if (isImageTool) _finishImageProgress(rec, ev);" in js
    assert "typeof ev.img_elapsed === 'number'" in js
    assert "ev.img_elapsed = elapsed;" in js   # 服务端未带时实时补算并写回事件
    # 重放（恢复会话/切回会话）只使用已持久化的耗时，不按当前时刻重算
    assert "!rec.replaying" in js
    assert ".msg-image-elapsed" in css


def test_session_switch_clears_stale_progress_timers():
    """AC-39：切回会话重建气泡前先清理旧进度圈计时器，避免泄漏与空转。"""
    js = (STATIC_DIR / "sessions.js").read_text(encoding="utf-8")
    assert "_stopImageProgress(rec);" in js
    assert "rec.replaying = true;" in js
