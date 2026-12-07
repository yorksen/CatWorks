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
function replayMsg(msgId, events) {
  const bubble = appendAiBubble(msgId);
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
    for (const ev of events) {
      if (ev.type === 'done') continue;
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

function _visibleSessions() {
  if (!_sessFilter) return sessions;
  // 支持 * 任意长度、? 单个字符的通配符（复用全局 matchWildcard）
  return sessions.filter(s => matchWildcard(s.name || '', _sessFilter));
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
  if (delBtn) delBtn.classList.toggle('disabled', _sessSelected.size === 0);
  const text = document.getElementById('sessStatusText');
  if (text) {
    let suffix = '';
    if (_sessFilter) suffix += ` · 匹配 ${visible.length} 个`;
    if (_sessSelectMode && _sessSelected.size) suffix += ` · 已选 ${_sessSelected.size} 个`;
    text.innerHTML = `共 <span id="sessCount">${sessions.length}</span> 个会话${suffix}`;
  }
}

function renderSessions() {
  const list = document.getElementById('sessList');
  if (!list) return;
  // 已删除会话的选中项及时清理，避免工具条计数与删除目标残留
  for (const sid of [..._sessSelected]) {
    if (!sessions.some(s => s.id === sid)) _sessSelected.delete(sid);
  }
  updateSessionToolbar();
  const visible = _visibleSessions();
  const sig = JSON.stringify({
    filter: _sessFilter,
    mode: _sessSelectMode ? 1 : 0,
    picked: [..._sessSelected].sort(),
    rows: visible.map(s => [
      s.id, s.name || '',
      s.id === currentSessionId ? 1 : 0,
      (typeof hasDirty === 'function' && hasDirty(s.id)) ? 1 : 0
    ]),
  });
  // 渲染输入未变且 DOM 条目数吻合：保留现有节点（含 :hover 态与事件绑定），不重建
  if (sig === _sessionsRenderSig &&
      list.querySelectorAll('.sess-item').length === visible.length) return;
  _sessionsRenderSig = sig;
  if (!visible.length) {
    list.innerHTML = sessions.length
      ? `<div class="sb-empty">没有匹配“${escapeHtml(_sessFilter)}”的会话</div>`
      : '<div style="text-align:center;color:#9ca3af;font-size:12px;padding:24px 12px;">暂无会话，点击上方新建</div>';
    return;
  }
  list.innerHTML = visible.map(s => {
    const cls = ['sess-item'];
    if (s.id === currentSessionId) cls.push('active');
    if (_sessSelectMode) cls.push('selectable');
    if (_sessSelected.has(s.id)) cls.push('selected');
    // 未保存标记：该会话下存在未存档资产文件时名称变红并追加 *（spec §1.8）
    const dirty = typeof hasDirty === 'function' && hasDirty(s.id);
    const name = escapeHtml(s.name || '新会话') + (dirty ? ' *' : '');
    return `<div class="${cls.join(' ')}" data-sid="${s.id}">
      <span class="sb-check">${_sessSelected.has(s.id) ? '✓' : ''}</span>
      <span class="sess-icon"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/></svg></span>
      <span class="sess-name${dirty ? ' unsaved' : ''}" title="${escapeHtml(s.name || '新会话')}">${name}</span>
      <button class="sess-menu-btn" data-sid="${s.id}" title="更多操作">⋯</button>
    </div>`;
  }).join('');
  list.querySelectorAll('.sess-item').forEach(el => {
    el.addEventListener('click', e => {
      if (e.target.classList.contains('sess-menu-btn')) return;
      if (_sessSelectMode) {
        const sid = el.dataset.sid;
        if (_sessSelected.has(sid)) _sessSelected.delete(sid); else _sessSelected.add(sid);
        renderSessions();
        return;
      }
      openSession(el.dataset.sid);
    });
  });
  list.querySelectorAll('.sess-menu-btn').forEach(btn => {
    btn.addEventListener('click', e => {
      e.stopPropagation();
      const rect = btn.getBoundingClientRect();
      showSessionMenu(btn.dataset.sid, rect.left, rect.bottom + 4);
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

// 打开（切换）会话：加载历史消息并渲染；切换不中断其他会话正在进行的回答
async function openSession(sid) {
  if (currentSessionId === sid) return;
  // 切换会话立即停止朗读（聊天与文档共用同一条播放链路）
  if (window.ttsStopAll) window.ttsStopAll();
  if (typeof window.findBarClose === 'function') window.findBarClose();
  // 切换会话前关闭旧会话已打开的资产文件（普通主面板 / 可视化编辑面板）：
  // 未保存内容按会话保留在后端，但「当前打开文件」必须清除，否则会残留并
  // 干扰会话内 LLM 的 get_current_asset_file 等工具，编辑面板也会跨会话悬挂。
  if (typeof closeOpenAssetPanels === 'function') await closeOpenAssetPanels();
  try {
    const r = await fetch(`/api/sessions/${encodeURIComponent(sid)}`);
    const j = await r.json();
    if (!j.ok) { showToast('会话不存在', 'error'); return; }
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
    for (const m of msgs) {
      if (m.role === 'user') appendMsg('user', m.content, null, m.mid, m.attachments || [], [], undefined, m.options);
      else if (m.events && m.events.length) replayMsg(m.mid, m.events);
      else appendMsg('ai', m.content, null, m.mid, [], [], m.reasoning_content);
    }
    // 该会话有进行中的问答：补渲染本轮用户消息，重建 AI 气泡并重放已缓冲的事件
    const rec = inflight.get(sid);
    if (rec) {
      appendMsg('user', rec.query, null, rec.mid, rec.fileAtts, rec.docAtts);
      if (!chatHistory.some(h => h.mid === rec.mid)) {
        chatHistory.push({mid: rec.mid, role: 'user', content: rec.histContent});
      }
      rec.hist = chatHistory;  // 完成/停止时的回写目标切换到当前历史数组
      // 重建气泡前清理旧 DOM 上残留的进度圈计时器（否则会泄漏并在后台空转）
      if (typeof _stopImageProgress === 'function') _stopImageProgress(rec);
      rec.bubble = appendAiBubble(rec.mid);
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
    renderSessions();
    updateAskBtn();  // 按钮状态跟随新会话（回答中显示「停止」）
    loadAssetsTree();
    // 恢复该会话的等待发送队列（磁盘恢复的条目不自动发送）
    if (typeof window.msgQueueOnSessionOpen === 'function') window.msgQueueOnSessionOpen(sid);
    if (typeof window.taskBoardOnSessionOpen === 'function') window.taskBoardOnSessionOpen(sid);
  } catch (e) { showToast('加载会话失败', 'error'); }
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
  btn.addEventListener('click', () => {
    const action = btn.dataset.action;
    const sid = _menuSid;
    hideSessionMenu();
    if (!sid) return;
    if (action === 'open-temp-dir') openSessionTempDir(sid);
    else if (action === 'rename') doRenameSession(sid);
    else if (action === 'copy-name') {
      const sess = sessions.find(s => s.id === sid);
      if (sess) _copyText(sess.name || '新会话', '已复制');
    }
    else if (action === 'log') openSessionLog(sid);
    else if (action === 'delete') doDeleteSession(sid);
  });
});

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

// 批量删除选中的会话：逐个请求（后端 sessions.json 有锁，串行最稳妥）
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

document.getElementById('btnSessDelete').addEventListener('click', () => {
  if (_sessSelected.size) deleteSelectedSessions();
});

// 启动初始化：拉取会话列表后，恢复上次退出时选中的会话；
// 该会话已不存在（被删）时回退到列表第一个；一个会话都没有时
// loadSessions 已自动补建「空会话」并设为当前会话（聊天为空，无需重放）。
(async function initSessions() {
  await loadSessions();
  if (currentSessionId) return;  // 仅自动补建空会话时会走到这
  const lastId = window.__UI_PREFS && window.__UI_PREFS.sessionId;
  const target = sessions.find(s => s.id === lastId) || sessions[0];
  if (target) openSession(target.id);
})();
loadHistory();
loadRawFiles();
startPolling();  // 页面打开时若已有任务在跑（如刷新页面），恢复进度显示

