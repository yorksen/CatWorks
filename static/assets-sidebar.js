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
// ===== 右侧文件资产边栏 =====
let _assetsTree = [];
let _assetsRootName = '';  // 当前会话的资产目录名（根节点标题）
let _assetsRootExpanded = true;  // 根节点是否展开
let _assetsExpanded = new Set();  // 展开的目录路径集合
let _assetsSelected = new Set();  // 选中的文件/目录路径集合
let _assetsCtxPath = '';   // 右键菜单操作的路径
let _assetsCtxType = '';   // 右键菜单操作的类型（file/dir）
let _assetsCtxParent = ''; // 右键菜单操作的父目录路径

let _assetsChecksum = null;  // 当前资产目录 checksum，用于变更检测
let _assetsChecksumTimer = null;

// 供 doc-view 等模块给资产图片 URL 追加版本参数：图片被外部工具同名替换后
// checksum 会变化，URL 随之变化，避免 WebView 直接命中旧图缓存。
window.assetCacheVersion = function () { return _assetsChecksum || ''; };
let _assetsSearchQuery = '';     // 搜索关键词（保留通配符原文，空=未搜索）
let _assetsSearchMatches = [];   // 当前匹配结果 [{name, path}]

async function loadAssetsTree() {
  if (!currentSessionId) {
    document.getElementById('assetsTree').innerHTML = '';
    document.getElementById('assetsEmpty').style.display = '';
    _assetsChecksum = null;
    return;
  }
  try {
    const r = await fetch(`/api/assets/${encodeURIComponent(currentSessionId)}/tree`);
    const j = await r.json();
    if (j.ok) {
      _assetsTree = j.tree || [];
      _assetsRootName = j.root || '文件资产';
      // 树刷新后校正本地未保存状态：已被删除（用户或 LLM 触发）的文件不再标红
      if (typeof pruneDeletedDirty === 'function') pruneDeletedDirty(currentSessionId, _assetsTree);
      renderAssetsTree();
      // 树数据变化后同步刷新文件名搜索结果
      renderAssetsSearchResults();
      // 刷新时同步更新 checksum，避免刷新一次又触发一次
      pollAssetsChecksum(true);
    } else {
      document.getElementById('assetsTree').innerHTML = '';
      document.getElementById('assetsEmpty').style.display = '';
    }
  } catch (e) { console.error('加载资产失败', e); }
}

// 每 2 秒检查一次资产目录是否有变化，变了就自动刷新
async function pollAssetsChecksum(sync = false) {
  if (_assetsChecksumTimer) clearTimeout(_assetsChecksumTimer);
  if (!currentSessionId) {
    _assetsChecksumTimer = setTimeout(pollAssetsChecksum, 2000);
    return;
  }
  try {
    const r = await fetch(`/api/assets/${encodeURIComponent(currentSessionId)}/checksum`);
    const j = await r.json();
    if (j.ok) {
      if (sync) {
        _assetsChecksum = j.checksum;
      } else if (_assetsChecksum !== null && j.checksum !== _assetsChecksum) {
        // 有变化，刷新资产树（会重新拉 tree 接口，并更新 checksum）
        loadAssetsTree();
        return;
      } else if (_assetsChecksum === null) {
        _assetsChecksum = j.checksum;
      }
    }
  } catch (e) { /* 网络错误就跳过，等下一轮 */ }
  _assetsChecksumTimer = setTimeout(pollAssetsChecksum, 2000);
}

pollAssetsChecksum();

// 计算包含未保存文件的目录路径集合（用于将未保存文件的上层目录标红，spec §3.11）
// 对每个未保存文件路径，收集其所有祖先目录（含根目录，以空串表示）。
function dirtyDirsOfSession(sid) {
  const dirs = new Set();
  if (typeof dirtyPathsOfSession !== 'function') return dirs;
  for (const filePath of dirtyPathsOfSession(sid)) {
    let p = filePath;
    while (true) {
      const idx = p.lastIndexOf('/');
      if (idx <= 0) { dirs.add(''); break; }  // 根目录
      p = p.slice(0, idx);
      dirs.add(p);
    }
  }
  return dirs;
}

/* 资产树图标：内联 SVG，保证 macOS / Windows 渲染完全一致（不依赖 emoji 字体）。
   简化线条风格、按类型着色；文件夹区分展开 / 折叠两种形态。
   支持可选 secondColor 参数覆盖默认配色，供附件 chip 等复用（统一灰色）。 */
function treeIconSvg(kind, secondColor) {
  const FOLDER =
    '<path d="M3.5 18.5V7.5a2 2 0 0 1 2-2h3.6l1.8 2.6h7.2a2 2 0 0 1 2 2v7.9a2 2 0 0 1-2 2H5.5a2 2 0 0 1-2-2z"/>';
  const FOLDER_OPEN =
    '<path d="M3.5 18.5V7.5a2 2 0 0 1 2-2h3.6l1.8 2.6h5.6"/>' +
    '<path d="M3.5 18.5l2.5-7.3h13.3l-2.5 7.3z"/>';
  const IMAGE =
    '<rect x="3" y="4.5" width="18" height="15" rx="2"/>' +
    '<circle cx="8.6" cy="10" r="1.5"/>' +
    '<path d="M3.6 17.2l5.1-4 3.7 2.8 3-2.7 5 3.9"/>';
  const FILE =
    '<path d="M14 2.5H6.5a2 2 0 0 0-2 2v15a2 2 0 0 0 2 2h11a2 2 0 0 0 2-2V8z"/>' +
    '<path d="M14 2.5V8h5.5"/>';
  const LINK =
    '<path d="M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71"/>' +
    '<path d="M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71"/>';
  // 音频：音符；视频：胶片。与图片/文件图标同为灰色线条风格
  const AUDIO =
    '<path d="M9 18V6l10-2v12"/>' +
    '<circle cx="6" cy="18" r="3"/><circle cx="19" cy="16" r="3"/>';
  const VIDEO =
    '<rect x="3" y="5" width="18" height="14" rx="2"/>' +
    '<path d="M3 9h18M3 15h18M8 5v14M16 5v14"/>';
  // 无扩展名文件：带问号的折角文件，表示类型未知、不可预览
  const UNKNOWN =
    '<path d="M14 2.5H6.5a2 2 0 0 0-2 2v15a2 2 0 0 0 2 2h11a2 2 0 0 0 2-2V8z"/>' +
    '<path d="M14 2.5V8h5.5"/>' +
    '<path d="M9.5 11.5a2.5 2.5 0 1 1 3.5 2.3c-.8.4-1 .9-1 1.7"/>' +
    '<circle cx="12" cy="17.8" r="0.6" fill="currentColor" stroke="none"/>';
  const body = {
    folder: FOLDER, 'folder-open': FOLDER_OPEN, image: IMAGE,
    file: FILE, link: LINK, audio: AUDIO, video: VIDEO, unknown: UNKNOWN,
  }[kind] || FILE;
  const color = secondColor || ({
    folder: '#d9a33a', 'folder-open': '#d9a33a', image: '#22c55e',
    file: '#94a3b8', link: '#94a3b8', audio: '#94a3b8', video: '#94a3b8',
    unknown: '#94a3b8',
  }[kind] || '#94a3b8');
  return '<svg class="tree-icon-svg" viewBox="0 0 24 24" fill="none" stroke="' + color +
    '" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">' + body + '</svg>';
}

// 资产树节点图标类型：目录按展开态区分；文件按扩展名区分图片 / 媒体 / 未知 / 通用
function treeIconKind(name, isDir, expanded) {
  if (isDir) return expanded ? 'folder-open' : 'folder';
  // 无扩展名文件：类型未知，使用带问号的特殊图标，且不可预览
  const dot = (name || '').lastIndexOf('.');
  if (dot <= 0 || dot === name.length - 1) return 'unknown';
  if (typeof isVideoName === 'function' && isVideoName(name)) return 'video';
  if (typeof isAudioName === 'function' && isAudioName(name)) return 'audio';
  if (typeof isImageName === 'function' && isImageName(name)) return 'image';
  return 'file';
}

function renderAssetsTree() {
  const container = document.getElementById('assetsTree');
  const empty = document.getElementById('assetsEmpty');
  container.innerHTML = '';
  // 未保存文件的祖先目录集合（含根），用于目录标红
  const dirtyDirs = dirtyDirsOfSession(currentSessionId);
  // 根节点：当前会话的资产目录，始终展开，可作为放置目标
  const rootRow = document.createElement('div');
  rootRow.className = 'tree-row tree-root' + (_assetsSelected.has('') ? ' selected' : '');
  rootRow.dataset.path = '';
  rootRow.dataset.type = 'dir';
  // 根节点不可拖拽
  rootRow.draggable = false;

  const rootToggle = document.createElement('span');
  // 三角由 CSS 自绘（.dir-toggle / .expanded），避免 Windows 下 ▶/▼ 字形大小不一致
  rootToggle.className = 'tree-toggle dir-toggle' + (_assetsRootExpanded ? ' expanded' : '');
  rootToggle.addEventListener('click', (e) => {
    e.stopPropagation();
    _assetsRootExpanded = !_assetsRootExpanded;
    renderAssetsTree();
  });
  rootRow.appendChild(rootToggle);

  const rootIcon = document.createElement('span');
  rootIcon.className = 'tree-icon';
  rootIcon.innerHTML = treeIconSvg(_assetsRootExpanded ? 'folder-open' : 'folder');
  rootRow.appendChild(rootIcon);

  const rootLabel = document.createElement('span');
  rootLabel.className = 'tree-label' + (dirtyDirs.has('') ? ' dirty-dir' : '');
  rootLabel.textContent = _assetsRootName || '文件资产';
  rootLabel.title = _assetsRootName || '文件资产';
  rootRow.appendChild(rootLabel);

  // 根节点点击：仅负责选中；展开/折叠由三角独立处理
  rootRow.addEventListener('click', (e) => {
    if (e.shiftKey) {
      if (_assetsSelected.has('')) _assetsSelected.delete('');
      else _assetsSelected.add('');
    } else {
      _assetsSelected.clear();
      _assetsSelected.add('');
    }
    renderAssetsTree();
  });

  // 根节点右键：在根目录操作
  rootRow.addEventListener('contextmenu', (e) => {
    e.preventDefault();
    e.stopPropagation();
    _assetsCtxPath = '';
    _assetsCtxType = 'dir';
    _assetsCtxParent = '';
    showAssetsCtxMenu(e.clientX, e.clientY);
  });

  // 根节点作为放置目标：移动/复制到根目录（Option/Ctrl 按下时为复制）
  rootRow.addEventListener('dragover', (e) => {
    e.preventDefault();
    if (_isExternalFileDrop(e)) {
      e.dataTransfer.dropEffect = 'copy';
    } else {
      e.dataTransfer.dropEffect = _isCopyDrag(e) ? 'copy' : 'move';
    }
    rootRow.classList.add('drag-over');
  });
  rootRow.addEventListener('dragleave', () => {
    rootRow.classList.remove('drag-over');
  });
  rootRow.addEventListener('drop', async (e) => {
    // 外部文件拖拽上传：不做移动，交给面板级上传处理（不要 stopPropagation）
    if (_isExternalFileDrop(e)) return;
    e.preventDefault();
    e.stopPropagation();
    rootRow.classList.remove('drag-over');
    let paths;
    try {
      paths = JSON.parse(e.dataTransfer.getData('text/plain'));
    } catch (_) { return; }
    if (!Array.isArray(paths) || !paths.length) return;
    if (!currentSessionId) return;
    const copyMode = _isCopyDrag(e);
    // 复制到根目录：根级文件原地建「 副本」，子目录项复制到根；
    // 移动到根目录：根级同名项由后端按「目标已存在同名项」跳过并提示
    await _submitAssetTreeOp(paths, '', copyMode ? 'copy' : 'move');
  });

  container.appendChild(rootRow);

  if (!_assetsRootExpanded) {
    // 根目录折叠：不渲染子节点
    empty.style.display = 'none';
    return;
  }

  if (!_assetsTree.length) {
    // 根目录为空时显示空提示（上传中占位行仍会追加在提示之后）
    empty.style.display = '';
    const childWrap = document.createElement('div');
    childWrap.className = 'tree-children';
    const hint = document.createElement('div');
    hint.style.cssText = 'padding:6px 8px;color:#9ca3af;font-size:11px;font-style:italic;';
    hint.textContent = '（空目录，右键新建文件/目录）';
    childWrap.appendChild(hint);
    _appendUploadPlaceholders(childWrap, '');
    container.appendChild(childWrap);
  } else {
    empty.style.display = 'none';
    const childWrap = document.createElement('div');
    childWrap.className = 'tree-children';
    childWrap.appendChild(_renderTreeNodes(_assetsTree, '', dirtyDirs));
    container.appendChild(childWrap);
  }
}

function _renderTreeNodes(nodes, parentPath, dirtyDirs) {
  const frag = document.createDocumentFragment();
  for (const node of nodes) {
    const path = parentPath ? `${parentPath}/${node.name}` : node.name;
    const isDir = node.type === 'dir';
    const isImgFile = !isDir && typeof isImageName === 'function' && isImageName(node.name);
    const expanded = _assetsExpanded.has(path);
    const selected = _assetsSelected.has(path);
    const row = document.createElement('div');
    row.className = 'tree-row' + (selected ? ' selected' : '');
    row.dataset.path = path;
    row.dataset.type = node.type;
    row.draggable = true;  // 允许拖拽

    const toggle = document.createElement('span');
    // 三角由 CSS 自绘：目录行加 .dir-toggle（展开再加 .expanded 旋转 90°），
    // 文件行不加 .dir-toggle，仅占位保持对齐，避免 Windows 下 ▶/▼ 字形大小不一致
    toggle.className = isDir ? ('tree-toggle dir-toggle' + (expanded ? ' expanded' : '')) : 'tree-toggle';
    // 三角独立处理折叠，stopPropagation 避免触发 row 的选中逻辑
    if (isDir) {
      toggle.addEventListener('click', (e) => {
        e.stopPropagation();
        if (_assetsExpanded.has(path)) _assetsExpanded.delete(path);
        else _assetsExpanded.add(path);
        renderAssetsTree();
      });
    }
    row.appendChild(toggle);

    const icon = document.createElement('span');
    icon.className = 'tree-icon';
    icon.innerHTML = treeIconSvg(treeIconKind(node.name, isDir, expanded));
    row.appendChild(icon);

    const label = document.createElement('span');
    label.className = 'tree-label';
    label.textContent = node.name;
    label.title = node.name;
    // 未保存标记：编辑状态下的未存档改动，文件名后追加 *（红色，spec §1.8）
    if (!isDir && typeof dirtyPathsOfSession === 'function' &&
        dirtyPathsOfSession(currentSessionId).has(path)) {
      label.classList.add('unsaved');
      label.textContent = node.name + ' *';
    }
    // 目录标红：若该目录下（含子目录）存在未保存文件，则目录名称标红（不加 *）
    if (isDir && dirtyDirs && dirtyDirs.has(path)) {
      label.classList.add('dirty-dir');
    }
    row.appendChild(label);

    // 点击：普通点击=单选；Shift+点击=多选切换；目录展开/折叠由三角独立处理
    row.addEventListener('click', (e) => {
      if (e.shiftKey) {
        if (_assetsSelected.has(path)) _assetsSelected.delete(path);
        else _assetsSelected.add(path);
      } else {
        _assetsSelected.clear();
        _assetsSelected.add(path);
      }
      renderAssetsTree();
    });

    // 双击文件 → 图片走图片预览面板，音频/视频走播放遮罩，其余打开内容查看页；
    // 无扩展名文件类型未知，不允许预览/打开，给出提示。
    if (!isDir) {
      row.addEventListener('dblclick', () => {
        if (!currentSessionId) return;
        if (treeIconKind(node.name, false, false) === 'unknown') {
          if (typeof showToast === 'function') {
            showToast('无扩展名文件类型未知，无法预览', true);
          }
          return;
        }
        const src = '/assets/' + encodeURIComponent(currentSessionId) + '/'
          + path.split('/').map(encodeURIComponent).join('/');
        if (isImgFile && typeof window.openImageViewer === 'function') {
          window.openImageViewer(src, node.name);
          return;
        }
        if (typeof isMediaName === 'function' && isMediaName(node.name)
            && typeof window.openMediaViewer === 'function') {
          window.openMediaViewer(src, node.name, src);
          return;
        }
        openAssetDocView(path);
      });
    }

    // 拖拽：记录被拖拽的路径集合（text/plain 用于资产树内移动；application/x-asset-file 用于拖到聊天）
    row.addEventListener('dragstart', (e) => {
      // 如果当前行未被选中，则只拖这一项
      if (!_assetsSelected.has(path)) {
        _assetsSelected.clear();
        _assetsSelected.add(path);
        renderAssetsTree();
      }
      const payload = JSON.stringify([..._assetsSelected]);
      e.dataTransfer.effectAllowed = 'copyMove';
      e.dataTransfer.setData('text/plain', payload);
      e.dataTransfer.setData('application/x-asset-file', payload);
    });

    // 拖拽悬停在目录上：高亮 + 允许放置；Option/Ctrl 按下时显示复制光标
    if (isDir) {
      row.addEventListener('dragover', (e) => {
        e.preventDefault();
        if (_isExternalFileDrop(e)) {
          e.dataTransfer.dropEffect = 'copy';
        } else {
          e.dataTransfer.dropEffect = _isCopyDrag(e) ? 'copy' : 'move';
        }
        row.classList.add('drag-over');
      });
      row.addEventListener('dragleave', () => {
        row.classList.remove('drag-over');
      });
      row.addEventListener('drop', async (e) => {
        // 外部文件拖拽上传：交给面板级上传处理（不要 stopPropagation）
        if (_isExternalFileDrop(e)) return;
        e.preventDefault();
        e.stopPropagation();
        row.classList.remove('drag-over');
        let paths;
        try {
          paths = JSON.parse(e.dataTransfer.getData('text/plain'));
        } catch (_) { return; }
        if (!Array.isArray(paths) || !paths.length) return;
        if (!currentSessionId) return;
        const copyMode = _isCopyDrag(e);
        // 移动到自身无意义；复制时放行（拖到自身所在目录=原地建副本，由后端按
        // 「 副本」命名处理；目录拖到自身上则由后端拒绝「不能复制到自身子目录」）
        if (!copyMode && paths.includes(path)) { showToast('不能移入自身', true); return; }
        await _submitAssetTreeOp(paths, path, copyMode ? 'copy' : 'move');
      });
    }

    // 右键菜单
    row.addEventListener('contextmenu', (e) => {
      e.preventDefault();
      e.stopPropagation();
      _assetsCtxPath = path;
      _assetsCtxType = node.type;
      _assetsCtxParent = parentPath;
      showAssetsCtxMenu(e.clientX, e.clientY);
    });

    frag.appendChild(row);

    if (isDir && expanded && node.children) {
      const childWrap = document.createElement('div');
      childWrap.className = 'tree-children';
      childWrap.appendChild(_renderTreeNodes(node.children, path, dirtyDirs));
      frag.appendChild(childWrap);
    }
  }
  // 末尾追加该目录的上传中占位行（各文件独立，完成即移除）；
  // 树里已出现同名真实文件时不再渲染占位行，避免「同名文件重复」的观感
  _appendUploadPlaceholders(frag, parentPath,
    new Set((nodes || []).map(n => n.name)));
  return frag;
}

const assetsCtxMenu = document.getElementById('assetsCtxMenu');
// Windows 系统文件对话框不支持「文件 + 目录」混合多选：右键菜单拆出
// 「上传目录」独立入口；macOS 的 NSOpenPanel 支持混合，保持原有单入口实现
const ASSETS_IS_WIN = document.documentElement.classList.contains('is-win');
// 下载目标：右键项在多选集合中→下载整个选中集合；否则仅下载右键项。
// 根目录（空路径）也可下载（下载全部资产）。
function _downloadTargetPaths() {
  let targets = [];
  if (_assetsCtxPath !== undefined && _assetsCtxPath !== null) {
    if (_assetsSelected.has(_assetsCtxPath) && _assetsSelected.size > 0) {
      targets = [..._assetsSelected];
    } else {
      targets = [_assetsCtxPath];
    }
  }
  return targets;
}
// 同会话下载防重：前后双保险，前端 debounce 省一次往返，后端拒绝跨 tab/跨客户端并发。
const _downloadInFlight = new Set();
// 本次下载选中的相对路径：用于删除前提示「正在打包下载」的目标（后端仍权威拦截）
const _downloadInFlightPaths = new Map();  // sid -> string[]
function _markDownload(sessionId, paths) {
  _downloadInFlight.add(sessionId);
  if (Array.isArray(paths)) _downloadInFlightPaths.set(sessionId, paths.slice());
}
function _unmarkDownload(sessionId) {
  _downloadInFlight.delete(sessionId);
  _downloadInFlightPaths.delete(sessionId);
}
function _hasDownloadInFlight(sessionId) { return _downloadInFlight.has(sessionId); }

// 判断某个相对路径在资产树中是否为目录（用于决定是否弹出压缩包命名）
// 空字符串代表根目录，视为目录。
function _isDirPath(rel) {
  if (!rel) return true;
  const parts = rel.split('/');
  let nodes = _assetsTree;
  for (let i = 0; i < parts.length - 1; i++) {
    const found = (nodes || []).find(n => n.type === 'dir' && n.name === parts[i]);
    if (!found) return false;
    nodes = found.children || [];
  }
  const node = (nodes || []).find(n => n.name === parts[parts.length - 1]);
  return node ? node.type === 'dir' : false;
}
// 菜单项可见性控制：
// - 新建文件/目录：多选且跨目录时隐藏（创建位置不明确）
// - 重命名/复制名称/复制路径：多选时隐藏（操作目标不明确）
// - 上传：仅右键目录（含根）时显示；多选跨目录时也隐藏
// - 下载：有选中项时显示
// - 多余分割线（上方无可见菜单项时）自动隐藏
function _syncDownloadMenuVisibility() {
  const targets = _downloadTargetPaths();
  // 上传中的占位行：菜单只保留「取消上传」，删除文案随之切换
  const uploading = _assetsUploads.has(_assetsCtxPath);
  const delBtn = document.getElementById('ctxDelete');
  const delLabel = delBtn && delBtn.querySelector('.ctx-mi-label');
  const delAccel = delBtn && delBtn.querySelector('.ctx-mi-accel');
  if (delLabel) delLabel.textContent = uploading ? '取消上传' : '删除';
  if (delAccel) delAccel.textContent = uploading ? '' : 'Delete';
  if (uploading) {
    const menu = document.getElementById('assetsCtxMenu');
    for (const child of [...menu.children]) {
      child.style.display = child.id === 'ctxDelete' ? '' : 'none';
    }
    return;
  }
  const canDownload = targets.length > 0;
  const isMulti = _assetsSelected.size > 1;
  // 多选时检查是否来自同一父目录
  let sameParent = true;
  if (isMulti && _assetsSelected.has(_assetsCtxPath)) {
    const parents = new Set();
    for (const p of _assetsSelected) {
      parents.add(p.includes('/') ? p.slice(0, p.lastIndexOf('/')) : '');
    }
    sameParent = parents.size === 1;
  }
  const showNew = !isMulti || sameParent;
  const isCtxRoot = _assetsCtxPath === '';
  const showRename = !isMulti && !isCtxRoot;
  const showReveal = !!window.pywebview && targets.length > 0;
  const isCtxDir = isCtxRoot || _isDirPath(_assetsCtxPath);
  const showUpload = isCtxDir && (!isMulti || sameParent);
  // 图片/JSON/LRC/TXT 文件：按原文件直出或打 ZIP，不提供 Word 转换。
  // JSON/LRC/TXT 仅在所有下载目标都是同类文本文件时使用「下载文件」；混入目录或其他类型时
  // 仍走 format=md 的通用原样打包分支，文件字节不做转换。
  const fileTargets = targets.filter(p => p && !_isDirPath(p));
  const imgOnly = fileTargets.length > 0 && fileTargets.every(
    p => typeof isImageName === 'function' && isImageName(p));
  const textOnly = targets.length > 0 && targets.every(
    p => p && !_isDirPath(p) && /\.(json|lrc|txt)$/i.test(p));
  // 音频/视频批量操作：全部选中项必须是同一媒体类型
  const _isAudio = p => /\.(wav|mp3|m4a|aac)$/i.test(p || '');
  const _isVideo = p => /\.(mp4|m4v)$/i.test(p || '');
  const audioOnly = fileTargets.length > 0 && fileTargets.every(_isAudio);
  const videoOnly = fileTargets.length >= 2 && fileTargets.every(_isVideo);
  const mdBtn = document.getElementById('ctxDownloadMd');
  if (mdBtn) {
    const downloadLabel = textOnly ? '下载文件' : (imgOnly ? '下载图片' : '下载 Markdown');
    mdBtn.innerHTML = '<svg class="ctx-mi-ic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/></svg><span class="ctx-mi-label">' + downloadLabel + '</span>';
  }

  const items = {
    ctxNewFile: showNew,
    ctxNewDir: showNew,
    ctxSepRename: showRename || showReveal,
    ctxRevealInFinder: showReveal,
    ctxRename: showRename,
    ctxCopyName: showRename,
    ctxCopyPath: showRename,
    ctxSepMedia: audioOnly || videoOnly,
    ctxSplitAudio: audioOnly,
    ctxMergeVideos: videoOnly,
    ctxSepDownload: canDownload,
    ctxDownloadMd: canDownload,
    ctxDownloadDocx: canDownload && !imgOnly && !textOnly,
    ctxUpload: showUpload,
    ctxUploadDir: showUpload && ASSETS_IS_WIN,
    ctxSepDelete: !isCtxRoot,   // 根目录不显示删除
    ctxDelete: !isCtxRoot,
  };
  // 先设置各项可见性
  for (const [id, show] of Object.entries(items)) {
    const el = document.getElementById(id);
    if (el) el.style.display = show ? '' : 'none';
  }
  // 清理多余分割线：从可见项序列中去掉连续分割线、首尾分割线
  const menu = document.getElementById('assetsCtxMenu');
  const children = [...menu.children];
  // 收集可见项索引
  const visibleIdx = children
    .map((c, i) => c.style.display !== 'none' ? i : -1)
    .filter(i => i >= 0);
  // 标记需要隐藏的分割线：首项/末项是分割线，或连续两项都是分割线
  const toHide = new Set();
  for (let k = 0; k < visibleIdx.length; k++) {
    const child = children[visibleIdx[k]];
    if (!child.classList.contains('ctx-sep')) continue;
    // 首项或末项是分割线 → 隐藏
    if (k === 0 || k === visibleIdx.length - 1) { toHide.add(visibleIdx[k]); continue; }
    // 前一项也是分割线 → 隐藏当前
    const prev = children[visibleIdx[k - 1]];
    if (prev.classList.contains('ctx-sep')) toHide.add(visibleIdx[k]);
  }
  toHide.forEach(i => { children[i].style.display = 'none'; });
}
function showAssetsCtxMenu(x, y) {
  _syncDownloadMenuVisibility();
  const mp = window.menuPosFromMouse ? window.menuPosFromMouse(x, y) : { x: x, y: y };
  window.showMenuAt(assetsCtxMenu, mp.x, mp.y);
}
function hideAssetsCtxMenu() {
  assetsCtxMenu.classList.remove('show');
}
document.addEventListener('click', (e) => {
  if (!assetsCtxMenu.contains(e.target)) hideAssetsCtxMenu();
});
// 空白区域右键 → 在根目录新建
document.getElementById('assetsTree').addEventListener('contextmenu', (e) => {
  if (e.target.closest('.tree-row')) return;
  e.preventDefault();
  _assetsCtxPath = '';
  _assetsCtxType = 'dir';
  _assetsCtxParent = '';
  showAssetsCtxMenu(e.clientX, e.clientY);
});

assetsCtxMenu.querySelectorAll('button').forEach(btn => {
  btn.addEventListener('click', async () => {
    const action = btn.dataset.action;
    hideAssetsCtxMenu();
    if (!currentSessionId) return;
    const sid = encodeURIComponent(currentSessionId);
    // 确定操作的目标目录：右键点目录→在其内部创建；右键点文件→在其同级创建
    let dirPath = '';
    if (_assetsCtxPath) {
      dirPath = _assetsCtxType === 'dir' ? _assetsCtxPath : _assetsCtxParent;
    }

    if (action === 'new-file') {
      const name = await appPrompt('新建文件名称：', '新文件.md');
      if (!name || !name.trim()) return;
      const path = dirPath ? `${dirPath}/${name.trim()}` : name.trim();
      const r = await fetch(`/api/assets/${sid}/create`, {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({path, is_dir: false, auto_suffix: true})
      });
      const j = await r.json();
      if (j.ok) { _assetsTree = j.tree; renderAssetsTree(); }
      else showToast(j.error || '创建失败', true);
    } else if (action === 'new-dir') {
      const name = await appPrompt('新建目录名称：', '新目录');
      if (!name || !name.trim()) return;
      const path = dirPath ? `${dirPath}/${name.trim()}` : name.trim();
      const r = await fetch(`/api/assets/${sid}/create`, {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({path, is_dir: true, auto_suffix: true})
      });
      const j = await r.json();
      if (j.ok) {
        // 同名目录自动改名为 xxx(1)：按服务端返回的实际路径展开
        _assetsExpanded.add(j.path || path);
        _assetsTree = j.tree; renderAssetsTree();
      } else showToast(j.error || '创建失败', true);
    } else if (action === 'rename') {
      if (!_assetsCtxPath) return;  // 根目录不允许重命名
      const cur = _assetsCtxPath.split('/').pop();
      const name = await appPrompt('重命名为：', cur);
      if (!name || !name.trim() || name.trim() === cur) return;
      const r = await fetch(`/api/assets/${sid}/rename`, {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({path: _assetsCtxPath, new_name: name.trim()})
      });
      const j = await r.json();
      if (j.ok) { _assetsTree = j.tree; renderAssetsTree(); }
      else showToast(j.error || '重命名失败', true);
    } else if (action === 'copy-name') {
      if (!_assetsCtxPath) return;
      await _copyText(_assetsCtxPath.split('/').pop(), '已复制');
    } else if (action === 'copy-path') {
      if (!_assetsCtxPath) return;
      await _copyText(_assetsCtxPath, '已复制路径');
    } else if (action === 'split-audio') {
      const targets = _downloadTargetPaths();
      if (!targets.length) return;
      showToast('正在切分音频…');
      const r = await fetch('/api/assets/split_audio', {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({sid: currentSessionId, paths: targets, segment_seconds: 0})
      });
      const j = await r.json().catch(() => ({}));
      if (j.tree) { _assetsTree = j.tree; renderAssetsTree(); }
      if (!j.ok) { showToast(j.error || '切分失败', true); return; }
      const failed = (j.results || []).filter(x => !x.ok);
      const done = (j.results || []).filter(x => x.ok).length;
      if (failed.length) showToast(`${done} 个完成，${failed.length} 个失败：${failed[0].error}`, true);
      else showToast(`已切分 ${done} 个音频（每段 ${j.seconds} 秒）`);
    } else if (action === 'merge-videos') {
      const targets = _downloadTargetPaths();
      if (!targets.length) return;
      // 合并可能重编码整片（长片可达数分钟）：轮询视频进度注册表，让 toast 显示
      // 实时百分比与已用时，而不是一条静止的「正在合并视频…」
      const poll = _startMergeProgressPoll(currentSessionId);
      try {
        const r = await fetch('/api/assets/merge_videos', {
          method: 'POST', headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({sid: currentSessionId, paths: targets})
        });
        const j = await r.json().catch(() => ({}));
        if (j.tree) { _assetsTree = j.tree; renderAssetsTree(); }
        if (!j.ok) { showToast(j.error || '合并失败', true); return; }
        showToast(j.reencoded ? `已合并并按编号重编码：${j.path}` : `已合并：${j.path}`);
      } finally {
        poll.stop();
      }
    } else if (action === 'reveal-in-finder') {
      // 后端按父目录分组去重 + 跨平台 reveal；不阻止继续操作
      const targets = _downloadTargetPaths();  // 与下载/删除共用的目标集合逻辑
      if (!targets.length || !currentSessionId) return;
      try {
        const r = await fetch('/api/system/reveal', {
          method: 'POST', headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({sid: currentSessionId, paths: targets})
        });
        const j = await r.json();
        if (!j.ok) showToast(j.error || 'reveal 失败', true);
        // 成功时不提示——系统文件管理器已弹出即反馈
      } catch (e) { showToast('reveal 请求失败', true); }
    } else if (action === 'download-md' || action === 'download-docx') {
      const targets = _downloadTargetPaths();
      if (!targets.length) { showToast('请先选择要下载的文件或目录', true); return; }
      const fmt = action === 'download-docx' ? 'docx' : 'md';
      // 下载目录时，压缩包名由后端自动生成（目录名或"资产文件"），
      // 不再弹 appPrompt 让用户输入——系统「另存为」对话框已可修改文件名。
      await downloadAssets(targets, fmt, '');
    } else if (action === 'upload' || action === 'upload-dir') {
      // 上传：仅目录（含根）可见；点击后打开文件选择器
      const targetDir = _assetsCtxPath || '';
      // Windows 桌面端「上传目录」：走原生目录选择，规避 WebView2 对
      // webkitdirectory 强制的「是否将 N 个文件上传到此站点」确认框
      if (action === 'upload-dir' && ASSETS_IS_WIN && window.pywebview
          && window.pywebview.api && window.pywebview.api.pick_upload_dir) {
        _uploadDirNative(targetDir);
        return;
      }
      const input = document.getElementById('assetsUploadInput');
      input.value = '';
      input.dataset.targetDir = targetDir;
      // macOS 桌面端补 webkitdirectory：选中目录被 WebKit 递归枚举（结构与拖拽一致）。
      // pywebview 桥在页面加载完成后才注入，脚本加载时检测不到，必须在点击时判断；
      // 浏览器端不支持目录选择，保持普通文件多选（目录请用拖拽）。
      // Windows 侧系统对话框不能混合多选：两个菜单项分别决定是否按目录递归。
      if (action === 'upload-dir') input.setAttribute('webkitdirectory', '');
      else if (ASSETS_IS_WIN) input.removeAttribute('webkitdirectory');
      else if (window.pywebview) input.setAttribute('webkitdirectory', '');
      input.click();
    } else if (action === 'delete') {
      // 一次删除批处理进行中（含确认框/降级框期间）忽略新的删除触发，避免两批交错
      if (_assetsDeleteBusy) return;
      _assetsDeleteBusy = true;
      try {
        await _runAssetsDelete(sid);
      } finally {
        _assetsDeleteBusy = false;
      }
    }
  });
});

// 删除批处理进行中标记：右键菜单再次触发时直接忽略（spec §6.7）
let _assetsDeleteBusy = false;

// 合并视频的进度轮询：后端在视频进度注册表的「<sid>#assets」下登记 merge_videos
// 与百分比，这里每 500ms 拉一次，就地改写同一个 toast（含已用时），
// 避免静态提示让用户以为卡死；stop() 后不再更新，由调用方写最终结果。
function _startMergeProgressPoll(sid) {
  const t0 = Date.now();
  let stopped = false;
  const tick = async () => {
    const localSec = (Date.now() - t0) / 1000;
    let text = '正在合并视频… 已用时 ' + _elapsedText(localSec);
    try {
      const r = await fetch('/api/video/progress?key='
        + encodeURIComponent(sid + '#assets'));
      const p = await r.json();
      if (p && p.active && typeof p.percent === 'number') {
        const sec = (typeof p.elapsed === 'number' && p.elapsed > 0) ? p.elapsed : localSec;
        text = '正在合并视频 ' + Math.round(p.percent) + '%… 已用时 ' + _elapsedText(sec);
      }
    } catch (e) { /* 单次网络抖动忽略，下一轮继续 */ }
    if (!stopped) showToast(text);
  };
  tick();
  const timer = setInterval(tick, 500);
  return { stop() { stopped = true; clearInterval(timer); } };
}

// 项目名称摘要：单个用「名称」，多个用 ` N 项（a、b、c… ）`（沿用现有截断写法）
function _deleteNameDesc(names) {
  return names.length === 1
    ? `「${names[0]}」`
    : ` ${names.length} 项（${names.slice(0, 3).join('、')}${names.length > 3 ? '…' : ''} ）`;
}

// 删除目录时其子树内正在上传的占位行 key（占位行 key 为相对资产根路径）
function _uploadKeysWithinDirs(dirs) {
  const keys = [];
  for (const key of _assetsUploads.keys()) {
    const hit = dirs.some(dir => {
      const d = String(dir).replace(/\/+$/, '');
      return !!d && (key === d || key.startsWith(d + '/'));
    });
    if (hit) keys.push(key);
  }
  return keys;
}

// 统计本次删除会波及的、存在未保存修改的文件数（目录下的未保存文件也计入）
function _countDirtyWithinTargets(targets, dirtySet) {
  let count = 0;
  for (const p of targets) {
    if (_isDirPath(p)) {
      const dir = String(p).replace(/\/+$/, '');
      for (const d of dirtySet) {
        if (d === p || (dir && d.startsWith(dir + '/'))) count++;
      }
    } else if (dirtySet.has(p)) {
      count++;
    }
  }
  return count;
}

// 本次删除中与「正在打包下载」重叠的目标（前端已知选中路径的近似判断，
// 后端仍以登记的绝对路径做权威拦截）
function _busyDeleteTargets(targets) {
  const out = new Set();
  const inflight = _downloadInFlightPaths.get(currentSessionId) || [];
  if (!inflight.length) return out;
  for (const p of targets) {
    if (inflight.some(d => d === p || p.startsWith(d + '/') || d.startsWith(p + '/'))) {
      out.add(p);
    }
  }
  return out;
}

// 从下标 start 起、尚未处理且不会被跳过的目标数量（用于降级框与停止汇总的计数）
function _pendingDeleteCount(targets, start, busySet) {
  let count = 0;
  for (let i = start; i < targets.length; i++) {
    if (!busySet.has(targets[i])) count++;
  }
  return count;
}

// 取消指定占位行的上传（删除目录前先取消其子树内的上传）；失败不阻塞后续删除
async function _cancelUploadKeys(sid, keys) {
  for (const key of keys) {
    const up = _assetsUploads.get(key);
    if (!up) continue;
    try {
      const r = await fetch(`/api/assets/${sid}/cancel_upload`, {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({task_id: up.taskId, files: [up.rel]})
      });
      const j = await r.json();
      if (!j.ok) continue;
      _assetsUploads.delete(key);
      _assetsSelected.delete(key);
    } catch (e) { /* 取消失败不阻塞目录删除 */ }
  }
  renderAssetsTree();
}

// 资产删除：桌面端优先移入系统回收站，机制不可用时询问一次后降级为直接删除；
// 浏览器 / webapp 保持一次确认后直接删除。
async function _runAssetsDelete(sid) {
  // 根目录不允许删除
  if (!_assetsCtxPath) return;
  // 批量删除：右键项在多选集合中→删除整个选中集合；否则仅删除右键项
  let targets;
  if (_assetsSelected.has(_assetsCtxPath) && _assetsSelected.size > 1) {
    targets = [..._assetsSelected];
  } else {
    targets = _assetsCtxPath ? [_assetsCtxPath] : [];
  }
  if (!targets.length) return;

  const isDesktop = !!window.pywebview;

  // 上传中的占位行：删除 = 取消该文件的上传与解析（同批其他文件不受影响）。
  // 后端在文件边界 / 解析检查点观察取消集合，立即返回。
  const uploadTargets = targets.filter(t => _assetsUploads.has(t));
  const realTargets = targets.filter(t => !_assetsUploads.has(t));
  if (uploadTargets.length) {
    const upNames = uploadTargets.map(t => t.split('/').pop());
    const upDesc = _deleteNameDesc(upNames);
    const okCancel = await appConfirm(
      `${upDesc}正在上传/解析，删除将取消其处理。是否继续？`,
      { okText: '取消上传', danger: true }
    );
    if (!okCancel) return;
    let canceled = 0, failed = 0;
    for (const key of uploadTargets) {
      const up = _assetsUploads.get(key);
      if (!up) continue;
      try {
        const r = await fetch(`/api/assets/${sid}/cancel_upload`, {
          method: 'POST', headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({task_id: up.taskId, files: [up.rel]})
        });
        const j = await r.json();
        if (!j.ok) throw new Error(j.error || '取消失败');
        // 立即移除占位行；后端完成收尾后该文件也不会落盘
        _assetsUploads.delete(key);
        _assetsSelected.delete(key);
        canceled++;
      } catch (e) { failed++; }
    }
    renderAssetsTree();
    if (canceled) showToast(`已取消 ${canceled} 项上传`);
    if (failed) showToast(`${failed} 项取消失败`, true);
  }
  if (!realTargets.length) return;

  const names = realTargets.map(t => t.split('/').pop());
  const desc = _deleteNameDesc(names);
  const hasDir = realTargets.some(t => !t || _isDirPath(t));
  // 删除目录时其子树内正在上传的文件：确认框追加提示，确认后先取消上传
  const inDirUploadKeys = isDesktop
    ? _uploadKeysWithinDirs(realTargets.filter(t => _isDirPath(t)))
    : [];
  // 编辑中且有未保存修改的目标文件
  const dirtySet = (typeof dirtyPathsOfSession === 'function')
    ? dirtyPathsOfSession(currentSessionId) : new Set();
  const dirtyCount = isDesktop ? _countDirtyWithinTargets(realTargets, dirtySet) : 0;
  // 正在打包下载的目标（确认框提示用；后端仍会逐项拦截）
  const busySet = isDesktop ? _busyDeleteTargets(realTargets) : new Set();

  let message;
  if (!isDesktop) {
    // webapp：保持现状文案，不出现「回收站」字样
    message = `确定删除${desc}？${hasDir ? '目录内所有文件将被删除。' : ''}`;
  } else if (names.length === 1 && !hasDir) {
    message = `确定删除${desc}？文件将被移动到系统回收站，可在回收站中还原。`;
  } else if (names.length === 1 && hasDir) {
    message = `确定删除${desc}？目录内的所有文件将一并移动到系统回收站，可在回收站中还原。`;
  } else if (!hasDir) {
    message = `确定删除${desc}？这些文件将被移动到系统回收站，可在回收站中还原。`;
  } else {
    message = `确定删除${desc}？其中目录内的所有文件将一并移动到系统回收站，可在回收站中还原。`;
  }
  if (busySet.size) {
    message += `其中 ${busySet.size} 项正在打包下载，请稍后再删除。`;
  }
  if (inDirUploadKeys.length) {
    message += `该目录内有 ${inDirUploadKeys.length} 个正在上传的文件，删除将先取消这些上传。`;
  }
  if (dirtyCount) {
    message += `其中 ${dirtyCount} 个文件有未保存的修改，删除后将丢失。`;
  }

  const okDel = await appConfirm(message, { okText: '删除', danger: true });
  if (!okDel) return;

  // 先取消目录内正在上传的文件，再按正常流程删除目录
  if (inDirUploadKeys.length) await _cancelUploadKeys(sid, inDirUploadKeys);

  let trashMode = isDesktop;
  let degradeAsked = false;
  let stopped = false;
  let trashCount = 0, directCount = 0, failCount = 0, skipCount = 0;
  let index = 0;

  for (; index < realTargets.length; index++) {
    const p = realTargets[index];
    if (busySet.has(p)) { skipCount++; continue; }
    const isDir = _isDirPath(p);
    try {
      const r = await fetch(`/api/assets/${sid}/delete`, {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({path: p, trash: trashMode})
      });
      const j = await r.json();
      if (j.ok) {
        if (trashMode) trashCount++; else directCount++;
        _assetsTree = j.tree;
        // 被删文件/目录若存在未保存内容：清除其未保存状态与缓存，
        // 避免目录/会话标题残留红色星号（spec §1.9）
        if (typeof purgeDeletedDirty === 'function') purgeDeletedDirty(currentSessionId, p, isDir);
        continue;
      }
      if (j.code === 'busy_download') { skipCount++; continue; }
      if (j.code === 'trash_unavailable' && !degradeAsked) {
        // 机制级不可用：询问一次是否降级为直接删除（取消是默认安全选项）
        degradeAsked = true;
        const remaining = _pendingDeleteCount(realTargets, index, busySet);
        const goDirect = await appConfirm(
          `系统回收站不可用（${j.error || '未知原因'}）。继续将直接删除当前及剩余共 `
            + `${remaining} 项，删除后无法从回收站找回。是否继续？`,
          { okText: '直接删除', danger: true }
        );
        if (!goDirect) { stopped = true; break; }
        trashMode = false;
        index--;   // 重试当前目标（改为直接删除）
        continue;
      }
      failCount++;
    } catch (e) { failCount++; }
  }

  _assetsSelected.clear();
  renderAssetsTree();

  if (stopped) {
    // 降级取消：当前与剩余目标保持原样，已入回收站的不回滚
    if (trashCount + directCount === 0) {
      showToast('已取消删除，文件未做任何改动');
    } else {
      const done = [];
      if (trashCount) done.push(`${trashCount} 项已移到回收站`);
      if (directCount) done.push(`${directCount} 项已直接删除`);
      const untouched = _pendingDeleteCount(realTargets, index, busySet);
      showToast(`已停止：${done.join('，')}，${untouched} 项保持未动`);
    }
    return;
  }

  let base = '';
  if (!isDesktop) {
    if (directCount) base = `已删除 ${directCount} 项`;
  } else if (trashCount && directCount) {
    base = `${trashCount} 项已移到回收站，${directCount} 项已直接删除`;
  } else if (trashCount) {
    base = `已将 ${trashCount} 项移到回收站`;
  } else if (directCount) {
    base = degradeAsked ? `已直接删除 ${directCount} 项` : `已删除 ${directCount} 项`;
  }
  if (failCount) base = (base ? base + '，' : '') + `${failCount} 项失败`;
  if (skipCount) {
    base = (base ? base + '，' : '') + `${skipCount} 项正在打包下载，请稍后再删除`;
  }
  if (!base) base = '删除失败';
  showToast(base, failCount > 0 || skipCount > 0);
}

// 资产上传占位行：key = 目标目录内相对路径（dir/base）→ {dir, base, pct}。
// 占位行文件名灰色 + 括号文字进度，各文件独立刷新、独立收尾，完成后移除。
const _assetsUploads = new Map();

// 并发上传多个文件并汇总结果（资产面板上传与编辑态插入图片共用）：
// entries: [{file: File, name: 上传用文件名}]；返回 {uploaded, skipped, paths}
// paths 为上传成功的实际相对资产根路径（后端 file_result.path），顺序与 entries 一致。
//
// 同一批文件合并为一个 multipart 请求提交：md 的「上传解析」需要把同批图片与
// md 关联起来（图片引用富解析、复制与改写依赖整批文件在同一次请求内落盘）。
// 每个文件仍有独立占位行；上传阶段共享 0-30%、解析阶段共享后端 30-100% 进度，
// 收到某文件的 file_result 即移除其占位行，避免与已落盘文件同时显示。
async function _uploadAssetEntries(targetDir, entries, dirs = []) {
  if (!entries.length && !dirs.length) return {uploaded: 0, skipped: [], paths: []};
  if (!currentSessionId) {
    return {uploaded: 0, skipped: entries.map(({file, name}) => ({
      name: name || (file && file.name) || '文件', reason: '请先选择会话'})), paths: []};
  }
  // 占位行定位：拖拽的 name 可能含相对子目录，占位行落在其最终所在目录
  const skipped = [];
  const plans = [];
  // 任务 id 需在占位行创建前确定：占位行随操作携带，删除占位行时据此取消
  const taskId = 'a' + Date.now().toString(36) + Math.random().toString(36).slice(2, 7);
  for (const {file, name} of entries) {
    const rel = String(name || (file && file.name) || '');
    const i = rel.lastIndexOf('/');
    const sub = i > 0 ? rel.slice(0, i) : '';
    const dir = targetDir ? (sub ? targetDir + '/' + sub : targetDir) : sub;
    const base = i > 0 ? rel.slice(i + 1) : rel;
    const upKey = (dir ? dir + '/' : '') + base;
    if (_assetsUploads.has(upKey)) {
      skipped.push({name: rel, reason: '同名文件正在上传中'});
      continue;
    }
    const up = {dir, base, rel, pct: 0, taskId};
    _assetsUploads.set(upKey, up);
    plans.push({file, rel, upKey, up, result: null});
  }
  if (!plans.length && !dirs.length) {
    renderAssetsTree();
    return {uploaded: 0, skipped, paths: []};
  }
  if (plans.length) renderAssetsTree();

  const sid = encodeURIComponent(currentSessionId);
  const fd = new FormData();
  fd.append('target_dir', targetDir);
  for (const p of plans) fd.append('files', p.file, p.rel);
  // 空目录清单：整棵目录为空时也要在资产根下创建出来
  if (dirs.length) fd.append('dirs', JSON.stringify(dirs));
  fd.append('task_id', taskId);
  // 「上传解析」开关状态：后端据此切换轻量/富解析档位
  fd.append('enhance', window._docParseEnhanced ? 'true' : 'false');

  const xhr = new XMLHttpRequest();
  return new Promise(resolve => {
    let readLen = 0, done = false, resultEv = null, errEv = null;
    const finish = (fallback) => {
      plans.forEach(p => {
        // 失败/取消的文件不留在选中集合，避免后续删除操作指向不存在的路径
        if (!p.result || !p.result.ok) _assetsSelected.delete(p.upKey);
        _assetsUploads.delete(p.upKey);
      });
      if (resultEv) _assetsTree = resultEv.tree;
      renderAssetsTree();
      const planned = new Set(plans.map(p => p.rel));
      const outSkipped = skipped.slice();
      const paths = [];
      for (const p of plans) {
        if (p.result && p.result.ok) {
          if (p.result.path) paths.push(p.result.path);
        } else if (p.result && p.result.skipped) {
          outSkipped.push(p.result.skipped);
        } else {
          const s = (resultEv && (resultEv.skipped || []).find(x => x.name === p.rel));
          outSkipped.push(s || {name: p.rel, reason: fallback});
        }
      }
      // zip 内部成员等不产生独立 file_result 的跳过项原样带回（避免与逐文件结果重复）
      for (const s of (resultEv ? (resultEv.skipped || []) : [])) {
        if (!planned.has(s.name)) outSkipped.push(s);
      }
      resolve({
        uploaded: resultEv ? (resultEv.uploaded || []).length : 0,
        dirsCreated: resultEv ? (resultEv.dirs_created || 0) : 0,
        // 用户主动取消（删除占位行）的文件不当作失败项提示
        skipped: outSkipped.filter(s => s && s.reason !== '已取消'),
        paths,
      });
    };
    // 流式读取后端 NDJSON 进度（解析阶段 30-100%）
    const drain = () => {
      const text = xhr.responseText || '';
      const chunk = text.slice(readLen);
      readLen = text.length;
      chunk.split('\n').forEach(line => {
        line = line.trim();
        if (!line) return;
        let ev; try { ev = JSON.parse(line); } catch (_) { return; }
        if (!ev || ev.task_id !== taskId) return;
        if (ev.type === 'progress') {
          for (const p of plans) {
            p.up.pct = Math.max(p.up.pct, Math.min(100, ev.pct));
            _updateAssetUploadRow(p.upKey);
          }
        } else if (ev.type === 'result') {
          done = true; resultEv = ev;
        } else if (ev.type === 'file_result') {
          const p = plans.find(x => x.rel === ev.name);
          if (p) p.result = ev;
        } else if (ev.type === 'aborted' || ev.type === 'error') {
          done = true; errEv = ev;
        }
      });
    };
    xhr.open('POST', `/api/assets/${sid}/upload`);
    xhr.upload.onprogress = e => {
      if (!e.lengthComputable) return;
      // 上传占 30%（整批共享真实上传进度）
      const pct = Math.min(30, Math.round(e.loaded / e.total * 30));
      for (const p of plans) {
        p.up.pct = Math.max(p.up.pct, pct);
        _updateAssetUploadRow(p.upKey);
      }
    };
    xhr.onprogress = drain;
    xhr.onload = () => {
      drain();
      if (!done) {
        // 非流式响应（如 507 disk_full）为纯 JSON：优先展示后端中文错误
        let msg = xhr.status === 200 ? '上传中断' : 'HTTP ' + xhr.status;
        try {
          const j = JSON.parse(xhr.responseText || '{}');
          if (j && j.error) msg = j.error;
        } catch (_) {}
        finish(msg);
      }
      else if (resultEv) finish('上传中断');
      else finish(errEv?.error || '上传中断');
    };
    xhr.onerror = () => finish('网络错误');
    xhr.send(fd);
  });
}

// Windows 桌面端「上传目录」：原生目录选择 + 原生侧递归投递，规避 WebView2 的
// 目录上传确认框。原生侧无法逐文件构造 File 对象，故不显示逐文件进度行，
// 完成后按返回的 result 事件刷新资产树并汇总提示。
async function _uploadDirNative(targetDir) {
  if (!currentSessionId) { showToast('请先选择会话', true); return; }
  showToast('正在上传目录…');
  let r;
  try {
    r = await window.pywebview.api.pick_upload_dir('assets', JSON.stringify({
      sid: currentSessionId,
      target_dir: targetDir,
      enhance: !!window._docParseEnhanced,
    }));
  } catch (e) { showToast('上传失败：' + e.message, true); return; }
  if (!r || r.cancelled) return;
  if (!r.ok) { showToast('上传失败：' + (r.error || '未知错误'), true); return; }
  let resultEv = null, errEv = null;
  for (const line of String(r.body || '').split('\n')) {
    const t = line.trim();
    if (!t) continue;
    let ev; try { ev = JSON.parse(t); } catch (_) { continue; }
    if (!ev) continue;
    if (ev.type === 'result') resultEv = ev;
    else if (ev.type === 'aborted' || ev.type === 'error') errEv = ev;
  }
  if (!resultEv) {
    showToast('上传失败：' + (errEv?.error || '未收到处理结果'), true);
    return;
  }
  _assetsTree = resultEv.tree;
  renderAssetsTree();
  const nUp = (resultEv.uploaded || []).length;
  const nDirs = resultEv.dirs_created || 0;
  const skipped = (resultEv.skipped || []).filter(s => s && s.reason !== '已取消');
  if (nUp) {
    let msg = `已上传 ${nUp} 个文件`;
    if (targetDir) msg += ` 到「${targetDir.split('/').pop()}」`;
    showToast(msg);
  } else if (nDirs) {
    showToast(`已上传 ${nDirs} 个目录`);
  } else {
    showToast('没有可上传的文件', true);
  }
  if (skipped.length) {
    const lines = skipped.map(s => `• ${s.name}：${s.reason}`).join('\n');
    setTimeout(() => {
      appConfirm(`以下文件上传失败/不支持，已跳过：\n\n${lines}`, { okText: '知道了' });
    }, 300);
  }
}

// 资产上传统一提交入口（右键菜单文件选择 & 外部拖拽共用）：上传成功后应用返回的资产树
// 并移除占位行；失败/跳过项汇总弹框告知。
async function _submitAssetsUpload(targetDir, entries) {
  // 空目录（dir）与文件分开提交：空目录不产生文件 part，但仍需在资产根下落盘
  const dirs = entries.filter(e => e && e.dir).map(e => e.dir);
  const files = entries.filter(e => e && e.file);
  if (!files.length && !dirs.length) { showToast('没有可上传的文件', true); return; }
  if (!currentSessionId) { showToast('请先选择会话', true); return; }
  const {uploaded: nUp, dirsCreated, skipped} = await _uploadAssetEntries(targetDir, files, dirs);
  if (nUp) {
    let msg = `已上传 ${nUp} 个文件`;
    if (targetDir) msg += ` 到「${targetDir.split('/').pop()}」`;
    showToast(msg);
  } else if (dirsCreated || dirs.length) {
    showToast(`已上传 ${dirsCreated || dirs.length} 个目录`);
  }
  // 有上传失败 / 不支持的文件时用页内确认框逐一告知
  if (skipped.length) {
    const lines = skipped.map(s => `• ${s.name}：${s.reason}`).join('\n');
    setTimeout(() => {
      appConfirm(`以下文件上传失败/不支持，已跳过：\n\n${lines}`, { okText: '知道了' });
    }, 300);
  }
}

// 占位行进度就地更新（不整树重绘）
function _updateAssetUploadRow(upKey) {
  const up = _assetsUploads.get(upKey);
  if (!up) return;
  const rows = document.querySelectorAll('#assetsTree .tree-row.asset-uploading');
  for (const row of rows) {
    if (row.dataset.upKey === upKey) {
      row.querySelector('.tree-label').textContent = `${up.base}（处理中: ${up.pct}%）`;
      return;
    }
  }
}

// 向指定目录的子节点片段末尾追加上传中占位行（灰色文件名 + 括号进度）。
// existingNames：树里已存在的同名文件，存在时跳过占位行（避免与已落盘文件重复显示）。
function _appendUploadPlaceholders(frag, parentPath, existingNames) {
  for (const [key, up] of _assetsUploads) {
    if (up.dir !== parentPath) continue;
    if (existingNames && existingNames.has(up.base)) continue;
    const row = document.createElement('div');
    row.className = 'tree-row asset-uploading'
      + (_assetsSelected.has(key) ? ' selected' : '');
    row.dataset.upKey = key;
    const toggle = document.createElement('span');
    toggle.className = 'tree-toggle';
    row.appendChild(toggle);
    const icon = document.createElement('span');
    icon.className = 'tree-icon';
    icon.innerHTML = treeIconSvg('file');
    row.appendChild(icon);
    const label = document.createElement('span');
    label.className = 'tree-label';
    label.textContent = `${up.base}（处理中: ${up.pct}%）`;
    row.appendChild(label);
    // 点击：选中（Shift 多选）——删除选中项即取消对应上传/解析
    row.addEventListener('click', (e) => {
      if (e.shiftKey) {
        if (_assetsSelected.has(key)) _assetsSelected.delete(key);
        else _assetsSelected.add(key);
      } else {
        _assetsSelected.clear();
        _assetsSelected.add(key);
      }
      renderAssetsTree();
    });
    // 右键：菜单只保留「取消上传」（由 _syncDownloadMenuVisibility 收敛）
    row.addEventListener('contextmenu', (e) => {
      e.preventDefault();
      e.stopPropagation();
      _assetsCtxPath = key;
      _assetsCtxType = 'file';
      _assetsCtxParent = up.dir;
      showAssetsCtxMenu(e.clientX, e.clientY);
    });
    frag.appendChild(row);
  }
}

// 资产上传：文件选择后走统一提交入口（webkitdirectory 在右键「上传文件」点击时
// 按运行环境补充，见菜单 action 处理；上传名取 webkitRelativePath 保留目录结构）
document.getElementById('assetsUploadInput').addEventListener('change', async (e) => {
  const input = e.target;
  const files = [...input.files];
  if (!files.length) return;
  const targetDir = input.dataset.targetDir || '';
  await _submitAssetsUpload(targetDir,
    files.map(f => ({file: f, name: f.webkitRelativePath || f.name})));
  input.value = '';
});

// 判断是否为「来自操作系统的外部文件拖拽」（而非资产树内部的移动）：
// 内部拖拽会携带 application/x-asset-file；外部拖拽带 Files 但无该标记。
function _isExternalFileDrop(e) {
  const dt = e.dataTransfer;
  if (!dt || !dt.types) return false;
  if (dt.types.includes('application/x-asset-file')) return false;
  return dt.types.includes('Files');
}

// 资产树内部拖拽是否为「复制」手势（对齐各平台文件管理器）：
//   macOS / WebKit(Safari)：按住 Option（Alt）；
//   Windows（含 Web 部署在 Windows 浏览器）：按住 Ctrl；
//   其他平台：Alt 或 Ctrl 任一均可。
function _isMacPlatform() {
  const p = ((navigator.userAgentData && navigator.userAgentData.platform)
    || navigator.platform || '').toLowerCase();
  return p.includes('mac') || p.includes('darwin');
}
function _isCopyDrag(e) {
  if (!e || !e.dataTransfer) return false;
  return _isMacPlatform() ? !!e.altKey : (!!e.ctrlKey || !!e.altKey);
}

// 提交资产树内部「移动 / 复制」操作；op='copy' 走复制接口，其余走移动接口。
// 成功后刷新树：复制时选中新副本并展开目标目录；移动保持原行为（清空选择+展开目标）。
async function _submitAssetTreeOp(paths, targetDir, op) {
  if (!currentSessionId || !Array.isArray(paths) || !paths.length) return;
  const sid = encodeURIComponent(currentSessionId);
  const isCopy = op === 'copy';
  const r = await fetch(`/api/assets/${sid}/${isCopy ? 'copy' : 'move'}`, {
    method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({paths, target_dir: targetDir})
  });
  const j = await r.json();
  if (!j.ok) { showToast(j.error || (isCopy ? '复制失败' : '移动失败'), true); return; }
  _assetsTree = j.tree;
  _assetsExpanded.add(targetDir);  // 展开目标目录以显示结果
  if (isCopy) {
    _assetsSelected = new Set(j.created || []);  // 选中刚复制出的副本
  } else {
    _assetsSelected.clear();
  }
  renderAssetsTree();
  if (j.errors && j.errors.length) {
    showToast(`部分失败：${j.errors.join('; ')}`, true);
  } else {
    const n = isCopy ? j.copied : j.moved;
    showToast(isCopy ? `已复制 ${n} 项` : `已移动 ${n} 项`);
  }
}

// 解析拖拽放置的目标目录（相对资产根，空串=根目录）：
//  - 落在目录行上        → 该目录；
//  - 落在文件行上        → 该文件所在目录；
//  - 落在面板空白区域    → 当前唯一选中的目录（否则根目录）。
function _assetDropTargetDir(e) {
  const row = e.target && e.target.closest ? e.target.closest('.tree-row') : null;
  if (row) {
    const p = row.dataset.path || '';
    if ((row.dataset.type || '') === 'dir') return p;
    const i = p.lastIndexOf('/');
    return i > 0 ? p.slice(0, i) : '';
  }
  const selDirs = [..._assetsSelected].filter(p => _isDirPath(p));
  return selDirs.length === 1 ? selDirs[0] : '';
}

// 递归读取拖拽进来的文件/目录，返回 [{file, relPath}]。
// 使用 webkitGetAsEntry 遍历目录，relPath 保留顶层条目名（拖入目录时含目录名）。
async function _collectDroppedFiles(dataTransfer) {
  const out = [];
  const items = [...dataTransfer.items].filter(it => it.kind === 'file');
  // 先在事件处理中同步取出 entry（items 列表可能在事件结束后失效）
  const topEntries = [];
  for (const it of items) {
    let entry = null;
    try { entry = it.webkitGetAsEntry ? it.webkitGetAsEntry() : null; } catch (_) { entry = null; }
    if (entry) topEntries.push(entry);
    else {
      const f = it.getAsFile ? it.getAsFile() : null;
      if (f) out.push({file: f, relPath: f.name});
    }
  }
  const readEntry = async (entry, path) => {
    const here = path ? path + '/' + entry.name : entry.name;
    if (entry.isFile) {
      const file = await new Promise((res, rej) => entry.file(res, rej));
      out.push({file, relPath: here});
    } else if (entry.isDirectory) {
      const reader = entry.createReader();
      const children = [];
      let batch;
      // readEntries 可能分批返回，循环读到空数组为止
      do {
        batch = await new Promise((res, rej) => reader.readEntries(res, rej));
        children.push(...batch);
      } while (batch.length);
      // 空目录也要保留：随上传请求一并创建，避免整棵空目录被静默丢弃
      if (!children.length) out.push({dir: here});
      for (const c of children) await readEntry(c, here);
    }
  };
  for (const entry of topEntries) await readEntry(entry, '');
  return out;
}

// 资产面板级拖拽：外部文件可放到任意目录行（行内放行）或空白区域（此处兜底）。
(function _bindExternalAssetDrop() {
  const panel = document.getElementById('assetsPanel');
  let depth = 0;
  panel.addEventListener('dragenter', (e) => {
    if (!_isExternalFileDrop(e)) return;
    depth++;
    panel.classList.add('ext-over');
  });
  panel.addEventListener('dragover', (e) => {
    if (_isExternalFileDrop(e)) {
      e.preventDefault();  // 允许放置
      e.dataTransfer.dropEffect = 'copy';
    } else if (e.dataTransfer && e.dataTransfer.types
               && e.dataTransfer.types.includes('application/x-asset-file')) {
      // 树内部拖拽到文件行/空白区域：允许放置，按修饰键显示移动/复制光标
      e.preventDefault();
      e.dataTransfer.dropEffect = _isCopyDrag(e) ? 'copy' : 'move';
    }
  });
  panel.addEventListener('dragleave', (e) => {
    if (!_isExternalFileDrop(e)) return;
    depth = Math.max(0, depth - 1);
    if (depth === 0) panel.classList.remove('ext-over');
  });
  panel.addEventListener('drop', async (e) => {
    // 资产树内部移动/复制（目录行上的释放已在行内处理并 stopPropagation）
    if (!_isExternalFileDrop(e) && e.dataTransfer
        && e.dataTransfer.types.includes('application/x-asset-file')) {
      e.preventDefault();
      e.stopPropagation();
      let paths;
      try { paths = JSON.parse(e.dataTransfer.getData('text/plain')); } catch (_) { return; }
      if (!Array.isArray(paths) || !paths.length || !currentSessionId) return;
      const targetDir = _internalDropDir(e, paths);
      await _submitAssetTreeOp(paths, targetDir, _isCopyDrag(e) ? 'copy' : 'move');
      return;
    }
    if (!_isExternalFileDrop(e)) return;
    e.preventDefault();
    e.stopPropagation();
    depth = 0;
    panel.classList.remove('ext-over');
    const targetDir = _assetDropTargetDir(e);
    let collected;
    try {
      collected = await _collectDroppedFiles(e.dataTransfer);
    } catch (err) {
      showToast('读取拖拽文件失败：' + err.message, true);
      return;
    }
    await _submitAssetsUpload(targetDir,
      collected.map(({file, relPath, dir}) =>
        dir ? {dir} : {file, name: relPath}));
  });
})();

// 内部拖拽落到文件行/面板空白处时的目标目录解析：
//  - 文件行 → 该文件所在目录（拖到同目录兄弟文件上=原地建「 副本」）；
//  - 空白区 → 所有拖拽项来自同一父目录时视为该目录（Finder 式原地副本手势），
//    来自不同目录则回退根目录。
function _internalDropDir(e, paths) {
  const row = e.target && e.target.closest ? e.target.closest('.tree-row') : null;
  if (row) {
    const p = row.dataset.path || '';
    if ((row.dataset.type || '') === 'dir') return p;
    const i = p.lastIndexOf('/');
    return i > 0 ? p.slice(0, i) : '';
  }
  const parents = paths.map(p => {
    const i = p.lastIndexOf('/');
    return i > 0 ? p.slice(0, i) : '';
  });
  return parents.length && parents.every(p => p === parents[0]) ? parents[0] : '';
}

// 资产下载：POST 拿到二进制响应后保存到用户选择的位置。
// 服务端可能远程部署，全程走 HTTP 传输，不依赖服务器本地路径。
// - 支持 showSaveFilePicker 的浏览器（Chrome/Edge）：弹出系统「另存为」对话框，
//   由用户自主选择保存位置与文件名（建议名预填为本次下载文件名）。
// - 不支持的浏览器（Firefox/Safari）或用户取消：回退为标准 <a download>，
//   文件进入浏览器默认下载目录（是否弹对话框取决于浏览器设置）。
// - 单个文件：直接下载（.md 原文件 / .md 转 .docx）
// - 多个文件或目录：服务端打包 ZIP 下载
// - outputDir 非空时，ZIP 内所有内容放入该目录下
async function downloadAssets(paths, fmt, outputDir) {
  if (!currentSessionId || !paths.length) return;
  if (_hasDownloadInFlight(currentSessionId)) {
    showToast('已有下载任务正在处理，请稍候');
    return;
  }
  const sid = encodeURIComponent(currentSessionId);
  const nDirs = paths.filter(p => _isDirPath(p)).length;
  const nFiles = paths.length - nDirs;
  const parts = [];
  if (nFiles) parts.push(`${nFiles} 个文件`);
  if (nDirs) parts.push(`${nDirs} 个目录`);
  let mdTexts = {};
  if (fmt === 'docx' && typeof buildMermaidExportOverrides === 'function') {
    try {
      mdTexts = await buildMermaidExportOverrides(paths);
      const nKeys = Object.keys(mdTexts).length;
      if (nKeys) showToast(`已预渲染 ${nKeys} 个文件的 Mermaid 图`);
    } catch (e) { console.warn('[assets] mermaid override failed:', e); mdTexts = {}; }
  }

  // ---- 1. 开打包任务（后台线程） ----
  let startResp;
  try {
    startResp = await fetch(`/api/assets/${sid}/download_start`, {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({paths, format: fmt, output_dir: outputDir || '', md_texts: mdTexts})
    });
  } catch (e) { showToast('下载失败：网络错误', true); return; }
  const startJ = await startResp.json().catch(() => ({ok: false, error: '启动任务失败'}));
  if (!startJ.ok) { showToast(startJ.error || '启动下载失败', true); return; }
  const taskId = startJ.task_id;
  _markDownload(currentSessionId, paths);
  const filename = startJ.dl_name || (fmt === 'docx' ? '下载.docx' : '下载.md');
  showToast((fmt === 'docx' ? '正在转换并打包 ' : '正在打包 ') + parts.join('、') + '… 0%');
  // 取消或失败时主动清后端 task 与临时 zip（不等 5 分钟 TTL）+ 释放前端防重标记
  const _cancelTask = () => {
    fetch(`/api/assets/${sid}/download_cancel?task_id=${taskId}`,
      {method: 'POST', keepalive: true}).catch(() => {});
    _unmarkDownload(currentSessionId);
  };

  // ---- 2. 轮询打包进度（200ms） ----
  let handle = null, writable = null;
  let packed = false, lastPct = -1, pywebviewTask = null;
  while (!packed) {
    let sj;
    try {
      const sr = await fetch(`/api/assets/${sid}/download_status?task_id=${taskId}`);
      sj = await sr.json();
    } catch (e) {
      _cancelTask(); showToast('下载失败：网络错误', true); return;
    }
    if (!sj.ok) { _cancelTask(); showToast(sj.error || '打包失败', true); return; }
    if (sj.status === 'error') { _cancelTask(); showToast('打包失败：' + (sj.error || '未知'), true); return; }
    if (sj.pct !== lastPct) {
      showToast((fmt === 'docx' ? '正在转换并打包 ' : '正在打包 ')
        + parts.join('、') + '… ' + sj.pct + '%');
      lastPct = sj.pct;
    }
    if (sj.status === 'ready') packed = true;
    else await new Promise(r => setTimeout(r, 200));
  }
  showToast('打包完成，正在下载…');

  // ---- 3. 选保存位置（优先 File System Access → pywebview 原生 → 回退） ----
  let savedPath = '', savedByPicker = false, savedViaPywebview = false;
  // 3a. showSaveFilePicker
  if (typeof window.showSaveFilePicker === 'function') {
    try {
      const ext = '.' + (filename.split('.').pop() || '');
      handle = await window.showSaveFilePicker({
        suggestedName: filename,
        types: [{ description: filename, accept: { 'application/octet-stream': [ext] } }]
      });
      savedPath = handle.name;
      savedByPicker = true;
    } catch (e) {
      if (e && e.name === 'AbortError') { _cancelTask(); showToast('已取消下载'); return; }
    }
  }
  // 3b. pywebview 原生保存框（接 task_id，Python 侧自己 result 拉并分块写）
  if (!savedByPicker && window.pywebview && window.pywebview.api) {
    try {
      pywebviewTask = window.pywebview.api.save_download_task(taskId, filename);
    } catch (e) {}
  }

  // ---- 4. 下载阶段 ----
  if (savedByPicker && handle) {
    // 4a. 浏览器 fetch + ReadableStream 算下载进度
    try {
      const resp = await fetch(`/api/assets/${sid}/download_result?task_id=${taskId}`);
      if (!resp.ok) { _cancelTask(); showToast('下载失败（HTTP ' + resp.status + '）', true); return; }
      const total = parseInt(resp.headers.get('Content-Length') || '0', 10);
      const reader = resp.body.getReader();
      writable = await handle.createWritable();
      let received = 0, chunk, lastDlPct = -1;
      while (!(chunk = await reader.read()).done) {
        await writable.write(chunk.value);
        received += chunk.value.length;
        if (total > 0) {
          const pct = Math.floor(received * 100 / total);
          if (pct !== lastDlPct) {
            showToast('正在下载… ' + pct + '%');
            lastDlPct = pct;
          }
        }
      }
      await writable.close();
      await reader.releaseLock();
    } catch (e) {
      if (writable) { try { await writable.close(); } catch (_) {} }
      _cancelTask(); showToast('下载失败：' + (e && e.message || String(e)), true);
      return;
    }
  } else if (pywebviewTask) {
    // 4b. pywebview 路径：Python 侧同步执行 result 下载，前端等 Promise
    showToast('正在下载…');
    try {
      const r = await pywebviewTask;
      if (r && r.ok) { savedPath = r.path; savedByPicker = true; savedViaPywebview = true; }
      else if (r && r.cancelled) { _cancelTask(); showToast('已取消下载'); return; }
      else { _cancelTask(); showToast('下载失败：' + (r && r.error || '未知'), true); return; }
    } catch (e) { _cancelTask(); showToast('下载失败：' + e.message, true); return; }
  } else {
    // 4c. 回退：直接 fetch result + createObjectURL 让浏览器存默认目录
    try {
      const resp = await fetch(`/api/assets/${sid}/download_result?task_id=${taskId}`);
      if (!resp.ok) { _cancelTask(); showToast('下载失败（HTTP ' + resp.status + '）', true); return; }
      const blob = await resp.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url; a.download = filename;
      document.body.appendChild(a); a.click(); a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (e) { _cancelTask(); showToast('下载失败：' + e.message, true); return; }
  }

  // ---- 5. 收尾 ----
  _unmarkDownload(currentSessionId);
  const zipped = !(paths.length === 1 && nFiles === 1 && !outputDir);
  showToast((fmt === 'docx' ? '已下载 ' : '已下载 ') + parts.join('、')
    + (zipped ? '（ZIP 压缩包）' : '')
    + (savedByPicker ? ` → ${savedPath}` : '（已下载至默认下载目录）'));
}

// 资产边栏宽度拖拽（把手样式与聊天输入框把手一致，方向为竖向 col-resize）
(function initAssetsResize() {
  const MIN_W = 100;
  const MAX_RATIO = 0.6;
  const DEFAULT_W = 320;   // 折叠后双击还原的兜底宽度
  const CHAT_MIN_W = 28;   // 普通模式聊天区最小宽度（与协作模式 EDITOR_MAIN_MIN 一致）
  const root = document.documentElement;
  const resizer = document.getElementById('assetsResizer');
  if (!resizer) return;

  function applyWidth(w) {
    // 上限同时受左侧边栏宽度约束：窗口 − 侧边栏 − 聊天区最小宽度，
    // 保证普通模式下聊天区 ≥ 28px，左右把手不会重合卡死
    const sidebarW = parseFloat(getComputedStyle(root).getPropertyValue('--sidebar-width')) || 0;
    const maxW = Math.min(Math.floor(window.innerWidth * MAX_RATIO), window.innerWidth - sidebarW - CHAT_MIN_W);
    w = Math.max(0, Math.min(w, maxW));
    const prev = parseFloat(root.style.getPropertyValue('--assets-width')) || 0;
    root.style.setProperty('--assets-width', w + 'px');
    // 折叠打标：整棵 display:none 清除 WebKit 挤压到 0 的重绘残留（见 app-core.js）
    if (typeof onAssetsWidthChange === 'function') onAssetsWidthChange(w);
    // 面板从折叠→展开时自动刷新文件树（拾取外部新增的文件）
    if (prev === 0 && w > 0) {
      setTimeout(loadAssetsTree, 100);
    }
    return w;
  }

  function currentWidth() {
    return parseFloat(getComputedStyle(root).getPropertyValue('--assets-width')) || 0;
  }
  // 上一次非 0 宽度：优先持久化值（折叠状态下重启 App 也能还原），否则兜底默认值
  function lastNonZeroWidth() {
    const saved = parseInt(_layoutData && _layoutData.assets_last_width, 10);
    return (!isNaN(saved) && saved > 0) ? saved : DEFAULT_W;
  }

  // 恢复由 applyLayout() 统一处理

  let startX = 0, startW = 0;
  let dragMoved = false;
  let dragMovedAt = 0;
  function onDown(e) {
    if (e.type === 'mousedown' && e.button !== 0) return;
    startX = (e.touches ? e.touches[0].clientX : e.clientX);
    startW = currentWidth();
    dragMoved = false;
    resizer.classList.add('dragging');
    document.body.classList.add('assets-resizing');
    e.preventDefault();
  }
  function onMove(e) {
    if (!resizer.classList.contains('dragging')) return;
    const clientX = (e.touches ? e.touches[0].clientX : e.clientX);
    if (Math.abs(clientX - startX) > 4) dragMoved = true;
    const w = applyWidth(startW - (clientX - startX));  // 向左拖增宽
    _layoutData.assets_width = w; saveLayout();
  }
  function onUp() {
    if (!resizer.classList.contains('dragging')) return;
    resizer.classList.remove('dragging');
    document.body.classList.remove('assets-resizing');
    if (dragMoved) {
      dragMovedAt = Date.now();
      // 拖拽结束时宽度 > 0：记住，供下次双击折叠后还原
      const w = currentWidth();
      if (w > 0) _layoutData.assets_last_width = Math.round(w);
    }
    saveLayoutNow();
  }
  // 双击把手：当前宽度 > 0 → 折叠为 0（并记住当前宽度）；已折叠 → 还原为上一次宽度。
  // 拖拽结束后的短时间内忽略浏览器补发的 dblclick，避免"拖完自动折叠"
  resizer.addEventListener('dblclick', (e) => {
    if (Date.now() - dragMovedAt < 400) return;
    const cur = currentWidth();
    let target;
    if (cur > 0) {
      _layoutData.assets_last_width = Math.round(cur);
      target = 0;
    } else {
      target = lastNonZeroWidth();
    }
    const w = applyWidth(target);
    _layoutData.assets_width = w;
    saveLayoutNow();
    e.preventDefault();
  });
  resizer.addEventListener('mousedown', onDown);
  document.addEventListener('mousemove', onMove);
  document.addEventListener('mouseup', onUp);
  resizer.addEventListener('touchstart', onDown, { passive: false });
  document.addEventListener('touchmove', onMove, { passive: true });
  document.addEventListener('touchend', onUp);
  window.addEventListener('resize', () => {
    applyWidth(currentWidth());
  });
})();


// ===== 资产文件名搜索（支持 * ? 通配符）=====
// 扁平化资产树：收集全部文件（不含目录），path 为相对会话资产根目录的路径
function _flattenAssetFiles(nodes, parentPath, out) {
  for (const node of nodes || []) {
    const path = parentPath ? `${parentPath}/${node.name}` : node.name;
    if (node.type === 'dir') _flattenAssetFiles(node.children, path, out);
    else out.push({ name: node.name, path });
  }
  return out;
}

// 按当前关键词刷新结果面板；关键词为空时隐藏面板
function renderAssetsSearchResults() {
  const box = document.getElementById('assetsSearchResults');
  const list = document.getElementById('assetsSearchResultsList');
  if (!box || !list) return;
  if (!_assetsSearchQuery) {
    box.hidden = true;
    list.innerHTML = '';
    _assetsSearchMatches = [];
    return;
  }
  _assetsSearchMatches = _flattenAssetFiles(_assetsTree, '', [])
    .filter(f => matchWildcard(f.name, _assetsSearchQuery));
  box.hidden = false;
  if (!_assetsSearchMatches.length) {
    list.innerHTML = `<div class="assets-search-empty">没有匹配“${escapeHtml(_assetsSearchQuery)}”的文件</div>`;
    return;
  }
  list.innerHTML = _assetsSearchMatches.map((f, i) => {
    const dir = f.path.includes('/') ? f.path.slice(0, f.path.lastIndexOf('/')) : '根目录';
    return `<div class="assets-search-item" data-i="${i}" title="${escapeHtml(f.path)}">
      <span class="assets-search-name">${escapeHtml(f.name)}</span>
      <span class="assets-search-path">${escapeHtml(dir)}</span>
    </div>`;
  }).join('');
  list.querySelectorAll('.assets-search-item').forEach(el => {
    el.addEventListener('dblclick', () => {
      const f = _assetsSearchMatches[Number(el.dataset.i)];
      if (f) revealAssetInTree(f.path);
    });
  });
}

// 双击搜索结果：展开文件所在目录，并在资产树中选中该文件
function revealAssetInTree(path) {
  const parts = path.split('/');
  _assetsRootExpanded = true;
  let acc = '';
  for (let i = 0; i < parts.length - 1; i++) {
    acc = acc ? `${acc}/${parts[i]}` : parts[i];
    _assetsExpanded.add(acc);
  }
  _assetsSelected.clear();
  _assetsSelected.add(path);
  renderAssetsTree();
  const row = [...document.querySelectorAll('#assetsTree .tree-row')]
    .find(r => r.dataset.path === path);
  if (row) row.scrollIntoView({ block: 'nearest' });
}

(function setupAssetsSearch() {
  const input = document.getElementById('assetsSearchInput');
  const box = document.getElementById('assetsSearch');
  const clearBtn = document.getElementById('assetsSearchClear');
  const panel = document.getElementById('assetsSearchResults');
  const grip = document.getElementById('assetsSearchResultsGrip');
  if (!input || !box || !panel || !grip) return;

  function apply() {
    _assetsSearchQuery = input.value.trim();
    box.classList.toggle('has-text', input.value.length > 0);
    renderAssetsSearchResults();
  }
  input.addEventListener('input', apply);
  clearBtn.addEventListener('click', () => {
    input.value = '';
    apply();
    input.focus();
  });
  // Esc 清空搜索并收起结果面板
  input.addEventListener('keydown', e => {
    if (e.key === 'Escape' && input.value) {
      input.value = '';
      apply();
    }
  });

  // 结果面板高度拖拽：拖动上沿，向上为增高；上限与 CSS 的 max-height 一致
  let startY = 0, startH = 0;
  function onDown(e) {
    if (e.type === 'mousedown' && e.button !== 0) return;
    startY = e.touches ? e.touches[0].clientY : e.clientY;
    startH = panel.getBoundingClientRect().height;
    grip.classList.add('dragging');
    document.body.classList.add('assets-search-resizing');
    e.preventDefault();
  }
  function onMove(e) {
    if (!grip.classList.contains('dragging')) return;
    const clientY = e.touches ? e.touches[0].clientY : e.clientY;
    const maxH = Math.round(window.innerHeight * 0.6);
    const h = Math.max(60, Math.min(maxH, startH + (startY - clientY)));
    panel.style.height = h + 'px';
  }
  function onUp() {
    if (!grip.classList.contains('dragging')) return;
    grip.classList.remove('dragging');
    document.body.classList.remove('assets-search-resizing');
  }
  grip.addEventListener('mousedown', onDown);
  document.addEventListener('mousemove', onMove);
  document.addEventListener('mouseup', onUp);
  grip.addEventListener('touchstart', onDown, { passive: false });
  document.addEventListener('touchmove', onMove, { passive: true });
  document.addEventListener('touchend', onUp);
})();
