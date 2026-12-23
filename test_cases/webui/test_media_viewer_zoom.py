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
"""视频/音频播放遮罩画幅缩放测试。

覆盖 specs/done/视频生成.md §8.4：视频按真实分辨率显示画幅，并提供放大/缩小/还原。
"""

import re

from sources.core.paths import STATIC_DIR


def _html() -> str:
    return (STATIC_DIR / "index.html").read_text(encoding="utf-8")


def _css() -> str:
    return (STATIC_DIR / "app.css").read_text(encoding="utf-8")


def _js() -> str:
    return (STATIC_DIR / "imgviewer.js").read_text(encoding="utf-8")


def _media_block() -> str:
    html = _html()
    start = html.index('id="mediaViewer"')
    end = html.index('id="confirmModal"')
    return html[start:end]


def _css_rule(selector: str) -> str:
    css = _css()
    m = re.search(re.escape(selector) + r"\s*\{([^}]*)\}", css)
    assert m, f"{selector} 规则不存在"
    return m.group(1)


def test_media_toolbar_has_zoom_controls():
    """遮罩工具条新增放大/缩小/还原与百分比标签，下载与关闭顺序不变。"""
    block = _media_block()
    for bid in ("mvZoomOut", "mvZoomLabel", "mvZoomIn", "mvActual"):
        assert f'id="{bid}"' in block, f"媒体工具条缺少 {bid}"
    assert 'title="放大"' in block and 'title="缩小"' in block
    assert 'title="还原到初始画幅比例"' in block
    # 顺序：缩放组 → 下载 → 关闭（关闭仍固定最右）
    assert block.index('id="mvZoom"') < block.index('id="mvDownload"')
    assert block.index('id="mvDownload"') < block.index('id="mvClose"')
    # 按钮文字不可选中沿用 iv-btn/iv-toolbar 约定
    assert "-webkit-user-select: none" in _css_rule(".mv-toolbar")


def test_media_stage_and_zoom_layer_css():
    """舞台铺满遮罩承载平移，缩放层按固有像素显示，视频不再被固定宽度拉伸。"""
    stage = _css_rule(".mv-stage")
    assert "position: absolute" in stage and "inset: 0" in stage
    assert "overflow: hidden" in stage
    # 不再使用固定 960px 播放框
    assert "min(960px" not in stage

    canvas = _css_rule(".mv-canvas")
    assert "transform-origin: 50% 50%" in canvas

    # 装载进缩放层后由画幅尺寸决定大小（1:1 对应固有分辨率）
    in_canvas = _css_rule(".mv-canvas .mv-video")
    assert "width: 100%" in in_canvas and "height: 100%" in in_canvas
    assert "max-width: none" in in_canvas and "max-height: none" in in_canvas

    # 音频无画幅：缩放组整组隐藏
    assert "display: none" in _css_rule(".mv-zoom[hidden]")


def test_video_mounts_by_native_resolution():
    """视频拿到真实分辨率后按固有像素装入缩放层，适应窗口且不超过 1:1。"""
    js = _js()
    assert "function createZoomPane(" in js
    assert "node.videoWidth" in js and "node.videoHeight" in js
    assert "mvPane.mount(node, node.videoWidth, node.videoHeight)" in js
    # 适应窗口：contain 且不放大超过原始尺寸（真实画幅）
    assert "Math.min(sw / state.natW, sh / state.natH, 1)" in js
    # 图片与视频共用同一套缩放/平移逻辑
    assert "ivPane = createZoomPane(" in js and "mvPane = createZoomPane(" in js


def test_media_zoom_buttons_and_audio_hidden():
    """放大/缩小/还原按钮接到媒体画幅；音频打开时隐藏缩放组。"""
    js = _js()
    assert "getElementById('mvZoomIn').addEventListener" in js
    assert "getElementById('mvZoomOut').addEventListener" in js
    assert "getElementById('mvActual').addEventListener" in js
    assert "mvZoom.hidden = isAudio" in js


def test_video_drag_keeps_native_controls():
    """视频不抢原生控件：按下不立即抓取指针，底部控件区不触发平移，双击留给全屏。"""
    js = _js()
    assert "captureOnDown: false" in js
    assert "canStartDrag" in js
    assert "dblclickZoom: false" in js
