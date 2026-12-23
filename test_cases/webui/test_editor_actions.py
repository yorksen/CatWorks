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
"""md 编辑面板操作按钮测试（取消 / 工具条保存 / 撤销清脏）。

覆盖 specs/done/可视化编辑模式特性说明.md 的 §1.5 与 §3.8：
- 顶部「取消」按钮位于「完成」之后、「预览」之前（主面板与编辑面板各一个）；
- 未改动直接退出；已改动弹确认框，确认后丢弃内容并清除文档/会话星号；
- 工具条头部（撤销之前）提供「保存」按钮与分隔符，保存后仍留在编辑态；
- 撤销/重做回到编辑前内容时立即清除未保存星号。
"""

import re

from sources.core.paths import STATIC_DIR


def _html() -> str:
    return (STATIC_DIR / "index.html").read_text(encoding="utf-8")


def _js() -> str:
    return (STATIC_DIR / "doc-editor.js").read_text(encoding="utf-8")


def _js_func(name: str) -> str:
    """截取 doc-editor.js 中某同步/异步函数的函数体（到首个缩进为 0 的右花括号）。"""
    src = _js()
    m = re.search(r"(?:async )?function " + re.escape(name) + r"\([^)]*\) \{.*?\n\}", src, re.S)
    assert m, f"doc-editor.js 中未找到函数 {name}"
    return m.group(0)


def test_cancel_button_between_done_and_preview():
    """取消按钮位于完成（编辑）之后、预览之前，两个面板均具备。"""
    html = _html()
    for edit_id, cancel_id, preview_id in (
        ("btnDocEdit", "btnDocCancel", "btnDocPreview"),
        ("btnEditorEdit", "btnEditorCancel", "btnEditorPreview"),
    ):
        i, j, k = html.index(edit_id), html.index(cancel_id), html.index(preview_id)
        assert i < j < k, f"{cancel_id} 未位于 {edit_id} 与 {preview_id} 之间"


def test_cancel_flow_confirms_only_when_content_changed():
    """取消：与磁盘基线一致直接退出；有改动先 appConfirm 确认。"""
    body = _js_func("_cancelDocEdit")
    assert "cur !== _docEdit.baseMd" in body
    assert "appConfirm(" in body
    assert "if (!go) return" in body
    assert "_discardEditorDirty(sid, relPath)" in body
    assert "_exitDocEditing(_docEdit.baseMd)" in body


def test_discard_clears_local_and_backend_dirty():
    """放弃编辑：清除本地镜像（联动会话星号）并通知后端丢弃未保存内容。"""
    body = _js_func("_discardEditorDirty")
    assert "clearDirty(sid, relPath)" in body
    assert "/api/editor/discard" in body


def test_txt_uses_simplified_editor_and_downloads_as_file():
    """资产 .txt 使用简化编辑工具条，并在下载菜单中按原文件处理。"""
    js = _js()
    assert "\\.(json|lrc|txt)" in js
    assert "\\.(md|json|lrc|txt)$" in js
    assert "编辑纯文本" in js
    sidebar = (STATIC_DIR / "assets-sidebar.js").read_text(encoding="utf-8")
    assert "\\.(json|lrc|txt)$" in sidebar
    attach = (STATIC_DIR / "app-attach.js").read_text(encoding="utf-8")
    assert "sessionExtDownloadUrl" in attach and "download=1" in attach
    assert "下载文件" in js and "opts.downloadUrl" in js


def test_toolbar_save_button_precedes_undo_with_separator():
    """工具条头部先「保存」再分隔符，之后才是撤销/重做。"""
    src = _js()
    m = re.search(r"const _MD_TOOLBAR_HTML =\s*(.*?);\n\n", src, re.S)
    assert m, "未找到工具条 HTML 定义"
    block = m.group(1)
    assert block.index("_mdTbBtn('save'") < block.index("_mdTbBtn('undo'")
    save_at = block.index("_mdTbBtn('save'")
    undo_at = block.index("_mdTbBtn('undo'")
    assert "_mdTbSep()" in block[save_at:undo_at]


def test_toolbar_save_commits_without_exiting_edit():
    """工具条保存提交编辑框内容，但不调用 _exitDocEditing（保持编辑态）。"""
    body = _js_func("_saveDocEditFromToolbar")
    assert "_commitDocEdit()" in body
    assert "_exitDocEditing" not in body


def test_save_commit_clears_dirty_and_updates_baseline():
    """提交成功后同步磁盘基线并清除未保存标记（文档/会话星号还原）。"""
    body = _js_func("_commitDocEdit")
    assert "/api/editor/save" in body
    assert "_docEdit.baseMd = text" in body
    assert "clearDirty(sid, relPath)" in body


def test_undo_and_redo_resync_dirty_state():
    """撤销/重做后立即同步未保存状态：回到基线即清星号。"""
    assert "_syncEditorDirtyNow()" in _js_func("_docUndo")
    assert "_syncEditorDirtyNow()" in _js_func("_docRedo")
    body = _js_func("_syncEditorDirtyNow")
    assert "ta.value !== _docEdit.baseMd" in body
    assert "reportDirty(" in body
    assert "_discardEditorDirty(" in body


def test_after_manual_edit_resyncs_dirty_state():
    """工具条/快捷键/Tab 等程序化改动（统一经 _afterManualEdit 收尾）后立即同步未保存状态。

    程序化赋值不触发 textarea 的 input 事件，若不在此上报，轮询的「LLM 存档后同步基线」
    分支会把未上报的用户改动误判为已落盘内容并吸收为新基线（改动后无红星、保存按钮
    不使能，撤销反而出现红星）。须先同步脏状态再刷新按钮，保证保存按钮当下使能。
    """
    body = _js_func("_afterManualEdit")
    assert body.index("_syncEditorDirtyNow()") < body.index("_updateHistButtons()")
    # 所有程序化改动路径都必须汇经 _afterManualEdit（包裹/行编辑/块插入/Tab 缩进）
    for func in ("_mdWrapSelection", "_mdEditSelectedLines", "_mdInsertBlock", "_docEditorKeydown"):
        assert "_afterManualEdit(ta)" in _js_func(func), f"{func} 未经 _afterManualEdit 收尾"


def test_llm_pending_memory_edit_is_undoable():
    """LLM 对编辑态内存内容的修改前内容入撤销栈，工具条撤销按钮不再置灰。"""
    body = _js_func("applyEditorPoll")
    # 应用 LLM 写入前把当前编辑框内容压入撤销栈
    assert "_histPush(ta.value)" in body
    # 不得再清空历史（清空会导致撤销/重做按钮一直置灰）
    assert "_docHist.undo.length = 0" not in body
    assert "_docHist.redo.length = 0" not in body


def test_toolbar_save_disabled_when_not_dirty():
    """工具条「保存」按钮随脏状态联动：未改动/已保存时置灰。"""
    body = _js_func("_isDocEditDirty")
    assert "ta.value !== _docEdit.baseMd" in body
    assert "dirtyPathsOfSession(" in body
    hist = _js_func("_updateHistButtons")
    assert "data-cmd=\"save\"" in hist
    assert "s.disabled = !_isDocEditDirty()" in hist


def test_save_button_state_refreshes_after_commit_and_undo():
    """提交存档、撤销/重做清脏后都刷新保存按钮状态。"""
    assert "_updateHistButtons()" in _js_func("_commitDocEdit")
    # 撤销/重做须先同步脏状态再刷新按钮，否则保存按钮状态滞后一帧
    for func in ("_docUndo", "_docRedo"):
        body = _js_func(func)
        assert body.index("_syncEditorDirtyNow()") < body.index("_updateHistButtons()")


def test_save_shortcut_cmd_or_ctrl_s():
    """编辑框内 ⌘S（macOS）/ Ctrl+S（Windows/Linux）触发工具条保存，并阻止浏览器默认另存网页。"""
    body = _js_func("_docEditorKeydown")
    assert "k === 's'" in body
    assert "e.preventDefault()" in body
    assert "_mdApplyCmd('save')" in body
    # 保存快捷键须排除 Shift/Alt 组合，避免与 Alt+Cmd+S（行分隔符）冲突
    assert "!e.shiftKey && !e.altKey" in body


def test_save_shortcut_skips_when_not_dirty():
    """不脏时快捷键与置灰按钮行为一致：不发起存档。"""
    assert "_isDocEditDirty()" in _js_func("_saveDocEditFromToolbar")


def test_preview_shortcut_cmd_or_ctrl_p():
    """⌘P（macOS）/ Ctrl+P（Windows·Linux）切换编辑态源码与预览，且阻止浏览器打印。"""
    body = _js_func("_docPreviewKeydown")
    assert "k !== 'p'" in body
    assert "e.preventDefault()" in body
    assert "_toggleDocPreview(ctx)" in body
    # 事件挂在外层文档容器：预览态编辑框 display:none 丢失焦点后仍可切回源码
    assert "view.addEventListener('keydown'" in _js()
    preview = _js_func("_setDocPreview")
    assert "pv.tabIndex = -1" in preview
    assert "pv.focus(" in preview
    # 按钮提示同步展示快捷键
    html = _html()
    assert html.count("预览 Markdown 渲染效果 (⌘P / Ctrl+P)") == 2


def test_llm_file_ops_refresh_dirty_stars_without_open_panel():
    """LLM 通过工具存档后，即使没有打开面板（无轮询）也要刷新文档树/会话列表星号。"""
    src = (STATIC_DIR / "app-core.js").read_text(encoding="utf-8")
    m = re.search(r"async function refreshEditorDirty\([^)]*\) \{.*?\n\}", src, re.S)
    assert m, "app-core.js 中未找到函数 refreshEditorDirty"
    body = m.group(0)
    assert "_applyDirtyPoll(p, sid)" in body
    assert "_scheduleDirtyRender()" in body   # 签名未变时也强制重绘
    # 轮询与主动刷新共用同一套未保存集合同步逻辑
    m2 = re.search(r"async function _editorPollOnce\([^)]*\) \{.*?\n\}", src, re.S)
    assert m2 and "_applyDirtyPoll(p, sid)" in m2.group(0)
    m3 = re.search(r"if \(ev\.file_ops && rec\.sid === currentSessionId\) \{.*?\n          \}", src, re.S)
    assert m3, "done 事件缺少 file_ops 分支"
    assert "refreshEditorDirty(rec.sid)" in m3.group(0)


def test_edit_history_preserved_only_for_same_doc_on_migration():
    """模式切换重建编辑框时保留同一文档的撤销历史；换文件/内容已变则清空。"""
    body = _js_func("_enterDocEdit")
    assert "function _enterDocEdit(preserveHist)" in body
    assert "_docHist.key === histKey" in body
    assert "_docHist.lastVal === _docEdit.rawMd" in body
    assert "if (!keepHist)" in body
    # 历史栈记录所属文档键，供迁移时判定
    assert "const histKey = _docEdit.sid + '::' + _docEdit.relPath;" in body


def test_open_asset_doc_view_forwards_preserve_hist():
    """打开文件时把 preserveHist 传给 _enterDocEdit（仅迁移路径为真）。"""
    body = _js_func("openAssetDocView")
    assert "_enterDocEdit(opts.preserveHist)" in body


def test_mode_switch_migration_preserves_edit_history():
    """普通模式 ⇄ 协作模式的面板迁移都声明保留撤销历史。"""
    src = (STATIC_DIR / "app-core.js").read_text(encoding="utf-8")
    for func in ("enterVisualMode", "exitVisualMode"):
        m = re.search(r"function " + func + r"\(\) \{.*?\n\}", src, re.S)
        assert m, f"app-core.js 中未找到函数 {func}"
        assert "preserveHist: true" in m.group(0)


def test_enter_visual_mode_shows_hint_toast():
    """进入交互编辑模式时 toast 提示，退出不提示。"""
    src = (STATIC_DIR / "app-core.js").read_text(encoding="utf-8")
    m = re.search(r"function enterVisualMode\(\) \{.*?\n\}", src, re.S)
    assert m, "app-core.js 中未找到函数 enterVisualMode"
    body = m.group(0)
    assert "showToast(" in body
    assert "showToast('已进入交互编辑模式')" in body
    assert "待保存内容" not in body

    m_exit = re.search(r"function exitVisualMode\(\) \{.*?\n\}", src, re.S)
    assert m_exit, "app-core.js 中未找到函数 exitVisualMode"
    assert "showToast(" not in m_exit.group(0)


def test_json_asset_has_edit_entry_but_no_markdown_only_requirement():
    """资产 .md/.json/.lrc/.txt 共用打开与编辑入口，编辑按钮标题准确。"""
    body = _js_func("openAssetDocView")
    assert r"/\.(md|json|lrc|txt)$/i.test(relPath)" in body
    assert "'编辑 JSON 源码'" in body
    assert "'编辑 LRC 源码'" in body
    assert "编辑纯文本" in body
    assert "_docEdit = { ctx, sid, relPath" in body


def test_json_toolbar_contains_only_save_undo_and_redo():
    """非 Markdown（JSON/LRC）简化工具条只含保存、撤销、重做，不含格式化或插图按钮。"""
    m = re.search(r"const _PLAIN_TOOLBAR_HTML =\s*(.*?);\n\n", _js(), re.S)
    assert m, "未找到 JSON/LRC 简化工具条"
    block = m.group(1)
    commands = re.findall(r"_mdTb(?:Btn|Letter|Text)\('([^']+)'", block)
    assert commands == ["save", "undo", "redo"]
    assert block.count("_mdTbSep()") == 1


def test_json_editing_uses_shared_panels_and_hides_preview():
    """普通主面板与交互编辑面板共用进入逻辑；JSON 不显示也不响应预览。"""
    body = _js_func("_enterDocEdit")
    assert "(isMd ? _MD_TOOLBAR_HTML : _PLAIN_TOOLBAR_HTML)" in body
    assert "previewBtn.style.display = isMd ? 'inline-flex' : 'none'" in body
    # DOC_VIEWS 的 main/editor 两个上下文共用 _enterDocEdit，而非另建一套 JSON 编辑器。
    assert "const ctx = _docEdit.ctx" in body
    assert "_dvEl(ctx, 'content')" in body
    for func in ("_toggleDocPreview", "_docPreviewKeydown"):
        assert "!_isMarkdownDoc(_docEdit)" in _js_func(func)


def test_json_editing_disables_markdown_shortcuts_and_image_insertion():
    """JSON 保留保存/撤销/重做，但不执行 Markdown 格式化或图片引用插入。"""
    keydown = _js_func("_docEditorKeydown")
    assert "if (_isMarkdownDoc(_docEdit))" in keydown
    for cmd in ("save", "undo", "redo"):
        assert cmd in _js()
    assert "!_isMarkdownDoc(_docEdit)" in _js_func("_canInsertInto")
    highlight = _js_func("_syncDocEditorHl")
    assert "_highlightPlainSource(ta.value)" in highlight
