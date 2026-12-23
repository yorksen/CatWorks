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
// ===== docx 导出：Mermaid 前端预渲染（A1 方案） =====
// 导出 docx 前，把 md 文本中的 ```mermaid 代码块在前端渲染为 PNG：
//   mermaid.render（boot.js 已全局 htmlLabels:false，纯 SVG 可安全栅格化）
//   → SVG dataURL 加载为 Image → canvas 2x 缩放绘制（白底）→ PNG dataURL
// 并在每个围栏前插入一行 @@MERMAID_PNG::dataURL@@ 标记。后端 md_to_word
// 据此把 PNG 嵌入 Word，同时把 mermaid 源码整块隐藏（w:vanish）写入，
// doc_to_md 往返时经隐藏标记还原 ```mermaid。
// 渲染失败的块保持原样：后端降级为普通代码块。

let _mermaidExportSeq = 0;

// 从 SVG 字符串提取像素尺寸：优先 viewBox，其次 width/height 属性
function _exportSvgSize(svg) {
  const s = String(svg);
  const vb = /viewBox=["']0 0 ([\d.]+)\s+([\d.]+)["']/.exec(s);
  if (vb) return { w: parseFloat(vb[1]), h: parseFloat(vb[2]) };
  const wm = /<svg[^>]*\swidth=["']([\d.]+)/.exec(s);
  const hm = /<svg[^>]*\sheight=["']([\d.]+)/.exec(s);
  if (wm && hm) return { w: parseFloat(wm[1]), h: parseFloat(hm[1]) };
  return { w: 800, h: 600 };
}

// SVG → PNG dataURL：canvas 2x 栅格化（白底，避免透明图在 Word 里发黑）
// WKWebView 不允许 data: URL 加载 SVG 到 Image，改用 Blob URL 绕过
function _exportSvgToPngDataUrl(svg, scale) {
  return new Promise((resolve, reject) => {
    const { w, h } = _exportSvgSize(svg);
    if (!(w > 0) || !(h > 0)) { reject(new Error('SVG 尺寸无效')); return; }
    let svgStr = String(svg);
    // 把相对宽度（如 width="100%"）替换为显式尺寸，保证 <img> 按完整尺寸加载
    svgStr = svgStr.replace(/(<svg[^>]*?)\swidth=["'][^"']*["']/, `$1 width="${w}"`);
    svgStr = svgStr.replace(/(<svg[^>]*?)\sheight=["'][^"']*["']/, `$1 height="${h}"`);
    if (!/(<svg[^>]*?)\swidth=/.test(svgStr)) {
      svgStr = svgStr.replace('<svg', `<svg width="${w}" height="${h}"`);
    }
    // 用 Blob URL 替代 data: URL（WKWebView 兼容）
    const blob = new Blob([svgStr], {type: 'image/svg+xml;charset=utf-8'});
    const url = URL.createObjectURL(blob);
    const img = new Image();
    img.onload = () => {
      try {
        const canvas = document.createElement('canvas');
        canvas.width = Math.max(1, Math.round(w * scale));
        canvas.height = Math.max(1, Math.round(h * scale));
        const ctx = canvas.getContext('2d');
        ctx.fillStyle = '#ffffff';
        ctx.fillRect(0, 0, canvas.width, canvas.height);
        ctx.drawImage(img, 0, 0, canvas.width, canvas.height);
        URL.revokeObjectURL(url);
        resolve(canvas.toDataURL('image/png'));
      } catch (e) { URL.revokeObjectURL(url); reject(e); }
    };
    img.onerror = () => { URL.revokeObjectURL(url); reject(new Error('SVG 加载失败')); };
    img.src = url;
  });
}

// 渲染单个 mermaid 代码块，成功返回 PNG dataURL，失败返回 null
async function _exportRenderOne(code) {
  const id = 'mermaid-export-' + (++_mermaidExportSeq);
  try {
    const result = await mermaid.render(id, code);
    const svg = result.svg || '';
    // mermaid 10.x 语法错误时可能 resolve 一张错误图，须主动识别
    if (!svg || _isMermaidErrorSvg(svg)) return null;
    const png = await _exportSvgToPngDataUrl(svg, 2);
    return png || null;
  } catch (e) {
    return null;
  } finally {
    // 清理 mermaid 在 body 末尾的临时容器（失败时可能残留）
    const tmp = document.getElementById('d' + id);
    if (tmp && typeof tmp.remove === 'function') tmp.remove();
  }
}

// 预渲染 md 文本中的全部 mermaid 块：
// 返回 { text: 注入标记后的 md 文本, rendered: 成功数, failed: 失败数 }
// mermaid 库未就绪或整体异常时原样返回（后端降级为普通代码块）。
async function preRenderMermaidForExport(mdText) {
  const out = { text: String(mdText), rendered: 0, failed: 0 };
  if (!window.mermaid || typeof mermaid.render !== 'function') return out;
  const src = String(mdText).replace(/\r\n?/g, '\n');
  const lines = src.split('\n');
  const res = [];
  let i = 0;
  try {
    while (i < lines.length) {
      if (!/^```mermaid\s*$/.test(lines[i])) { res.push(lines[i++]); continue; }
      const openIdx = i;
      i++;
      const buf = [];
      while (i < lines.length && !/^```\s*$/.test(lines[i])) buf.push(lines[i++]);
      const closed = i < lines.length;
      if (closed) i++;  // 跳过结束围栏（未闭合时到文件尾）
      const png = await _exportRenderOne(_normalizeMermaid(buf.join('\n')));
      if (png) {
        out.rendered++;
        res.push('@@MERMAID_PNG::' + png + '@@');
        res.push('```mermaid');
        res.push(...buf);
        res.push('```');
      } else {
        out.failed++;
        res.push(...lines.slice(openIdx, i));
      }
    }
  } catch (e) {
    return { text: src, rendered: 0, failed: 0 };
  }
  out.text = res.join('\n');
  return out;
}

// ===== docx 导出覆盖表构建（供 assets-sidebar 的下载流程调用） =====

// 遍历资产树，把选中项（文件与/或目录，空串=根）展开为其中全部 .md 文件的
// 相对路径集合（与后端下载接口的相对路径口径一致：相对资产根、POSIX 风格）
function _collectExportMdPaths(paths) {
  const found = new Set();
  const walk = (nodes, prefix) => {
    (nodes || []).forEach(n => {
      const rel = prefix ? prefix + '/' + n.name : n.name;
      if (n.type === 'dir') walk(n.children, rel);
      else if (/\.md$/i.test(n.name)) found.add(rel);
    });
  };
  paths.forEach(p => {
    const rel = String(p || '').replace(/\/+$/, '');
    if (!rel || _isDirPath(rel)) {
      if (!rel) { walk(_assetsTree, ''); return; }
      const parts = rel.split('/');
      let nodes = _assetsTree, node = null;
      for (let k = 0; k < parts.length; k++) {
        node = (nodes || []).find(n => n.name === parts[k]);
        if (!node) return;
        nodes = node.children || [];
      }
      if (node && node.type === 'dir') walk(node.children, rel);
    } else if (/\.md$/i.test(rel)) {
      found.add(rel);
    }
  });
  return [...found];
}

// 覆盖表总大小上限：预渲染 PNG 为 base64 文本，超限停止追加（后端对未覆盖
// 的文件回退读取磁盘原文件，降级为普通代码块）
const EXPORT_MD_TEXT_LIMIT = 20 * 1024 * 1024;

// docx 导出前构建 md_texts 覆盖表：取回选中 .md 文件内容，预渲染其中的
// mermaid 块为 PNG 并注入标记。仅处理含 mermaid 的文件；单文件失败跳过。
async function buildMermaidExportOverrides(paths) {
  if (!currentSessionId) return {};
  const sid = encodeURIComponent(currentSessionId);
  const mdPaths = _collectExportMdPaths(paths);
  if (!mdPaths.length) return {};
  const overrides = {};
  let total = 0;
  for (const rel of mdPaths) {
    try {
      const r = await fetch(`/api/assets/${sid}/content?path=` + encodeURIComponent(rel));
      const j = await r.json();
      if (!j.ok || typeof j.md !== 'string') continue;
      if (!j.md.includes('```mermaid')) continue;
      const pre = await preRenderMermaidForExport(j.md);
      if (!pre.rendered) continue;
      overrides[rel] = pre.text;
      total += pre.text.length;
      if (total > EXPORT_MD_TEXT_LIMIT) break;
    } catch (e) { /* 单文件失败不影响其余文件 */ }
  }
  return overrides;
}
