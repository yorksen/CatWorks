// ===== 附件作为问答上下文 =====
// 两类附件：
//   attachedFiles 知识库内 Raw 文件名（左侧列表拖入，走索引文档读取）；
//   externalDocs  浏览器本地文件 [{name,text}]（按钮选择/外部拖入，仅解析为文本，不入库不建索引）
let attachedFiles = [];
let externalDocs = [];
let refDocs = [];   // 引用型附件 [{name, orig, size?}]——只按名引用此前发送过的文件，发送时不重复携带内容
// 解析中占位附件 [{taskId, name, size, pct, done, xhr}]：灰字 + 底部进度条，
// 计入附件总数与按名去重；点 × 立即移除并后台取消后端任务
let parsingDocs = [];
window.hasParsingAttach = function () { return parsingDocs.length > 0; };
const extTextCache = {};   // name -> {text, size}：外部文件文本的页面级缓存（发送/移除后仍可双击查看）
// 单次问答可携带的附件总数上限（文档与图片合计）
const MAX_ATTACH = 20;
// 图片资产/参考图扩展名（与后端 imggen.image_io.IMAGE_INPUT_SUFFIXES 保持一致）
const IMAGE_EXT_RE = /\.(png|jpg|jpeg|webp|gif|bmp)$/i;
// 音频/视频扩展名（与后端 sources/media/media_io.py 保持一致）
const AUDIO_EXT_RE = /\.(mp3|wav|m4a|aac)$/i;
const VIDEO_EXT_RE = /\.(mp4|m4v|webm)$/i;
const MEDIA_EXT_RE = /\.(mp3|wav|m4a|aac|mp4|m4v|webm)$/i;
function isImageName(name) { return IMAGE_EXT_RE.test(name || ''); }
function isAudioName(name) { return AUDIO_EXT_RE.test(name || ''); }
function isVideoName(name) { return VIDEO_EXT_RE.test(name || ''); }
function isMediaName(name) { return MEDIA_EXT_RE.test(name || ''); }
function mediaKindOf(name) {
  if (isAudioName(name)) return 'audio';
  if (isVideoName(name)) return 'video';
  return '';
}
function fileTypeIcon(name) {
  if (typeof treeIconSvg !== 'function') return '📄';
  if (IMAGE_EXT_RE.test(name || '')) return treeIconSvg('image', '#94a3b8');
  if (isVideoName(name)) return treeIconSvg('video', '#94a3b8');
  if (isAudioName(name)) return treeIconSvg('audio', '#94a3b8');
  return treeIconSvg('file', '#94a3b8');
}
function fmtSize(b) {
  if (typeof b !== 'number' || !isFinite(b) || b < 0) return '';
  if (b < 1024) return b + ' B';
  if (b < 1024 * 1024) return (b / 1024).toFixed(1) + ' KB';
  return (b / 1024 / 1024).toFixed(1) + ' MB';
}
// kind: 'in' 知识库内文件（蓝色卡片）；'ext' 外部临时文件（绿色卡片）；
//       'asset' 资产文件；'asset-folder' 资产文件夹（橙色卡片）；
//       'ref' 引用（紫色卡片，只按名引用此前发送过的文件，不重复传入内容）
// orig: kind='ref' 时的原始来源（in/ext/asset/asset-folder），供双击打开与拖拽判断
const _REF_ORIG_LABEL = { 'in': '知识库文件', 'ext': '临时附件', 'asset': '资产文件', 'asset-folder': '资产文件夹' };
// 附件来源中文名（chip 元信息与历史附件标注共用）：
// kind='ref' 时取原始来源 orig，其余直接按 kind 映射，保证「来源」始终显式可见
const _KIND_SRC_LABEL = { 'in': '知识库文件', 'ext': '临时附件', 'asset': '资产文件', 'asset-folder': '资产文件夹' };
function attSourceLabel(kind, orig) {
  return kind === 'ref' ? (_REF_ORIG_LABEL[orig] || '文件') : (_KIND_SRC_LABEL[kind] || '文件');
}
// 附件来源标注（「知识库文件《a.md》、临时附件《b.pdf》」），供对话历史与会话恢复共用：
// 历史里写明来源，模型在后续轮次被间接指代（如「该文档」）时才知道该用哪一类读取/统计工具。
function attSourceList(attachments) {
  return (attachments || []).filter(a => a && a.name)
    .map(a => attSourceLabel(a.kind, a.orig) + '《' + a.name + '》').join('、');
}
function attSourceHint(attachments) {
  const s = attSourceList(attachments);
  return s ? '（本条消息附件：' + s + '）' : '';
}
// 条目唯一标识：落盘 key（内容哈希）优先，兼容无 key 条目退回文件名
// ——同名不同内容的外部文件因此可以在同一会话中共存
function _attIdent(it) { return (it && it.key) || it.name; }

function chipHtml(name, removable, kind, size, orig, key) {
  const extCls = kind === 'ext' ? ' attach-chip ext' : kind === 'ref' ? ' attach-chip ref'
    : (kind === 'asset' || kind === 'asset-folder' ? ' attach-chip asset' : '');
  const xFn = kind === 'ref' ? 'removeRef(this)'
    : (kind === 'ext' || kind === 'asset' || kind === 'asset-folder' ? 'removeExternal(this)' : 'removeAttached(this)');
  const icon = kind === 'ref' ? treeIconSvg('link', '#94a3b8')
    : (kind === 'asset-folder' ? treeIconSvg('folder', '#94a3b8') : fileTypeIcon(name));
  // 显示时只取基名（路径放入 data-name，供删除/匹配使用）
  const display = name.split('/').pop() || name;
  // 同名不同父目录的资产（如 A/report.md 与 B/report.md）：元信息行补显所属目录以便区分
  const slash = name.lastIndexOf('/');
  const parent = (slash > 0 && kind !== 'in') ? name.slice(0, slash) : '';
  // 元信息行统一以「来源」开头（知识库文件/临时附件/资产文件/资产文件夹），
  // 不再只显示扩展名——否则用户与模型都难以判断该附件来自哪里
  const typeLabel = isMediaName(name) && (kind === 'ext' || kind === 'asset')
    ? (kind === 'ext' ? '临时' : '资产') + (mediaKindOf(name) === 'audio' ? '音频' : '视频')
    : attSourceLabel(kind, orig);
  const sizeStr = kind === 'ref' ? '' : fmtSize(size);
  const meta = (parent ? parent + ' · ' : '') + typeLabel + (sizeStr ? ' · ' + sizeStr : '');
  const tips = kind === 'ref' ? '（引用此前发送的文件，不重复传入内容；双击查看/播放）'
    : kind === 'in' ? '（知识库文件，随本条消息注入正文）'
    : kind === 'ext' ? (isMediaName(name)
        ? '（临时媒体，不会入库；双击播放）' : '（临时附件，不会入库）')
    : kind === 'asset' ? (isMediaName(name)
        ? '（资产媒体，作为上下文；双击播放）' : '（资产文件，作为上下文）')
    : kind === 'asset-folder' ? '（资产文件夹，内含所有文件作为上下文）' : '';
  return '<span class="attach-chip' + extCls + '" draggable="true" data-name="' + escapeHtml(name) + '"' +
    (kind === 'ref' ? ' data-orig="' + escapeHtml(orig || 'ext') + '"' : '') +
    ((kind === 'ext' || kind === 'ref') && key ? ' data-key="' + escapeHtml(key) + '"' : '') +
    ' title="' + escapeHtml(name) + tips + '">' +
    '<span class="aic-icon">' + icon + '</span>' +
    '<span class="aic-text">' +
      '<span class="aic-name">' + escapeHtml(display) + '</span>' +
      '<span class="aic-meta">' + escapeHtml(meta) + '</span>' +
    '</span>' +
    (removable ? '<button class="aic-x" type="button" onclick="' + xFn + '" title="移除">×</button>' : '') +
    '</span>';
}
// 解析中占位 chip：复用 ext 卡片结构，追加 parsing 态（灰字 + 底部直线进度条）
function parsingChipHtml(d) {
  const display = d.name.split('/').pop() || d.name;
  const meta = '临时附件' + (d.size ? ' · ' + fmtSize(d.size) : '');
  return '<span class="attach-chip ext parsing" data-task-id="' + escapeHtml(d.taskId) + '"' +
    ' data-name="' + escapeHtml(d.name) + '"' +
    ' title="' + escapeHtml(d.name) + '（正在上传解析，点 × 可取消）">' +
    '<span class="aic-icon">' + fileTypeIcon(d.name) + '</span>' +
    '<span class="aic-text">' +
      '<span class="aic-name">' + escapeHtml(display) + '</span>' +
      '<span class="aic-meta">' + escapeHtml(meta) + '</span>' +
      '<span class="aic-prog"><i style="width:' + (d.pct || 0) + '%"></i></span>' +
    '</span>' +
    '<button class="aic-x" type="button" onclick="removeParsing(this)" title="移除">×</button>' +
    '</span>';
}
function renderAttachedChips() {
  const box = document.getElementById('attachChips');
  const html = attachedFiles.map(n => chipHtml(n, true, 'in', rawFileSizes[n]))
    .concat(externalDocs.map(d => chipHtml(d.name, true, d.kind || 'ext', d.size, null, d.key)))
    .concat(refDocs.map(r => chipHtml(r.name, true, 'ref', r.size, r.orig, r.key)))
    .concat(parsingDocs.map(d => parsingChipHtml(d))).join('');
  box.innerHTML = html;
}
// 占位 chip 计入附件总数（防止解析中突破上限）
function _attTotal() { return attachedFiles.length + externalDocs.length + refDocs.length + parsingDocs.length; }
// 加入引用型附件（气泡卡片重新拖入时调用）。
// 身份模型：去重/互斥只在「同一来源身份」内生效——
//   知识库引用（orig='in'，无 key）按文件名与 attachedFiles 冲突；
//   ext/asset 引用按 key‖名 与 externalDocs/refDocs 冲突。
// 不同来源即使同名也允许共存（如知识库文件 + 同名外部文件，是两份不同文档）。
function addRef(items) {
  let added = 0;
  (items || []).forEach(it => {
    if (!it || !it.name) return;
    if (_attTotal() >= MAX_ATTACH) return;
    const orig = it.orig || 'ext';
    const ident = _attIdent(it);
    if (refDocs.some(r => (r.orig || 'ext') === orig && _attIdent(r) === ident)) return;
    // 同一身份的完整附件已在 → 引用冗余；判断仅限同一来源（资产按相对路径、外部按 key‖名）
    const isAssetOrig = orig === 'asset' || orig === 'asset-folder';
    if (externalDocs.some(d => {
      const dAsset = d.kind === 'asset' || d.kind === 'asset-folder';
      if (isAssetOrig !== dAsset) return false;
      return _attIdent(d) === ident;
    })) return;
    if (orig === 'in' && attachedFiles.includes(it.name)) return; // 知识库完整附件已在，引用冗余
    refDocs.push({ name: it.name, orig: orig, size: it.size, key: it.key });
    added++;
  });
  if (added) renderAttachedChips();
}
function removeRef(btn) {
  const chip = btn.closest('.attach-chip');
  const name = chip ? chip.getAttribute('data-name') || chip.querySelector('.aic-name').textContent : '';
  const key = chip ? chip.getAttribute('data-key') || '' : '';
  const orig = chip ? (chip.getAttribute('data-orig') || 'ext') : 'ext';
  // 同 (orig, key‖名) 才删除：同名不同来源（如知识库引用 + 外部引用）互不连带
  refDocs = refDocs.filter(r => !((r.orig || 'ext') === orig && _attIdent(r) === (key || name)));
  renderAttachedChips();
}
function addAttached(names) {
  let added = 0;
  names.forEach(n => {
    if (n && rawFiles.includes(n) && !attachedFiles.includes(n)
        // 仅与无 key 的旧路径「外部临时附件」（ext，非资产）互斥；
        // 资产文件（kind asset/asset-folder，按相对路径识别）与带 key 外部文件是其他来源，允许共存
        && !externalDocs.some(d => !d.key && d.kind !== 'asset' && d.kind !== 'asset-folder' && d.name === n)
        && _attTotal() < MAX_ATTACH) {
      // 同名知识库引用升级为完整附件（仅 orig='in' 的引用）；不同来源的同名引用保留
      refDocs = refDocs.filter(r => !((r.orig || 'ext') === 'in' && r.name === n));
      attachedFiles.push(n);
      added++;
    }
  });
  if (added) renderAttachedChips();
}
function removeAttached(btn) {
  const chip = btn.closest('.attach-chip');
  const name = chip ? chip.getAttribute('data-name') || chip.querySelector('.aic-name').textContent : '';
  attachedFiles = attachedFiles.filter(n => n !== name);
  renderAttachedChips();
}
function removeExternal(btn) {
  const chip = btn.closest('.attach-chip');
  const name = chip ? chip.getAttribute('data-name') || chip.querySelector('.aic-name').textContent : '';
  const key = chip ? chip.getAttribute('data-key') || '' : '';
  // 移除前把文本存入缓存：发送后/移除后仍可双击查看与重新引用
  const doc = externalDocs.find(d => _attIdent(d) === (key || name));
  if (doc && doc.text) extTextCache[doc.key || doc.name] = { text: doc.text, size: doc.size };
  externalDocs = externalDocs.filter(d => _attIdent(d) !== (key || name));
  renderAttachedChips();
  // 外部临时附件（仅 ext 芯片带 key；资产芯片无 key、不属临时目录）移除后通知后端：
  // 无历史消息引用该 key 时删除 SessionFiles 落盘文件释放空间；被历史气泡引用则保留
  if (key && chip && chip.classList.contains('ext') && currentSessionId) {
    fetch('/api/session_ext_file/unlink', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ sid: currentSessionId, key })
    }).catch(() => {});
  }
}

// 外部本地文件：逐文件上传到 /api/context/parse（task_id 必填的流式 NDJSON）解析为文本
// （md/txt 直读，doc/docx 复用 word_to_md、pdf 复用 pdf_to_md 逻辑，产物仅存临时目录），
// 返回文本随问答发送，绝不落 Raw、不建索引。
// 每个文件先渲染占位 chip（灰字+进度条），再各自独立上传解析，逐文件推进进度：
// 上传占总进度 30%（XHR upload.onprogress），解析占 70%（后端 A~F 检查点上报）。
async function parseContextFiles(fileList) {
  const files = [...fileList].filter(f => /\.(md|txt|doc|docx|pdf|json)$/i.test(f.name)
    || isImageName(f.name) || isMediaName(f.name));
  if (!files.length) {
    showToast('没有可用的文件（仅支持 .md/.txt/.doc/.docx/.pdf/.json、图片与音频/视频）', true);
    return;
  }
  let started = 0;
  for (const f of files) {
    // 解析中按文件名去重：同一文件解析中再次拖入不产生第二个 chip
    if (parsingDocs.some(d => d.name === f.name)) {
      showToast(`「${f.name}」正在解析中，请勿重复添加`, true);
      continue;
    }
    if (_attTotal() >= MAX_ATTACH) { showToast('上下文附件已达上限（20个）', true); break; }
    _startContextParse(f);
    started++;
  }
  if (started > 1) showToast(`开始上传解析 ${started} 个文件…`);
}

// 单个文件的上传+解析任务：占位 chip 立即渲染，随后 XHR 流式推进
function _startContextParse(file) {
  const taskId = 'p' + Date.now().toString(36) + Math.random().toString(36).slice(2, 9);
  const doc = { taskId, name: file.name, size: file.size, pct: 0, done: false, xhr: null };
  parsingDocs.push(doc);
  renderAttachedChips();
  _syncParsingUi();
  const fd = new FormData();
  fd.append('files', file);
  fd.append('task_id', taskId);
  // 「上传解析」开关状态：后端据此切换轻量/富解析档位
  fd.append('enhance', window._docParseEnhanced ? 'true' : 'false');
  // 会话上下文：后端把解析文本落盘到会话临时目录（跨启动可回读）
  if (currentSessionId) fd.append('session_id', currentSessionId);
  const xhr = new XMLHttpRequest();
  doc.xhr = xhr;
  xhr.open('POST', '/api/context/parse');
  // 上传阶段：进度 = loaded/total × 30%
  xhr.upload.onprogress = e => {
    if (!e.lengthComputable || doc.done) return;
    doc.pct = Math.min(30, Math.round(e.loaded / e.total * 30));
    _updateParsingChip(doc);
  };
  // 流式读取 NDJSON 响应（解析阶段进度/结果/中止/错误逐行到达）
  let readLen = 0;
  const drain = () => {
    const text = xhr.responseText || '';
    const chunk = text.slice(readLen);
    readLen = text.length;
    chunk.split('\n').forEach(line => {
      line = line.trim();
      if (line) _handleParseEvent(doc, line);
    });
  };
  xhr.onprogress = drain;
  xhr.onload = () => {
    drain();
    if (doc.done) return;
    if (xhr.status !== 200) {
      let msg = 'HTTP ' + xhr.status;
      try { const j = JSON.parse(xhr.responseText); if (j && j.error) msg = j.error; } catch (_) {}
      _failContextParse(doc, msg);
    } else {
      _failContextParse(doc, '连接中断，未收到解析结果');
    }
  };
  xhr.onerror = () => { if (!doc.done) _failContextParse(doc, '网络错误'); };
  xhr.send(fd);
}

// 解析任务事件分发：一律按 task_id 匹配，已移除任务的迟到事件直接丢弃
function _handleParseEvent(doc, line) {
  let ev;
  try { ev = JSON.parse(line); } catch (_) { return; }
  if (!ev || ev.task_id !== doc.taskId) return;
  if (!parsingDocs.includes(doc)) return;  // 已取消：迟到事件丢弃
  if (ev.type === 'progress') {
    // 解析进度占 70%：总进度 = 30% + 解析进度 × 70%
    doc.pct = 30 + Math.round((ev.pct || 0) * 0.7);
    _updateParsingChip(doc);
  } else if (ev.type === 'result') {
    doc.done = true;
    _finishContextParse(doc, ev);
  } else if (ev.type === 'error') {
    doc.done = true;
    _failContextParse(doc, ev.error || '解析失败');
  } else if (ev.type === 'aborted') {
    doc.done = true;
    _removeParsingDoc(doc);  // 正常点 × 时已移除；此处兜底
  }
}

// 进度条就地更新（不整行重绘，避免输入区抖动）
function _updateParsingChip(doc) {
  const chip = document.querySelector('#attachChips .attach-chip.parsing[data-task-id="' + doc.taskId + '"]');
  if (!chip) return;
  const bar = chip.querySelector('.aic-prog i');
  if (bar) bar.style.width = doc.pct + '%';
}

// 解析成功：写入 externalDocs 与文本缓存，chip 转正常态
function _finishContextParse(doc, ev) {
  const d = (ev.docs || [])[0];
  const sk = (ev.skipped || [])[0];
  if (!d) {
    _removeParsingDoc(doc);
    showToast(`「${doc.name}」已跳过：${sk ? sk.reason : '未知原因'}`, true);
    return;
  }
  // 文本入页面级缓存（key 优先）：发送/移除后仍可双击查看与重新引用
  // 图片/音频/视频没有文本内容，不写文本缓存，双击走预览/播放
  if (!d.image && !d.media) extTextCache[d.key || d.name] = { text: d.text, size: doc.size };
  const ident = d.key || d.name;
  // 仅与已存在的外部临时附件去重（同 ext 来源）；资产附件按相对路径识别，互不影响
  if (externalDocs.some(x => x.kind !== 'asset' && x.kind !== 'asset-folder' && (x.key || x.name) === ident)) {
    _removeParsingDoc(doc);
    showToast(`「${doc.name}」与已添加的附件内容相同，未重复添加`, true);
    return;
  }
  // 带内容哈希 key 的外部附件与知识库同名文件是不同来源的独立文档，允许共存；
  // 仅无 key（无会话时的旧路径）保持与知识库附件按名互斥
  if (!d.key && attachedFiles.includes(d.name)) {
    _removeParsingDoc(doc);
    showToast(`「${doc.name}」与知识库附件同名，未重复添加`, true);
    return;
  }
  // 仅升级同身份的外部引用（orig='ext'）；知识库引用（in）与资产引用（asset*）不触碰
  refDocs = refDocs.filter(r => !((r.orig || 'ext') === 'ext' && (r.key || r.name) === ident));
  externalDocs.push({ name: d.name, text: d.text || '', kind: 'ext',
    size: doc.size, key: d.key, image: d.image === true, media: d.media || '' });
  _removeParsingDoc(doc);
  showToast(d.image ? `已添加参考图片「${d.name}」（可用于图生图）`
    : d.media ? `已添加${d.media === 'audio' ? '音频' : '视频'}「${d.name}」（可双击播放）`
    : `已添加临时附件「${d.name}」（仅作上下文，不会入库）`);
}

// 失败/跳过：自动移除占位 chip 并提示（不留残留灰态）
function _failContextParse(doc, msg) {
  _removeParsingDoc(doc);
  showToast(`「${doc.name}」解析失败：${msg}`, true);
}

function _removeParsingDoc(doc) {
  const i = parsingDocs.indexOf(doc);
  if (i >= 0) parsingDocs.splice(i, 1);
  renderAttachedChips();
  _syncParsingUi();
}

// 解析中计数变化时刷新发送按钮禁用态（app-core.js 的 updateAskBtn）
function _syncParsingUi() {
  if (typeof updateAskBtn === 'function') updateAskBtn();
}

// 点 × 移除占位 chip：UI 立即移除；停止解析、删除半成品等操作异步在后台进行
function removeParsing(btn) {
  const chip = btn.closest('.attach-chip');
  const taskId = chip ? chip.getAttribute('data-task-id') || '' : '';
  const doc = parsingDocs.find(d => d.taskId === taskId);
  if (!doc) return;
  _removeParsingDoc(doc);
  doc.done = true;
  try { doc.xhr && doc.xhr.abort(); } catch (_) {}
  fetch('/api/context/parse/cancel', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ task_id: taskId })
  }).catch(() => {});
}

// 切换/新建会话时取消全部解析中任务：解析结果落盘到发起时的会话临时目录，
// 若继续跟随到新会话，落盘 key 与当前 sid 不匹配，发送时会找不到参考图。
window.cancelAllParsing = function () {
  [...parsingDocs].forEach(d => {
    _removeParsingDoc(d);
    d.done = true;
    try { d.xhr && d.xhr.abort(); } catch (_) {}
    fetch('/api/context/parse/cancel', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ task_id: d.taskId })
    }).catch(() => {});
  });
};

// 上传附件按钮（＋菜单中的「附件」项）→ 隐藏 file input → 选择后解析
document.getElementById('attachUploadBtn').addEventListener('click', () => {
  document.getElementById('ctxFileInput').click();
});

// ＋ 按钮：弹出/收起菜单（附件 + 检索模式互斥勾选项）；点击菜单项、外部区域或 Esc 时收起
(function setupPlusMenu() {
  const btn = document.getElementById('plusMenuBtn');
  const menu = document.getElementById('plusMenu');
  if (!btn || !menu) return;
  const close = () => { menu.hidden = true; btn.classList.remove('open'); };
  btn.addEventListener('click', e => {
    e.stopPropagation();
    menu.hidden = !menu.hidden;
    btn.classList.toggle('open', !menu.hidden);
  });
  menu.addEventListener('click', e => {
    if (e.target.closest('.plus-menu-item')) close();
  });
  document.addEventListener('click', e => {
    if (!menu.hidden && !e.target.closest('#plusMenu') && e.target !== btn && !btn.contains(e.target)) close();
  });
  document.addEventListener('keydown', e => { if (e.key === 'Escape' && !menu.hidden) close(); });
})();
document.getElementById('ctxFileInput').addEventListener('change', async e => {
  if (e.target.files && e.target.files.length) await parseContextFiles(e.target.files);
  e.target.value = '';  // 清空，便于再次选择同一个文件
});

// 文件行开始拖拽：写入自定义 MIME（text/plain 兼容 Firefox）
document.getElementById('sbList').addEventListener('dragstart', e => {
  const item = e.target.closest('.sb-item');
  if (!item) return;
  const name = rawFiles[Number(item.dataset.i)];
  if (!name) return;
  e.dataTransfer.effectAllowed = 'copy';
  e.dataTransfer.setData('application/x-wiki-file', name);
  e.dataTransfer.setData('text/plain', name);
});

// 聊天输入框放置区：
//   内部拖拽（application/x-wiki-file，来自左侧文件列表）→ 加入知识库附件；
//   资产拖拽（application/x-asset-file，来自右侧资产列表）→ 取内容作为上下文；
//   重拖（application/x-attach-redrag，来自气泡/输入框中的附件卡片）→ 按名引用，不重复传内容；
//   外部文件（types 含 Files，来自浏览器/系统）→ 解析为临时文本附件，不入库
(function setupChatDrop() {
  const wrap = document.getElementById('chatInputWrap');
  const hint = wrap.querySelector('.chat-drop-hint');
  let depth = 0;
  const typesOf = e => Array.from(e.dataTransfer && e.dataTransfer.types || []);
  const isInternal = e => typesOf(e).includes('application/x-wiki-file');
  const isAsset = e => typesOf(e).includes('application/x-asset-file');
  const isRedrag = e => typesOf(e).includes('application/x-attach-redrag');
  // 侧边栏内部拖拽只带自定义 MIME 与 text/plain，不会含 Files，二者天然互斥
  const isExternal = e => !isInternal(e) && !isAsset(e) && !isRedrag(e) && typesOf(e).includes('Files');
  const readName = dt => dt.getData('application/x-wiki-file') || dt.getData('text/plain');
  const readAssetPaths = dt => {
    try { return JSON.parse(dt.getData('application/x-asset-file') || dt.getData('text/plain') || '[]'); }
    catch (_) { return []; }
  };
  const readRedragItems = dt => {
    try {
      const arr = JSON.parse(dt.getData('application/x-attach-redrag') || '[]');
      return Array.isArray(arr) ? arr.filter(x => x && x.name) : [];
    } catch (_) { return []; }
  };
  wrap.addEventListener('dragenter', e => {
    if (!isInternal(e) && !isExternal(e) && !isAsset(e) && !isRedrag(e)) return;
    e.preventDefault();
    depth++;
    if (isRedrag(e)) hint.textContent = '松开鼠标，引用该文件（不重复传入内容）';
    else if (isAsset(e)) hint.textContent = '松开鼠标，将资产文件/文件夹作为上下文';
    else hint.textContent = isExternal(e)
      ? '松开鼠标，解析为临时附件（不会入库）'
      : '松开鼠标，将文件添加为上下文';
    wrap.classList.add('file-over');
  });
  wrap.addEventListener('dragover', e => {
    if (!isInternal(e) && !isExternal(e) && !isAsset(e) && !isRedrag(e)) return;
    e.preventDefault();  // 必须阻止默认行为，drop 事件才会触发
    e.dataTransfer.dropEffect = 'copy';
  });
  wrap.addEventListener('dragleave', e => {
    if (!isInternal(e) && !isExternal(e) && !isAsset(e) && !isRedrag(e)) return;
    depth = Math.max(0, depth - 1);
    if (depth === 0) wrap.classList.remove('file-over');
  });
  wrap.addEventListener('drop', async e => {
    const internal = isInternal(e);
    const external = isExternal(e);
    const asset = isAsset(e);
    const redrag = isRedrag(e);
    if (!internal && !external && !asset && !redrag) return;
    e.preventDefault();
    e.stopPropagation();  // 阻止冒泡到 window 兜底与侧边栏上传逻辑
    depth = 0;
    wrap.classList.remove('file-over');
    if (internal) {
      addAttached([readName(e.dataTransfer)]);
      document.getElementById('query').focus();
    } else if (asset) {
      await dropAssetToChat(readAssetPaths(e.dataTransfer));
      document.getElementById('query').focus();
    } else if (redrag) {
      // 气泡/输入框中的卡片拖回输入框 → 转为按名引用（不重复插入内容）
      // key 必须透传：同名不同内容的外部文件靠 key 区分，丢 key 会导致
      // ① 第二份同名引用被按名去重拦截；② 引用芯片无 data-key，重启后无法磁盘回读
      addRef(readRedragItems(e.dataTransfer)
        .map(x => ({ name: x.name, orig: x.orig, size: x.size, key: x.key })));
      document.getElementById('query').focus();
    } else {
      const files = [...(e.dataTransfer.files || [])];
      if (files.length) await parseContextFiles(files);
    }
  });
})();

// 将资产文件/文件夹拖到聊天：获取内容后加入 externalDocs 作为上下文
async function dropAssetToChat(paths) {
  if (!paths.length || !currentSessionId) return;
  const sid = encodeURIComponent(currentSessionId);
  let added = 0;
  for (const p of paths) {
    try {
      const r = await fetch(`/api/assets/${sid}/content?path=${encodeURIComponent(p)}`);
      const j = await r.json();
      if (!j.ok) { showToast(j.error || '加载失败', true); continue; }
      if (j.type === 'dir') {
        // 文件夹：保存每个文件的独立内容，发送时展开为多个 external_doc 供 LLM 逐个处理。
        // 身份用完整相对路径 p（基名相同的嵌套文件夹也是不同对象）；芯片显示时 chipHtml 自动取基名
        const files = j.files || [];
        if (!files.length) { showToast(`文件夹「${p}」为空`, true); continue; }
        if (externalDocs.some(x => x.kind === 'asset-folder' && x.name === p)) continue;
        if (_attTotal() >= MAX_ATTACH) { showToast('上下文附件已达上限（20个）', true); break; }
        // 仅升级同路径的资产文件夹引用（orig='asset-folder'），不触碰同名其他来源引用
        refDocs = refDocs.filter(r => !((r.orig || 'ext') === 'asset-folder' && r.name === p));
        // 图片条目（type='image'）不参与文本大小统计，仅作为图生图参考图一并带入
        const totalSize = files.reduce((s, f) => s + ((f.type === 'image' || f.type === 'media') ? 0 : new Blob([f.md || '']).size), 0);
        externalDocs.push({ name: p, text: '', kind: 'asset-folder', files: files, size: totalSize });
        added++;
      } else if (j.type === 'media') {
        // 资产音频/视频：只登记路径供播放与引用，不发正文
        const name = p;
        if (externalDocs.some(x => x.kind === 'asset' && x.name === name)) continue;
        if (_attTotal() >= MAX_ATTACH) { showToast('上下文附件已达上限（20个）', true); break; }
        refDocs = refDocs.filter(r => !((r.orig || 'ext') === 'asset' && r.name === name));
        externalDocs.push({ name: name, text: '', kind: 'asset', size: j.size, media: j.media });
        added++;
      } else if (j.type === 'image') {
        // 资产图片：只登记路径作为参考图（不发正文），由 edit_image 在工具调用时读取
        const name = p;
        if (externalDocs.some(x => x.kind === 'asset' && x.name === name)) continue;
        if (_attTotal() >= MAX_ATTACH) { showToast('上下文附件已达上限（20个）', true); break; }
        refDocs = refDocs.filter(r => !((r.orig || 'ext') === 'asset' && r.name === name));
        externalDocs.push({ name: name, text: '', kind: 'asset', size: j.size, image: true });
        added++;
      } else {
        // 单个文件：保留资产相对路径（含子目录），供 LLM 调用 read_file 时定位
        const name = p;
        // 仅与同路径的资产文件附件去重；同名的知识库文件/带 key 外部临时文件是其他来源的独立文档，允许共存
        if (externalDocs.some(x => x.kind === 'asset' && x.name === name)) continue;
        if (_attTotal() >= MAX_ATTACH) { showToast('上下文附件已达上限（20个）', true); break; }
        // 仅升级同路径的资产文件引用（orig='asset'），不触碰同名其他来源引用
        refDocs = refDocs.filter(r => !((r.orig || 'ext') === 'asset' && r.name === name));
        externalDocs.push({ name: name, text: j.md || '', kind: 'asset', size: new Blob([j.md || '']).size });
        added++;
      }
    } catch (err) {
      showToast('读取资产文件失败：' + err.message, true);
    }
  }
  if (added) { renderAttachedChips(); showToast(`已添加 ${added} 个资产文件作为上下文`); }
}

// ===== 附件卡片的拖拽与双击（气泡内 .msg-attachs 与输入框 #attachChips 共用） =====

// 卡片可拖拽：写入「重新引用」MIME，拖回聊天输入框即转为按名引用（不重复插入内容）
function _attachChipDragStart(e) {
  const chip = e.target.closest('.attach-chip');
  if (!chip) return;
  const name = chip.getAttribute('data-name') || '';
  if (!name) return;
  let orig = 'in';
  if (chip.classList.contains('ref')) orig = chip.getAttribute('data-orig') || 'ext';
  else if (chip.classList.contains('asset-folder')) orig = 'asset-folder';
  else if (chip.classList.contains('asset')) orig = 'asset';
  else if (chip.classList.contains('ext')) orig = 'ext';
  e.dataTransfer.effectAllowed = 'copy';
  const dkey = chip.getAttribute('data-key') || '';
  e.dataTransfer.setData('application/x-attach-redrag', JSON.stringify([{ name: name, orig: orig, key: dkey }]));
  e.dataTransfer.setData('text/plain', name);
}
document.getElementById('chatList').addEventListener('dragstart', _attachChipDragStart);
document.getElementById('attachChips').addEventListener('dragstart', _attachChipDragStart);

// 从会话临时目录（SessionFiles）回读外部附件的完整正文；失败返回 null 由调用方决定回退。
// 内存里的 externalDocs.text 是发给大模型的上下文副本（按 CONTEXT_MAX_TEXT_CHARS
// 截断），只适合做兜底；浏览/预览必须用这里的落盘完整副本，否则长文档只显示前半段。
// key 为精确匹配；key 缺失（修复前的历史引用卡片）时由后端按 name 兜底：
// 唯一匹配正常返回，同名多份返回明确提示
// 外部临时附件的原文件下载地址（.txt/.md 等文本副本可直接另存到本地）
function sessionExtDownloadUrl(sid, key, name) {
  if (!sid || !key) return '';
  return '/api/session_ext_file?sid=' + encodeURIComponent(sid)
    + '&key=' + encodeURIComponent(key)
    + '&name=' + encodeURIComponent(name || key)
    + '&download=1';
}

async function readSessionExtFile(sid, key, name) {
  try {
    let url = '/api/session_ext_file?sid=' + encodeURIComponent(sid)
      + '&name=' + encodeURIComponent(name);
    if (key) url += '&key=' + encodeURIComponent(key);
    const resp = await fetch(url);
    const data = await resp.json();
    if (!resp.ok || !data.ok) return null;
    const ident = key || data.name || name;
    extTextCache[ident] = { text: data.text, size: new Blob([data.text]).size };
    return data.text;
  } catch (e) {
    return null;
  }
}

// 外部附件查看：把落盘 md 里的富解析图片相对引用（images/<子目录>/<文件>）
// 改写为会话临时图片回读路由。renderMarkdown 会把相对图片路径当作资产路径
// 解析到 /assets/<sid>/ 下，而富解析图片实际在 SessionFiles/<sid>/images/，
// 不改写会 404 破图。改写仅在查看层进行，extTextCache 与上下文文本保持原文。
function rewriteExtImageRefs(text, sid) {
  if (!text || !sid) return text;
  return String(text).replace(/\]\((images\/[^)\s]+)\)/g, (_m, rel) => {
    // 引用可能已按 URL 规范编码（空格→%20），先解码再整段编码，避免 % 二次编码
    try { rel = decodeURIComponent(rel); } catch (_e) { /* 原样 */ }
    return '](/api/session_ext_image?sid=' + encodeURIComponent(sid)
      + '&key=' + encodeURIComponent(rel) + '&v=' + Date.now() + ')';
  });
}

// 双击卡片打开内容：知识库→主面板文档视图；外部→主面板临时视图；
// 资产→等同资产面板打开（普通模式替换聊天页，交互模式走文件预览编辑窗口）
async function openAttachChipContent(chip) {
  if (!chip) return;
  const name = chip.getAttribute('data-name') || '';
  if (!name) return;
  let kind = 'in';
  if (chip.classList.contains('ref')) kind = chip.getAttribute('data-orig') || 'ext';
  else if (chip.classList.contains('asset-folder')) kind = 'asset-folder';
  else if (chip.classList.contains('asset')) kind = 'asset';
  else if (chip.classList.contains('ext')) kind = 'ext';
  // 图片卡片：资产图片直出静态地址，外部参考图走会话临时目录接口，统一交给图片预览面板
  if (isImageName(name) && (kind === 'asset' || kind === 'ext')) {
    if (!currentSessionId) { showToast('会话不存在，无法打开图片', true); return; }
    if (kind === 'asset') {
      const src = '/assets/' + encodeURIComponent(currentSessionId) + '/'
        + name.split('/').map(encodeURIComponent).join('/');
      window.openImageViewer(src, name);
      return;
    }
    const key = chip.getAttribute('data-key') || '';
    if (!key) { showToast('图片已不在会话临时目录，请重新拖入查看', true); return; }
    window.openImageViewer('/api/session_ext_image?sid=' + encodeURIComponent(currentSessionId)
      + '&key=' + encodeURIComponent(key), name);
    return;
  }
  if (kind === 'asset' || kind === 'asset-folder') {
    if (!currentSessionId) { showToast('会话不存在，无法打开资产文件', true); return; }
    if (isMediaName(name)) {
      const src = '/assets/' + encodeURIComponent(currentSessionId) + '/' +
        name.split('/').map(encodeURIComponent).join('/');
      window.openMediaViewer(src, name, src);
      return;
    }
    openAssetDocView(name);
    return;
  }
  if (kind === 'ext') {
    const key = chip.getAttribute('data-key') || '';
    const ident = key || name;
    if (isMediaName(name)) {
      if (!currentSessionId) { showToast('会话不存在，无法播放临时媒体', true); return; }
      if (!key) { showToast('该临时媒体没有可回读的文件标识，请重新添加', true); return; }
      const src = '/api/session_ext_media?sid=' + encodeURIComponent(currentSessionId) +
        '&key=' + encodeURIComponent(key);
      window.openMediaViewer(src, name, src + '&download=1');
      return;
    }
    // 优先回读会话目录里的完整落盘副本：内存 doc.text 是发给大模型的上下文副本
    // （按 CONTEXT_MAX_TEXT_CHARS 截断），直接拿来浏览只能看到前半段。
    // 回读失败（无落盘副本/会话已删）再退回内存，保证老数据仍可查看。
    if (currentSessionId) {
      const full = await readSessionExtFile(currentSessionId, key, name);
      if (full !== null) {
        openTextDocView(name, rewriteExtImageRefs(full, currentSessionId), {
          downloadUrl: sessionExtDownloadUrl(currentSessionId, key, name),
        });
        return;
      }
    }
    const doc = externalDocs.find(d => _attIdent(d) === ident);
    const cached = extTextCache[ident];
    const text = doc && typeof doc.text === 'string' && doc.text ? doc.text : (cached ? cached.text : null);
    if (!text) {
      // 内存已空（页面刷新/应用重启）：无落盘副本可回读，只能提示重新添加
      showToast('临时附件内容已不在内存，且无落盘副本可回读，请重新添加该文件查看', true);
      return;
    }
    openTextDocView(name, rewriteExtImageRefs(text, currentSessionId), {
      downloadUrl: sessionExtDownloadUrl(currentSessionId, key, name),
    });
    return;
  }
  openDocView(name);   // 知识库文件（气泡内引用同样按名打开）
}
document.getElementById('chatList').addEventListener('dblclick', e => {
  if (e.target.closest('.aic-x')) return;
  const chip = e.target.closest('.msg-attachs .attach-chip');
  if (chip) openAttachChipContent(chip);
});
document.getElementById('attachChips').addEventListener('dblclick', e => {
  if (e.target.closest('.aic-x')) return;
  const chip = e.target.closest('.attach-chip');
  if (chip) openAttachChipContent(chip);
});

