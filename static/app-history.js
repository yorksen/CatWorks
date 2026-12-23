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
// ===== 历史记录 =====
async function loadHistory() {
  try {
    const resp = await fetch('/api/history');
    const data = await resp.json();
    renderHistory(data.history || []);
  } catch (e) { console.error(e); }
}

function renderHistory(history) {
  const el = document.getElementById('history');
  if (!el) return;  // 聊天界面无历史面板，静默忽略
  if (!history.length) {
    el.innerHTML = '<div class="history-empty">暂无历史提问</div>';
    return;
  }
  el.innerHTML = history.map((q, i) =>
    `<div class="history-item" onclick="pickHistory(${i})">
       <span class="q-text">${escapeHtml(q)}</span>
       <button class="del-btn" onclick="event.stopPropagation(); delHistory(${i})" title="删除">×</button>
     </div>`
  ).join('');
}

function escapeHtml(s) {
  const div = document.createElement('div');
  div.textContent = s;
  return div.innerHTML;
}

async function pickHistory(index) {
  const resp = await fetch('/api/history');
  const data = await resp.json();
  const history = data.history || [];
  if (history[index]) {
    document.getElementById('query').value = history[index];
    ask();
  }
}

async function delHistory(index) {
  const resp = await fetch(`/api/history/${index}`, {method: 'DELETE'});
  const data = await resp.json();
  renderHistory(data.history || []);
}

// ===== 原始文件侧边栏（选择 / 全选 / 删除 / 重建 / 停止）=====
let rawFiles = [];
let rawFileSizes = {};         // 文件名 -> 字节大小（附件卡片元信息用）
let indexedMap = {};           // 文件名 -> 索引是否完整建立（false 显示灰色）
let selectMode = false;        // 选择模式：文件名左侧显示圆框
const selected = new Set();    // 已选中文件名
let fileFilter = '';           // 文件搜索关键词（小写，空=显示全部）
let activeDocName = '';        // 当前在文档查看页浏览的知识库文件名（列表高亮用）
let rebuilding = false;        // 重建任务进行中
let rebuildFiles = {};         // 重建任务的逐文件状态（name -> {status}）
let pollTimer = null;
let toastTimer = null;

function showToast(msg, isError) {
  const el = document.getElementById('toast');
  el.textContent = msg;
  el.className = 'toast show' + (isError ? ' error' : '');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { el.className = 'toast'; }, 6000);
}

// 自定义 prompt 模态框——替代 window.prompt()。
// pywebview 的 WKWebView 未实现 runJavaScriptTextInputPanelWithPrompt 委托，
// 且补委托时 pyobjc 无法正确调用 NSString 参数的 completion handler，会导致
// CompletionHandlerCallChecker 断言崩溃。这里用纯 HTML 模态框绕开。
function appPrompt(message, defaultValue) {
  return new Promise(resolve => {
    const overlay = document.createElement('div');
    overlay.className = 'modal-overlay';
    overlay.innerHTML =
      '<div class="modal-box">' +
        '<div class="modal-msg">' + escapeHtml(message) + '</div>' +
        '<input type="text" class="modal-input" />' +
        '<div class="modal-btns">' +
          '<button class="modal-btn ok" type="button">确定</button>' +
          '<button class="modal-btn cancel" type="button">取消</button>' +
        '</div>' +
      '</div>';
    document.body.appendChild(overlay);
    const input = overlay.querySelector('.modal-input');
    input.value = defaultValue || '';
    const close = (val) => { overlay.remove(); resolve(val); };
    overlay.querySelector('.ok').onclick = () => close(input.value);
    overlay.querySelector('.cancel').onclick = () => close(null);
    input.addEventListener('keydown', e => {
      if (e.key === 'Enter') close(input.value);
      else if (e.key === 'Escape') close(null);
    });
    setTimeout(() => input.focus(), 10);
  });
}

async function loadRawFiles() {
  try {
    const resp = await fetch('/api/raw_files');
    const data = await resp.json();
    rawFiles = data.files || [];
    rawFileSizes = data.sizes || {};
    indexedMap = data.indexed || {};
    // 清理已不存在文件的选中态
    for (const n of [...selected]) if (!rawFiles.includes(n)) selected.delete(n);
    renderRawFiles();
  } catch (e) { console.error(e); }
}

// 最近一次知识库列表的渲染签名（文件清单/索引态/重建态/勾选/选中高亮/筛选词）。
// renderRawFiles 为 innerHTML 全量重建：重建索引期间 pollRebuildStatus 每 1.5s
// 调用一次，而多数轮询周期里列表项状态并未变化（仅进度计数变化，显示在状态栏）；
// 重复重建会销毁正被 :hover 的条目节点，导致 hover 灰底规律性闪烁。签名一致时跳过。
let _rawListRenderSig = '';

function renderRawFiles() {
  // 先无条件同步编辑按钮文字与工具条显隐：空列表 / 无匹配时下方会提前结束，
  // 若放在末尾会因提前 return 而不执行，导致切换编辑模式后按钮与工具条不更新
  updateToolbar();
  const el = document.getElementById('sbList');
  const cnt = document.getElementById('sbCount');
  if (cnt) cnt.textContent = rawFiles.length;
  // 按搜索关键词筛选（大小写不敏感，支持 * ? 通配符）；空关键词显示全部
  const filtered = fileFilter
    ? rawFiles.filter(n => matchWildcard(n, fileFilter))
    : rawFiles;
  // 渲染输入签名：覆盖所有影响条目 HTML 的状态
  const sig = JSON.stringify({
    filter: fileFilter || '',
    mode: selectMode ? 1 : 0,
    rebuilding: rebuilding ? 1 : 0,
    active: activeDocName || '',
    picked: [...selected].sort(),
    files: rawFiles,
    indexed: rawFiles.map(n => (indexedMap[n] === false ? 0 : 1)),
    visible: filtered,
    statuses: filtered.map(n => ((rebuildFiles[n] || {}).status) || ''),
  });
  // 签名一致且现有条目数吻合：保留节点（含 :hover 态），不重建
  if (sig === _rawListRenderSig) {
    const expectItems = filtered.length;
    if (el.querySelectorAll('.sb-item').length === expectItems) return;
    if (!expectItems && el.querySelector('.sb-empty')) return;
  }
  _rawListRenderSig = sig;
  if (!rawFiles.length) {
    el.innerHTML = '<div class="sb-empty">Raw 目录暂无文件</div>';
    return;
  }
  if (!filtered.length) {
    el.innerHTML = `<div class="sb-empty">没有匹配“${escapeHtml(fileFilter)}”的文件</div>`;
    return;
  }
  el.innerHTML = filtered.map((name) => {
    const i = rawFiles.indexOf(name);  // 取原始索引，保证点击/拖拽仍指向正确项
    const cls = ['sb-item'];
    if (selectMode) cls.push('selectable');
    if (selected.has(name)) cls.push('selected');
    if (name === activeDocName) cls.push('active');
    const st = rebuildFiles[name] && rebuildFiles[name].status;
    if (st && st !== 'queued') cls.push('st-' + st);
    // 重建批次内尚未完成（排队/处理中/失败/停止）的文件索引视为未就绪 → 灰色；
    // 注意：不依赖 rebuilding 全局布尔，只要状态表里还有 stopped/failed 条目就应
    // 保持灰色——running_count 归零后这些条目的半成品知识依然不完整
    const inFlight = st &&
      (st === 'queued' || st === 'running' || st === 'failed' || st === 'stopped');
    const unindexed = indexedMap[name] === false || inFlight;
    // 悬停提示：失败原因（重建后仍保留红色标记时可见）> 停止提示 > 未索引说明
    let nameTitle = escapeHtml(name);
    if (st === 'failed') {
      const d = (rebuildFiles[name].detail || '').trim();
      nameTitle += '&#10;解析失败' + (d ? '：' + escapeHtml(d) : '') +
        '&#10;可重新勾选该文件重建';
    } else if (st === 'stopped') {
      const d = (rebuildFiles[name].detail || '').trim();
      nameTitle += '&#10;已停止构建' + (d ? '：' + escapeHtml(d) : '') +
        '&#10;知识库中该文件内容不完整，可重新勾选后重建';
    } else if (unindexed) {
      nameTitle += '&#10;索引未建立，重建后可恢复';
    }
    return `<div class="${cls.join(' ')}" data-i="${i}" draggable="true" title="${selectMode ? '' : '双击打开，或拖到下方聊天框作为问答上下文'}">
       <span class="sb-check">${selected.has(name) ? '✓' : ''}</span>
       <span class="sb-name${unindexed ? ' unindexed' : ''}" title="${nameTitle}">${escapeHtml(name)}</span>
       ${st === 'running' ? '<span class="sb-spinner" title="重建中"></span>' : ''}
       <button class="sb-menu-btn" data-name="${escapeHtml(name)}" title="更多操作">⋯</button>
     </div>`;
  }).join('');
}

// 设置「当前浏览文档」高亮：精确匹配列表文件名；召回打开的是分页 source md
// （<文档名>_<扩展名>_page_N.md，如 a_docx_page_001.md）时先按「stem_扩展名」
// 匹配原始文件，再兼容旧命名（<文档名>_page_N.md）按 stem 匹配。空名清除高亮
function setActiveDocHighlight(name) {
  activeDocName = '';
  if (name) {
    if (rawFiles.includes(name)) {
      activeDocName = name;
    } else {
      const tagged = name.replace(/_page_\d+\.md$/i, '').toLowerCase();
      const legacyStem = tagged.replace(/\.[^.]+$/, '');
      activeDocName = rawFiles.find(f => {
        const m = f.match(/^(.*)\.([^.]+)$/);
        return m && (m[1] + '_' + m[2]).toLowerCase() === tagged;
      }) || rawFiles.find(f =>
        f.replace(/\.[^.]+$/, '').toLowerCase() === legacyStem) || '';
    }
  }
  renderRawFiles();
}

function setStatus(text) {
  document.getElementById('sbStatusText').innerHTML = text;
}

function baseStatus() {
  // 非编辑模式提示「双击打开」；编辑模式为勾选操作，改显示已选数量
  const suffix = selectMode
    ? (selected.size ? ` · 已选 ${selected.size} 个` : '')
    : '(双击打开)';
  setStatus(`共 <span id="sbCount">${rawFiles.length}</span> 个文件${suffix}`);
}

// 文件搜索框：输入即时筛选，清空恢复全部
(function setupFileSearch() {
  const input = document.getElementById('sbSearchInput');
  const box = document.getElementById('sbSearch');
  const clearBtn = document.getElementById('sbSearchClear');
  // 搜索条件不跨刷新持久化：WKWebView/浏览器可能恢复上次输入的表单值，
  // 启动时显式清空，避免出现「框里有字但列表未筛选」的错位状态
  input.value = '';
  box.classList.remove('has-text');
  fileFilter = '';
  input.addEventListener('input', () => {
    fileFilter = input.value.trim().toLowerCase();
    box.classList.toggle('has-text', input.value.length > 0);
    renderRawFiles();
    baseStatus();
  });
  clearBtn.addEventListener('click', () => {
    input.value = '';
    fileFilter = '';
    box.classList.remove('has-text');
    input.focus();
    renderRawFiles();
    baseStatus();
  });
  // Esc 清空搜索
  input.addEventListener('keydown', e => {
    if (e.key === 'Escape' && input.value) {
      input.value = '';
      fileFilter = '';
      box.classList.remove('has-text');
      renderRawFiles();
      baseStatus();
    }
  });
})();

// 界面状态统一收口：
// - 工具条（全选/添加/删除/重建/停止）仅在编辑模式显示
// - 编辑按钮文字在 编辑/完成 间切换；全选链接文字在 全选/反选 间切换
// - 删除永不硬拒绝（后端协作式停止 + 级联清理）
// - 重建按钮：选中中至少一个非 running/queued 时可用（已在跑的后端会自动先停）
// - 停止按钮：无选中时无效；选中中至少一个 running/queued 时可用（仅停选中文件）
function updateToolbar() {
  const activeRunning = Object.values(rebuildFiles).some(
    f => f.status === 'running' || f.status === 'queued');
  const on = selectMode || activeRunning;
  document.getElementById('sidebar').classList.toggle('editing', on);
  const btnEdit = document.getElementById('btnEdit');
  btnEdit.textContent = selectMode ? '完成' : '编辑';
  btnEdit.classList.toggle('active', selectMode);
  const btnAll = document.getElementById('btnSelectAll');
  const visible = fileFilter
    ? rawFiles.filter(n => matchWildcard(n, fileFilter))
    : rawFiles;
  btnAll.textContent = (visible.length > 0 && visible.every(n => selected.has(n))) ? '反选' : '全选';
  const btnDelete = document.getElementById('btnDelete');
  btnDelete.classList.toggle('disabled', selected.size === 0);
  const btnRebuild = document.getElementById('btnRebuild');
  const hasNonRunning = [...selected].some(
    n => !(rebuildFiles[n] && (rebuildFiles[n].status === 'running' || rebuildFiles[n].status === 'queued')));
  btnRebuild.classList.toggle('disabled', selected.size === 0 || !hasNonRunning);
  const btnStop = document.getElementById('btnStop');
  const hasRunningInSelection = [...selected].some(
    n => rebuildFiles[n] && (rebuildFiles[n].status === 'running' || rebuildFiles[n].status === 'queued'));
  // 无选中时停止按钮无效；有选中时需选中中至少一个 running/queued
  btnStop.classList.toggle('disabled', selected.size === 0 || !hasRunningInSelection);
}

// 文件行点击：编辑模式下单击切换选中；非编辑模式下不响应（双击才打开文档）
// 菜单按钮点击单独处理，不触发选中逻辑
document.getElementById('sbList').addEventListener('click', e => {
  if (e.target.closest('.sb-menu-btn')) {
    const btn = e.target.closest('.sb-menu-btn');
    e.stopPropagation();
    const name = btn.dataset.name;
    if (!name) return;
    if (_sbMenuName === name && sbCtxMenu.classList.contains('show')) {
      hideSbMenu();
      return;
    }
    const rect = btn.getBoundingClientRect();
    showSbMenu(name, rect.left, rect.bottom + 4);
    return;
  }
  const item = e.target.closest('.sb-item');
  if (!item) return;
  const name = rawFiles[Number(item.dataset.i)];
  if (!name) return;
  if (selectMode) {
    if (selected.has(name)) selected.delete(name); else selected.add(name);
    renderRawFiles();
    baseStatus();
  }
});

// 非编辑模式下双击文件行打开文档内容查看页
document.getElementById('sbList').addEventListener('dblclick', e => {
  if (selectMode) return;  // 编辑模式下双击仅用于选中，不打开文档
  if (e.target.closest('.sb-menu-btn')) return;  // 菜单按钮双击不打开文档
  const item = e.target.closest('.sb-item');
  if (!item) return;
  const name = rawFiles[Number(item.dataset.i)];
  // 方案 B：queued/running 时不打开——后台正在解析/重写 source，
  // 打开大概率读到残缺分页（PDF/Word 逐页写）
  const st = rebuildFiles[name] && rebuildFiles[name].status;
  if (st === 'running' || st === 'queued') {
    showToast('文件正在解析中，请稍候再查看', true);
    return;
  }
  if (name) openDocView(name);
});

// ===== 知识库列表行内菜单按钮（打开 / 删除 / 重建 / 停止）=====
// 重构后：单文件操作独立于全局状态
// - 删除：永不硬拒绝（后端协作式停止 + 级联清理）
// - 重建：该文件若正在 running/queued 则显示「停止」而非「重建」，否则反之
// - 停止：仅当该文件正在 running/queued 时可用
let _sbMenuName = null;
const sbCtxMenu = document.getElementById('sbCtxMenu');
function showSbMenu(name, x, y) {
  _sbMenuName = name;
  const st = rebuildFiles[name] && rebuildFiles[name].status;
  const isActive = st === 'running' || st === 'queued';
  sbCtxMenu.querySelector('[data-action="rebuild"]').style.display = isActive ? 'none' : '';
  sbCtxMenu.querySelector('[data-action="stop"]').style.display = isActive ? '' : 'none';
  // 方案 B：queued/running 时禁用打开按钮——后台正在解析/重写 source，
  // 打开大概率读到残缺分页（PDF/Word 逐页写）
  sbCtxMenu.querySelector('[data-action="open"]').disabled = isActive;
  // 删除永不硬拒绝
  const delBtn = sbCtxMenu.querySelector('[data-action="delete"]');
  delBtn.disabled = false;
  const mp = window.menuPosFromRect ? window.menuPosFromRect(x, y) : { x: x, y: y };
  window.showMenuAt(sbCtxMenu, mp.x, mp.y);
}
function hideSbMenu() { sbCtxMenu.classList.remove('show'); _sbMenuName = null; }
document.addEventListener('click', e => {
  if (!sbCtxMenu.contains(e.target) && !e.target.closest('.sb-menu-btn')) hideSbMenu();
});
sbCtxMenu.querySelectorAll('button').forEach(btn => {
  btn.addEventListener('click', async () => {
    const action = btn.dataset.action;
    const name = _sbMenuName;
    hideSbMenu();
    if (!name) return;
    if (action === 'open') {
      openDocView(name);
    } else if (action === 'copy-name') {
      await _copyText(name, '已复制');
    } else if (action === 'delete') {
      const ok = await appConfirm(
        `确认删除文件「${name}」？\n\n将级联删除 pipeline 为其建立的全部数据，该操作不可恢复。`,
        { okText: '删除', danger: true }
      );
      if (!ok) return;
      try {
        const resp = await fetch('/api/raw_files/delete_batch', {
          method: 'POST', headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({files: [name]}),
        });
        const data = await resp.json().catch(() => ({}));
        if (data.succeeded) showToast('删除完成');
        else showToast('删除失败：' + ((data.results || [{}])[0].error || '未知原因'), true);
        selected.delete(name);
        // 若正在浏览被删除的知识库文件，自动关闭文档并回到聊天页（与资产删除行为一致）
        if (data.succeeded && typeof closeDocViewIfDeleted === 'function') {
          closeDocViewIfDeleted([name]);
        }
        loadRawFiles();
        baseStatus();
      } catch (err) { showToast('删除失败：' + err.message, true); }
    } else if (action === 'rebuild') {
      const ok = await appConfirm(
        `将为文件「${name}」重建数据（解析 → 提取实体/概念 → 链接 → 索引库 → 向量库）。\n\n确认开始？`,
        { okText: '开始重建' }
      );
      if (!ok) return;
      try {
        const resp = await fetch('/api/rebuild', {
          method: 'POST', headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({files: [name]}),
        });
        const data = await resp.json().catch(() => ({}));
        if (!resp.ok || !data.ok) { showToast('无法启动重建：' + (data.message || resp.status), true); return; }
        showToast(data.message || '重建已开始');
        startPolling();
      } catch (err) { showToast('无法启动重建：' + err.message, true); }
    } else if (action === 'stop') {
      const payload = JSON.stringify({files: [name]});
      const doStop = async () => {
        const resp = await fetch('/api/rebuild/stop', {
          method: 'POST', headers: {'Content-Type': 'application/json'},
          body: payload,
        });
        return await resp.json().catch(() => ({}));
      };
      try {
        let data;
        try {
          data = await doStop();
        } catch (err) {
          await new Promise(r => setTimeout(r, 300));
          data = await doStop();
        }
        const stopped = (data.stopped || []).length;
        showToast(stopped > 0 ? `已请求停止「${name}」（当前处理完后停止）` : '该文件不在重建中');
      } catch (err) { showToast('停止请求失败：' + err.message, true); }
    }
  });
});

