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
      if (cj.ok) { currentSessionId = cj.session.id; sessions = [cj.session]; }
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

// 重放存储的事件，重建含工具调用块的 AI 回复气泡
function replayMsg(msgId, events) {
  const bubble = appendAiBubble(msgId);
  let curBlock = document.createElement('div');
  curBlock.className = 'msg-reasoning';
  bubble.appendChild(curBlock);
  let finalAnswer = false;

  for (const ev of events) {
    switch (ev.type) {
      case 'thinking_token':
        curBlock.textContent += ev.text;
        break;
      case 'tool_call': {
        const label = TOOL_LABELS[ev.tool] || ev.tool;
        const line = `🔧 调用工具：${label}（"${ev.input}"）…`;
        curBlock.textContent = curBlock.textContent ? curBlock.textContent + '\n' + line : line;
        break;
      }
      case 'tool_result': {
        curBlock.classList.remove('cursor');
        if (ev.metadata && ev.metadata.tool) {
          const metaDiv = document.createElement('div');
          metaDiv.innerHTML = renderMetaBlock(ev.metadata);
          const cv = metaDiv.querySelector('.graph-canvas');
          if (cv && ev.metadata.graph) {
            cv.dataset.nodes = JSON.stringify(ev.metadata.graph.nodes || []);
            cv.dataset.edges = JSON.stringify(ev.metadata.graph.edges || []);
          }
          bubble.appendChild(metaDiv.firstElementChild);
        }
        curBlock = document.createElement('div');
        curBlock.className = 'msg-reasoning';
        bubble.appendChild(curBlock);
        break;
      }
      case 'finalize_answer':
        curBlock.classList.remove('msg-reasoning', 'cursor');
        curBlock.classList.add('msg-answer');
        curBlock.innerHTML = renderMarkdown(curBlock.textContent);
        _renderMermaid(curBlock);
        finalAnswer = true;
        break;
      case 'done':
        break;
    }
  }
  // 未收到 finalize_answer 时移除末尾空块
  if (!finalAnswer && curBlock && !curBlock.textContent.trim()) {
    curBlock.remove();
  }
  // 移除残留的 cursor 类
  bubble.querySelectorAll('.cursor').forEach(el => el.classList.remove('cursor'));
}


// 最近一次会话列表的渲染签名（顺序/id/名称/选中态/未保存态）。
// renderSessions 为 innerHTML 全量重建：任何轮询/刷新若在输入未变时重复调用，
// 都会销毁正被 :hover 的条目节点，导致 hover 灰底闪烁——签名一致时直接跳过。
let _sessionsRenderSig = '';

function renderSessions() {
  const list = document.getElementById('sessList');
  if (!sessions.length) {
    if (_sessionsRenderSig === '__empty__') return;
    _sessionsRenderSig = '__empty__';
    list.innerHTML = '<div style="text-align:center;color:#9ca3af;font-size:12px;padding:24px 12px;">暂无会话，点击上方新建</div>';
    return;
  }
  const sig = sessions.map(s => [
    s.id, s.name || '',
    s.id === currentSessionId ? 1 : 0,
    (typeof hasDirty === 'function' && hasDirty(s.id)) ? 1 : 0
  ].join('|')).join('||');
  // 渲染输入未变且 DOM 条目数吻合：保留现有节点（含 :hover 态与事件绑定），不重建
  if (sig === _sessionsRenderSig && list.querySelectorAll('.sess-item').length === sessions.length) return;
  _sessionsRenderSig = sig;
  list.innerHTML = sessions.map(s => {
    const active = s.id === currentSessionId ? ' active' : '';
    // 未保存标记：该会话下存在未存档资产文件时名称变红并追加 *（spec §1.8）
    const dirty = typeof hasDirty === 'function' && hasDirty(s.id);
    const name = escapeHtml(s.name || '新会话') + (dirty ? ' *' : '');
    return `<div class="sess-item${active}" data-sid="${s.id}">
      <span class="sess-icon">💬</span>
      <span class="sess-name${dirty ? ' unsaved' : ''}" title="${escapeHtml(s.name || '新会话')}">${name}</span>
      <button class="sess-menu-btn" data-sid="${s.id}" title="更多操作">⋯</button>
    </div>`;
  }).join('');
  list.querySelectorAll('.sess-item').forEach(el => {
    el.addEventListener('click', e => {
      if (e.target.classList.contains('sess-menu-btn')) return;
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
  try {
    const r = await fetch('/api/sessions', { method: 'POST' });
    const j = await r.json();
    if (j.ok) {
      // 新建会话同样属于「切换会话」：关闭旧会话已打开的资产文件并回到聊天页
      if (typeof closeOpenAssetPanels === 'function') await closeOpenAssetPanels();
      document.getElementById('settingsView').hidden = true;
      document.getElementById('docView').hidden = true;
      document.getElementById('qaView').hidden = false;
      if (currentSessionId) sessionHistories.set(currentSessionId, chatHistory);
      currentSessionId = j.session.id;
      sessionHistories.set(currentSessionId, []);
      saveUiPrefs();  // 新会话成为当前会话，同步记住
      clearChat();
      await loadSessions();
      loadAssetsTree();
      updateAskBtn();
      showToast('已新建会话');
    }
  } catch (e) { showToast('新建会话失败', 'error'); }
}
document.getElementById('btnNewSession').addEventListener('click', newSession);

// 打开（切换）会话：加载历史消息并渲染；切换不中断其他会话正在进行的回答
async function openSession(sid) {
  if (currentSessionId === sid) return;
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
    document.getElementById('docView').hidden = true;
    document.getElementById('qaView').hidden = false;
    // 离开前把当前会话的历史存入缓存（进行中问答持有同一数组引用，可继续回写）
    if (currentSessionId) sessionHistories.set(currentSessionId, chatHistory);
    currentSessionId = sid;
    saveUiPrefs();  // 记住本次选中的会话，供下次启动恢复
    clearChat();
    const msgs = (j.session.messages || []);
    // 优先使用缓存的历史（含进行中问答尚未持久化的本轮 user 消息）。
    // 从持久化消息重建时补上附件来源标注：否则切换/重启会话后，
    // 模型在后续轮次被「该文档」间接指代时将无从判断附件来自哪一类来源。
    chatHistory = sessionHistories.get(sid)
      || msgs.map(m => ({
        mid: m.mid, role: m.role,
        content: m.role === 'user' ? (m.content + attSourceHint(m.attachments)) : m.content,
      }));
    // _msgSeq 只能增不能减：进行中的问答已占用了较大的 mid
    if (msgs.length) _msgSeq = Math.max(_msgSeq, ...msgs.map(m => m.mid));
    for (const m of msgs) {
      if (m.role === 'user') appendMsg('user', m.content, null, m.mid, m.attachments || [], []);
      else if (m.events && m.events.length) replayMsg(m.mid, m.events);
      else appendMsg('ai', m.content, null, m.mid, [], []);
    }
    // 该会话有进行中的问答：补渲染本轮用户消息，重建 AI 气泡并重放已缓冲的事件
    const rec = inflight.get(sid);
    if (rec) {
      appendMsg('user', rec.query, null, rec.mid, rec.fileAtts, rec.docAtts);
      if (!chatHistory.some(h => h.mid === rec.mid)) {
        chatHistory.push({mid: rec.mid, role: 'user', content: rec.histContent});
      }
      rec.hist = chatHistory;  // 完成/停止时的回写目标切换到当前历史数组
      rec.bubble = appendAiBubble(rec.mid);
      rec.curBlock = document.createElement('div');
      rec.curBlock.className = 'msg-reasoning cursor';
      rec.bubble.appendChild(rec.curBlock);
      for (const ev of rec.events.slice()) applyStreamEvent(rec, ev);
    }
    renderSessions();
    updateAskBtn();  // 按钮状态跟随新会话（回答中显示「停止」）
    loadAssetsTree();
  } catch (e) { showToast('加载会话失败', 'error'); }
}

// 清空聊天区与历史（切换/新建会话时调用）
// 注意：_msgSeq 全局单调递增、不随切换清零——进行中的问答已占用了较大的 mid
function clearChat() {
  document.getElementById('chatList').innerHTML = '';
  chatHistory = [];
  attachedFiles = [];
  externalDocs = [];
  refDocs = [];
  renderAttachedChips();
}

// 弹出菜单（重命名 / 删除）
let _menuSid = null;
const sessCtxMenu = document.getElementById('sessCtxMenu');
function showSessionMenu(sid, x, y) {
  _menuSid = sid;
  const mp = window.menuPosFromRect ? window.menuPosFromRect(x, y) : { x: x, y: y };
  sessCtxMenu.style.left = mp.x + 'px';
  sessCtxMenu.style.top = mp.y + 'px';
  sessCtxMenu.classList.add('show');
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
    if (action === 'rename') doRenameSession(sid);
    else if (action === 'log') openSessionLog(sid);
    else if (action === 'delete') doDeleteSession(sid);
  });
});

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
    else showToast('重命名失败', 'error');
  } catch (e) { showToast('重命名失败', 'error'); }
}

// 打开指定会话的交互日志：把聊天窗口替换为日志列表窗口（与文件浏览窗口做法一致）
async function openSessionLog(sid) {
  const qa = document.getElementById('qaView');
  const dv = document.getElementById('docView');
  const sv = document.getElementById('settingsView');
  const lv = document.getElementById('logView');
  const list = document.getElementById('logList');
  const titleEl = document.getElementById('logTitle');
  const sess = sessions.find(s => s.id === sid);
  titleEl.textContent = (sess ? sess.name : '会话') + ' · 交互日志';
  list.innerHTML = '<div class="log-loading">正在加载日志…</div>';
  qa.hidden = true;
  dv.hidden = true;
  sv.hidden = true;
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

async function doDeleteSession(sid) {
  const sess = sessions.find(s => s.id === sid);
  const okDel = await appConfirm(
    `确定删除会话「${sess ? sess.name : ''}」？此操作不可恢复。`,
    { okText: '删除', danger: true }
  );
  if (!okDel) return;
  try {
    const r = await fetch(`/api/sessions/${encodeURIComponent(sid)}/delete`, { method: 'POST' });
    const j = await r.json();
    if (j.ok) {
      // 该会话若有进行中的问答，一并终止并清理其缓存
      const rec = inflight.get(sid);
      if (rec) {
        rec.stopped = true;
        if (rec.abortCtrl) rec.abortCtrl.abort();
        inflight.delete(sid);
      }
      sessionHistories.delete(sid);
      if (currentSessionId === sid) {
        // 会话与其资产目录已删除：关闭该会话打开的资产文件面板（跳过 dirty 回报），
        // 后端当前文件记录由删除接口兜底清理，前端回到聊天页。
        if (typeof closeOpenAssetPanels === 'function') await closeOpenAssetPanels(true);
        document.getElementById('settingsView').hidden = true;
        document.getElementById('docView').hidden = true;
        document.getElementById('qaView').hidden = false;
        // 删的是当前会话：在删除前记住同级里的索引，决定选中谁
        const idx = sessions.findIndex(s => s.id === sid);
        await loadSessions();
        // 后端若自动补建了「空会话」，直接选中它（已在 sessions 列表里）
        // 否则按规则选择：下一个 → 上一个 → 第一个（一般不会无会话）
        const newList = sessions;
        if (!newList.length) {
          currentSessionId = null;
        } else if (j.new_session) {
          currentSessionId = j.new_session.id;
        } else {
          // 优先下一个（索引位置同 idx，因列表顺序未变），否则上一个
          if (idx < newList.length) {
            currentSessionId = newList[idx].id;          // 下一个
          } else if (idx > 0) {
            currentSessionId = newList[idx - 1].id;    // 上一个
          } else {
            currentSessionId = newList[0].id;          // 兜底第一个
          }
        }
        clearChat();
        chatHistory = sessionHistories.get(currentSessionId) || [];
        renderSessions();
        loadAssetsTree();
        saveUiPrefs();  // 当前会话已变，同步记住
        updateAskBtn();
      } else {
        // 删的不是当前会话，只需刷新列表
        await loadSessions();
      }
      showToast('已删除');
    } else showToast('删除失败', 'error');
  } catch (e) { showToast('删除失败', 'error'); }
}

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

