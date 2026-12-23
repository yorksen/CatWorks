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
"""md 编辑态插入图片（工具条选择 / 外部拖拽 / 资产树拖拽）静态用例。

覆盖 specs/done/资产Markdown编辑插入图片.md 中可在源码层验证的验收条目：
- AC-1 工具条末尾「行分隔符 → 分隔符 → 添加图片」按钮与图标；
- AC-2 隐藏图片选择器属性、重复选择前清空 value；
- AC-3 / AC-29 images/ 目录确保与复用、根目录 md 上传到资产根 images/；
- AC-4 / AC-31 逐张插入、每张各占一步撤销（外层不重复压栈/收尾）；
- AC-5 插入前收拢选区，不删除选中文本；
- AC-7 上传名安全化（空格/圆括号等替换为 -，空主名用「图片」）；
- AC-8 预去重使用 -2 等后缀，忽略大小写；
- AC-9 / AC-10 外部拖拽判定、高亮与仅处理图片；
- AC-11 资产树拖拽不上传、不复制；
- AC-12 §5.3 相对路径算法；
- AC-14 既有资产名不安全时跳过并提示；
- AC-15 / AC-16 仅编辑态且非预览态响应；
- AC-18 / AC-19 异步完成后校验文档上下文；
- AC-20 单次 50 张上限；
- AC-21 在途动作保护；
- AC-27 无会话时不进入上传流程。
"""

import re

from sources.core.paths import STATIC_DIR


def _read(name):
    return (STATIC_DIR / name).read_text(encoding="utf-8")


def _js():
    return _read("doc-editor.js")


def _sidebar():
    return _read("assets-sidebar.js")


def _func(src, name):
    """截取某同步/异步函数的函数体（到首个缩进为 0 的右花括号）。"""
    m = re.search(r"(?:async )?function " + re.escape(name) + r"\([^)]*\) \{.*?\n\}", src, re.S)
    assert m, f"未找到函数 {name}"
    return m.group(0)


# ---- AC-1 工具条末尾按钮

def test_image_icon_is_frame_mountain_sun():
    """新增图标与现有 _MD_SVG 风格一致：相框 + 山 + 太阳。"""
    m = re.search(r"image: _mdSvg\('([^']*)'\)", _js())
    assert m, "_MD_SVG 缺少 image 图标"
    icon = m.group(1)
    assert "<rect" in icon      # 相框
    assert "<circle" in icon    # 太阳
    assert "<path" in icon      # 山


def test_toolbar_image_button_at_very_end_after_separator():
    """「添加图片」是工具条最后一项，紧跟在「行分隔符」+ 分隔符之后。"""
    m = re.search(r"const _MD_TOOLBAR_HTML =\s*(.*?);\n\n", _js(), re.S)
    assert m, "未找到工具条 HTML 定义"
    block = m.group(1)
    assert "_mdTbBtn('image', '插入图片（上传到资产并插入引用）', _MD_SVG.image)" in block
    hr_at = block.index("_mdTbBtn('hr'")
    image_at = block.index("_mdTbBtn('image'")
    assert "_mdTbSep()" in block[hr_at:image_at]
    after = block[image_at:].split("_MD_SVG.image", 1)[1]
    assert "_mdTbBtn(" not in after
    assert "_mdTbLetter(" not in after
    assert "_mdTbText(" not in after


def test_image_cmd_dispatch_to_picker():
    body = _func(_js(), "_mdApplyCmd")
    assert "cmd === 'image'" in body
    assert "_pickImagesToInsert()" in body


# ---- AC-2 隐藏图片选择器

def test_hidden_multi_image_input():
    m = re.search(r'<input[^>]*id="docImageInput"[^>]*>', _read("index.html"))
    assert m, "index.html 缺少 #docImageInput"
    tag = m.group(0)
    assert 'type="file"' in tag
    assert "multiple" in tag
    assert "hidden" in tag
    assert 'accept=".png,.jpg,.jpeg,.webp,.gif,.bmp"' in tag


def test_pick_resets_value_and_requires_editing():
    body = _func(_js(), "_pickImagesToInsert")
    assert "_docEdit.editing" in body
    assert "input.value = ''" in body
    assert "input.click()" in body


def test_change_binding_inserts_into_current_ctx():
    src = _js()
    assert "getElementById('docImageInput')" in src
    assert "e.target.value = ''" in src
    assert "_insertImagesFromFiles(_docEdit.ctx, files)" in src


# ---- AC-3 / AC-29 / AC-30 images/ 目录确保

def test_images_dir_is_md_dir_images_with_root_fallback():
    body = _func(_js(), "_ensureDocImagesDir")
    assert "_docBaseDir(ctx)" in body
    assert "mdDir ? mdDir + '/images' : 'images'" in body
    # 已存在（树中可见）直接复用，不重复创建
    assert "if (_treeNodesAt(imagesDir)) return imagesDir;" in body
    # 复用既有 create 接口，409 视为已存在
    assert "/create" in body
    assert "/api/assets/${encodeURIComponent(sid)}/create" in body
    assert "method: 'POST'" in body
    assert "is_dir: true" in body
    assert "r.status === 409" in body
    assert "loadAssetsTree()" in body
    # 创建失败（如同名文件占用）返回 null → 调用方放弃插入
    assert "return null" in body


def test_create_success_refreshes_assets_tree():
    body = _func(_js(), "_ensureDocImagesDir")
    assert "if (j.tree) { _assetsTree = j.tree; renderAssetsTree(); }" in body


# ---- AC-4 / AC-31 逐张插入与单条撤销粒度

def test_insert_refs_inserts_one_block_per_image():
    body = _func(_js(), "_insertImageRefs")
    assert "for (const ref of refs)" in body
    assert "_mdInsertBlock('![' + _mdImageAlt(ref.name) + '](' + ref.path + ')')" in body
    assert "_syncEditorDirtyNow()" in body
    # 外层不得重复压栈/收尾：_mdInsertBlock 内部已完成
    assert "_histManualSnapshot()" not in body
    assert "_afterManualEdit(" not in body


def test_insert_block_snapshots_whole_value_for_one_step_undo():
    """_mdInsertBlock 每调用一次压入完整 value 快照，故每张引用各占一步撤销。"""
    body = _func(_js(), "_mdInsertBlock")
    assert "_histManualSnapshot()" in body
    assert "_afterManualEdit(ta)" in body
    snap = _func(_js(), "_histManualSnapshot")
    assert "_histPush(ta.value)" in snap


# ---- AC-5 插入前收拢选区

def test_insert_collapses_selection_before_insert():
    body = _func(_js(), "_insertImageRefs")
    assert "ta.focus()" in body
    assert "ta.selectionEnd = ta.selectionStart" in body


def test_alt_strips_brackets_and_newlines():
    body = _func(_js(), "_mdImageAlt")
    assert r"[\[\]\r\n]" in body
    assert "'图片'" in body


# ---- AC-7 / AC-8 安全命名与预去重

def test_safe_name_keeps_letters_digits_and_dash_underscore_dot():
    body = _func(_js(), "_safeMdImageName")
    assert r"/[^\p{L}\p{N}._-]/gu" in body
    assert r".replace(/-+/g, '-')" in body
    assert r".replace(/^[-.]+|[-.]+$/g, '')" in body
    assert "stem || '图片'" in body


def test_reserve_names_uses_dash_suffix_and_ignores_case():
    body = _func(_js(), "_reserveAssetNames")
    assert ".toLowerCase()" in body
    assert "while (taken.has(candidate.toLowerCase()) && n < 999)" in body
    assert "candidate = stem + '-' + n + ext;" in body
    assert "if (taken.has(candidate.toLowerCase())) return null;" in body
    assert "taken.add(candidate.toLowerCase());" in body


def test_upload_names_pre_reserved_before_upload():
    body = _func(_js(), "_insertImagesFromFiles")
    assert "_reserveAssetNames(imagesDir, capped.map(f => f.name))" in body
    assert "_uploadAssetEntries(imagesDir, entries)" in body


# ---- AC-9 / AC-10 外部拖拽

def test_drag_binding_covers_both_contexts_once():
    body = _func(_js(), "_bindDocImageDragDrop")
    assert "Object.keys(DOC_VIEWS).forEach" in body
    assert "el.dataset.imgDropBound === '1'" in body
    for evt in ("dragover", "dragleave", "drop"):
        assert f"el.addEventListener('{evt}'" in body
    # 初始化时绑定一次（不随进入编辑态重建）
    assert "_bindDocImageDragDrop();" in _js()


def test_drop_distinguishes_external_and_asset_drag():
    body = _func(_js(), "_bindDocImageDragDrop")
    assert "_isExternalFileDrop(e)" in body
    assert "application/x-asset-file" in body
    assert "e.dataTransfer.dropEffect = 'copy'" in body
    assert "e.preventDefault()" in body
    assert "e.stopPropagation()" in body
    assert "'img-drop-over'" in body
    assert "JSON.parse(" in body


def test_external_files_only_images_and_max_cap():
    body = _func(_js(), "_insertImagesFromFiles")
    assert "_isMdImageFile" in body
    assert "未发现可插入的图片" in body
    assert "slice(0, _MD_IMG_INSERT_MAX)" in body
    assert "最多插入" in body
    # 目录创建失败（如同名文件占用）时放弃插入
    assert "无法创建图片目录" in body


def test_drop_over_style_is_dashed_highlight():
    css = _read("app.css")
    assert ".doc-editor-wrap.img-drop-over" in css
    assert "dashed" in css


def test_preview_drag_blocked_with_source_hint():
    src = _js()
    bind = _func(src, "_bindDocImageDragDrop")
    assert "_isPreviewingSameDoc(ctx)" in bind
    assert "请切换回源码编辑后再插入图片" in src
    body = _func(src, "_isPreviewingSameDoc")
    assert "_docEdit.editing" in body
    assert "previewing" in body


# ---- AC-11 / AC-12 / AC-14 资产树拖拽

def test_asset_drag_inserts_without_uploading():
    body = _func(_js(), "_insertAssetImages")
    assert "_MD_IMG_EXT_RE" in body
    assert "_isDirPath(p)" in body
    assert "_uploadAssetEntries" not in body
    assert "_uploadOneAsset" not in body
    assert "_assetPathRelFromDoc(p, docDir)" in body
    assert "仅支持插入图片文件" in body


def test_asset_drag_unsafe_name_skipped_with_hint():
    src = _js()
    assert "_isMarkdownSafeImageName(base)" in _func(src, "_insertAssetImages")
    assert "请先在资产面板重命名" in _func(src, "_insertAssetImages")
    safe = _func(src, "_isMarkdownSafeImageName")
    assert r"/[^\p{L}\p{N}._-]/u.test(n)" in safe
    assert "!/^[-.]+$/.test(stem)" in safe


def test_relative_path_common_prefix_then_parent_hops():
    body = _func(_js(), "_assetPathRelFromDoc")
    assert "while (common < docParts.length && common < targetParts.length - 1" in body
    assert "'../'.repeat(docParts.length - common) + targetParts.slice(common).join('/')" in body


# ---- AC-15 / AC-16 / AC-18 / AC-19 编辑态与异步上下文

def test_insert_only_in_editing_and_not_previewing():
    body = _func(_js(), "_canInsertInto")
    assert "_docEdit.editing" in body
    assert "_docEdit.ctx !== ctx" in body
    assert "previewing" in body


def test_run_insert_snapshots_context_and_verifies_after_upload():
    body = _func(_js(), "_runImageInsert")
    assert "{ctx: ctx, sid: _docEdit.sid, relPath: _docEdit.relPath, doc: _docEdit}" in body
    assert "if (!_isSameDocEditing(snap))" in body
    assert "当前编辑内容已切换" in body


def test_same_doc_check_covers_doc_ref_ctx_path_and_preview():
    body = _func(_js(), "_isSameDocEditing")
    assert "_docEdit !== snap.doc" in body
    assert "_docEdit.ctx !== snap.ctx" in body
    assert "_docEdit.relPath !== snap.relPath" in body
    assert "previewing" in body


# ---- AC-20 / AC-21 上限与并发保护

def test_cap_is_50_and_reported():
    assert "_MD_IMG_INSERT_MAX = 50" in _js()
    for name in ("_insertImagesFromFiles", "_insertAssetImages"):
        body = _func(_js(), name)
        assert "slice(0, _MD_IMG_INSERT_MAX)" in body
    assert "单次最多插入 ${_MD_IMG_INSERT_MAX} 张图片" in _js()


def test_pending_guard_blocks_concurrent_insert():
    body = _func(_js(), "_runImageInsert")
    assert "_imgInsertPending" in body
    assert "正在上传图片，请稍候" in body
    assert "finally" in body
    assert "_imgInsertPending = false" in body


# ---- AC-27 无会话 / 上传收集 paths

def test_upload_entries_requires_session():
    body = _func(_sidebar(), "_uploadAssetEntries")
    assert "请先选择会话" in body
    assert "paths: []" in body


def test_upload_entries_collects_file_result_paths():
    body = _func(_sidebar(), "_uploadAssetEntries")
    assert "ev.type === 'file_result'" in body
    assert "if (p.result.path) paths.push(p.result.path);" in body
    # 成功与失败出口都带回 paths（编辑插入据此决定插入项）
    assert "skipped: outSkipped.filter(" in body
    assert "paths," in body


def test_upload_batch_single_request_keeps_md_and_images_together():
    """同一批文件合并为一个请求：md 富解析才能匹配到同批上传的图片。"""
    body = _func(_sidebar(), "_uploadAssetEntries")
    assert "for (const p of plans) fd.append('files', p.file, p.rel);" in body
    assert "Promise.all" not in body
    assert "_uploadOneAsset" not in body
    # 逐文件 file_result 匹配与收尾
    assert "plans.find(x => x.rel === ev.name)" in body
    assert "_assetsUploads.delete(p.upKey);" in body


def test_assets_panel_upload_reuses_shared_helper():
    body = _func(_sidebar(), "_submitAssetsUpload")
    assert "_uploadAssetEntries(targetDir, files, dirs)" in body


def test_upload_placeholder_supports_select_and_cancel():
    """上传占位行可选中，右键/删除可取消该文件的上传与解析。"""
    sidebar = _sidebar()
    placeholder = _func(sidebar, "_appendUploadPlaceholders")
    # 占位行携带 taskId/rel，并支持点击选中与右键菜单
    assert "taskId}" in sidebar or "taskId" in sidebar
    assert "_assetsSelected.has(key)" in placeholder
    assert "_assetsCtxPath = key;" in placeholder
    # 取消请求按 task_id + 单个文件名提交，只跳过该文件
    assert "cancel_upload" in sidebar
    assert "task_id: up.taskId, files: [up.rel]" in sidebar
    # 上传中右键菜单只保留「取消上传」
    assert "child.id === 'ctxDelete'" in sidebar
    assert "'取消上传'" in sidebar
