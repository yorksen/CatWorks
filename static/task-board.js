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
 * task-board.js — 任务清单视图与共享浮框（等待发送 + 任务清单）。
 *
 * 复用 #msgQueuePanel 作为共享外壳：
 *  - footer 左侧图标页签切换视图，当前视图按钮高亮且位于左侧；
 *  - 摘要：等待发送视图“等待发送...”，任务视图“N/M 个任务已完成”；
 *  - 折叠态沿用 /api/layout 的 msg_queue_collapsed，只折叠不清空；
 *  - 任务行 Todo 风格，状态用图标形状 + aria-label 区分，点击展开只读详情。
 */
(function () {
  'use strict';

  const ACTIVE_API = '/api/tasks/active';
  const states = new Map();   // sid -> {run: null, expanded: Set}
  let activeView = null;      // 'queue' | 'tasks' | null（用户尚未选择）
  let userChosen = false;
  let collapsed = false;

  function currentSid() {
    return typeof currentSessionId !== 'undefined' ? currentSessionId : null;
  }

  function state(sid) {
    if (!states.has(sid)) states.set(sid, {run: null, expanded: new Set()});
    return states.get(sid);
  }

  function readJson(resp) {
    return resp.json().catch(() => ({ok: false, error: 'HTTP ' + resp.status}));
  }

  function persistCollapsed() {
    fetch('/api/layout').then(r => r.json()).then(data => {
      data.msg_queue_collapsed = collapsed;
      if (typeof _layoutData !== 'undefined') _layoutData.msg_queue_collapsed = collapsed;
      return fetch('/api/layout', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify(data),
      });
    }).catch(() => {});
  }

  // ---------------------------------------------------------------- 状态图标

  const ICONS = {
    completed: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="9"/><polyline points="8 12 11 15 16 9"/></svg>',
    pending: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><circle cx="12" cy="12" r="8"/></svg>',
    in_progress: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="M12 7a5 5 0 0 1 5 5"/></svg>',
    failed: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><circle cx="12" cy="12" r="9"/><line x1="9" y1="9" x2="15" y2="15"/><line x1="15" y1="9" x2="9" y2="15"/></svg>',
    blocked: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><circle cx="12" cy="12" r="9"/><line x1="9" y1="9" x2="9" y2="15"/><line x1="15" y1="9" x2="15" y2="15"/></svg>',
    copy: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg>',
    trash: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="3 6 5 6 21 6"/><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"/><line x1="10" y1="11" x2="10" y2="17"/><line x1="14" y1="11" x2="14" y2="17"/></svg>',
  };

  // 可手动删除的任务状态：只允许终态任务；执行中/待执行任务不显示删除按钮
  const TASK_DELETABLE = ['completed', 'failed', 'blocked'];

  function runIsActive(run) {
    return !!(run && (run.status === 'running' || run.status === 'waiting_for_user'));
  }

  const STATUS_LABEL = {
    completed: '已完成', pending: '待执行', in_progress: '执行中',
    failed: '失败', blocked: '阻塞',
  };

  function taskStatus(t) {
    return STATUS_LABEL[t.status] ? t.status : 'pending';
  }

  // ---------------------------------------------------------------- 渲染

  function queueItems() {
    return typeof window.msgQueueItems === 'function' ? window.msgQueueItems() : [];
  }

  function taskRun(sid) {
    const st = sid ? states.get(sid) : null;
    return st ? st.run : null;
  }

  function hasTasks(run) {
    return !!(run && Array.isArray(run.tasks) && run.tasks.length);
  }

  function counts(run) {
    const tasks = (run && run.tasks) || [];
    const done = tasks.filter(t => t.status === 'completed').length;
    const bad = tasks.filter(t => t.status === 'failed' || t.status === 'blocked').length;
    return {total: tasks.length, done: done, bad: bad};
  }

  function taskCount(run) {
    return (run && Array.isArray(run.tasks)) ? run.tasks.length : 0;
  }

  // 白板新增子任务（新运行创建，或同一运行内任务数增加）→ 需要把浮框切到任务视图
  function tasksAdded(prevRun, nextRun) {
    const n = taskCount(nextRun);
    if (!n) return false;
    if (!prevRun || prevRun.run_id !== nextRun.run_id) return true;
    return n > taskCount(prevRun);
  }

  function expandPanel() {
    if (!collapsed) return;
    collapsed = false;
    persistCollapsed();
  }

  // 自动切换视图：仅当当前不在目标页面时切换，并展开折叠的浮框，
  // 让新入队的消息 / 新增的子任务立即可见；切换后按该视图停留，不被默认规则回跳。
  function autoSwitch(view) {
    if (activeView === view) { render(); return; }
    activeView = view;
    userChosen = true;
    expandPanel();
    render();
  }

  function render() {
    const panel = document.getElementById('msgQueuePanel');
    if (!panel) return;
    const sid = currentSid();
    const q = queueItems();
    const run = taskRun(sid);
    const qHas = q.length > 0;
    const tHas = hasTasks(run);

    if (!qHas && !tHas) {
      panel.hidden = true;
      panel.classList.remove('expanded');
      return;
    }
    // 视图选择：用户手动选过就尊重；否则有新任务运行时默认任务视图。
    // 另一列表为空时也允许停留/切到该视图，显示空列表，不强制跳回。
    if (!userChosen) {
      activeView = tHas ? 'tasks' : 'queue';
    }

    panel.hidden = false;
    panel.classList.toggle('expanded', !collapsed);

    const qView = document.getElementById('msgQueueView');
    const tView = document.getElementById('taskBoardView');
    if (qView) qView.hidden = collapsed || activeView !== 'queue';
    if (tView) tView.hidden = collapsed || activeView !== 'tasks';

    renderTasks(sid, run);
    renderFooter(sid, q, run);
    // 等待确认：在聊天窗口恢复/校验问题卡片；非等待状态则清理等待态
    if (typeof window.taskQuestionRestore === 'function') {
      window.taskQuestionRestore(run);
    }
  }

  function copyTask(t) {
    const text = String(t.title || t.instruction || '').trim();
    if (!text) {
      if (typeof showToast === 'function') showToast('该任务没有可复制的描述');
      return;
    }
    if (typeof _copyText === 'function') _copyText(text, '已复制任务描述');
    else if (typeof showToast === 'function') showToast('复制失败，请手动复制', true);
  }

  // 手动删除一条已终态任务：成功后重新拉取任务列表；若任务列表与消息队列都为空，
  // 共享浮框按既有规则自动隐藏
  async function deleteTask(t) {
    const sid = currentSid();
    if (!sid) return;
    let j;
    try {
      const r = await fetch(`/api/tasks/active/tasks/${encodeURIComponent(t.step_id)}`
        + `?session_id=${encodeURIComponent(sid)}`, {method: 'DELETE'});
      j = await readJson(r);
    } catch (e) {
      if (typeof showToast === 'function') showToast('删除失败：无法连接服务', true);
      return;
    }
    if (!j.ok) {
      if (typeof showToast === 'function') showToast(j.error || '删除任务失败', true);
      return;
    }
    await refresh(sid);
  }

  function renderTasks(sid, run) {
    const view = document.getElementById('taskBoardView');
    if (!view) return;
    view.innerHTML = '';
    if (!hasTasks(run)) {
      const empty = document.createElement('div');
      empty.className = 'panel-empty';
      empty.textContent = '暂无任务清单';
      view.appendChild(empty);
      return;
    }
    const st = state(sid);
    run.tasks.forEach(t => {
      const row = document.createElement('div');
      const status = taskStatus(t);
      const waiting = run.status === 'waiting_for_user'
        && t.step_id === run.current_step_id;
      row.className = 'task-row' + (waiting ? ' task-row-waiting' : '');
      row.dataset.status = status;
      row.dataset.step = t.step_id;
      row.setAttribute('role', 'button');
      row.setAttribute('aria-label',
        t.title + '（' + (waiting ? '等待用户确认' : STATUS_LABEL[status]) + '）');

      const head = document.createElement('div');
      head.className = 'task-row-head';
      const ic = document.createElement('span');
      ic.className = 'task-icon';
      ic.setAttribute('aria-hidden', 'true');
      ic.innerHTML = ICONS[status] || ICONS.pending;
      head.appendChild(ic);
      const title = document.createElement('span');
      title.className = 'task-title';
      title.textContent = (t.ordinal + 1) + '. ' + (t.title || '任务');
      title.title = t.title || '';
      head.appendChild(title);
      // 复制：把该任务的文字描述复制到剪贴板，不触发行展开/折叠
      const copy = document.createElement('button');
      copy.type = 'button';
      copy.className = 'task-copy';
      copy.title = '复制任务描述';
      copy.setAttribute('aria-label', '复制任务描述');
      copy.innerHTML = ICONS.copy;
      copy.addEventListener('click', e => {
        e.stopPropagation();
        copyTask(t);
      });
      head.appendChild(copy);
      // 删除：仅运行结束后、且该任务已终态（完成/失败/阻塞）时提供；
      // 执行中/待执行任务不显示删除按钮，避免误删仍会被调度执行的任务
      if (!runIsActive(run) && TASK_DELETABLE.includes(status)) {
        const del = document.createElement('button');
        del.type = 'button';
        del.className = 'task-del';
        del.title = '删除任务';
        del.setAttribute('aria-label', '删除任务');
        del.innerHTML = ICONS.trash;
        del.addEventListener('click', e => {
          e.stopPropagation();
          deleteTask(t);
        });
        head.appendChild(del);
      }
      row.appendChild(head);

      const detail = document.createElement('div');
      detail.className = 'task-detail';
      const parts = [];
      if (t.instruction) parts.push('指令：' + t.instruction);
      if (t.result) parts.push('结果：' + t.result);
      if (t.error) parts.push('原因：' + t.error);
      detail.textContent = parts.join('\n') || '（无详情）';
      detail.hidden = !st.expanded.has(t.step_id);
      row.appendChild(detail);
      row.addEventListener('click', () => {
        if (st.expanded.has(t.step_id)) st.expanded.delete(t.step_id);
        else st.expanded.add(t.step_id);
        render();
      });
      view.appendChild(row);
    });
  }

  function renderFooter(sid, q, run) {
    const footer = document.getElementById('sharedPanelFooter');
    const qTab = document.getElementById('msgQueueTab');
    const tTab = document.getElementById('taskBoardTab');
    const summary = document.getElementById('sharedPanelSummary');
    if (!footer || !qTab || !tTab || !summary) return;
    const qHas = q.length > 0;
    const tHas = hasTasks(run);

    qTab.classList.toggle('active', activeView === 'queue');
    tTab.classList.toggle('active', activeView === 'tasks');
    // 列表为空时按钮仍可点击：允许切到对应空列表，而不是禁用或强制跳回另一视图
    qTab.disabled = false;
    tTab.disabled = false;
    qTab.title = qHas ? `${q.length} 个文件需要审查` : '暂无等待发送的消息';
    tTab.title = tHas ? `${counts(run).total - counts(run).done} 个任务待完成` : '暂无任务清单';

    // 两个页签保持固定顺序（任务清单在前、等待发送在后），只切换高亮，
    // 避免点击后按钮互换位置导致「第几个图标对应哪个列表」不稳定。
    if (activeView === 'queue') {
      summary.textContent = qHas ? '等待发送...' : '暂无等待发送的消息';
    } else if (!tHas) {
      summary.textContent = '暂无任务清单';
    } else if (run && run.status === 'waiting_for_user') {
      summary.textContent = '等待用户确认...';
    } else {
      const c = counts(run);
      let text = `${c.done}/${c.total} 个任务已完成`;
      if (c.bad) text += `，${c.bad} 项失败/阻塞`;
      summary.textContent = text;
    }
  }

  // ---------------------------------------------------------------- 接口交互

  async function refresh(sid) {
    if (!sid) { render(); return; }
    let j;
    try {
      const r = await fetch(`${ACTIVE_API}?session_id=${encodeURIComponent(sid)}`);
      j = await readJson(r);
    } catch (e) {
      console.warn('[task-board] 加载失败', e);
      return;
    }
    if (!j.ok) return;
    const st = state(sid);
    const prevRun = st.run;
    st.run = j.task_run || null;
    // 白板新增子任务（新运行或同运行内任务数增加）时切到任务视图，
    // 避免用户停留在队列视图而看不到新任务；会话恢复时只切页签，不强制展开
    if (tasksAdded(prevRun, st.run)) {
      activeView = 'tasks';
    } else if (!st.run && prevRun && activeView === 'tasks') {
      // 全部成功完成的运行已被清空：回到队列视图；队列也为空时浮框整体隐藏
      activeView = 'queue';
    }
    if (sid === currentSid()) render();
  }

  // ---------------------------------------------------------------- 事件与钩子

  function applyEvent(ev) {
    if (!ev) return;
    const sid = currentSid();
    if (ev.type === 'task_run_snapshot' && ev.snapshot) {
      const snapSid = ev.snapshot.session_id || sid;
      if (!snapSid || snapSid !== sid) return;
      const st = state(sid);
      const prevRun = st.run;
      st.run = ev.snapshot;
      // 新增子任务时自动切到任务视图并展开浮框；已在任务视图则保持不动
      if (tasksAdded(prevRun, st.run)) autoSwitch('tasks');
      else render();
      return;
    }
    if (ev.type === 'done' && ev.task_run_id && sid) {
      const st = state(sid);
      if (st.run && st.run.run_id === ev.task_run_id) {
        const status = ev.task_run_status || st.run.status;
        if (status === 'completed') {
          // 全部任务成功完成：自动清空任务列表；有失败/阻塞等情况则保留整个列表
          st.run = null;
          if (activeView === 'tasks') activeView = 'queue';
        } else {
          st.run.status = status;
        }
        render();
      }
    }
  }

  function onSessionOpen(sid) {
    if (!sid) { render(); return; }
    state(sid);
    render();
    refresh(sid);
  }

  function onTurnEnd() {
    refresh(currentSid());
  }

  // 由 msg-queue.js 在队列变化后调用：刷新共享浮框
  function syncPanel() { render(); }

  document.addEventListener('DOMContentLoaded', () => {
    const qTab = document.getElementById('msgQueueTab');
    const tTab = document.getElementById('taskBoardTab');
    const collapse = document.getElementById('sharedPanelCollapse');
    const panel = document.getElementById('msgQueuePanel');
    const footer = document.getElementById('sharedPanelFooter');

    function choose(view) {
      activeView = view;
      userChosen = true;
      if (collapsed) {
        collapsed = false;
        persistCollapsed();
      }
      render();
    }

    function toggleCollapse() {
      collapsed = !collapsed;
      persistCollapsed();
      render();
    }

    if (qTab) qTab.addEventListener('click', () => choose('queue'));
    if (tTab) tTab.addEventListener('click', () => choose('tasks'));
    if (collapse) collapse.addEventListener('click', toggleCollapse);
    // 整行（图标之间的空白、摘要文字等）点击也可折叠/展开；两个页签仍只切换视图
    if (footer) footer.addEventListener('click', (e) => {
      if (e.target.closest('.shared-tab') || e.target.closest('.shared-collapse')) return;
      toggleCollapse();
    });
    if (panel) panel.hidden = true;

    fetch('/api/layout').then(r => r.json()).then(data => {
      if (typeof data.msg_queue_collapsed === 'boolean') collapsed = data.msg_queue_collapsed;
      render();
    }).catch(() => {});
  });

  window.taskBoardApplyEvent = applyEvent;
  window.taskBoardOnSessionOpen = onSessionOpen;
  window.taskBoardOnTurnEnd = onTurnEnd;
  window.taskBoardSyncPanel = syncPanel;
  // 由内容变化方调用：自动切到指定页签（当前已是该页签时保持不动）
  window.taskBoardShowView = autoSwitch;
})();
