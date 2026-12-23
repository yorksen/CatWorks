/* 猫工坊（MaoGongFang）
 * Copyright (C) 2026 yorksen, yangsu, 不屑猫
 *
 * 本文件依据 GNU Affero 通用公共许可证第 3 版（AGPL-3.0）发布：
 * 可自由使用、修改与再分发，但衍生作品须同样以 AGPL-3.0 开放对应源码；
 * 若通过网络向用户提供服务，须向这些用户提供完整对应源码。
 * 商业闭源使用需另行取得商业许可，详见项目根目录 COMMERCIAL-LICENSE.md。
 *
 * 作者：yorksen, yangsu, 不屑猫
 * 日期：2026-12-23
 * SPDX-License-Identifier: AGPL-3.0-only
 */
// ===== 资产 .md / .json / .lrc / .txt 文件就地编辑 =====
// 面板上下文：main = 普通模式主面板（#docView）；editor = 可视化编辑模式的独立编辑面板（#editorPanel）。
// 同一时刻只有一个资产文件处于打开/编辑态，故 docEditor/docEditorHl/mdToolbar/docPreviewPane
// 仍保持唯一 ID，通过 DOC_VIEWS[ctx] 解析各自的面板容器与按钮。
const DOC_VIEWS = {
  main:   { view: 'docView',      content: 'docContent',     title: 'docTitle',
            editBtn: 'btnDocEdit',    cancelBtn: 'btnDocCancel',    previewBtn: 'btnDocPreview',
            zoomOut: 'btnDocZoomOut', zoomReset: 'btnDocZoomReset', zoomIn: 'btnDocZoomIn',
            ttsBtn: 'btnDocTts' },
  editor: { view: 'editorView',   content: 'editorContent',  title: 'editorTitle',
            editBtn: 'btnEditorEdit', cancelBtn: 'btnEditorCancel', previewBtn: 'btnEditorPreview',
            zoomOut: 'btnEditorZoomOut', zoomReset: 'btnEditorZoomReset', zoomIn: 'btnEditorZoomIn',
            ttsBtn: 'btnEditorTts' },
};
function _dvEl(ctx, key) { const v = DOC_VIEWS[ctx]; return v ? document.getElementById(v[key]) : null; }
function _isMarkdownDoc(doc) { return !!doc && /\.md$/i.test(doc.relPath || ''); }
function _isLrcDoc(doc) { return !!doc && /\.lrc$/i.test(doc.relPath || ''); }
function _isPlainTextDoc(doc) {
  return !!doc && /\.(json|lrc|txt)$/i.test(doc.relPath || '');
}
function _isMemoryDoc(doc) { return !!doc && doc.source === 'memory'; }
function _memoryApiPath(sid) { return `/api/memory/sessions/${encodeURIComponent(sid)}`; }
// 记忆不进入资产未保存体系；离开视图时仅在本地保留草稿。
const _memoryDrafts = new Map();
const _memorySaving = new Set();
let _memoryOpenSeq = 0;
function _stashMemoryDraft(doc) {
  if (!_isMemoryDoc(doc) || doc.saving) return;
  const ta = doc.editing ? document.getElementById('docEditor') : null;
  const text = ta ? ta.value : doc.rawMd;
  if (doc.editing && text !== doc.baseMd) _memoryDrafts.set(doc.sid, text);
  else _memoryDrafts.delete(doc.sid);
}

// _docEdit 非空表示当前打开的资产 md/json/lrc/txt 可编辑：
// {ctx, sid, relPath, rawMd, baseMd, editing}
//   rawMd：编辑框的当前内容（进入编辑态时的初始文本）
//   baseMd：已提交基线（磁盘内容）。用于判断编辑框是否产生「未保存改动」，与 rawMd 分开——
//           重开一个含未保存内容的文件时 rawMd=未保存内容、baseMd=磁盘内容，
//           这样即使不再次改动、直接「返回」，仍会被判定为未保存，不会误清除（见 §3.3/§3.8）
let _docEdit = null;
// 当前面板显示的资产文件（不限 .md，用于面板迁移与外部变更刷新）：{ctx, sid, relPath}
let _assetView = null;

// 进入编辑模式时把编辑框内容（含 LLM 写入的 pending）上报后端
let _dirtyReportTimer = null;
function _scheduleDirtyReport() {
  if (!_docEdit || !_docEdit.editing || _isMemoryDoc(_docEdit)) return;
  if (_dirtyReportTimer) return;
  _dirtyReportTimer = setTimeout(() => {
    _dirtyReportTimer = null;
    if (!_docEdit || !_docEdit.editing) return;
    const ta = document.getElementById('docEditor');
    if (!ta) return;
    // 输入后又改回原样：不标记未保存（与进入编辑态时的快照一致）
    if (ta.value === _docEdit.baseMd) return;
    reportDirty(_docEdit.sid, _docEdit.relPath, ta.value);
  }, 400);
}
// 丢弃某文件在后端的未保存内容与本地星号（放弃编辑/改回原样时共用）
function _discardEditorDirty(sid, relPath) {
  clearDirty(sid, relPath);
  fetch('/api/editor/discard', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ session_id: sid, path: relPath })
  }).catch(() => {});
}

// 立即按编辑框当前内容同步未保存状态（忽略防抖）：内容与磁盘基线一致则清星号，
// 否则上报后端标记未保存。撤销/重做、退出前 flush 均复用（spec §3.8）。
function _syncEditorDirtyNow() {
  if (!_docEdit || !_docEdit.editing) return null;
  if (_isMemoryDoc(_docEdit)) {
    if (_dirtyReportTimer) { clearTimeout(_dirtyReportTimer); _dirtyReportTimer = null; }
    const memoryTa = document.getElementById('docEditor');
    return memoryTa ? memoryTa.value : _docEdit.rawMd;
  }
  if (_dirtyReportTimer) { clearTimeout(_dirtyReportTimer); _dirtyReportTimer = null; }
  const ta = document.getElementById('docEditor');
  if (!ta) return null;
  if (ta.value !== _docEdit.baseMd) {
    reportDirty(_docEdit.sid, _docEdit.relPath, ta.value);
  } else {
    _discardEditorDirty(_docEdit.sid, _docEdit.relPath);
  }
  return ta.value;
}

function _flushDirtyReport() {
  if (!_docEdit || !_docEdit.editing) {
    if (_dirtyReportTimer) { clearTimeout(_dirtyReportTimer); _dirtyReportTimer = null; }
    return null;
  }
  return _syncEditorDirtyNow();
}

// 清空某面板的内容与编辑态（不触碰另一个面板）
function _clearDocViewCtx(ctx) {
  // 面板内容即将被销毁重建：结束其中的查找会话并移除高亮
  if (typeof window.findBarClose === 'function') window.findBarClose();
  _stopDocTts();
  const btn = _dvEl(ctx, 'editBtn');
  if (btn) {
    btn.style.display = 'none';
    btn.textContent = '编辑';
    btn.classList.remove('primary');
    btn.disabled = false;
  }
  const cancelBtn = _dvEl(ctx, 'cancelBtn');
  if (cancelBtn) {
    cancelBtn.style.display = 'none';
    cancelBtn.disabled = false;
  }
  _resetDocPreview(ctx);
  const view = _dvEl(ctx, 'view');
  if (view) view.classList.remove('doc-editing');
  const dc = _dvEl(ctx, 'content');
  if (dc) { dc.className = 'doc-content'; dc.innerHTML = ''; }
  _syncDocTtsButton(ctx);
}

// 关闭主面板中的资产文档（回到聊天页；知识库文件由各自流程处理）
function _resetMainDocView(skipFlush) {
  _memoryOpenSeq += 1;
  if (_isMemoryDoc(_docEdit) && _docEdit.ctx === 'main') _stashMemoryDraft(_docEdit);
  else if (!skipFlush) _flushDirtyReport();   // 关闭前把编辑框最新内容上报后端（未保存内容不丢失）
  if (_docEdit && _docEdit.ctx === 'main') _docEdit = null;
  if (_assetView && _assetView.ctx === 'main') _assetView = null;
  _clearDocViewCtx('main');
  onAssetClosed('main');
}

// 关闭独立编辑面板
function _resetEditorDocView(skipFlush) {
  if (!skipFlush) _flushDirtyReport();
  if (_docEdit && _docEdit.ctx === 'editor') _docEdit = null;
  if (_assetView && _assetView.ctx === 'editor') _assetView = null;
  _clearDocViewCtx('editor');
  onAssetClosed('editor');
}

// 轻量 Markdown 语法高亮（在已 HTML 转义的文本上套 span，围栏代码块整体保护）
function _highlightMdSource(src) {
  const esc = s => s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
  const lines = String(src).replace(/\r\n?/g, '\n').split('\n');
  let inFence = false, out = '';
  for (const raw of lines) {
    const line = esc(raw);
    if (/^\s*(`{3,}|~{3,})/.test(line)) {
      inFence = !inFence;
      out += '<div class="mh-fence">' + line + '</div>';
      continue;
    }
    if (inFence) { out += '<div class="mh-code">' + (line || '&#8203;') + '</div>'; continue; }
    if (!line.trim()) { out += '<div>&#8203;</div>'; continue; }
    // 先保护行内代码与链接，避免其内部符号被后续规则二次着色
    const stash = [];
    let h = line
      .replace(/`[^`\n]*`/g, m => {
        const i = stash.length; stash.push('<span class="mh-codeinline">' + m + '</span>');
        return '\u0000' + i + '\u0000';
      })
      .replace(/!?\[[^\]\n]*\]\([^)\n]*\)/g, m => {
        const i = stash.length; stash.push('<span class="mh-link">' + m + '</span>');
        return '\u0000' + i + '\u0000';
      });
    // 行内加粗/斜体只套 span（颜色 + 描边），不改变字宽，保证与 textarea 排版一致；
    // 普通行、引用行、列表行都要处理——此前只有普通行走这段，列表/引用里的 **加粗** 会原样显示星号
    const emphasize = s => s
      .replace(/\*\*([^*\n]+)\*\*/g, '<span class="mh-strong">$&</span>')
      .replace(/(^|[^*])\*([^*\n]+)\*/g, '$1<span class="mh-em">*$2*</span>');
    if (/^#{1,6}\s/.test(h)) {
      h = h.replace(/^(#{1,6})(\s.*)$/, '<span class="mh-hash">$1</span><span class="mh-heading">$2</span>');
    } else if (/^\s*&gt;\s?/.test(h)) {
      h = emphasize(h.replace(/^(\s*&gt;)/, '<span class="mh-quote">$1</span>'));
    } else if (/^\s*([-*+]|\d+\.)\s+/.test(h)) {
      h = emphasize(h.replace(/^(\s*)([-*+]|\d+\.)(\s+)/, '$1<span class="mh-list">$2</span>$3'));
    } else if (/^\s*([-*_])(?:\s*\1){2,}\s*$/.test(h)) {
      h = '<span class="mh-hr">' + h + '</span>';
    } else {
      h = emphasize(h);
    }
    h = h.replace(/\u0000(\d+)\u0000/g, (_, i) => stash[Number(i)]);
    out += '<div>' + h + '</div>';
  }
  return out;
}

// 非 Markdown 文本不做 Markdown 语法着色，仅转义并保留逻辑行，避免高亮层改变排版。
function _highlightPlainSource(src) {
  const esc = s => s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
  return String(src).replace(/\r\n?/g, '\n').split('\n')
    .map(line => '<div>' + (esc(line) || '&#8203;') + '</div>').join('');
}

// ===== 文本编辑工具条（Word 风格）与撤销/重做 =====
// 高亮层与透明 textarea 的每行可用宽度必须一致：textarea 出现纵向滚动条时会占掉内容
// 宽度（Windows 经典滚动条 / 全局自定义 8px 滚动条），而绝对定位的高亮层没有滚动条，
// 两层换行点逐行错开并累积成「光标领先可见文字若干字符」（Windows 明显，macOS 覆盖式
// 滚动条不占宽所以无感）。把实测滚动条宽度写进 --doc-sbw，由 .hl-backdrop 的右内边距补偿。
function _syncDocEditorGutter(ta) {
  const box = ta.parentElement;
  if (!box) return;
  const sbw = Math.max(0, ta.offsetWidth - ta.clientWidth);
  if (box._docSbw === sbw) return;
  box._docSbw = sbw;
  box.style.setProperty('--doc-sbw', sbw + 'px');
}
function _syncDocEditorHl() {
  const ta = document.getElementById('docEditor');
  const hl = document.getElementById('docEditorHl');
  if (!ta || !hl) return;
  _syncDocEditorGutter(ta);
  const lines = ta.value.split('\n');
  // 行号 gutter：逐行对应高亮层 div，宽度随最大行号位数自适应
  const gutter = document.getElementById('docGutterInner');
  if (gutter) {
    const digits = String(lines.length).length;
    const gutterW = Math.max(40, digits * 8 + 24);
    const box = ta.parentElement;
    box.style.setProperty('--doc-gutter-w', gutterW + 'px');
  }
  hl.innerHTML = _isMarkdownDoc(_docEdit)
    ? _highlightMdSource(ta.value) : _highlightPlainSource(ta.value);
  if (gutter) {
    // 一个逻辑行可能因软换行占多个视觉行，行号行高必须跟随对应高亮行，
    // 否则长行之后的行号会逐行上移。先集中测量，再统一写入，避免读写交错触发布局抖动。
    const lineHeights = Array.from(hl.children, line => getComputedStyle(line).height);
    gutter.innerHTML = lines.map((_, i) => '<div>' + (i + 1) + '</div>').join('');
    for (let i = 0; i < lines.length; i++) gutter.children[i].style.height = lineHeights[i];
    gutter.parentElement.scrollTop = ta.scrollTop;
  }
  hl.parentElement.scrollTop = ta.scrollTop;
  hl.parentElement.scrollLeft = ta.scrollLeft;
  // 高亮层被整体重绘会丢失查找标记：通知查找模块按当前查询与索引重新应用
  if (_docEdit && typeof window.findBarOnEditorRedrawn === 'function') {
    window.findBarOnEditorRedrawn(_docEdit.ctx);
  }
}
// 窗口缩放/面板调宽会改变换行与滚动条有无，编辑态下重新对齐两层
window.addEventListener('resize', () => {
  if (document.getElementById('docEditor')) _syncDocEditorHl();
});

function _mdSvg(inner) {
  return '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' + inner + '</svg>';
}
const _MD_SVG = {
  save: _mdSvg('<path d="M3 2.5h7.6l3.4 3.4v7.6a1 1 0 0 1-1 1H3a1 1 0 0 1-1-1V3.5a1 1 0 0 1 1-1z"/><path d="M4.6 2.5v3.4h5.8V2.5"/><path d="M4.6 13.5v-3.9h6.8v3.9"/>'),
  undo: _mdSvg('<polyline points="5.8 3.6 2.8 6.6 5.8 9.6"/><path d="M2.8 6.6h7a3.7 3.7 0 0 1 0 7.4H7.6"/>'),
  redo: _mdSvg('<polyline points="10.2 3.6 13.2 6.6 10.2 9.6"/><path d="M13.2 6.6h-7a3.7 3.7 0 0 0 0 7.4h2.2"/>'),
  table: _mdSvg('<rect x="1.75" y="2.75" width="12.5" height="10.5" rx="1.3"/><line x1="1.75" y1="8" x2="14.25" y2="8"/><line x1="6.1" y1="2.75" x2="6.1" y2="13.25"/><line x1="10.5" y1="2.75" x2="10.5" y2="13.25"/>'),
  ul: _mdSvg('<circle cx="2.8" cy="3.6" r="1.1" fill="currentColor" stroke="none"/><circle cx="2.8" cy="8" r="1.1" fill="currentColor" stroke="none"/><circle cx="2.8" cy="12.4" r="1.1" fill="currentColor" stroke="none"/><line x1="6.4" y1="3.6" x2="13.8" y2="3.6"/><line x1="6.4" y1="8" x2="13.8" y2="8"/><line x1="6.4" y1="12.4" x2="13.8" y2="12.4"/>'),
  ol: _mdSvg('<text x="2.8" y="5.3" text-anchor="middle" font-size="5.4" font-weight="700" font-family="sans-serif" fill="currentColor" stroke="none">1</text><text x="2.8" y="9.7" text-anchor="middle" font-size="5.4" font-weight="700" font-family="sans-serif" fill="currentColor" stroke="none">2</text><text x="2.8" y="14.1" text-anchor="middle" font-size="5.4" font-weight="700" font-family="sans-serif" fill="currentColor" stroke="none">3</text><line x1="6.4" y1="3.6" x2="13.8" y2="3.6"/><line x1="6.4" y1="8" x2="13.8" y2="8"/><line x1="6.4" y1="12.4" x2="13.8" y2="12.4"/>'),
  task: _mdSvg('<rect x="1.8" y="2.2" width="3.6" height="3.6" rx="0.9"/><polyline points="2.7 3.9 3.5 4.8 4.8 3.2"/><rect x="1.8" y="9.4" width="3.6" height="3.6" rx="0.9"/><line x1="7.2" y1="4" x2="13.8" y2="4"/><line x1="7.2" y1="11.2" x2="13.8" y2="11.2"/>'),
  hr: _mdSvg('<line x1="2.2" y1="8" x2="13.8" y2="8"/><line x1="4.5" y1="3.4" x2="11.5" y2="3.4" stroke-dasharray="1.6 2.2" opacity="0.55"/><line x1="4.5" y1="12.6" x2="11.5" y2="12.6" stroke-dasharray="1.6 2.2" opacity="0.55"/>'),
  image: _mdSvg('<rect x="1.8" y="2.2" width="12.4" height="11.6" rx="1.3"/><circle cx="5.4" cy="5.8" r="1.1" fill="currentColor" stroke="none"/><path d="M2.4 12.4l3.3-3.5 2.2 2.2 1.9-1.9 3.7 3.4"/>')
};
function _mdTbBtn(cmd, title, icon) {
  return '<button type="button" class="md-tb-btn" data-cmd="' + cmd + '" title="' + title + '" onmousedown="event.preventDefault()">' + icon + '</button>';
}
function _mdTbLetter(cmd, title, letter, extra) {
  return '<button type="button" class="md-tb-btn ' + (extra || '') + '" data-cmd="' + cmd + '" title="' + title + '" onmousedown="event.preventDefault()"><span class="md-tb-letter">' + letter + '</span></button>';
}
function _mdTbText(cmd, title, text) {
  return '<button type="button" class="md-tb-btn" data-cmd="' + cmd + '" title="' + title + '" onmousedown="event.preventDefault()"><span class="md-tb-text">' + text + '</span></button>';
}
function _mdTbSep() { return '<span class="md-tb-sep"></span>'; }
const _MD_TOOLBAR_HTML =
  '<div class="md-toolbar" id="mdToolbar">' +
  _mdTbBtn('save', '保存到磁盘 (⌘S / Ctrl+S，不退出编辑)', _MD_SVG.save) +
  _mdTbSep() +
  _mdTbBtn('undo', '撤销 (⌘Z)', _MD_SVG.undo) +
  _mdTbBtn('redo', '重做 (⇧⌘Z)', _MD_SVG.redo) +
  _mdTbSep() +
  _mdTbLetter('bold', '加粗 (⌘B)', 'B') +
  _mdTbLetter('italic', '斜体 (⌘I)', 'I', 'md-it') +
  _mdTbLetter('underline', '下划线 (⌘U)', 'U', 'md-un') +
  _mdTbLetter('strike', '删除线 (⇧⌘E)', 'S', 'md-st') +
  _mdTbSep() +
  _mdTbBtn('table', '表格 (⌘T)', _MD_SVG.table) +
  _mdTbSep() +
  _mdTbBtn('ul', '无序列表 (Ctrl+Shift+L)', _MD_SVG.ul) +
  _mdTbBtn('ol', '有序列表 (Ctrl+Shift+O)', _MD_SVG.ol) +
  _mdTbBtn('task', '任务列表 (⇧⌘T)', _MD_SVG.task) +
  _mdTbSep() +
  _mdTbText('h1', '标题 1 (Ctrl+1)', 'H1') +
  _mdTbText('h2', '标题 2 (Ctrl+2)', 'H2') +
  _mdTbText('h3', '标题 3 (Ctrl+3)', 'H3') +
  _mdTbText('h4', '标题 4 (Ctrl+4)', 'H4') +
  _mdTbText('h5', '标题 5 (Ctrl+5)', 'H5') +
  _mdTbText('h6', '标题 6 (Ctrl+6)', 'H6') +
  _mdTbText('para', '段落 (Ctrl+0)', '¶') +
  _mdTbSep() +
  _mdTbBtn('hr', '行分隔符 (⌥⌘S)', _MD_SVG.hr) +
  _mdTbSep() +
  _mdTbBtn('image', '插入图片（上传到资产并插入引用）', _MD_SVG.image) +
  '</div>';

// JSON/LRC 等非 Markdown 文件使用简化工具条：仅保存、撤销、重做，不提供格式化或预览。
const _PLAIN_TOOLBAR_HTML =
  '<div class="md-toolbar" id="mdToolbar">' +
  _mdTbBtn('save', '保存到磁盘 (⌘S / Ctrl+S，不退出编辑)', _MD_SVG.save) +
  _mdTbSep() +
  _mdTbBtn('undo', '撤销 (⌘Z)', _MD_SVG.undo) +
  _mdTbBtn('redo', '重做 (⇧⌘Z)', _MD_SVG.redo) +
  '</div>';

// 撤销/重做历史栈：textarea 的 value 被程序化改写后原生 undo 会失效，故自行维护
// key：历史栈所属文档（`会话ID::相对路径`），用于模式切换迁移面板时保留撤销历史
const _docHist = { undo: [], redo: [], lastVal: '', lastCoalescable: false, lastTime: 0, max: 300, key: '' };

function _histPush(val) {
  _docHist.undo.push(val);
  if (_docHist.undo.length > _docHist.max) _docHist.undo.shift();
  _docHist.redo.length = 0;
}

// 打字输入：连续打字合并为一步（600ms 内），删除/粘贴/停顿后各成一步
function _histOnInput(coalescable) {
  const ta = document.getElementById('docEditor');
  if (!ta) return;
  const now = Date.now();
  if (!(coalescable && _docHist.lastCoalescable && now - _docHist.lastTime < 600)) _histPush(_docHist.lastVal);
  _docHist.lastCoalescable = coalescable;
  _docHist.lastTime = now;
  _docHist.lastVal = ta.value;
  _updateHistButtons();
}

// 工具条/快捷键/Tab 等程序化修改前调用：把当前内容压入撤销栈
function _histManualSnapshot() {
  const ta = document.getElementById('docEditor');
  if (!ta) return;
  _histPush(ta.value);
  _docHist.lastCoalescable = false;
  _docHist.lastTime = Date.now();
}

// 程序化修改完成后调用
function _afterManualEdit(ta) {
  _docHist.lastVal = ta.value;
  _docHist.lastTime = Date.now();
  _syncDocEditorHl();
  // 工具条/快捷键/Tab 等程序化改动不触发 input 事件，必须在此立即同步未保存状态：
  // 否则脏上报缺失时轮询的「LLM 存档后同步基线」分支会把用户改动误判为已落盘内容，
  // 吞掉红星与保存按钮使能（且随后撤销反而被误标未保存）。
  _syncEditorDirtyNow();
  _updateHistButtons();
  ta.focus();
}

// 当前编辑文档是否有未保存改动（决定工具条「保存」按钮是否可用）：
// 编辑框内容与磁盘基线（baseMd）不同，或该文件仍存在本地/后端未保存标记
function _isDocEditDirty() {
  if (!_docEdit || !_docEdit.editing) return false;
  const ta = document.getElementById('docEditor');
  if (ta && ta.value !== _docEdit.baseMd) return true;
  if (_isMemoryDoc(_docEdit)) return false;
  return typeof dirtyPathsOfSession === 'function'
    && dirtyPathsOfSession(_docEdit.sid).has(_docEdit.relPath);
}

function _updateHistButtons() {
  const tb = document.getElementById('mdToolbar');
  if (!tb) return;
  const u = tb.querySelector('[data-cmd="undo"]');
  const r = tb.querySelector('[data-cmd="redo"]');
  const s = tb.querySelector('[data-cmd="save"]');
  if (u) u.disabled = !_docHist.undo.length;
  if (r) r.disabled = !_docHist.redo.length;
  if (s) s.disabled = !_isDocEditDirty();   // 未改动/已保存时置灰
  if (s && _docEdit && _docEdit.saving) s.disabled = true;
}

function _docUndo() {
  if (_docEdit && _docEdit.saving) return;
  const ta = document.getElementById('docEditor');
  if (!ta || !_docHist.undo.length) return;
  _docHist.redo.push(ta.value);
  const val = _docHist.undo.pop();
  ta.value = val;
  const pos = Math.min(ta.selectionStart, val.length);
  ta.selectionStart = ta.selectionEnd = pos;
  _docHist.lastVal = val;
  _docHist.lastCoalescable = false;
  _syncDocEditorHl();
  _syncEditorDirtyNow();   // 撤销回编辑前内容时清除红色星号（spec §3.8）
  _updateHistButtons();    // 清脏后再刷新按钮：保存按钮随未保存状态联动
  ta.focus();
}

function _docRedo() {
  if (_docEdit && _docEdit.saving) return;
  const ta = document.getElementById('docEditor');
  if (!ta || !_docHist.redo.length) return;
  _docHist.undo.push(ta.value);
  const val = _docHist.redo.pop();
  ta.value = val;
  const pos = Math.min(ta.selectionStart, val.length);
  ta.selectionStart = ta.selectionEnd = pos;
  _docHist.lastVal = val;
  _docHist.lastCoalescable = false;
  _syncDocEditorHl();
  _syncEditorDirtyNow();   // 重做回编辑前内容时同样清除红色星号
  _updateHistButtons();
  ta.focus();
}

// 包裹选区：选区已完整包裹、或包裹符紧贴选区外侧时再点一次取消；无选区时插入空对并置于中间
function _mdWrapSelection(before, after) {
  const ta = document.getElementById('docEditor');
  if (!ta) return;
  _histManualSnapshot();
  const s = ta.selectionStart, e = ta.selectionEnd;
  const v = ta.value;
  const sel = v.slice(s, e);
  if (sel.length >= before.length + after.length && sel.startsWith(before) && sel.endsWith(after)) {
    const inner = sel.slice(before.length, sel.length - after.length);
    ta.value = v.slice(0, s) + inner + v.slice(e);
    ta.selectionStart = s;
    ta.selectionEnd = s + inner.length;
  } else if (v.slice(0, s).endsWith(before) && v.slice(e).startsWith(after)) {
    ta.value = v.slice(0, s - before.length) + sel + v.slice(e + after.length);
    ta.selectionStart = s - before.length;
    ta.selectionEnd = ta.selectionStart + sel.length;
  } else {
    ta.value = v.slice(0, s) + before + sel + after + v.slice(e);
    if (sel) { ta.selectionStart = s + before.length; ta.selectionEnd = s + before.length + sel.length; }
    else ta.selectionStart = ta.selectionEnd = s + before.length;
  }
  _afterManualEdit(ta);
}

// 对选区覆盖的所有行执行 fn(line) → newLine，选区扩展为整个行块
function _mdEditSelectedLines(fn) {
  const ta = document.getElementById('docEditor');
  if (!ta) return;
  _histManualSnapshot();
  const v = ta.value, s = ta.selectionStart, e = ta.selectionEnd;
  const ls = v.lastIndexOf('\n', Math.max(0, s - 1)) + 1;
  let le = v.indexOf('\n', e); if (le === -1) le = v.length;
  const out = v.slice(ls, le).split('\n').map(fn).join('\n');
  ta.value = v.slice(0, ls) + out + v.slice(le);
  ta.selectionStart = ls;
  ta.selectionEnd = ls + out.length;
  _afterManualEdit(ta);
}

// 标题：已是目标级别则取消，否则设置为该级别
function _mdToggleHeading(level) {
  _mdEditSelectedLines(line => {
    const bare = line.replace(/^#{1,6}\s+/, '');
    const cur = line.match(/^(#{1,6})\s+/);
    return (cur && cur[1].length === level) ? bare : '#'.repeat(level) + ' ' + bare;
  });
}

function _mdListKind(marker) {
  if (/\[[ xX]\]\s*$/.test(marker)) return 'task';
  return /^\d+\./.test(marker) ? 'ol' : 'ul';
}

// 列表：所有行已是同一类列表则取消，否则统一转为目标列表（有序列表自动编号）
function _mdToggleList(kind) {
  const ta = document.getElementById('docEditor');
  if (!ta) return;
  const v = ta.value, s = ta.selectionStart, e = ta.selectionEnd;
  const ls = v.lastIndexOf('\n', Math.max(0, s - 1)) + 1;
  let le = v.indexOf('\n', e); if (le === -1) le = v.length;
  const parsed = v.slice(ls, le).split('\n').map(line => {
    const ind = line.match(/^\s*/)[0];
    const m = line.match(/^(\s*)((?:[-*+]|\d+\.)\s+(?:\[[ xX]\]\s+)?)(.*)$/);
    return m ? { indent: m[1], marker: m[2], body: m[3] } : { indent: ind, marker: '', body: line.slice(ind.length) };
  });
  const allSame = parsed.length > 0 && parsed.every(p => p.marker && _mdListKind(p.marker) === kind);
  let seq = 0;
  _mdEditSelectedLines(() => {
    const p = parsed[seq++];
    if (allSame) return p.indent + p.body;
    const marker = kind === 'ul' ? '- ' : kind === 'task' ? '- [ ] ' : seq + '. ';
    return p.indent + marker + p.body;
  });
}

// 在光标处插入独立块（表格/分隔线），自动保证与上下文之间有空行
function _mdInsertBlock(text) {
  const ta = document.getElementById('docEditor');
  if (!ta) return;
  _histManualSnapshot();
  const v = ta.value, s = ta.selectionStart, e = ta.selectionEnd;
  const before = v.slice(0, s), after = v.slice(e);
  const curBefore = before.slice(before.lastIndexOf('\n') + 1);
  const nl = after.indexOf('\n');
  const curAfter = nl === -1 ? after : after.slice(0, nl);
  let out = before;
  if (curBefore.trim()) out += '\n\n';
  out += text;
  const endPos = out.length;
  if (curAfter.trim()) out += '\n\n';
  ta.value = out + after;
  ta.selectionStart = ta.selectionEnd = endPos;
  _afterManualEdit(ta);
}

// ===== 划网格快速创建表格（仿 Word 网格选择插入） =====
// 点击工具条「表格」按钮或按 ⌘T：在按钮下方弹出 10 列 × 8 行网格，
// 悬停高亮左上预选区并实时显示「列 × 行」，点击确认后在光标处插入对应尺寸 Markdown 表格。
const _MD_TP_MAX_COLS = 10, _MD_TP_MAX_ROWS = 8;

function _mdTablePickerHtml() {
  let cells = '';
  for (let r = 1; r <= _MD_TP_MAX_ROWS; r++)
    for (let c = 1; c <= _MD_TP_MAX_COLS; c++)
      cells += '<span class="md-tp-cell" data-c="' + c + '" data-r="' + r + '"></span>';
  return '<div class="md-table-picker" id="mdTablePicker" hidden onmousedown="event.preventDefault()">' +
    '<div class="md-tp-grid">' + cells + '</div>' +
    '<div class="md-tp-label">1 × 1</div></div>';
}

// 生成 C 列 × R 内容行（含表头）的 Markdown 表格源码；R=1 时仍保留 1 行数据行（最小合法结构）
function _mdTableMd(cols, rows) {
  const head = '| ' + Array.from({ length: cols }, (_, i) => '列' + (i + 1)).join(' | ') + ' |';
  const sep = '| ' + Array(cols).fill('---').join(' | ') + ' |';
  const body = '| ' + Array(cols).fill('内容').join(' | ') + ' |';
  return [head, sep].concat(Array(Math.max(rows - 1, 1)).fill(body)).join('\n');
}

// 高亮左上 c×r 预选区并刷新尺寸文字；c/r 为 0 时清除高亮、恢复默认显示
function _mdTpHighlight(p, c, r) {
  const cells = p.querySelectorAll('.md-tp-cell');
  for (const cell of cells) {
    const on = c > 0 && Number(cell.dataset.c) <= c && Number(cell.dataset.r) <= r;
    cell.classList.toggle('on', on);
  }
  p.querySelector('.md-tp-label').textContent = (c > 0 ? c : 1) + ' × ' + (r > 0 ? r : 1);
}

function _mdTpOutside(ev) {
  const p = document.getElementById('mdTablePicker');
  if (!p) { _mdTpUnbindGlobal(); return; }   // 退出编辑态后弹框随面板销毁，兜底解绑
  if (ev.target.closest('#mdTablePicker') || ev.target.closest('[data-cmd="table"]')) return;
  _mdCloseTablePicker();
}

function _mdTpEsc(ev) {
  if (ev.key === 'Escape') { ev.stopPropagation(); _mdCloseTablePicker(); }
}

function _mdTpUnbindGlobal() {
  document.removeEventListener('mousedown', _mdTpOutside, true);
  document.removeEventListener('keydown', _mdTpEsc, true);
}

function _mdCloseTablePicker() {
  const p = document.getElementById('mdTablePicker');
  if (p) p.hidden = true;
  _mdTpUnbindGlobal();
}

function _mdBindTablePicker(p) {
  const grid = p.querySelector('.md-tp-grid');
  grid.addEventListener('mouseover', (ev) => {
    const cell = ev.target.closest('.md-tp-cell');
    if (cell) _mdTpHighlight(p, Number(cell.dataset.c), Number(cell.dataset.r));
  });
  grid.addEventListener('mouseleave', () => _mdTpHighlight(p, 0, 0));
  grid.addEventListener('click', (ev) => {
    const cell = ev.target.closest('.md-tp-cell');
    if (!cell) return;
    const md = _mdTableMd(Number(cell.dataset.c), Number(cell.dataset.r));
    _mdCloseTablePicker();
    _mdInsertBlock(md);   // 复用既有插入：空行隔离 + 撤销快照 + 光标落到表格末尾
  });
}

function _mdToggleTablePicker() {
  const tb = document.getElementById('mdToolbar');
  if (!tb) return;
  let p = document.getElementById('mdTablePicker');
  if (p && !p.hidden) return _mdCloseTablePicker();
  if (!p) {
    tb.insertAdjacentHTML('beforeend', _mdTablePickerHtml());
    p = document.getElementById('mdTablePicker');
    _mdBindTablePicker(p);
  }
  const btn = tb.querySelector('[data-cmd="table"]');
  p.style.left = btn.offsetLeft + 'px';
  p.style.top = (btn.offsetTop + btn.offsetHeight + 4) + 'px';
  _mdTpHighlight(p, 0, 0);
  p.hidden = false;
  document.addEventListener('mousedown', _mdTpOutside, true);
  document.addEventListener('keydown', _mdTpEsc, true);
}

// 工具条命令分发
function _mdApplyCmd(cmd) {
  if (!_docEdit || !_docEdit.editing || _docEdit.saving) return;
  const ta = document.getElementById('docEditor');
  if (!ta) return;
  if (cmd === 'save') return _saveDocEditFromToolbar();
  if (cmd === 'undo') return _docUndo();
  if (cmd === 'redo') return _docRedo();
  if (/^h[1-6]$/.test(cmd)) return _mdToggleHeading(Number(cmd.slice(1)));
  if (cmd === 'para') return _mdEditSelectedLines(line => line.replace(/^#{1,6}\s+/, ''));
  if (cmd === 'bold') return _mdWrapSelection('**', '**');
  if (cmd === 'italic') return _mdWrapSelection('*', '*');
  if (cmd === 'underline') return _mdWrapSelection('<u>', '</u>');
  if (cmd === 'strike') return _mdWrapSelection('~~', '~~');
  if (cmd === 'table') return _mdToggleTablePicker();
  if (cmd === 'hr') return _mdInsertBlock('---');
  if (cmd === 'image') return _pickImagesToInsert();
  if (cmd === 'ul' || cmd === 'ol' || cmd === 'task') return _mdToggleList(cmd);
}

// ===== 编辑态插入图片：工具条选择 / 外部拖拽 / 资产树拖拽 =====
// 三种入口都在编辑框当前光标处逐张插入 ![alt](path)：每张单独走一次 _mdInsertBlock，
// 因此每张引用各占撤销栈中的一步（spec §3.3：撤销/重做粒度为单条图片引用）。
const _MD_IMG_EXT_RE = /\.(png|jpe?g|webp|gif|bmp)$/i;
const _MD_IMG_INSERT_MAX = 50;
let _imgInsertPending = false;

function _isMdImageFile(f) { return !!f && _MD_IMG_EXT_RE.test(String(f.name || '')); }

// 文件名安全化：只保留 Unicode 字母/数字与 - _ .，其余替换为 -；连续折叠、掐头去尾；
// 主名替换后为空时用「图片」。避免空格/圆括号破坏 Markdown 渲染、导入与 Word 导出解析。
function _safeMdImageName(name) {
  const raw = String(name || '');
  const dot = raw.lastIndexOf('.');
  const stemRaw = dot > 0 ? raw.slice(0, dot) : raw;
  const ext = dot > 0 ? raw.slice(dot) : '';
  const stem = stemRaw.replace(/[^\p{L}\p{N}._-]/gu, '-').replace(/-+/g, '-').replace(/^[-.]+|[-.]+$/g, '');
  return (stem || '图片') + ext;
}

// 入口 C 的安全边界：既有资产名只有完全符合安全字符集才允许直接引用（不隐式改名）
function _isMarkdownSafeImageName(name) {
  const n = String(name || '');
  if (!n || /[^\p{L}\p{N}._-]/u.test(n)) return false;
  const dot = n.lastIndexOf('.');
  const stem = dot > 0 ? n.slice(0, dot) : n;
  return !!stem && !/^[-.]+$/.test(stem);
}

function _mdImageAlt(name) {
  const n = String(name || '');
  const dot = n.lastIndexOf('.');
  const stem = dot > 0 ? n.slice(0, dot) : n;
  return (stem || '图片').replace(/[\[\]\r\n]/g, '-');
}

// 资产树中某目录（相对资产根）的子节点；目录不存在返回 null（区分「空目录 = []」）
function _treeNodesAt(dirRel) {
  let nodes = _assetsTree || [];
  const parts = String(dirRel || '').split('/').filter(Boolean);
  for (const part of parts) {
    const found = (nodes || []).find(n => n && n.type === 'dir' && n.name === part);
    if (!found) return null;
    nodes = found.children || [];
  }
  return nodes;
}

// 按 spec §4.2 预去重：忽略大小写，冲突时依次尝试 <stem>-2.<ext> … -999，返回与输入等长的数组（null=无可用名）
function _reserveAssetNames(targetDir, names) {
  const nodes = _treeNodesAt(targetDir) || [];
  const taken = new Set((nodes || []).map(n => String(n.name || '').toLowerCase()));
  return (names || []).map(raw => {
    const safe = _safeMdImageName(raw);
    const dot = safe.lastIndexOf('.');
    const stem = dot > 0 ? safe.slice(0, dot) : safe;
    const ext = dot > 0 ? safe.slice(dot) : '';
    let candidate = safe;
    let n = 1;
    while (taken.has(candidate.toLowerCase()) && n < 999) {
      n += 1;
      candidate = stem + '-' + n + ext;
    }
    if (taken.has(candidate.toLowerCase())) return null;
    taken.add(candidate.toLowerCase());
    return candidate;
  });
}

// 确保 md 所在目录下存在 images/ 子目录（不存在则调用既有 create 接口创建；409 视为已存在）
async function _ensureDocImagesDir(sid, ctx) {
  const mdDir = _docBaseDir(ctx);
  const imagesDir = mdDir ? mdDir + '/images' : 'images';
  if (_treeNodesAt(imagesDir)) return imagesDir;
  try {
    const r = await fetch(`/api/assets/${encodeURIComponent(sid)}/create`, {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({path: imagesDir, is_dir: true})
    });
    const j = await r.json().catch(() => ({}));
    if (j && j.ok) {
      if (j.tree) { _assetsTree = j.tree; renderAssetsTree(); }
      return imagesDir;
    }
    if (r.status === 409) {
      if (typeof loadAssetsTree === 'function') await loadAssetsTree();
      return _treeNodesAt(imagesDir) ? imagesDir : null;
    }
    return null;
  } catch (e) {
    return null;
  }
}

// 资产路径相对当前 md 目录的引用路径（spec §5.3）：公共前缀去掉，剩余 md 目录每段补 ../
function _assetPathRelFromDoc(targetRel, docDir) {
  const docParts = String(docDir || '').split('/').filter(Boolean);
  const targetParts = String(targetRel || '').split('/').filter(Boolean);
  let common = 0;
  while (common < docParts.length && common < targetParts.length - 1
         && docParts[common] === targetParts[common]) common += 1;
  return '../'.repeat(docParts.length - common) + targetParts.slice(common).join('/');
}

function _canInsertInto(ctx) {
  if (!_docEdit || !_docEdit.editing || _docEdit.ctx !== ctx || !_isMarkdownDoc(_docEdit)) return false;
  const content = _dvEl(ctx, 'content');
  return !!content && !content.classList.contains('previewing');
}

// 同一文档处于编辑态但切到预览：拖拽既不插入也不交给浏览器打开图片，而是提示切回源码
function _isPreviewingSameDoc(ctx) {
  if (!_docEdit || !_docEdit.editing || _docEdit.ctx !== ctx) return false;
  const content = _dvEl(ctx, 'content');
  return !!content && content.classList.contains('previewing');
}

function _isSameDocEditing(snap) {
  if (!snap || _docEdit !== snap.doc || !_docEdit.editing) return false;
  if (_docEdit.ctx !== snap.ctx || _docEdit.relPath !== snap.relPath) return false;
  const content = _dvEl(snap.ctx, 'content');
  return !!content && !content.classList.contains('previewing');
}

// 统一执行一次插入动作：单动作在途保护 + 完成后校验上下文未切换（避免插到错误文件/位置）
async function _runImageInsert(ctx, buildRefs) {
  if (!_canInsertInto(ctx)) return;
  if (_imgInsertPending) { showToast('正在上传图片，请稍候', true); return; }
  const snap = {ctx: ctx, sid: _docEdit.sid, relPath: _docEdit.relPath, doc: _docEdit};
  _imgInsertPending = true;
  try {
    const refs = await buildRefs(snap);
    if (!refs || !refs.length) return;
    if (!_isSameDocEditing(snap)) {
      showToast('图片已上传到资产，但当前编辑内容已切换/重命名，未插入引用', true);
      return;
    }
    _insertImageRefs(refs);
  } catch (e) {
    showToast('插入图片失败：' + ((e && e.message) || '未知错误'), true);
  } finally {
    _imgInsertPending = false;
  }
}

// 逐张插入，每张一条引用各占一步撤销；插入前收拢选区，避免 _mdInsertBlock 删除选中文本
function _insertImageRefs(refs) {
  const ta = document.getElementById('docEditor');
  if (!ta) return;
  ta.focus();
  ta.selectionEnd = ta.selectionStart;
  for (const ref of refs) {
    _mdInsertBlock('![' + _mdImageAlt(ref.name) + '](' + ref.path + ')');
  }
  _syncEditorDirtyNow();
  showToast(`已插入 ${refs.length} 张图片`);
}

// 入口 A/B：选择或拖入的外部图片文件 → 确保 images/ → 安全命名与预去重 → 上传 → 插入
async function _insertImagesFromFiles(ctx, files) {
  const picked = [...(files || [])].filter(_isMdImageFile);
  if (!picked.length) { showToast('未发现可插入的图片', true); return; }
  const capped = picked.slice(0, _MD_IMG_INSERT_MAX);
  if (picked.length > _MD_IMG_INSERT_MAX) {
    showToast(`单次最多插入 ${_MD_IMG_INSERT_MAX} 张图片，超出部分已忽略`, true);
  }
  await _runImageInsert(ctx, async (snap) => {
    const imagesDir = await _ensureDocImagesDir(snap.sid, snap.ctx);
    if (!imagesDir) { showToast('无法创建图片目录 images（可能已被同名文件占用），已取消插入', true); return []; }
    const safeNames = _reserveAssetNames(imagesDir, capped.map(f => f.name));
    const entries = [];
    capped.forEach((f, i) => { if (safeNames[i]) entries.push({file: f, name: safeNames[i]}); });
    if (!entries.length) { showToast('同名文件过多，未插入图片', true); return []; }
    const res = await _uploadAssetEntries(imagesDir, entries);
    const refs = [], badNames = [];
    for (const p of (res.paths || [])) {
      const base = String(p).split('/').pop();
      if (!_isMarkdownSafeImageName(base)) { badNames.push(base); continue; }
      refs.push({name: base, path: 'images/' + base});
    }
    if (res.skipped && res.skipped.length) {
      const lines = res.skipped.map(s => `• ${s.name}：${s.reason}`).join('\n');
      setTimeout(() => {
        appConfirm(`以下图片上传失败/不支持，已跳过：\n\n${lines}`, {okText: '知道了'});
      }, 300);
    }
    if (badNames.length) showToast('部分图片上传名不合规，未插入：' + badNames.join('、'), true);
    return refs;
  });
}

// 入口 C：拖拽资产树中的图片 → 不复制/不上传，计算相对路径后直接插入
async function _insertAssetImages(ctx, paths) {
  const list = [...(paths || [])].filter(p => typeof p === 'string' && p);
  const imgs = list.filter(p => _MD_IMG_EXT_RE.test(p) && !_isDirPath(p));
  if (!imgs.length) { showToast('仅支持插入图片文件', true); return; }
  if (list.length > imgs.length) showToast('已忽略非图片或目录项', true);
  const capped = imgs.slice(0, _MD_IMG_INSERT_MAX);
  if (imgs.length > _MD_IMG_INSERT_MAX) {
    showToast(`单次最多插入 ${_MD_IMG_INSERT_MAX} 张图片，超出部分已忽略`, true);
  }
  await _runImageInsert(ctx, async (snap) => {
    const docDir = _docBaseDir(snap.ctx);
    const refs = [], bad = [];
    for (const p of capped) {
      const base = p.split('/').pop();
      if (!_isMarkdownSafeImageName(base)) { bad.push(base); continue; }
      refs.push({name: base, path: _assetPathRelFromDoc(p, docDir)});
    }
    if (bad.length) {
      showToast(`图片文件名包含空格或特殊字符，请先在资产面板重命名后再插入（${bad.length} 项）`, true);
    }
    return refs;
  });
}

function _pickImagesToInsert() {
  if (!_docEdit || !_docEdit.editing) return;
  const input = document.getElementById('docImageInput');
  if (!input) return;
  input.value = '';
  input.click();
}

// 两个编辑内容容器的拖拽绑定（元素常驻，仅 class 在浏览/编辑/预览间切换，故只绑一次）
function _bindDocImageDragDrop() {
  Object.keys(DOC_VIEWS).forEach(ctx => {
    const el = _dvEl(ctx, 'content');
    if (!el || el.dataset.imgDropBound === '1') return;
    el.dataset.imgDropBound = '1';
    el.addEventListener('dragover', (e) => {
      if (!e.dataTransfer) return;
      const isAsset = [...(e.dataTransfer.types || [])].includes('application/x-asset-file');
      const external = typeof _isExternalFileDrop === 'function' && _isExternalFileDrop(e);
      if (!isAsset && !external) return;
      // 预览态：吞掉默认行为，避免浏览器直接打开图片；松手时再提示切回源码
      if (_isPreviewingSameDoc(ctx)) { e.preventDefault(); return; }
      if (!_canInsertInto(ctx)) return;
      e.preventDefault();
      e.dataTransfer.dropEffect = 'copy';
      el.classList.add('img-drop-over');
    });
    el.addEventListener('dragleave', (e) => {
      if (e.relatedTarget && el.contains(e.relatedTarget)) return;
      el.classList.remove('img-drop-over');
    });
    el.addEventListener('drop', (e) => {
      el.classList.remove('img-drop-over');
      if (!e.dataTransfer) return;
      const isAsset = [...(e.dataTransfer.types || [])].includes('application/x-asset-file');
      const external = typeof _isExternalFileDrop === 'function' && _isExternalFileDrop(e);
      if (!isAsset && !external) return;
      if (_isPreviewingSameDoc(ctx)) {
        e.preventDefault();
        e.stopPropagation();
        showToast('请切换回源码编辑后再插入图片', true);
        return;
      }
      if (!_canInsertInto(ctx)) return;
      e.preventDefault();
      e.stopPropagation();
      if (isAsset) {
        let paths = [];
        try {
          paths = JSON.parse(e.dataTransfer.getData('application/x-asset-file')
                             || e.dataTransfer.getData('text/plain') || '[]');
        } catch (_) { paths = []; }
        if (Array.isArray(paths) && paths.length) _insertAssetImages(ctx, paths);
        else showToast('仅支持插入图片文件', true);
        return;
      }
      _insertImagesFromFiles(ctx, [...(e.dataTransfer.files || [])]);
    });
  });
} 



// 编辑区快捷键：撤销/重做 + 与工具条一致的格式化快捷键
// 修饰键判定：
//   Mac 平台（html.is-mac）：metaKey 即 Cmd，cmd 为主修饰键；Ctrl 键也作为兼容别名接受
//   Windows 平台（html.is-win）：metaKey 是 WinKey（Windows 键），**严禁**作为应用内
//     快捷键触发源——只有 ctrlKey 才是主修饰键。之前的 `mac = e.metaKey` 在 Win 上
//     会把 WinKey+B 也当成加粗快捷键，是严重 bug。
const _IS_MAC = document.documentElement.classList.contains('is-mac');
function _modKey(e) {
  if (_IS_MAC) return e.metaKey || e.ctrlKey;
  return e.ctrlKey;
}
function _docEditorKeydown(e) {
  const ta = e.currentTarget;
  const k = (e.key || '').toLowerCase();
  const mod = _modKey(e);
  if (mod && k === 'z' && !e.altKey) {
    e.preventDefault();
    if (e.shiftKey) _docRedo(); else _docUndo();
    return;
  }
  if (mod && k === 'y' && !e.shiftKey && !e.altKey) { e.preventDefault(); _docRedo(); return; }
  // 存盘快捷键：Mac ⌘S / Win Ctrl+S
  if (mod && k === 's' && !e.shiftKey && !e.altKey) {
    e.preventDefault();
    _mdApplyCmd('save');
    return;
  }
  // Markdown 格式化快捷键仅对 .md 生效；JSON/LRC/TXT 只保留保存与撤销/重做。
  if (_isMarkdownDoc(_docEdit)) {
    // 格式化快捷键：Ctrl/⌘ + B/I/U/E/T 统一双端兼容
    if (mod && !e.altKey && !e.shiftKey && k === 'b') { e.preventDefault(); _mdApplyCmd('bold'); return; }
    if (mod && !e.altKey && !e.shiftKey && k === 'i') { e.preventDefault(); _mdApplyCmd('italic'); return; }
    if (mod && !e.altKey && !e.shiftKey && k === 'u') { e.preventDefault(); _mdApplyCmd('underline'); return; }
    if (mod && e.shiftKey && !e.altKey && k === 'e') { e.preventDefault(); _mdApplyCmd('strike'); return; }
    if (mod && !e.altKey && !e.shiftKey && k === 't') { e.preventDefault(); _mdApplyCmd('table'); return; }
    if (mod && e.shiftKey && !e.altKey && k === 't') { e.preventDefault(); _mdApplyCmd('task'); return; }
    // 列表快捷键：Ctrl/⌘+Shift+L（无序）/ Ctrl/⌘+Shift+O（有序）
    // 刻意避开 U（已被 underline 占用），L=List、O=Ordered 语义清晰，
    // Mac 上 Cmd+Shift+L/O 均不触发 Safari 系统快捷键
    if (mod && e.shiftKey && !e.altKey && k === 'l') { e.preventDefault(); _mdApplyCmd('ul'); return; }
    if (mod && e.shiftKey && !e.altKey && k === 'o') { e.preventDefault(); _mdApplyCmd('ol'); return; }
    // 标题快捷键：Ctrl/⌘ + 1~6；Mac 下 Cmd+1 是 Safari 切换标签页，但 textarea 内不会触发
    if (mod && !e.altKey && k >= '1' && k <= '6') { e.preventDefault(); _mdApplyCmd('h' + k); return; }
    if (mod && !e.altKey && !e.shiftKey && k === '0') { e.preventDefault(); _mdApplyCmd('para'); return; }
    if (mod && e.altKey && !e.shiftKey && k === 's') { e.preventDefault(); _mdApplyCmd('hr'); return; }
  }
  // Tab 键插入 4 空格而非移焦
  if (e.key === 'Tab') {
    e.preventDefault();
    _histManualSnapshot();
    const s = ta.selectionStart, en = ta.selectionEnd;
    ta.value = ta.value.slice(0, s) + '    ' + ta.value.slice(en);
    ta.selectionStart = ta.selectionEnd = s + 4;
    _afterManualEdit(ta);
  }
}

// 进入编辑态：工具条 + 透明 textarea 叠加高亮层，展示 md/json 源码
// preserveHist：面板迁移（普通模式 ⇄ 协作模式）重开同一文件时保留撤销/重做历史，
// 否则清空。仅当历史栈确属该文件且末尾内容与重开内容一致时才保留（内容可能被
// 外部改写时不得沿用旧历史），因此模式切换时撤销按钮不会因重建编辑框变灰。
function _enterDocEdit(preserveHist) {
  if (!_docEdit) return;
  // 浏览 → 编辑属于同一文档的呈现载体切换：立即结束查找并还原高亮
  if (typeof window.findBarCloseOnModeSwitch === 'function') window.findBarCloseOnModeSwitch();
  _stopDocTts();
  const ctx = _docEdit.ctx;
  const content = _dvEl(ctx, 'content');
  if (!content) return;
  const editBtn = _dvEl(ctx, 'editBtn');
  const previewBtn = _dvEl(ctx, 'previewBtn');
  const isMd = _isMarkdownDoc(_docEdit);
  content.className = 'doc-editor-wrap';
  content.innerHTML =
    (isMd ? _MD_TOOLBAR_HTML : _PLAIN_TOOLBAR_HTML) +
    '<div class="hl-box">' +
    '<div class="doc-gutter" aria-hidden="true"><div class="doc-gutter-inner" id="docGutterInner"></div></div>' +
    '<pre class="hl-backdrop" aria-hidden="true"><code id="docEditorHl"></code></pre>' +
    '<textarea id="docEditor" class="doc-editor hl-input" spellcheck="false"></textarea></div>';
  // 工具条按钮 title 是硬写的 ⌘X 格式，刚注入 DOM 时还没被 fixShortcutHints 扫描过——
  // 立刻对新注入的子树执行一次替换，保证用户在编辑态看到的是当前平台符号
  if (typeof window.fixShortcutHints === 'function') window.fixShortcutHints(content);
  const ta = document.getElementById('docEditor');
  const hl = document.getElementById('docEditorHl');
  const histKey = _docEdit.sid + '::' + _docEdit.relPath;
  const keepHist = !!preserveHist && _docHist.key === histKey && _docHist.lastVal === _docEdit.rawMd;
  if (!keepHist) {
    _docHist.undo.length = 0;
    _docHist.redo.length = 0;
  }
  _docHist.key = histKey;
  _docHist.lastVal = _docEdit.rawMd;
  _docHist.lastCoalescable = false;
  _docHist.lastTime = 0;
  ta.value = _docEdit.rawMd;
  ta.readOnly = !!_docEdit.saving;
  _syncDocEditorHl();
  ta.addEventListener('input', (e) => {
    _syncDocEditorHl();
    _histOnInput(String(e.inputType || '').startsWith('insert'));
    _scheduleDirtyReport();   // 编辑框改动上报后端（内存未保存）
  });
  ta.addEventListener('scroll', () => {
    const pre = hl.parentElement;
    pre.scrollTop = ta.scrollTop;
    pre.scrollLeft = ta.scrollLeft;
    const gutter = document.getElementById('docGutterInner');
    if (gutter) gutter.parentElement.scrollTop = ta.scrollTop;
  });
  ta.addEventListener('keydown', _docEditorKeydown);
  document.getElementById('mdToolbar').addEventListener('click', (ev) => {
    ev.preventDefault();
    const btn = ev.target.closest('button[data-cmd]');
    if (btn && !btn.disabled) _mdApplyCmd(btn.dataset.cmd);
  });
  _docEdit.editing = true;   // 先置编辑态，_updateHistButtons 据此判定保存按钮是否可用
  _updateHistButtons();
  editBtn.textContent = '完成';
  editBtn.classList.add('primary');
  _dvEl(ctx, 'view').classList.add('doc-editing');
  // 源码编辑态不缩放正文（编辑框与高亮层须保持原样），按钮随之隐藏
  _applyDocZoom(ctx);
  _syncDocZoomVisibility(ctx);
  const cancelBtn = _dvEl(ctx, 'cancelBtn');
  if (cancelBtn) {
    cancelBtn.style.display = 'inline-flex';
    cancelBtn.disabled = false;
  }
  previewBtn.style.display = isMd ? 'inline-flex' : 'none';
  previewBtn.classList.remove('pressed');
  previewBtn.setAttribute('aria-pressed', 'false');
  // 普通资产通知后端进入编辑态；记忆文件不属于资产编辑体系。
  if (!_isMemoryDoc(_docEdit)) {
    fetch('/api/editor/editing', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ session_id: _docEdit.sid, editing: true })
    }).catch(() => {});
  }
  ta.focus();
  if (typeof window.findBarSetActiveWindow === 'function') window.findBarSetActiveWindow(ctx);
  window.scrollTo(0, 0);
}

// 当前面板所显示资产文档的所在目录（相对资产根）：文档内相对图片/链接按它解析，
// 符合 Markdown 通用约定，也与导入知识库时按文档目录找图的规则一致。
function _docBaseDir(ctx) {
  const v = (_assetView && (!ctx || _assetView.ctx === ctx)) ? _assetView : null;
  if (!v || !v.relPath || v.source === 'memory') return '';
  const i = v.relPath.lastIndexOf('/');
  return i >= 0 ? v.relPath.slice(0, i) : '';
}

// 用指定 md 源码渲染某面板的内容区（退出编辑态 / 外部变更刷新共用）
function _renderAssetContent(ctx, md) {
  _stopDocTts();
  const content = _dvEl(ctx, 'content');
  if (!content) return;
  content.className = 'doc-content';
  content.innerHTML = renderMarkdown(md || '', _docBaseDir(ctx));
  _decorateMarkdown(content);
  _resetDocPreview(ctx);
  const v = _dvEl(ctx, 'view');
  if (v) v.classList.remove('doc-editing');
  // 浏览态：按当前面板比例缩放正文（跨文档保持上次比例）
  _applyDocZoom(ctx);
  _syncDocZoomVisibility(ctx);
  // 外部内容变化（非模式切换）时保留查找查询并按当前索引重算高亮
  if (typeof window.findBarOnDocChanged === 'function') window.findBarOnDocChanged(ctx);
}

// 退出编辑态：用指定 md 源码重新渲染当前面板
function _renderDocMd(md) {
  const ctx = (_docEdit && _docEdit.ctx) || (_assetView && _assetView.ctx) || 'main';
  _renderAssetContent(ctx, md);
}

function _syncMemorySavingUi(doc, saving) {
  const cur = _docEdit;
  if (!_isMemoryDoc(cur) || cur.sid !== doc.sid) return;
  cur.saving = saving;
  const editBtn = _dvEl(cur.ctx, 'editBtn');
  if (editBtn) {
    editBtn.disabled = saving;
    editBtn.textContent = saving ? '保存中…' : (cur.editing ? '完成' : '编辑');
  }
  const ta = document.getElementById('docEditor');
  if (ta && cur.editing) ta.readOnly = saving;
  _updateHistButtons();
}

async function _commitMemoryDocEdit(doc, text) {
  if (doc.saving || _memorySaving.has(doc.sid)) throw new Error('正在保存，请勿重复提交');
  doc.rawMd = text;
  doc.saving = true;
  _memorySaving.add(doc.sid);
  _syncMemorySavingUi(doc, true);
  try {
    const resp = await fetch(_memoryApiPath(doc.sid), {
      method: 'PUT', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ content: text, mtime_ns: doc.mtimeNs }),
    });
    const data = await resp.json();
    if (!resp.ok || !data.ok) throw new Error(data.error || '保存失败');
    const finalText = data.content || '';
    const targets = [doc];
    if (_isMemoryDoc(_docEdit) && _docEdit.sid === doc.sid && _docEdit !== doc) {
      targets.push(_docEdit);
    }
    for (const target of targets) {
      target.rawMd = finalText;
      target.baseMd = finalText;
      target.mtimeNs = data.mtime_ns;
    }
    _memoryDrafts.delete(doc.sid);
    const cur = _docEdit;
    if (_isMemoryDoc(cur) && cur.sid === doc.sid) {
      if (cur.editing) {
        const ta = document.getElementById('docEditor');
        if (ta) {
          ta.value = finalText;
          _docHist.lastVal = finalText;
          _syncDocEditorHl();
        }
      } else {
        _renderAssetContent(cur.ctx, finalText);
      }
    }
    return { data, text: finalText };
  } catch (e) {
    // 即使用户已离开视图，失败稿也保留；下次打开可继续编辑，不静默丢稿。
    _memoryDrafts.set(doc.sid, text);
    if (_isMemoryDoc(_docEdit) && _docEdit.sid === doc.sid) _docEdit.rawMd = text;
    throw e;
  } finally {
    doc.saving = false;
    _memorySaving.delete(doc.sid);
    _syncMemorySavingUi(doc, false);
  }
}

async function _finishMemoryDocEdit() {
  const doc = _docEdit;
  if (!_isMemoryDoc(doc) || !doc.editing || doc.saving) return;
  const ta = document.getElementById('docEditor');
  doc.rawMd = ta ? ta.value : doc.rawMd;
  try {
    const r = await _commitDocEdit();
    if (_isMemoryDoc(_docEdit) && _docEdit.sid === doc.sid && _docEdit.editing) {
      _exitDocEditing(r.text);
    }
    showToast(r.data.formatted ? '已保存并整理会话记忆' : '已保存会话记忆');
  } catch (e) {
    showToast('保存失败：' + e.message, true);
  }
}

async function _saveMemoryDocEditFromToolbar() {
  const doc = _docEdit;
  if (!_isMemoryDoc(doc) || !doc.editing || doc.saving || !_isDocEditDirty()) return;
  try {
    const r = await _commitDocEdit();
    showToast(r.data.formatted ? '已保存并整理会话记忆' : '已保存会话记忆');
  } catch (e) {
    showToast('保存失败：' + e.message, true);
  }
}

// 提交编辑框内容到后端存档。不按 text === rawMd 本地短路：编辑过程中的每次改动
// 都已上报后端，「改了又改回原样」「LLM 写回与磁盘一致的内容」时后端仍残留未保存
// 标记，必须统一提交、由后端比对磁盘裁决（内容一致则不写盘但清标记，返回
// saved=false/unchanged=true）。成功后同步基线并清除本地星号（spec §3.8）。
async function _commitDocEdit() {
  if (_isMemoryDoc(_docEdit)) {
    const memoryDoc = _docEdit;
    const memoryTa = document.getElementById('docEditor');
    return _commitMemoryDocEdit(memoryDoc, memoryTa ? memoryTa.value : memoryDoc.rawMd);
  }
  const sid = _docEdit.sid;
  const relPath = _docEdit.relPath;
  const ta = document.getElementById('docEditor');
  const text = ta ? ta.value : _docEdit.rawMd;
  const resp = await fetch('/api/editor/save', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ session_id: sid, path: relPath, content: text })
  });
  const data = await resp.json();
  if (!resp.ok || !data.ok) throw new Error(data.error || '保存失败');
  if (_dirtyReportTimer) { clearTimeout(_dirtyReportTimer); _dirtyReportTimer = null; }
  _docEdit.rawMd = text;
  _docEdit.baseMd = text;
  clearDirty(sid, relPath);            // 清除未保存标记（文档/会话星号还原）
  _updateHistButtons();                // 已保存 → 工具条保存按钮置灰
  return { data, text };
}

// 退出编辑态并用 text 重新渲染（不请求后端）
function _exitDocEditing(text) {
  if (!_docEdit) return;
  // 编辑 → 浏览：立即结束查找并还原高亮
  if (typeof window.findBarCloseOnModeSwitch === 'function') window.findBarCloseOnModeSwitch();
  const ctx = _docEdit.ctx;
  const sid = _docEdit.sid;
  const editBtn = _dvEl(ctx, 'editBtn');
  _docEdit.editing = false;
  if (editBtn) {
    editBtn.disabled = false;
    editBtn.textContent = '编辑';
    editBtn.classList.remove('primary');
  }
  const cancelBtn = _dvEl(ctx, 'cancelBtn');
  if (cancelBtn) cancelBtn.style.display = 'none';
  _renderDocMd(text);
  _notifyEditingState(sid, false);
  if (typeof window.findBarSetActiveWindow === 'function') window.findBarSetActiveWindow(ctx);
  window.scrollTo(0, 0);
}

// 点击"完成"：存档到原文件（后端一并清除未保存标记），成功后退出编辑并重新渲染
async function _finishDocEdit() {
  if (!_docEdit || !_docEdit.editing) return;
  if (_isMemoryDoc(_docEdit)) return _finishMemoryDocEdit();
  const editBtn = _dvEl(_docEdit.ctx, 'editBtn');
  if (editBtn) { editBtn.disabled = true; editBtn.textContent = '保存中…'; }
  try {
    const r = await _commitDocEdit();
    _exitDocEditing(r.text);
    if (r.data.saved) showToast('已保存');   // 内容与磁盘一致时不弹保存提示
  } catch (e) {
    showToast('保存失败：' + e.message, true);
    if (editBtn) { editBtn.textContent = '完成'; editBtn.disabled = false; }
  }
}

// 工具条"保存"：存档当前编辑内容但不退出编辑态（spec §1.5）
async function _saveDocEditFromToolbar() {
  if (!_docEdit || !_docEdit.editing) return;
  if (_isMemoryDoc(_docEdit)) return _saveMemoryDocEditFromToolbar();
  if (!_isDocEditDirty()) return;   // 未改动/已保存：与置灰按钮一致，不发起无意义存档
  const btn = document.querySelector('#mdToolbar [data-cmd="save"]');
  if (btn) btn.disabled = true;
  try {
    const r = await _commitDocEdit();
    showToast(r.data.saved ? '已保存' : '内容已是最新');
  } catch (e) {
    showToast('保存失败：' + e.message, true);
  } finally {
    _updateHistButtons();   // 保存成功后置灰；失败仍脏则保持可用
  }
}

// 顶部"取消"：未改动则直接退出；已改动先确认，确认后丢弃编辑内容并退出，
// 同时清除该文件与所在会话的未保存星号（spec §1.5 / §3.8）
async function _cancelDocEdit() {
  if (!_docEdit || !_docEdit.editing || _docEdit.saving) return;
  const sid = _docEdit.sid;
  const relPath = _docEdit.relPath;
  const ta = document.getElementById('docEditor');
  const cur = ta ? ta.value : _docEdit.rawMd;
  if (cur !== _docEdit.baseMd) {
    const go = await appConfirm(
      '当前被编辑的内容尚未保存，退出编辑将丢失这些修改。是否继续？',
      { okText: '丢弃并退出', danger: true });
    if (!go) return;
  }
  if (_dirtyReportTimer) { clearTimeout(_dirtyReportTimer); _dirtyReportTimer = null; }
  if (_isMemoryDoc(_docEdit)) _memoryDrafts.delete(sid);
  else _discardEditorDirty(sid, relPath);   // 丢弃后端未保存内容与本地星号
  _docEdit.rawMd = _docEdit.baseMd;
  _exitDocEditing(_docEdit.baseMd);    // 回到磁盘基线内容
}

// 通知后端编辑态变化
function _notifyEditingState(sid, editing) {
  if (_isMemoryDoc(_docEdit) && _docEdit.sid === sid) return;
  fetch('/api/editor/editing', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ session_id: sid, editing })
  }).catch(() => {});
}

// 编辑/完成按钮：主面板与编辑面板各一个，内部按面板上下文分发
function _bindDocEditBtn(ctx) {
  const btn = _dvEl(ctx, 'editBtn');
  if (!btn) return;
  btn.addEventListener('click', () => {
    if (!_docEdit || _docEdit.ctx !== ctx) return;
    if (_docEdit.editing) _finishDocEdit();
    else _enterDocEdit();
  });
}
_bindDocEditBtn('main');
_bindDocEditBtn('editor');

// 取消按钮：编辑态下放弃本次编辑（主面板与编辑面板各一个）
function _bindDocCancelBtn(ctx) {
  const btn = _dvEl(ctx, 'cancelBtn');
  if (!btn) return;
  btn.addEventListener('click', () => {
    if (!_docEdit || _docEdit.ctx !== ctx || !_docEdit.editing) return;
    _cancelDocEdit();
  });
}
_bindDocCancelBtn('main');
_bindDocCancelBtn('editor');

// ===== 预览切换：编辑框 ↔ 渲染后的 markdown =====
function _setDocPreview(on) {
  const ctx = _docEdit ? _docEdit.ctx : 'main';
  // 源码 ↔ 预览属于同一文档的呈现载体切换：立即结束查找并还原高亮
  if (typeof window.findBarCloseOnModeSwitch === 'function') window.findBarCloseOnModeSwitch();
  const wrap = _dvEl(ctx, 'content');
  const previewBtn = _dvEl(ctx, 'previewBtn');
  if (on) {
    const ta = document.getElementById('docEditor');
    // 预览展示编辑框中的当前内容（含未保存改动）
    const md = ta ? ta.value : (_docEdit ? _docEdit.rawMd : '');
    wrap.classList.add('previewing');
    let pv = document.getElementById('docPreviewPane');
    if (!pv) {
      pv = document.createElement('div');
      pv.id = 'docPreviewPane';
      pv.className = 'doc-content doc-preview-pane';
      pv.tabIndex = -1;   // 可聚焦：预览态编辑框隐藏后焦点不丢，⌘P/Ctrl+P 可再切回源码
      wrap.appendChild(pv);
    }
    pv.innerHTML = renderMarkdown(md, _docBaseDir(ctx));
    _decorateMarkdown(pv);
    try { pv.focus({ preventScroll: true }); } catch (e) { pv.focus(); }
    previewBtn.classList.add('pressed');
    previewBtn.setAttribute('aria-pressed', 'true');
  } else {
    wrap.classList.remove('previewing');
    previewBtn.classList.remove('pressed');
    previewBtn.setAttribute('aria-pressed', 'false');
    // 回到源码编辑态：焦点还给编辑框，便于继续键入
    const ta = document.getElementById('docEditor');
    // 预览期间高亮层 display:none，滚动条宽度测不到；重新显示后立即重测并对齐两层
    if (ta) { _syncDocEditorHl(); ta.focus(); }
  }
  // 预览态显示缩放按钮并只缩放预览面板；退回源码编辑态时按钮重新隐藏
  _applyDocZoom(ctx);
  _syncDocZoomVisibility(ctx);
  _updateDocZoomButtons(ctx);
  if (typeof window.findBarSetActiveWindow === 'function') window.findBarSetActiveWindow(ctx);
}

// 退出编辑/关闭文档时清理预览状态并隐藏按钮
function _resetDocPreview(ctx) {
  const wrap = _dvEl(ctx, 'content');
  const previewBtn = _dvEl(ctx, 'previewBtn');
  if (wrap) wrap.classList.remove('previewing');
  if (previewBtn) {
    previewBtn.classList.remove('pressed');
    previewBtn.setAttribute('aria-pressed', 'false');
    previewBtn.style.display = 'none';
  }
  const pv = document.getElementById('docPreviewPane');
  if (pv) pv.remove();
  // 预览按钮隐藏后缩放按钮回到常显（退出编辑态/关闭文档均走这里）
  _syncDocZoomVisibility(ctx);
}

// 切换指定面板的预览态（按钮点击与 ⌘P / Ctrl+P 快捷键共用）
function _toggleDocPreview(ctx) {
  if (!_docEdit || _docEdit.ctx !== ctx || !_docEdit.editing || !_isMarkdownDoc(_docEdit)) return;
  const btn = _dvEl(ctx, 'previewBtn');
  if (!btn) return;
  _setDocPreview(!btn.classList.contains('pressed'));
}

function _bindDocPreviewBtn(ctx) {
  const btn = _dvEl(ctx, 'previewBtn');
  if (!btn) return;
  btn.addEventListener('click', () => { _toggleDocPreview(ctx); });
}
_bindDocPreviewBtn('main');
_bindDocPreviewBtn('editor');

// 预览快捷键：macOS ⌘P / Windows·Linux Ctrl+P，在编辑面板内切换源码 ↔ 渲染预览。
// 挂在外层文档容器而非 textarea：预览态编辑框被隐藏（display:none）会丢失焦点，
// 若只绑 textarea，切到预览后无法再用同一快捷键切回。仅在编辑态生效。
// 浏览器下 preventDefault 阻止打印对话框；封装层无该菜单绑定，且 WebView2 在非调试
// 模式的 AreBrowserAcceleratorKeysEnabled=False（pywebview 默认），按键直达页面。
function _docPreviewKeydown(e, ctx) {
  if (!_docEdit || !_docEdit.editing || _docEdit.ctx !== ctx || !_isMarkdownDoc(_docEdit)) return;
  const k = (e.key || '').toLowerCase();
  if (!_modKey(e) || e.shiftKey || e.altKey || k !== 'p') return;
  e.preventDefault();
  _toggleDocPreview(ctx);
}
['main', 'editor'].forEach(ctx => {
  const view = _dvEl(ctx, 'view');
  if (view) view.addEventListener('keydown', (e) => _docPreviewKeydown(e, ctx));
});

// ===== 文档浏览缩放：只缩放正文，等价浏览器页面缩放（25%~500%，步进 10%） =====
// 上下限取值与 Chrome 页面缩放一致；比例按面板上下文（主面板/编辑面板）独立维护，
// 仅本次运行有效，不做持久化（重启回 100%）。
const DOC_ZOOM_MIN = 25;
const DOC_ZOOM_MAX = 500;
const DOC_ZOOM_STEP = 10;
const _docZoom = { main: 100, editor: 100 };

function _docZoomPct(ctx) { return _docZoom[ctx] || 100; }

// 当前面板是否处于源码编辑态
function _docZoomEditing(ctx) {
  return !!(_docEdit && _docEdit.ctx === ctx && _docEdit.editing);
}

// 按当前显示状态应用比例：
//  - 浏览态：缩放内容容器自身（正文文字/图片/表格/Mermaid 一并缩放）
//  - 编辑中预览：只缩放预览面板，编辑框、高亮层与工具条保持原样
//  - 源码编辑态：不缩放
function _applyDocZoom(ctx) {
  const content = _dvEl(ctx, 'content');
  if (!content) return;
  const pct = _docZoomPct(ctx);
  // 预览面板全局唯一，且只属于当前正在编辑的面板；不属于本面板时不触碰
  const pvAll = document.getElementById('docPreviewPane');
  const pv = (pvAll && content.contains(pvAll)) ? pvAll : null;
  if (_docZoomEditing(ctx)) {
    content.style.zoom = '';
    content.style.setProperty('--doc-zoom', '1');
    if (pv) {
      const previewing = content.classList.contains('previewing');
      pv.style.zoom = previewing ? pct + '%' : '';
    }
    return;
  }
  content.style.zoom = pct === 100 ? '' : pct + '%';
  // 正文阅读宽度按比例反比收窄（见 app.css 的 max-width），避免放大后横向溢出
  content.style.setProperty('--doc-zoom', String(pct / 100));
  if (pv) pv.style.zoom = '';
}

// 编辑态隐藏缩放按钮；编辑中预览态重新显示（此时缩放只作用于预览面板）
function _syncDocZoomVisibility(ctx) {
  const content = _dvEl(ctx, 'content');
  const editing = _docZoomEditing(ctx);
  const previewing = editing && content && content.classList.contains('previewing');
  const show = !editing || !!previewing;
  ['zoomOut', 'zoomReset', 'zoomIn'].forEach(key => {
    const btn = _dvEl(ctx, key);
    if (btn) btn.style.display = show ? '' : 'none';
  });
  _syncDocTtsButton(ctx);
}

// 朗读入口容器：浏览态为正文区，编辑预览态为预览面板；源码编辑态返回 null
function _docTtsTarget(ctx) {
  const content = _dvEl(ctx, 'content');
  if (!content) return null;
  if (_docEdit && _docEdit.ctx === ctx && _docEdit.editing) {
    if (!content.classList.contains('previewing')) return null;
    return document.getElementById('docPreviewPane');
  }
  return content;
}

// 「阅读」按钮：显隐与缩放按钮一致，图片/音视频等无可读文字的文档不显示
function _syncDocTtsButton(ctx) {
  const btn = _dvEl(ctx, 'ttsBtn');
  if (!btn) return;
  const content = _dvEl(ctx, 'content');
  const editing = _docZoomEditing(ctx);
  const previewing = editing && content && content.classList.contains('previewing');
  const show = !editing || !!previewing;
  const target = _docTtsTarget(ctx);
  const hasText = !!(target && (target.textContent || '').trim());
  if (!show || !hasText) {
    if (window.ttsIsDocumentSpeaking && window.ttsIsDocumentSpeaking(btn) &&
        window.ttsStopAll) {
      window.ttsStopAll();
    }
    btn.style.display = 'none';
    btn.classList.remove('pressed');
    btn.setAttribute('aria-pressed', 'false');
    btn.title = '阅读';
    return;
  }
  btn.style.display = '';
  if (!(window.ttsIsDocumentSpeaking && window.ttsIsDocumentSpeaking(btn))) {
    btn.classList.remove('pressed');
    btn.setAttribute('aria-pressed', 'false');
    btn.title = '阅读';
  }
}

// 关闭/切换文档、进入源码编辑、文档重新渲染时统一停止朗读
function _stopDocTts() {
  if (window.ttsStopAll) window.ttsStopAll();
}

function _bindDocTtsButton(ctx) {
  const btn = _dvEl(ctx, 'ttsBtn');
  if (!btn) return;
  btn.addEventListener('click', () => {
    const target = _docTtsTarget(ctx);
    if (!target || !window.ttsToggleDocument) return;
    window.ttsToggleDocument(btn, target);
  });
}
_bindDocTtsButton('main');
_bindDocTtsButton('editor');

// 刷新按钮可用态与 title（title 兼作当前比例回显）
function _updateDocZoomButtons(ctx) {
  const pct = _docZoomPct(ctx);
  const dec = _dvEl(ctx, 'zoomOut');
  const reset = _dvEl(ctx, 'zoomReset');
  const inc = _dvEl(ctx, 'zoomIn');
  if (dec) {
    dec.disabled = pct <= DOC_ZOOM_MIN;
    dec.title = '缩小 10%（当前 ' + pct + '%，最小 ' + DOC_ZOOM_MIN + '%）';
  }
  if (reset) {
    reset.disabled = pct === 100;
    reset.title = '恢复 100%（当前 ' + pct + '%）';
  }
  if (inc) {
    inc.disabled = pct >= DOC_ZOOM_MAX;
    inc.title = '放大 10%（当前 ' + pct + '%，最大 ' + DOC_ZOOM_MAX + '%）';
  }
}

// 设置比例：钳制到 [25, 500] 后应用（不重渲染、不请求后端）
function _setDocZoom(ctx, pct) {
  _docZoom[ctx] = Math.min(DOC_ZOOM_MAX, Math.max(DOC_ZOOM_MIN, Math.round(pct)));
  _applyDocZoom(ctx);
  _updateDocZoomButtons(ctx);
}

function _bindDocZoomButtons(ctx) {
  const dec = _dvEl(ctx, 'zoomOut');
  const reset = _dvEl(ctx, 'zoomReset');
  const inc = _dvEl(ctx, 'zoomIn');
  if (dec) dec.addEventListener('click', () => _setDocZoom(ctx, _docZoomPct(ctx) - DOC_ZOOM_STEP));
  if (reset) reset.addEventListener('click', () => _setDocZoom(ctx, 100));
  if (inc) inc.addEventListener('click', () => _setDocZoom(ctx, _docZoomPct(ctx) + DOC_ZOOM_STEP));
  _updateDocZoomButtons(ctx);
}
_bindDocZoomButtons('main');
_bindDocZoomButtons('editor');

// 打开文档查看页：.md 显示原文；.doc/.docx/.pdf 显示转换后的分页内容（知识库文件，固定在主面板）
async function openDocView(name, fromSource) {
  if (!name) return;
  _stopDocTts();
  // 主面板正显示资产文件时，知识库文件将其替换：通知后端清除「当前打开文件」
  // （未保存内容保留），避免 LLM 工具仍拿到已被知识库页替换掉的资产文件。
  const replacedSid = (_assetView && _assetView.ctx === 'main') ? _assetView.sid : null;
  _resetMainDocView();   // 关掉主面板中已打开的资产文件（编辑面板不受影响）
  if (replacedSid) {
    try {
      await fetch('/api/editor/close', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ session_id: replacedSid })
      });
    } catch (e) { /* 关闭通知失败不阻塞显示 */ }
  }
  const qa = document.getElementById('qaView');
  const dv = document.getElementById('docView');
  const content = document.getElementById('docContent');
  document.getElementById('docTitle').textContent = name + ' - 知识库';
  if (typeof setActiveDocHighlight === 'function') setActiveDocHighlight(name);
  content.innerHTML = '<div class="doc-loading">正在加载…</div>';
  qa.hidden = true;
  dv.hidden = false;
  window.scrollTo(0, 0);
  if (typeof window.findBarSetActiveWindow === 'function') window.findBarSetActiveWindow('main');
  // 加载态同样按主面板比例呈现（加载失败时也不回落到 100%）
  _applyDocZoom('main');
  _syncDocZoomVisibility('main');
  try {
    // fromSource：召回文档名是 .doc/.docx/.pdf 转换分页后入向量库的 source md，
    // 直接到 SOURCE_DIR 查找；列表双击的原始文件仍走 Raw
    const resp = await fetch('/api/raw_file/content?name=' + encodeURIComponent(name) +
                             (fromSource ? '&src=1' : ''));
    const data = await resp.json();
    if (!resp.ok || data.error) {
      content.innerHTML = '<div class="doc-error">' +
        escapeHtml(data.error || '加载失败') + '</div>';
      return;
    }
    if (data.empty) {
      content.innerHTML = '<div class="doc-error">该文件尚未建立索引（无转换内容），' +
        '请在编辑模式下选中后点击「重建」。</div>';
      return;
    }
    content.innerHTML = renderMarkdown(data.md);
    _decorateMarkdown(content);
    // 知识库文件浏览沿用主面板比例
    _applyDocZoom('main');
    _syncDocZoomVisibility('main');
    _updateDocZoomButtons('main');
  } catch (e) {
    content.innerHTML = '<div class="doc-error">加载失败：' + escapeHtml(e.message) + '</div>';
  }
}

// 会话记忆复用主文档查看器，但不注册为资产文件，也不启动资产编辑轮询。
async function openSessionMemoryView(sid) {
  if (!sid || sid === '__nosession__') return;
  if (typeof window.findBarClose === 'function') window.findBarClose();
  const replacedSid = (_assetView && _assetView.ctx === 'main'
    && _assetView.source !== 'memory') ? _assetView.sid : null;
  _resetMainDocView();
  if (replacedSid) {
    fetch('/api/editor/close', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ session_id: replacedSid })
    }).catch(() => {});
  }
  const view = document.getElementById('docView');
  const content = document.getElementById('docContent');
  const seq = ++_memoryOpenSeq;
  document.getElementById('docTitle').textContent = '会话记忆.md - 会话记忆';
  content.className = 'doc-content';
  content.innerHTML = '<div class="doc-loading">正在加载…</div>';
  document.getElementById('qaView').hidden = true;
  document.getElementById('settingsView').hidden = true;
  document.getElementById('aboutView').hidden = true;
  document.getElementById('logView').hidden = true;
  view.hidden = false;
  if (typeof setActiveDocHighlight === 'function') setActiveDocHighlight('');
  if (typeof window.findBarSetActiveWindow === 'function') window.findBarSetActiveWindow('main');
  try {
    const resp = await fetch(_memoryApiPath(sid));
    const data = await resp.json();
    if (seq !== _memoryOpenSeq) return;
    if (!resp.ok || !data.ok) throw new Error(data.error || '加载失败');
    const saved = data.content || '';
    const draft = _memoryDrafts.get(sid);
    const saving = _memorySaving.has(sid);
    _assetView = { ctx: 'main', sid, relPath: `${sid}.md`, source: 'memory' };
    _docEdit = {
      ctx: 'main', sid, relPath: `${sid}.md`, source: 'memory',
      rawMd: draft !== undefined ? draft : saved, baseMd: saved,
      mtimeNs: data.mtime_ns, editing: false, saving,
    };
    _renderAssetContent('main', _docEdit.rawMd);
    const editBtn = document.getElementById('btnDocEdit');
    editBtn.style.display = '';
    editBtn.classList.remove('primary');
    editBtn.disabled = saving;
    editBtn.textContent = saving ? '保存中…' : '编辑';
    editBtn.title = '编辑会话记忆 Markdown 源码';
    if (draft !== undefined && draft !== saved && !saving) _enterDocEdit();
    _applyDocZoom('main');
    _syncDocZoomVisibility('main');
    _updateDocZoomButtons('main');
  } catch (e) {
    if (seq === _memoryOpenSeq) {
      content.innerHTML = '<div class="doc-error">加载失败：' + escapeHtml(e.message) + '</div>';
    }
  }
}

function onSessionMemoryCleared(sid, mtimeNs) {
  _memoryDrafts.delete(sid);
  if (!_isMemoryDoc(_docEdit) || _docEdit.sid !== sid || _docEdit.saving) return;
  _docEdit.rawMd = '';
  _docEdit.baseMd = '';
  _docEdit.mtimeNs = mtimeNs;
  if (_docEdit.editing) _exitDocEditing('');
  else _renderAssetContent('main', '');
}

// 在主面板打开临时文本内容（外部附件/引用卡片的预览）：替换聊天页，返回按钮复用 btnDocBack。
// 与 openDocView 的差别：内容来自前端内存（无后端接口），也不做左侧列表高亮。
function openTextDocView(name, md, opts) {
  if (!name) return;
  _stopDocTts();
  const replacedSid = (_assetView && _assetView.ctx === 'main'
    && _assetView.source !== 'memory') ? _assetView.sid : null;
  _resetMainDocView();   // 主面板正显示资产文件时直接替换（未保存内容保留）
  if (replacedSid) {
    try {
      fetch('/api/editor/close', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ session_id: replacedSid })
      }).catch(() => {});
    } catch (e) { /* 忽略 */ }
  }
  document.getElementById('docTitle').textContent = name + ' - 外部';
  if (typeof setActiveDocHighlight === 'function') setActiveDocHighlight('');
  const content = document.getElementById('docContent');
  content.className = 'doc-content';
  content.innerHTML = renderMarkdown(md || '');
  // 外部临时附件（尤其是 .txt）支持另存到本地：显示下载按钮
  if (opts && opts.downloadUrl) {
    const bar = document.createElement('div');
    bar.className = 'doc-ext-bar';
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'btn-back';
    btn.textContent = '下载文件';
    btn.addEventListener('click', () => {
      if (typeof window.downloadMediaUrl === 'function') {
        window.downloadMediaUrl(opts.downloadUrl, name);
      } else {
        const a = document.createElement('a');
        a.href = opts.downloadUrl;
        a.download = name;
        document.body.appendChild(a);
        a.click();
        a.remove();
      }
    });
    bar.appendChild(btn);
    content.insertBefore(bar, content.firstChild);
  }
  _decorateMarkdown(content);
  _applyDocZoom('main');
  _syncDocZoomVisibility('main');
  _updateDocZoomButtons('main');
  document.getElementById('qaView').hidden = true;
  document.getElementById('docView').hidden = false;
  window.scrollTo(0, 0);
  if (typeof window.findBarSetActiveWindow === 'function') window.findBarSetActiveWindow('main');
}

// 关闭资产文档面板：未保存内容保留在内存/后端（spec §3.4），不询问放弃
// skipFlush：文件已被删除/会话将被删除时置位——不再回报编辑框内容（后端已清或会话将销毁）。
// 同时通知后端清除该会话的「当前打开文件」记录（未保存内容保留）：面板关闭后
// LLM 的 get_current_asset_file 不应再拿到该文件（尤其是切换会话场景）。
async function _closeAssetPanel(ctx, skipFlush) {
  const isMemory = !!(_assetView && _assetView.ctx === ctx && _assetView.source === 'memory');
  const sid = (_assetView && _assetView.ctx === ctx && _assetView.sid)
    || (ctx === 'main' ? (_mainPanelFile && _mainPanelFile.sid)
                       : (_editorPanelFile && _editorPanelFile.sid));
  if (isMemory) {
    if (_isMemoryDoc(_docEdit)) _stashMemoryDraft(_docEdit);
    _resetMainDocView(true);
    document.getElementById('docView').hidden = true;
    document.getElementById('qaView').hidden = false;
    if (typeof setActiveDocHighlight === 'function') setActiveDocHighlight('');
    window.scrollTo(0, 0);
    return;
  }
  if (!skipFlush) _flushDirtyReport();   // 关闭前上报编辑框最新内容
  if (sid) {
    try {
      await fetch('/api/editor/close', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ session_id: sid })
      });
    } catch (e) { /* 关闭通知失败不阻塞界面 */ }
  }
  if (ctx === 'editor') {
    _resetEditorDocView(skipFlush);
  } else {
    _resetMainDocView(skipFlush);
    document.getElementById('docView').hidden = true;
    document.getElementById('qaView').hidden = false;
    if (typeof setActiveDocHighlight === 'function') setActiveDocHighlight('');
  }
  window.scrollTo(0, 0);
}

// 会话切换/新建/删除前调用：关闭全部已打开的资产文件面板（主面板 + 独立编辑面板），
// 并通知后端清除旧会话的「当前打开文件」。跳过 flush 仅用于会话将被删除的场景
//（资产目录随会话删除，编辑框内容无需再回报）。
async function closeOpenAssetPanels(skipFlush) {
  if (typeof _editorPanelFile !== 'undefined' && _editorPanelFile
      && typeof _closeAssetPanel === 'function') {
    await _closeAssetPanel('editor', skipFlush);
  }
  if (typeof _mainPanelFile !== 'undefined' && (_mainPanelFile
      || (_assetView && _assetView.ctx === 'main' && _assetView.source === 'memory'))
      && typeof _closeAssetPanel === 'function') {
    await _closeAssetPanel('main', skipFlush);
  }
}

// 知识库文件被删除后，若主面板正在浏览该文件（或其派生产物），自动关闭文档回到聊天页。
// 与删除资产文件时自动关闭文档的行为保持一致。
function _escapeRe(s) {
  return String(s).replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}

function _kbNameMatchesDeleted(title, names) {
  return names.some(n => {
    if (!n) return false;
    if (title === n) return true;           // .md 原名
    const dot = n.lastIndexOf('.');
    if (dot <= 0) return false;
    const stem = n.slice(0, dot);
    const ext = n.slice(dot + 1).toLowerCase();
    if (ext === 'txt') return title === stem + '_txt.md';
    if (ext === 'doc' || ext === 'docx' || ext === 'pdf') {
      const paged = new RegExp('^' + _escapeRe(stem) + '_' + _escapeRe(ext) + '_page_\\d+\\.md$');
      const legacy = new RegExp('^' + _escapeRe(stem) + '_page_\\d+\\.md$');
      return paged.test(title) || legacy.test(title);
    }
    return false;
  });
}

// 返回是否关闭了文档
function closeDocViewIfDeleted(names) {
  const dv = document.getElementById('docView');
  if (!dv || dv.hidden || !names || !names.length) return false;
  const rawTitle = document.getElementById('docTitle').textContent || '';
  const suffixRe = /\s*-\s*知识库\s*$/;
  if (!suffixRe.test(rawTitle)) return false;   // 只处理知识库文档，资产/外部预览不介入
  const title = rawTitle.replace(suffixRe, '').trim();
  if (!title || !_kbNameMatchesDeleted(title, names)) return false;
  if (typeof window.findBarClose === 'function') window.findBarClose();
  _closeAssetPanel('main');
  return true;
}

// 双击资产文件 → 打开内容：按模式（或显式 ctx）选择主面板 / 独立编辑面板
async function openAssetDocView(relPath, opts = {}) {
  if (!relPath) return;
  const sid = opts.sid || currentSessionId;
  if (!sid) return;
  const ctx = opts.ctx || (_visualEditMode ? 'editor' : 'main');
  // 打开另一个文件（或同一文件重新打开）：结束旧查找会话并移除高亮
  if (typeof window.findBarClose === 'function') window.findBarClose();
  if (ctx === 'editor') { _resetEditorDocView(); showEditorPanel(); }
  else _resetMainDocView();
  const view = _dvEl(ctx, 'view');
  const content = _dvEl(ctx, 'content');
  if (!view || !content) return;
  const title = _dvEl(ctx, 'title');
  if (title) title.textContent = relPath;
  if (ctx === 'main') {
    if (typeof setActiveDocHighlight === 'function') setActiveDocHighlight('');
    document.getElementById('qaView').hidden = true;
  }
  content.className = 'doc-content';
  content.innerHTML = '<div class="doc-loading">正在加载…</div>';
  view.hidden = false;
  window.scrollTo(0, 0);
  if (typeof window.findBarSetActiveWindow === 'function') window.findBarSetActiveWindow(ctx);
  try {
    const resp = await fetch(`/api/assets/${encodeURIComponent(sid)}/content?path=${encodeURIComponent(relPath)}`);
    const data = await resp.json();
    if (!resp.ok || !data.ok) {
      content.innerHTML = '<div class="doc-error">' + escapeHtml(data.error || '加载失败') + '</div>';
      return;
    }
    // 资产文件夹（附件卡片双击打开）：只读拼接展示全部文件内容，
    // 不注册编辑态、无编辑按钮，也不登记为后端「当前打开文件」
    if (data.type === 'dir') {
      const list = data.files || [];
      const md = list.length
        ? list.map(f => '#### ' + f.name + '\n\n' + (f.md || '')).join('\n\n---\n\n')
        : '（空文件夹）';
      _renderAssetContent(ctx, md);
      return;
    }
    // 无扩展名文件：类型未知，不允许预览/编辑，给出提示后关闭查看页
    const fname = data.name || relPath.split('/').pop() || '';
    const dot = fname.lastIndexOf('.');
    if (dot <= 0 || dot === fname.length - 1) {
      content.innerHTML = '<div class="doc-error">无扩展名文件类型未知，无法预览或编辑。'
        + '<br>请在资产面板右键「重命名」为带扩展名的文件名后再打开。</div>';
      return;
    }
    // 注册为后端“当前打开文件”（按会话隔离），并取回内存中的未保存内容
    let dirty = null;
    try {
      const or = await fetch('/api/editor/open', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ session_id: sid, path: relPath, editing: false })
      });
      const oj = await or.json();
      if (oj && oj.ok && oj.dirty) dirty = oj.content;
    } catch (e) { /* 注册失败不阻塞显示 */ }
    // 未保存内容优先显示（关闭/切换/迁移后内容不丢失）
    const md = (dirty !== null && dirty !== undefined) ? dirty : (data.md || '');
    // 先登记当前文件再渲染：_renderAssetContent 依赖 _assetView.relPath 推出
    // md 所在目录（baseDir），供图片引用按「md 同级目录」解析。若先渲染后登记，
    // 首次打开时 baseDir 为空（或仍是上一个文件的目录），图片会解析到资产根而
    // 显示为破图，需重新渲染（如编辑→完成）才恢复正常。
    _assetView = { ctx, sid, relPath };
    _renderAssetContent(ctx, md);
    // 资产中的 .md / .json / .lrc / .txt 提供就地编辑；非 md 文本使用简化工具条且无预览。
    if (/\.(md|json|lrc|txt)$/i.test(relPath)) {
      const hasUnsaved = (dirty !== null && dirty !== undefined);
      // baseMd 取磁盘内容（已提交基线），rawMd 取实际显示内容（有未保存内容时为未保存内容）。
      // 二者分开，保证重开含未保存内容的文件后「直接返回」仍被判定为未保存，不被误清除。
      _docEdit = { ctx, sid, relPath, rawMd: md, baseMd: (data.md || ''), editing: false };
      const eb = _dvEl(ctx, 'editBtn');
      if (eb) {
        eb.style.display = ''; eb.textContent = '编辑'; eb.classList.remove('primary'); eb.disabled = false;
        eb.title = _isMarkdownDoc(_docEdit)
          ? '编辑 Markdown 源码'
          : (_isLrcDoc(_docEdit) ? '编辑 LRC 源码'
             : (/\.txt$/i.test(_docEdit.relPath) ? '编辑纯文本' : '编辑 JSON 源码'));
      }
      if (hasUnsaved) {
        markDirty(sid, relPath, md);
        // 该文件有未保存内容：直接进入编辑态，省去用户手动点"编辑"按钮
        _enterDocEdit(opts.preserveHist);
      }
    }
    // 非可编辑文本（或本次未进入编辑态）：按当前面板比例应用缩放并恢复按钮常显
    _applyDocZoom(ctx);
    _syncDocZoomVisibility(ctx);
    onAssetOpened(sid, ctx, relPath);
  } catch (e) {
    content.innerHTML = '<div class="doc-error">加载失败：' + escapeHtml(e.message) + '</div>';
  }
}

// 非编辑态下文件被外部/LLM 修改 → 重新拉取磁盘内容刷新显示
async function _reloadAssetContent(sid, relPath) {
  if (!_assetView || _assetView.sid !== sid || _assetView.relPath !== relPath) return;
  try {
    const r = await fetch(`/api/assets/${encodeURIComponent(sid)}/content?path=${encodeURIComponent(relPath)}`);
    const j = await r.json();
    if (!r.ok || !j.ok) return;
    const md = j.md || '';
    if (_docEdit && _docEdit.sid === sid && _docEdit.relPath === relPath) { _docEdit.rawMd = md; _docEdit.baseMd = md; }
    _renderAssetContent(_assetView.ctx, md);
  } catch (e) { /* 忽略 */ }
}

// 处理一次轮询结果：被删除关闭 / LLM 编辑态写入待刷新（pending）与外部变更（spec §1.7 / §2.5）
function applyEditorPoll(p, sid) {
  // 当前打开的文件（或其所在目录）被删除（用户菜单删除或 LLM 删除）：关闭对应面板
  const cl = p.closed;
  if (cl && cl.path && _assetView && _assetView.sid === sid) {
    const rp = _assetView.relPath || '';
    const dir = String(cl.path).replace(/\/+$/, '');
    const hit = (rp === cl.path) || (cl.is_dir && (rp === dir || rp.startsWith(dir + '/')));
    if (hit) {
      // 清除该文件（或目录下所有文件）的本地未保存镜像，避免残留星号/内存泄漏
      if (typeof purgeDeletedDirty === 'function') purgeDeletedDirty(sid, cl.path, !!cl.is_dir);
      _closeAssetPanel(_assetView.ctx, true);
      return;
    }
  }
  // 当前打开文件被 LLM 重命名：同步更新面板标题与内存中的路径引用
  if (p.current && p.current.path && _assetView && _assetView.sid === sid
      && _assetView.relPath !== p.current.path) {
    const newPath = p.current.path;
    _assetView.relPath = newPath;
    if (_docEdit && _docEdit.sid === sid) _docEdit.relPath = newPath;
    const title = _dvEl(_assetView.ctx, 'title');
    if (title) title.textContent = newPath;
  }
  const pend = p.pending;
  if (pend && typeof pend.content === 'string' && pend.path) {
    markDirty(sid, pend.path, pend.content);
    if (_docEdit && _docEdit.sid === sid && _docEdit.relPath === pend.path) {
      _docEdit.rawMd = pend.content;
      // 非编辑态：LLM 的写入已落盘，基线同步更新（不产生未保存）；
      // 编辑态：仅写内存未落盘，基线保持磁盘内容不变，从而正确标记未保存。
      if (!_docEdit.editing) _docEdit.baseMd = pend.content;
      if (_docEdit.editing) {
        const ta = document.getElementById('docEditor');
        if (ta) {
          // LLM 对内存内容的修改前先入撤销栈，使工具条「撤销」/⌘Z 可回退本次改动
          // （此前直接清空历史，导致修改后撤销按钮一直置灰，spec §3.8）
          if (ta.value !== pend.content) {
            _histPush(ta.value);
            _docHist.lastVal = pend.content;
            _docHist.lastCoalescable = false;
            _docHist.lastTime = Date.now();
          }
          ta.value = pend.content;
          _syncDocEditorHl();
          _updateHistButtons();
        }
        const pv = document.getElementById('docPreviewPane');
        if (pv) {
          pv.innerHTML = renderMarkdown(pend.content, _docBaseDir(_docEdit ? _docEdit.ctx : ''));
          _decorateMarkdown(pv);
          if (typeof window.findBarOnDocChanged === 'function' && _docEdit) {
            window.findBarOnDocChanged(_docEdit.ctx);
          }
        }
      }
    }
    // 非编辑态下同步渲染（编辑态保持编辑框，不重渲染）
    const editing = !!(_docEdit && _docEdit.editing);
    if (!editing && _assetView && _assetView.sid === sid && _assetView.relPath === pend.path) {
      _renderAssetContent(_assetView.ctx, pend.content);
    }
  }
  // LLM 通过 save_current_edit_file / save_asset_file 存档后：后端已清未保存标记，
  // 但编辑框内容与磁盘基线此时已一致，需同步本地基线，避免「取消」误判为有未保存
  // 改动、或撤销回到该内容时被误标未保存。仅在无本地未保存镜像且在途上报已清空时同步。
  if (_docEdit && p.current && p.current.path === _docEdit.relPath
      && p.current.editing === true && p.current.dirty === false) {
    const ta = document.getElementById('docEditor');
    const localDirty = typeof dirtyPathsOfSession === 'function'
      && dirtyPathsOfSession(sid).has(_docEdit.relPath);
    if (ta && !localDirty && !_dirtyReportTimer && ta.value !== _docEdit.baseMd) {
      _docEdit.rawMd = ta.value;
      _docEdit.baseMd = ta.value;
      _updateHistButtons();   // 已落盘：保存按钮置灰
    }
  }
  const ext = p.external;
  if (ext && ext.changed && !ext.editing) {
    _reloadAssetContent(sid, ext.path);
  }
}

// 主面板返回（知识库文件 / 普通模式下的资产文件）
document.getElementById('btnDocBack').addEventListener('click', () => _closeAssetPanel('main'));
// 编辑面板返回（可视化编辑模式下的资产文件）
document.getElementById('btnEditorBack').addEventListener('click', () => _closeAssetPanel('editor'));
// 日志页返回：把日志列表窗口重新还原为聊天窗口
document.getElementById('btnLogBack').addEventListener('click', () => {
  document.getElementById('logView').hidden = true;
  document.getElementById('qaView').hidden = false;
  window.scrollTo(0, 0);
});
// 设置页返回：回到聊天页面
document.getElementById('btnSettingsBack').addEventListener('click', () => {
  hideSettingsView();
});

// 双击检索结果中的召回文档名 → 打开文档内容查看页
document.getElementById('chatList').addEventListener('dblclick', (e) => {
  const item = e.target.closest('.doc-item[data-doc-name]');
  if (!item) return;
  const name = item.dataset.docName;
  // 召回文档名是转换分页后的 source md，直接在 SOURCE_DIR 查找
  if (name) openDocView(name, true);
});

// 编辑态「添加图片」选择器与两个编辑内容容器的图片拖拽：元素在加载时已存在，绑定一次即可
_bindDocImageDragDrop();
(function () {
  const input = document.getElementById('docImageInput');
  if (!input) return;
  input.addEventListener('change', (e) => {
    const files = [...(e.target.files || [])];
    e.target.value = '';
    if (!files.length || !_docEdit || !_docEdit.editing) return;
    _insertImagesFromFiles(_docEdit.ctx, files);
  });
})();

