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
// ===== 剪贴板复制（全局复用，其他文件统一调用此函数）=====
// 优先 Clipboard API，失败降级为 textarea + execCommand。
// 第三个参数 silent=true 时不弹 toast（用于文字右键菜单这类已有交互反馈的场景）。
async function _copyText(text, okLabel, silent) {
  try {
    await navigator.clipboard.writeText(text);
    if (silent) return true;
    showToast(`${okLabel}：${text}`);
    return true;
  } catch (e) {
    const ta = document.createElement('textarea');
    ta.value = text;
    ta.style.position = 'fixed';
    ta.style.opacity = '0';
    document.body.appendChild(ta);
    ta.select();
    try {
      document.execCommand('copy');
      if (silent) return true;
      showToast(`${okLabel}：${text}`);
      return true;
    } catch (e2) {
      if (!silent) showToast('复制失败，请手动复制', true);
      return false;
    } finally {
      document.body.removeChild(ta);
    }
  }
}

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

// 统一弹出菜单：显示后按实际尺寸钳制到视口内，避免 nowrap 长菜单被右侧/底部截断。
// x/y 为已换算过的菜单定位坐标（mp.x / mp.y）；各菜单模块共用此函数，避免重复实现。
window.showMenuAt = function (menuEl, x, y) {
  if (!menuEl) return;
  const z = parseFloat(document.body.style.zoom) || 1;
  menuEl.classList.add('show');
  const mw = menuEl.offsetWidth;
  const mh = menuEl.offsetHeight;
  const maxLeft = Math.max(0, (window.innerWidth - mw) / z);
  const maxTop = Math.max(0, (window.innerHeight - mh) / z);
  menuEl.style.left = Math.min(x, maxLeft) + 'px';
  menuEl.style.top = Math.min(y, maxTop) + 'px';
};

// ===== 快捷键显示统一：Mac 上 Ctrl → ⌘，Windows 上 ⌘ → Ctrl =====
// 扫描所有 title/aria-label 属性以及文本节点，把混用的快捷键显示统一为当前平台符号。
// 双端事件响应已在各模块 keydown 里按平台打标分别判定，这里只管显示层。
// 注意：函数挂载到 window 上，供动态注入的 UI 模块（如 doc-editor 工具条）在 appendChild 后调用。
window.fixShortcutHints = function (root) {
  const isMac = document.documentElement.classList.contains('is-mac');
  if (root === undefined) root = document;
  // 替换顺序：先处理最长的双写格式（含斜杠），再处理单修饰符长串，最后单修饰符，
  // 避免 ⌘P / Ctrl+P 先被 ⌘X→Ctrl+X 变成 Ctrl+P / Ctrl+P 后无法再压缩
  const REPLACEMENTS = isMac ? [
    // 双写格式 → 压缩为 Mac 版本（优先，避免后续单修饰符替换破坏格式）
    [/Ctrl\+([A-Za-z])\s*\/\s*⌘[A-Za-z]/g, '⌘$1'],
    // 长串修饰符（先处理 Shift+Alt 组合）
    [/\bCtrl\s*\+\s*Shift\s*\+\s*([A-Za-z0-9])/g, '⇧⌘$1'],
    [/\bShift\s*\+\s*Ctrl\s*\+\s*([A-Za-z0-9])/g, '⇧⌘$1'],
    [/\bAlt\s*\+\s*Ctrl\s*\+\s*([A-Za-z0-9])/g, '⌥⌘$1'],
    [/\bCtrl\s*\+\s*Alt\s*\+\s*([A-Za-z0-9])/g, '⌥⌘$1'],
    [/\bCtrl\s*\+\s*([A-Za-z0-9])/g, '⌘$1'],
    [/Option\s*\/\s*Ctrl/g, '⌥'],
  ] : [
    // 双写格式 → 压缩为 Windows 版本（必须在 ⌘X → Ctrl+X 之前处理！）
    [/⌘([A-Za-z])\s*\/\s*Ctrl\+[A-Za-z]/g, 'Ctrl+$1'],
    // 长串修饰符
    [/⇧⌘([A-Za-z0-9])/g, 'Ctrl+Shift+$1'],
    [/⌥⌘([A-Za-z0-9])/g, 'Alt+Ctrl+$1'],
    // 单修饰符
    [/⌘([A-Za-z0-9])/g, 'Ctrl+$1'],
    [/Option\s*\/\s*Ctrl/g, 'Alt'],
  ];
  function _apply(str) {
    if (!str) return str;
    for (const [re, rep] of REPLACEMENTS) str = str.replace(re, rep);
    return str;
  }
  // 1. title / aria-label 属性
  const allEls = root.querySelectorAll ? root.querySelectorAll('[title]') : [];
  allEls.forEach(el => { el.title = _apply(el.title); });
  const ariaEls = root.querySelectorAll ? root.querySelectorAll('[aria-label]') : [];
  ariaEls.forEach(el => { el.setAttribute('aria-label', _apply(el.getAttribute('aria-label') || '')); });
  // 2. 文本节点（hint 区域、菜单项右侧快捷键标签等显示快捷键文案的容器）
  const hintEls = root.querySelectorAll ? root.querySelectorAll('.assets-title-hint, .assets-title, .ctx-mi-accel') : [];
  hintEls.forEach(el => {
    el.childNodes.forEach(cn => {
      if (cn.nodeType === 3) cn.nodeValue = _apply(cn.nodeValue || '');
    });
  });
};

window.addEventListener('DOMContentLoaded', function () {
  // 启动时对初始 DOM（静态 HTML 里写死的按钮）执行一次
  window.fixShortcutHints();

  // ===== 资产右键菜单：按平台切换 reveal 菜单项文案 =====
  if (document.documentElement.classList.contains('is-win')) {
    const label = document.querySelector('#ctxRevealInFinder .ctx-mi-label');
    if (label) label.textContent = '在资源管理器中显示';
  }

  // ===== 文字右键菜单：替换 macOS WKWebView 原生"服务"菜单 =====
  const textMenu = document.getElementById('textCtxMenu');
  let _textCtxTarget = null;
  // 右键时刻克隆的正文选区 Range：菜单点击时原生选区可能已被清除
  let _ttsCtxRange = null;
  // 该 Range 所属容器（文档正文 / 聊天窗口正文），决定朗读高亮与跟随范围
  let _ttsCtxBox = null;

  function _isEditable(el) {
    return el && (el.tagName === 'TEXTAREA' || el.tagName === 'INPUT' || el.isContentEditable);
  }

  // 选区朗读要联动的顶部「阅读」按钮：按所在文档视图判断。
  // 不能用 #docPreviewPane 判断——主文档页进入编辑预览后，预览面板也挂在主
  // 文档页里，会误点亮编辑面板的隐藏按钮，可见按钮就不显示凹陷态。
  function _ttsCtxButton(box) {
    const editor = box && box.closest ? box.closest('#editorView') : null;
    return document.getElementById(editor ? 'btnEditorTts' : 'btnDocTts') ||
      document.getElementById('btnDocTts') || document.getElementById('btnEditorTts');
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
    // 文档正文与聊天窗口正文都支持「阅读」；「从此处阅读」仅文档有意义
    const docBox = !editable && el.closest
      ? el.closest('#docContent, .doc-content, #docPreviewPane') : null;
    const chatBox = !editable && el.closest ? el.closest('#chatList') : null;
    const sel = window.getSelection();
    // 只认选区确实落在该容器内的场景，避免把别处的选区当成这里的正文朗读
    const rangeIn = (box) => {
      if (!box || !hasSel || !sel || !sel.rangeCount) return null;
      try {
        return box.contains(sel.getRangeAt(0).commonAncestorContainer)
          ? sel.getRangeAt(0).cloneRange() : null;
      } catch (err) { return null; }
    };
    const docRange = rangeIn(docBox);
    _ttsCtxRange = docRange || rangeIn(chatBox);
    _ttsCtxBox = docRange ? docBox : (_ttsCtxRange ? chatBox : null);
    const ttsItem = textMenu.querySelector('[data-action="ttsRead"]');
    if (ttsItem) ttsItem.style.display = _ttsCtxRange ? '' : 'none';
    const ttsFromItem = textMenu.querySelector('[data-action="ttsReadFrom"]');
    if (ttsFromItem) ttsFromItem.style.display = docRange ? '' : 'none';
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
    // 先算好锚点坐标再交给统一函数：它会在显示后按实际尺寸把菜单钳制进视口
    window.showMenuAt(textMenu, mp.x, mp.y);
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
      if (action === 'copy') {
        const t = getSelText(); if (t) await _copyText(t, '', true);
      } else if (action === 'cut') {
        const t = getSelText();
        if (t) { await _copyText(t, '', true); }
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
      } else if (action === 'ttsRead') {
        // 文档正文朗读联动顶部「阅读」按钮；聊天窗口没有该按钮，不点亮任何按钮
        const isDocBox = !!(_ttsCtxBox && _ttsCtxBox.closest &&
          _ttsCtxBox.closest('#docContent, .doc-content, #docPreviewPane'));
        if (_ttsCtxRange && _ttsCtxBox && window.ttsSpeakSelection) {
          window.ttsSpeakSelection(_ttsCtxRange, _ttsCtxBox,
            isDocBox ? _ttsCtxButton(_ttsCtxBox) : null);
        }
      } else if (action === 'ttsReadFrom') {
        if (_ttsCtxRange && _ttsCtxBox && window.ttsSpeakFromSelection) {
          window.ttsSpeakFromSelection(_ttsCtxRange, _ttsCtxBox, _ttsCtxButton(_ttsCtxBox));
        }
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
