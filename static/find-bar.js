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
// ===== 窗口内文本查找（Ctrl/⌘+F） =====
// 单实例查找框 + 一套匹配引擎，服务于聊天、文档浏览、源码编辑与编辑预览窗口。
// 详细行为见 specs/done/窗口内文本查找.md：
// - 以块级段落为匹配单位，行内元素不打断匹配，不跨段落与 <br>
// - 折叠内容参与匹配，当前匹配落入折叠块时按由外到内自动展开
// - 源码编辑窗口只在高亮层 #docEditorHl 上包裹 <mark>，不触碰 textarea 内容与撤销栈
(function () {
  'use strict';

  const IS_MAC = document.documentElement.classList.contains('is-mac');
  const BLOCK_TAGS = new Set([
    'ADDRESS', 'ARTICLE', 'ASIDE', 'BLOCKQUOTE', 'DD', 'DETAILS', 'DIV', 'DL',
    'DT', 'FIELDSET', 'FIGCAPTION', 'FIGURE', 'FOOTER', 'FORM', 'H1', 'H2',
    'H3', 'H4', 'H5', 'H6', 'HEADER', 'HR', 'LI', 'MAIN', 'NAV', 'OL', 'P',
    'PRE', 'SECTION', 'SUMMARY', 'TABLE', 'TBODY', 'THEAD', 'TFOOT', 'TR',
    'TD', 'TH', 'UL',
  ]);

  const bar = document.getElementById('findBar');
  const input = document.getElementById('findInput');
  const btnCase = document.getElementById('findCase');
  const btnRegex = document.getElementById('findRegex');
  const btnPrev = document.getElementById('findPrev');
  const btnNext = document.getElementById('findNext');
  const btnClose = document.getElementById('findClose');
  if (!bar || !input || !btnCase || !btnRegex || !btnPrev || !btnNext || !btnClose) return;

  // 当前活动窗口：'chat' | 'main' | 'editor' | 'about'
  let _activeWin = 'chat';
  // 查找会话：{ win, kind, contentEl, query, caseSensitive, regex, matches, marks,
  //             index, error, timer, recomputeTimer, composing }
  let _session = null;
  // 编辑高亮层重绘后的重算合并定时器，避免连续键入时每次都全量扫描
  let _editorReapplyTimer = null;

  // ---------- 窗口判定 ----------

  function _winEl(win) {
    if (win === 'chat') return document.getElementById('qaView');
    if (win === 'main') return document.getElementById('docView');
    if (win === 'editor') return document.getElementById('editorView');
    if (win === 'about') return document.getElementById('aboutView');
    return null;
  }

  function _winVisible(win) {
    if (win === 'editor') {
      const panel = document.getElementById('editorPanel');
      const view = document.getElementById('editorView');
      return !!panel && !panel.hidden && !!view;
    }
    const el = _winEl(win);
    return !!el && !el.hidden;
  }

  // 活动窗口被隐藏时按「关于页 → 编辑面板 → 主面板文档 → 聊天」回退
  function _effectiveWin() {
    if (_winVisible(_activeWin)) return _activeWin;
    if (_winVisible('about')) return 'about';
    if (_winVisible('editor')) return 'editor';
    if (_winVisible('main')) return 'main';
    if (_winVisible('chat')) return 'chat';
    return null;
  }

  // 解析目标窗口的搜索内容容器；编辑态返回高亮层，编辑预览返回预览面板
  function _resolveTarget(win) {
    if (!win) win = _effectiveWin();
    if (!win || !_winVisible(win)) return null;
    if (win === 'chat') {
      const list = document.getElementById('chatList');
      if (!list) return null;
      return { win, winEl: document.getElementById('qaView'), contentEl: list, kind: 'chat' };
    }
    if (win === 'about') {
      // 关于页：搜索正文区域，头部 banner（返回/标题）不参与匹配
      const view = document.getElementById('aboutView');
      const body = view && view.querySelector('.about-body');
      if (!view || !body) return null;
      return { win, winEl: view, contentEl: body, kind: 'text' };
    }
    const view = document.getElementById(win === 'editor' ? 'editorView' : 'docView');
    const content = document.getElementById(win === 'editor' ? 'editorContent' : 'docContent');
    if (!view || !content) return null;
    if (view.classList.contains('doc-editing')) {
      const pv = document.getElementById('docPreviewPane');
      if (pv && content.classList.contains('previewing')) {
        return { win, winEl: view, contentEl: pv, kind: 'text' };
      }
      const hl = document.getElementById('docEditorHl');
      if (hl) return { win, winEl: view, contentEl: hl, kind: 'editor' };
      return null;
    }
    return { win, winEl: view, contentEl: content, kind: 'text' };
  }

  function _winOfNode(node) {
    if (!node || !node.closest) return null;
    if (node.closest('#findBar')) return null;   // 查找框自身不改变活动窗口
    if (node.closest('#editorView')) return 'editor';
    if (node.closest('#docView')) return 'main';
    if (node.closest('#aboutView')) return 'about';
    if (node.closest('#qaView')) return 'chat';
    return null;
  }

  function _trackActivity(e) {
    const win = _winOfNode(e.target);
    if (win) _activeWin = win;
  }
  document.addEventListener('pointerdown', _trackActivity, true);
  document.addEventListener('focusin', _trackActivity, true);

  // 打开文档 / 进入编辑 / 切换预览时由对应逻辑显式设置活动窗口；
  // 活动窗口变化视为切换到另一个窗口，立即结束旧窗口的查找会话。
  function _setActiveWindow(win) {
    if (!win || (win !== 'chat' && win !== 'main' && win !== 'editor' && win !== 'about')) return;
    _activeWin = win;
    if (_session && _session.win !== win) _close();
  }
  window.findBarSetActiveWindow = _setActiveWindow;

  // ---------- 查找框显隐与停靠 ----------

  function _dock() {
    if (!_session || bar.hidden) return;
    const target = _resolveTarget(_session.win);
    if (!target) return;
    const z = parseFloat(document.body.style.zoom) || 1;
    const rootRect = target.winEl.getBoundingClientRect();
    let top;
    let right;
    if (_session.win === 'chat') {
      const list = document.getElementById('chatList') || target.winEl;
      const r = list.getBoundingClientRect();
      top = r.top + 12;
      right = window.innerWidth - r.right + 20;
    } else {
      const header = target.winEl.querySelector('.doc-header')
        || target.winEl.querySelector('.settings-header');
      const hr = header ? header.getBoundingClientRect() : rootRect;
      top = hr.bottom + 8;
      right = window.innerWidth - rootRect.right + 16;
    }
    bar.style.top = (top / z) + 'px';
    bar.style.right = (right / z) + 'px';
    bar.style.left = 'auto';
    bar.style.maxWidth = Math.max(160, rootRect.width / z - 24) + 'px';
  }

  function _setOptionUI(caseSensitive, useRegex) {
    btnCase.setAttribute('aria-pressed', caseSensitive ? 'true' : 'false');
    btnCase.classList.toggle('active', !!caseSensitive);
    btnRegex.setAttribute('aria-pressed', useRegex ? 'true' : 'false');
    btnRegex.classList.toggle('active', !!useRegex);
  }

  function _updateNav() {
    const ok = !!_session && !_session.error && _session.matches.length > 0;
    btnPrev.disabled = !ok;
    btnNext.disabled = !ok;
  }

  function _setError(on) {
    bar.classList.toggle('find-invalid', !!on);
    input.title = on ? '正则表达式无效' : '';
  }

  // 取当前窗口内的选区文本作为预填（单行，≤200 字符）
  function _selectionText(target) {
    const oneLine = s => String(s || '').replace(/[\r\n]+/g, ' ').trim().slice(0, 200);
    if (target.kind === 'editor') {
      const ta = document.getElementById('docEditor');
      if (ta && ta.selectionStart !== ta.selectionEnd) {
        return oneLine(ta.value.slice(ta.selectionStart, ta.selectionEnd));
      }
      return '';
    }
    const sel = window.getSelection && window.getSelection();
    if (!sel || !sel.rangeCount || sel.isCollapsed) return '';
    const range = sel.getRangeAt(0);
    if (!target.contentEl.contains(range.commonAncestorContainer)) return '';
    return oneLine(sel.toString());
  }

  function _open() {
    const win = _effectiveWin();
    if (!win) return;
    const target = _resolveTarget(win);
    if (!target) return;
    // 换窗口或同一窗口切换了呈现载体（浏览/编辑/预览）都开新会话
    if (_session && (_session.win !== win || _session.kind !== target.kind)) _close();
    const fresh = !_session;
    if (fresh) {
      const prefill = _selectionText(target);
      _session = {
        win, kind: target.kind, contentEl: target.contentEl,
        query: prefill, caseSensitive: false, regex: false,
        matches: [], marks: [], index: -1, error: false,
        timer: null, recomputeTimer: null, composing: false,
      };
      input.value = prefill;
      _setOptionUI(false, false);
      _setError(false);
    } else {
      _session.contentEl = target.contentEl;
      _session.kind = target.kind;
    }
    bar.hidden = false;
    _dock();
    if (fresh) {
      if (_session.query) _runQuery(true);
      else { _clearHighlights(); _updateNav(); }
    }
    try { input.focus(); input.select(); } catch (e) { input.focus(); }
  }

  function _close() {
    if (_session) {
      _clearHighlights();
      clearTimeout(_session.timer);
      clearTimeout(_session.recomputeTimer);
      _session = null;
    }
    bar.hidden = true;
    bar.classList.remove('find-invalid');
    input.value = '';
    input.title = '';
    _setOptionUI(false, false);
    _updateNav();
  }
  window.findBarClose = _close;

  // 同一文档浏览 / 编辑 / 预览切换、打开另一文件、关闭面板等场景由调用方显式结束查找
  window.findBarCloseOnModeSwitch = function () { if (_session) _close(); };

  // ---------- 文本单元收集 ----------

  function _isExcludedEl(el) {
    const tag = el.tagName;
    // HTML 内嵌 SVG（Mermaid）的 tagName 为小写 'svg'，需同时排除
    if (tag === 'SCRIPT' || tag === 'STYLE' || tag === 'NOSCRIPT' || tag === 'SVG' || tag === 'svg') return true;
    const cls = el.classList;
    if (!cls) return false;
    return cls.contains('find-bar') || cls.contains('doc-header') || cls.contains('md-toolbar')
      || cls.contains('doc-gutter') || cls.contains('msg-actions');
  }

  function _isHiddenEl(el) {
    if (el.hidden) return true;
    try {
      const st = getComputedStyle(el);
      return st.display === 'none' || st.visibility === 'hidden';
    } catch (e) { return false; }
  }

  // 隐藏容器若存在展开入口，则其内部文本参与匹配，并在需要时自动展开
  function _expanderFor(el) {
    const prev = el.previousElementSibling;
    if (!prev) return null;
    if (prev.classList && prev.classList.contains('graph-toggle')) return () => prev.click();
    if (prev.getAttribute && prev.getAttribute('aria-expanded') === 'false') return () => prev.click();
    return null;
  }

  // 按块级段落收集文本节点；返回 [{ text, segs:[{node,text,start}] }]
  function _collectUnits(root) {
    const units = [];
    let cur = null;
    function flush() {
      if (cur && cur.segs.length) {
        cur.text = cur.segs.map(s => s.text).join('');
        if (cur.text.length) units.push(cur);
      }
      cur = null;
    }
    function ensure() {
      if (!cur) cur = { text: '', segs: [], len: 0 };
      return cur;
    }
    function addText(node) {
      const t = node.nodeValue;
      if (!t) return;
      const u = ensure();
      u.segs.push({ node, text: t, start: u.len });
      u.len += t.length;
    }
    function walk(el, inClosedDetails) {
      for (let child = el.firstChild; child; child = child.nextSibling) {
        if (child.nodeType === 3) { addText(child); continue; }
        if (child.nodeType !== 1) continue;
        if (child.tagName === 'BR') { flush(); continue; }
        if (_isExcludedEl(child)) continue;
        // 原生折叠块：未展开时内部文本仍参与匹配（不同引擎对 hidden 的计算值不一致，
        // 这里显式放行 details 内部，保证折叠内容始终可被搜索到）
        if (child.tagName === 'DETAILS') {
          flush();
          walk(child, inClosedDetails || !child.open);
          flush();
          continue;
        }
        if (_isHiddenEl(child) && !inClosedDetails && !_expanderFor(child)) continue;
        if (BLOCK_TAGS.has(child.tagName)) {
          flush();
          walk(child, inClosedDetails);
          flush();
        } else {
          walk(child, inClosedDetails);
        }
      }
    }
    walk(root, false);
    flush();
    return units;
  }

  function _escapeRegExp(s) {
    return s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  }

  function _buildMatches(units, query, caseSensitive, useRegex) {
    if (!query) return { matches: [], error: false };
    let re;
    if (useRegex) {
      try {
        re = new RegExp(query, 'g' + (caseSensitive ? '' : 'i'));
      } catch (e) {
        return { matches: [], error: true };
      }
    } else {
      re = new RegExp(_escapeRegExp(query), 'g' + (caseSensitive ? '' : 'i'));
    }
    const matches = [];
    for (const u of units) {
      re.lastIndex = 0;
      let m;
      while ((m = re.exec(u.text)) !== null) {
        // 零长度匹配忽略：不计数、不高亮、不参与导航
        if (m[0].length === 0) { re.lastIndex++; continue; }
        matches.push({ unit: u, start: m.index, end: m.index + m[0].length });
      }
    }
    return { matches, error: false };
  }

  // ---------- 高亮 ----------

  function _removeMarksFrom(el) {
    const parents = new Set();
    const marks = el.querySelectorAll('mark.find-hit');
    marks.forEach(mark => {
      const p = mark.parentNode;
      if (!p) return;
      parents.add(p);
      while (mark.firstChild) p.insertBefore(mark.firstChild, mark);
      p.removeChild(mark);
    });
    parents.forEach(p => { try { p.normalize(); } catch (e) { /* 忽略 */ } });
  }

  function _clearHighlights() {
    if (!_session) return;
    if (_session.contentEl) _removeMarksFrom(_session.contentEl);
    _session.marks = [];
    _session.matches = [];
  }

  function _applyHighlights() {
    const s = _session;
    if (!s || !s.matches.length) return;
    const byNode = new Map();
    for (let i = 0; i < s.matches.length; i++) {
      const m = s.matches[i];
      for (const seg of m.unit.segs) {
        const segStart = seg.start;
        const segEnd = seg.start + seg.text.length;
        if (segEnd <= m.start || segStart >= m.end) continue;
        const start = Math.max(m.start, segStart) - segStart;
        const end = Math.min(m.end, segEnd) - segStart;
        if (end <= start) continue;
        if (!byNode.has(seg.node)) byNode.set(seg.node, []);
        byNode.get(seg.node).push({ start, end, idx: i });
      }
    }
    const marks = [];
    byNode.forEach((ranges, node) => {
      if (!node.parentNode) return;
      // 从后往前切分，保证前面的偏移仍然有效
      ranges.sort((a, b) => b.start - a.start);
      for (const r of ranges) {
        try {
          node.splitText(r.end);
          const mid = node.splitText(r.start);
          const mark = document.createElement('mark');
          mark.className = 'find-hit';
          mark.dataset.findIdx = String(r.idx);
          mid.parentNode.insertBefore(mark, mid);
          mark.appendChild(mid);
          marks.push(mark);
        } catch (e) { /* 文本节点已变化时忽略单处高亮 */ }
      }
    });
    s.marks = marks;
  }

  function _marksFor(idx) {
    if (!_session || !_session.contentEl) return [];
    return Array.prototype.filter.call(
      _session.contentEl.querySelectorAll('mark.find-hit'),
      m => m.dataset.findIdx === String(idx)
    );
  }

  function _setCurrent() {
    const s = _session;
    if (!s || !s.contentEl) return;
    s.contentEl.querySelectorAll('mark.find-hit-current').forEach(m => {
      m.classList.remove('find-hit-current');
    });
    if (s.index < 0) return;
    _marksFor(s.index).forEach(m => m.classList.add('find-hit-current'));
  }

  // ---------- 滚动与折叠展开 ----------

  // 从命中标记向上找最近的纵向滚动容器（聊天 #chatList、文档 .doc-view、预览面板等）
  function _scrollParent(node) {
    let el = node.parentElement;
    while (el && el !== document.body) {
      try {
        const st = getComputedStyle(el);
        if (/(auto|scroll)/.test(st.overflowY) && el.scrollHeight > el.clientHeight + 1) return el;
      } catch (e) { /* 忽略 */ }
      el = el.parentElement;
    }
    return null;
  }

  function _scrollToMark(mark) {
    const s = _session;
    if (!s || !mark) return;
    if (s.kind === 'editor') {
      const ta = document.getElementById('docEditor');
      if (!ta) return;
      const target = mark.offsetTop - ta.clientHeight / 2 + (mark.offsetHeight || 0) / 2;
      const max = Math.max(0, ta.scrollHeight - ta.clientHeight);
      ta.scrollTop = Math.max(0, Math.min(target, max));
      return;
    }
    const sc = _scrollParent(mark);
    if (!sc) {
      try { mark.scrollIntoView({ block: 'center', inline: 'nearest' }); } catch (e) { /* 忽略 */ }
      return;
    }
    const mr = mark.getBoundingClientRect();
    const cr = sc.getBoundingClientRect();
    const delta = mr.height > cr.height
      ? mr.top - cr.top
      : (mr.top - cr.top) - (cr.height - mr.height) / 2;
    sc.scrollTop += delta;
  }

  // 当前匹配的全部折叠祖先（由外到内）
  function _collapsedAncestors(node) {
    const out = [];
    if (!_session) return out;
    let el = node.parentElement;
    while (el && el !== _session.contentEl && el !== document.body) {
      if (el.tagName === 'DETAILS' && !el.open) out.push(el);
      else if (_isHiddenEl(el) && _expanderFor(el)) out.push(el);
      el = el.parentElement;
    }
    return out.reverse();
  }

  function _revealAndScroll(idx) {
    const s = _session;
    if (!s || idx < 0) return;
    const first = _marksFor(idx)[0];
    if (!first) return;
    let expanded = false;
    for (const anc of _collapsedAncestors(first)) {
      try {
        if (anc.tagName === 'DETAILS') {
          if (!anc.open) { anc.open = true; expanded = true; }
        } else if (_isHiddenEl(anc)) {
          const fn = _expanderFor(anc);
          if (!fn) break;   // 某层缺少展开入口：停在该层，保持索引不高亮、不报错
          fn();
          expanded = true;
        }
      } catch (e) { break; }
    }
    if (expanded) {
      // 展开后布局变化；异步渲染场景等待后补一次滚动（≤500ms）
      requestAnimationFrame(() => _scrollToMark(_marksFor(idx)[0]));
      setTimeout(() => {
        if (_session === s && s.index === idx) _scrollToMark(_marksFor(idx)[0]);
      }, 300);
      return;
    }
    _scrollToMark(first);
  }

  // ---------- 查询与导航 ----------

  function _runQuery(resetIndex) {
    const s = _session;
    if (!s) return;
    const target = _resolveTarget(s.win);
    if (!target) { _close(); return; }
    s.contentEl = target.contentEl;
    s.kind = target.kind;
    _clearHighlights();
    _dock();
    if (!s.query) {
      s.index = -1;
      s.error = false;
      _setError(false);
      _updateNav();
      return;
    }
    const units = _collectUnits(s.contentEl);
    const res = _buildMatches(units, s.query, s.caseSensitive, s.regex);
    s.error = res.error;
    s.matches = res.matches;
    _setError(res.error);
    if (res.error) {
      s.index = -1;
      _updateNav();
      return;
    }
    if (resetIndex) s.index = s.matches.length ? 0 : -1;
    else if (!s.matches.length) s.index = -1;
    else if (s.index < 0) s.index = 0;
    else if (s.index >= s.matches.length) s.index = s.matches.length - 1;
    _applyHighlights();
    _setCurrent();
    _updateNav();
    if (resetIndex && s.index >= 0) _revealAndScroll(s.index);
  }

  function _go(delta) {
    const s = _session;
    if (!s || s.error || !s.matches.length) return;
    const len = s.matches.length;
    const base = s.index < 0 ? 0 : s.index;
    s.index = (base + delta % len + len) % len;
    _setCurrent();
    _revealAndScroll(s.index);
  }

  function _toggleCase() {
    if (!_session) return;
    _session.caseSensitive = !_session.caseSensitive;
    _setOptionUI(_session.caseSensitive, _session.regex);
    if (_session.query) _runQuery(true);
  }

  function _toggleRegex() {
    if (!_session) return;
    _session.regex = !_session.regex;
    _setOptionUI(_session.caseSensitive, _session.regex);
    if (_session.query) _runQuery(true);
  }

  // ---------- 快捷键 ----------

  function _blockedView() {
    // 设置/日志/关于页用 hidden 属性切换；图片、媒体与确认弹窗用 class 切换 display
    const viewOpen = el => !!el && !el.hidden;
    const overlayOpen = el => {
      if (!el) return false;
      try { return getComputedStyle(el).display !== 'none'; } catch (e) { return false; }
    };
    if (viewOpen(document.getElementById('settingsView'))) return true;
    if (viewOpen(document.getElementById('logView'))) return true;
    if (overlayOpen(document.getElementById('imgViewer'))) return true;
    if (overlayOpen(document.getElementById('mediaViewer'))) return true;
    if (overlayOpen(document.getElementById('confirmModal'))) return true;
    return false;
  }

  document.addEventListener('keydown', function (e) {
    const key = (e.key || '').toLowerCase();
    const mod = IS_MAC ? (e.metaKey || e.ctrlKey) : e.ctrlKey;
    if (!mod || e.shiftKey || e.altKey || key !== 'f') return;
    if (_blockedView()) return;
    if (!_resolveTarget(_effectiveWin())) return;
    e.preventDefault();
    e.stopPropagation();
    _open();
  }, true);

  bar.addEventListener('keydown', function (e) {
    if (!_session) return;
    const k = (e.key || '').toLowerCase();
    if (e.key === 'Escape') {
      e.preventDefault();
      e.stopPropagation();
      _close();
      return;
    }
    if (k === 'enter') {
      e.preventDefault();
      e.stopPropagation();
      _go(e.shiftKey ? -1 : 1);
      return;
    }
    if (e.altKey && k === 'c') {
      e.preventDefault();
      e.stopPropagation();
      _toggleCase();
      return;
    }
    if (e.altKey && k === 'r') {
      e.preventDefault();
      e.stopPropagation();
      _toggleRegex();
    }
  });

  // ---------- 输入与按钮 ----------

  function _commitQuery(q) {
    if (!_session) return;
    _session.query = q;
    _runQuery(true);
  }

  input.addEventListener('input', function () {
    if (!_session || _session.composing) return;
    clearTimeout(_session.timer);
    _session.timer = setTimeout(() => {
      if (_session && !_session.composing) _commitQuery(input.value);
    }, 150);
  });
  input.addEventListener('compositionstart', function () {
    if (!_session) return;
    _session.composing = true;
    clearTimeout(_session.timer);
  });
  input.addEventListener('compositionend', function () {
    if (!_session) return;
    _session.composing = false;
    clearTimeout(_session.timer);
    _commitQuery(input.value);
  });

  // 选项与导航按钮按下时保持输入框焦点
  [btnCase, btnRegex, btnPrev, btnNext, btnClose].forEach(btn => {
    btn.addEventListener('mousedown', e => e.preventDefault());
  });
  btnCase.addEventListener('click', _toggleCase);
  btnRegex.addEventListener('click', _toggleRegex);
  btnPrev.addEventListener('click', () => _go(-1));
  btnNext.addEventListener('click', () => _go(1));
  btnClose.addEventListener('click', _close);

  // ---------- 外部内容变化 ----------

  function _scheduleRecompute() {
    const s = _session;
    if (!s) return;
    clearTimeout(s.recomputeTimer);
    s.recomputeTimer = setTimeout(() => {
      if (_session === s && s.query) _runQuery(false);
    }, 200);
  }

  window.findBarOnChatChanged = function () {
    if (!_session || _session.win !== 'chat') return;
    _scheduleRecompute();
  };
  window.findBarOnDocChanged = function (win) {
    if (!_session || _session.win !== win || _session.kind === 'editor') return;
    _scheduleRecompute();
  };
  window.findBarOnEditorRedrawn = function (win) {
    if (!_session || _session.win !== win || _session.kind !== 'editor') return;
    // 高亮层被 _syncDocEditorHl 整体重绘，旧的 <mark> 已随 innerHTML 消失，
    // 合并防抖后按当前查询与索引重新计算高亮（不重置索引、不滚动）。
    clearTimeout(_editorReapplyTimer);
    _editorReapplyTimer = setTimeout(() => {
      if (_session && _session.win === win && _session.kind === 'editor' && _session.query) {
        _runQuery(false);
      }
    }, 120);
  };

  // 目标窗口被隐藏（返回聊天、关闭文档、收起编辑面板、进入设置/关于页等）时自动结束查找
  ['qaView', 'docView', 'editorPanel', 'aboutView'].forEach(id => {
    const el = document.getElementById(id);
    if (!el || !window.MutationObserver) return;
    new MutationObserver(() => {
      if (_session && !_winVisible(_session.win)) _close();
    }).observe(el, { attributes: true, attributeFilter: ['hidden'] });
  });

  window.addEventListener('resize', () => { if (_session) _dock(); });
  document.addEventListener('pointerup', () => { if (_session) _dock(); });
})();
