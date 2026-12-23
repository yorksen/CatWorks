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
// ===== 侧边栏宽度拖拽 =====
(function initSidebarResize() {
  const MIN_W = 0;      // 允许收到 0（与右侧资产栏一致）
  const MAX_RATIO = 0.7;   // 最多占屏幕 70%
  const DEFAULT_W = 280;   // 折叠后双击还原的兜底宽度
  const CHAT_MIN_W = 28;   // 普通模式聊天区最小宽度（与协作模式 EDITOR_MAIN_MIN 一致）
  const root = document.documentElement;
  const resizer = document.getElementById('sbResizer');
  if (!resizer) return;

  function applyWidth(w) {
    // 上限同时受资产栏宽度约束：窗口 − 资产栏 − 聊天区最小宽度，
    // 保证普通模式下聊天区 ≥ 28px，左右把手不会重合卡死
    const assetsW = parseFloat(getComputedStyle(root).getPropertyValue('--assets-width')) || 0;
    const maxW = Math.min(Math.floor(window.innerWidth * MAX_RATIO), window.innerWidth - assetsW - CHAT_MIN_W);
    w = Math.max(MIN_W, Math.min(w, maxW));
    root.style.setProperty('--sidebar-width', w + 'px');
    // 宽度 ≤ 0 进入可视化编辑模式，> 0 退出（见 app-core.js onSidebarWidthChange）
    if (typeof onSidebarWidthChange === 'function') onSidebarWidthChange(w);
    return w;
  }

  function currentWidth() {
    const v = parseFloat(getComputedStyle(root).getPropertyValue('--sidebar-width'));
    return isNaN(v) ? DEFAULT_W : v;
  }
  // 上一次非 0 宽度：优先用持久化值（折叠状态下重启 App 也能还原），否则兜底默认值
  function lastNonZeroWidth() {
    const saved = parseInt(_layoutData && _layoutData.sidebar_last_width, 10);
    return (!isNaN(saved) && saved > 0) ? saved : DEFAULT_W;
  }

  // 恢复由 applyLayout() 统一处理

  let startX = 0, startW = 0;
  let dragMoved = false;      // 本次按下后是否发生过拖拽移动
  let dragMovedAt = 0;        // 最近一次以拖拽收尾（有位移）的时间戳
  function onDown(e) {
    // 移动端忽略
    if (e.type === 'mousedown' && e.button !== 0) return;
    startX = (e.touches ? e.touches[0].clientX : e.clientX);
    // 注意：宽度允许为 0（折叠/协作模式），不能用 `|| 280`，否则 0 被当假值
    // 回退成 280，从 0 开始拖动会瞬间跳到 280+，失去平滑跟随效果
    startW = currentWidth();
    dragMoved = false;
    resizer.classList.add('dragging');
    document.body.classList.add('resizing');
    e.preventDefault();
  }
  function onMove(e) {
    if (!resizer.classList.contains('dragging')) return;
    const clientX = (e.touches ? e.touches[0].clientX : e.clientX);
    if (Math.abs(clientX - startX) > 4) dragMoved = true;
    const w = applyWidth(startW + (clientX - startX));
    _layoutData.sidebar_width = w; saveLayout();
  }
  function onUp() {
    if (!resizer.classList.contains('dragging')) return;
    resizer.classList.remove('dragging');
    document.body.classList.remove('resizing');
    if (dragMoved) {
      dragMovedAt = Date.now();
      // 拖拽结束时宽度 > 0：记住，供下次双击折叠后还原
      const w = currentWidth();
      if (w > 0) _layoutData.sidebar_last_width = Math.round(w);
    }
    saveLayoutNow();
  }
  // 双击把手：当前宽度 > 0 → 折叠为 0（并记住当前宽度）；已折叠 → 还原为上一次宽度。
  // 拖拽结束后的短时间内忽略浏览器可能补发的 dblclick，避免"拖完自动折叠"
  resizer.addEventListener('dblclick', (e) => {
    if (Date.now() - dragMovedAt < 400) return;
    const cur = currentWidth();
    let target;
    if (cur > 0) {
      _layoutData.sidebar_last_width = Math.round(cur);
      target = 0;
    } else {
      target = lastNonZeroWidth();
    }
    const w = applyWidth(target);
    _layoutData.sidebar_width = w;
    saveLayoutNow();
    e.preventDefault();
  });
  resizer.addEventListener('mousedown', onDown);
  document.addEventListener('mousemove', onMove);
  document.addEventListener('mouseup', onUp);
  resizer.addEventListener('touchstart', onDown, { passive: true });
  document.addEventListener('touchmove', onMove, { passive: true });
  document.addEventListener('touchend', onUp);

  // 窗口缩放时把当前宽度夹到允许范围（0 折叠态保持 0，不回退默认值）
  window.addEventListener('resize', () => {
    applyWidth(currentWidth());
  });
})();
