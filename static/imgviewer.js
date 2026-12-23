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
// ===== 图片查看器：单击回答/文档中的图片或 Mermaid 图浮动查看 =====
// 纯原生实现，零依赖；Pointer Events + transform 同时兼容 WKWebView 与 Windows WebView2。
(function () {
  const MIN_S = 0.1, MAX_S = 8;
  const TOP_RESERVE = 66;   // 顶部悬浮工具条避让高度（平移上边界、初始适应留白）

  // 本地图片地址追加版本参数：资产同名图片或会话临时图片被外部工具替换后，
  // WebView 仍可能按同一 URL 命中内存缓存，导致预览一直显示旧图（重启才恢复）。
  // 打开预览时强制换一个 URL 取新内容；force=false 时尊重文档渲染阶段已带上的版本参数。
  function cacheBustUrl(src, force) {
    const s = String(src || '');
    if (!(s.startsWith('/assets/') || s.startsWith('/api/session_ext_image')
          || s.startsWith('/api/session_ext_media'))) return s;
    if (!force && /[?&]v=/.test(s)) return s;
    const base = s.replace(/([?&])v=[^&]*/g, '$1').replace(/[?&]$/, '');
    return base + (base.indexOf('?') >= 0 ? '&' : '?') + 'v=' + Date.now();
  }

  // ===== 可缩放平移的画幅（图片查看器与视频查看器共用）=====
  // 两层结构：content 负责居中/平移（尺寸固定为固有像素），canvas 负责以自身中心缩放。
  // 视频与图片共用同一套适应窗口、缩放、平移、还原逻辑，保证两个预览窗交互一致。
  // opts:
  //   stage / label          承载舞台与百分比标签
  //   topReserve / padX      顶部工具条避让高度、左右留白
  //   contentClass / canvasClass  样式钩子
  //   captureOnDown          按下即抓取指针（图片）；false 时拖动超过阈值才抓取（视频，
  //                          避免抢走原生播放控件的 pointerup 导致按钮卡住）
  //   canStartDrag           返回 false 时不开始拖拽（视频底部进度条区域）
  //   dblclickZoom           双击切换适配/2 倍（视频为 false，双击留给原生全屏）
  //   onBlankTap             点击画幅外空白处的回调（关闭查看器）
  function createZoomPane(opts) {
    const stage = opts.stage, label = opts.label;
    const reserve = opts.topReserve || 0, padX = opts.padX || 0;
    const state = { content: null, canvas: null, natW: 0, natH: 0, fitScale: 1, scale: 1, tx: 0, ty: 0 };

    function apply() {
      if (!state.content) return;
      // 平移边界约束：内容小于视口时强制居中；大于视口时边缘最多贴到视口边缘，
      // 顶部边缘不得进入悬浮工具条避让区，防止放大后顶部被挡住拖不回来。
      const sw = stage.clientWidth, sh = stage.clientHeight;
      const wx = state.natW * state.scale / 2, wy = state.natH * state.scale / 2;
      const hx = sw / 2, hy = sh / 2;
      const cx = Math.max(0, wx - hx);
      state.tx = Math.max(-cx, Math.min(cx, state.tx));
      // 垂直方向在"工具条避让线以下"的区域内居中（初始/还原时 ty=reserve/2）；
      // 内容超高时顶部最多贴到避让线，极端超高时优先保证顶部不被工具条压住。
      const loTy = reserve - hy + wy;
      const hiTy = hy - wy;
      state.ty = Math.max(Math.min(loTy, hiTy), Math.min(Math.max(loTy, hiTy), state.ty));
      // 外层只做居中和平移（百分比基于固定的固有尺寸，不受缩放影响），内层按中心缩放
      state.content.style.transform = 'translate(-50%,-50%) translate(' + state.tx + 'px,' + state.ty + 'px)';
      state.canvas.style.transform = 'scale(' + state.scale + ')';
      label.textContent = Math.round(state.scale * 100) + '%';
    }

    // 以相对 stage 中心的点 (ax, ay) 为锚点缩放，保证指针处的图像点不动
    function zoomAt(factor, ax, ay) {
      const ns = Math.max(MIN_S, Math.min(MAX_S, state.scale * factor));
      const r = ns / state.scale;
      state.tx = (state.tx - ax) * r + ax;
      state.ty = (state.ty - ay) * r + ay;
      state.scale = ns;
      apply();
    }

    // 初始：适应窗口（contain，且不放大到超过原始尺寸，视频即按真实分辨率显示），
    // 在工具条避让线以下区域居中，并记住初始比例供"还原"使用
    function fitToWindow() {
      const availH = stage.clientHeight - reserve;  // 工具条避让线以下的可用高度
      const sw = stage.clientWidth - padX, sh = availH;
      state.fitScale = Math.max(MIN_S, Math.min(sw / state.natW, sh / state.natH, 1));
      state.scale = state.fitScale;
      state.tx = 0; state.ty = reserve / 2;  // 居中基准下移半个避让高度
      apply();
    }
    // 还原到进入预览时的初始适应比例
    function resetView() {
      if (!state.content) return;
      state.scale = state.fitScale; state.tx = 0; state.ty = reserve / 2;
      apply();
    }

    // 工具条按钮：固定每次增减 10 个百分点（以窗口中心为锚点）
    function zoomByStep(delta) {
      if (!state.content) return;
      const ns = Math.max(MIN_S, Math.min(MAX_S, state.scale + delta));
      if (ns === state.scale) return;
      zoomAt(ns / state.scale, 0, 0);
    }

    // 装载内容：node 被移入缩放层，尺寸取固有像素，随后按适应窗口显示
    function mount(node, natW, natH) {
      unmount();
      state.natW = natW; state.natH = natH;
      state.content = document.createElement('div');
      state.content.className = opts.contentClass;
      state.content.style.width = natW + 'px';
      state.content.style.height = natH + 'px';
      state.canvas = document.createElement('div');
      state.canvas.className = opts.canvasClass;
      state.canvas.style.width = natW + 'px';
      state.canvas.style.height = natH + 'px';
      state.canvas.appendChild(node);
      state.content.appendChild(state.canvas);
      stage.appendChild(state.content);
      fitToWindow();
    }
    function unmount() {
      if (state.content) state.content.remove();
      state.content = null; state.canvas = null;
    }

    // 滚轮缩放（含触控板双指捏合 ctrlKey+wheel）；归一化 deltaMode 兼容 Windows WebView2
    stage.addEventListener('wheel', function (e) {
      if (!state.content) return;
      e.preventDefault();
      let dy = e.deltaY;
      if (e.deltaMode === 1) dy *= 16;            // 按行滚动（Windows 常见）
      else if (e.deltaMode === 2) dy *= stage.clientHeight;  // 按页滚动
      const factor = Math.exp(-dy * 0.0015);
      const r = stage.getBoundingClientRect();
      zoomAt(factor, e.clientX - (r.left + r.width / 2), e.clientY - (r.top + r.height / 2));
    }, { passive: false });

    // 拖拽平移（Pointer Events：鼠标/触控板/触屏统一）
    let drag = null;
    function tryCapture(id) {
      try { stage.setPointerCapture(id); } catch (_) {}
    }
    stage.addEventListener('pointerdown', function (e) {
      if (!state.content) return;
      if (e.pointerType === 'mouse' && e.button !== 0) return;
      if (opts.canStartDrag && !opts.canStartDrag(e)) return;
      drag = { x: e.clientX, y: e.clientY, moved: false, captured: false, id: e.pointerId };
      if (opts.captureOnDown) { drag.captured = true; tryCapture(e.pointerId); }
      state.content.classList.add('dragging');
    });
    stage.addEventListener('pointermove', function (e) {
      if (!drag || e.pointerId !== drag.id) return;
      const dx = e.clientX - drag.x, dy = e.clientY - drag.y;
      if (Math.abs(dx) + Math.abs(dy) > 3) {
        drag.moved = true;
        if (!drag.captured) { drag.captured = true; tryCapture(e.pointerId); }
      }
      state.tx += dx; state.ty += dy;
      drag.x = e.clientX; drag.y = e.clientY;
      apply();
    });
    function endDrag(e) {
      if (!drag) return;
      const moved = drag.moved;
      drag = null;
      if (state.content) state.content.classList.remove('dragging');
      if (e) { try { stage.releasePointerCapture(e.pointerId); } catch (_) {} }
      // 未拖动且点在画幅外的空白处 → 关闭查看器
      if (!moved && e && e.target === stage && opts.onBlankTap) opts.onBlankTap();
    }
    stage.addEventListener('pointerup', endDrag);
    stage.addEventListener('pointercancel', endDrag);

    // 查看器内双击：初始适应比例 ↔ 放大 2 倍 快速切换
    if (opts.dblclickZoom !== false) {
      stage.addEventListener('dblclick', function () {
        if (!state.content) return;
        if (Math.abs(state.scale - state.fitScale) < 0.001) zoomAt((state.fitScale * 2) / state.scale, 0, 0);
        else resetView();
      });
    }

    return {
      state: state,
      mount: mount,
      unmount: unmount,
      fitToWindow: fitToWindow,
      resetView: resetView,
      zoomByStep: zoomByStep
    };
  }

  // ===== 图片查看器 =====
  const viewer = document.getElementById('imgViewer');
  const stage = document.getElementById('ivStage');
  const ivPane = createZoomPane({
    stage: stage,
    label: document.getElementById('ivZoomLabel'),
    topReserve: TOP_RESERVE,
    padX: 48,
    contentClass: 'iv-content',
    canvasClass: 'iv-canvas',
    captureOnDown: true,
    onBlankTap: function () { closeViewer(); }
  });

  function closeViewer() {
    viewer.classList.remove('open');
    ivPane.unmount();
    document.body.style.overflow = '';
  }

  // 取 SVG 的固有尺寸：优先 viewBox，其次 width/height 属性，最后退回当前显示尺寸
  function svgNaturalSize(svg) {
    const vb = svg.viewBox && svg.viewBox.baseVal && svg.viewBox.baseVal.width ? svg.viewBox.baseVal : null;
    if (vb) return [vb.width, vb.height];
    const wa = svg.getAttribute('width'), ha = svg.getAttribute('height');
    const pw = wa && wa.indexOf('%') < 0 ? parseFloat(wa) : 0;
    const ph = ha && ha.indexOf('%') < 0 ? parseFloat(ha) : 0;
    if (pw > 0 && ph > 0) return [pw, ph];
    const r = svg.getBoundingClientRect();
    return [r.width || 800, r.height || 600];
  }

  function openViewer(el) {
    let node, natW, natH;
    if (el.tagName === 'IMG') {
      const w = el.naturalWidth, h = el.naturalHeight;
      if (!w || !h) return;  // 图片尚未加载完成
      natW = w; natH = h;
      node = new Image();
      // 离屏 probe（openImageViewer）已带一次性版本参数，避免重复取图
      node.src = cacheBustUrl(el.currentSrc || el.src,
        !(el.dataset && el.dataset.busted === '1'));
      node.alt = el.alt || '';
      node.draggable = false;
    } else {  // SVG（Mermaid 图表）：克隆节点，矢量缩放不糊
      const sz = svgNaturalSize(el);
      natW = sz[0]; natH = sz[1];
      node = el.cloneNode(true);
      node.style.maxWidth = 'none';
      node.style.maxHeight = 'none';
      node.removeAttribute('width');
      node.removeAttribute('height');
    }
    document.body.style.overflow = 'hidden';
    viewer.classList.add('open');   // 先显示再量尺寸，否则 clientWidth 为 0 导致初始比例错误
    ivPane.mount(node, natW, natH);
  }

  // 单击事件委托：覆盖流式渲染与历史恢复后动态出现的图片，无需逐元素绑定。
  // 记录按下/抬起的位移，避免在 Mermaid 容器里横向拖动滚动条后误触预览。
  let downInfo = null;
  document.addEventListener('pointerdown', function (e) {
    downInfo = { x: e.clientX, y: e.clientY };
  }, true);
  document.addEventListener('click', function (e) {
    const t = e.target;
    if (!t || !t.closest) return;
    const pic = t.closest('img, svg');
    if (!pic || pic.closest('.iv-stage')) return;
    // 按钮/链接内的图标（编辑工具条、预览按钮等）是 UI 控件，不触发图片查看
    if (pic.closest('button, a')) return;
    // 仅聊天回答、文档查看气泡、文档内容页（主面板/编辑面板/日志面板）中的图片可放大（排除侧栏 logo 等 UI 图标）
    if (!pic.closest('.msg-answer, .msg-doc, .doc-view, .msg-images')) return;
    if (downInfo) {
      const moved = Math.hypot(e.clientX - downInfo.x, e.clientY - downInfo.y);
      downInfo = null;
      if (moved > 6) return;  // 拖动滚动/选择文本后松开，不打开
    }
    openViewer(pic);
  });

  document.getElementById('ivZoomIn').addEventListener('click', function () { ivPane.zoomByStep(0.1); });
  document.getElementById('ivZoomOut').addEventListener('click', function () { ivPane.zoomByStep(-0.1); });
  document.getElementById('ivActual').addEventListener('click', ivPane.resetView);
  document.getElementById('ivClose').addEventListener('click', closeViewer);

  // Esc 关闭
  document.addEventListener('keydown', function (e) {
    if (e.key === 'Escape' && viewer.classList.contains('open')) closeViewer();
  });

  // 供其它模块按 URL 打开预览（附件 chip、资产树图片、生成图片卡片）：
  // 先离屏加载拿到固有尺寸，再复用同一套缩放/平移/Esc 逻辑
  window.openImageViewer = function (src, alt) {
    if (!src) return;
    const probe = new Image();
    probe.onload = function () { openViewer(probe); };
    probe.onerror = function () {};
    probe.alt = alt || '';
    probe.dataset.busted = '1';
    probe.src = cacheBustUrl(src, true);
  };

  // ===== 音频/视频播放遮罩（聊天附件与资产列表双击共用） =====
  // kind 由文件名后缀判定；src 必须支持 Range（播放器拖动/按需加载）。
  const mediaViewer = document.getElementById('mediaViewer');
  const mvStage = document.getElementById('mvStage');
  const mvTitle = document.getElementById('mvTitle');
  const mvDownload = document.getElementById('mvDownload');
  const mvZoom = document.getElementById('mvZoom');
  // 视频按真实分辨率显示（适应窗口且不超过 1:1），并提供与图片预览一致的放大/缩小/还原
  const mvPane = createZoomPane({
    stage: mvStage,
    label: document.getElementById('mvZoomLabel'),
    topReserve: TOP_RESERVE,
    padX: 48,
    contentClass: 'mv-content',
    canvasClass: 'mv-canvas',
    captureOnDown: false,
    // 视频底部是原生播放控件（进度条/音量/播放键），在那里按下时不接管拖拽，
    // 保证进度条拖动与按钮点击不被平移手势吞掉
    canStartDrag: function (e) {
      const v = mvStage.querySelector('.mv-video');
      if (!v || e.target !== v) return true;
      const r = v.getBoundingClientRect();
      const bar = Math.min(r.height * 0.6, 60 * (mvPane.state.scale || 1));
      return (e.clientY - r.top) < (r.height - bar);
    },
    dblclickZoom: false,   // 视频双击保留原生全屏
    onBlankTap: function () { closeMediaViewer(); }
  });

  function closeMediaViewer() {
    if (!mediaViewer.classList.contains('open')) return;
    mediaViewer.classList.remove('open');
    mvPane.unmount();
    mvStage.innerHTML = '';   // 停止播放并释放解码资源
    mvDownload.removeAttribute('href');
    document.body.style.overflow = '';
  }

  window.openMediaViewer = function (src, name, downloadUrl) {
    if (!src) return;
    closeMediaViewer();
    const isAudio = /\.(mp3|wav|m4a|aac)$/i.test(name || '');
    const node = document.createElement(isAudio ? 'audio' : 'video');
    node.controls = true;
    node.autoplay = true;
    node.preload = 'metadata';
    // 版本参数防旧缓存：资产/临时媒体同名覆盖后，换 URL 取新文件
    node.src = cacheBustUrl(src, true);
    if (!isAudio) node.playsInline = true;
    node.className = isAudio ? 'mv-audio' : 'mv-video';
    mvZoom.hidden = isAudio;   // 音轨没有画幅，不显示缩放按钮
    mvStage.appendChild(node);
    if (!isAudio) {
      // 拿到真实分辨率后按固有像素装进缩放层：480P/720P/1080P 各按自身画幅显示，
      // 不再被固定尺寸的播放框拉伸，也就不会因放大失去画质判断依据
      node.addEventListener('loadedmetadata', function onMeta() {
        node.removeEventListener('loadedmetadata', onMeta);
        if (!node.isConnected) return;  // 元信息到达前已关闭/换片，不再装载
        if (!node.videoWidth || !node.videoHeight) return;  // 分辨率未知时保持原样播放
        mvPane.mount(node, node.videoWidth, node.videoHeight);
      });
    }
    mvTitle.textContent = name || '';
    mvDownload.href = '#';
    mvDownload.removeAttribute('download');
    mvDownload.onclick = function (e) {
      e.preventDefault();
      if (typeof window.downloadMediaUrl === 'function') {
        window.downloadMediaUrl(downloadUrl || src, (name || '').split('/').pop() || '');
      }
    };
    document.body.style.overflow = 'hidden';
    mediaViewer.classList.add('open');
  };

  document.getElementById('mvZoomIn').addEventListener('click', function () { mvPane.zoomByStep(0.1); });
  document.getElementById('mvZoomOut').addEventListener('click', function () { mvPane.zoomByStep(-0.1); });
  document.getElementById('mvActual').addEventListener('click', function () { mvPane.resetView(); });
  document.getElementById('mvClose').addEventListener('click', closeMediaViewer);
  mediaViewer.addEventListener('click', function (e) {
    if (e.target === mediaViewer || e.target === mvStage) closeMediaViewer();
  });
  document.addEventListener('keydown', function (e) {
    if (e.key === 'Escape' && mediaViewer.classList.contains('open')) closeMediaViewer();
  });
})();
