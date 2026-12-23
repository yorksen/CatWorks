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
// ===== 布局持久化（服务端存储，兼容 .app 打包后 WKWebView 无 localStorage 的场景）=====
let _layoutData = {};
let _layoutSaveTimer = null;
async function loadLayout() {
  try {
    const r = await fetch('/api/layout');
    _layoutData = await r.json();
  } catch (e) { _layoutData = {}; }
  return _layoutData;
}
function saveLayout() {
  if (_layoutSaveTimer) clearTimeout(_layoutSaveTimer);
  _layoutSaveTimer = setTimeout(() => {
    fetch('/api/layout', { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify(_layoutData) }).catch(()=>{});
  }, 300);
}
function saveLayoutNow() {
  if (_layoutSaveTimer) { clearTimeout(_layoutSaveTimer); _layoutSaveTimer = null; }
  fetch('/api/layout', { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify(_layoutData) }).catch(()=>{});
}
// 聊天区最小宽度：与 layout-drag.js 的 CHAT_MIN_W、协作模式 EDITOR_MAIN_MIN 一致
const LAYOUT_CHAT_MIN = 28;

// 恢复布局或窗口缩小时收敛过宽的栏位（资产栏 → 编辑面板 → 侧栏），
// 保证聊天区始终 ≥ 28px：既避免左右把手重合，也避免资产栏向左压住侧栏底部按钮。
// 只调整 CSS 变量，不改写保存值——窗口放大后可回弹到用户原先的宽度。
function clampLayoutWidths() {
  const root = document.documentElement;
  const read = (name) => Math.max(0, parseFloat(getComputedStyle(root).getPropertyValue(name)) || 0);
  let sw = read('--sidebar-width');
  let aw = read('--assets-width');
  let ed = read('--editor-width');
  let excess = sw + aw + ed + LAYOUT_CHAT_MIN - window.innerWidth;
  if (excess <= 0) return false;
  const before = [sw, aw, ed];
  let take = Math.min(aw, excess); aw -= take; excess -= take;
  take = Math.min(ed, excess); ed -= take; excess -= take;
  take = Math.min(sw, excess); sw -= take;
  root.style.setProperty('--assets-width', Math.round(aw) + 'px');
  root.style.setProperty('--editor-width', Math.round(ed) + 'px');
  root.style.setProperty('--sidebar-width', Math.round(sw) + 'px');
  return [sw, aw, ed].some((v, i) => v !== before[i]);
}
// 应用保存的布局值（在 loadLayout 完成后调用）
function applyLayout() {
  const root = document.documentElement;
  // 左侧边栏宽度（允许 0 = 折叠）
  const sw = parseInt(_layoutData.sidebar_width, 10);
  if (!isNaN(sw) && sw >= 0) {
    const maxW = Math.floor(window.innerWidth * 0.7);
    root.style.setProperty('--sidebar-width', Math.min(sw, maxW) + 'px');
  }
  // 右侧资产边栏宽度
  const aw = parseInt(_layoutData.assets_width, 10);
  if (!isNaN(aw) && aw > 0) {
    const maxW = Math.floor(window.innerWidth * 0.6);
    root.style.setProperty('--assets-width', Math.min(aw, maxW) + 'px');
    if (aw > 0) setTimeout(() => { if (typeof loadAssetsTree === 'function') loadAssetsTree(); }, 100);
  }
  // 聊天输入框高度
  const ch = parseInt(_layoutData.chat_input_height, 10);
  if (!isNaN(ch) && ch >= 44) {
    const ta = document.getElementById('query');
    if (ta) {
      const maxH = Math.round(window.innerHeight * 0.5);
      ta.style.height = Math.min(ch, maxH) + 'px';
    }
  }
  // 资产边栏折叠打标：以实际生效宽度为准（保存值 ≤ 0 时不设置变量，走 CSS 默认宽度）
  // 先收敛超宽栏位（窗口比保存值时更窄的情况），再按收敛后的宽度打标
  clampLayoutWidths();
  const curAw = parseFloat(getComputedStyle(root).getPropertyValue('--assets-width')) || 0;
  onAssetsWidthChange(curAw);
  // 字体大小：小/中/大 → zoom 缩放
  applyFontSize(_layoutData.font_size || 'small');
  // 左侧边栏宽度 ≤ 0 → 启动即进入可视化编辑模式（与拖拽逻辑一致）
  // 0 是合法折叠宽度，不能用 `|| 280`（会把协作模式误判为普通模式）
  const curSw = parseFloat(getComputedStyle(root).getPropertyValue('--sidebar-width'));
  onSidebarWidthChange(isNaN(curSw) ? 280 : curSw);
}
function applyFontSize(size) {
  const scale = size === 'large' ? 1.3 : size === 'medium' ? 1.15 : 1;
  document.documentElement.style.setProperty('--zoom', scale);
  document.body.style.zoom = scale;
  // 用 JS 精确设置 .main 高度，避免 vh 与 innerHeight 的偏差
  // 减去 .main 的 top 偏移（如 sidebar 在移动端为 static 时），确保不超出视口
  const main = document.querySelector('.main');
  if (main) {
    const top = main.getBoundingClientRect().top;
    main.style.height = ((window.innerHeight / scale) - top) + 'px';
  }
}
window.addEventListener('resize', () => {
  const scale = parseFloat(getComputedStyle(document.documentElement).getPropertyValue('--zoom')) || 1;
  const main = document.querySelector('.main');
  if (main) {
    const top = main.getBoundingClientRect().top;
    main.style.height = ((window.innerHeight / scale) - top) + 'px';
  }
  // 窗口变窄时先收敛左右栏，避免资产栏向左压住侧栏底部按钮、聊天区被挤到 0
  if (clampLayoutWidths()) {
    const aw = parseFloat(getComputedStyle(document.documentElement).getPropertyValue('--assets-width')) || 0;
    const sw = parseFloat(getComputedStyle(document.documentElement).getPropertyValue('--sidebar-width')) || 0;
    if (typeof onAssetsWidthChange === 'function') onAssetsWidthChange(aw);
    if (typeof onSidebarWidthChange === 'function') onSidebarWidthChange(sw);
  }
});
// 页面加载时先获取布局数据，再应用
loadLayout().then(applyLayout);

// 当前选中的检索模式（默认自动，由 LLM 经 ReAct 自主选择工具）
let currentMode = 'none';
let chatHistory = [];  // 当前会话的对话历史 [{mid, role, content}, ...]，随请求发给大模型
// 多会话并发问答：sessionId → 进行中问答的记录 {abortCtrl, stopped, events, bubble, curBlock, ...}
// 一个会话同时只允许一个进行中的问答；不同会话的问答互不影响（切换会话不中断流）。
const inflight = new Map();
// 各会话的对话历史缓存：sessionId → 数组；chatHistory 始终指向当前会话的数组
const sessionHistories = new Map();
let _msgSeq = 0;       // 消息自增 ID，用于气泡删除时同步移除 chatHistory 中的记录

// 当前正在显示的会话是否处于"回答中"
function curInflight() { return currentSessionId ? inflight.get(currentSessionId) : null; }

// 依据当前会话的回答状态刷新发送/停止按钮（圆形图标按钮：三角=发送，红色方块=停止）
// 存在解析中的附件占位 chip 时禁用发送并显示进度圈（停止态不受影响，停止按钮始终可用）
function updateAskBtn() {
  const btn = document.getElementById('askBtn');
  if (!btn) return;
  const rec = curInflight();
  btn.classList.remove('parsing');   // 解析中样式只在无进行中问答时生效
  if (rec && rec.stopping) {
    // 停止中：按钮禁用以待后端真正结束，界面显示进度圈（不回退为发送）
    btn.classList.add('stop', 'stopping');
    btn.title = '正在停止…';
    btn.onclick = null;
    btn.disabled = true;
    return;
  }
  btn.classList.remove('stopping');
  if (rec) {
    btn.classList.add('stop');
    btn.title = '停止';
    btn.onclick = stopAsk;
    btn.disabled = false;
    return;
  }
  btn.classList.remove('stop');
  // hasParsingAttach 由 app-attach.js 定义（加载在本文件之后，需做存在性保护）
  const parsing = typeof window.hasParsingAttach === 'function' && window.hasParsingAttach();
  btn.classList.toggle('parsing', parsing);
  btn.title = parsing ? '附件解析中…' : '发送';
  btn.onclick = ask;
  btn.disabled = parsing;
}
// 多会话状态
let sessions = [];        // 会话列表 [{id,name,created_at,updated_at,msg_count}]
let currentSessionId = null; // 当前激活的会话 id
const MODE_LABELS = {
  none: '无知识库', auto: '自动检索', entity: '实体检索', vector: '向量检索', hybrid: 'BM25向量检索'
};

// 深度思考档位：循环切换 关闭→低→高→最高→关闭
const DEEP_THINK_LEVELS = ['off', 'low', 'high', 'max'];
const DEEP_THINK_LABELS = {off: '关闭', low: '低', high: '高', max: '最高'};
let currentDeepThink = 'off';
// 审批方式：手动审批（默认）/ 自动审批（AI 代答）。按会话持久化到 ui_prefs.approvalMode。
const APPROVAL_MODES = ['manual', 'ai'];
const APPROVAL_LABELS = {manual: '手动审批', ai: '自动审批'};
let currentApprovalMode = 'manual';
let currentCompletionNotify = false;
const _completionNotifyIntents = new Map();

// ===== 输入区配置（按会话独立持久化）=====
// 每个会话在 会话库中单独保存一套输入区配置，切换会话即整体恢复。
// 新增配置只需在 INPUT_PREF_FIELDS 登记一个字段（复选框控件或 get/set），
// 保存、恢复、会话切换与重启还原都会自动覆盖，无需改动其他位置。
const INPUT_PREF_DEFAULTS = {
  mode: 'none', webSearch: true, docParse: false, ttsReply: false, deepThink: 'off',
  approvalMode: 'manual', completionNotify: false
};
const INPUT_PREF_FIELDS = [
  {key: 'mode', get: () => currentMode, set: applyRetrievalMode},
  {key: 'webSearch', checkbox: 'webSearchInput', toggle: 'webSearchToggle'},
  {key: 'docParse', checkbox: 'docParseInput', toggle: 'docParseToggle',
   set: v => { window._docParseEnhanced = v; }},
  {key: 'ttsReply', checkbox: 'ttsReplyInput', toggle: 'ttsReplyToggle'},
  {key: 'deepThink', get: () => currentDeepThink, set: applyDeepThinkLevel},
  {key: 'approvalMode', get: () => currentApprovalMode, set: applyApprovalMode},
  {key: 'completionNotify', get: () => currentCompletionNotify, set: applyCompletionNotify},
];

// 应用检索模式：同步互斥勾选态；非法值回落默认（无知识库）
function applyRetrievalMode(mode) {
  currentMode = ['auto', 'vector', 'hybrid', 'entity', 'none'].includes(mode)
    ? mode : INPUT_PREF_DEFAULTS.mode;
  document.querySelectorAll('.plus-menu-item[data-mode]').forEach(b => {
    b.classList.toggle('checked', b.dataset.mode === currentMode);
  });
}
// 应用深度思考档位：非法值回落关闭
function applyDeepThinkLevel(level) {
  currentDeepThink = DEEP_THINK_LEVELS.includes(level)
    ? level : INPUT_PREF_DEFAULTS.deepThink;
  updateDeepThinkBtn();
}
// 采集当前输入区全部配置（供保存/入队前快照复用）
function collectInputPrefs() {
  const prefs = {};
  for (const f of INPUT_PREF_FIELDS) {
    prefs[f.key] = f.checkbox
      ? document.getElementById(f.checkbox)?.checked === true
      : f.get();
  }
  return prefs;
}
// 用一份配置整体刷新输入区控件（缺失项回落默认值）
function applyInputPrefs(raw) {
  const prefs = Object.assign({}, INPUT_PREF_DEFAULTS, raw || {});
  for (const f of INPUT_PREF_FIELDS) {
    const value = prefs[f.key];
    if (f.checkbox) {
      const input = document.getElementById(f.checkbox);
      if (input) input.checked = value === true;
      document.getElementById(f.toggle)?.classList.toggle('active', value === true);
    }
    if (f.set) f.set(value);
  }
}
// 保存当前会话的输入区配置（无当前会话时跳过）
function saveUiPrefs() {
  saveUiState({prefs: collectInputPrefs()});
}
// 只记录当前会话 id（切换会话时调用，避免把旧界面的开关写进新会话）
function saveLastSession() {
  saveUiState({});
}
function saveUiState(extra) {
  if (!currentSessionId) return;
  try {
    fetch('/api/ui_prefs', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(Object.assign({sessionId: currentSessionId}, extra))
    });
  } catch (e) { /* 保存失败静默 */ }
}
// 完成通知：开启时立即保存意图；桌面壳同时申请系统通知，Web 只播放提示音。
function applyCompletionNotify(value) {
  currentCompletionNotify = value === true;
  const control = document.getElementById('completionNotifySwitch');
  if (control) control.setAttribute('aria-checked', currentCompletionNotify ? 'true' : 'false');
}
function saveCompletionNotifyPref(sid, enabled) {
  fetch('/api/ui_prefs', {
    method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({sessionId: sid, prefs: {completionNotify: enabled}, activate: false})
  }).catch(() => {});
}
async function toggleCompletionNotify() {
  const sid = currentSessionId;
  if (!sid) {
    showToast('请先新建会话', true);
    return;
  }
  const enabled = !currentCompletionNotify;
  applyCompletionNotify(enabled);
  saveCompletionNotifyPref(sid, enabled);
  _completionNotifyIntents.delete(sid);  // 旧授权意图作废，避免异步结果覆盖
  if (!enabled) return;

  const api = window.pywebview && window.pywebview.api;
  // Web App 不申请浏览器通知权限，只播放提示音
  if (!api || typeof api.request_completion_notification_permission !== 'function') return;
  const intent = {};
  _completionNotifyIntents.set(sid, intent);
  let result = null;
  try {
    result = await api.request_completion_notification_permission();
  } catch (_) { result = null; }
  // 关闭、重新开启或切换会话后，旧授权结果不得覆盖新的会话状态。
  if (_completionNotifyIntents.get(sid) !== intent) return;
  _completionNotifyIntents.delete(sid);
  if (result && result.ok === true) return;

  // 未拿到系统通知能力：保留开启状态（提示音仍然生效），并打开系统通知设置页。
  // 系统通知权限无法由代码授予，macOS 只能在设置里手动允许；补授权后无需重启。
  let opened = false;
  try {
    if (typeof api.open_completion_notification_settings === 'function') {
      const r = await api.open_completion_notification_settings();
      opened = !!(r && r.ok);
    }
  } catch (_) { opened = false; }
  const hint = result && result.reason === 'denied'
    ? '系统通知权限未开启，请在系统设置中允许“猫工坊”通知'
    : '系统通知暂不可用，请在系统设置中检查“猫工坊”通知';
  showToast(hint + '；当前仅播放提示音' + (opened ? '（已打开系统设置）' : ''), true);
}
// 完成提示音：成功与失败各一只，部分完成归入失败音，提醒用户回看结果。
const COMPLETION_SOUNDS = {
  success: '/static/completion-success.mp3',
  failure: '/static/completion-failure.mp3',
};
const _completionAudio = {};
function playCompletionSound(tone) {
  const src = COMPLETION_SOUNDS[tone];
  if (!src) return;
  let audio = _completionAudio[tone];
  if (!audio) {
    audio = new Audio(src);
    audio.preload = 'auto';
    _completionAudio[tone] = audio;
  }
  try { audio.currentTime = 0; } catch (_) { /* 元数据未就绪时从头播放即可 */ }
  try {
    const p = audio.play();
    if (p && typeof p.catch === 'function') p.catch(() => {});
  } catch (_) { /* 浏览器拒绝播放时静默降级 */ }
}
(function setupCompletionNotify() {
  const item = document.getElementById('completionNotifyItem');
  const control = document.getElementById('completionNotifySwitch');
  if (!item || !control) return;
  item.addEventListener('click', e => {
    e.stopPropagation();
    toggleCompletionNotify();
  });
  control.addEventListener('keydown', e => {
    if (e.key !== 'Enter' && e.key !== ' ') return;
    e.preventDefault();
    e.stopPropagation();
    toggleCompletionNotify();
  });
})();

// 启动还原：使用服务端注入的上次会话配置，避免二次请求造成的闪烁
function restoreUiPrefs() {
  try {
    applyInputPrefs((window.__UI_PREFS || {}).prefs || {});
  } catch (e) { /* 偏好损坏时回退默认 */ }
}
restoreUiPrefs();
updateAskBtn();  // 初始为发送态（须在 currentSessionId 声明之后调用）

// 悬浮输入卡片：消息列表底部留白动态跟随输入区实际高度，
// 覆盖拖动调高、附件行增减、字体档位切换等一切尺寸变化（ResizeObserver 统一处理）
{
  const inputArea = document.querySelector('.chat-input-area');
  const chatList = document.getElementById('chatList');
  if (inputArea && chatList && window.ResizeObserver) {
    new ResizeObserver(() => {
      chatList.style.paddingBottom = (inputArea.offsetHeight + 24) + 'px';
    }).observe(inputArea);
  }
}

// ＋ 菜单中的检索模式项：互斥勾选（只能同时勾选一个）
document.querySelectorAll('.plus-menu-item[data-mode]').forEach(btn => {
  btn.addEventListener('click', () => {
    document.querySelectorAll('.plus-menu-item[data-mode]').forEach(b => b.classList.remove('checked'));
    btn.classList.add('checked');
    currentMode = btn.dataset.mode;
    saveUiPrefs();
  });
});

// 联网搜索开关：勾选时高亮，取消时恢复；不参与检索模式互斥
(function setupWebSearchToggle() {
  const wrap = document.getElementById('webSearchToggle');
  const input = document.getElementById('webSearchInput');
  if (!wrap || !input) return;
  // label 包裹 input，点击任意位置都会原生切换 checkbox；change 时同步高亮态
  input.addEventListener('change', () => {
    wrap.classList.toggle('active', input.checked);
    saveUiPrefs();
  });
  wrap.classList.toggle('active', input.checked);
})();

// 深度思考按钮：循环切换 关闭→低→高→最高→关闭，宽度固定。
// 档位在发送瞬间随消息快照（options.deep_think）写入该轮请求，进行中切换只影响
// 之后发送/入队的消息，不回改已发出的这一轮，因此进行中同样允许切换。
function updateDeepThinkBtn() {
  const btn = document.getElementById('deepThinkBtn');
  if (!btn) return;
  const levelText = DEEP_THINK_LABELS[currentDeepThink];
  const label = btn.querySelector('.tool-label');
  if (label) label.textContent = '深度思考：' + levelText;
  // tooltip 带当前档位：聊天栏变窄、胶囊退化为纯图标圆钮时，靠它判断当前思考强度
  btn.title = '深度思考：当前' + levelText + '（点击循环切换：关闭→低→高→最高）';
  btn.classList.toggle('active', currentDeepThink !== 'off');
}
(function setupDeepThinkBtn() {
  const btn = document.getElementById('deepThinkBtn');
  if (!btn) return;
  updateDeepThinkBtn();
  btn.addEventListener('click', () => {
    const idx = DEEP_THINK_LEVELS.indexOf(currentDeepThink);
    currentDeepThink = DEEP_THINK_LEVELS[(idx + 1) % DEEP_THINK_LEVELS.length];
    updateDeepThinkBtn();
    saveUiPrefs();
  });
})();

// 审批方式按钮：点击弹出菜单选择「手动审批 / 自动审批」，按会话持久化
function applyApprovalMode(mode) {
  currentApprovalMode = APPROVAL_MODES.includes(mode)
    ? mode : INPUT_PREF_DEFAULTS.approvalMode;
  updateApprovalModeBtn();
}
function updateApprovalModeBtn() {
  const btn = document.getElementById('approvalModeBtn');
  const menu = document.getElementById('approvalMenu');
  if (btn) {
    const label = btn.querySelector('.tool-label');
    if (label) label.textContent = APPROVAL_LABELS[currentApprovalMode];
    // 胶囊图标跟随当前审批方式：手动审批=手型，自动审批=盾牌
    btn.classList.toggle('mode-ai', currentApprovalMode === 'ai');
    btn.title = currentApprovalMode === 'ai'
      ? '审批方式：自动审批（普通问题由 AI 代答；安全/资金/隐私等关键问题仍会等待你确认）'
      : '审批方式：手动审批（任务中的确认问题等待你选择）';
  }
  if (menu) {
    menu.querySelectorAll('.apm-item').forEach(item => {
      const checked = item.dataset.mode === currentApprovalMode;
      item.classList.toggle('checked', checked);
      item.setAttribute('aria-checked', checked ? 'true' : 'false');
    });
  }
}
function setApprovalMenuOpen(open) {
  const menu = document.getElementById('approvalMenu');
  const btn = document.getElementById('approvalModeBtn');
  if (!menu || !btn) return;
  if (open) {
    // 菜单左边缘对齐按钮，并避免超出输入卡片右侧
    const wrap = document.getElementById('chatInputWrap');
    const maxLeft = wrap ? Math.max(8, wrap.clientWidth - 244) : btn.offsetLeft;
    menu.style.left = Math.max(8, Math.min(btn.offsetLeft, maxLeft)) + 'px';
  }
  menu.hidden = !open;
  btn.classList.toggle('open', open);
  btn.setAttribute('aria-expanded', open ? 'true' : 'false');
}
(function setupApprovalModeBtn() {
  const btn = document.getElementById('approvalModeBtn');
  const menu = document.getElementById('approvalMenu');
  if (!btn || !menu) return;
  updateApprovalModeBtn();
  btn.addEventListener('click', (e) => {
    e.stopPropagation();
    setApprovalMenuOpen(menu.hidden);
  });
  menu.querySelectorAll('.apm-item').forEach(item => {
    item.addEventListener('click', (e) => {
      e.stopPropagation();
      const mode = item.dataset.mode;
      if (!APPROVAL_MODES.includes(mode)) return;
      applyApprovalMode(mode);
      saveUiPrefs();
      setApprovalMenuOpen(false);
      showToast('审批方式已切换为' + APPROVAL_LABELS[mode]);
    });
  });
  document.addEventListener('click', (e) => {
    if (menu.hidden) return;
    if (menu.contains(e.target) || btn.contains(e.target)) return;
    setApprovalMenuOpen(false);
  });
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && !menu.hidden) setApprovalMenuOpen(false);
  });
})();

// 上传解析开关：开启后上传/拖入的 doc/docx/pdf 走富解析（图片落盘+视觉模型
// 描述+英译中翻译）；状态经 window._docParseEnhanced 供两条上传链路读取，
// 与联网搜索一致持久化到 ui_prefs，切换会话不重置
(function setupDocParseToggle() {
  const wrap = document.getElementById('docParseToggle');
  const input = document.getElementById('docParseInput');
  if (!wrap || !input) return;
  window._docParseEnhanced = input.checked;
  input.addEventListener('change', () => {
    wrap.classList.toggle('active', input.checked);
    window._docParseEnhanced = input.checked;
    saveUiPrefs();
  });
  wrap.classList.toggle('active', input.checked);
})();

// 语音回复开关：回答完成时自动朗读正文；状态持久化到 ui_prefs，不进入消息配置快照。
// qwen 引擎未配置专用 Key 时拒绝开启；关闭时立即停止当前朗读。
(function setupTtsReplyToggle() {
  const wrap = document.getElementById('ttsReplyToggle');
  const input = document.getElementById('ttsReplyInput');
  if (!wrap || !input) return;
  input.addEventListener('change', async () => {
    if (input.checked) {
      if (window.ttsCanStart && !(await window.ttsCanStart())) {
        input.checked = false;
        wrap.classList.remove('active');
        return;
      }
    } else if (window.ttsStopAll) {
      window.ttsStopAll();
    }
    wrap.classList.toggle('active', input.checked);
    saveUiPrefs();
  });
  wrap.classList.toggle('active', input.checked);
})();
// 气泡底部操作栏 HTML：复制 / 删除；用户消息额外有重发，被停止的用户消息有编辑。
// 纯图标按钮（无文字），功能名通过 hover tooltip 展示。
function _msgActIcon(kind) {
  const icons = {
    copy: '<rect x="9" y="9" width="11" height="11" rx="2"/><path d="M5 15V5a2 2 0 0 1 2-2h10"/>',
    resend: '<polyline points="15 17 20 12 15 7"/><path d="M4 18v-2a4 4 0 0 1 4-4h12"/>',
    edit: '<path d="M12 20h9"/><path d="M16.5 3.5a2.12 2.12 0 0 1 3 3L7 19l-4 1 1-4Z"/>',
    del: '<polyline points="3 6 5 6 21 6"/><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"/><line x1="10" y1="11" x2="10" y2="17"/><line x1="14" y1="11" x2="14" y2="17"/>'
  };
  return '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" '
    + 'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' + (icons[kind] || '') + '</svg>';
}
// 历史消息配置图标：联网搜索 / 深度思考档位 / 知识库检索方式。
// 图标比气泡下方操作按钮（17px）略小，hover 消息时整行淡入；行高始终占位避免显示时抖动。
function _configIcon(kind) {
  const base = 'viewBox="0 0 24 24" stroke="currentColor" stroke-width="2" '
    + 'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"';
  const icons = {
    web: '<circle cx="12" cy="12" r="10"/><line x1="2" y1="12" x2="22" y2="12"/>'
      + '<path d="M12 2a15.3 15.3 0 0 1 4 10 15.3 15.3 0 0 1-4 10 15.3 15.3 0 0 1-4-10 15.3 15.3 0 0 1 4-10z"/>',
    auto: '<path d="M12 3l1.9 5.1 5.1 1.9-5.1 1.9L12 17l-1.9-5.1L5 10l5.1-1.9z"/>'
      + '<path d="M19 15l.75 2.25L22 18l-2.25.75L19 21l-.75-2.25L16 18l2.25-.75z"/>',
    vector: '<path d="M21 16V8a2 2 0 0 0-1-1.73l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.73l7 4a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16z"/>'
      + '<polyline points="3.27 6.96 12 12.01 20.73 6.96"/><line x1="12" y1="22.08" x2="12" y2="12"/>',
    hybrid: '<path d="M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71"/>'
      + '<path d="M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71"/>',
    entity: '<path d="M20.59 13.41l-7.17 7.17a2 2 0 0 1-2.83 0L2 12V2h10l8.59 8.59a2 2 0 0 1 0 2.82z"/>'
      + '<line x1="7" y1="7" x2="7.01" y2="7"/>',
    // 深度思考：与输入框胶囊按钮共用同一个灯泡图标，档位靠 tooltip 文字区分
    think: '<path d="M12 2a7 7 0 0 0-4 12.7V17a2 2 0 0 0 2 2h4a2 2 0 0 0 2-2v-2.3A7 7 0 0 0 12 2z"/>'
      + '<line x1="9" y1="22" x2="15" y2="22"/>',
  };
  return `<svg ${base} fill="none">${icons[kind] || ''}</svg>`;
}

// 根据消息配置快照生成图标行：未开启的配置不占图标（行本身仍占位，避免抖动）
function configIconsHtml(options) {
  if (!options || typeof options !== 'object') return '';
  const items = [];
  if (options.web_search === true) items.push(['联网搜索', 'web']);
  const dt = options.deep_think;
  if (['low', 'high', 'max'].includes(dt)) {
    items.push(['深度思考：' + (DEEP_THINK_LABELS[dt] || dt), 'think']);
  }
  const mode = options.mode;
  if (['auto', 'vector', 'hybrid', 'entity'].includes(mode)) {
    items.push([MODE_LABELS[mode] || mode, mode]);
  }
  if (!items.length) return '';
  return '<div class="msg-config-icons">'
    + items.map(([tip, kind]) =>
      `<span class="msg-config-icon" data-tip="${tip}">${_configIcon(kind)}</span>`
    ).join('')
    + '</div>';
}

function actionsHtml(opts = {}) {
  const { withResend = false, withEdit = false } = opts;
  let html = '<div class="msg-actions">';
  html += `<a class="msg-act msg-act-copy" href="javascript:void(0)" onclick="copyMsg(this)" data-tip="复制">${_msgActIcon('copy')}</a>`;
  if (withResend) html += `<a class="msg-act msg-act-resend" href="javascript:void(0)" onclick="resendMsg(this)" data-tip="重发">${_msgActIcon('resend')}</a>`;
  if (withEdit) html += `<a class="msg-act msg-act-edit" href="javascript:void(0)" onclick="editMsg(this)" data-tip="编辑">${_msgActIcon('edit')}</a>`;
  html += `<a class="msg-act msg-act-del" href="javascript:void(0)" onclick="delMsg(this)" data-tip="删除">${_msgActIcon('del')}</a>`
    + '</div>';
  return html;
}

// 提取气泡的纯文本内容（不含操作按钮）
function bubbleText(bubble) {
  const clone = bubble.cloneNode(true);
  clone.querySelectorAll('.msg-actions, .msg-attachs').forEach(a => a.remove());
  return clone.textContent.trim();
}

// 侧栏搜索通配符匹配：* 匹配任意长度、? 匹配单个字符，其余字符按字面子串匹配，
// 大小写不敏感。会话搜索与知识库搜索共用，避免各自实现一套。
function matchWildcard(text, pattern) {
  const p = (pattern || '').trim();
  if (!p) return true;
  const escaped = p.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  const rx = new RegExp(
    escaped.replace(/\\\*/g, '.*').replace(/\\\?/g, '.'), 'i'
  );
  return rx.test(text || '');
}

// 复制气泡内容到剪贴板（AI 气泡只复制最终回答，不含推理过程和元数据）
// 复用 boot.js 里的全局 _copyText（含 Clipboard API → execCommand 降级链），
// 底层返回 true/false 表示成功与否；成功后通过 CSS 类 + tooltip 文字做反馈，
// 不改变按钮内的 SVG 图标结构，避免图标被文字替换后无法恢复。
async function copyMsg(el) {
  const bubble = el.closest('.msg-bubble');
  if (!bubble) return;
  const ansEl = bubble.querySelector('.msg-answer');
  const text = ansEl ? ansEl.textContent.trim() : bubbleText(bubble);
  if (!text) return;
  const ok = await _copyText(text, '', true);
  if (!ok) return;  // 失败时 silent=true 不弹 toast，也不切换反馈
  const origTip = el.getAttribute('data-tip');
  el.classList.add('copied');
  el.setAttribute('data-tip', '已复制');
  setTimeout(() => {
    el.classList.remove('copied');
    if (origTip) el.setAttribute('data-tip', origTip);
  }, 1200);
}

// 解析气泡上记录的本轮配置快照（检索模式/联网搜索/深度思考）；旧消息无快照时返回 null
function parseMsgOptions(wrap) {
  try {
    const raw = wrap && wrap.dataset ? wrap.dataset.options : '';
    if (!raw) return null;
    const o = JSON.parse(raw);
    if (!o || typeof o !== 'object') return null;
    return {
      mode: o.mode || 'auto',
      web_search: o.web_search === true,
      deep_think: o.deep_think || 'off',
    };
  } catch (e) {
    return null;
  }
}

// 把气泡内的附件胶囊转成引用列表；seen 用于去重，重发与入队共用
function collectChipRefs(attachs, seen) {
  const out = [];
  if (!attachs) return out;
  const used = seen || new Set();
  attachs.querySelectorAll('.attach-chip').forEach(c => {
    const name = c.dataset.name;
    if (!name) return;
    const isRefChip = c.classList.contains('ref');
    // chip 上 data-orig 只在「原本就是 ref 类型」时有值；普通 ext/asset/in 的 orig 要从 class 反推
    let orig;
    if (isRefChip) {
      orig = c.dataset.orig || 'ext';
    } else if (c.classList.contains('asset')) {
      orig = 'asset';
    } else if (c.classList.contains('ext')) {
      orig = 'ext';
    } else {
      orig = 'in';
    }
    const key = c.dataset.key || '';
    const ident = orig + '|' + (key || name);
    if (used.has(ident)) return;
    used.add(ident);
    // kind 固定为 ref：重发/入队都按引用回读，不重复传正文；orig 决定后端去哪里找文件
    out.push({name, kind: 'ref', orig, key: key || undefined});
  });
  return out;
}

// 重发：用户消息重发该问题；AI 消息重发其上一条用户问题。
// 附件一律转成 ref 引用类型重新挂到输入区：
//   - ext 外部临时附件：后端按 data-key 从 SessionFiles/<sid>/ 回读（重发不重复传全文）
//   - asset 资产文件：后端按资产目录真实路径读
//   - in 知识库文件：按名引用
// 这样重发不会丢失附件内容，也不会让大体积文本重复占用带宽。
// 当前会话正在回答时重发不入输入框，而是连同原文/附件/配置快照一起加入排队队列。
function resendMsg(el) {
  if (window.ttsStopAll) window.ttsStopAll();
  const wrap = el.closest('.msg');
  if (!wrap) return;
  // AI 消息：向上找最近的用户消息（带 query + 附件 + 配置快照）
  let userWrap = wrap;
  if (!wrap.classList.contains('msg-user')) {
    userWrap = wrap.previousElementSibling;
    while (userWrap && !userWrap.classList.contains('msg-user')) {
      userWrap = userWrap.previousElementSibling;
    }
  }
  if (!userWrap) return;
  const bubble = userWrap.querySelector('.msg-bubble');
  if (!bubble) return;
  const query = bubbleText(bubble);
  const attachs = bubble.querySelector('.msg-attachs');
  const options = parseMsgOptions(userWrap);
  // 进行中：改为入队，保留当时的附件引用与配置快照
  if (curInflight()) {
    const refs = collectChipRefs(attachs);
    if (!query && !refs.length) return;
    if (typeof window.msgQueueEnqueuePayload === 'function') {
      window.msgQueueEnqueuePayload({text: query, attachments: refs, options});
    }
    return;
  }
  // 空闲：附件转 refDocs 挂到输入区后按原配置立即发送
  const existing = new Set(refDocs.map(r => (r.orig || 'ext') + '|' + (r.key || r.name)));
  const refs = collectChipRefs(attachs, existing);
  refs.forEach(r => refDocs.push(r));
  if (refs.length) renderAttachedChips();
  if (!query && refDocs.length === 0) return;  // 既没文本也没附件，不允许重发
  document.getElementById('query').value = query;
  ask(options ? {options} : undefined);
}

// 手动停止提示：保留已获取的部分输出，在末尾下一行补灰色小字。
// 实时停止与历史重放共用，保证两处渲染与后端持久化的文案一致。
function appendStoppedNote(rec) {
  if (!rec || !rec.bubble) return;
  if (rec.bubble.querySelector('.msg-stopped-note')) return;
  const note = document.createElement('div');
  note.className = 'msg-stopped-note';
  note.textContent = '输出被手动终止';
  rec.bubble.appendChild(note);
}

// 判断最后一个 AI 气泡是否还在生成中（回答未完整显示在界面上）：
// 规则：有 .cursor（正在流式输出）/ 有手动停止提示 / 没有 .msg-answer（finalize_answer 还没到，回答尚未渲染）
// 注意：旧的 .msg-reasoning（无 cursor）可能是历史残留（tool_result 创建的），不算未完成
function isLastAiIncomplete() {
  const list = document.getElementById('chatList');
  const lastAi = list.querySelector('.msg:last-of-type.msg-ai .msg-bubble');
  if (!lastAi) return false;
  if (lastAi.querySelector('.cursor')) return true;       // 还在流式生成
  if (lastAi.querySelector('.msg-stopped-note')) return true; // 被手动终止
  // 有 .msg-answer 说明 finalize_answer 已到，最终回答已在界面上完整渲染
  // 没有 .msg-answer 说明还在灰色推理阶段，回答尚未显示完毕
  return !lastAi.querySelector('.msg-answer');
}

// 给最后一条用户气泡追加「编辑」按钮（仅当紧随其后的 AI 气泡尚未完整显示时调用）
function markLastUserEditable() {
  const list = document.getElementById('chatList');
  const msgs = list.querySelectorAll('.msg');
  for (let i = msgs.length - 1; i >= 0; i--) {
    if (msgs[i].classList.contains('msg-user')) {
      const bubble = msgs[i].querySelector('.msg-bubble');
      if (!bubble) break;
      bubble.querySelectorAll('.msg-actions').forEach(a => a.remove());
      bubble.insertAdjacentHTML('beforeend',
        actionsHtml({withResend: true, withEdit: true}));
      break;
    }
  }
}

// 编辑：删除这条用户气泡和紧随其后的所有 AI 气泡，把问题放回输入框
function editMsg(el) {
  if (curInflight()) return;  // 当前会话正在回答时不允许编辑
  const wrap = el.closest('.msg');
  if (!wrap) return;
  const query = bubbleText(wrap.querySelector('.msg-bubble'));
  // 删除当前用户气泡 + 后续连续的 AI 气泡
  let cur = wrap.nextElementSibling;
  const toRemove = [wrap];
  while (cur && cur.classList.contains('msg-ai')) {
    toRemove.push(cur);
    cur = cur.nextElementSibling;
  }
  pruneTempMedia(toRemove);
  toRemove.forEach(n => n.remove());
  // 同步从 chatHistory 里删掉对应的 assistant 条目（用户条目不在历史里）
  const delIds = toRemove.map(n => n.dataset.msgId).filter(Boolean);
  if (delIds.length) {
    chatHistory = chatHistory.filter(h => !delIds.includes(String(h.mid)));
  }
  // 放回输入框
  const input = document.getElementById('query');
  input.value = query;
  input.focus();
  input.setSelectionRange(input.value.length, input.value.length);
}

// ===== 聊天消息时间分隔 =====
// 与微信一致：相邻两条消息发出时刻间隔超过 5 分钟时，在新消息上方居中显示时间。
// 时间戳为毫秒级 epoch，随会话消息持久化到 会话库，重启后仍按历史时间显示。
const MSG_TIME_GAP_MS = 5 * 60 * 1000;
const MSG_WEEKDAYS = ['周日', '周一', '周二', '周三', '周四', '周五', '周六'];

function _pad2(n) { return n < 10 ? '0' + n : '' + n; }

// 格式化消息时间：当天 HH:MM；1~6 天前“周X HH:MM”；7 天及以上“YYYY年M月D日”。
// nowMs 仅供测试注入固定“当前时刻”使用，运行时不传。
function formatMsgTime(ts, nowMs) {
  const d = new Date(ts);
  if (isNaN(d.getTime())) return '';
  const base = new Date(nowMs == null ? Date.now() : nowMs);
  const today = new Date(base.getFullYear(), base.getMonth(), base.getDate()).getTime();
  const thatDay = new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();
  const dayDiff = Math.round((today - thatDay) / 86400000);
  const hm = _pad2(d.getHours()) + ':' + _pad2(d.getMinutes());
  if (dayDiff <= 0) return hm;
  if (dayDiff < 7) return MSG_WEEKDAYS[d.getDay()] + ' ' + hm;
  return d.getFullYear() + '年' + (d.getMonth() + 1) + '月' + d.getDate() + '日';
}

// 是否需要显示时间分隔：无上一条消息时显示；否则仅间隔严格超过 5 分钟才显示。
function shouldShowMsgTime(prevTs, ts) {
  if (!ts) return false;
  if (!prevTs) return true;
  return (ts - prevTs) > MSG_TIME_GAP_MS;
}

// 向上找到最近的 .msg 消息节点（时间分隔位于消息容器内部，不会成为兄弟节点）。
function _prevMsgEl(node) {
  let p = node;
  while (p && !(p.classList && p.classList.contains('msg'))) p = p.previousElementSibling;
  return p;
}

// 生成时间分隔 HTML；旧消息无 ts 时按“无法比较”处理，显示一次当前消息时间。
function msgTimeDivHtml(prevEl, ts) {
  const prev = _prevMsgEl(prevEl);
  const prevTs = prev ? Number(prev.dataset.ts || 0) : 0;
  if (!shouldShowMsgTime(prevTs, ts)) return '';
  return '<div class="msg-time">' + escapeHtml(formatMsgTime(ts)) + '</div>';
}

// 消息结束时把助手气泡时间更新为完成时刻；若此时才超过 5 分钟则补上时间分隔。
function refreshMsgTime(wrap, ts) {
  if (!wrap || !ts || !wrap.isConnected) return;
  wrap.dataset.ts = String(ts);
  const first = wrap.firstElementChild;
  if (first && first.classList.contains('msg-time')) {
    first.textContent = formatMsgTime(ts);
    return;
  }
  const html = msgTimeDivHtml(wrap.previousElementSibling, ts);
  if (html) wrap.insertAdjacentHTML('afterbegin', html);
}

// 会话恢复时的离屏渲染容器：非空表示正在批量构建，气泡先写入游离节点，
// 避免边构建边读取布局；构建完成后由调用方一次性挂载到 #chatList。
// 大会话逐条挂载 + 逐条滚动会触发数千次强制同步布局，是切换卡顿的主因。
let chatRenderHost = null;
function chatRenderTarget() {
  return chatRenderHost || document.getElementById('chatList');
}

// 向聊天列表追加一条消息
function appendMsg(role, text, tools, msgId, attachments, extAttachments, reasoningContent, options, ts) {
  const list = chatRenderTarget();
  const wrap = document.createElement('div');
  wrap.className = 'msg msg-' + role;
  if (msgId !== undefined && msgId !== null) wrap.dataset.msgId = msgId;
  // 消息发出时刻（毫秒 epoch）：重开会话/重启后据此与上一条消息比较，恢复时间分隔
  if (ts) wrap.dataset.ts = String(ts);
  // 用户消息记录本轮生效的配置快照（检索模式/联网/深度思考），供「重发」原样复用
  if (role === 'user' && options) wrap.dataset.options = JSON.stringify(options);
  // attachments 支持两种格式：字符串数组（旧，kind=in）或 {name,kind} 对象数组
  const norm = arr => (arr || []).map(a =>
    typeof a === 'string' ? {name: a, kind: 'in'} : a
  );
  const allAtt = norm(attachments).concat(norm(extAttachments));
  const chips = allAtt.map(a => chipHtml(a.name, false, a.kind || 'in',
    (a.kind || 'in') === 'in' ? rawFileSizes[a.name] : a.size, a.orig, a.key));
  const attachHtml = (role === 'user' && chips.length)
    ? `<div class="msg-attachs">${chips.join('')}</div>`
    : '';
  const textHtml = text ? escapeHtml(text) : '';
  let html;
  if (role === 'user') {
    // 顶部配置图标（联网/深度思考档位/检索方式）+ 气泡；图标行始终占位，hover 时才淡入
    html = `<div class="msg-col">${configIconsHtml(options)}`
      + `<div class="msg-bubble">${attachHtml}${textHtml}${actionsHtml({withResend: true})}</div></div>`;
  } else {
    // AI 回复为非气泡全宽样式；工具记录也放入容器内，操作栏凭 order 始终沉底左对齐
    const toolsHtml = (tools && tools.length)
      ? `<div class="msg-tools">调用工具：${tools.map(t => `<span class="tool-chip">${escapeHtml(TOOL_LABELS[t] || t)}</span>`).join('')}</div>`
      : '';
    // 深度思考过程：灰色小字可折叠块，仅当有内容时渲染
    const reasoningHtml = (role === 'ai' && reasoningContent)
      ? `<details class="msg-deep-thinking"><summary>深度思考</summary>`
        + `<div class="dt-content">${escapeHtml(reasoningContent)}</div></details>`
      : '';
    html = `<div class="msg-bubble">${reasoningHtml}${textHtml}${toolsHtml}${actionsHtml({})}</div>`;
  }
  // 时间分隔放在消息容器内部、内容之前：删除/编辑消息时随之移除，不影响兄弟节点遍历
  html = msgTimeDivHtml(list.lastElementChild, Number(ts) || 0) + html;
  wrap.innerHTML = html;
  list.appendChild(wrap);
  scrollToBottom(list, true);
  if (!chatRenderHost && role === 'user' && typeof window.findBarOnChatChanged === 'function') {
    window.findBarOnChatChanged();
  }
}

// 跟踪用户是否在底部附近：通过 scroll 事件持续更新
// （不能只在追加内容后判断——meta 块等大内容追加后差距已超阈值，会误判为用户上翻）
let userAtBottom = true;
document.getElementById('chatList').addEventListener('scroll', () => {
  const list = document.getElementById('chatList');
  userAtBottom = list.scrollHeight - list.scrollTop - list.clientHeight < 80;
});

// 滚动到底部；force=true 时强制滚动（发送新消息），否则仅当用户本就在底部时跟随
// （用户上翻阅读历史时不强行拉回底部）
// 用 requestAnimationFrame 合并同一帧内的多次请求：流式事件/批量渲染会连续调用，
// 每次都读 scrollHeight 会强制同步布局，合并后每一帧最多布局一次。
let _scrollRaf = 0;
function scrollToBottom(list, force) {
  if (force) userAtBottom = true;
  // 离屏批量构建阶段不做任何滚动与布局读取，挂载完成后由调用方统一滚动一次
  if (chatRenderHost || !userAtBottom || _scrollRaf) return;
  _scrollRaf = requestAnimationFrame(() => {
    _scrollRaf = 0;
    const el = (list && list.isConnected) ? list : document.getElementById('chatList');
    if (el) el.scrollTop = el.scrollHeight;
  });
}

// 收集被删气泡内生成结果的临时媒体 key（图片/视频卡片上的 data-temp-key）
function collectTempKeys(nodes) {
  const keys = [];
  (nodes || []).forEach(n => {
    if (!n || !n.querySelectorAll) return;
    n.querySelectorAll('[data-temp-key]').forEach(el => {
      const k = el.dataset.tempKey;
      if (k && !keys.includes(k)) keys.push(k);
    });
  });
  return keys;
}

// 删除气泡后清理对应临时文件：后端会先移除引用这些 key 的持久化消息，
// 再删除已无引用的文件（仍被其它消息引用则保留）。失败不影响删除交互。
function pruneTempMedia(nodes) {
  const keys = collectTempKeys(nodes);
  if (!keys.length || !currentSessionId || currentSessionId === '__nosession__') return;
  fetch('/api/session_ext_files/delete', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({sid: currentSessionId, keys}),
  }).catch(e => console.warn('清理临时媒体失败', e));
}

// 删除一条消息气泡，同时从对话历史中移除对应记录
function delMsg(el) {
  if (window.ttsStopAll) window.ttsStopAll();
  const wrap = el.closest('.msg');
  if (!wrap) return;
  const mid = wrap.dataset.msgId;
  // 若删除的是当前正在回答的轮次（气泡内可能有正在跑的生图/生视频进度），
  // 先触发本轮停止：后端会置位停止事件并联动取消该会话的媒体任务——各 provider
  // 差异（ComfyUI /interrupt、DashScope /tasks/{id}/cancel）由后端统一屏蔽，
  // 任务轮询检测到取消后立即退出，不会继续跑到结束。删除历史气泡不触发取消。
  const rec = curInflight();
  if (rec && mid && String(rec.mid) === String(mid) && !rec.stopping) {
    stopAsk();
  }
  if (mid) {
    // msgId 与 chatHistory 索引绑定：删除时同步移除，不再提供给大模型
    chatHistory = chatHistory.filter(h => String(h.mid) !== String(mid));
  }
  pruneTempMedia([wrap]);
  wrap.remove();
}

// 追加一条 AI 消息，返回其 bubble 节点，供流式内容逐步填充
function appendAiBubble(msgId, ts) {
  const list = chatRenderTarget();
  const wrap = document.createElement('div');
  wrap.className = 'msg msg-ai';
  if (msgId !== undefined && msgId !== null) wrap.dataset.msgId = msgId;
  const nts = Number(ts) || 0;
  if (nts) wrap.dataset.ts = String(nts);
  wrap.innerHTML = msgTimeDivHtml(list.lastElementChild, nts)
    + '<div class="msg-bubble">' + actionsHtml({}) + '</div>';
  list.appendChild(wrap);
  scrollToBottom(list, true);
  return wrap.querySelector('.msg-bubble');
}

// 工具中文名映射（调用工具气泡与检索结果块共用；未映射的工具回退显示原始工具名）
const TOOL_LABELS = {
  // 检索 / 联网 / 通用
  entity_retrieve: '实体检索',
  vector_retrieve: '向量检索', hybrid_retrieve: 'BM25向量检索',
  memory_recall: '记忆召回',
  tavily_search: '联网搜索', search_images: '搜索图片',
  get_current_datetime: '获取当前时间',
  mermaid_syntax: 'Mermaid 语法', file_ops_guide: '文件操作说明',
  // 目录操作
  create_directory: '创建目录', delete_directory: '删除目录',
  rename_directory: '重命名目录', list_directory: '列目录',
  list_session_files: '列会话临时文件', delete_session_file: '删除临时文件',
  // 文件增删改移
  create_file: '创建文件', delete_file: '删除文件',
  write_file_content: '写入文件', append_file_content: '追加写入文件',
  rename_file: '重命名文件',
  copy_file: '复制文件', copy_directory: '复制目录',
  move_file: '移动文件', move_directory: '移动目录',
  // 局部编辑（只传差异，避免整篇重写）
  replace_text: '替换文本', insert_after: '锚点后插入',
  insert_before: '锚点前插入', replace_lines: '按行替换',
  patch_file: '批量编辑文件',
  // 读取（三类来源需区分显示）
  read_file: '读取资产文件',
  read_lines: '按行读取文件',
  read_ext_file: '读取外部文件',
  read_ext_lines: '按行读取外部文件',
  read_kb_file: '读取知识库文件',
  // 统计字符数（三类来源需区分显示）
  count_file_chars: '统计资产文件字数',
  count_ext_file_chars: '统计外部文件字数',
  count_kb_file_chars: '统计知识库文件字数',
  // 编辑态资产文件
  get_current_asset_file: '获取当前文件',
  list_unsaved_files: '列出未保存文件',
  save_asset_file: '保存文件',
  save_current_edit_file: '保存当前编辑内容',
  // 图像生成与编辑
  image_gen_guide: '图像生成指南',
  describe_image: '识图',
  get_image_info: '图片信息',
  generate_image: '文生图', edit_image: '图生图',
  save_image_to_assets: '图片落盘',
  // 视频生成
  video_gen_guide: '视频生成指南',
  generate_video: '文生视频',
  generate_video_frames: '首尾帧生视频',
  generate_video_references: '参考图生视频',
  edit_video: '视频编辑',
  extend_video: '视频延长',
  upscale_video: '视频超分',
  resize_video: '视频改分辨率',
  save_video_to_assets: '视频落盘',
  // 媒体操作
  split_audio: '切分音频',
  clip_audio: '截取音频片段',
  clip_video: '截取视频片段',
  extract_video_audio: '提取视频音频',
  remove_video_audio: '消除视频音轨',
  replace_video_audio: '替换视频音轨',
  sort_media: '媒体排序',
  extract_video_frames: '提取视频帧',
  get_video_info: '视频信息',
  get_audio_info: '音频信息',
  merge_videos: '合并视频',
  // 调色（图片 / 视频共用相机风格预设）
  grade_image: '图片调色',
  grade_video: '视频调色',
  get_image_color_style: '查询图片调色风格',
  get_video_color_style: '查询视频调色风格',
  // MTV / 音乐短片
  parse_lrc: '解析歌词',
  prepare_mtv_segments: '生成 MTV 分段',
  // 任务模式
  write_todos: '更新任务清单', ask_user: '向用户提问'
};

// 渲染工具结果元数据（改写问题 / 实体 / 关系图 / 召回&选用文档）
function renderMetaBlock(meta) {
  const tool = meta.tool || '';
  const label = TOOL_LABELS[tool] || tool;
  const entities = meta.entities || [];
  const graph = meta.graph;
  const recalled = meta.recalled_docs || [];
  const selected = new Set(meta.selected_docs || []);
  const rewritten = meta.rewritten_queries || [];

  const entHtml = entities.length
    ? entities.map(e => `<span class="tag ${e.type || 'concept'}">${escapeHtml(e.name)}</span>`).join('')
    : '<span style="color:#9ca3af">无</span>';

  // recalled 现可能是 [{name, similarity, bm25?, vector?}]，也兼容旧的纯字符串列表
  const normDoc = d => (typeof d === 'string' ? {name: d, similarity: null} : d);
  const pct0 = v => Math.round(v * 100) + '%';
  const docsHtml = recalled.length
    ? recalled.map(d => {
        const doc = normDoc(d);
        const name = doc.name;
        const hasSim = typeof doc.similarity === 'number' && !isNaN(doc.similarity);
        let scoreHtml = '';
        if (hasSim) {
          // 混合模式：最终相似度后括号补充 BM25 / VEC 两路子分
          let sub = '';
          if (typeof doc.bm25 === 'number' && typeof doc.vector === 'number') {
            sub = ` <span class="doc-sub-sim">(BM25: ${pct0(doc.bm25)}, VEC: ${pct0(doc.vector)})</span>`;
          }
          scoreHtml = `<span class="doc-sim">${(doc.similarity * 100).toFixed(1)}%${sub}</span>`;
        }
        return `<div class="doc-item ${selected.has(name) ? 'sel' : ''}" data-doc-name="${escapeHtml(name)}" title="双击查看文档内容" style="cursor:pointer"><span class="doc-name">${escapeHtml(name)}</span>${scoreHtml}</div>`;
      }).join('')
    : '<div class="doc-item" style="color:#9ca3af">无召回文档</div>';

  // 向量/混合模式：列表下方展示当前生效的相似度阈值；混合模式再展示 BM25 融合权重
  let paramHtml = '';
  if (typeof meta.retrieval_threshold === 'number') {
    const parts = [`相似度召回阈值 ${pct0(meta.retrieval_threshold)}`];
    if (typeof meta.bm25_weight === 'number') parts.push(`BM25融合权重 ${pct0(meta.bm25_weight)}`);
    paramHtml = `<div class="meta-params">${parts.map(escapeHtml).join('　·　')}</div>`;
  }

  let graphHtml = '';
  if (graph && graph.nodes && graph.nodes.length) {
    const graphId = 'g_' + Math.random().toString(36).slice(2, 8);
    graphHtml = `<div class="graph-toggle" onclick="toggleGraph('${graphId}')">▸ 展开实体-文档关系图</div><div id="box_${graphId}" class="graph-wrap" style="display:none"><canvas id="${graphId}" class="graph-canvas"></canvas></div>`;
  }

  // 改写问题（向量/混合检索的 Multi-Query 变体，第 1 条为原始问题，只展示变体）
  let rewriteHtml = '';
  const variants = rewritten.slice(1).filter(q => q && q.trim());
  if (variants.length) {
    rewriteHtml = `<div class="meta-line"><span class="lbl">改写问题：</span></div>` +
      `<div class="rewrite-list">` +
      variants.map(q => `<div class="rewrite-item">↳ ${escapeHtml(q)}</div>`).join('') +
      `</div>`;
  }

  return `<div class="meta-block">` +
    `<div class="meta-title"><span class="tool-chip">${escapeHtml(label)}</span> 检索结果</div>` +
    rewriteHtml +
    `<div class="meta-line"><span class="lbl">提取实体/概念：</span>${entHtml}</div>` +
    graphHtml +
    `<div class="meta-line"><span class="lbl">召回文档（${recalled.length}），蓝色为最终选用（${selected.size}）：</span></div>` +
    `<div class="doc-list">${docsHtml}</div>` +
    paramHtml +
    `</div>`;
}

// 折叠/展开实体关系图（用 canvas 简易绘制）
function toggleGraph(id) {
  const cv = document.getElementById(id);
  const box = document.getElementById('box_' + id);
  const tog = box.previousElementSibling;
  if (box.style.display === 'none') {
    box.style.display = 'block';
    tog.textContent = '▾ 收起实体-文档关系图';
    drawGraph(cv);
    // 用户拖动右下角调整大小时重绘 canvas（canvas 位图需按新尺寸重画）。
    // ResizeObserver 在活跃标签页实时生效；pointerup 兜底拖拽结束后的最终尺寸
    // （后台/被节流的标签页中 RO 回调可能被暂停投递）。
    if (!box._ro) {
      box._ro = new ResizeObserver(() => { if (box.style.display !== 'none') drawGraph(cv); });
      box._ro.observe(box);
      box.addEventListener('pointerup', () => drawGraph(cv));
    }
  } else {
    box.style.display = 'none';
    tog.textContent = '▸ 展开实体-文档关系图';
  }
}

// 简易关系图绘制（无需外部库）：实体/概念为彩色圆点，文档为方框，连线表示关联
function drawGraph(canvas, graph) {
  // graph 暂存于 canvas 元素的 dataset
  const ctx = canvas.getContext('2d');
  const w = canvas.width = canvas.offsetWidth;
  const h = canvas.height = canvas.offsetHeight;
  ctx.clearRect(0, 0, w, h);
  const nodes = JSON.parse(canvas.dataset.nodes || '[]');
  const edges = JSON.parse(canvas.dataset.edges || '[]');
  if (!nodes.length) return;
  // 简单圆形布局
  const cx = w / 2, cy = h / 2, R = Math.min(w, h) / 2 - 40;
  const pos = {};
  nodes.forEach((n, i) => {
    const a = (i / nodes.length) * Math.PI * 2;
    pos[n.id] = { x: cx + R * Math.cos(a), y: cy + R * Math.sin(a) };
  });
  // 连线
  ctx.strokeStyle = '#cbd5e1';
  ctx.lineWidth = 1;
  edges.forEach(e => {
    const p1 = pos[e.from], p2 = pos[e.to];
    if (p1 && p2) { ctx.beginPath(); ctx.moveTo(p1.x, p1.y); ctx.lineTo(p2.x, p2.y); ctx.stroke(); }
  });
  // 节点
  nodes.forEach(n => {
    const p = pos[n.id];
    const isDoc = n.group === 'document';
    ctx.fillStyle = isDoc ? '#74b9ff' : (n.group === 'concept' ? '#a8e6cf' : '#ffeaa7');
    ctx.strokeStyle = isDoc ? '#0984e3' : (n.group === 'concept' ? '#27ae60' : '#f39c12');
    ctx.lineWidth = 1.5;
    if (isDoc) {
      ctx.fillRect(p.x - 30, p.y - 10, 60, 20);
      ctx.strokeRect(p.x - 30, p.y - 10, 60, 20);
    } else {
      ctx.beginPath(); ctx.arc(p.x, p.y, 12, 0, Math.PI * 2); ctx.fill(); ctx.stroke();
    }
    ctx.fillStyle = '#334155';
    ctx.font = '10px sans-serif';
    ctx.textAlign = 'center';
    ctx.fillText(n.label.slice(0, 12), p.x, p.y + (isDoc ? 24 : 28));
  });
}

// 停止看门狗：后端在长时间阻塞调用（本地慢模型的提示词预处理、生图/生视频等）
// 期间可能无法及时响应取消，若此时终态事件迟迟不到，按钮会永久停在「正在停止…」。
// 超过该时长仍未收到 stopped/done 时强制断开本轮流并复位。
const STOP_WATCHDOG_MS = 30000;

function stopAsk() {
  if (window.ttsStopAll) window.ttsStopAll();
  const rec = curInflight();
  if (!rec || rec.stopping) return;
  rec.stopped = true;
  rec.stopping = true;   // 等待后端真正结束（收到 stopped 事件后才解除）
  updateAskBtn();
  // 用户点了停止后，异步等一个 tick 让 DOM 更新，然后看 AI 气泡是否已完整显示。
  // 如果还在生成中（有光标 / reasoning / 手动终止提示），给上一条用户气泡加「编辑」按钮。
  setTimeout(() => { if (isLastAiIncomplete()) markLastUserEditable(); }, 0);
  cancelTurn(rec);
  if (rec.stopWatchdog) clearTimeout(rec.stopWatchdog);
  rec.stopWatchdog = setTimeout(() => {
    rec.stopWatchdog = null;
    // 仍属于该会话且仍在停止中：说明后端没有在约定时间内补发 stopped
    if (!rec.stopping || inflight.get(rec.sid) !== rec) return;
    rec.cancelFailed = true;
    if (rec.abortCtrl) { try { rec.abortCtrl.abort(); } catch (_) {} rec.abortCtrl = null; }
  }, STOP_WATCHDOG_MS);
}

// 协作式取消：通知后端在下一个事件边界退出，不立即断流；
// 请求失败（网络/404/超时）才降级为 abort（此时无法保证旧轮串行结束）。
function cancelTurn(rec) {
  const ctrl = new AbortController();
  const timer = setTimeout(() => { try { ctrl.abort(); } catch (_) {} }, 2000);
  fetch('/api/ask/stream/cancel', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({
        turn_id: rec.turnId,
        reason: rec.pendingInsertId ? 'insert' : 'manual'
      }),
    signal: ctrl.signal
  }).then(r => {
    if (!r.ok) throw new Error('HTTP ' + r.status);
  }).catch(err => {
    console.warn('[ask] 取消请求失败，降级为断流', err);
    rec.cancelFailed = true;
    if (rec.abortCtrl) { try { rec.abortCtrl.abort(); } catch (_) {} rec.abortCtrl = null; }
  }).finally(() => clearTimeout(timer));
}

// ===== 图像生成：工具标签、进度圈与图片卡片 =====
// 这两个工具的执行时间通常为数十秒，前端需要持续的进度反馈；
// 工具结果 metadata.images 携带生成图片的资产相对路径，用于聊天窗卡片渲染与下载。
const IMAGE_TOOL_NAMES = new Set(['generate_image', 'edit_image']);
// 图像生成进度：轮询服务端注册表，同时展示百分比圆环与已用秒数
const IMAGE_PROGRESS_MS = 500;

// 历史里附带的工具调用记录：跨轮时模型看不到上一轮的工具轨迹，会把真实图片引用
// 误判为编造并重复搜索（specs/done/真实图片搜索与百科配图.md §复用已有引用）。
// 这里把关键轨迹压缩成文本随 assistant 历史带给模型，只保留可复用的图片引用与
// 资产路径，避免上下文膨胀。
const TRACE_IMAGE_TOOLS = new Set(['search_images', 'generate_image', 'edit_image']);
const TRACE_MAX_CHARS = 800;

// 工具返回是否失败：与后端 react_agent 的判定保持一致，避免把失败调用写成「真实执行过」。
function toolResultFailed(out) {
  const s = (out || '').trim();
  if (!s) return true;
  const head = s.slice(0, 30);
  return s.startsWith('错误') || s.startsWith('无操作') || s.startsWith('未找到')
    || s.startsWith('未搜索到') || head.includes('失败：') || head.includes('失败:');
}

function toolTraceSummary(events) {
  if (!events || !events.length) return '';
  const lines = [];
  let used = 0;
  const push = (s) => {
    if (used >= TRACE_MAX_CHARS) return;
    const line = s.length > TRACE_MAX_CHARS - used ? s.slice(0, TRACE_MAX_CHARS - used) : s;
    lines.push(line);
    used += line.length;
  };
  // 只按「真实返回结果」记录状态：仅有 tool_call 而无 tool_result 的工具不记录，
  // 因为无法证明它执行成功。同一工具可能被多次调用，用队列按顺序配对。
  const pendingInputs = {};
  for (const ev of events) {
    if (ev.type === 'tool_call') {
      (pendingInputs[ev.tool] = pendingInputs[ev.tool] || []).push(ev.input || '');
    } else if (ev.type === 'tool_result') {
      const queue = pendingInputs[ev.tool] || [];
      const arg = queue.length ? queue.shift() : '';
      const failed = toolResultFailed(ev.output);
      if (failed) {
        const first = (ev.output || '').split('\n')[0].trim().slice(0, 120);
        push(`- 失败 ${ev.tool}(${arg})${first ? '：' + first : ''}`);
        continue;
      }
      push(`- 成功 ${ev.tool}(${arg})`);
      // 图片类工具成功输出的引用行继续保留，供跨轮直接复用
      if (TRACE_IMAGE_TOOLS.has(ev.tool)) {
        const refs = (ev.output || '').split('\n')
          .map(l => l.trim())
          .filter(l => l.includes('![') || l.includes('images/'));
        for (const r of refs.slice(0, 8)) push('  ' + r);
      }
    }
  }
  if (!lines.length) return '';
  return '\n\n[系统附注·上一轮工具结果（供核对，非本轮；禁止据此声称本轮已完成任何操作，'
    + '也禁止在正文复述本段）]\n' + lines.join('\n');
}


// 资产相对路径 → 静态直出地址（与资产面板 /tree 使用同一套 sid + rel 规则）
function assetImageUrl(rel, sid) {
  const s = (sid && sid !== '__nosession__') ? sid : currentSessionId;
  if (!s || !rel) return '';
  return '/assets/' + encodeURIComponent(s) + '/' + rel.split('/').map(encodeURIComponent).join('/');
}

// 图片播放地址：落盘结果走资产静态直出，临时结果走会话临时图片接口；
// 旧消息没有 storage 字段，按资产处理（向后兼容）
// 追加版本参数防旧缓存：资产图用当前资产 checksum（外部同名替换后 URL 立即变化），
// 临时图用渲染时刻（临时文件可能被覆盖/替换），避免 WebView 直接命中旧图缓存。
function withCacheVersion(url, ver) {
  if (!url || !ver) return url;
  return url + (url.indexOf('?') >= 0 ? '&' : '?') + 'v=' + encodeURIComponent(ver);
}

function imageUrlOf(it, sid) {
  const s = (sid && sid !== '__nosession__') ? sid : currentSessionId;
  const rel = (it && it.path) || '';
  if (!s || !rel) return '';
  if (it.storage === 'temp') {
    return withCacheVersion('/api/session_ext_image?sid=' + encodeURIComponent(s) +
      '&key=' + encodeURIComponent(rel), Date.now());
  }
  const ver = (typeof window.assetCacheVersion === 'function')
    ? (window.assetCacheVersion() || Date.now()) : Date.now();
  return withCacheVersion('/assets/' + encodeURIComponent(s) + '/' +
    rel.split('/').map(encodeURIComponent).join('/'), ver);
}

// 媒体加载失败兜底：文件在会话打开后被删除、被占用或后端遗漏标记时，把整张
// 卡片降级为一行文字提示，避免留下空白图片位或始终黑屏的播放器。
// 保留 data-temp-key，删除气泡时仍能清理对应临时文件。
function _degradeMediaCard(card, rel, kind) {
  if (!card || !card.parentNode) return;
  const placeholder = document.createElement('div');
  placeholder.className = 'msg-media-missing';
  const name = String(rel || '').split('/').pop() || kind || '媒体';
  placeholder.textContent = name + '（加载失败，文件可能已不存在）';
  if (card.dataset && card.dataset.tempKey) placeholder.dataset.tempKey = card.dataset.tempKey;
  card.replaceWith(placeholder);
}

// 生成图片卡片：缩略图点击交给全局图片预览面板，卡片右下角提供下载；
// 临时结果附「临时」角标并携带 data-temp-key，供删除气泡时清理临时文件
function renderImageCards(meta, sid) {
  const imgs = (meta && Array.isArray(meta.images)) ? meta.images : [];
  const wrap = document.createElement('div');
  wrap.className = 'msg-images';
  imgs.forEach(it => {
    const rel = (it && it.path) || '';
    if (!rel) return;
    // 后端在会话详情中标记磁盘上已不存在的媒体：只显示一行占位，
    // 不再发起必然 404 的图片请求（打开大会话时这类无效请求可达数十个）
    if (it.missing) {
      const missing = document.createElement('div');
      missing.className = 'msg-media-missing';
      missing.textContent = (rel.split('/').pop() || '图片') + '（文件已不存在）';
      wrap.appendChild(missing);
      return;
    }
    const src = imageUrlOf(it, sid);
    if (!src) return;
    const isTemp = it.storage === 'temp';
    const name = rel.split('/').pop() || 'image';
    const card = document.createElement('div');
    card.className = 'msg-image-card';
    card.title = [it.prompt, it.size].filter(Boolean).join(' · ');
    if (isTemp) card.dataset.tempKey = rel;
    card.innerHTML = '<img class="msg-image-thumb" loading="lazy" src="' + escapeHtml(src) +
      '" alt="' + escapeHtml(name) + '">' +
      (isTemp ? '<span class="media-temp-badge" title="临时结果，随会话清理；需要长期保存请要求保存到资产">临时</span>' : '') +
      '<span class="msg-image-dl" role="button" tabindex="0" title="下载图片">下载</span>';
    const dlBtn = card.querySelector('.msg-image-dl');
    if (dlBtn) {
      dlBtn.addEventListener('click', () => window.downloadMediaUrl(src, name));
      dlBtn.addEventListener('keydown', (e) => {
        if (e.key === 'Enter' || e.key === ' ') {
          e.preventDefault();
          window.downloadMediaUrl(src, name);
        }
      });
    }
    const thumb = card.querySelector('img');
    if (thumb) thumb.addEventListener('error',
      () => _degradeMediaCard(card, rel, '图片'), {once: true});
    wrap.appendChild(card);
  });
  return wrap.childElementCount ? wrap : null;
}

// ===== 视频生成：进度行、耗时行与视频卡片 =====
// 视频任务执行时间常达数分钟到数十分钟，进度由后端进程内注册表提供，
// 前端每 500ms 轮询 /api/video/progress；tool_result 的 metadata.videos 用于渲染播放卡片。
const VIDEO_TOOL_NAMES = new Set(['generate_video', 'generate_video_frames', 'generate_video_references', 'edit_video', 'extend_video', 'upscale_video']);
// 需要进度行的工具：视频生成 / 超分之外，调色、改分辨率、视频截取与合并都是本地
// ffmpeg 长任务（重编码随片长线性增长），后端按已编码帧数上报 encoding 阶段的百分比，
// 前端必须轮询才能看到进度。不直接并入 VIDEO_TOOL_NAMES，避免工具气泡被渲染成
// 视频生成的提示词详情块（这些工具没有提示词）。
const VIDEO_PROGRESS_TOOL_NAMES = new Set([...VIDEO_TOOL_NAMES, 'grade_video',
  'resize_video', 'clip_video', 'merge_videos']);
const VIDEO_PROGRESS_MS = 500;

// 媒体播放地址（音频/视频通用）：落盘结果走资产静态直出，临时结果走会话临时媒体接口（均支持 Range）
// 版本参数规则同 imageUrlOf：资产按 checksum、临时按渲染时刻，避免同名覆盖后播放旧文件。
function mediaUrlOf(it, sid) {
  const s = (sid && sid !== '__nosession__') ? sid : currentSessionId;
  const rel = (it && it.path) || '';
  if (!s || !rel) return '';
  if (it.storage === 'temp') {
    return withCacheVersion('/api/session_ext_media?sid=' + encodeURIComponent(s) +
      '&key=' + encodeURIComponent(rel), Date.now());
  }
  const ver = (typeof window.assetCacheVersion === 'function')
    ? (window.assetCacheVersion() || Date.now()) : Date.now();
  return withCacheVersion('/assets/' + encodeURIComponent(s) + '/' +
    rel.split('/').map(encodeURIComponent).join('/'), ver);
}

// 媒体下载：优先调用原生保存对话框（WebView2/WKWebView 不支持 <a download>）；
// 浏览器模式下退回 fetch → Blob → 临时链接触发下载。
window.downloadMediaUrl = async function (url, name) {
  if (!url) return;
  const api = (window.pywebview && window.pywebview.api) || null;
  if (api && typeof api.save_file_url === 'function') {
    try {
      const r = await api.save_file_url(url, name || '');
      if (r && r.ok) return;
      if (r && r.error) alert('保存失败：' + r.error);
      return;  // 用户取消时静默返回
    } catch (e) {
      // 桥接异常时继续走浏览器下载兜底
    }
  }
  try {
    const resp = await fetch(url);
    if (!resp.ok) throw new Error('HTTP ' + resp.status);
    const blob = await resp.blob();
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = (name || '').split('/').pop() || 'media';
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(a.href), 3000);
  } catch (e) {
    alert('下载失败：' + (e && e.message ? e.message : e));
  }
};

// 生成视频卡片：原生播放器 + 下载入口 + 规格摘要；临时结果附「临时」角标
// lazy=true（历史会话重放）时先 preload="none"，打开大会话不会同时预取上百个
// 视频；卡片进入可视区域后再提升为 preload="metadata" 触发加载，由浏览器绘制首帧，
// 避免一直显示黑框。视口外的卡片始终保持不请求。
const _lazyVideoObserver = (typeof IntersectionObserver === 'function')
  ? new IntersectionObserver((entries) => {
      entries.forEach((entry) => {
        const v = entry.target;
        if (!entry.isIntersecting) return;
        _lazyVideoObserver.unobserve(v);
        if (v.dataset.lazyVideo !== '1') return;
        delete v.dataset.lazyVideo;
        v.preload = 'metadata';
        try { v.load(); } catch (e) { /* 加载失败保持原控件，可点击播放重试 */ }
      });
    }, { rootMargin: '200px 0px' })
  : null;

// 注册历史视频卡片的可视区加载；不支持 IntersectionObserver 的端直接按原行为预载
function _watchLazyVideo(video) {
  if (!video) return;
  if (!_lazyVideoObserver) {
    video.removeAttribute('data-lazy-video');
    video.preload = 'metadata';
    return;
  }
  _lazyVideoObserver.observe(video);
}

function renderVideoCards(meta, sid, lazy) {
  const vids = (meta && Array.isArray(meta.videos)) ? meta.videos : [];
  const wrap = document.createElement('div');
    wrap.className = 'msg-videos';
    vids.forEach(it => {
      const rel = (it && it.path) || '';
      if (!rel) return;
      // 已不存在的媒体只留一行占位，避免打开会话时产生必然 404 的播放请求
      if (it.missing) {
        const missing = document.createElement('div');
        missing.className = 'msg-media-missing';
        missing.textContent = (rel.split('/').pop() || '视频') + '（文件已不存在）';
        wrap.appendChild(missing);
        return;
      }
      const src = mediaUrlOf(it, sid);
      if (!src) return;
      const isTemp = it.storage === 'temp';
      const name = rel.split('/').pop() || 'video.mp4';
      const specs = [];
      if (it.duration) specs.push('时长 ' + it.duration + ' 秒');
      if (it.target_resolution) specs.push('目标 ' + it.target_resolution);
      if (it.width && it.height) specs.push(it.width + 'x' + it.height);
      if (it.resolution) specs.push(it.resolution);
      if (it.ratio) specs.push('画幅 ' + it.ratio);
      if (typeof it.size_bytes === 'number' && it.size_bytes > 0 && typeof fmtSize === 'function') {
        specs.push(fmtSize(it.size_bytes));
      }
      const card = document.createElement('div');
      card.className = 'msg-video-card';
      card.title = it.prompt ? String(it.prompt) : name;
      if (isTemp) card.dataset.tempKey = rel;
      card.innerHTML = '<div class="mvc-head">' +
          '<span class="mvc-name">' + escapeHtml(name) + '</span>' +
          (it.upscaled ? '<span class="media-temp-badge">超分</span>' : '') +
          (isTemp ? '<span class="media-temp-badge" title="临时结果，随会话清理；需要长期保存请要求保存到资产">临时</span>' : '') +
          '<span class="mvc-dl" role="button" tabindex="0" title="下载视频">下载</span>' +
        '</div>' +
        '<video controls preload="' + (lazy ? 'none' : 'metadata') + '" playsinline' +
          (lazy ? ' data-lazy-video="1"' : '') +
          ' src="' + escapeHtml(src) + '"></video>' +
        (specs.length ? '<div class="mvc-specs">' + escapeHtml(specs.join(' · ')) + '</div>' : '');
      if (lazy) _watchLazyVideo(card.querySelector('video'));
      const video = card.querySelector('video');
      if (video) video.addEventListener('error',
        () => _degradeMediaCard(card, rel, '视频'), {once: true});
      const dlBtn = card.querySelector('.mvc-dl');
      if (dlBtn) {
        dlBtn.addEventListener('click', () => window.downloadMediaUrl(src, name));
        dlBtn.addEventListener('keydown', (e) => {
          if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); window.downloadMediaUrl(src, name); }
        });
      }
      wrap.appendChild(card);
    });
  return wrap.childElementCount ? wrap : null;
}

// 音频卡片：媒体工具（如 clip_audio）metadata.audios → 原生播放器 + 下载 + 规格摘要
function renderAudioCards(meta, sid) {
  const auds = (meta && Array.isArray(meta.audios)) ? meta.audios : [];
  const wrap = document.createElement('div');
  wrap.className = 'msg-audios';
  auds.forEach(it => {
    const rel = (it && it.path) || '';
    if (!rel) return;
    // 与图片 / 视频一致：后端标记已缺失的音频只显示一行占位，不发起 404 请求
    if (it.missing) {
      const missing = document.createElement('div');
      missing.className = 'msg-media-missing';
      missing.textContent = (rel.split('/').pop() || '音频') + '（文件已不存在）';
      wrap.appendChild(missing);
      return;
    }
    const src = mediaUrlOf(it, sid);
    if (!src) return;
    const isTemp = it.storage === 'temp';
    const name = rel.split('/').pop() || 'audio.mp3';
    const specs = [];
    if (it.duration) specs.push('时长 ' + it.duration + ' 秒');
    if (typeof it.size_bytes === 'number' && it.size_bytes > 0 && typeof fmtSize === 'function') {
      specs.push(fmtSize(it.size_bytes));
    }
    const card = document.createElement('div');
    card.className = 'msg-audio-card';
    card.title = it.prompt ? String(it.prompt) : name;
    if (isTemp) card.dataset.tempKey = rel;
    card.innerHTML = '<div class="mvc-head">' +
        '<span class="mvc-name">' + escapeHtml(name) + '</span>' +
        (isTemp ? '<span class="media-temp-badge" title="临时结果，随会话清理；需要长期保存请要求保存到资产">临时</span>' : '') +
        '<span class="mvc-dl" role="button" tabindex="0" title="下载音频">下载</span>' +
      '</div>' +
      '<audio controls preload="metadata" src="' + escapeHtml(src) + '"></audio>' +
      (specs.length ? '<div class="mvc-specs">' + escapeHtml(specs.join(' · ')) + '</div>' : '');
    const dlBtn = card.querySelector('.mvc-dl');
    if (dlBtn) {
      dlBtn.addEventListener('click', () => window.downloadMediaUrl(src, name));
      dlBtn.addEventListener('keydown', (e) => {
        if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); window.downloadMediaUrl(src, name); }
      });
    }
    const audio = card.querySelector('audio');
    if (audio) audio.addEventListener('error',
      () => _degradeMediaCard(card, rel, '音频'), {once: true});
    wrap.appendChild(card);
  });
  return wrap.childElementCount ? wrap : null;
}

// 进度行正文：优先使用服务端快照（阶段 / 任务状态 / 已用时 / 下载进度），
// 注册表不可用时退回本地计时，保证始终有可见反馈
// 进度圈百分比：下载阶段按已下载字节计算，其余阶段用后端采样百分比；
// 无可用百分比时返回 null，由调用方回落为不定态旋转环。
function _videoProgressPercent(p) {
  if (!p) return null;
  if (p.stage === 'downloading') {
    const total = Number(p.download_total || 0);
    const received = Number(p.download_received || 0);
    if (total > 0) return Math.max(0, Math.min(100, Math.round(received * 100 / total)));
    return null;
  }
  return typeof p.percent === 'number'
    ? Math.max(0, Math.min(100, p.percent)) : null;
}
// 耗时统一格式：保留秒数并附换算分钟（1 位小数），便于直观判断长任务
function _elapsedText(sec) {
  const s = Math.max(0, Math.round(Number(sec) || 0));
  return s + ' 秒（' + (Math.round(s / 6) / 10) + ' 分钟）';
}
function _videoProgressText(p, localSec) {
  const stage = (p && p.stage) || '';
  const sec = (p && typeof p.elapsed === 'number' && p.elapsed > 0) ? p.elapsed : localSec;
  const isUpscale = !!(p && p.tool === 'upscale_video');
  if (stage === 'downloading') {
    const total = Number(p.download_total || 0);
    const received = Number(p.download_received || 0);
    const pct = total > 0 ? Math.min(100, Math.round(received * 100 / total)) : 0;
    return (isUpscale ? '正在下载超分视频… ' : '正在下载视频… ') + pct + '%';
  }
  if (stage === 'sampling' || stage === 'polling') {
    if (isUpscale) return '视频超分生成中… 已用时 ' + _elapsedText(sec);
    return (p.task_status === 'PENDING' ? '视频任务排队中' : '正在生成视频')
      + '… 已用时 ' + _elapsedText(sec);
  }
  if (stage === 'queued') {
    return (isUpscale ? '视频超分任务排队中' : '视频任务排队中')
      + '… 已用时 ' + _elapsedText(sec);
  }
  // 本地 ffmpeg 长任务（调色 / 改分辨率 / 截取 / 合并）：后端按已编码帧数上报 encoding 阶段百分比
  if (stage === 'encoding') {
    const pct = _videoProgressPercent(p);
    const tool = (p && p.tool) || '';
    const label = tool === 'grade_video' ? '正在调色并编码视频'
      : (tool === 'resize_video' ? '正在放大视频'
        : (tool === 'clip_video' ? '正在截取视频片段'
          : (tool === 'merge_videos' ? '正在合并视频' : '正在编码视频')));
    return label + (pct == null ? '' : ' ' + Math.round(pct) + '%')
      + '… 已用时 ' + _elapsedText(sec);
  }
  return (isUpscale ? '正在准备并提交视频超分任务' : '正在提交视频生成任务')
    + '… 已用时 ' + _elapsedText(sec);
}
function _videoProgressDetail(p) {
  if (!p || p.stage !== 'downloading') return '';
  const total = Number(p.download_total || 0);
  const received = Number(p.download_received || 0);
  const pct = total > 0 ? Math.min(100, Math.round(received * 100 / total)) : 0;
  const sizes = total > 0 && typeof fmtSize === 'function'
    ? '（' + fmtSize(received) + ' / ' + fmtSize(total) + '）' : '';
  return pct + '%' + sizes;
}
// 轮询服务端进度：失败或 active:false 时保留本地计时文案，不中断展示
function _pollVideoProgress(entry) {
  if (!entry || !entry.sid) return;
  fetch('/api/video/progress?sid=' + encodeURIComponent(entry.sid))
    .then(r => r.json())
    .then(j => {
      if (!entry.alive) return;
      entry.last = (j && j.active) ? j : null;
      entry.render();
    })
    .catch(() => {});
}
function _startVideoProgress(rec, tool, startAt) {
  const el = document.createElement('div');
  el.className = 'msg-image-progress';
  el.innerHTML = '<span class="mip-ring" aria-hidden="true"><b></b></span>' +
    '<span class="mip-body"><span class="mip-text"></span>' +
    '<span class="mip-detail"></span><span class="mip-bar"><i></i></span></span>';
  const ringEl = el.querySelector('.mip-ring');
  const pctEl = ringEl.querySelector('b');
  const textEl = el.querySelector('.mip-text');
  const detailEl = el.querySelector('.mip-detail');
  const barEl = el.querySelector('.mip-bar');
  const fillEl = barEl.querySelector('i');
  const t0 = startAt || Date.now();
  // 计时基于工具调用开始时间戳（随事件缓冲持久化），切回会话时按真实起始继续
  const entry = { el, tool, t0, sid: rec.sid, alive: true, last: null, timer: null, poll: null };
  entry.render = () => {
    if (!entry.alive) return;
    const sec = Math.max(0, Math.round((Date.now() - t0) / 1000));
    textEl.textContent = _videoProgressText(entry.last, sec);
    const pct = _videoProgressPercent(entry.last);
    ringEl.classList.toggle('indet', pct == null);
    ringEl.style.setProperty('--p', (pct == null ? 25 : pct) * 3.6 + 'deg');
    pctEl.textContent = pct == null ? '' : pct + '%';
    const downloading = !!entry.last && entry.last.stage === 'downloading';
    barEl.classList.toggle('show', downloading);
    const total = downloading ? Number(entry.last.download_total || 0) : 0;
    const received = downloading ? Number(entry.last.download_received || 0) : 0;
    fillEl.style.width = (total > 0 ? Math.min(100, received * 100 / total) : 0) + '%';
    detailEl.textContent = _videoProgressDetail(entry.last);
  };
  entry.render();
  entry.timer = setInterval(entry.render, 1000);
  // 重放已完成的历史轮次时轮询无意义：调用方会在重放后清理进度行；
  // 切回「进行中」会话的重放需恢复轮询（resumeLive），服务端 elapsed 与下载进度继续刷新
  if (!rec.replaying || rec.resumeLive) {
    entry.poll = setInterval(() => _pollVideoProgress(entry), VIDEO_PROGRESS_MS);
    _pollVideoProgress(entry);
  }
  rec.bubble.appendChild(el);
  (rec.videoProg = rec.videoProg || []).push(entry);
  return entry;
}
// 停止某条进度行上的计时与轮询并移除元素
function _stopVideoEntry(entry) {
  if (!entry) return;
  entry.alive = false;
  if (entry.timer) { clearInterval(entry.timer); entry.timer = null; }
  if (entry.poll) { clearInterval(entry.poll); entry.poll = null; }
  if (entry.el) entry.el.remove();
}
// 视频工具返回：停止轮询，进度行原地替换为静态耗时行（耗时取服务端 video_elapsed）
function _finishVideoProgress(rec, ev) {
  const entry = (rec.videoProg || []).shift();
  if (!entry) return;
  entry.alive = false;
  if (entry.timer) { clearInterval(entry.timer); entry.timer = null; }
  if (entry.poll) { clearInterval(entry.poll); entry.poll = null; }
  let elapsed = (typeof ev.video_elapsed === 'number') ? ev.video_elapsed
              : ((typeof ev.videoElapsed === 'number') ? ev.videoElapsed : null);
  if (elapsed == null && !rec.replaying) {
    elapsed = Math.max(0, Math.round((Date.now() - entry.t0) / 1000));
    ev.video_elapsed = elapsed;
  }
  if (elapsed == null) { entry.el.remove(); return; }
  const ok = !!(ev.metadata && Array.isArray(ev.metadata.videos) && ev.metadata.videos.length);
  entry.el.className = 'msg-image-elapsed' + (ok ? '' : ' failed');
  // 中文耗时行标题：视频生成之外，超分 / 调色 / 改分辨率 / 截取 / 合并各有自己的名称
  const labels = { upscale_video: '视频超分', grade_video: '视频调色',
                   resize_video: '视频改分辨率', clip_video: '视频截取',
                   merge_videos: '视频合并' };
  const label = labels[ev.tool] || '视频生成';
  entry.el.textContent = label + (ok ? '完成' : '失败')
    + '，耗时 ' + _elapsedText(elapsed);
}

// 进度圈：图像工具调用期间在气泡内展示百分比圆环 + 已用秒数。
// 百分比来自服务端注册表（ComfyUI WebSocket）；无事件时回落为不定态旋转环。
function _imgProgressText(tool, sec, last) {
  const action = tool === 'edit_image' ? '正在编辑图片' : '正在生成图片';
  const queue = last && last.stage === 'queued' ? Number(last.queue || 0) : 0;
  const head = queue > 0 ? '正在排队（前面 ' + queue + ' 个任务）' : action;
  const extra = sec >= 30 ? '，图片生成通常需要数分钟' : '';
  return head + '… 已用时 ' + _elapsedText(sec) + extra;
}
function _pollImageProgress(entry) {
  if (!entry.alive || entry.sid == null) return;
  fetch('/api/image/progress?sid=' + encodeURIComponent(entry.sid))
    .then(r => r.json())
    .then(j => {
      if (!entry.alive) return;
      entry.last = (j && j.active) ? j : null;
      entry.render();
    })
    .catch(() => {});
}
// 完成后的静态耗时行（保留在聊天区，随事件持久化，恢复会话后仍可见）
function _imgElapsedText(tool, sec, ok) {
  const action = tool === 'edit_image' ? '图片编辑' : '图片生成';
  return action + (ok ? '完成' : '失败') + '，耗时 ' + _elapsedText(sec);
}
function _startImageProgress(rec, tool, startAt) {
  const el = document.createElement('div');
  el.className = 'msg-image-progress';
  el.innerHTML = '<span class="mip-ring" aria-hidden="true"><b></b></span>' +
    '<span class="mip-text"></span>';
  const ringEl = el.querySelector('.mip-ring');
  const pctEl = ringEl.querySelector('b');
  const textEl = el.querySelector('.mip-text');
  // 计时基于工具调用开始时间戳（存入事件对象，随事件缓冲/持久化）：
  // 切走再切回会话时按真实起始时间继续计时，不会从 0 重新计
  const t0 = startAt || Date.now();
  const entry = { el, tool, t0, sid: rec.sid, alive: true, last: null, timer: null, poll: null };
  entry.render = () => {
    if (!entry.alive) return;
    const sec = Math.max(0, Math.round((Date.now() - t0) / 1000));
    const pct = entry.last && typeof entry.last.percent === 'number'
      ? Math.max(0, Math.min(100, entry.last.percent)) : null;
    ringEl.classList.toggle('indet', pct == null);
    ringEl.style.setProperty('--p', (pct == null ? 25 : pct) * 3.6 + 'deg');
    pctEl.textContent = pct == null ? '' : pct + '%';
    textEl.textContent = _imgProgressText(tool, sec, entry.last);
  };
  entry.render();
  entry.timer = setInterval(entry.render, 1000);
  // 重放已完成的历史轮次时轮询无意义；切回「进行中」会话时恢复轮询
  if (!rec.replaying || rec.resumeLive) {
    entry.poll = setInterval(() => _pollImageProgress(entry), IMAGE_PROGRESS_MS);
    _pollImageProgress(entry);
  }
  rec.bubble.appendChild(el);
  (rec.imgProg = rec.imgProg || []).push(entry);
}
// 图像工具返回（成功或失败）：撤掉进度圈，原地换成静态耗时行。
// 耗时优先取服务端写入事件的 img_elapsed（随 turn_events 持久化，切走/恢复后仍在）；
// 仅实时流式且服务端未带时才按本地时间戳补算并写回事件
function _finishImageProgress(rec, ev) {
  const entry = (rec.imgProg || []).shift();
  if (!entry) return;
  entry.alive = false;
  if (entry.timer) { clearInterval(entry.timer); entry.timer = null; }
  if (entry.poll) { clearInterval(entry.poll); entry.poll = null; }
  let elapsed = (typeof ev.img_elapsed === 'number') ? ev.img_elapsed
              : ((typeof ev.imgElapsed === 'number') ? ev.imgElapsed : null);
  if (elapsed == null && !rec.replaying) {
    elapsed = Math.max(0, Math.round((Date.now() - entry.t0) / 1000));
    ev.img_elapsed = elapsed;
  }
  if (elapsed == null) { entry.el.remove(); return; }  // 无耗时数据：直接移除
  const ok = !!(ev.metadata && Array.isArray(ev.metadata.images) && ev.metadata.images.length);
  entry.el.className = 'msg-image-elapsed' + (ok ? '' : ' failed');
  entry.el.textContent = _imgElapsedText(entry.tool, elapsed, ok);
}
// 中断/异常时清理残留进度圈（tool_result 可能不会到达）
function _stopImageProgress(rec) {
  (rec.imgProg || []).forEach(entry => {
    const el = entry.el || entry;  // 兼容旧调用方直接传元素的情况
    entry.alive = false;
    if (entry.timer) { clearInterval(entry.timer); entry.timer = null; }
    if (entry.poll) { clearInterval(entry.poll); entry.poll = null; }
    if (el._timer) { clearInterval(el._timer); el._timer = null; }
    el.remove();
  });
  rec.imgProg = [];
  // 视频进度行走同一条清理路径：停计时与轮询后再移除（已完成的耗时行不在列表中，保留显示）
  (rec.videoProg || []).forEach(entry => _stopVideoEntry(entry));
  rec.videoProg = [];
}

// 图像 / 视频生成工具调用详情：默认只显示摘要（工具名 + 提示词截断），
// 点击后展开完整提示词与关键参数。仅在后端事件携带 full_input 时渲染。
function _renderToolCallDetails(tool, label, summary, full) {
  const esc = escapeHtml;
  // 构建详细参数行：优先展示 prompt，然后逐一列其它键
  const items = [];
  const prompt = (full.prompt || '').trim();
  if (prompt) {
    items.push('<div class="tcd-prompt"><span class="tcd-lbl">提示词：</span>' + esc(prompt) + '</div>');
  }
  // 剩余字段按固定顺序展示
  const order = {
    duration: '时长', resolution: '分辨率', ratio: '画幅',
    source_video: '源视频', name: '输出名',
    first_frame: '首帧', last_frame: '尾帧',
    first_guide_image: '衔接帧',
    audio_url: '参考音频', path: '输出路径',
  };
  for (const [key, zh] of Object.entries(order)) {
    if (full[key] == null || full[key] === '') continue;
    items.push('<div class="tcd-row"><span class="tcd-lbl">' + zh + '：</span>' + esc(String(full[key])) + '</div>');
  }
  if (full.references && full.references.length) {
    items.push('<div class="tcd-row"><span class="tcd-lbl">参考图（' + full.references.length + '）：</span>'
      + full.references.map(r => esc(String(r))).join('；') + '</div>');
  }
  // 超分工具把「源视频 → 目标档位」直接放进折叠标题，聊天窗口一眼可见
  const argText = (tool === 'upscale_video' && summary) ? '（' + summary + '）' : '';
  const summaryText = '调用工具：' + label + argText + '…';
  return '<details class="tool-call-details">'
    + '<summary>' + esc(summaryText) + '</summary>'
    + '<div class="tcd-body">'
    + (prompt ? '' : '<div class="tcd-no-prompt">（未传提示词）</div>')
    + items.join('')
    + '</div></details>';
}

// 批量编辑文件（patch_file）：展开后逐条列出 op 类型与具体改动，
// 与图像/视频详情块共用 .tool-call-details 折叠样式。仅在后端携带 full_input.diffs 时渲染。
const PATCH_TOOL_NAMES = new Set(['patch_file']);
const PATCH_OP_LABELS = {
  replace: '替换', delete: '删除',
  insert_after: '锚点后插入', insert_before: '锚点前插入',
  replace_lines: '按行替换',
};

function _renderPatchFileDetails(label, full) {
  const esc = escapeHtml;
  const diffs = Array.isArray(full.diffs) ? full.diffs : [];
  const row = (lbl, val) => '<div class="tcd-row"><span class="tcd-lbl">' + lbl + '：</span>'
    + esc(val == null ? '' : String(val)) + '</div>';
  const items = diffs.map((d, i) => {
    const op = String(d.op || '');
    const opName = PATCH_OP_LABELS[op] || op || '未知操作';
    let body = '';
    if (op === 'replace' || op === 'delete') {
      body += row('原片段', d.old);
      if (op === 'replace') body += row('新片段', d.new || '（删除）');
    } else if (op === 'insert_after' || op === 'insert_before') {
      body += row('锚点', d.anchor);
      body += row('插入内容', d.content);
    } else if (op === 'replace_lines') {
      body += row('行号', '第 ' + (d.start == null ? '?' : d.start)
        + '~' + (d.end == null ? '?' : d.end) + ' 行');
      body += row('新内容', d.content || '（删除该区间）');
    } else {
      body += row('参数', JSON.stringify(d));
    }
    return '<div class="tcd-diff">'
      + '<div class="tcd-diff-head"><span class="tcd-op">' + esc(opName) + '</span>'
      + '<span class="tcd-diff-idx">#' + (i + 1) + '</span></div>'
      + body + '</div>';
  });
  return '<details class="tool-call-details">'
    + '<summary>' + esc('调用工具：' + label + '（' + diffs.length + ' 处修改）…') + '</summary>'
    + '<div class="tcd-body">'
    + row('文件', full.path)
    + items.join('')
    + '</div></details>';
}


// 把一个流式事件应用到问答记录的渲染节点上（实时流式与切回会话时的重放共用）
// ===== 首屏之后的 markdown 装饰 =====
// 历史重放阶段每个事件都会触发装饰（图片兜底 / mermaid / 代码高亮），整段回答
// 被反复扫描会阻塞首屏。重放期改为入队，挂载完成后用空闲帧分片装饰；
// 正常流式回答仍即时装饰（highlight 有 data-hljs-done 幂等保护）。
const _decorateQueue = new Set();
let _decorateScheduled = false;

function _decorateMarkdownDeferred(root) {
  if (!root) return;
  _decorateQueue.add(root);
  _scheduleDecorate();
}

function _scheduleDecorate() {
  if (_decorateScheduled) return;
  _decorateScheduled = true;
  const run = (deadline) => {
    const started = performance.now();
    while (_decorateQueue.size) {
      // 每个空闲帧只做少量工作，避免装饰本身变成新的长任务
      if (deadline && !deadline.didTimeout && deadline.timeRemaining() < 4) break;
      if (!deadline && performance.now() - started > 8) break;
      const root = _decorateQueue.values().next().value;
      _decorateQueue.delete(root);
      if (root && root.isConnected && typeof _decorateMarkdown === 'function') {
        _decorateMarkdown(root);
      }
    }
    _decorateScheduled = false;
    if (_decorateQueue.size) _scheduleDecorate();
  };
  if (typeof requestIdleCallback === 'function') requestIdleCallback(run, {timeout: 400});
  else setTimeout(() => run(null), 60);
}

// ===== 会话切换耗时埋点（回归用）=====
// 记录最近 20 次切换的分段耗时（请求 / 构建 / 挂载）与期间的长任务，
// 控制台执行 window.__sessionPerf 即可查看；不参与任何渲染逻辑。
const SESSION_PERF_MAX = 20;
window.__sessionPerf = window.__sessionPerf || [];
const _longTasks = [];
if (typeof PerformanceObserver === 'function') {
  try {
    new PerformanceObserver((list) => {
      list.getEntries().forEach((e) => {
        _longTasks.push({start: e.startTime, dur: e.duration});
        if (_longTasks.length > 200) _longTasks.splice(0, _longTasks.length - 200);
      });
    }).observe({entryTypes: ['longtask']});
  } catch (e) { /* 不支持 longtask 的环境忽略 */ }
}

function recordSessionSwitchPerf(sid, parts) {
  const now = performance.now();
  const start = parts.start || now;
  const fetched = parts.fetched || start;
  const built = parts.built || now;
  const tasks = _longTasks.filter((t) => t.start + t.dur >= start && t.start <= now);
  const rec = {
    sid,
    messages: parts.messages || 0,
    fetchMs: Math.round(fetched - start),
    renderMs: Math.round(built - fetched),
    mountMs: Math.round(now - built),
    totalMs: Math.round(now - start),
    longTasks: tasks.length,
    longTaskMs: Math.round(tasks.reduce((sum, t) => sum + t.dur, 0)),
    at: new Date().toISOString(),
  };
  window.__sessionPerf.push(rec);
  if (window.__sessionPerf.length > SESSION_PERF_MAX) window.__sessionPerf.shift();
  if (window.console && console.debug) console.debug('[perf] 会话切换', rec);
  return rec;
}

// ===== 历史对话压缩：气泡内灰色小字提示 =====
// 前端兜底余量：收到 start 后 soft_deadline_ms + 该值仍无最终事件，则自行解除压缩态。
const COMPACTION_UI_GRACE = 30 * 1000;

// 找到（或创建）该压缩任务在本气泡内的提示行；同一 cid 原地更新，不叠加多行。
function _compactionLine(rec, cid) {
  if (!rec || !rec.bubble) return null;
  const key = String(cid || '');
  let line = null;
  rec.bubble.querySelectorAll('.msg-compaction').forEach(el => {
    if (!line && (el.dataset.cid || '') === key) line = el;
  });
  if (!line) {
    line = document.createElement('div');
    line.className = 'msg-compaction';
    line.dataset.cid = key;
    rec.bubble.insertBefore(line, rec.curBlock || null);
  }
  return line;
}

// 压缩进行中的转圈进度图标：仅 start 态追加到灰字行末尾；done/failed 重设 textContent 时会被清除，
// 前端兜底超时替换文案时同样清除，保证最终态只留文字。
function _compactionSpinner() {
  const s = document.createElement('span');
  s.className = 'compaction-spinner';
  s.setAttribute('aria-hidden', 'true');
  return s;
}

// 三类压缩事件共用：start 进入压缩态并启动兜底定时器；done/failed 解除压缩态。
function applyCompactionEvent(rec, ev) {
  if (!rec || !ev) return;
  const line = _compactionLine(rec, ev.cid);
  if (line) line.textContent = ev.text || '';
  if (ev.type === 'history_compaction_start') {
    if (line) line.appendChild(_compactionSpinner());
    rec.compacting = true;
    if (rec.compactionTimer) clearTimeout(rec.compactionTimer);
    const base = Number(ev.soft_deadline_ms || 0);
    const wait = (base > 0 ? base : 5 * 60 * 1000) + COMPACTION_UI_GRACE;
    const cid = ev.cid;
    rec.compactionTimer = setTimeout(() => {
      rec.compactionTimer = null;
      rec.compacting = false;
      const el = _compactionLine(rec, cid);
      // 仅当该行仍是压缩中提示时替换；最终事件已更新过则不覆盖
      if (el && el.textContent === (ev.text || '')) {
        el.textContent = '历史对话压缩超时，本轮改用完整历史继续';
      }
      if (typeof window.msgQueueRender === 'function') window.msgQueueRender();
    }, wait);
  } else {
    rec.compacting = false;
    if (rec.compactionTimer) {
      clearTimeout(rec.compactionTimer);
      rec.compactionTimer = null;
    }
  }
  if (typeof window.msgQueueRender === 'function') window.msgQueueRender();
  scroll();
}

function applyStreamEvent(rec, ev) {
  const list = document.getElementById('chatList');
  // 仅当该记录属于当前显示的会话时才跟随滚动；历史重放与离屏批量构建阶段
  // 跳过滚动，否则每个事件都会读取 scrollHeight，造成成千上万次强制同步布局
  const scroll = () => {
    if (rec.replaying || chatRenderHost) return;
    if (rec.sid === currentSessionId) scrollToBottom(list, false);
  };
  switch (ev.type) {
    case 'work_guide': {
      // 工作指南提示：灰色小字，固定放在气泡最前面（工具调用 / 思考 / 回答之前）。
      // 用 DOM 查询判重：切换会话时气泡会重建，不能依赖挂在 rec 上的旧元素引用。
      if (!rec.bubble.querySelector('.msg-work-guide')) {
        const el = document.createElement('div');
        el.className = 'msg-work-guide';
        const p = ev.path || 'AGENTS.md';
        el.textContent = '工作指南：' + p + (ev.truncated ? '（已截断）' : '');
        el.title = p;
        rec.bubble.insertBefore(el, rec.bubble.firstChild);
      }
      break;
    }
    case 'memory_recall': {
      // 自动注入命中的记忆：固定在工作指南之后、思考/工具/回答之前，默认折叠。
      if (rec.bubble.querySelector('.msg-memory-recall')) break;
      const groups = [
        ['〔会话记忆〕', Array.isArray(ev.session) ? ev.session : []],
        ['〔全局记忆〕', Array.isArray(ev.global) ? ev.global : []],
      ];
      const total = groups.reduce((n, [, items]) => n + items.length, 0);
      if (!total) break;
      const block = document.createElement('details');
      block.className = 'msg-memory-recall tool-call-details';
      block.open = false;
      const summary = document.createElement('summary');
      summary.textContent = `记忆召回 · ${total} 条`;
      block.appendChild(summary);
      const body = document.createElement('div');
      body.className = 'tcd-body memory-recall-body';
      for (const [label, items] of groups) {
        if (!items.length) continue;
        const section = document.createElement('div');
        section.className = 'memory-recall-section';
        const heading = document.createElement('div');
        heading.className = 'memory-recall-heading';
        heading.textContent = label;
        section.appendChild(heading);
        const listEl = document.createElement('ul');
        listEl.className = 'memory-recall-list';
        for (const item of items) {
          const li = document.createElement('li');
          li.textContent = String(item);
          listEl.appendChild(li);
        }
        section.appendChild(listEl);
        body.appendChild(section);
      }
      block.appendChild(body);
      const guide = rec.bubble.querySelector('.msg-work-guide');
      if (guide) rec.bubble.insertBefore(block, guide.nextSibling);
      else rec.bubble.insertBefore(block, rec.bubble.firstChild);
      scroll();
      break;
    }
    case 'reasoning_token':
      // 深度思考过程：灰色小字、可折叠，插入在回答块之前
      if (!rec.reasoningBlock) {
        rec.reasoningBlock = document.createElement('details');
        rec.reasoningBlock.className = 'msg-deep-thinking';
        rec.reasoningBlock.open = false;  // 默认折叠
        const summary = document.createElement('summary');
        summary.textContent = '深度思考';
        rec.reasoningBlock.appendChild(summary);
        rec.reasoningContent = document.createElement('div');
        rec.reasoningContent.className = 'dt-content';
        rec.reasoningBlock.appendChild(rec.reasoningContent);
        rec.bubble.insertBefore(rec.reasoningBlock, rec.curBlock);
      }
      rec.reasoningContent.textContent += ev.text;
      scroll();
      break;
    case 'thinking_token':
      rec.streamedText = (rec.streamedText || '') + ev.text;
      rec.curBlock.textContent += ev.text;
      scroll();
      break;
    case 'tool_call': {
      const label = TOOL_LABELS[ev.tool] || ev.tool;
      // 图像 / 视频生成工具携带 full_input：渲染为可折叠块，默认只展示摘要，
      // 点击后展开完整提示词与关键参数；批量编辑同理展开逐条改动；其它工具维持简短摘要行
      const hasFull = !!ev.full_input
        && (IMAGE_TOOL_NAMES.has(ev.tool) || VIDEO_TOOL_NAMES.has(ev.tool));
      const hasPatch = !!ev.full_input && Array.isArray(ev.full_input.diffs)
        && PATCH_TOOL_NAMES.has(ev.tool);
      const toolLine = document.createElement('div');
      toolLine.className = 'tool-call-line';
      if (hasPatch) {
        toolLine.innerHTML = _renderPatchFileDetails(label, ev.full_input);
      } else if (hasFull) {
        toolLine.innerHTML = _renderToolCallDetails(ev.tool, label, ev.input, ev.full_input);
      } else {
        // 参数解析失败的调用（尤其 patch_file 拿不到 diffs）：必须明确提示未执行，
        // 否则用户会误以为文件已被修改（见 specs 长文档读写不截断 AC-12）
        const failed = !!ev.invalid
          || (PATCH_TOOL_NAMES.has(ev.tool) && !!ev.input && !hasPatch);
        const argText = ev.input ? '（"' + ev.input + '"）' : '';
        toolLine.textContent = '🔧 调用工具：' + label + argText
          + (failed ? '（参数解析失败，未执行）' : '') + '…';
        if (failed) toolLine.classList.add('tool-call-invalid');
      }
      rec.bubble.insertBefore(toolLine, rec.curBlock);
      // curBlock 可能已被 thinking_token 塞入纯文本：为避免后续 textContent 追加
      // 把 toolLine 里的 HTML 元素冲掉，给 curBlock 换到 toolLine 之后
      if (rec.curBlock.nextSibling !== toolLine) {
        rec.bubble.insertBefore(rec.curBlock, toolLine.nextSibling);
      }
      if (IMAGE_TOOL_NAMES.has(ev.tool)) {
        // 开始时间戳写入事件对象：随 rec.events 缓冲并持久化，
        // 切回会话重放/恢复后按真实起始时间继续计时
        if (ev.imgStartAt == null) ev.imgStartAt = Date.now();
        _startImageProgress(rec, ev.tool, ev.imgStartAt);
      } else if (VIDEO_PROGRESS_TOOL_NAMES.has(ev.tool)) {
        // 视频进度除本地计时外还轮询服务端注册表（阶段 / 下载进度）
        if (ev.videoStartAt == null) ev.videoStartAt = Date.now();
        _startVideoProgress(rec, ev.tool, ev.videoStartAt);
      }
      scroll();
      break;
    }
    case 'tool_result': {
      rec.curBlock.classList.remove('cursor');
      const isImageTool = IMAGE_TOOL_NAMES.has(ev.tool);
      const isVideoTool = VIDEO_PROGRESS_TOOL_NAMES.has(ev.tool);
      // 图像/视频工具无论成功还是失败都以 tool_result 结束：撤掉进度圈并留下耗时行
      if (isImageTool) _finishImageProgress(rec, ev);
      if (isVideoTool) _finishVideoProgress(rec, ev);
      const imgs = renderImageCards(ev.metadata, rec.sid);
      if (imgs) {
        // 图像工具 metadata 只有生成结果，没有检索信息，直接渲染图片卡片
        rec.bubble.appendChild(imgs);
        rec.curBlock = document.createElement('div');
        rec.curBlock.className = 'msg-reasoning cursor';
        rec.bubble.appendChild(rec.curBlock);
        scroll();
        break;
      }
      const vids = renderVideoCards(ev.metadata, rec.sid, rec.replaying);
      if (vids) {
        // 视频工具 metadata 同样只有生成结果：原生播放器卡片 + 下载 + 规格摘要
        rec.bubble.appendChild(vids);
        rec.curBlock = document.createElement('div');
        rec.curBlock.className = 'msg-reasoning cursor';
        rec.bubble.appendChild(rec.curBlock);
        scroll();
        break;
      }
      const auds = renderAudioCards(ev.metadata, rec.sid);
      if (auds) {
        // 音频工具（如截取音频）metadata.audios：播放器卡片 + 下载 + 时长/体积
        rec.bubble.appendChild(auds);
        rec.curBlock = document.createElement('div');
        rec.curBlock.className = 'msg-reasoning cursor';
        rec.bubble.appendChild(rec.curBlock);
        scroll();
        break;
      }
      // 失败时工具只返回「错误：…」文本，没有图片/视频也没有检索元数据：
      // 用红色错误行如实展示，避免用户以为内容正在生成却没出现
      if ((isImageTool || isVideoTool) && ev.output) {
        const err = document.createElement('div');
        err.className = 'tool-error';
        err.textContent = ev.output;
        rec.bubble.appendChild(err);
      }
      if (ev.metadata && ev.metadata.tool) {
        const metaDiv = document.createElement('div');
        metaDiv.innerHTML = renderMetaBlock(ev.metadata);
        const cv = metaDiv.querySelector('.graph-canvas');
        if (cv && ev.metadata.graph) {
          cv.dataset.nodes = JSON.stringify(ev.metadata.graph.nodes || []);
          cv.dataset.edges = JSON.stringify(ev.metadata.graph.edges || []);
        }
        rec.bubble.appendChild(metaDiv.firstElementChild);
      }
      rec.curBlock = document.createElement('div');
      rec.curBlock.className = 'msg-reasoning cursor';
      rec.bubble.appendChild(rec.curBlock);
      scroll();
      break;
    }
    case 'finalize_answer':
      rec.curBlock.classList.remove('msg-reasoning', 'cursor');
      rec.curBlock.classList.add('msg-answer', 'cursor');
      rec.ansRaw = rec.curBlock.textContent;
      rec.curBlock.innerHTML = renderMarkdown(rec.ansRaw);
      // 历史重放：装饰推迟到首屏之后分片执行；实时回答仍立即装饰
      if (rec.replaying) _decorateMarkdownDeferred(rec.curBlock);
      else _decorateMarkdown(rec.curBlock);
      rec.finalAnswer = true;
      scroll();
      break;
    case 'retract':
      // 服务端判定上一条回答为空口声明（声称完成但本轮无对应工具成功结果）：
      // 清空已流出的内容，随后服务端会重发如实说明作为最终回答。
      rec.curBlock.textContent = '';
      rec.streamedText = '';
      rec.ansRaw = '';
      break;
    case 'task_run_snapshot':
      // 任务白板快照：由 task-board.js 渲染任务视图
      if (typeof window.taskBoardApplyEvent === 'function') window.taskBoardApplyEvent(ev);
      break;
    case 'task_question':
    case 'task_question_resolved':
      // 任务确认问题：渲染卡片 / 标记已答复
      if (typeof window.taskQuestionApplyEvent === 'function') {
        window.taskQuestionApplyEvent(ev);
      }
      break;
    case 'chat_question':
      // 普通聊天结构化提问：在回答气泡内渲染可点选的选项卡片
      renderChatQuestionCard(rec, ev.question);
      scroll();
      break;
    case 'task_run_reset':
      // 任务模式收尾前清空本轮已流出的过程文本，随后下发服务端白板汇总
      rec.streamedText = '';
      rec.ansRaw = '';
      rec.bubble.querySelectorAll('.msg-reasoning, .msg-answer').forEach(el => {
        el.textContent = '';
      });
      if (rec.curBlock) rec.curBlock.textContent = '';
      break;
    case 'stopped':
      // 历史重放：被手动终止的轮次在末尾补灰色提示（实时流由收尾逻辑渲染）
      if (ev.manual) appendStoppedNote(rec);
      break;
    case 'notice': {
      // 系统提示（如对话轮数超过设置上限）：灰色提示行，插在回答块之前，不中断回答
      const notice = document.createElement('div');
      notice.className = 'msg-notice';
      notice.textContent = ev.text || '';
      rec.bubble.insertBefore(notice, rec.curBlock);
      scroll();
      break;
    }
    case 'history_compaction_start':
    case 'history_compaction_done':
    case 'history_compaction_failed':
      // 历史对话压缩：气泡内灰色小字，同一 cid 原地更新（不进入工具轨迹摘要）
      applyCompactionEvent(rec, ev);
      break;
    case 'error':
      rec.curBlock.classList.remove('cursor');
      _stopImageProgress(rec);
      rec.curBlock.textContent = '（出错）' + (ev.message || '');
      break;
  }
  // 聊天内容变化（流式输出、工具块渲染、重放）后，若查找框挂在聊天窗口则防抖重算匹配
  if (!rec.replaying && !chatRenderHost && rec.sid === currentSessionId
      && typeof window.findBarOnChatChanged === 'function') {
    window.findBarOnChatChanged();
  }
}

// ===== 任务确认问题卡片（人工审批 / 让 AI 代答）=====
// 每个会话最多一个等待中的问题；用户回答后卡片保留为历史但不可再点。
const pendingTaskQuestions = new Map();  // sid -> {runId, question, cardEl}
const DEFAULT_INPUT_PLACEHOLDER = '输入消息或拖入文档以便解读（Shift + Enter换行）';
let _questionCardSeq = 0;

function _qSid() { return currentSessionId || '__nosession__'; }

function pendingTaskQuestion() {
  return pendingTaskQuestions.get(_qSid()) || null;
}

function _setWaitingPlaceholder(on) {
  const input = document.getElementById('query');
  if (input) input.placeholder = on ? '输入答复后发送，继续当前任务' : DEFAULT_INPUT_PLACEHOLDER;
}

function _removePendingQuestion(sid) {
  const p = pendingTaskQuestions.get(sid);
  if (!p) return null;
  pendingTaskQuestions.delete(sid);
  if (sid === _qSid()) _setWaitingPlaceholder(false);
  return p;
}

function _questionCardHtml(q) {
  const title = escapeHtml(q.title || q.summary || q.question || '需要你确认');
  const summary = (q.summary && q.summary !== q.title)
    ? `<div class="tq-summary">${escapeHtml(q.summary)}</div>` : '';
  const risk = q.risk === 'critical'
    ? `<div class="tq-risk">需人工确认：${escapeHtml(q.risk_reason || '该问题涉及关键决策')}</div>`
    : '';
  const opts = (q.question_type === 'open') ? '' : (q.options || []).map(o =>
    `<button type="button" class="tq-option" data-option-id="${escapeHtml(o.id)}">${escapeHtml(o.label)}</button>`
  ).join('');
  const hint = q.question_type === 'open'
    ? '请在下方输入框输入答复后发送'
    : '也可以直接在下方输入框输入其他答复';
  return `<div class="msg-bubble task-question-card" role="group" aria-label="需要你确认"><div class="tq-head">需要你确认</div><div class="tq-title">${title}</div>${summary}${risk}${opts ? `<div class="tq-options">${opts}</div>` : ''}<div class="tq-hint">${hint}</div><button type="button" class="tq-ai" data-action="ai">让 AI 代答</button></div>`;
}

function renderTaskQuestionCard(runId, q) {
  if (!runId || !q || !currentSessionId) return;
  const sid = _qSid();
  const existing = pendingTaskQuestions.get(sid);
  if (existing && existing.runId === runId && existing.question
      && existing.question.step_id === q.step_id) {
    return;
  }
  if (existing && existing.cardEl) existing.cardEl.remove();
  const list = chatRenderTarget();
  if (!list) return;
  const wrap = document.createElement('div');
  wrap.className = 'msg msg-ai task-question-msg';
  wrap.dataset.questionId = String(++_questionCardSeq);
  wrap.innerHTML = _questionCardHtml(q);
  list.appendChild(wrap);
  scrollToBottom(list, true);
  pendingTaskQuestions.set(sid, {runId, question: q, cardEl: wrap});
  _setWaitingPlaceholder(true);
  wrap.querySelectorAll('.tq-option').forEach(btn => {
    btn.addEventListener('click', () => {
      answerTaskQuestion(runId, {optionId: btn.dataset.optionId});
    });
  });
  const aiBtn = wrap.querySelector('.tq-ai');
  if (aiBtn) aiBtn.addEventListener('click', () => {
    answerTaskQuestion(runId, {action: 'ai'});
  });
}

function resolveTaskQuestionCard(runId, ev) {
  const sid = _qSid();
  const p = pendingTaskQuestions.get(sid);
  if (!p) return;
  if (runId && p.runId !== runId) return;
  const card = p.cardEl;
  pendingTaskQuestions.delete(sid);
  _setWaitingPlaceholder(false);
  if (!card) return;
  card.querySelectorAll('.tq-option, .tq-ai').forEach(b => { b.disabled = true; });
  const picked = ev && ev.answer ? String(ev.answer) : '';
  const by = ev && ev.source === 'ai' ? 'AI 已选择' : '已选择';
  const done = document.createElement('div');
  done.className = 'tq-resolved';
  done.textContent = picked ? `${by}：${picked}` : '已处理';
  card.querySelector('.task-question-card').appendChild(done);
}

// 从任务白板快照恢复等待中的问题（刷新/重启/切换会话后调用）
function restoreTaskQuestionFromRun(run) {
  if (!run || run.status !== 'waiting_for_user' || !run.pending_input) {
    const p = pendingTaskQuestions.get(_qSid());
    if (p) _removePendingQuestion(_qSid());
    return;
  }
  renderTaskQuestionCard(run.run_id, run.pending_input);
}

function taskQuestionApplyEvent(ev) {
  if (!ev) return;
  if (ev.type === 'task_question' && ev.question) {
    renderTaskQuestionCard(ev.run_id, ev.question);
  } else if (ev.type === 'task_question_resolved') {
    resolveTaskQuestionCard(ev.run_id, ev);
  }
}

// ===== 普通聊天的选项 / 确认卡片（chat_question 事件）=====
// 模型通过 ask_user 提问后本轮即结束；卡片内嵌在回答气泡里，点选项直接作为
// 下一条用户消息发出。历史重放时卡片只作展示，只有「会话最后一条就是该提问」
// 才重新可点（说明用户还没答复）。
const pendingChatQuestions = new Map();  // sid -> {cardEl, question, rec}

function _chatQuestionHtml(q, replay) {
  const title = escapeHtml(q.title || q.question || '请选择');
  const summary = (q.summary && q.summary !== q.title)
    ? `<div class="tq-summary">${escapeHtml(q.summary)}</div>` : '';
  const canPick = q.question_type !== 'open';
  const opts = !canPick ? '' : (q.options || []).map(o =>
    `<button type="button" class="tq-option cq-option" data-label="${escapeHtml(o.label)}"${replay ? ' disabled' : ''}>${escapeHtml(o.label)}</button>`
  ).join('');
  const hint = replay ? '历史问题：可直接在下方输入答复继续'
    : (canPick ? '也可以直接在下方输入框输入其他答复'
               : '请在下方输入框输入答复后发送');
  return `<div class="task-question-card chat-question-card" role="group" aria-label="请选择"><div class="tq-head">${canPick ? '请选择' : '需要你补充'}</div><div class="tq-title">${title}</div>${summary}${opts ? `<div class="tq-options">${opts}</div>` : ''}<div class="tq-hint">${hint}</div></div>`;
}

function _chatQuestionResolve(sid, answer) {
  const p = pendingChatQuestions.get(sid);
  if (!p) return;
  pendingChatQuestions.delete(sid);
  const card = p.cardEl;
  if (!card) return;
  card.querySelectorAll('.cq-option').forEach(b => { b.disabled = true; });
  const done = document.createElement('div');
  done.className = 'tq-resolved';
  done.textContent = answer ? `已选择：${answer}` : '已答复';
  const box = card.querySelector('.chat-question-card');
  if (box && !box.querySelector('.tq-resolved')) box.appendChild(done);
}

function _wireChatQuestionOptions(wrap, rec, q) {
  wrap.querySelectorAll('.cq-option').forEach(btn => {
    btn.addEventListener('click', () => {
      const label = btn.dataset.label || btn.textContent || '';
      // 上一轮还没完全收尾时只回填输入框，避免答复丢失
      if (typeof curInflight === 'function' && curInflight()) {
        const input = document.getElementById('query');
        if (input) { input.value = label; input.focus(); }
        return;
      }
      _chatQuestionResolve(rec.sid, label);
      const input = document.getElementById('query');
      if (input) input.value = label;
      ask();
    });
  });
}

function renderChatQuestionCard(rec, q) {
  if (!rec || !rec.bubble || !q) return;
  const wrap = document.createElement('div');
  wrap.className = 'chat-question-wrap';
  wrap.dataset.mid = rec.mid != null ? String(rec.mid) : '';
  wrap.dataset.question = JSON.stringify(q);
  wrap.innerHTML = _chatQuestionHtml(q, !!rec.replaying);
  rec.bubble.appendChild(wrap);
  rec.chatQuestion = q;
  if (rec.replaying) return;  // 历史重放：只展示，不绑定点击
  _wireChatQuestionOptions(wrap, rec, q);
  pendingChatQuestions.set(rec.sid, {cardEl: wrap, question: q, rec});
}

// 会话恢复：最后一条消息若就是未答复的提问，卡片重新可点
function chatQuestionRestoreLast(sid, msgs) {
  if (!sid || !Array.isArray(msgs) || !msgs.length) return;
  let last = null;
  for (let i = msgs.length - 1; i >= 0; i--) {
    const m = msgs[i];
    if (m.role === 'user') return;      // 最后一条是用户消息：问题已答复
    if (m.role !== 'assistant') continue;
    last = m;
    break;
  }
  if (!last || !Array.isArray(last.events)) return;
  const qev = last.events.slice().reverse()
    .find(e => e && e.type === 'chat_question' && e.question);
  if (!qev) return;
  const wrap = document.querySelector(
    `.chat-question-wrap[data-mid="${String(last.mid)}"]`);
  if (!wrap) return;
  const hint = wrap.querySelector('.tq-hint');
  if (hint) hint.textContent = qev.question.question_type === 'open'
    ? '请在下方输入框输入答复后发送' : '也可以直接在下方输入框输入其他答复';
  wrap.querySelectorAll('.cq-option').forEach(b => { b.disabled = false; });
  const rec = {sid, mid: last.mid, bubble: wrap.parentElement};
  _wireChatQuestionOptions(wrap, rec, qev.question);
  pendingChatQuestions.set(sid, {cardEl: wrap, question: qev.question, rec});
}

window.chatQuestionRestoreLast = chatQuestionRestoreLast;

// 提交问题答复（选项 / 自由文本 / AI 代答），复用一套 SSE 渲染
async function answerTaskQuestion(runId, payload) {
  const sid = _qSid();
  const p = pendingTaskQuestions.get(sid);
  if (!p || p.runId !== runId) return;
  if (typeof curInflight === 'function' && curInflight()) {
    showToast('当前仍有回答在进行，请稍候');
    return;
  }
  if (payload && payload.action !== 'ai' && !payload.optionId
      && !(payload.text || '').trim()) {
    showToast('请选择一个选项，或输入答复');
    return;
  }
  const mid = ++_msgSeq;
  const ts = Date.now();
  const rec = {
    sid, mid, query: '', histContent: '', fileAtts: [], docAtts: [],
    ts, aiTs: ts,
    hist: chatHistory, events: [], abortCtrl: new AbortController(),
    stopped: false, wasStopped: false, stopping: false, hadError: false,
    stopWatchdog: null, pendingInsertId: null,
    turnId: 't' + Date.now().toString(36) + Math.random().toString(36).slice(2, 8),
    taskRunStatus: null, ansRaw: '', finalAnswer: false, streamedText: '',
    compacting: false, compactionTimer: null,
    bubble: null, curBlock: null, imgProg: [], videoProg: [],
  };
  rec.bubble = appendAiBubble(mid, ts);
  rec.curBlock = document.createElement('div');
  rec.curBlock.className = 'msg-reasoning cursor';
  rec.bubble.appendChild(rec.curBlock);
  inflight.set(sid, rec);
  updateAskBtn();
  try {
    const body = {
      session_id: currentSessionId,
      option_id: payload.optionId || '',
      text: payload.text || '',
      action: payload.action || '',
      approval_mode: currentApprovalMode,
    };
    const resp = await fetch(`/api/tasks/runs/${encodeURIComponent(runId)}/answer`, {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(body),
      signal: rec.abortCtrl.signal,
    });
    if (!resp.ok) {
      let msg = 'HTTP ' + resp.status;
      try {
        const j = await resp.json();
        if (j && j.error) msg = j.error;
      } catch (_) {}
      throw new Error(msg);
    }
    const reader = resp.body.getReader();
    const decoder = new TextDecoder();
    let buffer = '';
    let streamDone = false;
    while (!streamDone) {
      let chunk;
      try {
        chunk = await reader.read();
      } catch (readErr) {
        if (readErr.name === 'AbortError') { rec.wasStopped = true; break; }
        throw readErr;
      }
      if (chunk.done) break;
      buffer += decoder.decode(chunk.value, {stream: true});
      let nl;
      while ((nl = buffer.indexOf('\n\n')) >= 0) {
        const raw = buffer.slice(0, nl).trim();
        buffer = buffer.slice(nl + 2);
        if (!raw.startsWith('data:')) continue;
        let ev;
        try { ev = JSON.parse(raw.slice(5).trim()); } catch { continue; }
        rec.events.push(ev);
        if (ev.type === 'done') {
          streamDone = true;
          if (ev.completion_notify) playCompletionSound(ev.completion_notify);
          rec.aiTs = Date.now();
          refreshMsgTime(rec.bubble && rec.bubble.closest('.msg'), rec.aiTs);
          if (ev.task_run_id) {
            rec.taskRunStatus = ev.task_run_status || null;
            if (typeof window.taskBoardApplyEvent === 'function') window.taskBoardApplyEvent(ev);
          }
          reader.cancel().catch(() => {});
        } else if (ev.type === 'stopped') {
          rec.wasStopped = true;
          streamDone = true;
          reader.cancel().catch(() => {});
        } else {
          if (ev.type === 'error') rec.hadError = true;
          applyStreamEvent(rec, ev);
        }
        if (streamDone) break;
      }
    }
  } catch (err) {
    if (err.name !== 'AbortError') {
      rec.hadError = true;
      rec.curBlock.classList.remove('cursor');
      rec.curBlock.textContent = '继续任务失败：' + err.message;
      showToast(err.message, true);
    } else {
      rec.wasStopped = true;
    }
  } finally {
    if (rec.stopWatchdog) { clearTimeout(rec.stopWatchdog); rec.stopWatchdog = null; }
    rec.aiTs = rec.aiTs || Date.now();
    refreshMsgTime(rec.bubble && rec.bubble.closest('.msg'), rec.aiTs);
    rec.bubble.querySelectorAll('.cursor').forEach(el => el.classList.remove('cursor'));
    inflight.delete(sid);
    rec.stopping = false;
    updateAskBtn();
    if (typeof window.msgQueueOnTurnEnd === 'function') window.msgQueueOnTurnEnd(rec);
    if (typeof window.taskBoardOnTurnEnd === 'function') window.taskBoardOnTurnEnd(rec);
  }
}

window.taskQuestionApplyEvent = taskQuestionApplyEvent;
window.taskQuestionRestore = restoreTaskQuestionFromRun;
window.taskQuestionPending = pendingTaskQuestion;

async function ask(opts) {
  // 队列发送（自动发送/强行插入/编辑后回车）走参数化路径，不读输入框
  const fromQueue = !!(opts && opts.fromQueue);
  // 存在等待确认的问题时，输入框内容作为该问题的自由文本答复，不创建新任务运行
  const waiting = pendingTaskQuestion();
  if (waiting && !fromQueue) {
    const inputEl = document.getElementById('query');
    const answerText = inputEl ? inputEl.value.trim() : '';
    if (inputEl) inputEl.value = '';
    answerTaskQuestion(waiting.runId, {text: answerText});
    return;
  }
  const cur = curInflight();
  if (cur) {
    if (fromQueue) return;
    if (cur.stopping) { showToast('正在停止上一轮，请稍候'); return; }
    // 有进行中问答时按 Enter：消息（含附件与配置快照）进入该会话队列
    if (typeof window.msgQueueEnqueueCurrent === 'function') window.msgQueueEnqueueCurrent();
    return;
  }
  let query, files, docs, refs, mode, webSearch, deepThink;
  if (fromQueue) {
    query = opts.query || '';
    files = (opts.files || []).slice();
    docs = (opts.docs || []).slice();
    refs = (opts.refs || []).slice();
    mode = opts.mode || currentMode;
    webSearch = opts.webSearch === true;
    deepThink = opts.deepThink || 'off';
  } else {
    // 存在解析中的附件时统一拦截所有发送路径（发送按钮点击、回车键、重发等均汇入本函数）
    if (typeof window.hasParsingAttach === 'function' && window.hasParsingAttach()) {
      showToast('附件正在上传解析中，请等待完成或先移除解析中的附件', true);
      return;
    }
    const input = document.getElementById('query');
    query = input.value.trim();
    files = attachedFiles.slice();
    docs = externalDocs.slice();  // [{name,text}]，仅本次请求随上下文发送
    refs = refDocs.slice();       // [{name,orig}]，按名引用此前发送过的文件（不重复传内容）
    // 重发等场景可显式传入当时的配置快照，不读取当前开关，避免被后续改动覆盖
    const ov = opts && opts.options ? opts.options : null;
    mode = ov && ov.mode ? ov.mode : currentMode;
    webSearch = ov ? ov.web_search === true
      : (document.getElementById('webSearchInput')?.checked === true);
    deepThink = ov && ov.deep_think ? ov.deep_think : currentDeepThink;
  }
  // 允许只附文件不输入文字（后端会让模型概括文档内容）
  if (!query && !files.length && !docs.length && !refs.length) return;
  // 发送新消息立即停止当前朗读；同时借这次用户交互解锁自动播放
  if (window.ttsStopAll) window.ttsStopAll();
  if (window.ttsUnlockAudio) window.ttsUnlockAudio();
  // 普通聊天：真正发出下一条消息即视为答复了上一轮提问的选项卡片
  if (!fromQueue) _chatQuestionResolve(_qSid(), '');
  const userTs = Date.now();          // 本轮用户消息发出时刻（毫秒 epoch）
  const thisMid = ++_msgSeq;

  // 外部文件文本入页面级缓存（key 优先，同名多份互不覆盖）：发送后仍可双击气泡卡片查看
  docs.forEach(d => { if (d.text) extTextCache[d.key || d.name] = { text: d.text, size: d.size }; });

  const fileAtts = files.map(n => ({name: n, kind: 'in'}))
    .concat(refs.filter(r => r.orig === 'in').map(r => ({name: r.name, kind: 'ref', orig: 'in'})));
  const docAtts = docs.map(d => ({name: d.name, kind: d.kind || 'ext', key: d.key, size: d.size}))
    .concat(refs.filter(r => r.orig !== 'in').map(r => ({name: r.name, kind: 'ref', orig: r.orig, key: r.key})));

  const input = document.getElementById('query');
  appendMsg('user', query, null, thisMid, fileAtts, docAtts, undefined,
            {mode, web_search: webSearch, deep_think: deepThink}, userTs);
  if (!fromQueue) {
    input.value = '';
    attachedFiles = [];
    externalDocs = [];
    refDocs = [];
    renderAttachedChips();
  }

  // 若无当前会话，尝试兜底选择已有会话；真没有才自动创建一个
  if (!currentSessionId) {
    if (sessions && sessions.length) {
      currentSessionId = sessions[0].id;
    } else {
      try {
        const sr = await fetch('/api/sessions', { method: 'POST' });
        const sj = await sr.json();
        if (sj.ok) currentSessionId = sj.session.id;
      } catch (e) { /* 忽略，走无会话模式 */ }
    }
  }
  const sid = currentSessionId || '__nosession__';

  // 对话历史绑定 msgId，供删除气泡时同步移除
  // 历史里必须写明每个附件的**来源**：用户下一轮用「该文档」间接指代时，模型只看得到历史，
  // 若历史不含来源就分不清它属于知识库/外部拖入/资产库，只能把三套读取与统计工具逐个试一遍。
  const attHint = attSourceHint(fileAtts.concat(docAtts));
  const histContent = query
    ? query + attHint
    : `（用户发送了以下附件：${attSourceList(fileAtts.concat(docAtts))}，请基于其内容作答）`;
  chatHistory.push({mid: thisMid, role: 'user', content: histContent});

  // 本次问答的全部状态收进一条记录、按会话隔离；切换会话不中断流式渲染
  const rec = {
    sid, mid: thisMid, query, histContent,
    ts: userTs,                     // 用户消息时间戳，切换会话重放本轮时复用
    aiTs: userTs,                   // 助手消息时间戳，done/stopped 时更新为完成时刻
    fileAtts: fileAtts,
    docAtts: docAtts,
    hist: chatHistory,             // 该会话的历史数组引用（完成/停止时回写）
    events: [],                    // 已收到的事件缓冲，供切回会话时重放
    abortCtrl: new AbortController(),
    stopped: false, wasStopped: false, stopping: false, hadError: false,
    stopWatchdog: null,            // 停止看门狗定时器（超时强制断流复位）
    pendingInsertId: null,         // 强行插入等待当前轮结束时待发送的队列条目
    turnId: 't' + Date.now().toString(36) + Math.random().toString(36).slice(2, 8),
    taskRunStatus: null,            // 任务运行终态（task_run_status）；direct 为 null
    ansRaw: '', finalAnswer: false,
    streamedText: '',               // 本轮已流出的全部正文 token，手动停止时作为部分输出入库
    compacting: false,              // 本轮是否正在压缩历史对话（队列据此禁用强行插入）
    compactionTimer: null,          // 前端兜底定时器（soft_deadline + 余量）
    bubble: null, curBlock: null,
    imgProg: [],                   // 图像工具进度圈元素，结束/出错/中断时统一清理
    videoProg: [],                 // 视频工具进度行（含轮询定时器），清理规则同图像
  };
  rec.bubble = appendAiBubble(thisMid, userTs);
  // 当前接收 token 的文本块（灰色推理，收到 finalize_answer 后转为黑色回答）
  rec.curBlock = document.createElement('div');
  rec.curBlock.className = 'msg-reasoning cursor';
  rec.bubble.appendChild(rec.curBlock);
  inflight.set(sid, rec);
  updateAskBtn();
  try {
    // 知识库引用按名并入 files（后端读盘注入）；外部/资产引用以 ref 条目传名，
    // 由后端解析内容（ext 带落盘 key，跨启动可从会话临时目录回读）
    const refInNames = refs.filter(r => r.orig === 'in').map(r => r.name);
    const refExtDocs = refs.filter(r => r.orig !== 'in')
      .map(r => ({name: r.name, ref: true, kind: r.orig, key: r.key}));
    const resp = await fetch('/api/ask/stream', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({
        query, mode: mode,
        files: files.concat(refInNames),
        web_search: webSearch,
        // kind 必须透传：asset（含文件夹展开出的子文件）是工作区真实文件，
        // 后端据此给模型 read_file/write_file_content 引导；ext 外部临时附件
        // 则明确告知模型内容已附、禁止再用文件工具查找
        external_docs: docs.flatMap(d => {
          if (d.kind === 'asset-folder') {
            // 文件夹内的图片只传引用（name 为资产相对路径），由工具按路径读取；
            // 文本文件仍传解析后的正文
            return (d.files || []).map(f => {
              const rel = f.path || f.name;
              const isImg = f.type === 'image'
                || (typeof isImageName === 'function' && isImageName(rel));
              const isMedia = f.type === 'media'
                || (typeof isMediaName === 'function' && isMediaName(rel));
              if (isMedia) return {name: rel, ref: true, kind: 'asset'};
              return isImg ? {name: rel, ref: true, kind: 'asset'}
                           : {name: f.name, text: f.md, kind: 'asset'};
            });
          }
          // 音频/视频附件同样只按引用传递路径/key，不发送正文
          if (d.media) {
            return [{name: d.name, ref: true, key: d.key,
              kind: d.kind === 'asset' ? 'asset' : 'ext'}];
          }
          // 图片附件只按引用传递路径/key，不发送正文：后端解析为图像参考条目，
          // 工具调用时再从落盘副本读取，避免把二进制转文本污染上下文
          if (d.image) {
            return [{name: d.name, ref: true, key: d.key,
              kind: d.kind === 'asset' ? 'asset' : 'ext'}];
          }
          return [{name: d.name, text: d.text, key: d.key,
              kind: d.kind === 'asset' ? 'asset' : 'ext'}];
        }).concat(refExtDocs),
        session_id: currentSessionId,
        // 历史携带 mid：后端据此校验「已压缩区间」的 user 消息是否仍完整，
        // 并判定摘要是否失效（缺失即为用户在本地删除了已压缩区间的提问）
        history: rec.hist.map(h => (h.mid != null
          ? {role: h.role, content: h.content, mid: h.mid}
          : {role: h.role, content: h.content})),
        // 附件元信息（仅名称+类型，不含全文），用于会话恢复时重建附件胶囊
        msg_attachments: fileAtts.concat(docAtts),
        deep_think: deepThink,
        approval_mode: currentApprovalMode,
        turn_id: rec.turnId,
        msg_ts: userTs
      }),
      signal: rec.abortCtrl.signal
    });
    if (!resp.ok) {
      let msg = 'HTTP ' + resp.status;
      try {
        const j = await resp.json();
        if (j && j.error) msg = j.error;
      } catch (_) {}
      const err = new Error(msg);
      err.status = resp.status;
      throw err;
    }

    const reader = resp.body.getReader();
    const decoder = new TextDecoder();
    let buffer = '';
    let streamDone = false;  // 收到 done 事件后置 true，用于跳出外层读取循环

    while (!streamDone) {
      try {
        const {done, value} = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, {stream: true});
      } catch (readErr) {
        if (readErr.name === 'AbortError') { rec.wasStopped = true; break; }
        throw readErr;
      }

      let nl;
      while ((nl = buffer.indexOf('\n\n')) >= 0) {
        const raw = buffer.slice(0, nl).trim();
        buffer = buffer.slice(nl + 2);
        if (!raw.startsWith('data:')) continue;
        let ev;
        try { ev = JSON.parse(raw.slice(5).trim()); } catch { continue; }

        rec.events.push(ev);  // 缓冲全部事件，切回会话时重放
        if (ev.type === 'done') {
          streamDone = true;  // 跳出外层读取循环
          if (ev.completion_notify) playCompletionSound(ev.completion_notify);
          rec.aiTs = Date.now();  // 助手消息完成时刻：跨 5 分钟时补时间分隔
          refreshMsgTime(rec.bubble && rec.bubble.closest('.msg'), rec.aiTs);
          if (ev.task_run_id) {
            rec.taskRunStatus = ev.task_run_status || null;
            if (typeof window.taskBoardApplyEvent === 'function') window.taskBoardApplyEvent(ev);
          }
          reader.cancel().catch(() => {});  // 主动关闭流，避免连接长期占用
          // LLM 调用了文件操作工具（含图像生成落盘）时刷新资产树；
          // 仅当该问答属于当前显示的会话才刷新，避免 A 会话的生成结果覆盖 B 会话的资产视图
          if (ev.file_ops && rec.sid === currentSessionId) {
            loadAssetsTree();
            // 工具可能已存档未保存文件（save_asset_file / save_current_edit_file）：
            // 无打开面板时没有轮询，需主动刷新未保存星号（文档树 + 会话列表）
            if (typeof refreshEditorDirty === 'function') refreshEditorDirty(rec.sid);
          }
        } else if (ev.type === 'stopped') {
          // 后端已真正结束本轮（取消生效），据此解除「停止中」
          rec.wasStopped = true;
          streamDone = true;
          reader.cancel().catch(() => {});
        } else {
          if (ev.type === 'error') rec.hadError = true;
          applyStreamEvent(rec, ev);
        }
        if (streamDone) break;  // done 事件后跳出内层事件解析循环
      }
    }
  } catch (err) {
    if (err.name !== 'AbortError') {
      rec.curBlock.classList.remove('cursor');
      rec.curBlock.textContent = '请求失败：' + err.message;
    } else {
      rec.wasStopped = true;
    }
  } finally {
    if (rec.stopWatchdog) { clearTimeout(rec.stopWatchdog); rec.stopWatchdog = null; }
    const stopped = rec.wasStopped || rec.stopped;
    // 停止/中断路径没有 done 事件：同样按结束时刻刷新助手消息时间
    if (stopped) {
      rec.aiTs = rec.aiTs || Date.now();
      refreshMsgTime(rec.bubble && rec.bubble.closest('.msg'), rec.aiTs);
    }
    if (stopped) {
      rec.curBlock.classList.remove('cursor');
      // 手动停止：保留已获取的部分输出（不覆盖原文），末尾补一行灰色提示；
      // 「强行插入」顶替属于主动替换，不显示该提示以免误以为用户手动中止。
      if (!rec.pendingInsertId) appendStoppedNote(rec);
      // 给上一条用户气泡加上「编辑」按钮（仅当该会话正在显示）
      if (rec.sid === currentSessionId) markLastUserEditable();
    }
    // 去掉所有光标与残留进度圈，清理 UI（中断/异常时 tool_result 可能不会到达）
    _stopImageProgress(rec);
    rec.bubble.querySelectorAll('.cursor').forEach(el => el.classList.remove('cursor'));

    // 语音回复：仅正常完成、无错误、仍是当前会话且开关开启时自动朗读本次回答
    if (!stopped && !rec.hadError && rec.finalAnswer && rec.sid === currentSessionId &&
        document.getElementById('ttsReplyInput')?.checked === true && window.ttsSpeakChat) {
      window.ttsSpeakChat(rec.bubble, rec.ansRaw);
    }

    // 普通聊天结构化提问：助手正文用本轮已流出的文本（没有则用问题文本），
    // 选项一并写进历史，下一轮模型才知道刚才问过什么、有哪些候选
    if (!stopped && rec.chatQuestion) {
      const q = rec.chatQuestion;
      const labels = (q.options || []).map(o => o.label).filter(Boolean);
      let content = (rec.ansRaw || '').trim() || q.question || q.title || '';
      if (labels.length) {
        content += (content ? '\n\n' : '') + `（可选：${labels.join(' / ')}）`;
      }
      if (content.trim()) {
        rec.hist.push({mid: rec.mid, role: 'assistant', content: content.trim()});
        const trace = toolTraceSummary(rec.events);
        if (trace) rec.hist.push({role: 'system', content: trace});
      }
    }
    // 只有非「停止」且回答已完整（收到了 finalize_answer）时才保存到该会话的对话历史
    else if (!stopped && rec.finalAnswer && rec.ansRaw.trim()) {
      rec.hist.push({mid: rec.mid, role: 'assistant', content: rec.ansRaw.trim()});
      // 工具轨迹作为独立 system 条目：绝不拼进 assistant 正文，否则模型会照抄成回答格式
      const trace = toolTraceSummary(rec.events);
      if (trace) rec.hist.push({role: 'system', content: trace});
    } else if (stopped) {
      // 手动停止：已获取的部分输出与末尾终止提示一并写入历史，用户随后说「继续」
      // 时模型才知道已经输出到哪里；被强行插入顶替的轮次维持原语义，只保留用户消息。
      if (!rec.pendingInsertId) {
        const partial = (rec.ansRaw || '').trim() || (rec.streamedText || '').trim();
        const content = (partial ? partial + '\n\n' : '') + '输出被手动终止';
        rec.hist.push({mid: rec.mid, role: 'assistant', content});
        const trace = toolTraceSummary(rec.events);
        if (trace) rec.hist.push({role: 'system', content: trace});
      }
    }

    inflight.delete(rec.sid);
    rec.stopping = false;
    rec.compacting = false;
    if (rec.compactionTimer) { clearTimeout(rec.compactionTimer); rec.compactionTimer = null; }
    updateAskBtn();  // 恢复按钮为「发送」状态（若该会话仍在显示）
    input.focus();
    // 队列续发：强行插入优先；普通完成才按序自动发送队首
    if (typeof window.msgQueueOnTurnEnd === 'function') window.msgQueueOnTurnEnd(rec);
    if (typeof window.taskBoardOnTurnEnd === 'function') window.taskBoardOnTurnEnd(rec);
    // 回答完成后刷新会话列表（首条对话后后端已用 LLM 自动命名）
    loadSessions();
  }
}

document.getElementById('query').addEventListener('keydown', e => {
  // Enter 发送，Shift+Enter 换行；输入法组词过程中（isComposing）的回车不触发发送
  if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) {
    e.preventDefault();
    ask();
  }
});
// 右上角握柄自定义调整输入框高度：握柄在顶部，向上拖增高、向下拖变矮
(function setupChatResizer() {
  const grip = document.getElementById('chatResizer');
  const ta = document.getElementById('query');
  grip.addEventListener('pointerdown', e => {
    e.preventDefault();
    const startY = e.clientY;
    const startH = ta.getBoundingClientRect().height;
    const minH = 44;
    const maxH = Math.round(window.innerHeight * 0.5);
    document.body.classList.add('chat-resizing');
    try { grip.setPointerCapture(e.pointerId); } catch (_) {}
    const onMove = ev => {
      // 向上拖（dy<0）增高，向下拖（dy>0）变矮
      const h = Math.min(maxH, Math.max(minH, startH - (ev.clientY - startY)));
      ta.style.height = h + 'px';
    };
    const onUp = () => {
      document.removeEventListener('pointermove', onMove);
      document.removeEventListener('pointerup', onUp);
      document.removeEventListener('pointercancel', onUp);
      document.body.classList.remove('chat-resizing');
      _layoutData.chat_input_height = Math.round(ta.getBoundingClientRect().height);
      saveLayout();
    };
    document.addEventListener('pointermove', onMove);
    document.addEventListener('pointerup', onUp);
    document.addEventListener('pointercancel', onUp);
  });
})();

// ===== 可视化编辑模式（协同模式）=====
// 左侧边栏宽度 ≤ 0（含负值）进入；> 0 立即退出。实现见 specs/可视化编辑模式特性说明.md
// 未保存内容由后端 editor_state（RLock 保护）为权威来源，此处仅保留本地镜像用于即时 UI 提示。

let _visualEditMode = false;
const EDITOR_DEFAULT_WIDTH = 520;      // 编辑面板默认宽度（首次无保存值时使用）
const EDITOR_MIN_WIDTH = 280;          // 最小宽度
const EDITOR_MAIN_MIN = 28;            // 聊天区最小宽度：协作模式编辑面板宽度上限据此推导（窗口 − 资产栏 − 28）；普通/协作模式下聊天区 ≤ 该值时其界面元素整棵隐藏（见 updateChatNarrowHidden）
const EDITOR_POLL_MS = 500;            // pending / 外部变更轮询间隔

// 未保存内容本地镜像：`${sid}::${path}` → 内容
const _dirtyBuffer = new Map();
// 后端下发的未保存集合（轮询权威）：sid → Set(path)；会话列表用 _editorDirtySessions
const _editorDirtyBySid = new Map();
const _editorDirtySessions = new Set();

// 当前各面板打开的资产文件：{sid, relPath}；无则 null（面板迁移据此判断）
let _mainPanelFile = null;
let _editorPanelFile = null;

function _dirtyKey(sid, path) { return `${sid}::${path}`; }

function _localDirtyPaths(sid) {
  const out = new Set();
  const prefix = sid + '::';
  for (const k of _dirtyBuffer.keys()) {
    if (k.startsWith(prefix)) out.add(k.slice(prefix.length));
  }
  return out;
}

// 上报后等待后端轮询确认的时间窗（避免上报在途时星号闪烁）
const DIRTY_ACK_MS = 1200;
// 最近一次上报时间：`${sid}::${path}` → 时间戳
const _dirtyReportedAt = new Map();

// 未保存内容辅助函数（spec §2.3）：本地镜像 + 触发 UI 提示刷新
function markDirty(sid, path, content) {
  if (!sid || !path) return;
  _dirtyBuffer.set(_dirtyKey(sid, path), content);
  _dirtyReportedAt.set(_dirtyKey(sid, path), Date.now());
  _editorDirtySessions.add(sid);
  _scheduleDirtyRender();
}
function clearDirty(sid, path) {
  if (!sid || !path) return;
  _dirtyBuffer.delete(_dirtyKey(sid, path));
  _dirtyReportedAt.delete(_dirtyKey(sid, path));
  // 同步从后端轮询结果集中移除（避免最后一次轮询残留的路径继续渲染红星）
  const set = _editorDirtyBySid.get(sid);
  if (set) { set.delete(path); if (!set.size) _editorDirtyBySid.delete(sid); }
  if (!_localDirtyPaths(sid).size && !_editorDirtyBySid.has(sid)) _editorDirtySessions.delete(sid);
  _scheduleDirtyRender();
}
function hasDirty(sid) { return _editorDirtySessions.has(sid); }

// 文件/目录被删除：清除该范围内所有本地未保存镜像与后端集合缓存
// （后端已同步清除该文件的未保存内存，此处避免本地残留星号/内存泄漏）
function purgeDeletedDirty(sid, path, isDir) {
  if (!sid || !path) return;
  const dir = String(path).replace(/\/+$/, '');
  const within = (p) => p === path || (isDir && (p === dir || p.startsWith(dir + '/')));
  const targets = new Set();
  _localDirtyPaths(sid).forEach(p => { if (within(p)) targets.add(p); });
  const set = _editorDirtyBySid.get(sid);
  if (set) for (const p of [...set]) if (within(p)) targets.add(p);
  targets.forEach(p => clearDirty(sid, p));
}

// 用最新的资产树校正本地未保存状态：不在树中的文件视为已被删除，
// 清除其未保存镜像与集合缓存，避免目录/会话标题残留红色星号（spec §1.9）
function pruneDeletedDirty(sid, tree) {
  if (!sid || !Array.isArray(tree)) return;
  const present = new Set();
  (function walk(nodes, base) {
    for (const n of nodes || []) {
      if (!n || !n.name) continue;
      const p = base ? base + '/' + n.name : n.name;
      if (n.type === 'dir') walk(n.children, p);
      else present.add(p);
    }
  })(tree, '');
  const stale = new Set();
  _localDirtyPaths(sid).forEach(p => { if (!present.has(p)) stale.add(p); });
  const set = _editorDirtyBySid.get(sid);
  if (set) for (const p of [...set]) if (!present.has(p)) stale.add(p);
  stale.forEach(p => clearDirty(sid, p));
}

// 某会话的未保存文件相对路径集合（后端轮询结果 ∪ 本地镜像，供目录树星号使用）
function dirtyPathsOfSession(sid) {
  const merged = new Set(_editorDirtyBySid.get(sid) || []);
  _localDirtyPaths(sid).forEach(p => merged.add(p));
  return merged;
}

let _dirtyRenderTimer = null;
function _scheduleDirtyRender() {
  if (_dirtyRenderTimer) return;
  _dirtyRenderTimer = setTimeout(() => {
    _dirtyRenderTimer = null;
    if (typeof renderAssetsTree === 'function') renderAssetsTree();
    if (typeof renderSessions === 'function') renderSessions();
  }, 30);
}

// 最近一次 editor 轮询得到的未保存状态签名（本会话 dirty_paths ∪ 全局 dirty_sessions）。
// 轮询每 500ms 一次，状态未变时不触发列表重绘：renderSessions/renderAssetsTree 均为
// innerHTML 全量重建，重建会销毁正被 :hover 的节点，导致会话 hover 灰底规律性闪烁。
let _editorDirtySig = '';

// 启动时/刷新会话列表后拉取一次全局未保存会话（会话列表星号）
async function refreshDirtySessions() {
  try {
    const r = await fetch('/api/editor/dirty_sessions');
    const j = await r.json();
    if (j && j.ok && Array.isArray(j.sessions)) {
      j.sessions.forEach(s => _editorDirtySessions.add(s));
      _scheduleDirtyRender();
    }
  } catch (e) { /* 忽略 */ }
}

// ----- 模式切换 -----
function onSidebarWidthChange(width) {
  const wasVisual = _visualEditMode;
  _visualEditMode = (width <= 0);   // 负值同样判为进入（渲染宽度已截断为 0）
  // 折叠态打标：CSS 据此整棵隐藏侧栏（拖拽把手已移到侧栏外）。WebKit 把
  // 宽度挤压到 0 的过程中重绘不彻底，左缘会残留上一帧的会话高亮/文字/滚动
  // 条竖条（拖拽路径实测复现），需整棵下树强制释放渲染层才能清干净。
  document.documentElement.classList.toggle('sb-collapsed', _visualEditMode);
  // 侧栏宽度挤压聊天区：普通/协作模式下均联动判定聊天界面元素显隐
  if (typeof updateChatNarrowHidden === 'function') updateChatNarrowHidden();
  if (!wasVisual && _visualEditMode) enterVisualMode();
  else if (wasVisual && !_visualEditMode) exitVisualMode();
}

// 右侧资产边栏折叠打标：与左侧边栏同理，WebKit 把宽度挤压到 0 的拖拽过程
// 重绘不彻底，右缘会残留上一帧的高亮/文字竖条，折叠态整棵 display:none
// 强制释放渲染层（折叠把手本就位于面板外，不受影响）
function onAssetsWidthChange(width) {
  document.documentElement.classList.toggle('assets-collapsed', width <= 0);
  // 聊天区收窄在最小宽度（chat-narrow-hidden）时，资产栏宽度变化须由编辑面板
  // 同步伸缩吸收，聊天区保持钉在最小宽度不弹开；宽度差量计入 editor_width
  const panel = document.getElementById('editorPanel');
  const qa = document.getElementById('qaView');
  if (panel && !panel.hidden && qa && qa.classList.contains('chat-narrow-hidden')) {
    const w = applyEditorWidth(window.innerWidth - Math.max(0, width) - EDITOR_MAIN_MIN);
    if (typeof _layoutData === 'object' && _layoutData) _layoutData.editor_width = w;
  }
  // 资产栏宽度同样挤压聊天区：协作模式下联动判定聊天界面元素显隐
  if (typeof updateChatNarrowHidden === 'function') updateChatNarrowHidden();
}

async function enterVisualMode() {
  // 进入交互编辑模式：toast 提示
  if (typeof showToast === 'function') {
    showToast('已进入交互编辑模式');
  }
  // 主面板若打开了资产文件 → 迁移到独立编辑面板：先让主面板回到聊天页
  // （_closeAssetPanel 会先 flush 编辑中的未保存内容，随后 open 时经 /api/editor/open 取回），
  // 避免同一文件在主面板与编辑面板同时显示。知识库文件不占 _mainPanelFile，留在主面板不受影响。
  // 必须 await 关闭完成：关闭会通知后端 clear_current，与随后的 open 同属一个会话，
  // 若不等待，close 可能晚于 open 执行而把迁移后的「当前文件」清空。
  if (_mainPanelFile && typeof openAssetDocView === 'function') {
    const f = _mainPanelFile;
    if (typeof _closeAssetPanel === 'function') await _closeAssetPanel('main');
    // preserveHist：同一文件迁移到编辑面板，保留撤销/重做历史
    openAssetDocView(f.relPath, { ctx: 'editor', sid: f.sid, preserveHist: true });
  }
}

function exitVisualMode() {
  // 编辑面板若打开了文件 → 关闭编辑面板，该文件立即替换显示到主面板（未保存内容保持）
  const f = _editorPanelFile;
  if (typeof closeEditorPanel === 'function') closeEditorPanel();
  if (f && typeof openAssetDocView === 'function') {
    openAssetDocView(f.relPath, { ctx: 'main', sid: f.sid, preserveHist: true });
  }
}

// ----- 编辑面板显示/隐藏 -----
// 宽度约束：280 ~ (窗口 − 资产栏 − EDITOR_MAIN_MIN)，给主面板（聊天区）保留至少
// EDITOR_MAIN_MIN（28px）；聊天区 ≤ 该值时其界面元素隐藏
// （原 EDITOR_MAX_RATIO=0.6 在资产栏隐藏时过于保守：会把聊天窗口最小宽度锁在 40%
//   窗口 ≫ 保留值，导致用户无法拖宽编辑面板。去掉后仅靠 EDITOR_MAIN_MIN 兜底更合理）
function _clampEditorWidth(w) {
  const root = document.documentElement;
  const assetsW = parseFloat(getComputedStyle(root).getPropertyValue('--assets-width')) || 0;
  const maxW = window.innerWidth - assetsW - EDITOR_MAIN_MIN;
  return Math.max(EDITOR_MIN_WIDTH, Math.min(w, maxW));
}

// 聊天区宽度 ≤ EDITOR_MAIN_MIN 时给 #qaView 打标 chat-narrow-hidden，CSS 据此
// 整棵隐藏聊天界面元素（消息列表与输入区），宽度恢复后移除打标重新显示；
// 普通/协作模式均生效（普通模式下把手位于聊天区外，仍可拖回恢复）
function updateChatNarrowHidden() {
  const qa = document.getElementById('qaView');
  if (!qa) return;
  // #qaView 在文档浏览/设置页打开时整体隐藏，此时宽度测量为 0：不得按 0 打标，
  // 否则返回聊天页后会残留 chat-narrow-hidden（CSS 整棵隐藏子元素）而显示白板
  if (qa.hidden) { qa.classList.remove('chat-narrow-hidden'); return; }
  qa.classList.toggle('chat-narrow-hidden', qa.getBoundingClientRect().width <= EDITOR_MAIN_MIN);
}
// #qaView 由隐藏恢复显示时按真实宽度复评（文档返回、设置页返回、会话切换等所有入口），
// 隐藏期间的宽度测量无意义，不能据此打标
(function observeQaVisibility() {
  const qa = document.getElementById('qaView');
  if (!qa) return;
  new MutationObserver(() => {
    if (!qa.hidden) updateChatNarrowHidden();
  }).observe(qa, { attributes: true, attributeFilter: ['hidden'] });
})();
// 普通模式下侧栏拖拽、窗口缩放同样改变聊天区宽度，统一复评显隐
// （协作模式的编辑面板/资产栏路径已在各自回调内调用）
window.addEventListener('resize', updateChatNarrowHidden);

// 打开面板时恢复上次拖出的宽度（无保存值用默认 520），不影响普通模式
function _editorInitialWidth() {
  const saved = parseInt(_layoutData.editor_width, 10);
  if (!isNaN(saved) && saved >= EDITOR_MIN_WIDTH) return _clampEditorWidth(saved);
  return _clampEditorWidth(EDITOR_DEFAULT_WIDTH);
}

// 应用编辑面板宽度：夹取合法范围 → 写入 CSS 变量 → 联动聊天区显隐，返回实际宽度。
// 供把手拖拽、双击收窄/恢复、资产栏/窗口尺寸变化时钉住聊天区等场景复用
function applyEditorWidth(w) {
  w = _clampEditorWidth(w);
  document.documentElement.style.setProperty('--editor-width', w + 'px');
  updateChatNarrowHidden();
  return w;
}

function showEditorPanel() {
  const p = document.getElementById('editorPanel');
  if (p) p.hidden = false;
  document.documentElement.style.setProperty('--editor-width', _editorInitialWidth() + 'px');
  updateChatNarrowHidden();
}
function closeEditorPanel() {
  const p = document.getElementById('editorPanel');
  if (p) p.hidden = true;
  document.documentElement.style.setProperty('--editor-width', '0px');
  _editorPanelFile = null;
  updateChatNarrowHidden();
}

// 编辑栏宽度拖拽：把手与左右边栏/聊天框同款，向左拖增宽；拖动中防抖保存，释放立即保存
(function initEditorResizer() {
  const resizer = document.getElementById('editorResizer');
  if (!resizer) return;
  const root = document.documentElement;
  const applyWidth = applyEditorWidth;  // 夹取 + 写 CSS 变量 + 联动聊天区显隐

  let startX = 0, startW = 0;
  let dragMoved = false;      // 本次按下后是否发生过拖拽移动
  let dragMovedAt = 0;        // 最近一次以拖拽收尾（有位移）的时间戳
  function onDown(e) {
    if (e.type === 'mousedown' && e.button !== 0) return;
    startX = (e.touches ? e.touches[0].clientX : e.clientX);
    startW = parseFloat(getComputedStyle(root).getPropertyValue('--editor-width')) || EDITOR_DEFAULT_WIDTH;
    dragMoved = false;
    resizer.classList.add('dragging');
    document.body.classList.add('editor-resizing');
    e.preventDefault();
  }
  function onMove(e) {
    if (!resizer.classList.contains('dragging')) return;
    const clientX = (e.touches ? e.touches[0].clientX : e.clientX);
    if (Math.abs(clientX - startX) > 4) dragMoved = true;
    const w = applyWidth(startW - (clientX - startX));  // 向左拖增宽
    _layoutData.editor_width = w; saveLayout();
  }
  function onUp() {
    if (!resizer.classList.contains('dragging')) return;
    resizer.classList.remove('dragging');
    document.body.classList.remove('editor-resizing');
    if (dragMoved) dragMovedAt = Date.now();
    saveLayoutNow();
  }
  // 双击把手：聊天区宽于最小宽度 → 收窄到最小宽度（编辑面板扩到最宽，并记住当前
  // 编辑宽度）；已是最小宽度 → 恢复上次调整的编辑宽度（无记录用默认宽度）。
  // 拖拽结束后的短时间内忽略浏览器可能补发的 dblclick，避免"拖完自动收窄"
  resizer.addEventListener('dblclick', (e) => {
    if (Date.now() - dragMovedAt < 400) return;
    const cur = parseFloat(getComputedStyle(root).getPropertyValue('--editor-width')) || EDITOR_DEFAULT_WIDTH;
    const qa = document.getElementById('qaView');
    const chatW = qa ? qa.getBoundingClientRect().width : 0;
    let target;
    if (chatW > EDITOR_MAIN_MIN) {
      _layoutData.editor_last_width = Math.round(cur);
      const assetsW = parseFloat(getComputedStyle(root).getPropertyValue('--assets-width')) || 0;
      target = window.innerWidth - assetsW - EDITOR_MAIN_MIN;
    } else {
      const saved = parseInt(_layoutData && _layoutData.editor_last_width, 10);
      target = (!isNaN(saved) && saved >= EDITOR_MIN_WIDTH) ? saved : EDITOR_DEFAULT_WIDTH;
    }
    const w = applyWidth(target);
    _layoutData.editor_width = w;
    saveLayoutNow();
    e.preventDefault();
  });
  resizer.addEventListener('mousedown', onDown);
  document.addEventListener('mousemove', onMove);
  document.addEventListener('mouseup', onUp);
  resizer.addEventListener('touchstart', onDown, { passive: false });
  document.addEventListener('touchmove', onMove, { passive: true });
  document.addEventListener('touchend', onUp);
  // 窗口缩放：聊天区收窄在最小宽度时由编辑面板吸收窗口差量（钉住不弹开）；
  // 否则把编辑栏宽度夹回允许范围（面板隐藏时不动 --editor-width）
  window.addEventListener('resize', () => {
    const panel = document.getElementById('editorPanel');
    if (!panel || panel.hidden) return;
    const qa = document.getElementById('qaView');
    if (qa && qa.classList.contains('chat-narrow-hidden')) {
      const assetsW = parseFloat(getComputedStyle(root).getPropertyValue('--assets-width')) || 0;
      const w = applyWidth(window.innerWidth - assetsW - EDITOR_MAIN_MIN);
      _layoutData.editor_width = w;
      return;
    }
    const cur = parseFloat(getComputedStyle(root).getPropertyValue('--editor-width')) || 0;
    if (cur > 0) applyWidth(cur);
  });
})();

// ----- 资产文件打开/关闭时的轮询生命周期 + 编辑状态上报 -----
let _editorPollTimer = null;
let _editorPollSid = null;

function onAssetOpened(sid, ctx, relPath) {
  if (ctx === 'editor') _editorPanelFile = { sid, relPath };
  else _mainPanelFile = { sid, relPath };
  _editorPollSid = sid;
  if (!_editorPollTimer) {
    _editorPollTimer = setInterval(_editorPollOnce, EDITOR_POLL_MS);
  }
  _editorPollOnce();
}
function onAssetClosed(ctx) {
  if (ctx === 'editor') { _editorPanelFile = null; closeEditorPanel(); }
  else _mainPanelFile = null;
  if (!_mainPanelFile && !_editorPanelFile) {
    _editorPollSid = null;
    if (_editorPollTimer) { clearInterval(_editorPollTimer); _editorPollTimer = null; }
  }
}

// 上报编辑框改动到后端（写内存、标记未保存），供 LLM 工具与轮询共享同一份内容
function reportDirty(sid, path, content) {
  markDirty(sid, path, content);
  try {
    // 记录在途请求：退出前「保存全部」需等待最近一次上报到达后端，
    // 否则 save_all 可能拿到旧内容
    _lastDirtyReportReq = fetch('/api/editor/dirty', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ session_id: sid, path, content })
    }).catch(() => {});
  } catch (e) { /* 忽略 */ }
}
let _lastDirtyReportReq = null;

// 应用一次 poll 的未保存集合（后端为权威 + 本地乐观窗口），并按签名变化重绘
function _applyDirtyPoll(p, sid) {
  // 未保存集合：后端为权威；保留刚上报、后端尚未反映的本地条目（避免星号闪烁）
  const now = Date.now();
  const paths = new Set(p.dirty_paths || []);
  for (const [k, t] of _dirtyReportedAt) {
    if (k.startsWith(sid + '::') && now - t < DIRTY_ACK_MS) paths.add(k.slice(sid.length + 2));
  }
  // 已确认存档的本地镜像清除（如 LLM save_asset_file 后星号还原）
  for (const k of [..._dirtyBuffer.keys()]) {
    if (k.startsWith(sid + '::') && !paths.has(k.slice(sid.length + 2))) {
      _dirtyBuffer.delete(k);
      _dirtyReportedAt.delete(k);
    }
  }
  _editorDirtyBySid.set(sid, paths);
  // 会话级星号：后端全局列表为权威，再叠加本会话本地乐观条目
  _editorDirtySessions.clear();
  (p.dirty_sessions || []).forEach(s => _editorDirtySessions.add(s));
  if (paths.size) _editorDirtySessions.add(sid);
  // 未保存状态签名未变 → 不重绘会话列表/资产树（避免轮询期间全量重建 DOM 造成 hover 闪烁）
  const sig = [...paths].sort().join(',') + '##'
    + (p.dirty_sessions || []).slice().sort().join(',');
  if (sig !== _editorDirtySig) {
    _editorDirtySig = sig;
    _scheduleDirtyRender();
  }
}

async function _editorPollOnce() {
  const sid = _editorPollSid;
  if (!sid) return;
  let p;
  try {
    const r = await fetch('/api/editor/poll?session_id=' + encodeURIComponent(sid));
    p = await r.json();
  } catch (e) { return; }
  if (!p || !p.ok) return;
  _applyDirtyPoll(p, sid);
  // 交 doc-editor 处理 pending（LLM 编辑态写入）与外部变更
  if (typeof applyEditorPoll === 'function') applyEditorPoll(p, sid);
}

// 无打开面板（无轮询）时也刷新未保存星号：LLM 通过工具存档文件后，
// 后端已清未保存标记，但前端本地镜像不会自行消失，需主动拉一次权威状态并强制重绘
// （签名可能与前一次一致，例如上次轮询早于本轮编辑，故此处不依赖签名变化）。
async function refreshEditorDirty(sid) {
  if (!sid) return;
  try {
    const r = await fetch('/api/editor/poll?session_id=' + encodeURIComponent(sid));
    const p = await r.json();
    if (!p || !p.ok) return;
    _applyDirtyPoll(p, sid);
    _scheduleDirtyRender();
  } catch (e) { /* 忽略 */ }
}

// ----- 退出应用时的未保存确认 -----
// 退出前「保存全部」：把所有会话中编辑但未保存的资产文件写盘。
// 可靠性：先把编辑框中可能还在 400ms 防抖内的最新改动立即上报，
// 并等待上报请求到达后端后，再调 save_all 全量存档；后端逐文件同步
// 写盘、全部完成后才返回，前端仅在全部成功时放行退出。
async function _saveAllDirtyAssets() {
  try {
    if (typeof _flushDirtyReport === 'function') _flushDirtyReport();
  } catch (e) { /* 忽略 */ }
  try {
    if (_lastDirtyReportReq) await _lastDirtyReportReq;
  } catch (e) { /* 忽略 */ }
  let res;
  try {
    const r = await fetch('/api/editor/save_all', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}'
    });
    res = await r.json();
  } catch (e) {
    return { ok: false, error: '保存请求失败（网络错误），未退出。可重试或选择其他操作。' };
  }
  if (res && res.ok) return { ok: true };
  const failed = (res && res.failed) || [];
  const names = failed.map(f => f.path).slice(0, 3).join('、');
  return { ok: false, error: '部分文件保存失败' + (names ? `（${names}${failed.length > 3 ? ' 等' : ''}）` : '') + '，未退出。可重试或选择其他操作。' };
}
// pywebview 侧拦截窗口关闭后会调用本函数；用户确认后经原生 confirm_exit 真正退出
window.__onAppCloseRequest = async function () {
  const go = await appConfirm('有资产文件尚未保存，确定要退出吗？未保存的修改将丢失。',
    { okText: '继续退出', danger: true, saveAllText: '保存全部', onSaveAll: _saveAllDirtyAssets });
  if (!go) {
    // 用户取消：通知原生端复位「确认中」状态，下次关闭可再次拦截弹框
    try {
      if (window.pywebview && window.pywebview.api && window.pywebview.api.cancel_exit) {
        await window.pywebview.api.cancel_exit();
      }
    } catch (e) { /* 忽略 */ }
    return;
  }
  // go === true（继续退出）或 'saveAll'（保存全部成功）：放行退出
  try {
    if (window.pywebview && window.pywebview.api && window.pywebview.api.confirm_exit) {
      await window.pywebview.api.confirm_exit();
    }
  } catch (e) { /* 忽略 */ }
};
// 浏览器环境兜底（pywebview 下由 closing 事件拦截）
window.addEventListener('beforeunload', (e) => {
  if (_editorDirtySessions.size && !window.pywebview) {
    e.preventDefault();
    e.returnValue = '';
  }
});

