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
/**
 * msg-queue.js — 会话消息队列（等待发送）前端。
 *
 * 规则：
 *  - 仅在会话有进行中问答时按 Enter 入队（此时发送按钮已被停止按钮取代）；
 *  - 当前轮正常完成后，按序自动发送队首；出错/停止/恢复条目一律暂停；
 *  - 队列消息由后端持久化在 SessionFiles/<sid>/msg_queue/，重启后恢复且不自动发送；
 *  - 队列折叠态是全局偏好，存服务端 /api/layout（msg_queue_collapsed），沿用用户上次选择。
 */
(function () {
  'use strict';

  const API = '/api/msg_queue';
  const states = new Map();   // sid -> {items: [], loaded: false}

  // 纯线条灰色图标，与全局图标风格保持一致
  const ICONS = {
    dots: '<svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><circle cx="8" cy="6" r="1.4"/><circle cx="16" cy="6" r="1.4"/><circle cx="8" cy="12" r="1.4"/><circle cx="16" cy="12" r="1.4"/><circle cx="8" cy="18" r="1.4"/><circle cx="16" cy="18" r="1.4"/></svg>',
    paperclip: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M21.44 11.05l-9.19 9.19a6 6 0 0 1-8.49-8.49l9.19-9.19a4 4 0 0 1 5.66 5.66l-9.2 9.19a2 2 0 0 1-2.83-2.83l8.49-8.48"/></svg>',
    edit: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 20h9"/><path d="M16.5 3.5a2.12 2.12 0 0 1 3 3L7 19l-4 1 1-4z"/></svg>',
    copy: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg>',
    // 强行插入：平时显示发送箭头，点击进入「插入中」后改为传统「圆圈内正方形」停止图标
    insert: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><line x1="22" y1="2" x2="11" y2="13"/><polygon points="22 2 15 22 11 13 2 9 22 2"/></svg>',
    stop: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="9"/><rect x="9" y="9" width="6" height="6" rx="1"/></svg>',
    // 压缩历史对话期间的圆圈等待态：整圈 + 一段加粗弧线，由 CSS 旋转
    wait: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><circle cx="12" cy="12" r="9" opacity="0.35"/><path d="M21 12a9 9 0 0 0-9-9"/></svg>',
    trash: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="3 6 5 6 21 6"/><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"/><line x1="10" y1="11" x2="10" y2="17"/><line x1="14" y1="11" x2="14" y2="17"/></svg>',
  };

  function state(sid) {
    if (!states.has(sid)) states.set(sid, {items: [], loaded: false});
    return states.get(sid);
  }

  function toast(msg, isErr) {
    if (typeof showToast === 'function') showToast(msg, isErr);
  }

  async function readJson(resp) {
    try { return await resp.json(); } catch (_) { return {ok: false, error: 'HTTP ' + resp.status}; }
  }

  function postJson(url, payload, method) {
    return fetch(url, {
      method: method || 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(payload || {}),
    }).then(readJson);
  }

  function currentSid() {
    return typeof currentSessionId !== 'undefined' ? currentSessionId : null;
  }

  // ---------------------------------------------------------------- 渲染

  function render() {
    const list = document.getElementById('msgQueueList');
    if (!list) return;
    const sid = currentSid();
    const st = sid ? states.get(sid) : null;
    const items = st ? st.items : [];
    list.innerHTML = '';
    if (!items.length) {
      const empty = document.createElement('div');
      empty.className = 'panel-empty';
      empty.textContent = '暂无等待发送的消息';
      list.appendChild(empty);
    }
    items.forEach(item => list.appendChild(buildRow(item, st)));
    // 队列内容变化后由共享浮框统一决定显隐、页签与摘要
    if (typeof window.taskBoardSyncPanel === 'function') window.taskBoardSyncPanel();
  }

  function buildRow(item, st) {
    const row = document.createElement('div');
    row.className = 'mq-row' + (item.inserting ? ' inserting' : '');
    row.dataset.id = item.id;
    if (!item.inserting) row.draggable = false;

    const handle = document.createElement('span');
    handle.className = 'mq-handle';
    handle.title = '拖动调整顺序';
    handle.innerHTML = ICONS.dots;
    row.appendChild(handle);

    const text = document.createElement('span');
    text.className = 'mq-text' + (item.text ? '' : ' empty');
    text.textContent = item.text || '（仅附件）';
    text.title = item.text || '';
    row.appendChild(text);

    const attCount = (item.attachments || []).length;
    if (attCount) {
      const att = document.createElement('span');
      att.className = 'mq-att';
      att.title = `${attCount} 个附件`;
      att.innerHTML = ICONS.paperclip;
      const n = document.createElement('span');
      n.textContent = String(attCount);
      att.appendChild(n);
      row.appendChild(att);
    }

    const acts = document.createElement('span');
    acts.className = 'mq-acts';

    // 复制：把该条排队消息的文字复制到剪贴板（仅附件条目无文字可复制）
    const copy = iconBtn('mq-act mq-copy',
      item.text ? '复制消息文字' : '该消息没有文字可复制', ICONS.copy);
    copy.disabled = !item.text;
    acts.appendChild(copy);

    const edit = iconBtn('mq-act mq-edit', item.inserting ? '插入中不可编辑' : '编辑消息', ICONS.edit);
    edit.disabled = !!item.inserting;
    acts.appendChild(edit);

    if (item.inserting) {
      // 等待上一轮停止期间，强行插入按钮就地变为停止按钮：
      // 点击后中止上一轮处理，本条及其他排队消息都不发送、继续留在队列
      acts.appendChild(iconBtn('mq-act mq-stop', '停止（取消本次发送，消息留在队列）', ICONS.stop));
    } else {
      const rec = typeof curInflight === 'function' ? curInflight() : null;
      const stopping = !!(rec && rec.stopping);
      const compacting = !!(rec && rec.compacting);
      if (compacting && !stopping) {
        // 压缩历史对话期间禁止强行插入：圆圈等待态，点击无动作
        const wait = iconBtn('mq-act mq-insert mq-wait',
          '正在压缩历史对话，完成后才能强行插入', ICONS.wait);
        wait.disabled = true;
        acts.appendChild(wait);
      } else {
        const ins = iconBtn('mq-act mq-insert', stopping ? '正在停止上一轮，请稍候' : '强行插入', ICONS.insert);
        ins.disabled = stopping;
        acts.appendChild(ins);
      }
    }

    const del = iconBtn('mq-act mq-delete', item.inserting ? '插入中不可删除' : '删除消息', ICONS.trash);
    del.disabled = !!item.inserting;
    acts.appendChild(del);
    row.appendChild(acts);

    if (item.inserting) return row;

    // 拖动排序：只有从把手按下才允许拖动
    handle.addEventListener('pointerdown', () => { row.draggable = true; });
    row.addEventListener('pointerup', () => { row.draggable = false; });
    row.addEventListener('dragstart', e => {
      e.dataTransfer.effectAllowed = 'move';
      e.dataTransfer.setData('text/plain', item.id);
      row.classList.add('dragging');
    });
    row.addEventListener('dragend', () => {
      row.draggable = false;
      row.classList.remove('dragging');
      clearDropMarks();
    });
    row.addEventListener('dragover', e => {
      e.preventDefault();
      e.dataTransfer.dropEffect = 'move';
      const rect = row.getBoundingClientRect();
      const before = (e.clientY - rect.top) < rect.height / 2;
      clearDropMarks(row);
      row.classList.add(before ? 'drop-before' : 'drop-after');
    });
    row.addEventListener('dragleave', () => {
      row.classList.remove('drop-before', 'drop-after');
    });
    row.addEventListener('drop', e => {
      e.preventDefault();
      const dragId = e.dataTransfer.getData('text/plain');
      const before = row.classList.contains('drop-before');
      clearDropMarks();
      if (!dragId || dragId === item.id) return;
      const ids = st.items.map(i => i.id).filter(i => i !== dragId);
      const target = ids.indexOf(item.id);
      ids.splice(before ? target : target + 1, 0, dragId);
      reorder(st, ids);
    });
    return row;
  }

  function iconBtn(cls, title, icon) {
    const b = document.createElement('button');
    b.type = 'button';
    b.className = cls;
    b.title = title;
    b.innerHTML = icon;
    return b;
  }

  function clearDropMarks(except) {
    document.querySelectorAll('.mq-row').forEach(r => {
      if (r !== except) r.classList.remove('drop-before', 'drop-after');
    });
  }

  function reorder(st, ids) {
    const byId = new Map(st.items.map(i => [i.id, i]));
    st.items = ids.map(id => byId.get(id)).filter(Boolean);
    render();
    postJson(`${API}/reorder`, {sid: currentSid(), ids}).then(j => {
      if (!j.ok) { toast(j.error || '调整顺序失败', true); refresh(currentSid()); }
    });
  }

  // ---------------------------------------------------------------- 接口交互

  async function refresh(sid, opts) {
    if (!sid) return;
    const restored = !!(opts && opts.restored);
    let j;
    try {
      const r = await fetch(`${API}?sid=${encodeURIComponent(sid)}`);
      j = await readJson(r);
    } catch (e) {
      console.warn('[msg-queue] 加载失败', e);
      return;
    }
    if (!j.ok) return;
    const st = state(sid);
    const known = new Map(st.items.map(i => [i.id, i]));
    st.items = (j.items || []).map(it => Object.assign({}, it, {
      // 本次运行中已见过的条目保留原状态；仅从磁盘恢复出来的条目标记 restored
      restored: known.has(it.id) ? !!known.get(it.id).restored : restored,
      inserting: false,
    }));
    st.loaded = true;
    if (sid === currentSid()) render();
  }

  function removeLocal(sid, id) {
    const st = states.get(sid);
    if (!st) return;
    st.items = st.items.filter(i => i.id !== id);
    if (sid === currentSid()) render();
  }

  function collectAttachments() {
    const out = [];
    (attachedFiles || []).forEach(n => out.push({name: n, kind: 'in'}));
    (externalDocs || []).forEach(d => {
      if (d.kind === 'asset-folder') {
        out.push({name: d.name, kind: 'asset-folder', size: d.size, files: d.files || []});
      } else {
        out.push({
          name: d.name, kind: d.kind || 'ext', key: d.key, size: d.size,
          text: d.text || '', media: !!d.media, image: !!d.image,
        });
      }
    });
    (refDocs || []).forEach(r => out.push({
      name: r.name, kind: 'ref', orig: r.orig || 'ext', key: r.key, size: r.size,
    }));
    return out;
  }

  // 通用入队：data = {text, attachments, options}；输入框 Enter 与气泡「重发」共用
  // options 缺省时取当前界面开关，显式传入时按快照原样入队
  async function enqueuePayload(data) {
    const sid = currentSid();
    if (!sid) { toast('请先创建会话', true); return false; }
    const text = (data && data.text) || '';
    const atts = (data && data.attachments) || [];
    if (!text.trim() && !atts.length) return false;
    const options = (data && data.options) || {
      mode: typeof currentMode !== 'undefined' ? currentMode : 'auto',
      web_search: document.getElementById('webSearchInput')?.checked === true,
      deep_think: typeof currentDeepThink !== 'undefined' ? currentDeepThink : 'off',
    };
    const j = await postJson(`${API}/items`, {sid, text, options, attachments: atts});
    if (!j.ok) { toast(j.error || '加入队列失败', true); return false; }
    state(sid).items.push(Object.assign({}, j.item, {restored: false, inserting: false}));
    render();
    // 新消息入队后，若共享浮框不在等待发送页签则自动切过去，保证用户立即看到
    if (typeof window.taskBoardShowView === 'function') window.taskBoardShowView('queue');
    return true;
  }

  // 仅 Enter 触发入队；发送按钮在有进行中问答时已变为停止按钮
  async function enqueueCurrent() {
    const input = document.getElementById('query');
    if (typeof hasParsingAttach === 'function' && hasParsingAttach()) {
      toast('附件正在上传解析中，请等待完成或先移除解析中的附件', true);
      return;
    }
    const ok = await enqueuePayload({
      text: input ? input.value.trim() : '',
      attachments: collectAttachments(),
    });
    if (!ok) return;
    if (input) input.value = '';
    attachedFiles = [];
    externalDocs = [];
    refDocs = [];
    if (typeof renderAttachedChips === 'function') renderAttachedChips();
    if (input) input.focus();
    // 压缩历史对话期间仍允许 Enter 入队，但提示用户消息尚未真正发出
    const rec = typeof curInflight === 'function' ? curInflight() : null;
    if (rec && rec.compacting) toast('正在压缩历史对话，消息已加入等待发送队列');
  }

  async function take(sid, id, purpose) {
    const body = {sid};
    // edit：仅把尚未执行的排队消息取回输入框，不占用执行权，会话执行期间也可编辑
    if (purpose) body.purpose = purpose;
    return postJson(`${API}/items/${encodeURIComponent(id)}/take`, body);
  }

  function buildSendPayload(j, sid) {
    const atts = j.attachments || [];
    const files = atts.filter(a => a.kind === 'in').map(a => a.name);
    const docs = atts.filter(a => a.kind !== 'in' && a.kind !== 'ref').map(a => {
      const d = {name: a.name, kind: a.kind, size: a.size, text: a.text || '', key: a.key};
      if (a.media) d.media = true;
      if (a.image) d.image = true;
      if (a.kind === 'asset-folder') d.files = a.files || [];
      return d;
    });
    const refs = atts.filter(a => a.kind === 'ref').map(a => ({
      name: a.name, orig: a.orig || 'ext', key: a.key, size: a.size,
    }));
    const opts = j.options || {};
    return {
      query: j.text || '',
      files, docs, refs,
      mode: opts.mode || (typeof currentMode !== 'undefined' ? currentMode : 'auto'),
      webSearch: !!opts.web_search,
      deepThink: opts.deep_think || 'off',
    };
  }

  async function sendItem(item) {
    const sid = currentSid();
    if (!sid || typeof ask !== 'function') return;
    if (item.cancelled) {
      item.cancelled = false;
      item.inserting = false;
      render();
      return;
    }
    let j;
    try {
      j = await take(sid, item.id);
    } catch (e) {
      item.inserting = false;
      render();
      toast('发送失败：无法连接服务', true);
      return;
    }
    if (!j.ok) {
      item.inserting = false;
      render();
      if (j.missing && j.missing.length) {
        toast('部分附件已失效，请编辑后重新选择', true);
      } else {
        toast(j.error || '发送失败', true);
      }
      return;
    }
    if (item.cancelled) {
      // 取件完成前用户点了停止：消息尚未真正发出，原样放回队列（标记 restored，
      // 不再自动续发），保证「取消发送、继续留在队列」的语义不丢消息
      item.cancelled = false;
      item.inserting = false;
      removeLocal(sid, item.id);
      let restored = false;
      try {
        const back = await postJson(`${API}/items`, {
          sid, text: j.text || '', options: j.options || {},
          attachments: (j.attachments || []).map(a => Object.assign({}, a)),
        });
        if (back.ok) {
          state(sid).items.push(Object.assign({}, back.item,
            {restored: true, inserting: false}));
          restored = true;
        }
        toast('已停止，消息保留在队列中');
      } catch (e) {
        toast('已停止，但消息写回队列失败', true);
      }
      render();
      // 消息写回队列后，若浮框不在等待发送页签则自动切过去，保证用户看到条目
      if (restored && typeof window.taskBoardShowView === 'function') {
        window.taskBoardShowView('queue');
      }
      return;
    }
    removeLocal(sid, item.id);
    const payload = buildSendPayload(j, sid);
    payload.fromQueue = true;
    await ask(payload);
  }

  async function editItem(item) {
    const sid = currentSid();
    let j;
    try {
      j = await take(sid, item.id, 'edit');
    } catch (e) {
      toast('无法连接服务，编辑失败', true);
      return;
    }
    if (!j.ok) {
      if (j.missing && j.missing.length) toast('部分附件已失效，请重新选择后再发送', true);
      else toast(j.error || '编辑失败', true);
      return;
    }
    removeLocal(sid, item.id);
    const input = document.getElementById('query');
    if (input) {
      const cur = input.value.replace(/\s*$/, '');
      input.value = cur ? cur + '\n' + (j.text || '') : (j.text || '');
      input.focus();
      input.setSelectionRange(input.value.length, input.value.length);
    }
    (j.attachments || []).forEach(a => {
      if (a.kind === 'in') {
        if (attachedFiles.indexOf(a.name) < 0) attachedFiles.push(a.name);
      } else if (a.kind === 'ref') {
        if (!refDocs.some(r => r.name === a.name && r.orig === (a.orig || 'ext'))) {
          refDocs.push({name: a.name, orig: a.orig || 'ext', key: a.key, size: a.size});
        }
      } else if (a.kind === 'asset-folder') {
        if (!externalDocs.some(d => d.name === a.name && d.kind === 'asset-folder')) {
          externalDocs.push({name: a.name, kind: 'asset-folder', size: a.size, files: a.files || []});
        }
      } else {
        const d = {name: a.name, kind: a.kind || 'ext', key: a.key, size: a.size, text: a.text || ''};
        if (a.media) d.media = true;
        if (a.image) d.image = true;
        externalDocs.push(d);
      }
    });
    if (typeof renderAttachedChips === 'function') renderAttachedChips();
  }

  function copyItem(item) {
    const text = String(item.text || '');
    if (!text.trim()) { toast('该消息没有文字可复制'); return; }
    if (typeof _copyText === 'function') _copyText(text, '已复制消息文字');
    else toast('复制失败，请手动复制', true);
  }

  async function deleteItem(item) {
    const sid = currentSid();
    try {
      const r = await fetch(`${API}/items?sid=${encodeURIComponent(sid)}&id=${encodeURIComponent(item.id)}`,
        {method: 'DELETE'});
      const j = await readJson(r);
      if (!j.ok) { toast(j.error || '删除失败', true); return; }
      removeLocal(sid, item.id);
    } catch (e) {
      toast('删除失败：无法连接服务', true);
    }
  }

  function insertItem(item) {
    const rec = typeof curInflight === 'function' ? curInflight() : null;
    if (rec && rec.stopping) { toast('正在停止上一轮，请稍候'); return; }
    if (rec && rec.compacting) { toast('正在压缩历史对话，完成后才能强行插入'); return; }
    item.inserting = true;
    render();
    if (rec) {
      rec.pendingInsertId = item.id;
      if (typeof stopAsk === 'function') stopAsk();
    } else {
      sendItem(item);
    }
  }

  // 停止插入：与输入框停止按钮一致——中止上一轮处理；
  // 本次强行插入的消息与其他排队消息都取消发送，继续留在队列中。
  function stopInsert(item) {
    const rec = typeof curInflight === 'function' ? curInflight() : null;
    if (rec && rec.pendingInsertId === item.id) rec.pendingInsertId = null;
    // 正常情况下 insertItem 已发起停止；兜底确保中止仍在处理的轮次
    if (rec && !rec.stopping && typeof stopAsk === 'function') stopAsk();
    if (!rec) item.cancelled = true;   // 已在取件/发送途中：让 sendItem 退回队列
    item.inserting = false;
    render();
  }

  // ---------------------------------------------------------------- 对外钩子

  function onSessionOpen(sid) {
    if (!sid) { render(); return; }
    state(sid);  // 先建状态，render 立即隐藏旧会话的列表
    render();
    refresh(sid, {restored: true}).then(() => maybeAutoSend());
  }

  function maybeAutoSend() {
    const sid = currentSid();
    if (!sid) return;
    const st = states.get(sid);
    if (!st || !st.items.length) return;
    if (typeof curInflight === 'function' && curInflight()) return;
    const head = st.items[0];
    if (head.restored || head.inserting) return;
    sendItem(head);
  }

  // 本轮结束：强行插入优先；正常完成才自动续发队首
  function onTurnEnd(rec) {
    if (!rec) return;
    if (rec.pendingInsertId) {
      const st = states.get(rec.sid);
      const item = st && st.items.find(i => i.id === rec.pendingInsertId);
      rec.pendingInsertId = null;
      if (item && item.inserting) {
        if (rec.sid === currentSid()) {
          sendItem(item);
          return;
        }
        // 用户已切到其他会话：不跨会话自动发送，恢复为普通队列条目
        item.inserting = false;
      }
    }
    if (rec.sid !== currentSid()) return;
    // 刷新行内按钮状态：停止结束后「强行插入」需从禁用恢复为可用
    render();
    if (rec.wasStopped) return;
    // 普通聊天在等用户答复选项时保留队列：自动续发会被误当成对该问题的答复
    if (rec.chatQuestion) return;
    // 任务运行以白板终态为准：completed / completed_with_errors 都视为本轮结束，
    // 自动续发队首；只有 blocked/stopped/failed 才保留队列。
    // 任务过程中单个 pass 的 error 事件可能已恢复，不应因 hadError 拦截已完成的运行。
    const taskStatus = rec.taskRunStatus;
    const taskFinished = taskStatus === 'completed'
      || taskStatus === 'completed_with_errors';
    if (taskStatus && !taskFinished) return;
    if (rec.hadError && !taskFinished) return;
    maybeAutoSend();
  }

  // ---------------------------------------------------------------- 事件绑定

  document.addEventListener('DOMContentLoaded', () => {
    const list = document.getElementById('msgQueueList');
    if (list) {
      list.addEventListener('click', e => {
        const row = e.target.closest('.mq-row');
        if (!row) return;
        const st = states.get(currentSid());
        const item = st && st.items.find(i => i.id === row.dataset.id);
        if (!item) return;
        if (e.target.closest('.mq-copy')) { copyItem(item); return; }
        if (e.target.closest('.mq-edit')) { editItem(item); return; }
        if (e.target.closest('.mq-insert')) { insertItem(item); return; }
        if (e.target.closest('.mq-stop')) { stopInsert(item); return; }
        if (e.target.closest('.mq-delete')) { deleteItem(item); return; }
      });
    }
    // 初始渲染交给共享浮框（折叠态与页签由 task-board.js 统一管理）
    if (typeof window.taskBoardSyncPanel === 'function') window.taskBoardSyncPanel();
  });

  window.msgQueueEnqueueCurrent = enqueueCurrent;
  window.msgQueueEnqueuePayload = enqueuePayload;
  window.msgQueueOnSessionOpen = onSessionOpen;
  window.msgQueueOnTurnEnd = onTurnEnd;
  window.msgQueueRender = render;
  window.msgQueueItems = () => {
    const st = states.get(currentSid());
    return st ? st.items.slice() : [];
  };
  window.msgQueueCount = () => window.msgQueueItems().length;
})();
