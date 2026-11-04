// ===== Windows 滚动条自动隐藏 =====
// html.is-win（index.html 打标）下，CSS 把滚动条滑块默认设为透明；此处滚动时给容器
// 加 .is-scrolling 显示滑块，停止滚动 700ms 后移除。捕获阶段监听 document 即可覆盖
// 所有现有与动态生成的滚动容器（scroll 事件不冒泡，但捕获阶段能截获）。
// macOS WKWebView 原生覆盖式滚动条自带隐藏，不启用此逻辑。
if (document.documentElement.classList.contains('is-win')) {
  document.addEventListener('scroll', function (e) {
    const el = e.target;
    if (!el || el === document || !el.classList) return;
    el.classList.add('is-scrolling');
    clearTimeout(el._sbHideTimer);
    el._sbHideTimer = setTimeout(function () { el.classList.remove('is-scrolling'); }, 700);
  }, true);
}

// ===== zoom 下的弹出菜单坐标换算 =====
// body 设置 zoom 后，fixed 定位菜单的 left/top 会被再放大 zoom 倍渲染，而鼠标 clientX/clientY
// 是视觉坐标，直接赋值会导致菜单偏离鼠标。不同引擎 getBoundingClientRect 是否含 zoom 不一致，
// 用探针元素自校准（k = gBCR 单位 / css 像素），保证任何字号下菜单都出现在鼠标/锚点附近。
let _menuProbe = { z: 0, k: 1 };
window.menuZoomK = function () {
  const z = parseFloat(document.body.style.zoom) || 1;
  if (z === 1) return 1;
  if (_menuProbe.z === z) return _menuProbe.k;
  const d = document.createElement('div');
  d.style.cssText = 'position:fixed;left:100px;top:100px;visibility:hidden;pointer-events:none;';
  document.body.appendChild(d);
  const left = d.getBoundingClientRect().left;
  document.body.removeChild(d);
  const k = left > 0 ? left / 100 : 1;
  _menuProbe = { z: z, k: k };
  return k;
};
// 鼠标事件坐标（视觉坐标）→ 菜单 fixed 定位坐标
window.menuPosFromMouse = function (x, y) {
  const z = parseFloat(document.body.style.zoom) || 1;
  if (z === 1) return { x: x, y: y };
  return { x: x / z, y: y / z };
};
// getBoundingClientRect 坐标（锚点元素）→ 菜单 fixed 定位坐标
window.menuPosFromRect = function (x, y) {
  const z = parseFloat(document.body.style.zoom) || 1;
  if (z === 1) return { x: x, y: y };
  const k = window.menuZoomK();
  return { x: x / k, y: y / k };
};

window.addEventListener('DOMContentLoaded', function () {
  // ===== 资产右键菜单：按平台切换 reveal 菜单项文案 =====
  if (document.documentElement.classList.contains('is-win')) {
    const revealBtn = document.getElementById('ctxRevealInFinder');
    if (revealBtn) revealBtn.textContent = '📁 在资源管理器中显示';
  }

  // ===== 文字右键菜单：替换 macOS WKWebView 原生"服务"菜单 =====
  const textMenu = document.getElementById('textCtxMenu');
  let _textCtxTarget = null;

  function _isEditable(el) {
    return el && (el.tagName === 'TEXTAREA' || el.tagName === 'INPUT' || el.isContentEditable);
  }
  function _hasSelection(el) {
    if (el && (el.tagName === 'TEXTAREA' || el.tagName === 'INPUT'))
      return el.selectionStart !== el.selectionEnd;
    return window.getSelection().toString().length > 0;
  }

  document.addEventListener('contextmenu', e => {
    if (e.defaultPrevented) return;  // 资产列表等已自行处理
    const el = e.target;
    const editable = _isEditable(el);
    const hasSel = _hasSelection(el);
    if (!editable && !hasSel) { e.preventDefault(); return; }  // 无文字操作场景：静默阻止原生菜单
    e.preventDefault();
    _textCtxTarget = el;
    // 可编辑时显示全部菜单项；不可编辑时只显示拷贝+全选
    textMenu.querySelector('[data-action="cut"]').style.display = editable ? '' : 'none';
    textMenu.querySelector('[data-action="paste"]').style.display = editable ? '' : 'none';
    textMenu.querySelector('[data-action="delete"]').style.display = editable ? '' : 'none';
    // 有选中时启用拷贝/剪切/删除，无选中时禁用
    textMenu.querySelector('[data-action="cut"]').disabled = !hasSel;
    textMenu.querySelector('[data-action="copy"]').disabled = !hasSel;
    textMenu.querySelector('[data-action="delete"]').disabled = !hasSel;
    // 分割线：不可编辑时（仅拷贝+全选）隐藏，否则显示
    textMenu.querySelector('.ctx-sep').style.display = (editable) ? '' : 'none';
    const mp = window.menuPosFromMouse(e.clientX, e.clientY);
    textMenu.style.left = mp.x + 'px';
    textMenu.style.top = mp.y + 'px';
    textMenu.classList.add('show');
  });

  document.addEventListener('click', e => {
    if (!textMenu.contains(e.target)) textMenu.classList.remove('show');
  });

  textMenu.querySelectorAll('button').forEach(btn => {
    btn.addEventListener('click', async () => {
      const action = btn.dataset.action;
      const el = _textCtxTarget;
      textMenu.classList.remove('show');
      if (!el) return;
      // textarea/input 的选区不在 window.getSelection() 中，需从元素直接取
      const isTI = el.tagName === 'TEXTAREA' || el.tagName === 'INPUT';
      const getSelText = () => isTI
        ? el.value.substring(el.selectionStart, el.selectionEnd)
        : window.getSelection().toString();
      async function copyToClipboard(text) {
        if (navigator.clipboard && navigator.clipboard.writeText) {
          try { await navigator.clipboard.writeText(text); return; } catch {}
        }
        // 回退：将选区设为 text 后用 execCommand
        const ta = document.createElement('textarea');
        ta.value = text; ta.style.position = 'fixed'; ta.style.opacity = '0';
        document.body.appendChild(ta); ta.select();
        try { document.execCommand('copy'); } catch {}
        document.body.removeChild(ta);
      }
      if (action === 'copy') {
        const t = getSelText(); if (t) await copyToClipboard(t);
      } else if (action === 'cut') {
        const t = getSelText();
        if (t) { await copyToClipboard(t); }
        if (isTI) {
          const s = el.selectionStart, e2 = el.selectionEnd;
          if (s !== e2) {
            el.value = el.value.slice(0, s) + el.value.slice(e2);
            el.selectionStart = el.selectionEnd = s;
            el.dispatchEvent(new Event('input'));
          }
        } else { document.execCommand('delete'); }
      } else if (action === 'paste') {
        let text = '';
        if (navigator.clipboard && navigator.clipboard.readText) {
          try { text = await navigator.clipboard.readText(); } catch {}
        }
        if (text && isTI) {
          const s = el.selectionStart, e2 = el.selectionEnd;
          el.value = el.value.slice(0, s) + text + el.value.slice(e2);
          el.selectionStart = el.selectionEnd = s + text.length;
          el.dispatchEvent(new Event('input'));
        } else if (text && el.isContentEditable) {
          document.execCommand('insertText', false, text);
        }
      } else if (action === 'delete') {
        if (isTI) {
          const s = el.selectionStart, e2 = el.selectionEnd;
          if (s !== e2) {
            el.value = el.value.slice(0, s) + el.value.slice(e2);
            el.selectionStart = el.selectionEnd = s;
            el.dispatchEvent(new Event('input'));
          }
        } else { document.execCommand('delete'); }
      } else if (action === 'selectAll') {
        if (isTI) el.select();
        else document.execCommand('selectAll');
      }
    });
  });

  if (window.mermaid) {
    // htmlLabels:false：类图标签用纯 SVG <text> 而非 foreignObject(HTML)。
    // WKWebView 对 foreignObject 内 HTML 的尺寸测量与实际渲染不一致，
    // 会导致节点框算小、文字被裁切（中文标签丢字、方法行贴底）。
    // classDiagram 复用 flowchart 渲染器，故在 flowchart 配置下关闭。
    mermaid.initialize({
      startOnLoad: false,
      theme: 'default',
      securityLevel: 'loose',
      flowchart: { htmlLabels: false },
      themeVariables: {
        fontFamily: '-apple-system, "PingFang SC", "Helvetica Neue", Arial, sans-serif'
      }
    });
  }
});
