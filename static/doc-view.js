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
// ===== 文档内容查看页 =====
// Markdown 渲染器：先整体 HTML 转义防注入，再按块解析常用构造
// （标题/列表/表格/引用/代码块/分隔线/图片/链接/粗斜体/[[wikilink]]）
// baseDir：当前文档所在目录（相对资产根，如 "大闸蟹百科"），
// 文档内相对路径（图片/链接）按它解析——符合 Markdown 通用约定（相对 md 所在目录），
// 也与导入知识库时按文档目录找图的规则一致。baseDir 为空时退化为资产根相对（历史行为）。
function renderMarkdown(src, baseDir) {
  const esc = s => s.replace(/&/g, '&amp;').replace(/</g, '&lt;')
    .replace(/>/g, '&gt;').replace(/"/g, '&quot;');
  // 判断链接是否为"本地资产相对路径"：不是 http(s)/mailto/#/data://开头
  // 且包含 .md/.png/.jpg/.jpeg/.gif/.svg/.webp/.pdf/.txt 等资产常见后缀
  const isAssetPath = url => {
    if (!url) return false;
    const trimmed = url.trim();
    if (!trimmed) return false;
    if (/^(https?:|mailto:|#|data:|\/\/)/i.test(trimmed)) return false;
    if (trimmed.startsWith('/')) return false;
    return /\.(md|markdown|png|jpe?g|gif|svg|webp|bmp|pdf|txt|doc|docx|xls|xlsx|ppt|pptx|csv|json|yaml|yml)$/i.test(trimmed)
      || /\.(md|markdown|png|jpe?g|gif|svg|webp|bmp|pdf|txt)$/i.test(trimmed);
  };
  // 资产路由 URL：逐段「先解码再编码」。md 引用可能已按 URL 规范编码（写入侧
  // 空格→%20、括号→%28/%29），也可能为历史裸空格/中文引用；统一解码后按段编码，
  // 服务端 unquote 一次即还原为磁盘路径。解码失败（孤立 % 等）按原段编码。
  const assetUrl = (path, bust) => {
    if (!currentSessionId) return path;
    const enc = seg => {
      try { seg = decodeURIComponent(seg); } catch (_e) { /* 原样 */ }
      return encodeURIComponent(seg);
    };
    const url = '/assets/' + encodeURIComponent(currentSessionId) + '/'
      + String(path).trim().split('/').map(enc).join('/');
    // 图片追加当前资产 checksum 作为版本参数：外部工具同名替换后立即换 URL，
    // 避免 WebView 复用内存缓存里的旧图（文档链接不需要，保持干净）。
    if (!bust) return url;
    const ver = (typeof window.assetCacheVersion === 'function')
      ? window.assetCacheVersion() : '';
    return ver ? url + '?v=' + encodeURIComponent(ver) : url;
  };
  // 把相对路径按 baseDir 解析成资产根内的相对路径（支持 ./ 与 ../）
  const resolvePath = p => {
    const rel = (p || '').trim();
    if (!baseDir) return rel;
    const parts = rel.split('/').filter(s => s !== '');
    const out = String(baseDir).split('/').filter(s => s !== '');
    for (const seg of parts) {
      if (seg === '.' ) continue;
      if (seg === '..') out.pop();
      else out.push(seg);
    }
    return out.join('/');
  };
  // URL 部分允许一层成对括号（如历史引用 images/xxx (1)/a.jpg），否则会在
  // 「 (1)」的 ) 处提前截断；写入侧新引用已按 URL 规范编码，不含裸括号
  const MD_URL = '([^()]+(?:\\([^()]*\\)[^()]*)*)';
  const inline = s => s
    .replace(/`([^`]+)`/g, '<code>$1</code>')
    .replace(new RegExp('!\\[([^\\]]*)\\]\\(' + MD_URL + '\\)', 'g'), (_m, alt, url) => {
      if (!isAssetPath(url)) return '<img src="' + url + '" alt="' + esc(alt) + '" loading="lazy">';
      // 主路径按 md 所在目录解析；文档未按该目录组织图片时（历史资产），
      // 由 data-fallback 回退到资产根相对路径，避免旧文档图片失效
      const primary = assetUrl(resolvePath(url), true);
      const fb = assetUrl(url, true);
      const attr = fb === primary ? '' : ' data-fallback="' + fb + '"';
      return '<img src="' + primary + '" alt="' + esc(alt) + '" loading="lazy"' + attr + '>';
    })
    .replace(new RegExp('\\[([^\\]]+)\\]\\(' + MD_URL + '\\)', 'g'), (_m, text, url) => {
      if (isAssetPath(url)) return '<a href="' + assetUrl(resolvePath(url)) + '" target="_blank" rel="noopener">' + text + '</a>';
      return '<a href="' + url + '" target="_blank" rel="noopener">' + text + '</a>';
    })
    .replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>')
    .replace(/\*([^*]+)\*/g, '<em>$1</em>')
    .replace(/\[\[([^\]]+)\]\]/g, '<span class="wikilink">$1</span>');
  const lines = esc(src).split('\n');
  const out = [];
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    const fenceOpen = line.match(/^(`{3,})\s*(\S*)/);
    if (fenceOpen) {  // 围栏代码块（3 个及以上反引号，闭合围栏反引号数不少于开头）
      const fenceLen = fenceOpen[1].length;
      const lang = (fenceOpen[2] || '').toLowerCase();
      const closeRe = new RegExp('^`{' + fenceLen + ',}\\s*$');
      const buf = [];
      i++;
      while (i < lines.length && !closeRe.test(lines[i])) buf.push(lines[i++]);
      i++;
      if (lang === 'mermaid') {
        // Mermaid 图表：输出为 <div class="mermaid"> 占位，稍后由 mermaid.run() 渲染为 SVG
        out.push('<div class="mermaid">' + buf.join('\n') + '</div>');
      } else {
        // 保留围栏语言供 highlight.js 高亮；只允许语言名安全字符，避免拼接出非法属性
        const hlLang = lang.replace(/[^\w+#.-]/g, '').slice(0, 32);
        out.push('<pre><code' + (hlLang ? ' class="language-' + hlLang + '"' : '') + '>' +
          buf.join('\n') + '</code></pre>');
      }
      continue;
    }
    const h = line.match(/^(#{1,6})\s+(.*)$/);
    if (h) {  // 标题
      const lv = h[1].length;
      out.push(`<h${lv}>${inline(h[2])}</h${lv}>`);
      i++;
      continue;
    }
    if (/^\s*(-{3,}|\*{3,})\s*$/.test(line)) { out.push('<hr>'); i++; continue; }
    if (/^&gt;\s?/.test(line)) {  // 引用块
      const buf = [];
      while (i < lines.length && /^&gt;\s?/.test(lines[i])) {
        buf.push(lines[i++].replace(/^&gt;\s?/, ''));
      }
      out.push('<blockquote>' + inline(buf.join('<br>')) + '</blockquote>');
      continue;
    }
    if (/^\s*\|.*\|\s*$/.test(line) && /^\s*\|?[\s:|-]+\|?\s*$/.test(lines[i + 1] || '')) {
      // 表格（第二行为分隔行）
      const cells = r => r.trim().replace(/^\||\|$/g, '').split('|').map(c => inline(c.trim()));
      const head = cells(line);
      i += 2;
      const rows = [];
      while (i < lines.length && /^\s*\|.*\|\s*$/.test(lines[i])) rows.push(cells(lines[i++]));
      out.push('<table><thead><tr>' +
        head.map(c => `<th>${c}</th>`).join('') + '</tr></thead><tbody>' +
        rows.map(r => '<tr>' + r.map(c => `<td>${c}</td>`).join('') + '</tr>').join('') +
        '</tbody></table>');
      continue;
    }
    if (/^\s*[-*]\s+/.test(line) || /^\s*\d+[.、)]\s+/.test(line)) {  // 列表
      const ordered = /^\s*\d+[.、)]\s+/.test(line);
      const buf = [];
      while (i < lines.length) {
        const m = ordered
          ? lines[i].match(/^\s*\d+[.、)]\s+(.*)$/)
          : lines[i].match(/^\s*[-*]\s+(.*)$/);
        if (!m) break;
        buf.push(`<li>${inline(m[1])}</li>`);
        i++;
      }
      out.push(ordered ? `<ol>${buf.join('')}</ol>` : `<ul>${buf.join('')}</ul>`);
      continue;
    }
    if (!line.trim()) { i++; continue; }
    // 普通段落：连续非空行合并，空行分段
    const buf = [line];
    i++;
    while (i < lines.length && lines[i].trim() &&
           !/^(#{1,6}\s|```|\s*[-*]\s|\s*\d+[.、)]\s|&gt;\s?|\s*\|)/.test(lines[i])) {
      buf.push(lines[i++]);
    }
    out.push(`<p>${inline(buf.join('<br>'))}</p>`);
  }
  return out.join('\n');
}

// 触发容器内未渲染的 Mermaid 图表块：<div class="mermaid">  →  <svg>
// 用递增 ID 确保同一图表多次渲染不冲突。
let _mermaidSeq = 0;
// 重试等待 mermaid 库加载完成（.app 的 WKWebView 中大文件加载可能延迟）
// Mermaid 源码容错修正：模型偶尔会生成"看似合理但语法非法/重复"的类图。
// 处理规则：
//   - 空类体 `class X {}`：mermaid classDiagram 非法（Expecting 'MEMBER',
//     got 'STRUCT_STOP'），会让整张类图解析失败 → 去掉空花括号，只保留类名；
//   - 块外声明若块内已有同名成员 → 重复，删除；
//   - 成员名与类名相同（"A : A"）→ 模型典型错误，删除；
//   - 其余块外简写合法，原样保留。
function _normalizeMermaid(code) {
  let src = String(code == null ? '' : code).replace(/\r\n?/g, '\n');
  // 空类体（含仅空白/换行）先归一化，否则不仅该图 Parse error，
  // 还会让下方"块内成员"扫描把后续行误归到该类名下
  src = src.replace(/class\s+([A-Za-z_]\w*)\s*\{[\s\n]*\}/g, 'class $1');
  const lines = src.split('\n');

  // 第一遍：收集每个 class 块内已有的成员名（用于块外声明去重）
  const classMembers = {};   // cls -> Set(memberName)
  let inBlock = false, curClass = null;
  for (const ln of lines) {
    const open = ln.match(/^\s*class\s+([A-Za-z_]\w*)\s*\{/);
    if (open) {
      curClass = open[1];
      inBlock = true;
      classMembers[curClass] = classMembers[curClass] || new Set();
      continue;
    }
    if (inBlock && /\}/.test(ln)) { inBlock = false; curClass = null; continue; }
    if (inBlock && curClass) {
      const mm = ln.match(/^\s*[+\-#~]?\s*([A-Za-z_]\w*)/);
      if (mm) classMembers[curClass].add(mm[1]);
    }
  }

  // 第二遍：处理 class 块外的 "ClassName : 成员" 独立声明。
  // 成员格式：[可见性] 成员名 [(参数)] [: 类型]，可见性与成员名间允许空格。
  const declRe = /^\s*([A-Za-z_]\w*)\s*:\s*([+\-#~]?\s*)([A-Za-z_]\w*)(\s*\([^)]*\))?(\s*:\s*(.+?))?\s*$/;
  const out = [];
  for (const ln of lines) {
    const m = ln.match(declRe);
    if (m) {
      const cls = m[1];
      const mname = m[3];
      // 块内已有同名成员 → 块外是重复声明（会导致 Parse error），删除
      if (classMembers[cls] && classMembers[cls].has(mname)) continue;
      // 成员名与类名相同（模型典型错误 "A : A"），不携带有效信息，删除
      if (mname === cls) continue;
      // 其余为合法的块外简写，原样保留交给 mermaid 解析
    }
    out.push(ln);
  }
  // flowchart/graph 边标签 |文字| 内不允许出现括号（模型常把方法调用写进
  // 标签，如 A -->|getInstance()| B，会导致整图 Parse error），
  // 删除标签内的括号字符。ER 图的 "||" 标签内容为空，替换后不变。
  return out.join('\n').replace(/\|([^|]*?)\|/g, function (m, label) {
    return '|' + label.replace(/[()]/g, '') + '|';
  });
}

function _mermaidErrorHtml(detail, raw) {
  const escHtml = s => String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;');
  const msg = (detail && String(detail).trim()) ? String(detail) : '图表语法有误，无法渲染';
  return '<pre style="color:#e74c3c;background:#fdf0ef;padding:8px;border-radius:4px;white-space:pre-wrap;">图表语法有误，未能渲染：\n' +
    escHtml(msg) + '</pre><pre style="background:#f6f8fa;padding:8px;border-radius:4px;font-size:11px;overflow-x:auto;">' +
    escHtml(raw) + '</pre>';
}

// mermaid 10.x 遇到语法错误时 render() 并不 reject，而是 resolve 一张
// 错误图（可见标题 "error in text"）。需主动识别，不能把它当成功插入。
// 注意：正常 SVG 的 <style> 里也预置了 ".error-text" 的 CSS 定义，
// 所以绝不能做字符串匹配，必须解析 DOM、看是否存在【实际的】错误元素。
function _isMermaidErrorSvg(svg) {
  const s = String(svg);
  try {
    const doc = new DOMParser().parseFromString(s, 'image/svg+xml');
    // 实际的错误文本节点（mermaid 错误图用 <text class="error-text">）
    if (doc.querySelector('text.error-text')) return true;
    // 错误文案也可能出现在 foreignObject 内的 HTML 中
    let hit = false;
    doc.querySelectorAll('foreignObject').forEach(fo => {
      if (/error\s+in\s+text|syntax\s+error|parse\s+error/i.test(fo.textContent)) hit = true;
    });
    if (hit) return true;
    return false;
  } catch (e) {
    // 解析失败的兜底：去掉 <style> 后再找可见错误文案
    return /error\s+in\s+text/i.test(s.replace(/<style[\s\S]*?<\/style>/g, ''));
  }
}
function _mermaidErrorDetail(svg) {
  try {
    const doc = new DOMParser().parseFromString(String(svg), 'image/svg+xml');
    const parts = [];
    doc.querySelectorAll('text.error-text').forEach(t => {
      const x = t.textContent.trim();
      if (x && parts.indexOf(x) === -1) parts.push(x);
    });
    return parts.join('\n');
  } catch (e) { return ''; }
}

function _renderMermaid(container, retries) {
  if (!container) return;
  // mermaid.min.js 已随 app 打包、defer 加载；此处仅短暂等待其就绪
  if (typeof retries !== 'number') retries = 30;
  if (!window.mermaid) {
    if (retries > 0) {
      setTimeout(() => _renderMermaid(container, retries - 1), 200);
    }
    return;
  }
  const blocks = container.querySelectorAll('.mermaid');
  if (!blocks.length) return;
  blocks.forEach((div, idx) => {
    // 已经被渲染成 <svg> 的跳过（mermaid.run 会替换原始 div 内容）
    if (div.querySelector('svg')) return;
    const raw = div.textContent;
    const safeCode = _normalizeMermaid(raw);
    const id = 'mermaid-' + (++_mermaidSeq) + '-' + idx;
    // mermaid 10.x 在 body 末尾用临时容器 <div id="d${id}"> 渲染。解析失败时
    // 它先把错误图（"Syntax error in text"）画进该容器再 reject，而清理语句
    // 在抛错点之后、永远执行不到，导致可见的错误图残留在页面底部。无论成败
    // 都主动移除该临时容器。
    const cleanupTemp = () => {
      const tmp = document.getElementById('d' + id);
      if (tmp && typeof tmp.remove === 'function') tmp.remove();
    };
    try {
      mermaid.render(id, safeCode).then(result => {
        const svg = result.svg || '';
        // 识别 mermaid 返回的错误图（语法错误不 reject 的情况）
        if (_isMermaidErrorSvg(svg)) {
          div.innerHTML = _mermaidErrorHtml(_mermaidErrorDetail(svg), raw);
          return;
        }
        div.innerHTML = svg;
      }).catch(err => {
        div.innerHTML = _mermaidErrorHtml(err?.message || String(err), raw);
      }).finally(cleanupTemp);
    } catch (e) {
      div.innerHTML = _mermaidErrorHtml(e?.message || String(e), raw);
      cleanupTemp();
    }
  });
}


// 资产图片加载兜底：主路径（相对文档所在目录）失败时回退到资产根相对路径，
// 兼容历史资产（图片集中在资产根 images/、md 却在子目录里的旧文档）。
function _attachAssetImgFallbacks(el) {
  if (!el) return;
  el.querySelectorAll('img[data-fallback]').forEach(img => {
    img.addEventListener('error', function onErr() {
      img.removeEventListener('error', onErr);
      const fb = img.getAttribute('data-fallback');
      if (fb) img.src = fb;
    });
  });
}

// 代码块语法高亮：highlight.js 随 app 本地打包（defer 加载），缺失时静默降级为纯文本。
// 仅在渲染完成后执行，不参与流式增量刷新；超大代码块跳过高亮以免阻塞界面。
const _HLJS_MAX_CHARS = 200000;
const _HLJS_MAX_LINES = 5000;

function _highlightCode(root) {
  if (!root || typeof hljs === 'undefined' || !hljs.highlightElement) return;
  root.querySelectorAll('pre > code[class*="language-"]').forEach((code) => {
    if (code.dataset.hljsDone === '1') return;
    const text = code.textContent || '';
    if (text.length > _HLJS_MAX_CHARS ||
        text.split('\n').length > _HLJS_MAX_LINES) return;
    try {
      hljs.highlightElement(code);
      code.dataset.hljsDone = '1';
    } catch (e) { /* 高亮失败不影响阅读 */ }
  });
}

// Markdown 渲染后的统一装饰：图片兜底 + mermaid 图表 + 代码高亮。
// 聊天回答、知识库/资产文件浏览与编辑预览共用，避免各调用点重复实现。
function _decorateMarkdown(root) {
  if (!root) return;
  _attachAssetImgFallbacks(root);
  _renderMermaid(root);
  _highlightCode(root);
}
