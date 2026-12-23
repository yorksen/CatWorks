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
// ============ 多会话管理 ============

// Tab 切换：会话 / 文件
function switchTab(tab) {
  document.querySelectorAll('.sb-vtab[data-tab]').forEach(b => b.classList.toggle('active', b.dataset.tab === tab));
  document.getElementById('paneSessions').classList.toggle('active', tab === 'sessions');
  document.getElementById('paneFiles').classList.toggle('active', tab === 'files');
}
document.querySelectorAll('.sb-vtab[data-tab]').forEach(btn => {
  btn.addEventListener('click', () => switchTab(btn.dataset.tab));
});

// 拉取会话列表；一个会话都没有时自动补建一个「空会话」
async function loadSessions() {
  try {
    let r = await fetch('/api/sessions');
    let j = await r.json();
    sessions = j.sessions || [];
    if (!sessions.length) {
      const cr = await fetch('/api/sessions', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ name: '空会话' })
      });
      const cj = await cr.json();
      if (cj.ok) {
        currentSessionId = cj.session.id;
        sessions = [cj.session];
        saveLastSession();
        applyInputPrefs({});   // 自动补建的空会话使用默认配置
      }
    }
    renderSessions();
    // 启动时自动打开会话：优先恢复上次 UI 偏好里的 sessionId（后端还在就直接选中）；
    // 否则兜底第一个。保证 currentSessionId 永远有值，拖外部文件等操作不会丢失 key。
    if (!currentSessionId && sessions.length) {
      const pref = (window.__UI_PREFS || {}).sessionId;
      const pick = pref && sessions.some(s => s.id === pref) ? pref : sessions[0].id;
      await openSession(pick);
    }
    loadAssetsTree();
    // 补全全局未保存会话（会话列表星号）
    if (typeof refreshDirtySessions === 'function') refreshDirtySessions();
  } catch (e) { console.error('加载会话列表失败', e); }
}

// 重放存储的事件，重建含工具调用块与生成图片卡片的 AI 回复气泡。
// 直接复用 applyStreamEvent：实时流式与会话恢复的渲染规则必须保持一致，
// 否则新增的图片卡片等呈现只会在实时回答里出现，恢复会话后丢失。
function replayMsg(msgId, events, ts) {
  const bubble = appendAiBubble(msgId, ts);
  const rec = {
    sid: currentSessionId, mid: msgId, bubble,
    curBlock: document.createElement('div'),
    ansRaw: '', finalAnswer: false, imgProg: [], videoProg: [],
  };
  rec.curBlock.className = 'msg-reasoning';
  bubble.appendChild(rec.curBlock);

  // 重放标记：图像工具耗时只使用事件中已持久化的 imgElapsed，不按当前时刻重算
  rec.replaying = true;
  try {
    // 任务白板快照按事件逐份存了历史：重放时只需最后一份（面板状态终值），
    // 否则一条消息会触发数十次整面板重绘
    let lastSnap = -1;
    for (let i = 0; i < events.length; i++) {
      if (events[i] && events[i].type === 'task_run_snapshot') lastSnap = i;
    }
    for (let i = 0; i < events.length; i++) {
      const ev = events[i];
      if (ev.type === 'done') continue;
      if (ev.type === 'task_run_snapshot' && i !== lastSnap) continue;
      applyStreamEvent(rec, ev);
    }
  } finally {
    rec.replaying = false;
  }
  _stopImageProgress(rec);
  // 未收到 finalize_answer 时移除末尾空块
  if (!rec.finalAnswer && rec.curBlock && !rec.curBlock.textContent.trim()) {
    rec.curBlock.remove();
  }
  // 移除残留的 cursor 类
  bubble.querySelectorAll('.cursor').forEach(el => el.classList.remove('cursor'));
}


// 最近一次会话列表的渲染签名（顺序/id/名称/选中态/未保存态）。
// renderSessions 为 innerHTML 全量重建：任何轮询/刷新若在输入未变时重复调用，
// 都会销毁正被 :hover 的条目节点，导致 hover 灰底闪烁——签名一致时直接跳过。
let _sessionsRenderSig = '';

// 会话面板的搜索与批量管理状态（交互方式对齐知识库管理面板）
let _sessSelectMode = false;
let _sessFilter = '';
const _sessSelected = new Set();

// 会话导入进度行：导入期间在列表顶部以灰色条目呈现（样式同资产上传解析进度）。
// 每个行的 status 取值：pending（排队等待）/ uploading（上传中）/ importing（还原中）
// / error / cancelled；客户端严格串行，同一时刻最多一个 uploading/importing。
let _importRows = [];

// 编辑态下被勾选的导入行（taskId 集合）：勾选后可用工具条「删除」取消导入
const _selectedImports = new Set();

// 正在导出的会话集合：避免同一会话重复触发打包
const _exportInFlight = new Set();

function _sessionImportRowsHtml() {
  return _importRows.map(t => {
    const failed = t.status === 'error';
    const cancelled = t.status === 'cancelled';
    const bad = failed || cancelled;
    const pending = t.status === 'pending';
    const pct = Math.max(0, Math.min(100, t.pct || 0));
    let label;
    if (failed) label = `导入失败：${escapeHtml(t.name)}`;
    else if (cancelled) label = `已取消导入：${escapeHtml(t.name)}`;
    else if (pending) label = `等待导入：${escapeHtml(t.name)}`;
    else label = `正在导入：${escapeHtml(t.name)} — ${pct}%`;
    // 排队中 / 已结束不显示进度条
    const bar = (bad || pending) ? '' : `<span class="sess-import-bar"><span style="width:${pct}%"></span></span>`;
    const cancel = bad ? '' : `<button class="sess-import-cancel" data-import-task="${t.taskId}" title="取消导入">×</button>`;
    const cls = ['sess-item', 'sess-importing'];
    if (_sessSelectMode) cls.push('selectable');
    if (_selectedImports.has(t.taskId)) cls.push('selected');
    if (bad) cls.push('sess-import-error');
    const check = _sessSelectMode
      ? `<span class="sb-check">${_selectedImports.has(t.taskId) ? '✓' : ''}</span>` : '';
    return `<div class="${cls.join(' ')}" data-import-task="${t.taskId}">
      ${check}<span class="sess-import-label">${label}</span>${bar}${cancel}
    </div>`;
  }).join('');
}

// 生成稳定的本地 taskId：pending/uploading 阶段用，拿到后端 task_id 后会替换
function _localImportTaskId() {
  return 'local-' + Date.now() + '-' + Math.random().toString(36).slice(2, 7);
}

function _visibleSessions() {
  if (!_sessFilter) return sessions;
  // 支持 * 任意长度、? 单个字符的通配符（复用全局 matchWildcard）
  return sessions.filter(s => matchWildcard(s.name || '', _sessFilter));
}

// 双击已选中（当前打开）会话行时的聊天窗口快速滚动：
// 不在底部 → 跳到最底部；已在底部 → 跳回最顶部（最顶部必然「不在底部」，再双击即回底部）
function _toggleChatScrollByDblclick() {
  const list = document.getElementById('chatList');
  if (!list) return;
  if (list.scrollHeight - list.scrollTop - list.clientHeight < 80) {
    userAtBottom = false;
    list.scrollTop = 0;
    return;
  }
  userAtBottom = true;
  list.scrollTop = list.scrollHeight;
  // content-visibility 先用预估高度占位：下一帧按真实高度再校正一次，保证停在最后一条消息
  requestAnimationFrame(() => {
    if (list.isConnected) list.scrollTop = list.scrollHeight;
  });
}

// 工具条状态统一收口：编辑/完成、全选/反选、删除可用性、总数与已选提示
function updateSessionToolbar() {
  const pane = document.getElementById('paneSessions');
  const editBtn = document.getElementById('btnSessEdit');
  if (!pane || !editBtn) return;
  const visible = _visibleSessions();
  editBtn.textContent = _sessSelectMode ? '完成' : '编辑';
  editBtn.classList.toggle('active', _sessSelectMode);
  pane.classList.toggle('selecting', _sessSelectMode);
  const allBtn = document.getElementById('btnSessSelectAll');
  if (allBtn) {
    allBtn.textContent = (visible.length > 0 && visible.every(s => _sessSelected.has(s.id)))
      ? '反选' : '全选';
  }
  const delBtn = document.getElementById('btnSessDelete');
  // 「删除」在选中了真实会话或勾选了导入行（用于取消导入）时均可用
  if (delBtn) delBtn.classList.toggle('disabled', _sessSelected.size === 0 && _selectedImports.size === 0);
  const text = document.getElementById('sessStatusText');
  if (text) {
    let suffix = '';
    if (_sessFilter) suffix += ` · 匹配 ${visible.length} 个`;
    if (_sessSelectMode && (_sessSelected.size || _selectedImports.size)) {
      const parts = [];
      if (_sessSelected.size) parts.push(`会话 ${_sessSelected.size}`);
      if (_selectedImports.size) parts.push(`导入 ${_selectedImports.size}`);
      suffix += ` · 已选 ${parts.join('、')}`;
    }
    text.innerHTML = `共 <span id="sessCount">${sessions.length}</span> 个会话${suffix}`;
  }
}

function renderSessions() {
  const list = document.getElementById('sessList');
  if (!list) return;
  // 已删除会话 / 已结束导入行的选中项及时清理，避免工具条计数与删除目标残留
  for (const sid of [..._sessSelected]) {
    if (!sessions.some(s => s.id === sid)) _sessSelected.delete(sid);
  }
  for (const tid of [..._selectedImports]) {
    if (!_importRows.some(r => r.taskId === tid)) _selectedImports.delete(tid);
  }
  updateSessionToolbar();
  const visible = _visibleSessions();
  const sig = JSON.stringify({
    filter: _sessFilter,
    mode: _sessSelectMode ? 1 : 0,
    picked: [..._sessSelected].sort(),
    importsSel: [..._selectedImports].sort(),
    rows: visible.map(s => [
      s.id, s.name || '',
      s.id === currentSessionId ? 1 : 0,
      (typeof hasDirty === 'function' && hasDirty(s.id)) ? 1 : 0
    ]),
    imports: _importRows.map(t => [t.taskId, t.name, t.pct, t.status]),
  });
  // 渲染输入未变且 DOM 条目数吻合：保留现有节点（含 :hover 态与事件绑定），不重建
  if (sig === _sessionsRenderSig &&
      list.querySelectorAll('.sess-item').length === visible.length + _importRows.length) return;
  _sessionsRenderSig = sig;
  if (!visible.length && !_importRows.length) {
    list.innerHTML = sessions.length
      ? `<div class="sb-empty">没有匹配“${escapeHtml(_sessFilter)}”的会话</div>`
      : '<div style="text-align:center;color:#9ca3af;font-size:12px;padding:24px 12px;">暂无会话，点击上方新建</div>';
    return;
  }
  const emptyHtml = visible.length ? '' : (sessions.length
    ? `<div class="sb-empty">没有匹配“${escapeHtml(_sessFilter)}”的会话</div>` : '');
  list.innerHTML = _sessionImportRowsHtml() + visible.map(s => {
    const cls = ['sess-item'];
    const isActive = s.id === currentSessionId;
    if (isActive) cls.push('active');
    if (_sessSelectMode) cls.push('selectable');
    if (_sessSelected.has(s.id)) cls.push('selected');
    // 未保存标记：该会话下存在未存档资产文件时名称变红并追加 *（spec §1.8）
    const dirty = typeof hasDirty === 'function' && hasDirty(s.id);
    const name = escapeHtml(s.name || '新会话') + (dirty ? ' *' : '');
    // 会话名 tooltip：选中（当前打开）的会话额外说明双击快速滚动聊天窗口的用法
    const rawTitle = s.name || '新会话';
    const tip = escapeHtml(isActive ? `${rawTitle}\n双击滚动聊天窗口` : rawTitle);
    return `<div class="${cls.join(' ')}" data-sid="${s.id}">
      <span class="sb-check">${_sessSelected.has(s.id) ? '✓' : ''}</span>
      <span class="sess-icon"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/></svg></span>
      <span class="sess-name${dirty ? ' unsaved' : ''}" title="${tip}">${name}</span>
      <button class="sess-menu-btn" data-sid="${s.id}" title="更多操作">⋯</button>
    </div>`;
  }).join('') + emptyHtml;
  list.querySelectorAll('.sess-item').forEach(el => {
    el.addEventListener('click', e => {
      // 导入进度行：编辑态可勾选（用工具条「删除」取消该导入），其余不可点击
      if (el.dataset.importTask) {
        if (_sessSelectMode) {
          const tid = el.dataset.importTask;
          if (_selectedImports.has(tid)) _selectedImports.delete(tid); else _selectedImports.add(tid);
          renderSessions();
        }
        return;
      }
      if (e.target.classList.contains('sess-menu-btn')) return;
      if (_sessSelectMode) {
        const sid = el.dataset.sid;
        if (_sessSelected.has(sid)) _sessSelected.delete(sid); else _sessSelected.add(sid);
        renderSessions();
        return;
      }
      openSession(el.dataset.sid);
    });
    // 双击仅在「已选中（当前打开）」的会话上生效：快速在聊天窗口底部/顶部之间跳转；
    // 非选中会话双击无任何效果（其单击语义是切换会话）。编辑态双击用于勾选，不触发滚动。
    el.addEventListener('dblclick', e => {
      if (el.dataset.importTask) return;
      if (e.target.classList.contains('sess-menu-btn')) return;
      if (_sessSelectMode) return;
      if (el.dataset.sid !== currentSessionId) return;
      _toggleChatScrollByDblclick();
    });
  });
  list.querySelectorAll('.sess-import-cancel').forEach(btn => {
    btn.addEventListener('click', e => {
      e.stopPropagation();
      cancelSessionImport(btn.dataset.importTask);
    });
  });
  list.querySelectorAll('.sess-menu-btn').forEach(btn => {
    btn.addEventListener('click', e => {
      e.stopPropagation();
      const sid = btn.dataset.sid;
      if (_menuSid === sid && sessCtxMenu.classList.contains('show')) {
        hideSessionMenu();
        return;
      }
      const rect = btn.getBoundingClientRect();
      showSessionMenu(sid, rect.left, rect.bottom + 4);
    });
  });
}

// 新建会话
async function newSession() {
  if (window.ttsStopAll) window.ttsStopAll();
  if (typeof window.findBarClose === 'function') window.findBarClose();
  try {
    const r = await fetch('/api/sessions', { method: 'POST' });
    const j = await r.json();
    if (j.ok) {
      // 新建会话同样属于「切换会话」：关闭旧会话已打开的资产文件并回到聊天页
      if (typeof closeOpenAssetPanels === 'function') await closeOpenAssetPanels();
      document.getElementById('settingsView').hidden = true;
      document.getElementById('aboutView').hidden = true;
      document.getElementById('docView').hidden = true;
      document.getElementById('qaView').hidden = false;
      if (currentSessionId) sessionHistories.set(currentSessionId, chatHistory);
      // 新建也属于切换：先记住旧会话的滚动位置，新会话无记录、直接回顶部
      _saveSessionScroll(currentSessionId);
      currentSessionId = j.session.id;
      sessionHistories.set(currentSessionId, []);
      saveLastSession();      // 新会话成为当前会话，同步记住
      applyInputPrefs({});    // 每个会话配置独立：新会话回到默认配置
      clearChat();
      await loadSessions();
      loadAssetsTree();
      updateAskBtn();
      if (typeof window.msgQueueOnSessionOpen === 'function') window.msgQueueOnSessionOpen(currentSessionId);
      if (typeof window.taskBoardOnSessionOpen === 'function') window.taskBoardOnSessionOpen(currentSessionId);
      showToast('已新建会话');
    }
  } catch (e) { showToast('新建会话失败', 'error'); }
}
document.getElementById('btnNewSession').addEventListener('click', newSession);

// 会话渲染令牌：连续快速切换会话时，旧请求/旧构建发现令牌已变即放弃，
// 避免过期会话的内容覆盖当前窗口，也避免继续为已切走的会话做无用渲染
let _sessionRenderToken = 0;

// 会话切出前聊天窗口的位置，切回时还原。
// 只存 scrollTop 不够：content-visibility 会把视口外消息按预估高度占位，
// 切换后 DOM 重建，同一像素偏移对应的消息可能完全不同；因此额外记录视口
// 顶端那条消息的 mid 与其被卷起的距离，切回时把这条消息放回顶端。
const sessionScrollPos = new Map();   // sid -> {top} | {top, mid, delta} | {atBottom}

function _saveSessionScroll(sid) {
  if (!sid || chatRenderHost) return;
  const list = document.getElementById('chatList');
  if (!list) return;
  const top = list.scrollTop;
  if (top + list.clientHeight >= list.scrollHeight - 4) {
    sessionScrollPos.set(sid, {atBottom: true, top});
    saveScrollPositions();
    return;
  }
  // 用视口矩形判断（offsetTop 相对 offsetParent，和 scrollTop 不在同一坐标系，
  // 直接比较会选错锚点）；消息按布局顺序单调，二分找出跨过列表顶端的第一条
  const nodes = list.querySelectorAll('.msg[data-msg-id]');
  const listTop = list.getBoundingClientRect().top;
  let lo = 0, hi = nodes.length - 1, anchor = null;
  let anchorTop = 0;
  while (lo <= hi) {
    const idx = (lo + hi) >> 1;
    const rect = nodes[idx].getBoundingClientRect();
    if (rect.bottom > listTop) { anchor = nodes[idx]; anchorTop = rect.top; hi = idx - 1; }
    else lo = idx + 1;
  }
  if (!anchor) {
    sessionScrollPos.set(sid, {top});
    saveScrollPositions();
    return;
  }
  sessionScrollPos.set(sid, {
    top,
    mid: anchor.dataset.msgId,
    // 锚点顶端被卷到列表顶端之上的距离（像素）
    delta: Math.max(0, Math.round(listTop - anchorTop)),
  });
  saveScrollPositions();
}

// 还原切出前的位置；该会话没有记录时返回 false，由调用方滚到底部
function _restoreSessionScroll(list, sid) {
  const pos = sessionScrollPos.get(sid);
  if (!pos) return false;
  if (pos.atBottom) {
    scrollToBottom(list, true);
    // 与首次打开一致：下一帧按真实高度校正到最底部
    requestAnimationFrame(() => {
      if (list.isConnected) list.scrollTop = list.scrollHeight;
    });
    return true;
  }
  const apply = () => {
    if (!list.isConnected) return;
    const el = (pos.mid !== undefined && typeof CSS !== 'undefined' && CSS.escape)
      ? list.querySelector(`.msg[data-msg-id="${CSS.escape(String(pos.mid))}"]`)
      : null;
    if (el) {
      // 把锚点顶端放回列表顶端之上 delta 像素：新位置差 = 当前差 + delta，
      // 滚动量取其相反数（先前写成减 delta，导致每次切回都向下漂移）
      const listRect = list.getBoundingClientRect();
      const elRect = el.getBoundingClientRect();
      list.scrollTop += (elRect.top - listRect.top) + (pos.delta || 0);
    } else if (typeof pos.top === 'number') {
      list.scrollTop = pos.top;
    }
  };
  apply();
  requestAnimationFrame(apply);
  // 还原到非底部位置：不要因为新回答的流式事件被强行拉回底部
  userAtBottom = false;
  return true;
}

// ===== 滚动位置持久化（服务端存储，兼容 .app 打包后 WKWebView 无 localStorage）=====
// 与「切会话还原位置」共用内存 Map(sessionScrollPos)：启动时从服务端灌入，
// 保存时同步写回服务端，使程序重启后打开会话仍能回到上次滚动位置。
let _scrollPosSaveTimer = null;
const SCROLL_SAVE_DEBOUNCE = 400;

async function loadScrollPositions() {
  try {
    const r = await fetch('/api/scroll');
    const data = await r.json();
    if (data && typeof data === 'object') {
      for (const [sid, pos] of Object.entries(data)) {
        // 仅补充内存中尚不存在的会话，不覆盖本次运行中已更新的位置
        if (!sessionScrollPos.has(sid)) sessionScrollPos.set(sid, pos);
      }
    }
  } catch (e) { /* 读取失败不影响使用，回退到内存态 */ }
}

// 序列化时剔除已删除会话（会话列表已知时），避免 scroll_pos.json 无限累积
function _serializableScrollPos() {
  const obj = {};
  const ids = (sessions || []).map(s => s.id);
  const prune = ids.length > 0;
  const idSet = new Set(ids);
  for (const [k, v] of sessionScrollPos) {
    if (!prune || idSet.has(k)) obj[k] = v;
  }
  return obj;
}

function saveScrollPositions() {
  if (_scrollPosSaveTimer) clearTimeout(_scrollPosSaveTimer);
  _scrollPosSaveTimer = setTimeout(() => {
    _scrollPosSaveTimer = null;
    fetch('/api/scroll', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(_serializableScrollPos()),
    }).catch(() => {});
  }, SCROLL_SAVE_DEBOUNCE);
}

function saveScrollPositionsNow() {
  if (_scrollPosSaveTimer) { clearTimeout(_scrollPosSaveTimer); _scrollPosSaveTimer = null; }
  fetch('/api/scroll', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(_serializableScrollPos()), keepalive: true,
  }).catch(() => {});
}

function _attachScrollPersistence() {
  const list = document.getElementById('chatList');
  if (list && !list.dataset.scrollPersistBound) {
    list.dataset.scrollPersistBound = '1';
    let t = null;
    // 滚动停止后保存当前会话位置（覆盖「只滚动不切页就关闭」的场景）
    list.addEventListener('scroll', () => {
      if (t) clearTimeout(t);
      t = setTimeout(() => _saveSessionScroll(currentSessionId), 300);
    }, { passive: true });
  }
  // 关闭/刷新/切后台时立即保存，避免最后一次滚动未到防抖窗口就退出
  const flush = () => {
    _saveSessionScroll(currentSessionId);
    saveScrollPositionsNow();
  };
  window.addEventListener('pagehide', flush);
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'hidden') flush();
  });
}

// ===== 会话恢复：挂载前量出消息真实高度，作为 content-visibility 的占位高度 =====
// content-visibility 会跳过视口外消息的布局，改按 contain-intrinsic-size 占位。
// 占位值与真实高度不一致时，向上滚动到该消息会让布局突变、顶动可见内容（抖动）；
// 滚动过程中每帧都在揭示新消息，于是表现为窗口上下抖动、滚动条闪缩。
// 因此把构建容器挂到「与聊天列表同宽、不可见但参与布局」的离屏容器里，
// 构建过程中量出真实高度并写回内联 contain-intrinsic-size，使占位高度从一开始就准确；
// 揭示时布局不再变化，配合浏览器原生滚动锚定即可完全消除抖动。
// （向下滚动时高度变化发生在视口下方、朝下扩展，不会顶动可见内容，本就不抖动。）
function _createChatMeasureHost() {
  const wrap = document.createElement('div');
  wrap.className = 'chat-measure';
  const host = document.createElement('div');
  wrap.appendChild(host);
  let width = 0;
  const list = document.getElementById('chatList');
  if (list) {
    const cs = getComputedStyle(list);
    width = list.clientWidth - (parseFloat(cs.paddingLeft) || 0) - (parseFloat(cs.paddingRight) || 0);
  }
  if (width > 0) wrap.style.width = Math.floor(width) + 'px';
  document.body.appendChild(wrap);
  return { wrap, host, width };
}

// 量出 host 中第 from 条之后各消息的真实高度并写入占位高度，返回已处理到的下标。
// contain-intrinsic-size 描述的是内容盒尺寸，需扣除内边距与边框；
// 先读完所有高度再统一写回，避免读写交错触发反复重排。
function _measureBuiltMessages(host, from) {
  const nodes = host.children;
  const total = nodes.length;
  if (total <= from) return total;
  const heights = [];
  const extras = [];
  for (let i = from; i < total; i++) {
    heights.push(nodes[i].getBoundingClientRect().height);
    const cs = getComputedStyle(nodes[i]);
    extras.push((parseFloat(cs.paddingTop) || 0) + (parseFloat(cs.paddingBottom) || 0)
      + (parseFloat(cs.borderTopWidth) || 0) + (parseFloat(cs.borderBottomWidth) || 0));
  }
  for (let i = from; i < total; i++) {
    const h = Math.ceil(heights[i - from] - extras[i - from]);
    if (h > 0) nodes[i].style.containIntrinsicSize = 'auto ' + h + 'px';
  }
  return total;
}

// 打开（切换）会话：加载历史消息并渲染；切换不中断其他会话正在进行的回答
async function openSession(sid) {
  if (currentSessionId === sid) return;
  // 记下当前会话切出前的滚动位置，切回时还原
  _saveSessionScroll(currentSessionId);
  // 切换耗时埋点：请求 / 构建 / 挂载分段计时，结果写入 window.__sessionPerf
  const perfStart = performance.now();
  let perfFetched = 0;
  const renderToken = ++_sessionRenderToken;
  // 切换会话立即停止朗读（聊天与文档共用同一条播放链路）
  if (window.ttsStopAll) window.ttsStopAll();
  if (typeof window.findBarClose === 'function') window.findBarClose();
  // 切换会话前关闭旧会话已打开的资产文件（普通主面板 / 可视化编辑面板）：
  // 未保存内容按会话保留在后端，但「当前打开文件」必须清除，否则会残留并
  // 干扰会话内 LLM 的 get_current_asset_file 等工具，编辑面板也会跨会话悬挂。
  if (typeof closeOpenAssetPanels === 'function') await closeOpenAssetPanels();
  let measureWrap = null;
  try {
    const r = await fetch(`/api/sessions/${encodeURIComponent(sid)}`);
    const j = await r.json();
    perfFetched = performance.now();
    if (!j.ok) { showToast('会话不存在', 'error'); return; }
    // 请求返回前用户已切到别的会话：丢弃本次结果，不覆盖当前窗口
    if (renderToken !== _sessionRenderToken) return;
    // 切回聊天视图（设置页/文档页可能正在显示）
    document.getElementById('settingsView').hidden = true;
    document.getElementById('aboutView').hidden = true;
    document.getElementById('docView').hidden = true;
    document.getElementById('qaView').hidden = false;
    // 离开前把当前会话的历史存入缓存（进行中问答持有同一数组引用，可继续回写）
    if (currentSessionId) sessionHistories.set(currentSessionId, chatHistory);
    currentSessionId = sid;
    saveLastSession();  // 记住本次选中的会话，供下次启动恢复
    // 恢复该会话自己的输入区配置（未保存过时回落默认值）
    applyInputPrefs(j.session.ui_prefs || {});
    clearChat();
    const msgs = (j.session.messages || []);
    // 优先使用缓存的历史（含进行中问答尚未持久化的本轮 user 消息）。
    // 从持久化消息重建时补上附件来源标注：否则切换/重启会话后，
    // 模型在后续轮次被「该文档」间接指代时将无从判断附件来自哪一类来源。
    chatHistory = sessionHistories.get(sid)
      || msgs.flatMap(m => {
        const out = [{
          mid: m.mid, role: m.role,
          content: m.role === 'user' ? (m.content + attSourceHint(m.attachments)) : m.content,
        }];
        // 工具轨迹独立成 system 条目：拼进 assistant 正文会被模型当成自己的输出格式照抄
        if (m.role === 'assistant' && typeof toolTraceSummary === 'function') {
          const trace = toolTraceSummary(m.events);
          if (trace) out.push({role: 'system', content: trace});
        }
        return out;
      });
    // _msgSeq 只能增不能减：进行中的问答已占用了较大的 mid
    if (msgs.length) _msgSeq = Math.max(_msgSeq, ...msgs.map(m => m.mid));
    // 批量离屏渲染：先写入离屏容器，最后一次性挂载并只滚动一次。
    // 逐条挂载时每条消息/每个流式事件都会读取 scrollHeight，长会话会累积
    // 数千次强制同步布局，是切换大会话卡顿的主因。
    // 该容器同时充当测量容器（与聊天列表同宽、不可见）：构建过程中顺带量出每条
    // 消息的真实高度并写回占位高度，使 content-visibility 恢复渲染时不再改变布局。
    const measureHost = _createChatMeasureHost();
    measureWrap = measureHost.wrap;
    const host = measureHost.host;
    let measured = 0;
    // 测量必须挂载到已参与布局的容器；宽度取不到时跳过测量，退回默认占位高度
    const measureBuilt = () => {
      if (measureHost.width > 0) measured = _measureBuiltMessages(host, measured);
    };
    chatRenderHost = host;
    let aborted = false;
    try {
      for (let mi = 0; mi < msgs.length; mi++) {
        if (renderToken !== _sessionRenderToken || currentSessionId !== sid) { aborted = true; break; }
        const m = msgs[mi];
        if (m.role === 'user') appendMsg('user', m.content, null, m.mid, m.attachments || [], [], undefined, m.options, m.ts);
        else if (m.events && m.events.length) replayMsg(m.mid, m.events, m.ts);
        else appendMsg('ai', m.content, null, m.mid, [], [], m.reasoning_content, undefined, m.ts);
        // 每 20 条量一次高度并让出主线程：构建期间点击其他会话/输入可被及时响应
        if (mi % 20 === 19) {
          measureBuilt();
          await new Promise(resolve => setTimeout(resolve, 0));
        }
      }
      measureBuilt();
      if (renderToken !== _sessionRenderToken || currentSessionId !== sid) aborted = true;
      // 该会话有进行中的问答：补渲染本轮用户消息，重建 AI 气泡并重放已缓冲的事件
      const rec = aborted ? null : inflight.get(sid);
      if (rec) {
        appendMsg('user', rec.query, null, rec.mid, rec.fileAtts, rec.docAtts, undefined,
                  rec.options, rec.ts);
        if (!chatHistory.some(h => h.mid === rec.mid)) {
          chatHistory.push({mid: rec.mid, role: 'user', content: rec.histContent});
        }
        rec.hist = chatHistory;  // 完成/停止时的回写目标切换到当前历史数组
        // 重建气泡前清理旧 DOM 上残留的进度圈计时器（否则会泄漏并在后台空转）
        if (typeof _stopImageProgress === 'function') _stopImageProgress(rec);
        rec.bubble = appendAiBubble(rec.mid, rec.aiTs || rec.ts);
        rec.curBlock = document.createElement('div');
        rec.curBlock.className = 'msg-reasoning cursor';
        rec.bubble.appendChild(rec.curBlock);
        // 重放已缓冲事件：图像计时按事件中持久化的 imgStartAt 继续，不归零；
        // resumeLive 让进行中的视频恢复服务端进度轮询（历史重放阶段仍不轮询）
        rec.replaying = true;
        rec.resumeLive = true;
        try {
          for (const ev of rec.events.slice()) applyStreamEvent(rec, ev);
        } finally {
          rec.replaying = false;
          rec.resumeLive = false;
        }
      }
    } finally {
      // 仅当容器仍属于本次构建时才释放，避免清掉后续切换会话正在使用的容器
      if (chatRenderHost === host) chatRenderHost = null;
    }
    if (aborted || renderToken !== _sessionRenderToken || currentSessionId !== sid) {
      measureHost.wrap.remove();   // 被丢弃的构建结果连同测量容器一起清理
      return;
    }
    // 离屏构建结束：以下为挂载与滚动定位耗时
    const perfBuilt = performance.now();
    // 挂载前补量最后一批（含进行中问答补充渲染的消息）
    measureBuilt();
    // 一次性挂载：布局/绘制只在此处发生一次
    const list = document.getElementById('chatList');
    while (host.firstChild) list.appendChild(host.firstChild);
    measureHost.wrap.remove();
    // 切回该会话时还原它切出前的滚动位置；首次打开仍滚到底部
    if (!_restoreSessionScroll(list, sid)) {
      scrollToBottom(list, true);
      // content-visibility 先用预估高度占位，末尾消息真实高度替换预估后会改变
      // 总高度；下一帧再校正一次，保证长会话打开后仍停在最后一条消息
      requestAnimationFrame(() => {
        if (list.isConnected) list.scrollTop = list.scrollHeight;
      });
    }
    // 记录本次切换的分段耗时与长任务，便于回归对比（控制台 window.__sessionPerf）
    if (typeof recordSessionSwitchPerf === 'function') {
      recordSessionSwitchPerf(sid, {
        start: perfStart, fetched: perfFetched, built: perfBuilt,
        messages: msgs.length,
      });
    }
    renderSessions();
    updateAskBtn();  // 按钮状态跟随新会话（回答中显示「停止」）
    loadAssetsTree();
    // 恢复该会话的等待发送队列（磁盘恢复的条目不自动发送）
    if (typeof window.msgQueueOnSessionOpen === 'function') window.msgQueueOnSessionOpen(sid);
    if (typeof window.taskBoardOnSessionOpen === 'function') window.taskBoardOnSessionOpen(sid);
    // 普通聊天：最后一条消息若是未答复的提问，恢复选项卡片可点
    if (typeof window.chatQuestionRestoreLast === 'function') {
      window.chatQuestionRestoreLast(sid, msgs);
    }
  } catch (e) {
    // 构建中途异常时清理可能残留的离屏测量容器，避免它挂在页面里
    if (measureWrap && measureWrap.isConnected) measureWrap.remove();
    showToast('加载会话失败', 'error');
  }
}

// 清空聊天区与历史（切换/新建会话时调用）
// 注意：_msgSeq 全局单调递增、不随切换清零——进行中的问答已占用了较大的 mid
function clearChat() {
  if (window.ttsStopAll) window.ttsStopAll();
  document.getElementById('chatList').innerHTML = '';
  // 切走会话时停止所有进行中记录上的工具进度计时与轮询：
  // 切回时 openSession 会重放已缓冲事件，按服务端 elapsed / 事件时间戳继续展示
  if (typeof _stopImageProgress === 'function') {
    inflight.forEach(r => _stopImageProgress(r));
  }
  chatHistory = [];
  attachedFiles = [];
  externalDocs = [];
  refDocs = [];
  // 解析中附件绑定发起时的会话临时目录，切换会话必须取消，避免结果落到错误会话
  if (typeof window.cancelAllParsing === 'function') window.cancelAllParsing();
  renderAttachedChips();
}

// 弹出菜单（重命名 / 删除）
let _menuSid = null;
const sessCtxMenu = document.getElementById('sessCtxMenu');
function showSessionMenu(sid, x, y) {
  _menuSid = sid;
  // 「打开会话文件目录」仅在 macOS/Windows 原生应用（pywebview）下提供；浏览器访问时隐藏。
  // pywebview 桥在页面加载完成后才注入，必须在打开菜单时判断而非脚本加载时。
  const nativeApp = !!window.pywebview;
  const openBtn = document.getElementById('sessCtxOpenTempDir');
  const openSep = document.getElementById('sessCtxOpenTempSep');
  if (openBtn) openBtn.style.display = nativeApp ? '' : 'none';
  if (openSep) openSep.style.display = nativeApp ? '' : 'none';
  const mp = window.menuPosFromRect ? window.menuPosFromRect(x, y) : { x: x, y: y };
  window.showMenuAt(sessCtxMenu, mp.x, mp.y);
}
function hideSessionMenu() { sessCtxMenu.classList.remove('show'); _menuSid = null; }
document.addEventListener('click', e => {
  if (!sessCtxMenu.contains(e.target) && !e.target.classList.contains('sess-menu-btn')) hideSessionMenu();
});
sessCtxMenu.querySelectorAll('button').forEach(btn => {
  btn.addEventListener('click', async () => {
    const action = btn.dataset.action;
    const sid = _menuSid;
    hideSessionMenu();
    if (!sid) return;
    if (action === 'open-temp-dir') openSessionTempDir(sid);
    else if (action === 'export') exportSession(sid);
    else if (action === 'rename') doRenameSession(sid);
    else if (action === 'copy-name') {
      const sess = sessions.find(s => s.id === sid);
      if (sess) _copyText(sess.name || '新会话', '已复制');
    }
    else if (action === 'log') openSessionLog(sid);
    else if (action === 'edit-memory') await editSessionMemory(sid);
    else if (action === 'clear-memory') await clearSessionMemory(sid);
    else if (action === 'delete') doDeleteSession(sid);
  });
});

async function editSessionMemory(sid) {
  try {
    if (sid !== currentSessionId) await openSession(sid);
    if (currentSessionId !== sid) return;
    await openSessionMemoryView(sid);
  } catch (e) {
    showToast('打开会话记忆失败：' + e.message, true);
  }
}

async function clearSessionMemory(sid) {
  const go = await appConfirm(
    '将清空该会话的全部会话记忆，且不可恢复。是否继续？',
    { okText: '是', cancelText: '否', danger: true });
  if (!go) return;
  try {
    const resp = await fetch(`/api/memory/sessions/${encodeURIComponent(sid)}/clear`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}',
    });
    const data = await resp.json();
    if (!resp.ok || !data.ok) throw new Error(data.error || '清空失败');
    if (typeof onSessionMemoryCleared === 'function') onSessionMemoryCleared(sid, data.mtime_ns);
    showToast('已清空会话记忆');
  } catch (e) {
    showToast('清空会话记忆失败：' + e.message, true);
  }
}

// 打开会话临时目录：macOS → Finder，Windows → 资源管理器（后端按平台分发）
async function openSessionTempDir(sid) {
  try {
    const r = await fetch('/api/system/open_session_dir', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ sid })
    });
    const j = await r.json().catch(() => ({}));
    if (!j.ok) showToast(j.error || '打开会话文件目录失败', 'error');
    // 成功时不提示——系统文件管理器已打开即反馈
  } catch (e) { showToast('打开会话文件目录失败', 'error'); }
}

async function doRenameSession(sid) {
  const sess = sessions.find(s => s.id === sid);
  const cur = sess ? sess.name : '';
  const name = await appPrompt('重命名会话：', cur);
  if (name === null || !name.trim()) return;
  try {
    const r = await fetch(`/api/sessions/${encodeURIComponent(sid)}/rename`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ name: name.trim() })
    });
    const j = await r.json();
    if (j.ok) { await loadSessions(); loadAssetsTree(); showToast('已重命名'); }
    else showToast(j.error || '重命名失败', 'error');
  } catch (e) { showToast('重命名失败', 'error'); }
}

// 打开指定会话的交互日志：把聊天窗口替换为日志列表窗口（与文件浏览窗口做法一致）
async function openSessionLog(sid) {
  const qa = document.getElementById('qaView');
  const dv = document.getElementById('docView');
  const sv = document.getElementById('settingsView');
  const av = document.getElementById('aboutView');
  const lv = document.getElementById('logView');
  const list = document.getElementById('logList');
  const titleEl = document.getElementById('logTitle');
  const sess = sessions.find(s => s.id === sid);
  titleEl.textContent = (sess ? sess.name : '会话') + ' · 交互日志';
  list.innerHTML = '<div class="log-loading">正在加载日志…</div>';
  qa.hidden = true;
  dv.hidden = true;
  sv.hidden = true;
  av.hidden = true;
  lv.hidden = false;
  window.scrollTo(0, 0);
  try {
    const resp = await fetch(`/api/sessions/${encodeURIComponent(sid)}/log`);
    const data = await resp.json();
    if (!resp.ok || !data.ok) {
      list.innerHTML = '<div class="log-empty">' + escapeHtml(data.error || '加载失败') + '</div>';
      return;
    }
    titleEl.textContent = (data.name || (sess ? sess.name : '会话')) + ' · 交互日志';
    renderSessionLog(list, data.entries || []);
  } catch (e) {
    list.innerHTML = '<div class="log-empty">加载失败：' + escapeHtml(e.message) + '</div>';
  }
}

// 按时间顺序渲染日志条目（用户输入 / 模型回答 / 工具调用 / 工具结果）
function renderSessionLog(container, entries) {
  if (!entries.length) {
    container.innerHTML = '<div class="log-empty">暂无日志记录'
      + '<br><span>开启日志功能后的新对话将按时间顺序记录于此</span></div>';
    return;
  }
  const meta = {
    user:        {badge: '💬 用户输入', cls: 'log-user'},
    answer:      {badge: '🤖 模型回答', cls: 'log-answer'},
    tool_call:   {badge: '🔧 工具调用', cls: 'log-tool-call'},
    tool_result: {badge: '✅ 工具结果', cls: 'log-tool-result'}
  };
  const html = entries.map(e => {
    const m = meta[e.type] || {badge: e.type, cls: ''};
    let headLabel = m.badge;
    if (e.tool) headLabel += ' · ' + escapeHtml(e.tool);
    let body = '';
    if (e.type === 'user') {
      body = '<div class="log-body">' + escapeHtml(e.text || '') + '</div>';
      if (e.attachments && e.attachments.length) {
        body += '<div class="log-attachments">📎 '
          + e.attachments.map(a => escapeHtml(a)).join('、') + '</div>';
      }
    } else if (e.type === 'answer') {
      body = '<div class="log-body">' + escapeHtml(e.text || '') + '</div>';
      if (e.reasoning_content) {
        body += '<details class="log-reasoning"><summary>深度思考</summary>'
          + '<div class="log-body log-reasoning-body">' + escapeHtml(e.reasoning_content) + '</div></details>';
      }
    } else if (e.type === 'tool_call') {
      body = '<div class="log-body log-mono">' + escapeHtml(e.input || '(无输入)') + '</div>';
    } else if (e.type === 'tool_result') {
      body = '<div class="log-body log-mono">' + escapeHtml(e.result || '(无输出)') + '</div>';
    }
    return '<div class="log-entry ' + m.cls + '">'
      + '<div class="log-entry-head"><span class="log-badge">' + headLabel + '</span>'
      + '<span class="log-ts">' + escapeHtml(e.ts || '') + '</span></div>'
      + body + '</div>';
  }).join('');
  container.innerHTML = html;
}

// 删除单个会话（含前端缓存清理）；失败抛错，供单条删除与批量删除复用
async function _deleteSessionRequest(sid) {
  const r = await fetch(`/api/sessions/${encodeURIComponent(sid)}/delete`, { method: 'POST' });
  const j = await r.json().catch(() => ({}));
  if (!j.ok) throw new Error('删除失败');
  // 该会话若有进行中的问答，一并终止并清理其缓存
  const rec = inflight.get(sid);
  if (rec) {
    rec.stopped = true;
    if (rec.abortCtrl) rec.abortCtrl.abort();
    inflight.delete(sid);
  }
  sessionHistories.delete(sid);
  sessionScrollPos.delete(sid);
  saveScrollPositions();   // 同步清理服务端持久化记录
  _sessSelected.delete(sid);
  return j;
}

// 当前会话被删后：关闭其资产面板，按「下一个 → 上一个 → 第一个」切换
async function _switchAfterSessionDelete(deletedIds, oldList, curIdx, newSession) {
  if (typeof window.findBarClose === 'function') window.findBarClose();
  if (typeof closeOpenAssetPanels === 'function') await closeOpenAssetPanels(true);
  document.getElementById('settingsView').hidden = true;
  document.getElementById('aboutView').hidden = true;
  document.getElementById('docView').hidden = true;
  document.getElementById('qaView').hidden = false;
  let targetId = '';
  for (let i = curIdx + 1; i < oldList.length; i++) {
    if (!deletedIds.has(oldList[i].id)) { targetId = oldList[i].id; break; }
  }
  if (!targetId) {
    for (let i = curIdx - 1; i >= 0; i--) {
      if (!deletedIds.has(oldList[i].id)) { targetId = oldList[i].id; break; }
    }
  }
  // 保持旧 currentSessionId 直到列表刷新完成，避免 loadSessions 自动打开会话
  await loadSessions();
  // 后端若因删空而自动补建「空会话」，优先选中它
  if (newSession && sessions.some(s => s.id === newSession.id)) targetId = newSession.id;
  if (!targetId || !sessions.some(s => s.id === targetId)) {
    targetId = sessions.length ? sessions[0].id : '';
  }
  // 先置空再切：避免 openSession 把已删会话的历史回存进缓存
  currentSessionId = null;
  if (targetId) await openSession(targetId);
}

async function doDeleteSession(sid) {
  const sess = sessions.find(s => s.id === sid);
  const okDel = await appConfirm(
    `确定删除会话「${sess ? sess.name : ''}」？此操作不可恢复。`,
    { okText: '删除', danger: true }
  );
  if (!okDel) return;
  try {
    const oldList = sessions.slice();
    const idx = oldList.findIndex(s => s.id === sid);
    const j = await _deleteSessionRequest(sid);
    if (currentSessionId === sid) {
      await _switchAfterSessionDelete(new Set([sid]), oldList, idx, j.new_session);
    } else {
      await loadSessions();
    }
    showToast('已删除');
  } catch (e) { showToast('删除失败', 'error'); }
}

// 批量删除选中的会话：逐个请求（后端会话库写事务串行，串行最稳妥）
async function deleteSelectedSessions() {
  const ids = sessions.filter(s => _sessSelected.has(s.id)).map(s => s.id);
  if (!ids.length) return;
  const okDel = await appConfirm(
    `确定删除选中的 ${ids.length} 个会话？此操作不可恢复。`,
    { okText: '删除', danger: true }
  );
  if (!okDel) return;
  const oldList = sessions.slice();
  const curIdx = oldList.findIndex(s => s.id === currentSessionId);
  const deleted = new Set();
  let newSession = null;
  for (const sid of ids) {
    try {
      const j = await _deleteSessionRequest(sid);
      deleted.add(sid);
      if (j.new_session) newSession = j.new_session;
    } catch (e) { /* 单条失败不阻断其余会话删除 */ }
  }
  _sessSelected.clear();
  if (deleted.has(currentSessionId)) {
    await _switchAfterSessionDelete(deleted, oldList, curIdx, newSession);
  } else {
    await loadSessions();
  }
  const failCount = ids.length - deleted.size;
  const msg = failCount
    ? `已删除 ${deleted.size} 个会话，${failCount} 个失败`
    : `已删除 ${deleted.size} 个会话`;
  showToast(msg, failCount > 0);
}

// ===== 会话导出（zip）：异步打包 + 进度 + 保存对话框 =====
async function exportSession(sid) {
  if (!sid) return;
  if (_exportInFlight.has(sid)) { showToast('正在导出该会话，请稍候'); return; }
  _exportInFlight.add(sid);
  try {
    const r = await fetch(`/api/sessions/${encodeURIComponent(sid)}/export_start`, { method: 'POST' });
    const j = await r.json().catch(() => ({ ok: false, error: '启动导出失败' }));
    if (!j.ok) { showToast(j.error || '启动导出失败', true); return; }
    const taskId = j.task_id;
    const filename = j.dl_name || '会话导出.zip';
    showToast('正在打包会话… 0%');
    let lastPct = -1;
    while (true) {
      let st;
      try {
        const sr = await fetch(`/api/sessions/${encodeURIComponent(sid)}/export_status?task_id=${encodeURIComponent(taskId)}`);
        st = await sr.json();
      } catch (e) { showToast('查询打包进度失败', true); return; }
      if (!st.ok) { showToast(st.error || '打包失败', true); return; }
      if (st.status === 'error') { showToast('打包失败：' + (st.error || '未知错误'), true); return; }
      if (st.pct !== lastPct) { lastPct = st.pct; showToast('正在打包会话… ' + st.pct + '%'); }
      if (st.status === 'ready') break;
      await new Promise(res => setTimeout(res, 200));
    }
    await _saveExportedZip(sid, taskId, filename);
  } catch (e) {
    showToast('导出失败：' + (e && e.message || e), true);
  } finally {
    _exportInFlight.delete(sid);
  }
}

// 打包完成后：系统保存对话框 + 流式写入（原生应用走 pywebview，浏览器走 File System Access API）
async function _saveExportedZip(sid, taskId, filename) {
  const resultUrl = `/api/sessions/${encodeURIComponent(sid)}/export_result?task_id=${encodeURIComponent(taskId)}`;
  if (typeof window.showSaveFilePicker === 'function') {
    let handle = null;
    try {
      handle = await window.showSaveFilePicker({
        suggestedName: filename,
        types: [{ description: '会话导出包', accept: { 'application/zip': ['.zip'] } }],
      });
    } catch (e) {
      if (e && e.name === 'AbortError') { showToast('已取消导出'); return; }
      handle = null;  // 不支持时回退到下方逻辑
    }
    if (handle) {
      const resp = await fetch(resultUrl);
      if (!resp.ok || !resp.body) { showToast('下载失败（HTTP ' + resp.status + '）', true); return; }
      const total = parseInt(resp.headers.get('Content-Length') || '0', 10);
      const reader = resp.body.getReader();
      const writable = await handle.createWritable();
      let received = 0, last = -1;
      try {
        let chunk;
        while (!(chunk = await reader.read()).done) {
          await writable.write(chunk.value);
          received += chunk.value.length;
          if (total > 0) {
            const pct = Math.floor(received * 100 / total);
            if (pct !== last) { last = pct; showToast('正在下载… ' + pct + '%'); }
          }
        }
      } finally {
        try { await writable.close(); } catch (_) {}
        try { reader.releaseLock(); } catch (_) {}
      }
      showToast('会话已导出');
      return;
    }
  }
  if (window.pywebview && window.pywebview.api && window.pywebview.api.save_session_export) {
    showToast('正在下载…');
    const r = await window.pywebview.api.save_session_export(sid, taskId, filename);
    if (r && r.ok) { showToast('会话已导出'); return; }
    if (r && r.cancelled) { showToast('已取消导出'); return; }
    showToast('下载失败：' + (r && r.error || '未知错误'), true);
    return;
  }
  // 兜底：浏览器默认下载目录
  const resp = await fetch(resultUrl);
  if (!resp.ok) { showToast('下载失败（HTTP ' + resp.status + '）', true); return; }
  const blob = await resp.blob();
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 60000);
  showToast('会话已导出');
}

// ===== 会话导入（zip）：多选 / 拖拽入队 → 串行上传还原 → 灰度进度条 → 完成刷新 =====
// 入队：把一批 .zip 文件追加到队列尾部，未开始的以「等待导入」灰色行呈现。
// 非 .zip 文件会被过滤并给出明确报错（按钮选择与拖拽共用此入口）。
function enqueueSessionImports(fileList) {
  const all = [...fileList].filter(f => f);
  const zips = all.filter(f => /\.zip$/i.test(f.name));
  if (!all.length) {
    showToast('未发现可导入的文件', true);
    return;
  }
  if (!zips.length) {
    showToast(`仅支持导入 .zip 会话导出包，已忽略 ${all.length} 个文件`, true);
    return;
  }
  for (const f of zips) {
    _importRows.push({
      taskId: _localImportTaskId(),
      name: f.name.replace(/\.zip$/i, ''),
      pct: 0,
      status: 'pending',
      file: f,
      _xhr: null,
    });
  }
  renderSessions();
  _pumpImportQueue();
  if (zips.length < all.length) {
    showToast(`已加入 ${zips.length} 个导入任务（忽略 ${all.length - zips.length} 个非 .zip 文件）`);
  }
}

// 串行泵：同一时刻最多一个 uploading/importing；当前项到终态后自动启动下一个
function _pumpImportQueue() {
  if (_importRows.some(r => r.status === 'uploading' || r.status === 'importing')) return;
  const next = _importRows.find(r => r.status === 'pending');
  if (next) _startImportRow(next);
}

function _startImportRow(row) {
  row.status = 'uploading';
  row.pct = 0;
  renderSessions();
  const xhr = new XMLHttpRequest();
  row._xhr = xhr;
  const form = new FormData();
  form.append('file', row.file, row.file.name);
  xhr.open('POST', '/api/sessions/import_start');
  xhr.responseType = 'json';
  xhr.upload.onprogress = ev => {
    if (ev.lengthComputable && ev.total > 0) {
      row.pct = Math.min(5, Math.floor(ev.loaded * 5 / ev.total));
      renderSessions();
    }
  };
  xhr.onload = () => {
    const j = xhr.response || {};
    if (!xhr.status || xhr.status >= 400 || !j.ok) {
      row.status = 'error';
      row.pct = 0;
      renderSessions();
      showToast((j.error || '导入失败') + `（${row.name}）`, true);
      _removeImportRowSoon(row.taskId);
      _pumpImportQueue();
      return;
    }
    // 切换为后端真实 task_id（pending/uploading 阶段用的是本地 id），同步迁移选中态
    const oldId = row.taskId;
    if (_selectedImports.has(oldId)) {
      _selectedImports.delete(oldId);
      _selectedImports.add(j.task_id);
    }
    row.taskId = j.task_id;
    row.name = j.target_name || row.name;
    row.status = 'importing';
    row.pct = 5;
    renderSessions();
    _pollSessionImport(row);
  };
  xhr.onerror = () => {
    row.status = 'error';
    row.pct = 0;
    renderSessions();
    showToast(`导入失败：网络错误（${row.name}）`, true);
    _removeImportRowSoon(row.taskId);
    _pumpImportQueue();
  };
  xhr.onabort = () => {
    // 用户在上传阶段取消：直接移除该行，不进入错误态，继续下一项
    _importRows = _importRows.filter(r => r !== row);
    _selectedImports.delete(row.taskId);
    renderSessions();
    _pumpImportQueue();
  };
  xhr.send(form);
}

async function _pollSessionImport(row) {
  while (true) {
    if (!_importRows.includes(row)) return;       // 已被取消/完成移除
    if (row.status !== 'importing') return;
    let st;
    try {
      const r = await fetch(`/api/sessions/import_status?task_id=${encodeURIComponent(row.taskId)}`);
      st = await r.json();
    } catch (e) {
      _failImportRow(row, '查询导入进度失败');
      return;
    }
    if (!st.ok) { _failImportRow(row, st.error || '导入失败'); return; }
    row.pct = Math.max(5, Math.min(100, st.pct || 0));
    if (st.status === 'done') {
      _importRows = _importRows.filter(r => r !== row);
      _selectedImports.delete(row.taskId);
      await loadSessions();
      renderSessions();
      showToast('会话导入完成');
      _pumpImportQueue();
      return;
    }
    if (st.status === 'error') { _failImportRow(row, st.error || '未知错误'); return; }
    if (st.status === 'cancelled') {
      row.status = 'cancelled';
      row.pct = 0;
      renderSessions();
      _removeImportRowSoon(row.taskId);
      _pumpImportQueue();
      return;
    }
    renderSessions();
    await new Promise(res => setTimeout(res, 200));
  }
}

function _failImportRow(row, msg) {
  row.status = 'error';
  row.pct = 0;
  renderSessions();
  showToast('导入失败：' + (msg || '未知错误') + `（${row.name}）`, true);
  _removeImportRowSoon(row.taskId);
  _pumpImportQueue();
}

function _removeImportRowSoon(taskId) {
  setTimeout(() => {
    const before = _importRows.length;
    _importRows = _importRows.filter(t => t.taskId !== taskId);
    if (_importRows.length !== before) { renderSessions(); _pumpImportQueue(); }
  }, 3000);
}

// 取消导入：pending 直接出队；uploading 中止 XHR；importing 通知后端（轮询收到 cancelled 后移除）
function cancelSessionImport(taskId) {
  const row = _importRows.find(r => r.taskId === taskId);
  if (!row) return;
  _selectedImports.delete(taskId);
  if (row.status === 'pending') {
    _importRows = _importRows.filter(r => r !== row);
    renderSessions();
    _pumpImportQueue();
    return;
  }
  if (row.status === 'uploading') {
    if (row._xhr) { try { row._xhr.abort(); } catch (_) {} }
    return;  // onabort 会移除行并 pump
  }
  if (row.status === 'importing') {
    fetch(`/api/sessions/import_cancel?task_id=${encodeURIComponent(taskId)}`, { method: 'POST' })
      .catch(() => { /* 后端不可达时保持行原样，由轮询兜底 */ });
  }
}

// 拖拽 .zip 到会话面板触发批量导入（仅接受外部文件，stopPropagation 避免冒泡到知识库上传）
(function setupSessionDropImport() {
  const pane = document.getElementById('paneSessions');
  if (!pane) return;
  // 只判断是否为「外部文件」拖动：dataTransfer.types 含 'Files' 即为外部文件。
  // 关键：dragover 阶段绝不能按扩展名过滤——此时 DataTransferItem.name 在多数
  // WebView/浏览器中为空字符串，按 .zip 判断会返回 false，导致不 preventDefault，
  // 浏览器显示「禁止」光标且 drop 永不触发。扩展名校验统一放到 drop 阶段。
  const isExternalFileDrag = (dt) => {
    if (!dt || !dt.types) return false;
    return Array.from(dt.types).includes('Files');
  };
  pane.addEventListener('dragover', e => {
    if (!isExternalFileDrag(e.dataTransfer)) return;
    e.preventDefault();
    e.stopPropagation();
    e.dataTransfer.dropEffect = 'copy';
    pane.classList.add('drag-over');
  });
  pane.addEventListener('dragleave', e => {
    // relatedTarget 为 null 或落在面板外时，才算真正离开，取消高亮（避免子元素切换闪烁）
    if (e.relatedTarget == null || !pane.contains(e.relatedTarget)) {
      pane.classList.remove('drag-over');
    }
  });
  pane.addEventListener('drop', e => {
    if (!isExternalFileDrag(e.dataTransfer)) { pane.classList.remove('drag-over'); return; }
    e.preventDefault();
    e.stopPropagation();
    pane.classList.remove('drag-over');
    // 统一交给 enqueueSessionImports：过滤 .zip，格式不符时给出明确报错
    enqueueSessionImports(e.dataTransfer.files);
  });
})();

// ===== 会话搜索与批量管理：交互对齐知识库管理面板 =====
(function setupSessionSearch() {
  const input = document.getElementById('sessSearchInput');
  const box = document.getElementById('sessSearch');
  const clearBtn = document.getElementById('sessSearchClear');
  if (!input) return;
  // 搜索条件不跨刷新持久化：WKWebView/浏览器可能恢复上次输入的表单值，
  // 启动时显式清空，避免出现「框里有字但列表未筛选」的错位状态
  input.value = '';
  box.classList.remove('has-text');
  _sessFilter = '';
  const apply = () => {
    _sessFilter = input.value.trim().toLowerCase();
    box.classList.toggle('has-text', input.value.length > 0);
    renderSessions();
  };
  input.addEventListener('input', apply);
  clearBtn.addEventListener('click', () => {
    input.value = '';
    _sessFilter = '';
    box.classList.remove('has-text');
    input.focus();
    renderSessions();
  });
  input.addEventListener('keydown', e => {
    if (e.key === 'Escape' && input.value) {
      input.value = '';
      _sessFilter = '';
      box.classList.remove('has-text');
      renderSessions();
    }
  });
})();

document.getElementById('btnSessEdit').addEventListener('click', () => {
  _sessSelectMode = !_sessSelectMode;
  if (!_sessSelectMode) _sessSelected.clear();
  renderSessions();
});

document.getElementById('btnSessSelectAll').addEventListener('click', () => {
  const visible = _visibleSessions();
  const allPicked = visible.length > 0 && visible.every(s => _sessSelected.has(s.id));
  visible.forEach(s => {
    if (allPicked) _sessSelected.delete(s.id); else _sessSelected.add(s.id);
  });
  renderSessions();
});

document.getElementById('btnSessDelete').addEventListener('click', async () => {
  // 勾选了导入行 → 取消这些导入（pending 直接出队 / uploading 中止 / importing 通知后端）
  if (_selectedImports.size) {
    const ids = [..._selectedImports];
    _selectedImports.clear();
    for (const tid of ids) cancelSessionImport(tid);
    renderSessions();
    showToast('已取消选中的导入任务');
  }
  // 勾选了真实会话 → 走删除会话流程（带确认）
  if (_sessSelected.size) await deleteSelectedSessions();
});

// 导入入口：仅在编辑态工具条可见；支持一次选择多个 .zip，排队逐个还原
document.getElementById('btnSessImport').addEventListener('click', () => {
  const inp = document.getElementById('sessImportInput');
  if (inp) { inp.value = ''; inp.click(); }
});
document.getElementById('sessImportInput').addEventListener('change', e => {
  const files = e.target.files;
  if (files && files.length) enqueueSessionImports(files);
  e.target.value = '';
});

// 启动初始化：拉取会话列表后，恢复上次退出时选中的会话；
// 该会话已不存在（被删）时回退到列表第一个；一个会话都没有时
// loadSessions 已自动补建「空会话」并设为当前会话（聊天为空，无需重放）。
(async function initSessions() {
  _attachScrollPersistence();
  await loadScrollPositions();   // 先灌入持久化的滚动位置，打开会话时即可还原
  await loadSessions();
  if (currentSessionId) return;  // 仅自动补建空会话时会走到这
  const lastId = window.__UI_PREFS && window.__UI_PREFS.sessionId;
  const target = sessions.find(s => s.id === lastId) || sessions[0];
  if (target) openSession(target.id);
})();
loadHistory();
loadRawFiles();
startPolling();  // 页面打开时若已有任务在跑（如刷新页面），恢复进度显示

