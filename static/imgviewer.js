// ===== 图片查看器：单击回答/文档中的图片或 Mermaid 图浮动查看 =====
// 纯原生实现，零依赖；Pointer Events + transform 同时兼容 WKWebView 与 Windows WebView2。
(function () {
  const viewer = document.getElementById('imgViewer');
  const stage = document.getElementById('ivStage');
  const zoomLabel = document.getElementById('ivZoomLabel');
  const MIN_S = 0.1, MAX_S = 8;
  const TOP_RESERVE = 66;   // 顶部悬浮工具条避让高度（平移上边界、初始适应留白）
  let content = null;      // .iv-content 定位层（居中 + 平移）
  let canvas = null;       // .iv-canvas 缩放层（以自身中心为原点缩放）
  let natW = 0, natH = 0;  // 内容固有像素尺寸
  let fitScale = 1;        // 打开时适应窗口的初始比例（"还原"目标）
  let scale = 1, tx = 0, ty = 0;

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

  function applyTransform() {
    if (!content) return;
    // 平移边界约束：图片小于视口时强制居中；大于视口时边缘最多贴到视口边缘，
    // 顶部边缘不得进入悬浮工具条避让区，防止放大后顶部被挡住拖不回来。
    const sw = stage.clientWidth, sh = stage.clientHeight;
    const wx = natW * scale / 2, wy = natH * scale / 2;
    const hx = sw / 2, hy = sh / 2;
    const cx = Math.max(0, wx - hx);
    tx = Math.max(-cx, Math.min(cx, tx));
    // 垂直方向在"工具条避让线以下"的区域内居中（初始/还原时 ty=TOP_RESERVE/2）；
    // 图超高时顶部最多贴到避让线，极端超高时优先保证顶部不被工具条压住。
    const loTy = TOP_RESERVE - hy + wy;
    const hiTy = hy - wy;
    ty = Math.max(Math.min(loTy, hiTy), Math.min(Math.max(loTy, hiTy), ty));
    // 外层只做居中和平移（百分比基于固定的固有尺寸，不受缩放影响），内层按中心缩放
    content.style.transform = 'translate(-50%,-50%) translate(' + tx + 'px,' + ty + 'px)';
    canvas.style.transform = 'scale(' + scale + ')';
    zoomLabel.textContent = Math.round(scale * 100) + '%';
  }

  // 以相对 stage 中心的点 (ax, ay) 为锚点缩放，保证指针处的图像点不动
  function zoomAt(factor, ax, ay) {
    const ns = Math.max(MIN_S, Math.min(MAX_S, scale * factor));
    const r = ns / scale;
    tx = (tx - ax) * r + ax;
    ty = (ty - ay) * r + ay;
    scale = ns;
    applyTransform();
  }

  // 初始：适应窗口（contain，且不放大到超过原始尺寸），在工具条避让线以下区域居中，
  // 并记住初始比例供"还原"使用
  function fitToWindow() {
    const padX = 48;
    const availH = stage.clientHeight - TOP_RESERVE;  // 工具条避让线以下的可用高度
    const sw = stage.clientWidth - padX, sh = availH;
    fitScale = Math.max(MIN_S, Math.min(sw / natW, sh / natH, 1));
    scale = fitScale;
    tx = 0; ty = TOP_RESERVE / 2;  // 居中基准下移半个避让高度
    applyTransform();
  }
  // 还原到进入预览时的初始适应比例
  function resetView() { scale = fitScale; tx = 0; ty = TOP_RESERVE / 2; applyTransform(); }

  function closeViewer() {
    viewer.classList.remove('open');
    if (content) { content.remove(); content = null; canvas = null; }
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
    let node;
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
    if (content) content.remove();
    // 两层结构：content 负责居中/平移（尺寸固定为固有像素），canvas 负责以自身中心缩放
    content = document.createElement('div');
    content.className = 'iv-content';
    content.style.width = natW + 'px';
    content.style.height = natH + 'px';
    canvas = document.createElement('div');
    canvas.className = 'iv-canvas';
    canvas.style.width = natW + 'px';
    canvas.style.height = natH + 'px';
    canvas.appendChild(node);
    content.appendChild(canvas);
    stage.appendChild(content);
    document.body.style.overflow = 'hidden';
    viewer.classList.add('open');
    fitToWindow();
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

  // 工具条按钮：固定每次增减 10 个百分点（以窗口中心为锚点）
  function zoomByStep(delta) {
    const ns = Math.max(MIN_S, Math.min(MAX_S, scale + delta));
    if (ns === scale) return;
    zoomAt(ns / scale, 0, 0);
  }
  document.getElementById('ivZoomIn').addEventListener('click', function () { zoomByStep(0.1); });
  document.getElementById('ivZoomOut').addEventListener('click', function () { zoomByStep(-0.1); });
  document.getElementById('ivActual').addEventListener('click', resetView);
  document.getElementById('ivClose').addEventListener('click', closeViewer);

  // 滚轮缩放（含触控板双指捏合 ctrlKey+wheel）；归一化 deltaMode 兼容 Windows WebView2
  stage.addEventListener('wheel', function (e) {
    if (!content) return;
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
  stage.addEventListener('pointerdown', function (e) {
    if (!content) return;
    if (e.pointerType === 'mouse' && e.button !== 0) return;
    drag = { x: e.clientX, y: e.clientY, moved: false, id: e.pointerId };
    try { stage.setPointerCapture(e.pointerId); } catch (_) {}
    content.classList.add('dragging');
  });
  stage.addEventListener('pointermove', function (e) {
    if (!drag || e.pointerId !== drag.id) return;
    const dx = e.clientX - drag.x, dy = e.clientY - drag.y;
    if (Math.abs(dx) + Math.abs(dy) > 3) drag.moved = true;
    tx += dx; ty += dy;
    drag.x = e.clientX; drag.y = e.clientY;
    applyTransform();
  });
  function endDrag(e) {
    if (!drag) return;
    const moved = drag.moved;
    drag = null;
    if (content) content.classList.remove('dragging');
    try { stage.releasePointerCapture(e.pointerId); } catch (_) {}
    // 未拖动且点在图片外的空白处 → 关闭查看器
    if (!moved && e && e.target === stage) closeViewer();
  }
  stage.addEventListener('pointerup', endDrag);
  stage.addEventListener('pointercancel', endDrag);

  // 查看器内双击：初始适应比例 ↔ 放大 2 倍 快速切换
  stage.addEventListener('dblclick', function () {
    if (!content) return;
    if (Math.abs(scale - fitScale) < 0.001) zoomAt((fitScale * 2) / scale, 0, 0);
    else resetView();
  });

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

  function closeMediaViewer() {
    if (!mediaViewer.classList.contains('open')) return;
    mediaViewer.classList.remove('open');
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
    mvStage.appendChild(node);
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

  document.getElementById('mvClose').addEventListener('click', closeMediaViewer);
  mediaViewer.addEventListener('click', function (e) {
    if (e.target === mediaViewer || e.target === mvStage) closeMediaViewer();
  });
  document.addEventListener('keydown', function (e) {
    if (e.key === 'Escape' && mediaViewer.classList.contains('open')) closeMediaViewer();
  });
})();
