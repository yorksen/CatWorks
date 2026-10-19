// ===== 设置页面 =====
// 进入/退出设置页（与 qa/doc 视图互斥）
function showSettingsView() {
  document.getElementById('qaView').hidden = true;
  document.getElementById('docView').hidden = true;
  document.getElementById('logView').hidden = true;
  document.getElementById('settingsView').hidden = false;
}
function hideSettingsView() {
  document.getElementById('settingsView').hidden = true;
  document.getElementById('qaView').hidden = false;
}

// 模型下拉框：填充候选 + 自定义选项，返回当前实际选中的模型名
const CUSTOM_OPT = '__custom__';
function fillModelSelect(sel, custom, choices, current) {
  sel.innerHTML = '';
  (choices || []).forEach(m => {
    const o = document.createElement('option');
    o.value = m; o.textContent = m;
    sel.appendChild(o);
  });
  const oc = document.createElement('option');
  oc.value = CUSTOM_OPT; oc.textContent = '自定义…';
  sel.appendChild(oc);
  if (current && (choices || []).includes(current)) {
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
// 纯档位下拉（无「自定义…」项）：用于问答最大轮数等固定候选
function fillChoiceSelect(sel, choices, current) {
  sel.innerHTML = '';
  (choices || []).forEach(v => {
    const o = document.createElement('option');
    o.value = String(v); o.textContent = String(v);
    sel.appendChild(o);
  });
  sel.value = String(current);
  if (sel.selectedIndex < 0 && sel.options.length) sel.selectedIndex = 0;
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
bindModelSelectToggle(document.getElementById('cfgWorkers'), document.getElementById('cfgWorkersCustom'));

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

// DashScope API Key 必填标识：对应提供方为 DashScope 云端时，其密钥标签后显示红星
// config = 后端配置字段名（三类密钥分开存储，允许不同值）
const _DASH_KEY_FIELDS = [
  { provider: 'cfgLlmProvider', key: 'cfgLlmDashKey', config: 'llm_dashscope_api_key' },
  { provider: 'cfgEmbProvider', key: 'cfgEmbDashKey', config: 'embedding_dashscope_api_key' },
  { provider: 'cfgVisionProvider', key: 'cfgVisionDashKey', config: 'vision_dashscope_api_key' },
];
function syncDashscopeRequired() {
  _DASH_KEY_FIELDS.forEach(f => {
    const need = document.getElementById(f.provider).value === 'dashscope';
    document.querySelector('label[for="' + f.key + '"]').classList.toggle('required', need);
  });
}
// 密钥联动：输入框失去焦点时，把非空值同步填入同组其他为空的密钥框（DashScope 三处 / 本地三处）
// 不用 input 事件：边输入边同步会把打字中间态（前几个字符）固化进其他空框
const _KEY_SYNC_GROUPS = [
  ['cfgLlmDashKey', 'cfgEmbDashKey', 'cfgVisionDashKey'],
  ['cfgLlmLocalKey', 'cfgEmbLocalKey', 'cfgVisionLocalKey'],
];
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
    });
  });
});

// 校验失败红框定位：给字段所在 form-row 打 has-error，滚动到可见并聚焦
function markFieldError(el) {
  if (!el) return;
  const row = el.closest('.form-row');
  if (row) row.classList.add('has-error');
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
  const wk = document.getElementById('cfgWorkers');
  const wkc = document.getElementById('cfgWorkersCustom');
  document.getElementById('embChangedHint').style.display = 'none';
  dsKeys.forEach(el => { el.value = ''; }); tv.value = ''; cs.value = '500'; ov.value = '0.1';  // 先置默认，避免加载失败时残留旧输入
  document.getElementById('cfgExposeNetwork').checked = false;
  document.getElementById('cfgVersion').textContent = 'v1.0.0';
  fillModelSelect(lm, lmc, [], ''); fillModelSelect(em, emc, [], ''); fillModelSelect(vm, vmc, [], ''); fillModelSelect(wk, wkc, [], '');
  document.getElementById('cfgMaxRounds').innerHTML = '';
  try {
    const r = await fetch('/api/config');
    const j = await r.json();
    const c = j.config || {};
    _DASH_KEY_FIELDS.forEach(f => { document.getElementById(f.key).value = c[f.config] || ''; });
    tv.value = c.tavily_api_key || '';
    cs.value = String(c.chunk_size || 500);
    ov.value = String(c.chunk_overlap_ratio != null ? c.chunk_overlap_ratio : 0.1);
    document.getElementById('cfgThreshold').value = String(c.retrieval_threshold != null ? c.retrieval_threshold : 0.3);
    document.getElementById('cfgBm25Weight').value = String(c.hybrid_bm25_weight != null ? c.hybrid_bm25_weight : 0.5);
    fillModelSelect(lm, lmc, j.llm_model_choices || [], c.llm_model || '');
    fillModelSelect(em, emc, j.embedding_model_choices || [], c.embedding_model || '');
    fillModelSelect(vm, vmc, j.vision_model_choices || [], c.vision_model || '');
    fillModelSelect(wk, wkc, (j.rebuild_worker_choices || []).map(String), String(c.rebuild_max_workers || 4));
    fillChoiceSelect(document.getElementById('cfgMaxRounds'), j.agent_max_rounds_choices || [], c.agent_max_rounds || 30);
    // 提供方与本地连接信息
    document.getElementById('cfgLlmProvider').value = c.llm_provider || 'dashscope';
    document.getElementById('cfgEmbProvider').value = c.embedding_provider || 'dashscope';
    document.getElementById('cfgLlmLocalModel').value = c.llm_provider === 'local' ? (c.llm_model || '') : '';
    document.getElementById('cfgEmbLocalModel').value = c.embedding_provider === 'local' ? (c.embedding_model || '') : '';
    document.getElementById('cfgLlmBaseUrl').value = c.llm_local_base_url || '';
    document.getElementById('cfgLlmLocalKey').value = c.llm_local_api_key || '';
    document.getElementById('cfgEmbBaseUrl').value = c.embedding_local_base_url || '';
    document.getElementById('cfgEmbLocalKey').value = c.embedding_local_api_key || '';
    document.getElementById('cfgVisionProvider').value = c.vision_provider || 'dashscope';
    document.getElementById('cfgVisionLocalModel').value = c.vision_provider === 'local' ? (c.vision_model || '') : '';
    document.getElementById('cfgVisionBaseUrl').value = c.vision_local_base_url || '';
    document.getElementById('cfgVisionLocalKey').value = c.vision_local_api_key || '';
    document.getElementById('cfgSystemPrompt').value = c.system_prompt || '';
    // 版本号 / 暴露到网络开关 / 局域网访问地址
    document.getElementById('cfgVersion').textContent = j.version || 'v1.0.0';
    document.getElementById('cfgExposeNetwork').checked = !!c.expose_network;
    document.getElementById('cfgLanUrl').textContent =
      'http://' + (j.lan_ip || '127.0.0.1') + ':' + (location.port || '8765');
    syncProviderUI('cfgLlmProvider', 'llmModelRow', 'llmDashKeyRow', ['llmLocalModelRow', 'llmLocalUrlRow', 'llmLocalKeyRow']);
    syncProviderUI('cfgEmbProvider', 'embModelRow', 'embDashKeyRow', ['embLocalModelRow', 'embLocalUrlRow', 'embLocalKeyRow']);
    syncProviderUI('cfgVisionProvider', 'visionModelRow', 'visionDashKeyRow', ['visionLocalModelRow', 'visionLocalUrlRow', 'visionLocalKeyRow']);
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
      embedding_provider: c.embedding_provider || 'dashscope',
      embedding_model: c.embedding_model || '',
      llm_local_model: c.llm_provider === 'local' ? (c.llm_model || '') : '',
      embedding_local_model: c.embedding_provider === 'local' ? (c.embedding_model || '') : '',
      llm_local_base_url: c.llm_local_base_url || '',
      llm_local_api_key: '',
      embedding_local_base_url: c.embedding_local_base_url || '',
      embedding_local_api_key: '',
      vision_provider: c.vision_provider || 'dashscope',
      vision_model: c.vision_model || '',
      vision_local_model: c.vision_provider === 'local' ? (c.vision_model || '') : '',
      vision_local_base_url: c.vision_local_base_url || '',
      vision_local_api_key: '',
      rebuild_max_workers: c.rebuild_max_workers || 4,
      agent_max_rounds: c.agent_max_rounds || 30,
      retrieval_threshold: c.retrieval_threshold != null ? c.retrieval_threshold : 0.3,
      hybrid_bm25_weight: c.hybrid_bm25_weight != null ? c.hybrid_bm25_weight : 0.5,
      system_prompt: c.system_prompt || '',
      expose_network: false,
      llm_model_choices: j.llm_model_choices || [],
      embedding_model_choices: j.embedding_model_choices || [],
      vision_model_choices: j.vision_model_choices || [],
      rebuild_worker_choices: j.rebuild_worker_choices || [],
      agent_max_rounds_choices: j.agent_max_rounds_choices || [],
    };
  } catch (e) {
    showToast('加载配置失败', 'error');
  }
}

// 恢复默认配置：将表单各字段重置为打开设置时的快照值（API Key 已置空）
function resetToDefaultConfig() {
  if (!_defaultConfigSnapshot) { showToast('默认配置未加载', true); return; }
  const d = _defaultConfigSnapshot;
  const lm = document.getElementById('cfgLlmModel');
  const lmc = document.getElementById('cfgLlmModelCustom');
  const em = document.getElementById('cfgEmbModel');
  const emc = document.getElementById('cfgEmbModelCustom');
  const vm = document.getElementById('cfgVisionModel');
  const vmc = document.getElementById('cfgVisionModelCustom');
  const wk = document.getElementById('cfgWorkers');
  const wkc = document.getElementById('cfgWorkersCustom');
  _DASH_KEY_FIELDS.forEach(f => { document.getElementById(f.key).value = d[f.config]; });
  document.getElementById('cfgTavilyKey').value = d.tavily_api_key;
  document.getElementById('cfgChunkSize').value = String(d.chunk_size);
  document.getElementById('cfgOverlap').value = String(d.chunk_overlap_ratio);
  fillModelSelect(lm, lmc, d.llm_model_choices, d.llm_model);
  fillModelSelect(em, emc, d.embedding_model_choices, d.embedding_model);
  fillModelSelect(vm, vmc, d.vision_model_choices, d.vision_model);
  fillModelSelect(wk, wkc, d.rebuild_worker_choices.map(String), String(d.rebuild_max_workers));
  fillChoiceSelect(document.getElementById('cfgMaxRounds'), d.agent_max_rounds_choices, d.agent_max_rounds);
  document.getElementById('cfgLlmProvider').value = d.llm_provider;
  document.getElementById('cfgEmbProvider').value = d.embedding_provider;
  document.getElementById('cfgLlmLocalModel').value = d.llm_local_model;
  document.getElementById('cfgEmbLocalModel').value = d.embedding_local_model;
  document.getElementById('cfgLlmBaseUrl').value = d.llm_local_base_url;
  document.getElementById('cfgLlmLocalKey').value = d.llm_local_api_key;
  document.getElementById('cfgEmbBaseUrl').value = d.embedding_local_base_url;
  document.getElementById('cfgEmbLocalKey').value = d.embedding_local_api_key;
  document.getElementById('cfgVisionProvider').value = d.vision_provider;
  document.getElementById('cfgVisionLocalModel').value = d.vision_local_model;
  document.getElementById('cfgVisionBaseUrl').value = d.vision_local_base_url;
  document.getElementById('cfgVisionLocalKey').value = d.vision_local_api_key;
  document.getElementById('cfgSystemPrompt').value = d.system_prompt;
  document.getElementById('cfgExposeNetwork').checked = !!d.expose_network;
  document.getElementById('cfgThreshold').value = String(d.retrieval_threshold != null ? d.retrieval_threshold : 0.3);
  document.getElementById('cfgBm25Weight').value = String(d.hybrid_bm25_weight != null ? d.hybrid_bm25_weight : 0.5);
  syncProviderUI('cfgLlmProvider', 'llmModelRow', 'llmDashKeyRow', ['llmLocalModelRow', 'llmLocalUrlRow', 'llmLocalKeyRow']);
  syncProviderUI('cfgEmbProvider', 'embModelRow', 'embDashKeyRow', ['embLocalModelRow', 'embLocalUrlRow', 'embLocalKeyRow']);
  syncProviderUI('cfgVisionProvider', 'visionModelRow', 'visionDashKeyRow', ['visionLocalModelRow', 'visionLocalUrlRow', 'visionLocalKeyRow']);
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
};

function _refillModelSelectAfterRefresh(sel, custom, newList) {
  const current = getModelValue(sel, custom);
  const choices = newList || [];
  const effective = (current && choices.includes(current)) ? current : (choices[0] || '');
  fillModelSelect(sel, custom, choices, effective);
}

async function refreshModelLists(category) {
  const m = _MODEL_REFRESH_MAP[category] || _MODEL_REFRESH_MAP.llm;
  const btns = ['btnRefreshLlm', 'btnRefreshEmb', 'btnRefreshVision']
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

document.getElementById('settingsGear').addEventListener('click', openSettings);

// 取消：不保存，直接回到聊天页
document.getElementById('btnSettingsCancel').addEventListener('click', hideSettingsView);
// 恢复默认配置：将表单重置为打开设置时的快照（API Key 置空）
document.getElementById('btnSettingsReset').addEventListener('click', resetToDefaultConfig);

// 应用：保存到配置文件并让后端热生效，然后回到聊天页
document.getElementById('btnSettingsApply').addEventListener('click', async () => {
  const btn = document.getElementById('btnSettingsApply');
  const workers = getWorkerValue();
  if (workers === null) {
    markFieldError(pickModelField('cfgWorkers', 'cfgWorkersCustom'));
    showToast('并发数量必须是 1~100 的整数', true);
    return;
  }
  const llmProvider = document.getElementById('cfgLlmProvider').value;
  const embProvider = document.getElementById('cfgEmbProvider').value;
  const visionProvider = document.getElementById('cfgVisionProvider').value;
  const llmModel = llmProvider === 'local'
    ? document.getElementById('cfgLlmLocalModel').value.trim()
    : getModelValue(document.getElementById('cfgLlmModel'), document.getElementById('cfgLlmModelCustom'));
  const embModel = embProvider === 'local'
    ? document.getElementById('cfgEmbLocalModel').value.trim()
    : getModelValue(document.getElementById('cfgEmbModel'), document.getElementById('cfgEmbModelCustom'));
  const visionModel = visionProvider === 'local'
    ? document.getElementById('cfgVisionLocalModel').value.trim()
    : getModelValue(document.getElementById('cfgVisionModel'), document.getElementById('cfgVisionModelCustom'));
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
  const payload = {
    llm_dashscope_api_key: document.getElementById('cfgLlmDashKey').value.trim(),
    embedding_dashscope_api_key: document.getElementById('cfgEmbDashKey').value.trim(),
    vision_dashscope_api_key: document.getElementById('cfgVisionDashKey').value.trim(),
    tavily_api_key: document.getElementById('cfgTavilyKey').value.trim(),
    chunk_size: Number(document.getElementById('cfgChunkSize').value),
    chunk_overlap_ratio: Number(document.getElementById('cfgOverlap').value),
    llm_model: llmModel,
    embedding_model: embModel,
    rebuild_max_workers: workers,
    agent_max_rounds: Number(document.getElementById('cfgMaxRounds').value) || 30,
    llm_provider: llmProvider,
    llm_local_base_url: document.getElementById('cfgLlmBaseUrl').value.trim(),
    llm_local_api_key: document.getElementById('cfgLlmLocalKey').value.trim(),
    embedding_provider: embProvider,
    embedding_local_base_url: document.getElementById('cfgEmbBaseUrl').value.trim(),
    embedding_local_api_key: document.getElementById('cfgEmbLocalKey').value.trim(),
    vision_provider: visionProvider,
    vision_model: visionModel,
    vision_local_base_url: document.getElementById('cfgVisionBaseUrl').value.trim(),
    vision_local_api_key: document.getElementById('cfgVisionLocalKey').value.trim(),
    system_prompt: document.getElementById('cfgSystemPrompt').value,
    expose_network: document.getElementById('cfgExposeNetwork').checked,
    retrieval_threshold: Number(document.getElementById('cfgThreshold').value),
    hybrid_bm25_weight: Number(document.getElementById('cfgBm25Weight').value),
  };
  btn.disabled = true;
  const oldText = btn.textContent;
  btn.textContent = '应用中…';
  try {
    const r = await fetch('/api/config', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    const j = await r.json();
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
          hideSettingsView();
          if (!rawFiles.length) await loadRawFiles();  // 兜底：设置页打开较早时文件列表可能未加载
          if (rawFiles.length && !rebuilding) {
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
          } else if (!rawFiles.length) {
            showToast('设置已保存；知识库为空，无需重建');
          } else {
            showToast('已有重建任务进行中，完成后请再全量重建一次', true);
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
        hideSettingsView();
      }
    } else if (j.ok) {
      showToast('已保存，但部分服务未能热生效', 'error');
      applyPendingFontSize();
      hideSettingsView();
    } else {
      showToast('保存失败', 'error');
    }
  } catch (e) {
    showToast('保存失败：' + e.message, 'error');
  } finally {
    btn.disabled = false;
    btn.textContent = oldText;
  }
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
  if (rebuilding) return;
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

// 添加：弹出本机文件选择框，真实 HTTP 上传到服务端 Raw，随后立即触发索引重建
const fileInput = document.getElementById('fileInput');
document.getElementById('btnAdd').addEventListener('click', () => {
  if (!rebuilding) fileInput.click();
});
fileInput.addEventListener('change', async () => {
  const files = [...fileInput.files];
  fileInput.value = '';  // 允许重复选择同一文件
  if (!files.length) return;
  await uploadFiles(files);
});

// 统一的文件上传入口（文件选择框 & 拖拽共用）：
// 上传 → 展示冲突/跳过信息 → 对成功保存的文件触发索引重建
async function uploadFiles(fileList) {
  const files = [...fileList].filter(f => /\.(md|doc|docx|pdf)$/i.test(f.name));
  if (!files.length) {
    showToast('没有可上传的文件（仅支持 .md/.doc/.docx/.pdf）', true);
    return;
  }
  const fd = new FormData();
  for (const f of files) fd.append('files', f);
  showToast(`正在上传 ${files.length} 个文件…`);
  try {
    const resp = await fetch('/api/raw_files/upload', { method: 'POST', body: fd });
    const data = await resp.json();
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
    showToast(msg + '，开始建立索引…', conflicts.length > 0);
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

// 侧边栏拖拽上传（不依赖编辑模式，任何时候都可用）
(function setupSidebarDrop() {
  const sidebar = document.getElementById('sidebar');
  let dragDepth = 0;  // dragenter/leave 在子元素间冒泡，用计数器判断是否真正离开侧边栏

  function hasFiles(e) {
    return e.dataTransfer && [...(e.dataTransfer.types || [])].includes('Files');
  }
  sidebar.addEventListener('dragenter', (e) => {
    if (!hasFiles(e)) return;
    e.preventDefault();
    dragDepth++;
    if (!rebuilding) sidebar.classList.add('drag-over');
  });
  sidebar.addEventListener('dragover', (e) => {
    if (!hasFiles(e)) return;
    e.preventDefault();  // 必须阻止默认行为，否则不触发 drop
    e.dataTransfer.dropEffect = rebuilding ? 'none' : 'copy';
  });
  sidebar.addEventListener('dragleave', (e) => {
    if (!hasFiles(e)) return;
    dragDepth = Math.max(0, dragDepth - 1);
    if (dragDepth === 0) sidebar.classList.remove('drag-over');
  });
  sidebar.addEventListener('drop', async (e) => {
    if (!hasFiles(e)) return;
    e.preventDefault();
    dragDepth = 0;
    sidebar.classList.remove('drag-over');
    if (rebuilding) {
      showToast('正在建立索引，请等待当前任务完成后再添加文件', true);
      return;
    }
    const files = [...(e.dataTransfer.files || [])];
    if (files.length) await uploadFiles(files);
  });
  // 兜底：拖出窗口/异常中断时复位状态
  window.addEventListener('dragend', () => { dragDepth = 0; sidebar.classList.remove('drag-over'); });

  // 阻止浏览器默认行为：文件拖到侧边栏以外的区域时，不应直接在浏览器中打开文件
  ['dragover', 'drop'].forEach(ev => window.addEventListener(ev, (e) => {
    if (hasFiles(e) && !sidebar.contains(e.target)) e.preventDefault();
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
    loadRawFiles();
    baseStatus();
  } catch (err) {
    showToast('删除失败：' + err.message, true);
  }
});

// 重建：对选中文件重建 pipeline 数据（全选时等价于完整 pipeline）
document.getElementById('btnRebuild').addEventListener('click', async () => {
  if (rebuilding) { showToast('重建任务正在进行中', true); return; }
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

// 停止：当前文件处理完后停止
document.getElementById('btnStop').addEventListener('click', async () => {
  try {
    const resp = await fetch('/api/rebuild/stop', {method: 'POST'});
    const data = await resp.json().catch(() => ({}));
    showToast(data.ok ? '已请求停止：当前文件处理完后停止，已处理部分数据保持完整' : '当前没有进行中的重建任务');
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
  if (s.running) {
    setRebuildingUI(true);
    setStatus(
      `重建中 ${s.done}/${s.total}` +
      (s.stop_requested ? ' · <b>停止请求已收到，当前文件完成后停止</b>' : '')
    );
    pollTimer = setTimeout(pollRebuildStatus, 1500);
  } else {
    setRebuildingUI(false);
    const failed = Object.entries(s.files || {}).filter(([, f]) => f.status === 'failed');
    const skipped = Object.values(s.files || {}).filter(f => f.status === 'skipped').length;
    // 重建可能改变了文件的索引状态（灰色/黑色），重新拉取文件列表：
    // 解析成功的文件依据最新索引状态立即从灰色恢复黑色
    await loadRawFiles();
    // 失败文件保留红色高亮与失败原因（悬停文件名查看），直到下次重建
    rebuildFiles = Object.fromEntries(failed);
    baseStatus();
    if (failed.length) {
      renderRawFiles();
      setStatus(document.getElementById('sbStatusText').innerHTML +
        ` · <span style="color:#d93025">解析失败 ${failed.length} 个（红色标记，悬停查看原因）</span>`);
    }
    // 阶段B全局收尾（向量库/SQLite 写入）失败：逐文件状态仍为 done，
    // 需依据 fatal_error 单独红字告警，否则会被误认为重建成功
    if (s.fatal_error) {
      setStatus(document.getElementById('sbStatusText').innerHTML +
        ` · <span style="color:#d93025">索引/向量库写入失败：${escapeHtml(s.fatal_error)}</span>`);
    }
    if (s.started_at && s.finished_at) {
      let msg = `重建结束：成功 ${s.succeeded} 个`;
      if (failed.length) msg += `，失败 ${failed.length} 个（列表中红色标记，悬停查看原因；多为接口限流，重新重建即可）`;
      if (skipped) msg += `，未处理 ${skipped} 个（已停止）`;
      showToast(s.fatal_error ? `重建收尾失败：${s.fatal_error}` : msg,
        failed.length > 0 || !!s.fatal_error);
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

