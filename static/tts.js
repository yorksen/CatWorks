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
// ===== 语音阅读（TTS）前端核心 =====
// 职责：文本清洗、DOM + Range 分段、逐段合成与预取、单一 <audio> 播放、
// 当前分段高亮（CSS Custom Highlight API）与滚动跟随、整篇文档/选区/聊天三种入口。
// 不修改文档与聊天 DOM，不写入会话数据。

(function () {
  'use strict';

  const MAX_SEGMENT = 280;
  const SENTENCE_END = new Set(['。', '！', '？', '!', '?', '；', ';']);
  // 朗读时需要整棵跳过的子树
  const EXCLUDE_SELECTOR = [
    'table', 'pre', 'img', 'video', 'audio', 'svg', 'canvas', 'script', 'style',
    'button', 'textarea', 'input', 'select', 'iframe', 'noscript',
    '.mermaid', '.chart', '[data-tts-skip]',
  ].join(',');
  // 静音 WAV：首次用户交互时用同一个播放器做自动播放解锁
  const SILENT_WAV = 'data:audio/wav;base64,UklGRiQAAABXQVZFZm10IBAAAAABAAEAQB8AAEAfAAABAAgAZGF0YQAAAAA=';

  const state = {
    audio: null,
    cfg: null,
    session: null,
  };

  // ---------- 配置 ----------

  async function loadConfig() {
    if (state.cfg) return state.cfg;
    try {
      const r = await fetch('/api/config');
      const j = await r.json();
      state.cfg = j.config || {};
    } catch (e) {
      state.cfg = {};
    }
    return state.cfg;
  }

  window.ttsUpdateConfig = function (cfg) {
    state.cfg = Object.assign({}, state.cfg || {}, cfg || {});
  };

  // 开启语音回复前的可用性检查：qwen 引擎必须已配置专用 Key
  window.ttsCanStart = async function () {
    const cfg = await loadConfig();
    if (engineOf(cfg) === 'qwen' && !String(cfg.tts_dashscope_api_key || '').trim()) {
      showError('请先在「设置 → 语音阅读」中填写 DashScope API Key');
      return false;
    }
    return true;
  };

  function engineOf(cfg) {
    const e = (cfg && cfg.tts_engine) || 'edge';
    return (e === 'qwen' || e === 'system') ? e : 'edge';
  }

  function showError(msg) {
    if (typeof showToast === 'function') showToast(msg, true);
  }

  // ---------- 音频与播放 ----------

  function getAudio() {
    if (!state.audio) {
      state.audio = new Audio();
      state.audio.preload = 'auto';
    }
    return state.audio;
  }

  function clampVolume(v) {
    const n = Number(v);
    if (isNaN(n)) return 1;
    return Math.max(0, Math.min(100, n)) / 100;
  }

  let _unlockDone = false;
  function unlockAudio() {
    if (_unlockDone || state.session) return;
    _unlockDone = true;
    const audio = getAudio();
    try {
      audio.src = SILENT_WAV;
      audio.volume = 0;
      const p = audio.play();
      if (p && typeof p.catch === 'function') p.catch(() => {});
      setTimeout(() => {
        if (state.session) return;
        try {
          audio.pause();
          audio.removeAttribute('src');
          audio.load();
        } catch (e) { /* 忽略 */ }
      }, 250);
    } catch (e) { /* 解锁失败不提示 */ }
  }
  window.ttsUnlockAudio = unlockAudio;
  document.addEventListener('pointerdown', unlockAudio, { once: true });
  document.addEventListener('keydown', unlockAudio, { once: true });

  async function synthesize(text, cfg) {
    const engine = engineOf(cfg);
    const body = {
      engine: engine,
      text: text,
      voice: cfg.tts_voice || '',
      rate: engine === 'qwen' ? 0 : (Number(cfg.tts_rate) || 0),
    };
    const r = await fetch('/api/tts/synthesize', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
    if (!r.ok) {
      let msg = '语音合成失败';
      try {
        const j = await r.json();
        msg = j.error || j.message || msg;
      } catch (e) { /* 非 JSON 错误 */ }
      throw new Error(msg);
    }
    const blob = await r.blob();
    if (!blob.size) throw new Error('语音合成失败：音频内容为空');
    return URL.createObjectURL(blob);
  }

  function playUrl(url, cfg, session) {
    return new Promise((resolve, reject) => {
      const audio = getAudio();
      const done = (err) => {
        audio.onended = null;
        audio.onerror = null;
        session.cancelPlay = null;
        if (err) reject(err); else resolve();
      };
      session.cancelPlay = () => done(new Error('cancelled'));
      audio.onended = () => done();
      audio.onerror = () => done(new Error('audio-error'));
      audio.src = url;
      audio.volume = clampVolume(cfg.tts_volume);
      let p;
      try {
        p = audio.play();
      } catch (e) {
        done(e);
        return;
      }
      if (p && typeof p.catch === 'function') p.catch(err => done(err));
    });
  }

  function stopAll() {
    const session = state.session;
    state.session = null;
    clearHighlight();
    if (session && session.cancelPlay) {
      try { session.cancelPlay(); } catch (e) { /* 忽略 */ }
    }
    const audio = state.audio;
    if (audio) {
      try { audio.pause(); } catch (e) { /* 忽略 */ }
      const src = audio.getAttribute('src');
      if (src && src.indexOf('blob:') === 0) {
        try { URL.revokeObjectURL(src); } catch (e) { /* 忽略 */ }
      }
      if (!state.session) {
        try {
          audio.removeAttribute('src');
          audio.load();
        } catch (e) { /* 忽略 */ }
      }
    }
    if (session) {
      if (session.button) setDocButton(session.button, false);
      if (typeof session.onStop === 'function') session.onStop();
      session.urls.forEach(u => {
        try { URL.revokeObjectURL(u); } catch (e) { /* 忽略 */ }
      });
      session.urls.clear();
    }
  }
  window.ttsStopAll = stopAll;

  // ---------- 高亮与滚动跟随 ----------

  function highlightSupported() {
    return typeof CSS !== 'undefined' && !!CSS.highlights &&
      typeof window.Highlight === 'function';
  }

  function clearHighlight() {
    if (!highlightSupported()) return;
    try { CSS.highlights.delete('tts-active'); } catch (e) { /* 忽略 */ }
  }

  // 滚动容器内 sticky/fixed 头部（阅读按钮所在 Banner）的高度：
  // 首行文字滚到容器顶部后会被这层横幅挡住，需要额外让出这段高度
  function stickyTopOffset(box) {
    let offset = 0;
    const kids = box ? box.children : null;
    if (!kids) return 0;
    for (let i = 0; i < kids.length; i++) {
      const st = getComputedStyle(kids[i]);
      if (st.position !== 'sticky' && st.position !== 'fixed') continue;
      if (parseFloat(st.top) > 0) continue;
      offset = Math.max(offset, kids[i].offsetHeight || 0);
    }
    return offset;
  }

  function scrollRangeIntoView(range) {
    if (!range || !range.startContainer) return;
    const node = range.startContainer;
    const el = node.nodeType === 1 ? node : node.parentElement;
    if (!el || !el.getBoundingClientRect) return;
    let box = el.parentElement;
    while (box && box !== document.body) {
      const st = getComputedStyle(box);
      if (/(auto|scroll)/.test(st.overflowY) && box.scrollHeight > box.clientHeight + 4) break;
      box = box.parentElement;
    }
    if (!box || box === document.body) return;
    const rect = range.getBoundingClientRect();
    const boxRect = box.getBoundingClientRect();
    const top = boxRect.top + stickyTopOffset(box) + 6;
    const bottom = boxRect.bottom - 6;
    let delta = 0;
    if (rect.top < top) delta = rect.top - top;
    else if (rect.bottom > bottom) delta = rect.bottom - bottom;
    if (!delta) return;
    const target = Math.max(0, box.scrollTop + delta);
    if (typeof box.scrollTo === 'function') {
      box.scrollTo({ top: target, behavior: 'smooth' });
    } else {
      box.scrollTop = target;
    }
  }

  function highlight(range) {
    if (!range || !highlightSupported()) return;
    try {
      CSS.highlights.delete('tts-active');
      CSS.highlights.set('tts-active', new Highlight(range));
      scrollRangeIntoView(range);
    } catch (e) { /* 高亮失败不影响朗读 */ }
  }

  // ---------- 文本抽取与分段 ----------

  const SKIP_CHAR_RE = /[\u200B-\u200D\u2060\uFEFF\uFE00-\uFE0F\u20E3]|[\u2190-\u21FF]|[\u2600-\u27BF]|[\u2B00-\u2BFF]|[\u{1F000}-\u{1FAFF}]/u;
  const READABLE_RE = /[0-9A-Za-z\u00C0-\u024F\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]/;

  function collectChars(root, range) {
    const chars = [];
    if (!root) return chars;
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, {
      acceptNode(node) {
        if (!node.nodeValue) return NodeFilter.FILTER_REJECT;
        const parent = node.parentElement;
        if (!parent) return NodeFilter.FILTER_REJECT;
        if (parent.closest(EXCLUDE_SELECTOR)) return NodeFilter.FILTER_REJECT;
        if (range) {
          try {
            if (!range.intersectsNode(node)) return NodeFilter.FILTER_REJECT;
          } catch (e) {
            return NodeFilter.FILTER_REJECT;
          }
        }
        return NodeFilter.FILTER_ACCEPT;
      },
    });
    let node;
    while ((node = walker.nextNode())) {
      const text = node.nodeValue;
      for (let i = 0; i < text.length; i++) {
        const ch = text[i];
        if (ch === '\r') continue;
        if (range) {
          let inside = false;
          try { inside = range.comparePoint(node, i) >= 0; } catch (e) { inside = false; }
          if (!inside) continue;
        }
        chars.push({ ch: ch, node: node, offset: i });
      }
    }
    return chars;
  }

  function makeRange(first, last) {
    if (!first || !last || !first.node || !last.node) return null;
    try {
      const r = document.createRange();
      r.setStart(first.node, first.offset);
      r.setEnd(last.node, last.offset + 1);
      return r;
    } catch (e) {
      return null;
    }
  }

  // 按句末标点与换行切分，合并到每段不超过 maxLen；超长硬切
  function splitChars(chars, maxLen) {
    const out = [];
    let cur = [];
    const emit = () => {
      let s = 0;
      let e = cur.length;
      while (s < e && /\s/.test(cur[s].ch)) s++;
      while (e > s && /\s/.test(cur[e - 1].ch)) e--;
      if (e > s) {
        const text = cur.slice(s, e).map(c => c.ch).join('').replace(/\s+/g, ' ').trim();
        if (text && READABLE_RE.test(text)) {
          out.push({ text: text, range: makeRange(cur[s], cur[e - 1]) });
        }
      }
      cur = [];
    };
    for (let i = 0; i < chars.length; i++) {
      const c = chars[i];
      if (SKIP_CHAR_RE.test(c.ch)) continue;
      cur.push(c);
      if (SENTENCE_END.has(c.ch) || c.ch === '\n') emit();
      else if (cur.length >= maxLen) emit();
    }
    emit();
    return out;
  }

  function extractSegments(root, range, maxLen) {
    return splitChars(collectChars(root, range), maxLen || MAX_SEGMENT);
  }

  function cleanMarkdown(raw) {
    let t = String(raw || '');
    t = t.replace(/```[\s\S]*?```/g, ' ').replace(/~~~[\s\S]*?~~~/g, ' ');
    t = t.replace(/!\[[^\]]*\]\([^)]*\)/g, ' ');
    t = t.replace(/\[([^\]]*)\]\([^)]*\)/g, '$1');
    t = t.replace(/https?:\/\/\S+/g, ' ');
    t = t.replace(/<[^>]+>/g, ' ');
    // 表格整段删除（含表头、分隔行与所有单元格文字）
    t = t.replace(/^[ \t]*\|.*\|[ \t]*$/gm, ' ');
    t = t.replace(/^[ \t]*[-:| ]{3,}[ \t]*$/gm, ' ');
    t = t.replace(/^[ \t]{0,3}#{1,6}[ \t]*/gm, '');
    t = t.replace(/^[ \t]*>+[ \t]?/gm, '');
    t = t.replace(/^[ \t]*[-*+][ \t]+/gm, '');
    t = t.replace(/^[ \t]*\d+[.)][ \t]+/gm, '');
    t = t.replace(/[*_~`]/g, '');
    t = t.replace(/\r/g, '');
    return t;
  }

  function splitPlain(text, maxLen) {
    const chars = Array.from(text).map(ch => ({ ch: ch, node: null, offset: 0 }));
    return splitChars(chars, maxLen || MAX_SEGMENT);
  }

  // ---------- 播放调度 ----------

  function handlePlaybackError(err) {
    if (!err) return;
    if (err.message === 'cancelled') return;
    if (err.name === 'NotAllowedError') {
      showError('系统阻止了自动播放，请点击任意位置后重试');
      return;
    }
    if (err.message === 'audio-error') {
      showError('语音播放失败，请重试');
      return;
    }
    const msg = String(err.message || err);
    showError(msg.indexOf('语音合成失败') === 0 ? msg : '语音合成失败：' + msg);
  }

  async function run(kind, segments, opts) {
    const options = opts || {};
    stopAll();
    if (!segments || !segments.length) return false;
    const cfg = Object.assign({}, await loadConfig(), options.cfg || {});
    const engine = engineOf(cfg);
    if (engine === 'qwen' && !String(cfg.tts_dashscope_api_key || '').trim()) {
      showError('请先在「设置 → 语音阅读」中填写 DashScope API Key');
      return false;
    }
    const session = {
      kind: kind,
      button: options.button || null,
      urls: new Set(),
      cancelPlay: null,
      onStop: options.onStop || null,
    };
    state.session = session;
    if (session.button) setDocButton(session.button, true);
    const total = segments.length;
    const jobs = new Array(total);
    const startJob = (i) => {
      if (i >= total || jobs[i]) return;
      jobs[i] = synthesize(segments[i].text, cfg).then(url => {
        session.urls.add(url);
        return url;
      });
      jobs[i].catch(() => { /* 由等待处统一处理 */ });
    };
    startJob(0);
    try {
      for (let i = 0; i < total; i++) {
        if (state.session !== session) break;
        startJob(i + 1);
        const url = await jobs[i];
        if (state.session !== session) {
          try { URL.revokeObjectURL(url); } catch (e) { /* 忽略 */ }
          session.urls.delete(url);
          break;
        }
        // 聊天窗口朗读不做文字高亮；文档与选区朗读高亮当前分段并滚动跟随
        if (kind !== 'chat') highlight(segments[i].range);
        await playUrl(url, cfg, session);
        session.urls.delete(url);
        try { URL.revokeObjectURL(url); } catch (e) { /* 忽略 */ }
      }
    } catch (err) {
      if (state.session === session) handlePlaybackError(err);
    } finally {
      if (state.session === session) {
        state.session = null;
        clearHighlight();
        if (session.button) setDocButton(session.button, false);
        if (typeof session.onStop === 'function') session.onStop();
      }
      session.urls.forEach(u => {
        try { URL.revokeObjectURL(u); } catch (e) { /* 忽略 */ }
      });
      session.urls.clear();
    }
    return true;
  }

  // ---------- 文档「阅读」按钮 ----------

  function setDocButton(btn, on) {
    if (!btn) return;
    btn.classList.toggle('pressed', !!on);
    btn.setAttribute('aria-pressed', on ? 'true' : 'false');
    btn.title = on ? '停止阅读' : '阅读';
  }

  window.ttsToggleDocument = function (button, container) {
    // 任何朗读（整篇文档、选区、聊天、试听）进行中，点击顶部按钮都只停止，不重新开始；
    // 选区朗读不点亮按钮凹陷态，因此按钮外观保持不变，仅承担停止作用。
    if (state.session) {
      stopAll();
      return false;
    }
    stopAll();
    const segments = extractSegments(container, null, MAX_SEGMENT);
    if (!segments.length) {
      showError('当前文档没有可朗读的文字');
      setDocButton(button, false);
      return false;
    }
    run('doc', segments, { button: button });
    return true;
  };

  window.ttsIsDocumentSpeaking = function (button) {
    // 只要当前会话绑定了顶部「阅读」按钮（整篇或选区朗读），都视为该按钮处于朗读中
    return !!(state.session && state.session.button &&
      (!button || state.session.button === button));
  };

  // ---------- 选区右键「阅读」 ----------

  window.ttsSpeakSelection = function (range, container, button) {
    stopAll();
    if (!range) return false;
    let root = container;
    if (!root) {
      const node = range.commonAncestorContainer;
      root = node && node.nodeType === 1 ? node : (node && node.parentElement);
    }
    const segments = extractSegments(root, range, MAX_SEGMENT);
    if (!segments.length) {
      showError('选中的文字没有可朗读的内容');
      return false;
    }
    run('selection', segments, { button: button || null });
    return true;
  };

  // ---------- 选区右键「从此处阅读」：从选区起点读到文末 ----------

  window.ttsSpeakFromSelection = function (range, container, button) {
    stopAll();
    if (!range || !container) return false;
    let from = null;
    try {
      from = document.createRange();
      from.setStart(range.startContainer, range.startOffset);
      from.setEnd(container, container.childNodes.length);
    } catch (e) {
      from = null;
    }
    const segments = extractSegments(container, from, MAX_SEGMENT);
    if (!segments.length) {
      showError('从选中位置到文末没有可朗读的内容');
      return false;
    }
    run('selection', segments, { button: button || null });
    return true;
  };

  // ---------- 聊天回答自动朗读 ----------

  window.ttsSpeakChat = function (bubble, rawText) {
    let segments = [];
    const root = bubble && bubble.querySelector
      ? (bubble.querySelector('.msg-answer') || bubble)
      : null;
    if (root) segments = extractSegments(root, null, MAX_SEGMENT);
    if (!segments.length && rawText) {
      segments = splitPlain(cleanMarkdown(rawText), MAX_SEGMENT);
    }
    if (!segments.length) return Promise.resolve(false);
    return run('chat', segments, {});
  };

  // ---------- 设置页「试听」按钮 ----------
  // 按传入的临时配置（设置页当前控件值，不必先应用）朗读一段固定测试文字；
  // 再次点击停止。音量、语速、音色均即时生效。
  window.ttsTogglePreview = function (button, cfg, text) {
    if (state.session && state.session.kind === 'preview') {
      stopAll();
      return false;
    }
    const raw = String(text || '').replace(/\s+/g, ' ').trim();
    if (!raw) return false;
    const setPressed = (on) => {
      if (!button) return;
      button.classList.toggle('pressed', on);
      button.setAttribute('aria-pressed', on ? 'true' : 'false');
      button.title = on ? '停止试听' : '试听当前语音设置';
    };
    setPressed(true);
    run('preview', [{ text: raw, range: null }], {
      cfg: cfg || {},
      onStop: () => setPressed(false),
    }).then(ok => { if (!ok) setPressed(false); });
    return true;
  };

  window.ttsIsPreviewing = function () {
    return !!(state.session && state.session.kind === 'preview');
  };

  window.ttsIsSpeaking = function () { return !!state.session; };
})();
