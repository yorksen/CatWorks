"""会话切换渲染性能测试。

覆盖 specs/done/会话管理.md §1.10 与 AC：
- 历史消息批量离屏构建、一次性挂载，重放期间不读取滚动布局；
- 快速连续切换会话时过期渲染/请求被丢弃；
- 历史视频卡片懒加载、已缺失媒体只显示占位；
- 会话详情接口为不存在的媒体补充 missing 标记；
- 消息节点启用 content-visibility 渲染隔离，且不裁切操作栏与 tooltip；
- 切出/切回会话时还原聊天窗口的滚动位置；
- 媒体加载失败降级为一行提示，markdown 装饰延后与切换耗时埋点。
"""

import re

from sources.core.paths import PROJECT_ROOT, STATIC_DIR
from sources.webui import sessions as sessions_mod


def _static(name: str) -> str:
    return (STATIC_DIR / name).read_text(encoding="utf-8")


def _css_rule(css: str, selector: str) -> str:
    match = re.search(re.escape(selector) + r"\s*\{([^}]*)\}", css)
    assert match, f"未找到样式规则：{selector}"
    return match.group(1)


def test_open_session_builds_offscreen_then_mounts_once():
    """打开会话时先写入游离容器，最后一次性挂载，不再逐条触发布局。"""
    js = _static("sessions.js")
    assert "let _sessionRenderToken = 0;" in js
    assert "chatRenderHost = host;" in js
    assert "while (host.firstChild) list.appendChild(host.firstChild);" in js
    # 构建过程分片让出主线程，且每片前校验令牌，避免卡死与过期覆盖
    assert "await new Promise(resolve => setTimeout(resolve, 0))" in js
    assert js.count("renderToken !== _sessionRenderToken") >= 2


def test_session_switch_restores_previous_scroll_position():
    """切出会话记住窗口位置，切回时按「视口顶端消息 + 偏移」原位还原。"""
    js = _static("sessions.js")
    assert "const sessionScrollPos = new Map();" in js
    # 切出前记录当前会话位置：openSession 与 newSession 两条切换路径都要记
    assert js.count("_saveSessionScroll(currentSessionId);") >= 2
    # 切回时优先还原，首次打开（无记录）仍滚到底部
    assert "if (!_restoreSessionScroll(list, sid)) {" in js
    # 锚点用消息 mid + 卷起偏移，避免 content-visibility 预估高度导致错位
    assert "mid: anchor.dataset.msgId" in js
    # 锚点判定与偏移都用视口矩形：offsetTop 与 scrollTop 不在同一坐标系，
    # 混用会选错锚点并导致每次切回向下漂移
    assert "listTop - anchorTop" in js
    assert "list.scrollTop += (elRect.top - listRect.top) + (pos.delta || 0);" in js
    assert "requestAnimationFrame(apply)" in js
    # 非底部还原后不被该会话的流式回答拉回底部
    assert "userAtBottom = false;" in js
    # 切出时在底部则切回仍在最新消息
    assert "sessionScrollPos.set(sid, {atBottom: true, top})" in js
    # 删除会话清理其位置记录
    assert "sessionScrollPos.delete(sid)" in js


def test_media_cards_degrade_on_load_error():
    """媒体加载失败（图片/视频/音频）时整卡降级为一行提示，不留空白播放器。"""
    js = _static("app-core.js")
    # 1 处定义 + 图片/视频/音频 3 处调用
    assert js.count("_degradeMediaCard(") >= 4
    assert "（加载失败，文件可能已不存在）" in js
    # 音频与图片/视频一致：后端标记已缺失时直接占位，不发 404 请求
    audio = re.search(r"function renderAudioCards\([\s\S]*?\n\}", js)
    assert audio and "if (it.missing)" in audio.group(0)
    assert "msg-media-missing" in _static("app.css")


def test_markdown_decoration_deferred_during_replay():
    """历史重放期 markdown 装饰入队延后，挂载后用空闲帧分片执行。"""
    js = _static("app-core.js")
    assert "function _decorateMarkdownDeferred(" in js
    assert "if (rec.replaying) _decorateMarkdownDeferred(rec.curBlock);" in js
    assert "else _decorateMarkdown(rec.curBlock);" in js
    assert "requestIdleCallback" in js


def test_session_switch_perf_instrumentation():
    """切换耗时埋点：分段计时 + longtask 观察，结果写入 window.__sessionPerf。"""
    core = _static("app-core.js")
    assert "window.__sessionPerf" in core
    assert "entryTypes: ['longtask']" in core
    assert "function recordSessionSwitchPerf(" in core
    js = _static("sessions.js")
    assert "const perfStart = performance.now();" in js
    assert "recordSessionSwitchPerf(sid, {" in js
    assert "console.debug('[perf] 会话切换'" in core


def test_replay_skips_scroll_and_layout_reads():
    """重放/离屏构建阶段不滚动，滚动统一走 rAF 合并避免强制同步布局。"""
    js = _static("app-core.js")
    assert "let chatRenderHost = null;" in js
    assert "if (rec.replaying || chatRenderHost) return;" in js

    match = re.search(r"function scrollToBottom\(list, force\)\s*\{([\s\S]*?)\n\}", js)
    assert match, "未找到 scrollToBottom 实现"
    body = match.group(1)
    assert "requestAnimationFrame" in body
    assert "chatRenderHost" in body
    # 读取 scrollHeight 必须发生在 rAF 回调内，而不是调用栈内同步读取
    assert body.index("requestAnimationFrame") < body.index("scrollHeight")


def test_history_video_cards_lazy_then_load_in_viewport():
    """历史重放的视频卡片先懒加载，进入可视区域后自动加载并显示首帧。"""
    js = _static("app-core.js")
    assert "(lazy ? 'none' : 'metadata')" in js
    assert "renderVideoCards(ev.metadata, rec.sid, rec.replaying)" in js
    # 视口内的卡片提升为 metadata 并触发加载，避免一直显示黑框
    assert "data-lazy-video" in js
    assert "IntersectionObserver" in js
    assert "_lazyVideoObserver.observe(video)" in js
    assert "v.preload = 'metadata'" in js
    assert "v.load()" in js


def test_missing_media_renders_placeholder():
    """磁盘上已不存在的媒体只渲染占位行，不发起必然 404 的加载请求。"""
    js = _static("app-core.js")
    assert js.count("if (it.missing)") >= 2
    assert "msg-media-missing" in js
    assert "msg-media-missing" in _static("app.css")


def test_message_nodes_use_render_isolation():
    """消息节点启用 content-visibility，视口外消息跳过布局与绘制。"""
    body = _css_rule(_static("app.css"), ".msg")
    assert "content-visibility: auto" in body
    assert "contain-intrinsic-size" in body


def test_message_overlays_not_clipped_by_render_isolation():
    """渲染隔离的 paint containment 不得裁掉气泡下方操作栏与悬停 tooltip。"""
    css = _static("app.css")
    assert "content-visibility: visible" in _css_rule(css, ".msg:hover")
    user = _css_rule(css, ".msg-user")
    assert "padding-bottom: 32px" in user
    assert "margin-bottom: 0" in user


def test_session_detail_marks_missing_media_in_api():
    """会话详情接口在返回前标记缺失媒体。"""
    src = (PROJECT_ROOT / "sources" / "webui" / "api_sessions.py").read_text(encoding="utf-8")
    assert "mark_missing_session_media(sess)" in src


def test_mark_missing_session_media_flags_existing_and_missing(tmp_path, monkeypatch):
    """存在性标记：存在文件不标、缺失文件标 missing、越界路径不处理、temp 走会话目录。"""
    assets = tmp_path / "assets"
    asset_root = assets / "会话A"
    asset_root.mkdir(parents=True)
    (asset_root / "存在.png").write_bytes(b"x")
    ext_dir = tmp_path / "SessionFiles" / "sid-a"
    ext_dir.mkdir(parents=True)
    (ext_dir / "temp.mp4").write_bytes(b"x")

    monkeypatch.setattr(sessions_mod, "ASSETS_DIR", assets)
    monkeypatch.setattr(sessions_mod, "SESSION_FILES_DIR", tmp_path / "SessionFiles")

    sess = {
        "id": "sid-a",
        "assets_dir": "会话A",
        "messages": [{
            "mid": 1,
            "role": "assistant",
            "events": [{
                "type": "tool_result",
                "metadata": {
                    "images": [
                        {"path": "存在.png", "storage": "asset"},
                        {"path": "缺失.png", "storage": "asset"},
                        {"path": "../越界.png", "storage": "asset"},
                    ],
                    "videos": [
                        {"path": "temp.mp4", "storage": "temp"},
                        {"path": "gone.mp4", "storage": "temp"},
                    ],
                },
            }],
        }],
    }
    sessions_mod.mark_missing_session_media(sess)
    meta = sess["messages"][0]["events"][0]["metadata"]
    images = {it["path"]: it for it in meta["images"]}
    videos = {it["path"]: it for it in meta["videos"]}

    assert "missing" not in images["存在.png"]
    assert images["缺失.png"].get("missing") is True
    # 越界路径不参与判定，也不标 missing
    assert "missing" not in images["../越界.png"]
    assert "missing" not in videos["temp.mp4"]
    assert videos["gone.mp4"].get("missing") is True
