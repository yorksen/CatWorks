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
// ===== 设置页面 =====
// 进入/退出设置页（与 qa/doc 视图互斥）
function showSettingsView() {
  if (window.ttsStopAll) window.ttsStopAll();
  document.getElementById('qaView').hidden = true;
  document.getElementById('docView').hidden = true;
  document.getElementById('logView').hidden = true;
  document.getElementById('aboutView').hidden = true;
  document.getElementById('settingsView').hidden = false;
  switchSettingsTab(_settingsTab);
}

// ===== 关于页面（复用设置页头部样式，与各视图互斥）=====
function showAboutView() {
  document.getElementById('qaView').hidden = true;
  document.getElementById('docView').hidden = true;
  document.getElementById('logView').hidden = true;
  document.getElementById('settingsView').hidden = true;
  document.getElementById('aboutView').hidden = false;
  renderAboutTools();
  // 未开过设置页时版本号仍是占位值，独立拉取一次
  fetch('/api/config').then(r => r.json()).then(j => {
    document.getElementById('cfgVersion').textContent = j.version || 'v1.0.0';
  }).catch(() => {});
}
function hideAboutView() {
  document.getElementById('aboutView').hidden = true;
  document.getElementById('qaView').hidden = false;
}

// ===== 关于页「工具列表」 =====
// 与 app-core.js 的 TOOL_LABELS 一一对应：新增工具时先在 TOOL_LABELS 补中文名，
// 再到下方对应分类补一行功能简介（测试会校验两边工具名完全一致）。
const ABOUT_TOOL_GROUPS = [
  {
    title: '搜索与知识库',
    tools: [
      { name: 'entity_retrieve', desc: '按知识库中已抽取的实体精确检索相关文档，适合询问具体人名、公司、产品、术语等。' },
      { name: 'vector_retrieve', desc: '按语义相似度检索知识库文档，适合描述性、宽泛、不含明确名称的问题。' },
      { name: 'hybrid_retrieve', desc: '同时结合关键词与语义相似度检索，兼顾专有名词命中与语义扩展。' },
      { name: 'memory_recall', desc: '按当前问题检索相关的会话记忆与全局记忆；只读，不会修改记忆文件。' },
      { name: 'tavily_search', desc: '联网搜索实时或近期信息，返回摘要与来源链接（需开启联网搜索）。' },
      { name: 'search_images', desc: '搜索互联网上的真实图片并落盘，返回可直接嵌入文档的图片引用（需开启联网搜索）。' },
    ],
  },
  {
    title: '文件与目录管理',
    tools: [
      { name: 'create_directory', desc: '在会话资产目录下创建子目录。' },
      { name: 'delete_directory', desc: '删除会话资产目录下的子目录及其全部内容。' },
      { name: 'rename_directory', desc: '重命名会话资产目录下的子目录。' },
      { name: 'list_directory', desc: '列出会话资产目录中指定子目录的内容。' },
      { name: 'copy_directory', desc: '递归复制目录及其全部子目录与文件到指定位置。' },
      { name: 'move_directory', desc: '把目录及其全部内容移动到指定位置。' },
      { name: 'create_file', desc: '在会话资产目录下创建文本文件并写入初始内容。' },
      { name: 'delete_file', desc: '删除会话资产目录下的文件。' },
      { name: 'rename_file', desc: '重命名会话资产目录下的文件。' },
      { name: 'copy_file', desc: '复制资产文件到指定目录，适用于任意文件类型。' },
      { name: 'move_file', desc: '把资产文件移动到另一个目录。' },
      { name: 'list_session_files', desc: '列出当前会话临时目录中的文件。' },
      { name: 'delete_session_file', desc: '删除当前会话临时目录中的单个文件。' },
      { name: 'file_ops_guide', desc: '查询文件操作工具的完整使用指南与路径规则。' },
    ],
  },
  {
    title: '文档读取与编辑',
    tools: [
      { name: 'read_file', desc: '读取资产文件内容，支持按字符偏移分段读取。' },
      { name: 'read_lines', desc: '按行号区间读取资产文件内容。' },
      { name: 'read_ext_file', desc: '读取会话外部拖入附件的正文，支持分段读取。' },
      { name: 'read_ext_lines', desc: '按行号区间读取外部附件正文。' },
      { name: 'read_kb_file', desc: '读取知识库原始文档的派生正文，支持分段读取。' },
      { name: 'count_file_chars', desc: '统计资产文件的总字数。' },
      { name: 'count_ext_file_chars', desc: '统计外部附件的总字数。' },
      { name: 'count_kb_file_chars', desc: '统计知识库文档的总字数。' },
      { name: 'write_file_content', desc: '用新内容覆盖写入资产文件。' },
      { name: 'append_file_content', desc: '在资产文件末尾追加内容，不覆盖原文。' },
      { name: 'replace_text', desc: '精确替换文件中的指定文本片段，只传差异不传全文。' },
      { name: 'replace_lines', desc: '按行号区间替换文件内容，只传差异不传全文。' },
      { name: 'insert_after', desc: '在指定锚点文本之后插入内容，不删除原文。' },
      { name: 'insert_before', desc: '在指定锚点文本之前插入内容，不删除原文。' },
      { name: 'patch_file', desc: '一次提交多处局部修改，对文件做批量原子编辑。' },
      { name: 'get_current_asset_file', desc: '获取当前已打开资产文件的信息。' },
      { name: 'list_unsaved_files', desc: '列出所有已编辑但尚未保存的资产文件。' },
      { name: 'save_asset_file', desc: '保存指定资产文件的未保存内容。' },
      { name: 'save_current_edit_file', desc: '保存当前正在编辑的资产文件。' },
    ],
  },
  {
    title: '图片生成与理解',
    tools: [
      { name: 'generate_image', desc: '根据文字提示生成图片（文生图）。' },
      { name: 'edit_image', desc: '以已有图片为参考，按提示生成新图片（图生图）。' },
      { name: 'describe_image', desc: '调用视觉模型描述已有图片的内容。' },
      { name: 'get_image_info', desc: '查询图片格式、像素尺寸、位深、色彩模式与文件大小。' },
      { name: 'save_image_to_assets', desc: '把会话临时目录中的图片保存到资产目录。' },
      { name: 'image_gen_guide', desc: '查询图像生成与识图工具的完整使用指南。' },
    ],
  },
  {
    title: '视频生成',
    tools: [
      { name: 'generate_video', desc: '仅根据提示词生成视频（文生视频），不接受图片输入。' },
      { name: 'generate_video_frames', desc: '用首帧或尾帧图片控制视频的开场与结束画面。' },
      { name: 'generate_video_references', desc: '用一张或多张参考图控制视频的主体与风格。' },
      { name: 'extend_video', desc: '在已有视频基础上向前、向后或双向延长。' },
      { name: 'upscale_video', desc: '用 SeedVR2 把已有视频提升到 720P 或 1080P。' },
      { name: 'resize_video', desc: '只用本地插值把已有视频放大到 720P 或 1080P，不做 AI 超分。' },
      { name: 'save_video_to_assets', desc: '把会话临时目录中的视频保存到资产目录。' },
      { name: 'video_gen_guide', desc: '查询视频生成参数格式、模型能力差异与限制。' },
    ],
  },
  {
    title: '视频编辑',
    tools: [
      { name: 'edit_video', desc: '用自然语言指令修改视频，未被点名的部分保持不变。' },
      { name: 'clip_video', desc: '截取视频指定时间段，按帧对齐并保留音频轨。' },
      { name: 'merge_videos', desc: '按文件名编号顺序把多个子视频合并为长视频。' },
      { name: 'extract_video_frames', desc: '把视频帧提取为 PNG 图片。' },
      { name: 'get_video_info', desc: '读取视频时长、分辨率、帧率、码率与估算总帧数。' },
    ],
  },
  {
    title: '调色',
    tools: [
      { name: 'grade_image', desc: '按设置页选定的相机风格给图片调色，产出新文件，源文件不变。' },
      { name: 'grade_video', desc: '按设置页选定的相机风格给整段视频调色，可选保留原音轨。' },
      { name: 'get_image_color_style', desc: '查询设置页当前选中的图片调色风格，返回中文名、ID 与定位描述。' },
      { name: 'get_video_color_style', desc: '查询设置页当前选中的视频调色风格，返回中文名、ID 与定位描述。' },
    ],
  },
  {
    title: '音频编辑',
    tools: [
      { name: 'split_audio', desc: '按固定秒数把音频切成编号子音频。' },
      { name: 'clip_audio', desc: '无损截取音频的指定时间段。' },
      { name: 'extract_video_audio', desc: '从视频中提取整条或指定时间段的音频。' },
      { name: 'remove_video_audio', desc: '另存一份不含音轨的视频，源视频保持不变。' },
      { name: 'replace_video_audio', desc: '用指定音频完整替换视频的全部原有音轨。' },
      { name: 'get_audio_info', desc: '读取音频时长、编码格式、采样率、声道与码率。' },
    ],
  },
  {
    title: '音乐短片（MTV）',
    tools: [
      { name: 'parse_lrc', desc: '解析 .lrc 歌词时间轴，输出每行起止时间、歌词原文与间奏区间。' },
      { name: 'prepare_mtv_segments', desc: '按歌词行边界切分歌曲并生成 segments.json，供逐段生成 MTV。' },
    ],
  },
  {
    title: '通用与任务',
    tools: [
      { name: 'get_current_datetime', desc: '获取当前日期、时间与星期。' },
      { name: 'mermaid_syntax', desc: '查询 Mermaid 图表语法与示例，避免生成无法渲染的图表。' },
      { name: 'sort_media', desc: '按文件名编号升序整理音频或视频引用顺序。' },
      { name: 'write_todos', desc: '更新任务白板，一次提交完整任务列表。' },
      { name: 'ask_user', desc: '需要用户决策时提出结构化问题并暂停等待答复。' },
    ],
  },
];

function renderAboutTools() {
  const box = document.getElementById('aboutTools');
  if (!box) return;
  box.innerHTML = ABOUT_TOOL_GROUPS.map(group => {
    const rows = group.tools.map(t => `
      <div class="about-tool-row">
        <div class="about-tool-name">${escapeHtml(TOOL_LABELS[t.name] || t.name)}</div>
        <div class="about-tool-desc">${escapeHtml(t.desc)}</div>
      </div>`).join('');
    return `<section class="about-tool-group"><h3>${escapeHtml(group.title)}</h3>${rows}</section>`;
  }).join('');
}

function hideSettingsView() {
  if (window.ttsStopAll) window.ttsStopAll();
  document.getElementById('settingsView').hidden = true;
  document.getElementById('qaView').hidden = false;
}

// ===== 设置页侧栏分页：七个分类通过左侧导航切换，同一时刻只显示一个分类 =====
const SETTINGS_TABS = ['general', 'knowledge', 'memory', 'media', 'tts', 'external', 'other'];
let _settingsTab = 'general';
function switchSettingsTab(tab) {
  if (!SETTINGS_TABS.includes(tab)) tab = 'general';
  // 切换页签时停止正在进行的试听/朗读，避免离屏继续播放
  if (window.ttsStopAll) window.ttsStopAll();
  _settingsTab = tab;
  document.querySelectorAll('#settingsNav .settings-nav-item').forEach(btn => {
    const active = btn.dataset.settingsTab === tab;
    btn.classList.toggle('active', active);
    if (active) btn.setAttribute('aria-current', 'page');
    else btn.removeAttribute('aria-current');
  });
  document.querySelectorAll('#settingsView .settings-pane').forEach(pane => {
    pane.hidden = pane.dataset.settingsPane !== tab;
  });
  const memoryView = document.getElementById('globalMemoryView');
  if (memoryView) memoryView.hidden = true;
  const viewRoot = document.getElementById('settingsView');
  if (viewRoot) viewRoot.classList.remove('memory-subview-open');
  const content = document.getElementById('settingsContent');
  if (content) content.scrollTop = 0;
}
document.querySelectorAll('#settingsNav .settings-nav-item').forEach(btn => {
  btn.addEventListener('click', () => switchSettingsTab(btn.dataset.settingsTab));
});

function _syncMemorySwitchState() {
  const enabled = document.getElementById('cfgMemoryEnabled');
  const auto = document.getElementById('cfgMemoryAutoEnabled');
  if (!enabled || !auto) return;
  auto.disabled = !enabled.checked;
  auto.setAttribute('aria-disabled', String(!enabled.checked));
  const row = auto.closest('.switch-row');
  if (row) row.classList.toggle('is-disabled', !enabled.checked);
}
document.getElementById('cfgMemoryEnabled').addEventListener('change', _syncMemorySwitchState);

// 全局记忆在设置内容区内浏览/编辑；保存只锁定这个子视图。
// 全局记忆编辑器复用文档编辑器的 Markdown 工具条（去掉依赖资产上下文的插入图片）。
function _globalMemoryToolbarHtml() {
  if (typeof _MD_TOOLBAR_HTML !== 'string') return '';
  return _MD_TOOLBAR_HTML
    .replace('id="mdToolbar"', 'id="globalMemoryToolbar"')
    .replace(/<button[^>]*data-cmd="image"[^>]*>[\s\S]*?<\/button>/, '')
    .replace(/<span class="md-tb-sep"><\/span><\/div>$/, '</div>');
}
function _syncGlobalMemoryToolbar(toolbar, editing) {
  if (!toolbar) return;
  if (!toolbar.dataset.ready) {
    toolbar.innerHTML = _globalMemoryToolbarHtml();
    toolbar.dataset.ready = '1';
  }
  toolbar.hidden = !editing;
}
function _gmEditor() {
  const el = document.getElementById('globalMemoryEditor');
  return el && !el.hidden ? el : null;
}
function _gmSync(el) {
  if (_globalMemoryState && _globalMemoryState.editing) _globalMemoryState.draft = el.value;
  el.dispatchEvent(new Event('input', { bubbles: true }));
}
function _gmWrap(prefix, suffix) {
  const el = _gmEditor();
  if (!el) return;
  const s = el.selectionStart, e = el.selectionEnd;
  const sel = el.value.slice(s, e) || '文本';
  el.setRangeText(prefix + sel + suffix, s, e, 'end');
  _gmSync(el);
  el.focus();
}
function _gmLineMap(fn) {
  const el = _gmEditor();
  if (!el) return;
  const v = el.value;
  const s = v.lastIndexOf('\n', el.selectionStart - 1) + 1;
  let e = v.indexOf('\n', el.selectionEnd);
  if (e === -1) e = v.length;
  el.setRangeText(v.slice(s, e).split('\n').map(fn).join('\n'), s, e, 'end');
  _gmSync(el);
  el.focus();
}
function _gmInsert(text) {
  const el = _gmEditor();
  if (!el) return;
  el.setRangeText(text, el.selectionStart, el.selectionEnd, 'end');
  _gmSync(el);
  el.focus();
}
function _gmApplyCmd(cmd) {
  const el = _gmEditor();
  if (!el) return;
  if (cmd === 'save') return saveGlobalMemory();
  if (cmd === 'undo') { document.execCommand('undo'); _gmSync(el); return; }
  if (cmd === 'redo') { document.execCommand('redo'); _gmSync(el); return; }
  if (/^h[1-6]$/.test(cmd)) {
    const hashes = '#'.repeat(Number(cmd.slice(1))) + ' ';
    return _gmLineMap(line => hashes + line.replace(/^#{1,6}\s+/, ''));
  }
  if (cmd === 'para') return _gmLineMap(line => line.replace(/^#{1,6}\s+/, ''));
  if (cmd === 'bold') return _gmWrap('**', '**');
  if (cmd === 'italic') return _gmWrap('*', '*');
  if (cmd === 'underline') return _gmWrap('<u>', '</u>');
  if (cmd === 'strike') return _gmWrap('~~', '~~');
  if (cmd === 'table') return _gmInsert('| 列1 | 列2 |\n| --- | --- |\n| 内容 | 内容 |\n');
  if (cmd === 'hr') return _gmInsert('\n---\n');
  if (cmd === 'ul') {
    return _gmLineMap(line => (/^-\s+/.test(line) ? line.replace(/^-\s+/, '') : '- ' + line));
  }
  if (cmd === 'ol') {
    return _gmLineMap(line => (/^\d+\.\s+/.test(line) ? line.replace(/^\d+\.\s+/, '') : '1. ' + line));
  }
  if (cmd === 'task') {
    return _gmLineMap(line => (/^-\s+\[[ x]\]\s+/.test(line)
      ? line.replace(/^-\s+\[[ x]\]\s+/, '') : '- [ ] ' + line));
  }
}
async function clearGlobalMemory() {
  const go = await appConfirm(
    '将清空全部全局记忆，且不可恢复。是否继续？',
    { okText: '是', cancelText: '否', danger: true });
  if (!go) return;
  try {
    const resp = await fetch('/api/memory/global/clear', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}',
    });
    const data = await resp.json();
    if (!resp.ok || !data.ok) throw new Error(data.error || '清空失败');
    if (_globalMemoryState) {
      // 子视图已打开：同步清空后的内容与版本号，回到浏览态，避免后续保存误判冲突。
      _globalMemoryState.content = data.content;
      _globalMemoryState.draft = data.content;
      _globalMemoryState.mtimeNs = data.mtime_ns;
      _globalMemoryState.editing = false;
      _renderGlobalMemoryView();
    }
    showToast('已清空全局记忆');
  } catch (e) {
    showToast('清空全局记忆失败：' + e.message, true);
  }
}
let _globalMemoryState = null;
function _globalMemoryDirty() {
  return !!(_globalMemoryState && _globalMemoryState.editing
    && _globalMemoryState.draft !== _globalMemoryState.base);
}
function _renderGlobalMemoryView() {
  const st = _globalMemoryState;
  const preview = document.getElementById('globalMemoryContent');
  const editor = document.getElementById('globalMemoryEditor');
  const editBtn = document.getElementById('btnGlobalMemoryEdit');
  const saveBtn = document.getElementById('btnGlobalMemorySave');
  const cancelBtn = document.getElementById('btnGlobalMemoryCancel');
  const toolbar = document.getElementById('globalMemoryToolbar');
  if (!st) {
    editBtn.style.display = 'none';
    saveBtn.style.display = 'none';
    cancelBtn.style.display = 'none';
    editor.hidden = true;
    preview.hidden = false;
    _syncGlobalMemoryToolbar(toolbar, false);
    return;
  }
  preview.hidden = st.editing;
  editor.hidden = !st.editing;
  _syncGlobalMemoryToolbar(toolbar, st.editing && !st.saving);
  editBtn.style.display = st.editing ? 'none' : '';
  saveBtn.style.display = st.editing ? '' : 'none';
  cancelBtn.style.display = st.editing ? '' : 'none';
  editBtn.disabled = st.saving;
  saveBtn.disabled = st.saving;
  saveBtn.textContent = st.saving ? '保存中…' : '保存';
  cancelBtn.disabled = st.saving;
  editor.readOnly = st.saving;
  if (st.editing) {
    if (editor.value !== st.draft) editor.value = st.draft;
  } else {
    preview.className = 'doc-content';
    preview.innerHTML = renderMarkdown(st.base || '');
    _decorateMarkdown(preview);
  }
}

async function openGlobalMemoryView() {
  switchSettingsTab('memory');
  const view = document.getElementById('globalMemoryView');
  const content = document.getElementById('globalMemoryContent');
  // 内容区整体替换为全局记忆的 Markdown 浏览/编辑视图（隐藏设置面板与底部操作栏），
  // 而不是叠加显示在「工作指南与记忆」面板下方。
  document.getElementById('settingsView').classList.add('memory-subview-open');
  view.hidden = false;
  // 有在途保存或未保存草稿时保留现场；否则重新读取，反映后台累积的最新内容。
  if (_globalMemoryState && (_globalMemoryState.saving || _globalMemoryDirty())) {
    _renderGlobalMemoryView();
    return;
  }
  _globalMemoryState = null;
  content.className = 'doc-content';
  content.innerHTML = '<div class="doc-loading">正在加载…</div>';
  _renderGlobalMemoryView();
  try {
    const resp = await fetch('/api/memory/global');
    const data = await resp.json();
    if (!resp.ok || !data.ok) throw new Error(data.error || '加载失败');
    _globalMemoryState = {
      base: data.content || '', draft: data.content || '',
      mtimeNs: data.mtime_ns, editing: false, saving: false,
    };
    _renderGlobalMemoryView();
  } catch (e) {
    content.innerHTML = '<div class="doc-error">加载失败：' + escapeHtml(e.message) + '</div>';
  }
}

async function closeGlobalMemoryView() {
  const st = _globalMemoryState;
  if (!st || !st.saving) {
    if (_globalMemoryDirty()) {
      const go = await appConfirm(
        '当前被编辑的内容尚未保存，退出编辑将丢失这些修改。是否继续？',
        { okText: '丢弃并退出', danger: true });
      if (!go) return;
      st.draft = st.base;
      st.editing = false;
    }
  }
  switchSettingsTab('memory');
}

async function saveGlobalMemory() {
  const st = _globalMemoryState;
  if (!st || !st.editing || st.saving) return;
  const editor = document.getElementById('globalMemoryEditor');
  st.draft = editor.value;
  st.saving = true;
  _renderGlobalMemoryView();
  try {
    const resp = await fetch('/api/memory/global', {
      method: 'PUT', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ content: st.draft, mtime_ns: st.mtimeNs }),
    });
    const data = await resp.json();
    if (!resp.ok || !data.ok) throw new Error(data.error || '保存失败');
    st.base = data.content || '';
    st.draft = st.base;
    st.mtimeNs = data.mtime_ns;
    st.editing = false;
    showToast(data.formatted ? '已保存并整理全局记忆' : '已保存全局记忆');
  } catch (e) {
    showToast('保存失败：' + e.message, true);
  } finally {
    st.saving = false;
    if (!document.getElementById('globalMemoryView').hidden) _renderGlobalMemoryView();
  }
}

document.getElementById('btnEditGlobalMemory').addEventListener('click', openGlobalMemoryView);
document.getElementById('btnClearGlobalMemory').addEventListener('click', clearGlobalMemory);
document.getElementById('btnGlobalMemoryBack').addEventListener('click', closeGlobalMemoryView);
document.getElementById('globalMemoryToolbar').addEventListener('click', (ev) => {
  const btn = ev.target.closest('button[data-cmd]');
  if (btn) _gmApplyCmd(btn.dataset.cmd);
});
document.getElementById('globalMemoryEditor').addEventListener('input', () => {
  const st = _globalMemoryState;
  if (st && st.editing) st.draft = document.getElementById('globalMemoryEditor').value;
});
document.getElementById('btnGlobalMemoryEdit').addEventListener('click', () => {
  if (!_globalMemoryState || _globalMemoryState.saving) return;
  _globalMemoryState.editing = true;
  _globalMemoryState.draft = _globalMemoryState.base;
  _renderGlobalMemoryView();
  document.getElementById('globalMemoryEditor').focus();
});
document.getElementById('btnGlobalMemorySave').addEventListener('click', saveGlobalMemory);
document.getElementById('btnGlobalMemoryCancel').addEventListener('click', async () => {
  const st = _globalMemoryState;
  if (!st || !st.editing || st.saving) return;
  if (_globalMemoryDirty()) {
    const go = await appConfirm(
      '当前被编辑的内容尚未保存，退出编辑将丢失这些修改。是否继续？',
      { okText: '丢弃并退出', danger: true });
    if (!go) return;
  }
  st.draft = st.base;
  st.editing = false;
  _renderGlobalMemoryView();
});
document.getElementById('globalMemoryEditor').addEventListener('input', (e) => {
  if (_globalMemoryState && !_globalMemoryState.saving) _globalMemoryState.draft = e.target.value;
});
_syncMemorySwitchState();

// 模型下拉框：填充候选 + 自定义选项，返回当前实际选中的模型名
// allowEmpty=true 时顶部追加空选项（图像模型留空表示未启用；图生图模型留空表示未设置）
// emptyLabel 可自定义空选项文案，默认「（不启用）」
const CUSTOM_OPT = '__custom__';
function fillModelSelect(sel, custom, choices, current, allowEmpty, emptyLabel) {
  sel.innerHTML = '';
  if (allowEmpty) {
    const o0 = document.createElement('option');
    o0.value = ''; o0.textContent = emptyLabel || '（不启用）';
    sel.appendChild(o0);
  }
  (choices || []).forEach(m => {
    const o = document.createElement('option');
    o.value = m; o.textContent = m;
    sel.appendChild(o);
  });
  const oc = document.createElement('option');
  oc.value = CUSTOM_OPT; oc.textContent = '自定义…';
  sel.appendChild(oc);
  if (allowEmpty && !current) {
    sel.value = '';
    custom.style.display = 'none'; custom.value = '';
  } else if (current && (choices || []).includes(current)) {
    sel.value = current;
    custom.style.display = 'none'; custom.value = '';
  } else {
    sel.value = CUSTOM_OPT;
    custom.style.display = ''; custom.value = current || '';
  }
}
function getModelValue(sel, custom) {
  return sel.value === CUSTOM_OPT ? custom.value.trim() : sel.value;
}
// 按提供方取模型名：新配置分别保存 <kind>_model_dashscope / <kind>_model_local，
// 切换提供方时互不覆盖；旧配置只有生效模型 <kind>_model，回退给当前提供方。
function providerModel(c, kind, provider) {
  const v = c[kind + '_model_' + provider];
  if (v) return v;
  return (c[kind + '_provider'] || 'dashscope') === provider ? (c[kind + '_model'] || '') : '';
}
// 纯档位下拉（无「自定义…」项）：用于最大对话轮数等固定候选
// label 可选：把候选值格式化为显示文案（默认直接显示原值）
function fillChoiceSelect(sel, choices, current, label) {
  sel.innerHTML = '';
  const fmt = label || (v => String(v));
  (choices || []).forEach(v => {
    const o = document.createElement('option');
    o.value = String(v); o.textContent = fmt(v);
    sel.appendChild(o);
  });
  sel.value = String(current);
  if (sel.selectedIndex < 0 && sel.options.length) sel.selectedIndex = 0;
}
// token 档位显示文案：4096 -> 4k、8192 -> 8k、131072 -> 128k
function fmtTokenChoice(v) {
  const n = Number(v);
  return n >= 1024 ? (n / 1024) + 'k' : String(v);
}
// 图像/视频生成超时档位（秒）：300 -> "5 分钟"
const IMAGE_TIMEOUT_CHOICES = [300, 600, 900, 1200, 1500, 1800];
const VIDEO_TIMEOUT_CHOICES = [300, 600, 900, 1200, 1800, 2700, 3600, 4500, 5400, 6300, 7200];
const VIDEO_SUBMIT_TIMEOUT_CHOICES = [300, 600, 900, 1200, 1800];
// ComfyUI 视频任务提交超时（秒）：上传素材 + 提交工作流，档位更短
const VIDEO_COMFY_SUBMIT_TIMEOUT_CHOICES = [30, 60, 120, 300];
function fmtImageTimeoutChoice(v) {
  return (Number(v) / 60) + ' 分钟';
}
// 参考音频切分长度档位（秒）：0 = 跟随当前视频模型画像
const AUDIO_SPLIT_CHOICES = [0, 5, 10, 15];
function fmtAudioSplitChoice(v) {
  return Number(v) === 0 ? '跟随模型' : (Number(v) + ' 秒');
}
// 超分时间分块帧数候选：必须 4n+1（21、25、…、109，共 23 项），与后端一致
const UPSCALE_CHUNK_CHOICES = Array.from({ length: 23 }, (_, i) => 21 + i * 4);
// 两档内置定档默认值，与后端 app_config.DEFAULTS 保持一致；下拉中该值标注「(默认)」
const UPSCALE_CHUNK_DEFAULT_720P = 109;
const UPSCALE_CHUNK_DEFAULT_1080P = 73;
function fmtChunkChoice(v, def) {
  return Number(v) + ' 帧' + (Number(v) === Number(def) ? ' (默认)' : '');
}
// 调色风格候选：正常由后端 color_style_choices 下发（id / label / description），
// 此处仅作接口异常时的兜底，文案必须与后端 sources/mediaops/color.py 保持一致
const COLOR_STYLE_CHOICES_FALLBACK = [
  { id: 'natural', label: '自然增强', description: '中性提彩，不改变原有冷暖结构' },
  { id: 'leica_classic', label: '徕卡经典', description: '柔和对比、黑位轻抬、中性不偏暖' },
  { id: 'leica_chrome', label: '徕卡铬色', description: '强对比、冷暗部 + 暖高光' },
  { id: 'leica_vivid', label: '徕卡鲜明', description: '浓郁、色彩更实、冷暗部暖高光' },
  { id: 'hasselblad', label: '哈苏', description: '中画幅自然通透、色彩准确、对比克制' },
  { id: 'zeiss', label: '蔡司', description: '高微反差、冷峻、偏蓝调' },
  { id: 'fujifilm', label: '富士', description: '胶片调、青绿暗部、肤色偏粉暖' },
  { id: 'ricoh', label: '理光', description: '高反差低饱和、纪实扫街感' },
  { id: 'sony', label: '索尼', description: '数码感强、锐利、蓝绿偏冷' },
  { id: 'kodak', label: '柯达', description: '暖调胶片、金黄高光' },
  { id: 'canon', label: '佳能', description: '肤色粉暖、整体柔和' },
  { id: 'nikon', label: '尼康', description: '冷调、锐利、肤色微黄绿' },
];
let _COLOR_STYLE_CHOICES = [];
// 调色风格下拉：选项文案统一为「中文名 —— 风格定位」，窄窗口截断时靠下方提示行补全
function fillColorStyleSelect(sel, choices, current) {
  if (!sel) return;
  if (Array.isArray(choices) && choices.length) _COLOR_STYLE_CHOICES = choices;
  else if (!_COLOR_STYLE_CHOICES.length) _COLOR_STYLE_CHOICES = COLOR_STYLE_CHOICES_FALLBACK;
  sel.innerHTML = '';
  _COLOR_STYLE_CHOICES.forEach(item => {
    const o = document.createElement('option');
    o.value = item.id;
    o.textContent = item.label + ' —— ' + item.description;
    sel.appendChild(o);
  });
  sel.value = current;
  if (sel.selectedIndex < 0 && sel.options.length) sel.selectedIndex = 0;
}
// 历史对话压缩最长等待时间档位（分钟）
const COMPACTION_TIMEOUT_CHOICES = [5, 10, 15, 20, 25, 30];
function fmtMinuteChoice(v) {
  return Number(v) + ' 分钟';
}
// 并发数取值 + 校验：必须是 1~100 的整数，非法返回 null
function getWorkerValue() {
  const raw = getModelValue(document.getElementById('cfgWorkers'), document.getElementById('cfgWorkersCustom'));
  if (!/^\d+$/.test(raw)) return null;
  const n = parseInt(raw, 10);
  return (n >= 1 && n <= 100) ? n : null;
}
function bindModelSelectToggle(sel, custom) {
  sel.addEventListener('change', () => {
    custom.style.display = sel.value === CUSTOM_OPT ? '' : 'none';
    if (sel.value === CUSTOM_OPT) custom.focus();
  });
}
bindModelSelectToggle(document.getElementById('cfgLlmModel'), document.getElementById('cfgLlmModelCustom'));
bindModelSelectToggle(document.getElementById('cfgEmbModel'), document.getElementById('cfgEmbModelCustom'));
bindModelSelectToggle(document.getElementById('cfgVisionModel'), document.getElementById('cfgVisionModelCustom'));
bindModelSelectToggle(document.getElementById('cfgImgModel'), document.getElementById('cfgImgModelCustom'));
bindModelSelectToggle(document.getElementById('cfgImgEditModel'), document.getElementById('cfgImgEditModelCustom'));
bindModelSelectToggle(document.getElementById('cfgVideoModel'), document.getElementById('cfgVideoModelCustom'));
bindModelSelectToggle(document.getElementById('cfgWorkers'), document.getElementById('cfgWorkersCustom'));

// OSS Endpoint：纯预设 Region 下拉；不在预设列表的值（如私有云 endpoint）
// 自动触发下面单独一行的自定义 input
function ossEndpointValue() {
  const sel = document.getElementById('cfgOssEndpointSelect');
  const customRow = document.getElementById('ossCustomEndpointRow');
  if (customRow && !customRow.hidden) {
    return document.getElementById('cfgOssEndpointCustom').value.trim();
  }
  return sel.value.trim();
}

// 初始化 OSS endpoint 下拉：从后端拿预设 Region 列表（静态常量，无网络开销）
async function initOssEndpoints(currentEndpoint) {
  const sel = document.getElementById('cfgOssEndpointSelect');
  const customRow = document.getElementById('ossCustomEndpointRow');
  const custom = document.getElementById('cfgOssEndpointCustom');
  sel.innerHTML = '';
  let regions = [];
  try {
    const r = await fetch('/api/oss/endpoints');
    const j = await r.json().catch(() => ({}));
    regions = j.regions || [];
  } catch (_) { /* 后端没通则下拉留空 */ }
  regions.forEach(([ep, label]) => {
    const o = document.createElement('option');
    o.value = ep;
    o.textContent = label + '  (' + ep + ')';
    sel.appendChild(o);
  });
  // 回显当前值：匹配到预设项则选中；否则显示下面的自定义 input
  if (currentEndpoint) {
    const match = Array.from(sel.options).find(o => o.value === currentEndpoint);
    if (match) {
      sel.value = currentEndpoint;
      customRow.hidden = true;
    } else {
      sel.selectedIndex = 0;
      custom.value = currentEndpoint;
      customRow.hidden = false;
    }
  } else if (sel.options.length) {
    sel.selectedIndex = 0;
    customRow.hidden = true;
  }
  // select 变更时，如果选到预设项则隐藏自定义 input
  sel.addEventListener('change', function _onOssSelChange() {
    customRow.hidden = !sel.value || Array.from(sel.options).some(o => o.value === sel.value);
  });
}

// 提供方切换/初始化：DashScope 显示云端模型下拉 + DashScope API Key；本地显示模型名输入框 + OpenAI URL + API Key
function syncProviderUI(providerSelId, cloudRowId, dashRowId, localRowIds) {
  const isLocal = document.getElementById(providerSelId).value === 'local';
  document.getElementById(cloudRowId).style.display = isLocal ? 'none' : '';
  document.getElementById(dashRowId).style.display = isLocal ? 'none' : '';
  localRowIds.forEach(id => {
    document.getElementById(id).style.display = isLocal ? '' : 'none';
  });
}
function bindProviderToggle(providerSelId, cloudRowId, dashRowId, localRowIds) {
  document.getElementById(providerSelId).addEventListener('change', () => {
    syncProviderUI(providerSelId, cloudRowId, dashRowId, localRowIds);
    syncDashscopeRequired();
  });
}
bindProviderToggle('cfgLlmProvider', 'llmModelRow', 'llmDashKeyRow', ['llmLocalModelRow', 'llmLocalUrlRow', 'llmLocalKeyRow']);
bindProviderToggle('cfgEmbProvider', 'embModelRow', 'embDashKeyRow', ['embLocalModelRow', 'embLocalUrlRow', 'embLocalKeyRow']);
bindProviderToggle('cfgVisionProvider', 'visionModelRow', 'visionDashKeyRow', ['visionLocalModelRow', 'visionLocalUrlRow', 'visionLocalKeyRow']);
// LLM provider 切换时，把温度行节点移动到"当前显示的 API Key 行"后面（始终紧贴 Key 设置）
document.getElementById('cfgLlmProvider').addEventListener('change', () => {
  repositionLlmTemperatureRow();
});
// 视觉模型 temperature 仅 local（OpenAI 兼容）端点生效，需在 provider 切换时联动显隐
document.getElementById('cfgVisionProvider').addEventListener('change', () => {
  document.getElementById('visionTemperatureRow').style.display =
    document.getElementById('cfgVisionProvider').value === 'local' ? '' : 'none';
});

// 将温度行节点移动到"当前显示的 API Key 行"的正后方（DashScope → DashScope Key 行，local → local Key 行）
// 这样温度行始终紧贴对应 provider 的 API Key 设置，而不是固定死在某个位置
function repositionLlmTemperatureRow() {
  const isLocal = document.getElementById('cfgLlmProvider').value === 'local';
  const keyRowId = isLocal ? 'llmLocalKeyRow' : 'llmDashKeyRow';
  const keyRow = document.getElementById(keyRowId);
  const tempRow = document.getElementById('llmTemperatureRow');
  if (!keyRow || !tempRow) return;
  const parent = keyRow.parentNode;
  if (tempRow.nextSibling !== keyRow.nextSibling) {
    parent.insertBefore(tempRow, keyRow.nextSibling);
  }
}

// 采样温度档位：0.0 ~ 1.5（步进 0.1），超 1.5 为高风险区不暴露
// 带分档描述，帮助用户理解各档适用场景
const TEMPERATURE_OPTIONS = (() => {
  const out = [];
  for (let v = 0.0; v <= 1.5 + 0.001; v = +(v + 0.1).toFixed(1)) {
    let label;
    if (v <= 0.3) label = '精确稳定档：结构化输出、工具调用、识别类任务';
    else if (v <= 0.6) label = '平衡档：日常对话、轻度创意、改写';
    else label = '发散档：纯创意写作、头脑风暴、多种风格尝试';
    out.push({ value: v.toFixed(1), label: v.toFixed(1) + '  ' + label });
  }
  return out;
})();

// DashScope API Key 必填标识：对应提供方为 DashScope 云端时，其密钥标签后显示红星
// config = 后端配置字段名（四类密钥分开存储，允许不同值）
// optional = true 表示不做必填星（图像生成可整体停用，Key 可留空=未设置）
const _DASH_KEY_FIELDS = [
  { provider: 'cfgLlmProvider', key: 'cfgLlmDashKey', config: 'llm_dashscope_api_key' },
  { provider: 'cfgEmbProvider', key: 'cfgEmbDashKey', config: 'embedding_dashscope_api_key' },
  { provider: 'cfgVisionProvider', key: 'cfgVisionDashKey', config: 'vision_dashscope_api_key' },
  { provider: 'cfgImgProvider', key: 'cfgImgDashKey', config: 'image_dashscope_api_key', optional: true },
  { provider: 'cfgVideoProvider', key: 'cfgVideoDashKey', config: 'video_dashscope_api_key', optional: true },
];
function syncDashscopeRequired() {
  _DASH_KEY_FIELDS.forEach(f => {
    if (f.optional) {
      document.querySelector('label[for="' + f.key + '"]').classList.remove('required');
      return;
    }
    const need = document.getElementById(f.provider).value === 'dashscope';
    document.querySelector('label[for="' + f.key + '"]').classList.toggle('required', need);
  });
}
// 密钥联动：输入框失去焦点时，把非空值同步填入同组其他为空的密钥框（DashScope 四处 / 本地三处）
// 不用 input 事件：边输入边同步会把打字中间态（前几个字符）固化进其他空框
const _KEY_SYNC_GROUPS = [
  ['cfgLlmDashKey', 'cfgEmbDashKey', 'cfgVisionDashKey', 'cfgImgDashKey', 'cfgVideoDashKey',
   'cfgTtsDashKey'],
  ['cfgLlmLocalKey', 'cfgEmbLocalKey', 'cfgVisionLocalKey'],
];
// DashScope Key 失焦即生效：同步空框后自动保存到后端并刷新四类模型列表。
// _lastAppliedDashKey 记录当前已生效的 key，避免每次失焦都重复提交
let _lastAppliedDashKey = '';
let _dashKeyApplying = null;
async function applyDashscopeKey(v) {
  v = (v || '').trim();
  if (!v || v === _lastAppliedDashKey || v === _dashKeyApplying) return;
  _dashKeyApplying = v;
  try {
    const r = await fetch('/api/config/apply_api_key', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ api_key: v }),
    });
    const j = await r.json().catch(() => ({}));
    if (!j.ok) { showToast(j.message || 'API Key 生效失败', true); return; }
    _lastAppliedDashKey = v;
    // 五类模型下拉统一按新列表重填（保留当前选择；列表为空时回退自定义输入框）
    Object.keys(_MODEL_REFRESH_MAP).forEach(cat => {
      const m = _MODEL_REFRESH_MAP[cat];
      const sel = document.getElementById(m.sel);
      const custom = document.getElementById(m.custom);
      if (sel && custom) _refillModelSelectAfterRefresh(sel, custom, j[m.choices]);
      if (_defaultConfigSnapshot && j[m.choices]) _defaultConfigSnapshot[m.choices] = j[m.choices];
    });
    _refillEditModelSelect(j.image_model_choices);
    showToast(j.refreshed ? 'API Key 已生效，模型列表已自动刷新'
                          : ('API Key 已生效，但模型列表刷新失败：' + (j.message || '')),
              !j.refreshed);
  } catch (e) {
    showToast('API Key 生效失败：' + e.message, true);
  } finally {
    _dashKeyApplying = null;
  }
}
_KEY_SYNC_GROUPS.forEach(group => {
  group.forEach(id => {
    document.getElementById(id).addEventListener('blur', () => {
      const v = document.getElementById(id).value;
      if (!v) return;
      group.forEach(other => {
        if (other !== id && !document.getElementById(other).value) {
          document.getElementById(other).value = v;
        }
      });
      // 仅 DashScope 组（组内第一个元素是大模型 Key）：同步后立即生效并刷新模型列表
      if (group[0] === 'cfgLlmDashKey') applyDashscopeKey(v);
    });
  });
});

// 校验失败红框定位：切到字段所在分类，给 form-row 打 has-error，滚动到可见并聚焦
function markFieldError(el) {
  if (!el) return;
  const row = el.closest('.form-row');
  if (row) row.classList.add('has-error');
  const pane = el.closest('.settings-pane');
  if (pane) switchSettingsTab(pane.dataset.settingsPane);
  el.focus();
  el.scrollIntoView({ block: 'center', behavior: 'smooth' });
}
// 模型字段：下拉选「自定义…」时实际取自定义输入框
function pickModelField(selId, customId) {
  const sel = document.getElementById(selId);
  return sel.value === CUSTOM_OPT ? document.getElementById(customId) : sel;
}
// 用户修改任意字段时即时清除该行的校验红框
['input', 'change'].forEach(evt => {
  document.getElementById('settingsView').addEventListener(evt, (e) => {
    const row = e.target && e.target.closest && e.target.closest('.form-row');
    if (row) row.classList.remove('has-error');
  });
});

// 保存"恢复默认配置"的快照：当前配置值（所有 API Key 置空）
let _defaultConfigSnapshot = null;

// ===== 语音阅读设置 =====
// 引擎音色缓存：切换引擎时立即用缓存刷新下拉，首次访问再向后端拉取
const _ttsVoiceCache = { edge: [], qwen: [], system: [] };

function ttsDefaultVoice(engine) {
  if (engine === 'qwen') return 'Cherry';
  if (engine === 'system') {
    return document.documentElement.classList.contains('is-mac')
      ? 'Tingting' : 'Microsoft Huihui Desktop';
  }
  return 'zh-CN-XiaoxiaoNeural';
}

function ttsRateText(v) {
  const n = Number(v) || 0;
  return (n > 0 ? '+' : '') + n + '%';
}

// 引擎相关的显隐与控件状态：qwen 显示 Key 行并禁用语速滑块
function syncTtsEngineUI() {
  const engine = document.getElementById('cfgTtsEngine').value;
  const keyRow = document.getElementById('ttsDashKeyRow');
  if (keyRow) keyRow.hidden = engine !== 'qwen';
  // qwen3-tts-flash 不支持语速参数，选中该引擎时整行隐藏
  const rateRow = document.getElementById('cfgTtsRateRow');
  if (rateRow) rateRow.hidden = engine === 'qwen';
  const label = document.querySelector('label[for="cfgTtsDashKey"]');
  if (label) label.classList.toggle('required', engine === 'qwen');
}

async function fillTtsVoices(engine, current) {
  const sel = document.getElementById('cfgTtsVoice');
  if (!sel) return;
  let voices = _ttsVoiceCache[engine];
  if (!voices || !voices.length) {
    try {
      const r = await fetch('/api/tts/voices?engine=' + encodeURIComponent(engine));
      const j = await r.json();
      voices = (j.voices || []).map(v => ({ id: v.id, label: v.label || v.id }));
    } catch (e) {
      voices = [];
    }
    _ttsVoiceCache[engine] = voices;
  }
  sel.innerHTML = '';
  voices.forEach(v => {
    const o = document.createElement('option');
    o.value = v.id; o.textContent = v.label;
    sel.appendChild(o);
  });
  const ids = voices.map(v => v.id);
  const want = (current && ids.includes(current)) ? current : ttsDefaultVoice(engine);
  if (want && ids.includes(want)) sel.value = want;
  else if (ids.length) sel.selectedIndex = 0;
}

function updateTtsRangeLabels() {
  const rv = document.getElementById('cfgTtsRateVal');
  const vv = document.getElementById('cfgTtsVolumeVal');
  if (rv) rv.textContent = ttsRateText(document.getElementById('cfgTtsRate').value);
  if (vv) vv.textContent = (document.getElementById('cfgTtsVolume').value || 0) + '%';
}

document.getElementById('cfgTtsEngine').addEventListener('change', async () => {
  const engine = document.getElementById('cfgTtsEngine').value;
  syncTtsEngineUI();
  await fillTtsVoices(engine, document.getElementById('cfgTtsVoice').value);
});
document.getElementById('cfgTtsRate').addEventListener('input', updateTtsRangeLabels);
document.getElementById('cfgTtsVolume').addEventListener('input', updateTtsRangeLabels);

// 试听：按设置页当前控件值（无需先应用）朗读一段固定测试文字
const TTS_TEST_TEXT = '你好，我是语音阅读测试。当前选择的引擎、音色、语速和音量都已生效，你可以根据这段朗读效果决定是否应用设置。';
document.getElementById('btnTtsTest').addEventListener('click', () => {
  if (!window.ttsTogglePreview) return;
  const cfg = {
    tts_engine: document.getElementById('cfgTtsEngine').value,
    tts_voice: document.getElementById('cfgTtsVoice').value,
    tts_rate: Number(document.getElementById('cfgTtsRate').value) || 0,
    tts_volume: Number(document.getElementById('cfgTtsVolume').value),
  };
  window.ttsTogglePreview(document.getElementById('btnTtsTest'), cfg, TTS_TEST_TEXT);
});

// 打开设置：拉取当前配置并填充表单
async function openSettings() {
  showSettingsView();
  // 清除上次校验遗留的红框
  document.querySelectorAll('#settingsView .form-row.has-error').forEach(r => r.classList.remove('has-error'));
  const dsKeys = _DASH_KEY_FIELDS.map(f => document.getElementById(f.key));
  const tv = document.getElementById('cfgTavilyKey');
  const cs = document.getElementById('cfgChunkSize');
  const ov = document.getElementById('cfgOverlap');
  const lm = document.getElementById('cfgLlmModel');
  const lmc = document.getElementById('cfgLlmModelCustom');
  const em = document.getElementById('cfgEmbModel');
  const emc = document.getElementById('cfgEmbModelCustom');
  const vm = document.getElementById('cfgVisionModel');
  const vmc = document.getElementById('cfgVisionModelCustom');
  const im = document.getElementById('cfgImgModel');
  const imc = document.getElementById('cfgImgModelCustom');
  const vdm = document.getElementById('cfgVideoModel');
  const vdmc = document.getElementById('cfgVideoModelCustom');
  const wk = document.getElementById('cfgWorkers');
  const wkc = document.getElementById('cfgWorkersCustom');
  document.getElementById('embChangedHint').style.display = 'none';
  dsKeys.forEach(el => { el.value = ''; }); tv.value = ''; cs.value = '500'; ov.value = '0.1';  // 先置默认，避免加载失败时残留旧输入
  document.getElementById('cfgExposeNetwork').checked = false;
  document.getElementById('cfgVersion').textContent = 'v1.0.0';
  fillModelSelect(lm, lmc, [], ''); fillModelSelect(em, emc, [], ''); fillModelSelect(vm, vmc, [], ''); fillModelSelect(wk, wkc, [], '');
  fillModelSelect(im, imc, [], '', true);
  fillModelSelect(vdm, vdmc, [], '', true);
  fillModelSelect(document.getElementById('cfgImgEditModel'),
                  document.getElementById('cfgImgEditModelCustom'), [], '', true, '（未设置）');
  fillChoiceSelect(document.getElementById('cfgImgGenTimeout'), IMAGE_TIMEOUT_CHOICES, 300, fmtImageTimeoutChoice);
  fillChoiceSelect(document.getElementById('cfgImgEditTimeout'), IMAGE_TIMEOUT_CHOICES, 300, fmtImageTimeoutChoice);
  fillChoiceSelect(document.getElementById('cfgVideoSubmitTimeout'), VIDEO_SUBMIT_TIMEOUT_CHOICES, 600, fmtImageTimeoutChoice);
  fillChoiceSelect(document.getElementById('cfgVideoTimeout'), VIDEO_TIMEOUT_CHOICES, 1800, fmtImageTimeoutChoice);
  fillChoiceSelect(document.getElementById('cfgVideoComfyGenTimeout'), VIDEO_TIMEOUT_CHOICES, 1800, fmtImageTimeoutChoice);
  fillChoiceSelect(document.getElementById('cfgVideoComfySubmitTimeout'), VIDEO_COMFY_SUBMIT_TIMEOUT_CHOICES, 60, fmtImageTimeoutChoice);
  fillChoiceSelect(document.getElementById('cfgAudioSplitSeconds'), AUDIO_SPLIT_CHOICES, 0, fmtAudioSplitChoice);
  fillChoiceSelect(document.getElementById('cfgVideoUpscaleChunk720p'), UPSCALE_CHUNK_CHOICES,
                   UPSCALE_CHUNK_DEFAULT_720P, v => fmtChunkChoice(v, UPSCALE_CHUNK_DEFAULT_720P));
  fillChoiceSelect(document.getElementById('cfgVideoUpscaleChunk1080p'), UPSCALE_CHUNK_CHOICES,
                   UPSCALE_CHUNK_DEFAULT_1080P, v => fmtChunkChoice(v, UPSCALE_CHUNK_DEFAULT_1080P));
  fillColorStyleSelect(document.getElementById('cfgImageColorStyle'), [], 'natural');
  fillColorStyleSelect(document.getElementById('cfgVideoColorStyle'), [], 'natural');
  // 语音阅读：先置默认值，避免加载失败时残留旧输入
  document.getElementById('cfgTtsEngine').value = 'edge';
  document.getElementById('cfgTtsRate').value = '0';
  document.getElementById('cfgTtsVolume').value = '100';
  document.getElementById('cfgTtsDashKey').value = '';
  fillTtsVoices('edge', '');
  syncTtsEngineUI();
  updateTtsRangeLabels();
  document.getElementById('cfgMaxTurns').innerHTML = '';
  document.getElementById('cfgMaxTokens').innerHTML = '';
  try {
    const r = await fetch('/api/config');
    const j = await r.json();
    const c = j.config || {};
    _DASH_KEY_FIELDS.forEach(f => { document.getElementById(f.key).value = c[f.config] || ''; });
    // 记录当前已生效的 DashScope Key：失焦自动生效时与旧值相同则跳过
    _lastAppliedDashKey = (c.llm_dashscope_api_key || '').trim();
    tv.value = c.tavily_api_key || '';
    cs.value = String(c.chunk_size || 500);
    ov.value = String(c.chunk_overlap_ratio != null ? c.chunk_overlap_ratio : 0.1);
    document.getElementById('cfgThreshold').value = String(c.retrieval_threshold != null ? c.retrieval_threshold : 0.3);
    document.getElementById('cfgBm25Weight').value = String(c.hybrid_bm25_weight != null ? c.hybrid_bm25_weight : 0.5);
    fillModelSelect(lm, lmc, j.llm_model_choices || [], providerModel(c, 'llm', 'dashscope'));
    fillModelSelect(em, emc, j.embedding_model_choices || [], providerModel(c, 'embedding', 'dashscope'));
    fillModelSelect(vm, vmc, j.vision_model_choices || [], providerModel(c, 'vision', 'dashscope'));
    fillModelSelect(im, imc, j.image_model_choices || [], c.image_model || '', true);
    fillModelSelect(vdm, vdmc, j.video_model_choices || [], c.video_model || '', true);
    fillModelSelect(document.getElementById('cfgImgEditModel'),
                    document.getElementById('cfgImgEditModelCustom'),
                    j.image_model_choices || [], c.image_edit_model || '',
                    true, '（未设置）');
    fillModelSelect(wk, wkc, (j.rebuild_worker_choices || []).map(String), String(c.rebuild_max_workers || 8));
    fillChoiceSelect(document.getElementById('cfgMaxTurns'), j.agent_max_turns_choices || [], c.agent_max_turns || 50);
    fillChoiceSelect(document.getElementById('cfgCompactionTimeout'),
                     j.agent_compaction_timeout_choices || COMPACTION_TIMEOUT_CHOICES,
                     c.agent_compaction_timeout_min || 5, fmtMinuteChoice);
    fillChoiceSelect(document.getElementById('cfgMaxTokens'), j.llm_max_tokens_choices || [], c.llm_max_tokens || 8192, fmtTokenChoice);
    fillChoiceSelect(document.getElementById('cfgImgGenTimeout'),
                     j.image_timeout_choices || IMAGE_TIMEOUT_CHOICES,
                     c.image_gen_timeout || 300, fmtImageTimeoutChoice);
    fillChoiceSelect(document.getElementById('cfgImgEditTimeout'),
                     j.image_timeout_choices || IMAGE_TIMEOUT_CHOICES,
                     c.image_edit_timeout || 300, fmtImageTimeoutChoice);
    document.getElementById('cfgImgProvider').value =
      c.image_provider === 'comfyui' ? 'comfyui' : 'dashscope';
    document.getElementById('cfgComfyBaseUrl').value = c.image_comfy_base_url || '';
    document.getElementById('cfgComfyPE').value = c.image_comfy_enable_pe ? 'true' : 'false';
    fillChoiceSelect(document.getElementById('cfgComfyGenTimeout'),
                     j.image_timeout_choices || IMAGE_TIMEOUT_CHOICES,
                     c.image_comfy_gen_timeout || 300, fmtImageTimeoutChoice);
    fillChoiceSelect(document.getElementById('cfgComfyEditTimeout'),
                     j.image_timeout_choices || IMAGE_TIMEOUT_CHOICES,
                     c.image_comfy_edit_timeout || 300, fmtImageTimeoutChoice);
    await refreshComfyTemplates(c.image_comfy_template_t2i || '',
                                c.image_comfy_template_i2i || '');
    syncImageProviderUI(c.image_provider);
    document.getElementById('cfgVideoProvider').value =
      c.video_provider === 'comfyui' ? 'comfyui' : 'dashscope';
    document.getElementById('cfgVideoComfyBaseUrl').value =
      c.video_comfy_base_url || '';
    fillChoiceSelect(document.getElementById('cfgVideoComfyGenTimeout'),
                     j.video_comfy_gen_timeout_choices || VIDEO_TIMEOUT_CHOICES,
                     c.video_comfy_gen_timeout || 1800, fmtImageTimeoutChoice);
    fillChoiceSelect(document.getElementById('cfgVideoComfySubmitTimeout'),
                     j.video_comfy_submit_timeout_choices || VIDEO_COMFY_SUBMIT_TIMEOUT_CHOICES,
                     c.video_comfy_submit_timeout || 60, fmtImageTimeoutChoice);
    fillChoiceSelect(document.getElementById('cfgVideoUpscaleGenTimeout'),
                     j.video_upscale_gen_timeout_choices || VIDEO_TIMEOUT_CHOICES,
                     c.video_upscale_gen_timeout || 3600, fmtImageTimeoutChoice);
    fillChoiceSelect(document.getElementById('cfgVideoUpscaleSubmitTimeout'),
                     j.video_upscale_submit_timeout_choices || VIDEO_COMFY_SUBMIT_TIMEOUT_CHOICES,
                     c.video_upscale_submit_timeout || 60, fmtImageTimeoutChoice);
    await refreshVideoComfyTemplates(c.video_comfy_template_t2v || '',
                                     c.video_comfy_template_fl2v || '',
                                     c.video_comfy_template_ref2v || '',
                                     c.video_comfy_template_upscale || '');
    syncVideoProviderUI(c.video_provider);
    fillChoiceSelect(document.getElementById('cfgVideoSubmitTimeout'),
                     j.video_submit_timeout_choices || VIDEO_SUBMIT_TIMEOUT_CHOICES,
                     c.video_submit_timeout || 600, fmtImageTimeoutChoice);
    fillChoiceSelect(document.getElementById('cfgVideoTimeout'),
                     j.video_timeout_choices || VIDEO_TIMEOUT_CHOICES,
                     c.video_gen_timeout || 1800, fmtImageTimeoutChoice);
    fillChoiceSelect(document.getElementById('cfgAudioSplitSeconds'),
                     j.audio_split_seconds_choices || AUDIO_SPLIT_CHOICES,
                     c.audio_split_seconds || 0, fmtAudioSplitChoice);
    fillChoiceSelect(document.getElementById('cfgVideoUpscaleChunk720p'),
                     j.upscale_chunk_choices || UPSCALE_CHUNK_CHOICES,
                     c.video_upscale_chunk_720p || UPSCALE_CHUNK_DEFAULT_720P,
                     v => fmtChunkChoice(v, UPSCALE_CHUNK_DEFAULT_720P));
    fillChoiceSelect(document.getElementById('cfgVideoUpscaleChunk1080p'),
                     j.upscale_chunk_choices || UPSCALE_CHUNK_CHOICES,
                     c.video_upscale_chunk_1080p || UPSCALE_CHUNK_DEFAULT_1080P,
                     v => fmtChunkChoice(v, UPSCALE_CHUNK_DEFAULT_1080P));
    fillColorStyleSelect(document.getElementById('cfgImageColorStyle'),
                         j.color_style_choices || [], c.image_color_style || 'natural');
    fillColorStyleSelect(document.getElementById('cfgVideoColorStyle'),
                         j.color_style_choices || [], c.video_color_style || 'natural');
    // 语音阅读：引擎 / 音色 / 语速 / 音量 / 专用 Key
    document.getElementById('cfgTtsEngine').value = c.tts_engine || 'edge';
    document.getElementById('cfgTtsRate').value = String(c.tts_rate != null ? c.tts_rate : 0);
    document.getElementById('cfgTtsVolume').value = String(c.tts_volume != null ? c.tts_volume : 100);
    document.getElementById('cfgTtsDashKey').value = c.tts_dashscope_api_key || '';
    if (window.ttsUpdateConfig) window.ttsUpdateConfig(c);
    syncTtsEngineUI();
    updateTtsRangeLabels();
    await fillTtsVoices(document.getElementById('cfgTtsEngine').value, c.tts_voice || '');
    // 阿里云 OSS 媒体托管（可选）
    document.getElementById('cfgOssAccessKeyId').value = c.oss_access_key_id || '';
    document.getElementById('cfgOssAccessKeySecret').value = c.oss_access_key_secret || '';
    document.getElementById('cfgOssBucket').value = c.oss_bucket || '';
    await initOssEndpoints(c.oss_endpoint || '');
    document.getElementById('ossStatus').textContent = '';
    // 提供方与本地连接信息
    document.getElementById('cfgLlmProvider').value = c.llm_provider || 'dashscope';
    document.getElementById('cfgEmbProvider').value = c.embedding_provider || 'dashscope';
    document.getElementById('cfgLlmLocalModel').value = providerModel(c, 'llm', 'local');
    document.getElementById('cfgEmbLocalModel').value = providerModel(c, 'embedding', 'local');
    document.getElementById('cfgLlmBaseUrl').value = c.llm_local_base_url || '';
    document.getElementById('cfgLlmLocalKey').value = c.llm_local_api_key || '';
    document.getElementById('cfgEmbBaseUrl').value = c.embedding_local_base_url || '';
    document.getElementById('cfgEmbLocalKey').value = c.embedding_local_api_key || '';
    document.getElementById('cfgVisionProvider').value = c.vision_provider || 'dashscope';
    document.getElementById('cfgVisionLocalModel').value = providerModel(c, 'vision', 'local');
    document.getElementById('cfgVisionBaseUrl').value = c.vision_local_base_url || '';
    document.getElementById('cfgVisionLocalKey').value = c.vision_local_api_key || '';
    document.getElementById('cfgSystemPrompt').value = c.system_prompt || '';
    document.getElementById('cfgAgentsMdEnabled').checked = !!c.agents_md_enabled;
    document.getElementById('cfgMemoryEnabled').checked = !!c.memory_enabled;
    document.getElementById('cfgMemoryAutoEnabled').checked = !!c.memory_auto_enabled;
    document.getElementById('cfgMemoryIdleDelay').value = String(c.memory_idle_delay ?? 30);
    document.getElementById('cfgMemoryMinInterval').value = String(c.memory_min_interval ?? 120);
    _syncMemorySwitchState();
    // 采样温度：LLM（主+辅助共用）、Vision（仅 local 端点）
    fillChoiceSelect(document.getElementById('cfgLlmTemperature'),
                     TEMPERATURE_OPTIONS.map(o => o.value),
                     (c.llm_temperature != null ? c.llm_temperature : 0.1),
                     v => TEMPERATURE_OPTIONS.find(o => o.value === String(v))?.label || String(v));
    fillChoiceSelect(document.getElementById('cfgVisionTemperature'),
                     TEMPERATURE_OPTIONS.map(o => o.value),
                     (c.vision_temperature != null ? c.vision_temperature : 0.2),
                     v => TEMPERATURE_OPTIONS.find(o => o.value === String(v))?.label || String(v));
    // 版本号 / 暴露到网络开关 / 局域网访问地址
    document.getElementById('cfgVersion').textContent = j.version || 'v1.0.0';
    document.getElementById('cfgExposeNetwork').checked = !!c.expose_network;
    document.getElementById('cfgLanUrl').textContent =
      'http://' + (j.lan_ip || '127.0.0.1') + ':' + (location.port || '50051');
    syncProviderUI('cfgLlmProvider', 'llmModelRow', 'llmDashKeyRow', ['llmLocalModelRow', 'llmLocalUrlRow', 'llmLocalKeyRow']);
    syncProviderUI('cfgEmbProvider', 'embModelRow', 'embDashKeyRow', ['embLocalModelRow', 'embLocalUrlRow', 'embLocalKeyRow']);
    syncProviderUI('cfgVisionProvider', 'visionModelRow', 'visionDashKeyRow', ['visionLocalModelRow', 'visionLocalUrlRow', 'visionLocalKeyRow']);
    // Vision temperature 仅 local 端点生效
    document.getElementById('visionTemperatureRow').style.display =
      (c.vision_provider || 'dashscope') === 'local' ? '' : 'none';
    // LLM 温度行始终显示（DashScope / local 都支持），并移动到当前显示的 API Key 行后面
    document.getElementById('llmTemperatureRow').style.display = '';
    repositionLlmTemperatureRow();
    syncDashscopeRequired();
    // 以当前配置为"默认配置"快照（所有 API Key 置空），供"恢复默认配置"按钮使用
    _defaultConfigSnapshot = {
      llm_dashscope_api_key: '',
      embedding_dashscope_api_key: '',
      vision_dashscope_api_key: '',
      tavily_api_key: '',
      chunk_size: c.chunk_size || 500,
      chunk_overlap_ratio: c.chunk_overlap_ratio != null ? c.chunk_overlap_ratio : 0.1,
      llm_provider: c.llm_provider || 'dashscope',
      llm_model: c.llm_model || '',
      llm_model_dashscope: providerModel(c, 'llm', 'dashscope'),
      llm_model_local: providerModel(c, 'llm', 'local'),
      embedding_provider: c.embedding_provider || 'dashscope',
      embedding_model: c.embedding_model || '',
      embedding_model_dashscope: providerModel(c, 'embedding', 'dashscope'),
      embedding_model_local: providerModel(c, 'embedding', 'local'),
      llm_local_base_url: c.llm_local_base_url || '',
      llm_local_api_key: '',
      embedding_local_base_url: c.embedding_local_base_url || '',
      embedding_local_api_key: '',
      vision_provider: c.vision_provider || 'dashscope',
      vision_model: c.vision_model || '',
      vision_model_dashscope: providerModel(c, 'vision', 'dashscope'),
      vision_model_local: providerModel(c, 'vision', 'local'),
      vision_local_base_url: c.vision_local_base_url || '',
      vision_local_api_key: '',
      image_provider: 'dashscope',
      image_model: 'qwen-image-3.0-pro',
      image_edit_model: 'qwen-image-3.0-pro',
      image_dashscope_api_key: '',
      image_gen_timeout: 300,
      image_edit_timeout: 300,
      image_comfy_base_url: 'http://127.0.0.1:8188',
      image_comfy_template_t2i: 'minimax_h3_image_t2i',
      image_comfy_template_i2i: 'minimax_h3_image_edit',
      image_comfy_enable_pe: false,
      image_comfy_gen_timeout: 300,
      image_comfy_edit_timeout: 300,
      video_provider: 'dashscope',
      video_model: 'wan3.0-video',
      video_dashscope_api_key: '',
      video_gen_timeout: 1800,
      video_submit_timeout: 600,
      video_comfy_base_url: 'http://127.0.0.1:8188',
      video_comfy_template_t2v: 'minimax_h3_video_t2v',
      video_comfy_template_fl2v: 'minimax_h3_video_fl2v',
      video_comfy_template_ref2v: 'minimax_h3_video_ref2v',
      video_comfy_gen_timeout: 1800,
      video_comfy_submit_timeout: 60,
      video_comfy_template_upscale: 'seedvr2_video_upscale',
      video_upscale_gen_timeout: 3600,
      video_upscale_submit_timeout: 60,
      video_upscale_chunk_720p: 109,
      video_upscale_chunk_1080p: 73,
      image_color_style: 'natural',
      video_color_style: 'natural',
      audio_split_seconds: 0,
      tts_engine: 'edge',
      tts_voice: 'zh-CN-XiaoxiaoNeural',
      tts_rate: 0,
      tts_volume: 100,
      tts_dashscope_api_key: '',
      oss_access_key_id: '',
      oss_access_key_secret: '',
      oss_bucket: 'cat-workshop-media',
      oss_endpoint: 'oss-cn-beijing.aliyuncs.com',
      rebuild_max_workers: c.rebuild_max_workers || 8,
      agent_max_turns: c.agent_max_turns || 50,
      agent_compaction_timeout_min: c.agent_compaction_timeout_min || 5,
      llm_max_tokens: c.llm_max_tokens || 8192,
      retrieval_threshold: c.retrieval_threshold != null ? c.retrieval_threshold : 0.3,
      hybrid_bm25_weight: c.hybrid_bm25_weight != null ? c.hybrid_bm25_weight : 0.5,
      llm_temperature: c.llm_temperature != null ? c.llm_temperature : 0.1,
      vision_temperature: c.vision_temperature != null ? c.vision_temperature : 0.2,
      system_prompt: c.system_prompt || '',
      agents_md_enabled: false,
      memory_enabled: false,
      memory_auto_enabled: false,
      expose_network: false,
      llm_model_choices: j.llm_model_choices || [],
      embedding_model_choices: j.embedding_model_choices || [],
      vision_model_choices: j.vision_model_choices || [],
      image_model_choices: j.image_model_choices || [],
      video_model_choices: j.video_model_choices || [],
      image_timeout_choices: j.image_timeout_choices || IMAGE_TIMEOUT_CHOICES,
      video_timeout_choices: j.video_timeout_choices || VIDEO_TIMEOUT_CHOICES,
      video_submit_timeout_choices: j.video_submit_timeout_choices || VIDEO_SUBMIT_TIMEOUT_CHOICES,
      video_comfy_gen_timeout_choices: j.video_comfy_gen_timeout_choices || VIDEO_TIMEOUT_CHOICES,
      video_comfy_submit_timeout_choices: j.video_comfy_submit_timeout_choices || VIDEO_COMFY_SUBMIT_TIMEOUT_CHOICES,
      audio_split_seconds_choices: j.audio_split_seconds_choices || AUDIO_SPLIT_CHOICES,
      upscale_chunk_choices: j.upscale_chunk_choices || UPSCALE_CHUNK_CHOICES,
      color_style_choices: (j.color_style_choices && j.color_style_choices.length)
        ? j.color_style_choices : COLOR_STYLE_CHOICES_FALLBACK,
      rebuild_worker_choices: j.rebuild_worker_choices || [],
      agent_max_turns_choices: j.agent_max_turns_choices || [],
      agent_compaction_timeout_choices: j.agent_compaction_timeout_choices || COMPACTION_TIMEOUT_CHOICES,
      llm_max_tokens_choices: j.llm_max_tokens_choices || [],
    };
  } catch (e) {
    console.error('[设置] 加载配置失败', e);
    showToast('加载配置失败', 'error');
  }
}

// 恢复默认配置：将表单各字段重置为打开设置时的快照值（API Key 已置空）
async function resetToDefaultConfig() {
  if (!_defaultConfigSnapshot) { showToast('默认配置未加载', true); return; }
  const d = _defaultConfigSnapshot;
  const lm = document.getElementById('cfgLlmModel');
  const lmc = document.getElementById('cfgLlmModelCustom');
  const em = document.getElementById('cfgEmbModel');
  const emc = document.getElementById('cfgEmbModelCustom');
  const vm = document.getElementById('cfgVisionModel');
  const vmc = document.getElementById('cfgVisionModelCustom');
  const im = document.getElementById('cfgImgModel');
  const imc = document.getElementById('cfgImgModelCustom');
  const vdm = document.getElementById('cfgVideoModel');
  const vdmc = document.getElementById('cfgVideoModelCustom');
  const wk = document.getElementById('cfgWorkers');
  const wkc = document.getElementById('cfgWorkersCustom');
  _DASH_KEY_FIELDS.forEach(f => { document.getElementById(f.key).value = d[f.config]; });
  document.getElementById('cfgTavilyKey').value = d.tavily_api_key;
  document.getElementById('cfgChunkSize').value = String(d.chunk_size);
  document.getElementById('cfgOverlap').value = String(d.chunk_overlap_ratio);
  fillModelSelect(lm, lmc, d.llm_model_choices, d.llm_model_dashscope);
  fillModelSelect(em, emc, d.embedding_model_choices, d.embedding_model_dashscope);
  fillModelSelect(vm, vmc, d.vision_model_choices, d.vision_model_dashscope);
  fillModelSelect(im, imc, d.image_model_choices, d.image_model, true);
  fillModelSelect(vdm, vdmc, d.video_model_choices, d.video_model, true);
  fillModelSelect(document.getElementById('cfgImgEditModel'),
                  document.getElementById('cfgImgEditModelCustom'),
                  d.image_model_choices, d.image_edit_model, true, '（未设置）');
  fillModelSelect(wk, wkc, d.rebuild_worker_choices.map(String), String(d.rebuild_max_workers));
  fillChoiceSelect(document.getElementById('cfgMaxTurns'), d.agent_max_turns_choices, d.agent_max_turns);
  fillChoiceSelect(document.getElementById('cfgCompactionTimeout'),
                   d.agent_compaction_timeout_choices, d.agent_compaction_timeout_min,
                   fmtMinuteChoice);
  fillChoiceSelect(document.getElementById('cfgMaxTokens'), d.llm_max_tokens_choices, d.llm_max_tokens, fmtTokenChoice);
  fillChoiceSelect(document.getElementById('cfgImgGenTimeout'),
                   d.image_timeout_choices, d.image_gen_timeout, fmtImageTimeoutChoice);
  fillChoiceSelect(document.getElementById('cfgImgEditTimeout'),
                   d.image_timeout_choices, d.image_edit_timeout, fmtImageTimeoutChoice);
  fillChoiceSelect(document.getElementById('cfgVideoSubmitTimeout'),
                   d.video_submit_timeout_choices, d.video_submit_timeout, fmtImageTimeoutChoice);
  fillChoiceSelect(document.getElementById('cfgVideoTimeout'),
                   d.video_timeout_choices, d.video_gen_timeout, fmtImageTimeoutChoice);
  fillChoiceSelect(document.getElementById('cfgVideoComfyGenTimeout'),
                   d.video_comfy_gen_timeout_choices, d.video_comfy_gen_timeout,
                   fmtImageTimeoutChoice);
  fillChoiceSelect(document.getElementById('cfgVideoComfySubmitTimeout'),
                   d.video_comfy_submit_timeout_choices, d.video_comfy_submit_timeout,
                   fmtImageTimeoutChoice);
  fillChoiceSelect(document.getElementById('cfgVideoUpscaleGenTimeout'),
                   d.video_upscale_gen_timeout_choices, d.video_upscale_gen_timeout,
                   fmtImageTimeoutChoice);
  fillChoiceSelect(document.getElementById('cfgVideoUpscaleSubmitTimeout'),
                   d.video_upscale_submit_timeout_choices, d.video_upscale_submit_timeout,
                   fmtImageTimeoutChoice);
  fillChoiceSelect(document.getElementById('cfgAudioSplitSeconds'),
                   d.audio_split_seconds_choices, d.audio_split_seconds, fmtAudioSplitChoice);
  fillChoiceSelect(document.getElementById('cfgVideoUpscaleChunk720p'),
                   d.upscale_chunk_choices, d.video_upscale_chunk_720p,
                   v => fmtChunkChoice(v, UPSCALE_CHUNK_DEFAULT_720P));
  fillChoiceSelect(document.getElementById('cfgVideoUpscaleChunk1080p'),
                   d.upscale_chunk_choices, d.video_upscale_chunk_1080p,
                   v => fmtChunkChoice(v, UPSCALE_CHUNK_DEFAULT_1080P));
  fillColorStyleSelect(document.getElementById('cfgImageColorStyle'),
                       d.color_style_choices, d.image_color_style);
  fillColorStyleSelect(document.getElementById('cfgVideoColorStyle'),
                       d.color_style_choices, d.video_color_style);
  document.getElementById('cfgTtsEngine').value = d.tts_engine;
  document.getElementById('cfgTtsRate').value = String(d.tts_rate);
  document.getElementById('cfgTtsVolume').value = String(d.tts_volume);
  document.getElementById('cfgTtsDashKey').value = d.tts_dashscope_api_key;
  syncTtsEngineUI();
  updateTtsRangeLabels();
  await fillTtsVoices(d.tts_engine, d.tts_voice);
  document.getElementById('cfgOssAccessKeyId').value = d.oss_access_key_id;
  document.getElementById('cfgOssAccessKeySecret').value = d.oss_access_key_secret;
  document.getElementById('cfgOssBucket').value = d.oss_bucket;
  await initOssEndpoints(d.oss_endpoint || '');
  document.getElementById('ossStatus').textContent = '';
  document.getElementById('cfgLlmProvider').value = d.llm_provider;
  document.getElementById('cfgEmbProvider').value = d.embedding_provider;
  document.getElementById('cfgLlmLocalModel').value = d.llm_model_local;
  document.getElementById('cfgEmbLocalModel').value = d.embedding_model_local;
  document.getElementById('cfgLlmBaseUrl').value = d.llm_local_base_url;
  document.getElementById('cfgLlmLocalKey').value = d.llm_local_api_key;
  document.getElementById('cfgEmbBaseUrl').value = d.embedding_local_base_url;
  document.getElementById('cfgEmbLocalKey').value = d.embedding_local_api_key;
  document.getElementById('cfgVisionProvider').value = d.vision_provider;
  document.getElementById('cfgVisionLocalModel').value = d.vision_model_local;
  document.getElementById('cfgVisionBaseUrl').value = d.vision_local_base_url;
  document.getElementById('cfgVisionLocalKey').value = d.vision_local_api_key;
  document.getElementById('cfgImgProvider').value = d.image_provider;
  document.getElementById('cfgComfyBaseUrl').value = d.image_comfy_base_url;
  document.getElementById('cfgComfyPE').value = d.image_comfy_enable_pe ? 'true' : 'false';
  fillChoiceSelect(document.getElementById('cfgComfyGenTimeout'),
                   d.image_timeout_choices, d.image_comfy_gen_timeout, fmtImageTimeoutChoice);
  fillChoiceSelect(document.getElementById('cfgComfyEditTimeout'),
                   d.image_timeout_choices, d.image_comfy_edit_timeout, fmtImageTimeoutChoice);
  refreshComfyTemplates(d.image_comfy_template_t2i, d.image_comfy_template_i2i);
  syncImageProviderUI(d.image_provider);
  document.getElementById('cfgVideoProvider').value = d.video_provider;
  document.getElementById('cfgVideoComfyBaseUrl').value = d.video_comfy_base_url;
  refreshVideoComfyTemplates(d.video_comfy_template_t2v,
                             d.video_comfy_template_fl2v,
                             d.video_comfy_template_ref2v,
                             d.video_comfy_template_upscale);
  syncVideoProviderUI(d.video_provider);
  document.getElementById('cfgSystemPrompt').value = d.system_prompt;
  document.getElementById('cfgAgentsMdEnabled').checked = !!d.agents_md_enabled;
  document.getElementById('cfgMemoryEnabled').checked = !!d.memory_enabled;
  document.getElementById('cfgMemoryAutoEnabled').checked = !!d.memory_auto_enabled;
  document.getElementById('cfgMemoryIdleDelay').value = String(d.memory_idle_delay ?? 30);
  document.getElementById('cfgMemoryMinInterval').value = String(d.memory_min_interval ?? 120);
  _syncMemorySwitchState();
  document.getElementById('cfgExposeNetwork').checked = !!d.expose_network;
  document.getElementById('cfgThreshold').value = String(d.retrieval_threshold != null ? d.retrieval_threshold : 0.3);
  document.getElementById('cfgBm25Weight').value = String(d.hybrid_bm25_weight != null ? d.hybrid_bm25_weight : 0.5);
  fillChoiceSelect(document.getElementById('cfgLlmTemperature'),
                   TEMPERATURE_OPTIONS.map(o => o.value),
                   d.llm_temperature != null ? d.llm_temperature : 0.1,
                   v => TEMPERATURE_OPTIONS.find(o => o.value === String(v))?.label || String(v));
  fillChoiceSelect(document.getElementById('cfgVisionTemperature'),
                   TEMPERATURE_OPTIONS.map(o => o.value),
                   d.vision_temperature != null ? d.vision_temperature : 0.2,
                   v => TEMPERATURE_OPTIONS.find(o => o.value === String(v))?.label || String(v));
  syncProviderUI('cfgLlmProvider', 'llmModelRow', 'llmDashKeyRow', ['llmLocalModelRow', 'llmLocalUrlRow', 'llmLocalKeyRow']);
  syncProviderUI('cfgEmbProvider', 'embModelRow', 'embDashKeyRow', ['embLocalModelRow', 'embLocalUrlRow', 'embLocalKeyRow']);
  syncProviderUI('cfgVisionProvider', 'visionModelRow', 'visionDashKeyRow', ['visionLocalModelRow', 'visionLocalUrlRow', 'visionLocalKeyRow']);
  document.getElementById('visionTemperatureRow').style.display =
    (d.vision_provider || 'dashscope') === 'local' ? '' : 'none';
  document.getElementById('llmTemperatureRow').style.display = '';
  repositionLlmTemperatureRow();
  syncDashscopeRequired();
  showToast('已恢复默认配置，记得点击「应用」保存');
}

// ===== 模型列表刷新：从 DashScope 拉取最新可用模型（三个按钮各自刷新对应类别）=====
// 列表更新后回填对应下拉：当前选中模型仍在新列表中则保持不变，否则选列表第一项；
// 列表被清空（未设 API Key）时回退到"自定义…"输入框。网络失败保留原列表不动。
const _MODEL_REFRESH_MAP = {
  llm:       { sel: 'cfgLlmModel',    custom: 'cfgLlmModelCustom',    choices: 'llm_model_choices' },
  embedding: { sel: 'cfgEmbModel',    custom: 'cfgEmbModelCustom',    choices: 'embedding_model_choices' },
  vision:    { sel: 'cfgVisionModel', custom: 'cfgVisionModelCustom', choices: 'vision_model_choices' },
  image:     { sel: 'cfgImgModel',    custom: 'cfgImgModelCustom',    choices: 'image_model_choices' },
  video:     { sel: 'cfgVideoModel',  custom: 'cfgVideoModelCustom',  choices: 'video_model_choices' },
};

function _refillModelSelectAfterRefresh(sel, custom, newList) {
  const current = getModelValue(sel, custom);
  const choices = newList || [];
  const isOptional = sel && (sel.id === 'cfgImgModel' || sel.id === 'cfgVideoModel');
  // 图像/视频生成模型非必选：原本留空则继续保持留空，不自动选中第一个模型
  const effective = (current && choices.includes(current)) ? current
    : (isOptional && !current) ? '' : (choices[0] || '');
  fillModelSelect(sel, custom, choices, effective, isOptional);
}

// 图生图模型下拉复用同一份图像模型候选；空值保持为空（未设置），不自动选第一个
function _refillEditModelSelect(newList) {
  const sel = document.getElementById('cfgImgEditModel');
  const custom = document.getElementById('cfgImgEditModelCustom');
  if (!sel) return;
  fillModelSelect(sel, custom, newList || [], getModelValue(sel, custom),
                  true, '（未设置）');
}

// ===== 图像提供方：DashScope 与 ComfyUI 字段互斥显隐 =====
function syncImageProviderUI(provider) {
  const p = provider || document.getElementById('cfgImgProvider').value;
  const isComfy = p === 'comfyui';
  document.getElementById('imgDashFields').hidden = isComfy;
  document.getElementById('imgComfyFields').hidden = !isComfy;
  syncDashscopeRequired();
}

// ===== 视频提供方：DashScope 与 ComfyUI 字段互斥显隐 =====
function syncVideoProviderUI(provider) {
  const p = provider || document.getElementById('cfgVideoProvider').value;
  const isComfy = p === 'comfyui';
  document.getElementById('videoDashFields').hidden = isComfy;
  document.getElementById('videoComfyFields').hidden = !isComfy;
  syncDashscopeRequired();
}

// ===== ComfyUI 工作流模板：列表 / 下拉 / 导入 / 复制 / 恢复 / 删除 =====
let _comfyTemplates = [];

function _fillComfyTemplateSelect(sel, list, current) {
  const currentId = String(current || '');
  const items = (list || []).slice();
  if (currentId && !items.some(t => t.id === currentId)) {
    items.unshift({ id: currentId, name: currentId + '（缺失）', task: '' });
  }
  sel.innerHTML = '';
  if (!items.length) {
    const opt = document.createElement('option');
    opt.value = '';
    opt.textContent = '未找到可用的 ComfyUI 模板';
    sel.appendChild(opt);
    return;
  }
  items.forEach(t => {
    const opt = document.createElement('option');
    opt.value = t.id;
    opt.textContent = t.name + (t.source === 'builtin' ? '（内置）' : '');
    sel.appendChild(opt);
  });
  const ids = items.map(t => t.id);
  sel.value = currentId && ids.includes(currentId) ? currentId : ids[0];
}

function _comfyRefText(t) {
  if (!t) return '';
  if (!('reference' in t)) return '参考图能力：按模板已连接槽位';
  if (t.reference === null) return '参考图：当前模板不支持';
  const max = t.reference && t.reference.max;
  return max ? ('参考图：最多 ' + max + ' 张') : '参考图能力：按模板已连接槽位';
}

function _comfyAudioText(t) {
  if (!t || t.media !== 'video') return '';
  if (!('audio' in t) || t.audio === null) return '参考音频：不支持';
  const max = t.audio && t.audio.max;
  return max ? ('参考音频：最多 ' + max + ' 段') : '参考音频：按模板已连接槽位';
}

function _comfyTaskText(task) {
  const labels = {
    t2v: '文生视频', fl2v: '首尾帧生视频', ref2v: '参考图生视频',
    upscale: '视频超分', t2i: '文生图', i2i: '图像编辑',
  };
  return labels[task] || task || '未知任务';
}

function _comfyWeightsCopyText(data) {
  const lines = [`模版：${data.template_name || data.template_id}`, ''];
  (data.weights || []).forEach(function (w, index) {
    lines.push(`${index + 1}. 权重文件名：${w.filename}`);
    lines.push(`   安装路径：${w.install_path}`);
  });
  return lines.join('\n');
}

async function _showComfyTemplateWeights(id, prefix) {
  try {
    const r = await fetch(`${prefix}/comfy_template_weights?id=${encodeURIComponent(id)}`);
    const j = await r.json().catch(function () { return {}; });
    if (!r.ok || !j.ok) {
      showToast(j.message || '读取权重信息失败', true);
      return;
    }
    _openComfyWeightsModal(j);
  } catch (e) {
    showToast('读取权重信息失败：' + e.message, true);
  }
}

function _openComfyWeightsModal(data) {
  const overlay = document.createElement('div');
  overlay.className = 'modal-overlay comfy-weights-overlay';
  overlay.innerHTML = `
    <div class="modal-box comfy-weights-modal" role="dialog" aria-modal="true" aria-labelledby="comfyWeightsTitle">
      <div class="comfy-weights-head">
        <div id="comfyWeightsTitle" class="comfy-weights-title"></div>
        <button type="button" class="comfy-weights-copy msg-act" title="复制全部" aria-label="复制全部权重信息"></button>
      </div>
      <div class="comfy-weights-body">
        <div class="comfy-weights-intro">请将下列文件放入 ComfyUI 对应目录，已有文件可跳过。</div>
        <table class="comfy-weights-table">
          <thead><tr><th>权重文件名</th><th>安装路径</th></tr></thead>
          <tbody></tbody>
        </table>
        <div class="comfy-weights-empty" hidden>该模版未使用可识别的权重文件</div>
      </div>
      <div class="modal-btns"><button type="button" class="btn comfy-weights-close">关闭</button></div>
    </div>`;
  overlay.querySelector('.comfy-weights-title').textContent =
    `权重文件 · ${data.template_name || data.template_id}`;

  const weights = Array.isArray(data.weights) ? data.weights : [];
  const tbody = overlay.querySelector('tbody');
  weights.forEach(function (weight) {
    const row = document.createElement('tr');
    const filename = document.createElement('td');
    const installPath = document.createElement('td');
    filename.textContent = weight.filename;
    installPath.textContent = weight.install_path;
    row.appendChild(filename);
    row.appendChild(installPath);
    tbody.appendChild(row);
  });
  overlay.querySelector('.comfy-weights-table').hidden = weights.length === 0;
  overlay.querySelector('.comfy-weights-empty').hidden = weights.length !== 0;

  const copyBtn = overlay.querySelector('.comfy-weights-copy');
  copyBtn.innerHTML = _msgActIcon('copy');
  copyBtn.disabled = weights.length === 0;
  copyBtn.addEventListener('click', async function () {
    const ok = await _copyText(_comfyWeightsCopyText(data), '', true);
    if (!ok) {
      showToast('复制失败，请手动复制', true);
      return;
    }
    copyBtn.classList.add('copied');
    copyBtn.title = '已复制';
    setTimeout(function () {
      if (!copyBtn.isConnected) return;
      copyBtn.classList.remove('copied');
      copyBtn.title = '复制全部';
    }, 1200);
  });

  function close() {
    document.removeEventListener('keydown', onKeydown);
    overlay.remove();
  }
  function onKeydown(e) {
    if (e.key !== 'Escape') return;
    e.stopPropagation();
    close();
  }
  overlay.querySelector('.comfy-weights-close').addEventListener('click', close);
  overlay.addEventListener('click', function (e) {
    if (e.target === overlay) close();
  });
  document.addEventListener('keydown', onKeydown);
  document.body.appendChild(overlay);
}

function _renderComfyTemplateList(list, boxId) {
  const box = document.getElementById(boxId || 'comfyTplList');
  if (!box) return;
  box.innerHTML = '';
  if (!list || !list.length) {
    const p = document.createElement('div');
    p.className = 'form-hint';
    p.textContent = '暂无模板。点击「导入模板」选择 JSON 文件。';
    box.appendChild(p);
    return;
  }
  list.forEach(t => {
    const row = document.createElement('div');
    row.className = 'comfy-tpl-row' + (t.source === 'builtin' ? ' builtin' : '');
    const info = document.createElement('div');
    info.className = 'comfy-tpl-info';
    info.textContent = t.name + '  ·  ' + _comfyTaskText(t.task) +
      (t.source === 'builtin' ? '  ·  内置' : '  ·  用户') +
      '  ·  ' + _comfyRefText(t) +
      (_comfyAudioText(t) ? '  ·  ' + _comfyAudioText(t) : '');
    const actions = document.createElement('div');
    const makeBtn = (label, action) => {
      const b = document.createElement('button');
      b.type = 'button';
      b.className = 'comfy-mini-btn' + (action === 'reset' ? ' danger' : '');
      b.textContent = label;
      b.dataset.action = action;
      b.dataset.id = t.id;
      b.dataset.name = t.name;
      actions.appendChild(b);
    };
    makeBtn('查看', 'weights');
    if (t.source === 'builtin') {
      makeBtn('还原', 'reset');
      makeBtn('下载', 'download');
      makeBtn('下载ComfyUI(API)模板', 'api');
    } else {
      makeBtn('删除', 'delete');
      makeBtn('下载', 'download');
      makeBtn('下载ComfyUI(API)模板', 'api');
    }
    row.appendChild(info);
    row.appendChild(actions);
    box.appendChild(row);
  });
}

async function refreshComfyTemplates(t2i, i2i) {
  const t2iSel = document.getElementById('cfgComfyT2i');
  const i2iSel = document.getElementById('cfgComfyI2i');
  if (!t2iSel || !i2iSel) return [];
  const curT2i = t2i != null ? t2i : t2iSel.value;
  const curI2i = i2i != null ? i2i : i2iSel.value;
  try {
    const r = await fetch('/api/image/comfy_templates');
    const j = await r.json();
    _comfyTemplates = j.templates || [];
  } catch (e) {
    _comfyTemplates = [];
  }
  _fillComfyTemplateSelect(t2iSel, _comfyTemplates.filter(t => t.task === 't2i'), curT2i);
  _fillComfyTemplateSelect(i2iSel, _comfyTemplates.filter(t => t.task === 'i2i'), curI2i);
  _renderComfyTemplateList(_comfyTemplates);
  return _comfyTemplates;
}

async function _postComfyTemplate(path, payload) {
  try {
    const r = await fetch(path, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload || {}),
    });
    const j = await r.json().catch(() => ({}));
    if (!j.ok) {
      showToast(j.message || '操作失败', true);
      return null;
    }
    return j.template || true;
  } catch (e) {
    showToast('操作失败：' + e.message, true);
    return null;
  }
}

// 下载：导出应用模板（含元数据），可再次导入
async function downloadComfyTemplate(id, name, prefix) {
  const tpl = await _fetchComfyTemplate(id, prefix);
  if (!tpl) return;
  delete tpl.source;
  delete tpl.file;
  await _saveJsonText(JSON.stringify(tpl, null, 2), _safeFileName(name || id) + '.json');
}

// 下载 ComfyUI(API) 模板：只导出纯节点图，ComfyUI 可直接打开
async function downloadComfyApiTemplate(id, name, prefix) {
  const tpl = await _fetchComfyTemplate(id, prefix);
  if (!tpl || !tpl.graph) return;
  await _saveJsonText(JSON.stringify(tpl.graph, null, 2),
                      _safeFileName(name || id) + ' (ComfyUI API).json');
}

async function _fetchComfyTemplate(id, prefix) {
  try {
    const base = prefix || '/api/image';
    const r = await fetch(base + '/comfy_template?id=' + encodeURIComponent(id));
    const j = await r.json().catch(() => ({}));
    if (!j.ok || !j.template) { showToast(j.message || '读取模板失败', true); return null; }
    return j.template;
  } catch (e) {
    showToast('读取模板失败：' + e.message, true);
    return null;
  }
}

function _safeFileName(name) {
  return String(name || 'template').replace(/[\\/:*?"<>|]+/g, '_');
}

// 保存 JSON：优先让用户选择保存位置，浏览器不支持时回退为普通下载
async function _saveJsonText(text, filename) {
  if (window.showSaveFilePicker) {
    try {
      const handle = await window.showSaveFilePicker({
        suggestedName: filename,
        types: [{ description: 'JSON 文件', accept: { 'application/json': ['.json'] } }],
      });
      const w = await handle.createWritable();
      await w.write(new Blob([text], { type: 'application/json' }));
      await w.close();
      showToast('已导出');
      return true;
    } catch (err) {
      if (err && err.name === 'AbortError') return false;
    }
  }
  const url = URL.createObjectURL(new Blob([text], { type: 'application/json' }));
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
  showToast('已导出');
  return true;
}

// 导入：name / task / media 取自文件本身，校验失败由后端拒绝（不落盘）
async function importComfyTemplateFile(file, prefix) {
  let data;
  try {
    data = JSON.parse(await file.text());
  } catch (e) {
    showToast('JSON 解析失败：' + e.message, true);
    return;
  }
  if (!data || typeof data !== 'object' || Array.isArray(data)) {
    showToast('模板文件格式不正确', true);
    return;
  }
  const base = prefix || '/api/image';
  const tpl = await _postComfyTemplate(base + '/comfy_templates/import', data);
  if (!tpl) return;
  showToast('模板已导入：' + (tpl.name || ''));
  if (base === '/api/video') await refreshVideoComfyTemplates();
  else await refreshComfyTemplates();
}

// 工作流模板转换：上传 ComfyUI API 工作流 → 服务端补全元数据 → 导出应用模板
let comfyConvertReady = false;

function _setComfyConvertFile(name) {
  const row = document.getElementById('comfyConvertFileRow');
  const label = document.getElementById('comfyConvertFileName');
  label.textContent = name || '';
  row.hidden = !name;
}

async function uploadComfyConvertFile(file) {
  const saveBtn = document.getElementById('btnComfyConvertSave');
  comfyConvertReady = false;
  saveBtn.disabled = true;
  _setComfyConvertFile('');
  let data;
  try {
    data = JSON.parse(await file.text());
  } catch (e) {
    showToast('JSON 解析失败：' + e.message, true);
    await clearComfyConvertFile();
    return;
  }
  try {
    const r = await fetch('/api/image/comfy_convert/upload', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ filename: file.name, data: data }),
    });
    const j = await r.json().catch(() => ({}));
    if (!j.ok) {
      showToast(j.message || '上传失败', true);
      await clearComfyConvertFile();
      return;
    }
    comfyConvertReady = true;
    saveBtn.disabled = false;
    document.getElementById('cfgComfyConvertTask').value = j.task === 'i2i' ? 'i2i' : 't2i';
    _setComfyConvertFile(file.name);
  } catch (e) {
    showToast('上传失败：' + e.message, true);
    await clearComfyConvertFile();
  }
}

async function clearComfyConvertFile() {
  try {
    await fetch('/api/image/comfy_convert/clear', { method: 'POST' });
  } catch (e) {
    // 服务端清空失败不影响界面重置
  }
  comfyConvertReady = false;
  document.getElementById('btnComfyConvertSave').disabled = true;
  document.getElementById('cfgComfyConvertFile').value = '';
  _setComfyConvertFile('');
}

async function saveConvertedTemplate() {
  if (!comfyConvertReady) return;
  try {
    const task = document.getElementById('cfgComfyConvertTask').value;
    const r = await fetch('/api/image/comfy_convert/export', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ task: task }),
    });
    const j = await r.json().catch(() => ({}));
    if (!j.ok || !j.template) { showToast(j.message || '导出失败', true); return; }
    await _saveJsonText(JSON.stringify(j.template, null, 2),
                        _safeFileName(j.template.name) + '.json');
  } catch (e) {
    showToast('导出失败：' + e.message, true);
  }
}

// ===== 视频模板列表（独立于生图模板） =====
let _videoComfyTemplates = [];

async function refreshVideoComfyTemplates(t2v, fl2v, ref2v, upscale) {
  const t2vSel = document.getElementById('cfgVideoComfyT2v');
  const fl2vSel = document.getElementById('cfgVideoComfyFl2v');
  const ref2vSel = document.getElementById('cfgVideoComfyRef2v');
  const upscaleSel = document.getElementById('cfgVideoComfyUpscale');
  if (!t2vSel || !fl2vSel || !ref2vSel) return [];
  const curT2v = t2v != null ? t2v : t2vSel.value;
  const curFl2v = fl2v != null ? fl2v : fl2vSel.value;
  const curRef2v = ref2v != null ? ref2v : ref2vSel.value;
  const curUpscale = upscale != null ? upscale : (upscaleSel ? upscaleSel.value : '');
  try {
    const r = await fetch('/api/video/comfy_templates');
    const j = await r.json();
    _videoComfyTemplates = j.templates || [];
  } catch (e) {
    _videoComfyTemplates = [];
  }
  _fillComfyTemplateSelect(t2vSel, _videoComfyTemplates.filter(t => t.task === 't2v'), curT2v);
  _fillComfyTemplateSelect(fl2vSel, _videoComfyTemplates.filter(t => t.task === 'fl2v'), curFl2v);
  _fillComfyTemplateSelect(ref2vSel, _videoComfyTemplates.filter(t => t.task === 'ref2v'), curRef2v);
  if (upscaleSel) {
    _fillComfyTemplateSelect(
      upscaleSel, _videoComfyTemplates.filter(t => t.task === 'upscale'), curUpscale);
  }
  _renderComfyTemplateList(_videoComfyTemplates, 'videoComfyTplList');
  return _videoComfyTemplates;
}

async function refreshVideoComfyTemplateLists(btn) {
  if (btn) btn.disabled = true;
  try {
    const list = await refreshVideoComfyTemplates();
    if (list.length) {
      showToast('视频模板列表已刷新（共 ' + list.length + ' 个）');
    } else {
      showToast('未找到视频模板，请确认 Workspace/comfy_templates 目录中有视频模板文件', true);
    }
  } catch (e) {
    showToast('刷新视频模板失败：' + e.message, true);
  } finally {
    if (btn) btn.disabled = false;
  }
}

// ===== 工作流模板转换 =====
let videoComfyConvertReady = false;

function _setVideoComfyConvertFile(name) {
  const row = document.getElementById('videoComfyConvertFileRow');
  const label = document.getElementById('videoComfyConvertFileName');
  label.textContent = name || '';
  row.hidden = !name;
}

async function uploadVideoComfyConvertFile(file) {
  const saveBtn = document.getElementById('btnVideoComfyConvertSave');
  videoComfyConvertReady = false;
  saveBtn.disabled = true;
  _setVideoComfyConvertFile('');
  let data;
  try {
    data = JSON.parse(await file.text());
  } catch (e) {
    showToast('JSON 解析失败：' + e.message, true);
    await clearVideoComfyConvertFile();
    return;
  }
  try {
    const r = await fetch('/api/video/comfy_convert/upload', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ filename: file.name, data: data }),
    });
    const j = await r.json().catch(() => ({}));
    if (!j.ok) {
      showToast(j.message || '上传失败', true);
      await clearVideoComfyConvertFile();
      return;
    }
    videoComfyConvertReady = true;
    saveBtn.disabled = false;
    const task = ['t2v', 'fl2v', 'ref2v', 'upscale'].includes(j.task) ? j.task : 't2v';
    document.getElementById('cfgVideoComfyConvertTask').value = task;
    _setVideoComfyConvertFile(file.name);
  } catch (e) {
    showToast('上传失败：' + e.message, true);
    await clearVideoComfyConvertFile();
  }
}

async function clearVideoComfyConvertFile() {
  try {
    await fetch('/api/video/comfy_convert/clear', { method: 'POST' });
  } catch (e) {
    // 服务端清空失败不影响界面重置
  }
  videoComfyConvertReady = false;
  document.getElementById('btnVideoComfyConvertSave').disabled = true;
  document.getElementById('cfgVideoComfyConvertFile').value = '';
  _setVideoComfyConvertFile('');
}

async function saveVideoConvertedTemplate() {
  if (!videoComfyConvertReady) return;
  try {
    const task = document.getElementById('cfgVideoComfyConvertTask').value;
    const r = await fetch('/api/video/comfy_convert/export', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ task: task }),
    });
    const j = await r.json().catch(() => ({}));
    if (!j.ok || !j.template) { showToast(j.message || '导出失败', true); return; }
    await _saveJsonText(JSON.stringify(j.template, null, 2),
                        _safeFileName(j.template.name) + '.json');
  } catch (e) {
    showToast('导出失败：' + e.message, true);
  }
}

async function refreshModelLists(category) {
  const m = _MODEL_REFRESH_MAP[category] || _MODEL_REFRESH_MAP.llm;
  const btns = ['btnRefreshLlm', 'btnRefreshEmb', 'btnRefreshVision', 'btnRefreshImg', 'btnRefreshVideo']
    .map(id => document.getElementById(id)).filter(Boolean);
  btns.forEach(b => { b.disabled = true; b.classList.add('spinning'); });
  try {
    const r = await fetch('/api/models/refresh', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ category }),
    });
    const j = await r.json().catch(() => ({}));
    if (j.updated) {
      const sel = document.getElementById(m.sel);
      const custom = document.getElementById(m.custom);
      _refillModelSelectAfterRefresh(sel, custom, j[m.choices]);
      if (category === 'image') _refillEditModelSelect(j[m.choices]);
      // 同步"恢复默认配置"快照中的候选，避免恢复按钮用过期列表
      if (_defaultConfigSnapshot) _defaultConfigSnapshot[m.choices] = j[m.choices] || [];
    }
    showToast(j.message || (j.ok ? '模型列表已更新' : '刷新失败'), !j.ok);
  } catch (e) {
    showToast('刷新模型列表失败：' + e.message, true);
  } finally {
    btns.forEach(b => { b.disabled = false; b.classList.remove('spinning'); });
  }
}
document.getElementById('btnRefreshLlm').addEventListener('click', () => refreshModelLists('llm'));
document.getElementById('btnRefreshEmb').addEventListener('click', () => refreshModelLists('embedding'));
document.getElementById('btnRefreshVision').addEventListener('click', () => refreshModelLists('vision'));
document.getElementById('btnRefreshImg').addEventListener('click', () => refreshModelLists('image'));
document.getElementById('btnRefreshVideo').addEventListener('click', () => refreshModelLists('video'));

// 图像提供方切换：DashScope / ComfyUI 字段互斥显示
document.getElementById('cfgImgProvider').addEventListener('change', () => syncImageProviderUI());
document.getElementById('btnComfyTest').addEventListener('click', async () => {
  const url = document.getElementById('cfgComfyBaseUrl').value.trim();
  try {
    const r = await fetch('/api/image/comfy_test', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ base_url: url }),
    });
    const j = await r.json().catch(() => ({}));
    showToast(j.message || (j.ok ? '连接成功' : '连接失败'), !j.ok);
  } catch (e) {
    showToast('连接测试失败：' + e.message, true);
  }
});
document.getElementById('btnComfyImport').addEventListener('click', () => {
  document.getElementById('cfgComfyTplFile').click();
});

// 手动安装模板（资源管理器拷贝到 Workspace/comfy_templates）后刷新下拉列表
async function refreshComfyTemplateLists(btn) {
  if (btn) btn.disabled = true;
  try {
    const list = await refreshComfyTemplates();
    if (list.length) {
      showToast('模板列表已刷新（共 ' + list.length + ' 个）');
    } else {
      showToast('未找到模板，请确认 Workspace/comfy_templates 目录中有模板文件', true);
    }
  } catch (e) {
    showToast('刷新模板失败：' + e.message, true);
  } finally {
    if (btn) btn.disabled = false;
  }
}
document.getElementById('btnComfyT2iRefresh').addEventListener('click',
  (e) => refreshComfyTemplateLists(e.currentTarget));
document.getElementById('btnComfyI2iRefresh').addEventListener('click',
  (e) => refreshComfyTemplateLists(e.currentTarget));
document.getElementById('cfgComfyTplFile').addEventListener('change', async (e) => {
  const file = e.target.files && e.target.files[0];
  e.target.value = '';
  if (!file) return;
  await importComfyTemplateFile(file);
});
document.getElementById('btnComfyConvertPick').addEventListener('click', () => {
  document.getElementById('cfgComfyConvertFile').click();
});
document.getElementById('cfgComfyConvertFile').addEventListener('change', async (e) => {
  const file = e.target.files && e.target.files[0];
  e.target.value = '';
  if (file) await uploadComfyConvertFile(file);
});
document.getElementById('btnComfyConvertSave').addEventListener('click', saveConvertedTemplate);
document.getElementById('btnComfyConvertClear').addEventListener('click', clearComfyConvertFile);
document.getElementById('comfyTplList').addEventListener('click', async (e) => {
  const btn = e.target.closest('button[data-action]');
  if (!btn) return;
  const id = btn.dataset.id;
  const action = btn.dataset.action;
  if (action === 'weights') {
    await _showComfyTemplateWeights(id, '/api/image');
    return;
  }
  if (action === 'delete') {
    if (!(await appConfirm('确定删除模板「' + id + '」吗？'))) return;
    try {
      const r = await fetch('/api/image/comfy_template?id=' + encodeURIComponent(id),
                            { method: 'DELETE' });
      const j = await r.json().catch(() => ({}));
      if (!j.ok) { showToast(j.message || '删除失败', true); return; }
      showToast('模板已删除');
      await refreshComfyTemplates();
    } catch (err) {
      showToast('删除失败：' + err.message, true);
    }
    return;
  }
  if (action === 'download') {
    await downloadComfyTemplate(id, btn.dataset.name || id);
    return;
  }
  if (action === 'api') {
    await downloadComfyApiTemplate(id, btn.dataset.name || id);
    return;
  }
  if (action === 'reset') {
    if (!(await appConfirm('还原会用应用内置版本覆盖模板「' + id +
                           '」，你在该模板上的修改将丢失，确定继续吗？'))) return;
    const tpl = await _postComfyTemplate('/api/image/comfy_templates/reset', { id: id });
    if (!tpl) return;
    showToast('已还原为内置版本');
    await refreshComfyTemplates();
  }
});

// ===== 视频 ComfyUI：字段切换、连接测试、模板管理/转换 =====
document.getElementById('cfgVideoProvider').addEventListener('change', () => syncVideoProviderUI());
document.getElementById('btnVideoComfyTest').addEventListener('click', async () => {
  const url = document.getElementById('cfgVideoComfyBaseUrl').value.trim();
  try {
    const r = await fetch('/api/video/comfy_test', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ base_url: url }),
    });
    const j = await r.json().catch(() => ({}));
    showToast(j.message || (j.ok ? '连接成功' : '连接失败'), !j.ok);
  } catch (e) {
    showToast('连接测试失败：' + e.message, true);
  }
});
document.getElementById('btnVideoComfyImport').addEventListener('click', () => {
  document.getElementById('cfgVideoComfyTplFile').click();
});
['btnVideoComfyT2vRefresh', 'btnVideoComfyFl2vRefresh',
 'btnVideoComfyRef2vRefresh', 'btnVideoComfyUpscaleRefresh']
  .forEach(id => document.getElementById(id).addEventListener('click',
    (e) => refreshVideoComfyTemplateLists(e.currentTarget)));
document.getElementById('cfgVideoComfyTplFile').addEventListener('change', async (e) => {
  const file = e.target.files && e.target.files[0];
  e.target.value = '';
  if (!file) return;
  await importComfyTemplateFile(file, '/api/video');
});
document.getElementById('btnVideoComfyConvertPick').addEventListener('click', () => {
  document.getElementById('cfgVideoComfyConvertFile').click();
});
document.getElementById('cfgVideoComfyConvertFile').addEventListener('change', async (e) => {
  const file = e.target.files && e.target.files[0];
  e.target.value = '';
  if (file) await uploadVideoComfyConvertFile(file);
});
document.getElementById('btnVideoComfyConvertSave').addEventListener('click',
  saveVideoConvertedTemplate);
document.getElementById('btnVideoComfyConvertClear').addEventListener('click',
  clearVideoComfyConvertFile);
document.getElementById('videoComfyTplList').addEventListener('click', async (e) => {
  const btn = e.target.closest('button[data-action]');
  if (!btn) return;
  const id = btn.dataset.id;
  const action = btn.dataset.action;
  if (action === 'weights') {
    await _showComfyTemplateWeights(id, '/api/video');
    return;
  }
  if (action === 'delete') {
    if (!(await appConfirm('确定删除视频模板「' + id + '」吗？'))) return;
    try {
      const r = await fetch('/api/video/comfy_template?id=' + encodeURIComponent(id),
                            { method: 'DELETE' });
      const j = await r.json().catch(() => ({}));
      if (!j.ok) { showToast(j.message || '删除失败', true); return; }
      showToast('模板已删除');
      await refreshVideoComfyTemplates();
    } catch (err) {
      showToast('删除失败：' + err.message, true);
    }
    return;
  }
  if (action === 'download') {
    await downloadComfyTemplate(id, btn.dataset.name || id, '/api/video');
    return;
  }
  if (action === 'api') {
    await downloadComfyApiTemplate(id, btn.dataset.name || id, '/api/video');
    return;
  }
  if (action === 'reset') {
    if (!(await appConfirm('还原会用应用内置版本覆盖视频模板「' + id +
                           '」，你在该模板上的修改将丢失，确定继续吗？'))) return;
    const tpl = await _postComfyTemplate('/api/video/comfy_templates/reset', { id: id });
    if (!tpl) return;
    showToast('已还原为内置版本');
    await refreshVideoComfyTemplates();
  }
});

document.getElementById('settingsGear').addEventListener('click', openSettings);
document.getElementById('aboutBtn').addEventListener('click', showAboutView);
document.getElementById('btnAboutBack').addEventListener('click', hideAboutView);

// OSS 操作：测试连接只验证 Endpoint 是否可达，创建只创建 Bucket；
// 两者均读取界面当前值，无需先点「应用」
function ossPayload() {
  return {
    oss_access_key_id: document.getElementById('cfgOssAccessKeyId').value.trim(),
    oss_access_key_secret: document.getElementById('cfgOssAccessKeySecret').value.trim(),
    oss_bucket: document.getElementById('cfgOssBucket').value.trim(),
    oss_endpoint: ossEndpointValue(),
  };
}

async function runOssAction(btnId, url, required, busyText, pendingText) {
  const btn = document.getElementById(btnId);
  const status = document.getElementById('ossStatus');
  const labels = {
    oss_access_key_id: 'AccessKey ID',
    oss_access_key_secret: 'AccessKey Secret',
    oss_bucket: 'Bucket',
    oss_endpoint: 'Endpoint',
  };
  const payload = ossPayload();
  const missing = required.filter(k => !payload[k]);
  if (missing.length) {
    status.textContent = '请先填写：' + missing.map(k => labels[k]).join('、');
    status.style.color = '#b45309';
    return;
  }
  btn.disabled = true;
  const oldText = btn.textContent;
  btn.textContent = busyText;
  status.textContent = pendingText;
  status.style.color = '#6b7280';
  try {
    const r = await fetch(url, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    const j = await r.json().catch(() => ({}));
    const ok = !!(r.ok && j.ok);
    status.textContent = j.message || j.error || (ok ? '操作成功' : '操作失败');
    status.style.color = ok ? '#047857' : '#b91c1c';
  } catch (e) {
    status.textContent = '操作失败：无法访问本地服务';
    status.style.color = '#b91c1c';
  } finally {
    btn.disabled = false;
    btn.textContent = oldText;
  }
}

document.getElementById('btnOssTest').addEventListener('click', () =>
  runOssAction('btnOssTest', '/api/oss/test', ['oss_endpoint'],
    '测试中…', '正在连接 Endpoint…'));
document.getElementById('btnOssCreate').addEventListener('click', () =>
  runOssAction('btnOssCreate', '/api/oss/create',
    ['oss_access_key_id', 'oss_access_key_secret', 'oss_bucket', 'oss_endpoint'],
    '创建中…', '正在创建 Bucket…'));
// 取消：不保存，直接回到聊天页
document.getElementById('btnSettingsCancel').addEventListener('click', hideSettingsView);
// 恢复默认配置：将表单重置为打开设置时的快照（API Key 置空）
document.getElementById('btnSettingsReset').addEventListener('click', resetToDefaultConfig);

// 应用/确定：保存到配置文件并让后端热生效。
// 「应用」保存后留在设置页继续调整；「确定」保存后关闭设置页。
async function saveSettings(btn, closeAfter) {
  const otherBtn = document.getElementById(btn.id === 'btnSettingsApply'
    ? 'btnSettingsConfirm' : 'btnSettingsApply');
  const workers = getWorkerValue();
  if (workers === null) {
    markFieldError(pickModelField('cfgWorkers', 'cfgWorkersCustom'));
    showToast('并发数量必须是 1~100 的整数', true);
    return;
  }
  const llmProvider = document.getElementById('cfgLlmProvider').value;
  const embProvider = document.getElementById('cfgEmbProvider').value;
  const visionProvider = document.getElementById('cfgVisionProvider').value;
  const imgProvider = document.getElementById('cfgImgProvider').value;
  const llmModel = llmProvider === 'local'
    ? document.getElementById('cfgLlmLocalModel').value.trim()
    : getModelValue(document.getElementById('cfgLlmModel'), document.getElementById('cfgLlmModelCustom'));
  const embModel = embProvider === 'local'
    ? document.getElementById('cfgEmbLocalModel').value.trim()
    : getModelValue(document.getElementById('cfgEmbModel'), document.getElementById('cfgEmbModelCustom'));
  const visionModel = visionProvider === 'local'
    ? document.getElementById('cfgVisionLocalModel').value.trim()
    : getModelValue(document.getElementById('cfgVisionModel'), document.getElementById('cfgVisionModelCustom'));
  // 两种提供方的模型名分别收集、一并保存：切换提供方时不覆盖另一方的已填配置
  const llmDashModel = getModelValue(document.getElementById('cfgLlmModel'), document.getElementById('cfgLlmModelCustom'));
  const llmLocalModel = document.getElementById('cfgLlmLocalModel').value.trim();
  const embDashModel = getModelValue(document.getElementById('cfgEmbModel'), document.getElementById('cfgEmbModelCustom'));
  const embLocalModel = document.getElementById('cfgEmbLocalModel').value.trim();
  const visionDashModel = getModelValue(document.getElementById('cfgVisionModel'), document.getElementById('cfgVisionModelCustom'));
  const visionLocalModel = document.getElementById('cfgVisionLocalModel').value.trim();
  // 图像生成模型：允许留空（表示未启用），不做必填校验
  const imgModel = getModelValue(document.getElementById('cfgImgModel'), document.getElementById('cfgImgModelCustom'));
  const imgEditModel = getModelValue(document.getElementById('cfgImgEditModel'), document.getElementById('cfgImgEditModelCustom'));
  // 视频生成模型：同样允许留空（表示未启用），无需图生视频/编辑模型
  const videoModel = getModelValue(document.getElementById('cfgVideoModel'), document.getElementById('cfgVideoModelCustom'));
  // 必填校验：DashScope API Key（对应提供方为 DashScope 云端时必填）
  const dashKeyChecks = [
    [llmProvider, 'cfgLlmDashKey'],
    [embProvider, 'cfgEmbDashKey'],
    [visionProvider, 'cfgVisionDashKey'],
  ];
  for (const [prov, keyId] of dashKeyChecks) {
    if (prov === 'dashscope' && !document.getElementById(keyId).value.trim()) {
      markFieldError(document.getElementById(keyId));
      showToast('使用 DashScope 模型时必须填写 DashScope API Key', true);
      return;
    }
  }
  // ComfyUI：地址必填且必须是 http(s)，两个模板都要有可用选项
  if (imgProvider === 'comfyui') {
    const comfyUrl = document.getElementById('cfgComfyBaseUrl').value.trim();
    if (!/^https?:\/\//i.test(comfyUrl)) {
      markFieldError(document.getElementById('cfgComfyBaseUrl'));
      showToast('请填写 ComfyUI 地址，例如 http://192.168.1.10:8188', true);
      return;
    }
    if (!document.getElementById('cfgComfyT2i').value ||
        !document.getElementById('cfgComfyI2i').value) {
      markFieldError(document.getElementById('cfgComfyT2i'));
      showToast('请先为文生图与图生图选择可用的工作流模板', true);
      return;
    }
  }
  // 必填校验：本地模型名称与 API Key
  if (llmProvider === 'local') {
    if (!document.getElementById('cfgLlmLocalModel').value.trim()) {
      markFieldError(document.getElementById('cfgLlmLocalModel'));
      showToast('本地 LLM 需填写模型名称', true);
      return;
    }
    if (!document.getElementById('cfgLlmBaseUrl').value.trim()) {
      markFieldError(document.getElementById('cfgLlmBaseUrl'));
      showToast('本地 LLM 需填写接口地址（OpenAI URL）', true);
      return;
    }
    if (!document.getElementById('cfgLlmLocalKey').value.trim()) {
      markFieldError(document.getElementById('cfgLlmLocalKey'));
      showToast('本地 LLM 需填写 API Key', true);
      return;
    }
  }
  if (embProvider === 'local') {
    if (!document.getElementById('cfgEmbLocalModel').value.trim()) {
      markFieldError(document.getElementById('cfgEmbLocalModel'));
      showToast('本地向量化模型需填写模型名称', true);
      return;
    }
    if (!document.getElementById('cfgEmbBaseUrl').value.trim()) {
      markFieldError(document.getElementById('cfgEmbBaseUrl'));
      showToast('本地向量化模型需填写接口地址（OpenAI URL）', true);
      return;
    }
    if (!document.getElementById('cfgEmbLocalKey').value.trim()) {
      markFieldError(document.getElementById('cfgEmbLocalKey'));
      showToast('本地向量化模型需填写 API Key', true);
      return;
    }
  }
  if (visionProvider === 'local') {
    if (!document.getElementById('cfgVisionLocalModel').value.trim()) {
      markFieldError(document.getElementById('cfgVisionLocalModel'));
      showToast('本地视觉模型需填写模型名称', true);
      return;
    }
    if (!document.getElementById('cfgVisionBaseUrl').value.trim()) {
      markFieldError(document.getElementById('cfgVisionBaseUrl'));
      showToast('本地视觉模型需填写接口地址（OpenAI URL）', true);
      return;
    }
  }
  if (!llmModel || !embModel || !visionModel) {
    if (!llmModel) markFieldError(pickModelField('cfgLlmModel', 'cfgLlmModelCustom'));
    if (!embModel) markFieldError(pickModelField('cfgEmbModel', 'cfgEmbModelCustom'));
    if (!visionModel) markFieldError(pickModelField('cfgVisionModel', 'cfgVisionModelCustom'));
    showToast('模型名称不能为空', true);
    return;
  }
  // 图像/视频生成分组非必选：模型与对应 Key 均可留空并正常保存；
  // Key 为空时仅对应生成功能不可用（工具侧返回未配置错误），不阻断「应用」
  // 数值范围校验
  const chunkSize = Number(document.getElementById('cfgChunkSize').value);
  if (!chunkSize || chunkSize <= 0) {
    markFieldError(document.getElementById('cfgChunkSize'));
    showToast('分块大小必须为正整数', true);
    return;
  }
  const overlap = Number(document.getElementById('cfgOverlap').value);
  if (isNaN(overlap) || overlap < 0 || overlap >= 1) {
    markFieldError(document.getElementById('cfgOverlap'));
    showToast('重叠比例必须在 [0, 1) 范围内', true);
    return;
  }
  // 语音阅读：qwen 引擎必须填写专用 DashScope Key
  const ttsEngine = document.getElementById('cfgTtsEngine').value;
  const ttsKey = document.getElementById('cfgTtsDashKey').value.trim();
  if (ttsEngine === 'qwen' && !ttsKey) {
    markFieldError(document.getElementById('cfgTtsDashKey'));
    showToast('请填写 DashScope API Key', true);
    return;
  }
  // 视频 ComfyUI：地址与三套模板至少选择一个可用配置；地址必填
  const videoProvider = document.getElementById('cfgVideoProvider').value;
  if (videoProvider === 'comfyui') {
    const vurl = document.getElementById('cfgVideoComfyBaseUrl').value.trim();
    if (!vurl) {
      markFieldError(document.getElementById('cfgVideoComfyBaseUrl'));
      showToast('请填写视频 ComfyUI 地址', true);
      return;
    }
    for (const id of ['cfgVideoComfyT2v', 'cfgVideoComfyFl2v', 'cfgVideoComfyRef2v']) {
      if (!document.getElementById(id).value) {
        markFieldError(document.getElementById(id));
        showToast('请先选择可用的视频工作流模板', true);
        return;
      }
    }
  }
  const payload = {
    llm_dashscope_api_key: document.getElementById('cfgLlmDashKey').value.trim(),
    embedding_dashscope_api_key: document.getElementById('cfgEmbDashKey').value.trim(),
    vision_dashscope_api_key: document.getElementById('cfgVisionDashKey').value.trim(),
    tavily_api_key: document.getElementById('cfgTavilyKey').value.trim(),
    chunk_size: Number(document.getElementById('cfgChunkSize').value),
    chunk_overlap_ratio: Number(document.getElementById('cfgOverlap').value),
    llm_model: llmModel,
    llm_model_dashscope: llmDashModel,
    llm_model_local: llmLocalModel,
    embedding_model: embModel,
    embedding_model_dashscope: embDashModel,
    embedding_model_local: embLocalModel,
    rebuild_max_workers: workers,
    agent_max_turns: Number(document.getElementById('cfgMaxTurns').value) || 50,
    agent_compaction_timeout_min:
      parseInt(document.getElementById('cfgCompactionTimeout').value, 10) || 5,
    llm_max_tokens: Number(document.getElementById('cfgMaxTokens').value) || 8192,
    llm_provider: llmProvider,
    llm_local_base_url: document.getElementById('cfgLlmBaseUrl').value.trim(),
    llm_local_api_key: document.getElementById('cfgLlmLocalKey').value.trim(),
    embedding_provider: embProvider,
    embedding_local_base_url: document.getElementById('cfgEmbBaseUrl').value.trim(),
    embedding_local_api_key: document.getElementById('cfgEmbLocalKey').value.trim(),
    vision_provider: visionProvider,
    vision_model: visionModel,
    vision_model_dashscope: visionDashModel,
    vision_model_local: visionLocalModel,
    vision_local_base_url: document.getElementById('cfgVisionBaseUrl').value.trim(),
    vision_local_api_key: document.getElementById('cfgVisionLocalKey').value.trim(),
    image_provider: document.getElementById('cfgImgProvider').value,
    image_model: imgModel,
    image_edit_model: imgEditModel,
    image_dashscope_api_key: document.getElementById('cfgImgDashKey').value.trim(),
    image_gen_timeout: parseInt(document.getElementById('cfgImgGenTimeout').value, 10) || 300,
    image_edit_timeout: parseInt(document.getElementById('cfgImgEditTimeout').value, 10) || 300,
    image_comfy_base_url: document.getElementById('cfgComfyBaseUrl').value.trim(),
    image_comfy_template_t2i: document.getElementById('cfgComfyT2i').value,
    image_comfy_template_i2i: document.getElementById('cfgComfyI2i').value,
    image_comfy_enable_pe: document.getElementById('cfgComfyPE').value === 'true',
    image_comfy_gen_timeout: parseInt(document.getElementById('cfgComfyGenTimeout').value, 10) || 300,
    image_comfy_edit_timeout: parseInt(document.getElementById('cfgComfyEditTimeout').value, 10) || 300,
    video_provider: videoProvider,
    video_model: videoModel,
    video_dashscope_api_key: document.getElementById('cfgVideoDashKey').value.trim(),
    video_gen_timeout: parseInt(document.getElementById('cfgVideoTimeout').value, 10) || 1800,
    video_submit_timeout: parseInt(document.getElementById('cfgVideoSubmitTimeout').value, 10) || 600,
    video_comfy_base_url: document.getElementById('cfgVideoComfyBaseUrl').value.trim(),
    video_comfy_template_t2v: document.getElementById('cfgVideoComfyT2v').value,
    video_comfy_template_fl2v: document.getElementById('cfgVideoComfyFl2v').value,
    video_comfy_template_ref2v: document.getElementById('cfgVideoComfyRef2v').value,
    video_comfy_gen_timeout: parseInt(document.getElementById('cfgVideoComfyGenTimeout').value, 10) || 1800,
    video_comfy_submit_timeout: parseInt(document.getElementById('cfgVideoComfySubmitTimeout').value, 10) || 60,
    video_comfy_template_upscale: document.getElementById('cfgVideoComfyUpscale').value,
    video_upscale_gen_timeout: parseInt(document.getElementById('cfgVideoUpscaleGenTimeout').value, 10) || 3600,
    video_upscale_submit_timeout: parseInt(document.getElementById('cfgVideoUpscaleSubmitTimeout').value, 10) || 60,
    video_upscale_chunk_720p: parseInt(document.getElementById('cfgVideoUpscaleChunk720p').value, 10) || 109,
    video_upscale_chunk_1080p: parseInt(document.getElementById('cfgVideoUpscaleChunk1080p').value, 10) || 73,
    image_color_style: document.getElementById('cfgImageColorStyle').value || 'natural',
    video_color_style: document.getElementById('cfgVideoColorStyle').value || 'natural',
    audio_split_seconds: parseInt(document.getElementById('cfgAudioSplitSeconds').value, 10) || 0,
    tts_engine: ttsEngine,
    tts_voice: document.getElementById('cfgTtsVoice').value,
    tts_rate: Number(document.getElementById('cfgTtsRate').value) || 0,
    tts_volume: Number(document.getElementById('cfgTtsVolume').value),
    tts_dashscope_api_key: ttsKey,
    oss_access_key_id: document.getElementById('cfgOssAccessKeyId').value.trim(),
    oss_access_key_secret: document.getElementById('cfgOssAccessKeySecret').value.trim(),
    oss_bucket: document.getElementById('cfgOssBucket').value.trim(),
    oss_endpoint: ossEndpointValue(),
    system_prompt: document.getElementById('cfgSystemPrompt').value,
    agents_md_enabled: document.getElementById('cfgAgentsMdEnabled').checked,
    memory_enabled: document.getElementById('cfgMemoryEnabled').checked,
    memory_auto_enabled: document.getElementById('cfgMemoryAutoEnabled').checked,
    memory_idle_delay: Number(document.getElementById('cfgMemoryIdleDelay').value),
    memory_min_interval: Number(document.getElementById('cfgMemoryMinInterval').value),
    expose_network: document.getElementById('cfgExposeNetwork').checked,
    retrieval_threshold: Number(document.getElementById('cfgThreshold').value),
    hybrid_bm25_weight: Number(document.getElementById('cfgBm25Weight').value),
    llm_temperature: Number(document.getElementById('cfgLlmTemperature').value),
    vision_temperature: Number(document.getElementById('cfgVisionTemperature').value),
  };
  btn.disabled = true;
  otherBtn.disabled = true;
  const oldText = btn.textContent;
  btn.textContent = closeAfter ? '确定中…' : '应用中…';
  try {
    const r = await fetch('/api/config', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    const j = await r.json();
    // 保存后新配置立即生效：停止当前朗读，并刷新前端缓存的朗读配置
    if (j.ok) {
      if (window.ttsStopAll) window.ttsStopAll();
      if (j.config && window.ttsUpdateConfig) window.ttsUpdateConfig(j.config);
    }
    // OSS 自动建桶结果：保存时后端发现 Bucket 不存在会自动创建，这里单独提示，
    // 建桶失败用警示样式但不影响「设置已保存」的结论
    if (j.ok && j.oss && j.oss.message) {
      setTimeout(() => showToast('OSS：' + j.oss.message, !j.oss.ok), 400);
    }
    if (j.ok && j.applied) {
      if (j.embedding_changed) {
        // 向量化模型变更：旧向量库与新模型不兼容，提示重建并常驻警告
        document.getElementById('embChangedHint').style.display = '';
        const goRebuild = await appConfirm(
          '向量化模型已变更为「' + (j.config && j.config.embedding_model || payload.embedding_model) + '」。\n\n'
          + '旧向量库与新模型不兼容，需重新解析全部文档后才能正常检索。\n'
          + '是否立即重建整个知识库？（选择「取消」可稍后手动重建）',
          { okText: '立即重建' }
        );
        if (goRebuild) {
          // 重建进度在知识库页展示：无论点「应用」还是「确定」都离开设置页
          hideSettingsView();
          if (!rawFiles.length) await loadRawFiles();  // 兜底：设置页打开较早时文件列表可能未加载
          if (rawFiles.length) {
            selected.clear();
            rawFiles.forEach(f => selected.add(f));
            updateToolbar();
            try {
              const resp = await fetch('/api/rebuild', {
                method: 'POST',
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({files: [...selected]}),
              });
              const data = await resp.json().catch(() => ({}));
              if (!resp.ok || !data.ok) {
                showToast('无法启动重建：' + (data.message || resp.status), true);
              } else {
                showToast(data.message || '重建已开始');
                startPolling();
              }
            } catch (err) {
              showToast('无法启动重建：' + err.message, true);
            }
          }
        } else {
          showToast('设置已保存；检索前请先重建知识库', true);
        }
      } else {
        showToast(j.rebind
          ? (j.expose_network
              ? '已暴露到网络：监听 0.0.0.0，同一局域网设备可访问'
              : '已关闭网络暴露：仅监听 127.0.0.1（本机访问）')
          : '设置已保存并生效');
        applyPendingFontSize();
        if (closeAfter) hideSettingsView();
      }
    } else if (j.ok) {
      showToast('已保存，但部分服务未能热生效', 'error');
      applyPendingFontSize();
      if (closeAfter) hideSettingsView();
    } else {
      showToast('保存失败', 'error');
    }
  } catch (e) {
    showToast('保存失败：' + e.message, 'error');
  } finally {
    btn.disabled = false;
    otherBtn.disabled = false;
    btn.textContent = oldText;
  }
}

document.getElementById('btnSettingsApply').addEventListener('click', (e) => {
  saveSettings(e.currentTarget, false);
});
document.getElementById('btnSettingsConfirm').addEventListener('click', (e) => {
  saveSettings(e.currentTarget, true);
});

// 清空知识库：弹框二次确认后调用后端执行 pipeline --clean（Raw 之外的派生产物全部删除）
document.getElementById('btnCleanKb').addEventListener('click', async () => {
  const btn = document.getElementById('btnCleanKb');
  const ok = await appConfirm(
    '确认清空知识库？\n\n' +
    '将删除 Raw 之外的全部知识库数据：\n' +
    '· 派生源文档（source，Word 含分页 md、提取图片）\n' +
    '· 实体 / 概念页面与 index.md\n' +
    '· SQLite 关联索引数据库\n' +
    '· FAISS 向量数据库\n\n' +
    'Workspace/Raw 中的原始文件会保留。该操作不可恢复，清空后需重新运行 pipeline 才能恢复问答。',
    { okText: '清空知识库', danger: true }
  );
  if (!ok) return;
  btn.disabled = true;
  const oldText = btn.textContent;
  btn.textContent = '清空中…';
  try {
    const r = await fetch('/api/knowledge_base/clean', {method: 'POST'});
    const j = await r.json().catch(() => ({}));
    if (r.ok && j.ok) {
      showToast(j.message || '知识库已清空');
      // 刷新左侧知识库列表的索引状态（Raw 文件仍在，但已变为未索引）
      await loadRawFiles();
      baseStatus();
    } else {
      showToast('清空失败：' + (j.error || r.status), true);
    }
  } catch (e) {
    showToast('清空失败：' + e.message, true);
  } finally {
    btn.disabled = false;
    btn.textContent = oldText;
  }
});

// 编辑/取消：进入或退出编辑模式；退出时圆框消失并清空已选
document.getElementById('btnEdit').addEventListener('click', () => {
  selectMode = !selectMode;
  if (!selectMode) selected.clear();
  renderRawFiles();
  baseStatus();
});

// 全选/反选：选中全部；再次点击取消全选（圆框保留，可继续重选）
// 有搜索筛选时，只作用于当前可见（匹配关键词）的文件
document.getElementById('btnSelectAll').addEventListener('click', () => {
  const visible = fileFilter
    ? rawFiles.filter(n => n.toLowerCase().includes(fileFilter))
    : rawFiles;
  if (!visible.length) return;
  const allVisibleSelected = visible.every(n => selected.has(n));
  if (allVisibleSelected) {
    visible.forEach(n => selected.delete(n));
  } else {
    visible.forEach(n => selected.add(n));
  }
  renderRawFiles();
  baseStatus();
});

// 添加：弹出文件/文件夹选择窗口，真实 HTTP 上传到服务端 Raw，随后立即触发索引重建
const folderInput = document.getElementById('folderInput');

// 递归读取 DataTransferItem 的文件系统条目（支持文件夹递归）
function collectFilesFromEntry(entry, pathPrefix, out) {
  return new Promise((resolve) => {
    if (entry.isFile) {
      entry.file(file => {
        // 给 file 附加相对路径（模拟 webkitRelativePath）
        Object.defineProperty(file, 'webkitRelativePath', { value: pathPrefix + file.name });
        out.push(file);
        resolve();
      }, () => resolve());
    } else if (entry.isDirectory) {
      const reader = entry.createReader();
      const readAll = () => {
        reader.readEntries(async (entries) => {
          if (!entries.length) { resolve(); return; }
          for (const ent of entries) {
            await collectFilesFromEntry(ent, pathPrefix + entry.name + '/', out);
          }
          readAll();
        }, () => resolve());
      };
      readAll();
    } else {
      resolve();
    }
  });
}

// "+ 添加"按钮：
// - macOS 桌面端经 launcher 补丁后，folderInput（webkitdirectory）一个窗口即可
//   同时选择文件与文件夹，保持原有实现；
// - Windows 系统对话框不支持文件与目录混合多选，改为弹出「上传文件… / 上传目录…」
//   两个入口；桌面端「上传目录」走原生目录选择（避开 WebView2 的目录上传确认框），
//   浏览器版仍用 webkitdirectory 目录多选。
const KB_IS_WIN = document.documentElement.classList.contains('is-win');
const filesInput = document.getElementById('filesInput');
const kbUploadMenu = document.getElementById('kbUploadMenu');

document.getElementById('btnAdd').addEventListener('click', (e) => {
  e.preventDefault();
  if (!KB_IS_WIN) {
    folderInput.click();
    return;
  }
  const r = e.currentTarget.getBoundingClientRect();
  const mp = window.menuPosFromRect(r.left, r.bottom + 2);
  window.showMenuAt(kbUploadMenu, mp.x, mp.y);
});

if (KB_IS_WIN) {
  kbUploadMenu.addEventListener('click', (e) => {
    const btn = e.target.closest('button[data-action]');
    if (!btn) return;
    kbUploadMenu.classList.remove('show');
    if (btn.dataset.action === 'folder') { kbPickDir(); return; }
    filesInput.click();
  });
  document.addEventListener('click', (e) => {
    if (!kbUploadMenu.classList.contains('show')) return;
    if (kbUploadMenu.contains(e.target) || e.target.closest('#btnAdd')) return;
    kbUploadMenu.classList.remove('show');
  });
  filesInput.addEventListener('change', async () => {
    const files = [...filesInput.files];
    filesInput.value = '';
    if (!files.length) return;
    await uploadFiles(files);
  });
}

folderInput.addEventListener('change', async () => {
  const files = [...folderInput.files];
  folderInput.value = '';
  if (!files.length) return;
  await uploadFiles(files);
});

// 统一的文件上传入口（文件选择框 & 拖拽共用）：
// 上传 → 展示冲突/跳过信息 → 对成功保存的文件触发索引重建
// 图片会随 .md 一并上传，后端按引用匹配后复制到 Raw/images/<stem>/
async function uploadFiles(fileList) {
  const files = [...fileList].filter(f =>
    /\.(md|txt|doc|docx|pdf|png|jpg|jpeg|gif|bmp|webp|tif|tiff|svg)$/i.test(f.name));
  if (!files.length) {
    showToast('没有可上传的文件（仅支持 .md/.txt/.doc/.docx/.pdf 及图片）', true);
    return;
  }
  const fd = new FormData();
  for (const f of files) {
    // 文件夹拖拽时 webkitRelativePath 含相对路径，供后端按路径匹配图片引用
    fd.append('files', f, f.webkitRelativePath || f.name);
  }
  showToast(`正在上传 ${files.length} 个文件…`);
  try {
    const resp = await fetch('/api/raw_files/upload', { method: 'POST', body: fd });
    await afterKbUpload(await resp.json());
  } catch (e) {
    showToast('上传失败：' + e.message, true);
  }
}

// Windows 桌面端「上传目录」：走原生目录选择 + 原生侧递归投递，
// 规避 WebView2 对 webkitdirectory 强制的「是否将 N 个文件上传到此站点」确认框；
// 响应 JSON 与浏览器上传一致，共用 afterKbUpload 收尾。
async function kbPickDir() {
  const api = window.pywebview && window.pywebview.api;
  if (!api || !api.pick_upload_dir) { folderInput.click(); return; }
  showToast('请选择要上传的目录…');
  let r;
  try {
    r = await api.pick_upload_dir('kb', '{}');
  } catch (e) {
    showToast('上传失败：' + e.message, true);
    return;
  }
  if (!r || r.cancelled) return;
  if (!r.ok) { showToast('上传失败：' + (r.error || '未知错误'), true); return; }
  let data;
  try {
    data = JSON.parse(r.body || '{}');
  } catch (_) {
    showToast('上传失败：响应解析失败', true);
    return;
  }
  await afterKbUpload(data);
}

// 上传响应统一收尾（浏览器多选上传与 Windows 原生目录上传共用）：
// 展示冲突/跳过/图片缺失信息 → 刷新列表 → 对成功文件触发索引重建
async function afterKbUpload(data) {
  try {
    const skipped = data.skipped || [];
    const conflicts = skipped.filter(s => s.reason === '同名文件已存在');
    const others = skipped.filter(s => s.reason !== '同名文件已存在');
    if (!data.ok || !(data.saved || []).length) {
      // 全部失败：优先展示冲突文件名，其次其他原因
      if (conflicts.length) {
        showToast('全部跳过：以下文件同名冲突，未添加：' + conflicts.map(s => s.file).join('、'), true);
      } else {
        const reason = others.map(s => `${s.file}（${s.reason}）`).join('、') || data.error || '未知错误';
        showToast('上传失败：' + reason, true);
      }
      return;
    }
    // 部分成功
    let msg = `已上传 ${data.saved.length} 个文件`;
    if (conflicts.length) {
      msg += `；${conflicts.length} 个同名冲突已跳过：${conflicts.map(s => s.file).join('、')}`;
    }
    if (others.length) {
      msg += `；另有 ${others.length} 个跳过（${others.map(s => `${s.file}:${s.reason}`).join('、')}）`;
    }
    const missing = data.missing_images || [];
    if (missing.length) {
      const names = [...new Set(missing.map(m => m.file))];
      msg += `\n⚠ 以下文档引用了 ${missing.length} 张本地图片但未随之上传：${names.join('、')}`
           + `\n含图片的 Markdown 请拖入整个文件夹，或用「+ 添加」按钮选择目录。`;
    }
    showToast(msg + '，开始建立索引…', conflicts.length > 0 || missing.length > 0);
    await loadRawFiles();  // 新文件立即出现在列表中（灰色，索引未建立）
    // 立即触发对应文件的索引创建流程（复用重建进度 UI）
    const r = await fetch('/api/rebuild', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ files: data.saved })
    });
    const rd = await r.json();
    if (rd.ok) {
      setRebuildingUI(true);
      startPolling();
    } else {
      showToast('文件已上传，但触发索引创建失败：' + rd.message + '，可稍后手动重建', true);
    }
  } catch (e) {
    showToast('上传失败：' + e.message, true);
  }
}

// 资产库 Markdown 拖入知识库：调用导入接口 → 触发重建
async function importAssetFiles(paths) {
  if (!paths.length) return;
  if (!currentSessionId) { showToast('当前无活跃会话，无法导入资产文件', true); return; }
  const mdPaths = paths.filter(p => /\.md$/i.test(p));
  if (!mdPaths.length) {
    showToast('仅支持导入 .md 文件', true);
    return;
  }
  showToast(`正在导入 ${mdPaths.length} 个资产文档…`);
  try {
    const resp = await fetch('/api/raw_files/import_asset', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ session_id: currentSessionId, paths: mdPaths })
    });
    const data = await resp.json();
    if (!data.ok || !(data.saved || []).length) {
      const reason = (data.skipped || []).map(s => `${s.file}（${s.reason}）`).join('、')
                     || data.error || '未知错误';
      showToast('导入失败：' + reason, true);
      return;
    }
    const skipped = data.skipped || [];
    let msg = `已导入 ${data.saved.length} 个文档`;
    if (skipped.length) {
      msg += `；${skipped.length} 个跳过：${skipped.map(s => s.file).join('、')}`;
    }
    showToast(msg + '，开始建立索引…', skipped.length > 0);
    await loadRawFiles();
    const r = await fetch('/api/rebuild', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ files: data.saved })
    });
    const rd = await r.json();
    if (rd.ok) {
      setRebuildingUI(true);
      startPolling();
    } else {
      showToast('文件已导入，但触发索引创建失败：' + rd.message + '，可稍后手动重建', true);
    }
  } catch (e) {
    showToast('导入失败：' + e.message, true);
  }
}

// 侧边栏拖拽上传（不依赖编辑模式，任何时候都可用）
// 支持两种来源：外部文件（Files）与资产库文件（application/x-asset-file）
(function setupSidebarDrop() {
  const sidebar = document.getElementById('sidebar');
  // 仅「知识库文件列表」区域接收拖拽上传：侧边栏同时承载会话管理与知识库两个面板，
  // 若把事件绑到 #sidebar，文件拖到会话列表也会被误上传到知识库。
  const zone = document.getElementById('paneFiles') || sidebar;
  let dragDepth = 0;  // dragenter/leave 在子元素间冒泡，用计数器判断是否真正离开拖拽区

  function hasFiles(e) {
    return e.dataTransfer && [...(e.dataTransfer.types || [])].includes('Files');
  }
  function hasAssetFile(e) {
    return e.dataTransfer && [...(e.dataTransfer.types || [])].includes('application/x-asset-file');
  }
  zone.addEventListener('dragenter', (e) => {
    if (!hasFiles(e) && !hasAssetFile(e)) return;
    e.preventDefault();
    dragDepth++;
    sidebar.classList.add('drag-over');
  });
  zone.addEventListener('dragover', (e) => {
    if (!hasFiles(e) && !hasAssetFile(e)) return;
    e.preventDefault();  // 必须阻止默认行为，否则不触发 drop
    e.dataTransfer.dropEffect = 'copy';
  });
  zone.addEventListener('dragleave', (e) => {
    if (!hasFiles(e) && !hasAssetFile(e)) return;
    dragDepth = Math.max(0, dragDepth - 1);
    if (dragDepth === 0) sidebar.classList.remove('drag-over');
  });
  zone.addEventListener('drop', async (e) => {
    const isAsset = hasAssetFile(e);
    if (!hasFiles(e) && !isAsset) return;
    e.preventDefault();
    dragDepth = 0;
    sidebar.classList.remove('drag-over');
    if (isAsset) {
      // 资产库文件：解析路径数组后导入知识库
      const raw = e.dataTransfer.getData('application/x-asset-file')
                || e.dataTransfer.getData('text/plain');
      let paths = [];
      try { paths = JSON.parse(raw || '[]'); } catch (_) { paths = []; }
      if (paths.length) await importAssetFiles(paths);
    } else {
      // 优先用 webkitGetAsEntry 递归读取文件夹（WKWebView 拖拽文件夹时 dataTransfer.files 可能不含内部文件）。
      // 关键：必须在 drop 事件同步阶段取出全部 entry 与 files 快照。
      // 一旦进入 await，宿主的 DataTransfer 会被失效，后续 item.webkitGetAsEntry()
      // 返回 null（表现为拖入多个文件夹时只有第一个被收集）。
      const dtFiles = [...(e.dataTransfer.files || [])];
      const items = e.dataTransfer.items;
      const entries = [];
      if (items && items.length) {
        for (const item of items) {
          if (item.kind && item.kind !== 'file') continue;
          if (!item.webkitGetAsEntry) continue;
          try {
            const entry = item.webkitGetAsEntry();
            if (entry) entries.push(entry);
          } catch (_) { /* 条目已失效则跳过 */ }
        }
      }
      const collected = [];
      for (const entry of entries) {
        await collectFilesFromEntry(entry, '', collected);
      }
      const files = collected.length ? collected : dtFiles;
      if (files.length) await uploadFiles(files);
    }
  });
  // 兜底：拖出窗口/异常中断时复位状态
  window.addEventListener('dragend', () => { dragDepth = 0; sidebar.classList.remove('drag-over'); });

  // 阻止浏览器默认行为：文件拖到知识库列表以外的区域时，不应直接在浏览器中打开文件
  ['dragover', 'drop'].forEach(ev => window.addEventListener(ev, (e) => {
    if ((hasFiles(e) || hasAssetFile(e)) && !zone.contains(e.target)) e.preventDefault();
  }));
})();

// 删除：级联删除所有选中文件
document.getElementById('btnDelete').addEventListener('click', async () => {
  if (!selected.size) { showToast('请先勾选要删除的文件', true); return; }
  const names = [...selected];
  const ok = await appConfirm(
    `确认删除选中的 ${names.length} 个原始文件？\n\n` +
    '将级联删除 pipeline 为它们建立的全部数据：\n' +
    '· 派生源文档（Word 含分页 md、提取图片、转换临时文件）\n' +
    '· 仅被它们引用的实体/概念页（仍被其他文档引用的会保留）\n' +
    '· SQLite 文档记录与术语关联\n' +
    '· FAISS 向量切片\n\n' +
    '该操作不可恢复。',
    { okText: '删除', danger: true }
  );
  if (!ok) return;
  try {
    const resp = await fetch('/api/raw_files/delete_batch', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({files: names}),
    });
    const data = await resp.json().catch(() => ({}));
    const failed = (data.results || []).filter(r => !r.ok);
    if (!data.succeeded && failed.length) {
      showToast('删除失败：' + (failed[0].error || '未知原因'), true);
    } else {
      let msg = `删除完成：成功 ${data.succeeded} 个`;
      if (failed.length) msg += `，失败 ${failed.length} 个（${failed.map(f => f.file).join('、')}）`;
      showToast(msg, failed.length > 0);
    }
    selected.clear();
    // 若正在浏览被删除的知识库文件，自动关闭文档并回到聊天页（与资产删除行为一致）
    if (typeof closeDocViewIfDeleted === 'function') {
      closeDocViewIfDeleted((data.results || []).filter(r => r.ok).map(r => r.file));
    }
    loadRawFiles();
    baseStatus();
  } catch (err) {
    showToast('删除失败：' + err.message, true);
  }
});

// 重建：对选中文件重建 pipeline 数据（全选时等价于完整 pipeline）
document.getElementById('btnRebuild').addEventListener('click', async () => {
  if (!selected.size) { showToast('请先勾选要重建的文件', true); return; }
  const names = [...selected];
  const all = names.length === rawFiles.length;
  const ok = await appConfirm(
    all
      ? `已选中全部 ${names.length} 个文件，将重建整个知识库（相当于运行完整 pipeline）。\n\n每个文件处理完成后才进入下一个；期间可随时点击「停止」（当前文件会处理完再停）。确认开始？`
      : `将为选中的 ${names.length} 个文件重建数据（解析 → 提取实体/概念 → 链接 → 索引库 → 向量库）。\n\n每个文件处理完成后才进入下一个；期间可随时点击「停止」。确认开始？`,
    { okText: '开始重建' }
  );
  if (!ok) return;
  try {
    const resp = await fetch('/api/rebuild', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({files: names}),
    });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok || !data.ok) {
      showToast('无法启动重建：' + (data.message || resp.status), true);
      return;
    }
    showToast(data.message || '重建已开始');
    startPolling();
  } catch (err) {
    showToast('无法启动重建：' + err.message, true);
  }
});

// 停止：仅停止选中的文件（按钮在无选中或选中无 running/queued 时被禁用）
document.getElementById('btnStop').addEventListener('click', async () => {
  if (!selected.size) return;
  const payload = JSON.stringify({ files: [...selected] });
  const doStop = async () => {
    const resp = await fetch('/api/rebuild/stop', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: payload,
    });
    return await resp.json().catch(() => ({}));
  };
  try {
    let data;
    try {
      data = await doStop();
    } catch (err) {
      // 偶发网络抖动（如服务端重建期间瞬时连接重置）时自动重试一次
      await new Promise(r => setTimeout(r, 300));
      data = await doStop();
    }
    const stopped = data.stopped || [];
    if (stopped.length) {
      showToast(`已请求停止 ${stopped.length} 个文件（当前处理完后停止）`);
    } else if (data.not_found && data.not_found.length) {
      showToast(`以下文件不在重建中：${data.not_found.join('、')}`, true);
    } else {
      showToast('当前没有进行中的重建任务');
    }
  } catch (err) {
    showToast('停止请求失败：' + err.message, true);
  }
});

// 重建状态轮询
function setRebuildingUI(on) {
  rebuilding = on;
  updateToolbar();
}

async function pollRebuildStatus() {
  let s;
  try {
    s = await fetch('/api/rebuild/status').then(r => r.json());
  } catch (e) {
    pollTimer = setTimeout(pollRebuildStatus, 2000);
    return;
  }
  rebuildFiles = s.files || {};
  renderRawFiles();
  const activeCount = s.running_count || 0;  // queued + running
  if (activeCount > 0) {
    setRebuildingUI(true);
    // running_count 覆盖 queued+running；done 为已完成数
    setStatus(
      `重建中 ${s.done || 0}/${s.total || 0}` +
      (s.stopped > 0 ? ` · <b>${s.stopped} 个已请求停止</b>` : '')
    );
    pollTimer = setTimeout(pollRebuildStatus, 1500);
  } else {
    setRebuildingUI(false);
    // 最终态处理：保留 failed/stopped 条目做红色标记，其余清空
    const files = s.files || {};
    const failed = Object.entries(files).filter(([, f]) => f.status === 'failed');
    const stopped = Object.values(files).filter(f => f.status === 'stopped').length;
    const done = Object.values(files).filter(f => f.status === 'done').length;
    // 轮询期间可能改变了文件的索引状态（灰色/黑色），重新拉取列表
    await loadRawFiles();
    // 仅保留 failed/stopped 条目：两者都代表知识不完整（失败需要重建、
    // 停止后残留了半成品知识），done 的由 loadRawFiles 恢复黑色
    const kept = Object.entries(files).filter(
      ([, f]) => f.status === 'failed' || f.status === 'stopped'
    );
    rebuildFiles = Object.fromEntries(kept);
    baseStatus();
    if (kept.length) {
      // 有 failed 或 stopped → 重新渲染以正确显示灰色/红色标记
      renderRawFiles();
      const parts = [];
      if (failed.length) parts.push(
        `<span style="color:#d93025">解析失败 ${failed.length} 个（红色标记，悬停查看原因）</span>`);
      if (stopped) parts.push(
        `<span style="color:#e67e22">已停止 ${stopped} 个（橙色标记，知识不完整）</span>`);
      setStatus(document.getElementById('sbStatusText').innerHTML + ' · ' + parts.join(' · '));
    }
    // 汇总 toast：重建批次中所有文件都进了终态
    if (s.total > 0) {
      let msg = `重建结束：成功 ${done} 个`;
      if (failed.length) msg += `，失败 ${failed.length} 个（红色标记，悬停查看原因；多为接口限流，重新重建即可）`;
      if (stopped) msg += `，已停止 ${stopped} 个`;
      showToast(msg, failed.length > 0);
    }
    pollTimer = null;
  }
}

function startPolling() {
  if (pollTimer) clearTimeout(pollTimer);
  pollRebuildStatus();
}

// 字体大小设置：小/中/大，选择后需点「应用」才生效
let _pendingFontSize = null;  // 已选但未应用的字体大小
(function setupFontSize() {
  const container = document.getElementById('cfgFontSize');
  if (!container) return;
  function syncActive() {
    const cur = _pendingFontSize || _layoutData.font_size || 'small';
    container.querySelectorAll('.font-size-btn').forEach(b =>
      b.classList.toggle('active', b.dataset.size === cur));
  }
  if (typeof _layoutData !== 'undefined' && Object.keys(_layoutData).length) syncActive();
  else loadLayout().then(syncActive);
  container.querySelectorAll('.font-size-btn').forEach(btn => {
    btn.addEventListener('click', () => {
      _pendingFontSize = btn.dataset.size;
      syncActive();
    });
  });
})();
// 应用字体大小：由「应用」按钮调用，持久化并即时缩放
function applyPendingFontSize() {
  const size = _pendingFontSize;
  _pendingFontSize = null;
  if (!size) return;
  _layoutData.font_size = size;
  saveLayout();
  applyFontSize(size);
}

