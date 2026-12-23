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
// 页内确认框：appConfirm(message, {okText, danger, saveAllText, onSaveAll}) -> Promise<boolean|'saveAll'>
// 点确定 resolve(true)；取消/Esc/点遮罩 resolve(false)；
// 提供 onSaveAll 时显示「保存全部」按钮（左对齐布局），点击后执行异步保存：
// 保存成功 resolve('saveAll')；保存失败保持弹框、展示错误并允许重试。
let _confirmResolve = null;
let _confirmBusy = false;   // 保存进行中：禁用按钮、屏蔽 Esc/遮罩取消
let _confirmOpts = null;
function appConfirm(message, opts) {
  opts = opts || {};
  _confirmOpts = opts;
  return new Promise(resolve => {
    const mask = document.getElementById('confirmModal');
    const actions = document.getElementById('confirmActions');
    const okBtn = document.getElementById('confirmOk');
    const saveAllBtn = document.getElementById('confirmSaveAll');
    const errEl = document.getElementById('confirmErr');
    document.getElementById('confirmMsg').textContent = message;
    okBtn.textContent = opts.okText || '确定';
    okBtn.classList.toggle('danger', !!opts.danger);
    const hasSaveAll = typeof opts.onSaveAll === 'function';
    saveAllBtn.hidden = !hasSaveAll;
    saveAllBtn.disabled = false;
    saveAllBtn.textContent = opts.saveAllText || '保存全部';
    actions.classList.toggle('exit', hasSaveAll);
    errEl.hidden = true;
    errEl.textContent = '';
    _confirmBusy = false;
    _confirmResolve = (v) => {
      mask.classList.remove('show');
      // 复位扩展控件，避免影响下一次普通确认框
      saveAllBtn.hidden = true;
      actions.classList.remove('exit');
      errEl.hidden = true;
      resolve(v);
    };
    mask.classList.add('show');
    setTimeout(() => okBtn.focus(), 30);
  });
}
(function () {
  const mask = document.getElementById('confirmModal');
  const okBtn = document.getElementById('confirmOk');
  const cancelBtn = document.getElementById('confirmCancel');
  const saveAllBtn = document.getElementById('confirmSaveAll');
  const errEl = document.getElementById('confirmErr');
  const done = (v) => { if (_confirmResolve) { const r = _confirmResolve; _confirmResolve = null; r(v); } };
  okBtn.addEventListener('click', () => { if (!_confirmBusy) done(true); });
  cancelBtn.addEventListener('click', () => { if (!_confirmBusy) done(false); });
  saveAllBtn.addEventListener('click', async () => {
    if (_confirmBusy || !_confirmOpts || typeof _confirmOpts.onSaveAll !== 'function') return;
    _confirmBusy = true;
    okBtn.disabled = true;
    cancelBtn.disabled = true;
    saveAllBtn.disabled = true;
    saveAllBtn.textContent = '保存中…';
    errEl.hidden = true;
    try {
      const res = await _confirmOpts.onSaveAll();
      if (res && res.ok) { done('saveAll'); return; }
      errEl.textContent = (res && res.error) || '部分文件保存失败，未退出。可重试或选择其他操作。';
    } catch (e) {
      errEl.textContent = '保存过程出错，未退出。可重试或选择其他操作。';
    }
    // 保存未完全成功：恢复按钮允许重试/改选，弹框保持打开
    errEl.hidden = false;
    _confirmBusy = false;
    okBtn.disabled = false;
    cancelBtn.disabled = false;
    saveAllBtn.disabled = false;
    saveAllBtn.textContent = _confirmOpts.saveAllText || '保存全部';
  });
  mask.addEventListener('mousedown', (e) => { if (e.target === mask && !_confirmBusy) done(false); });
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && mask.classList.contains('show') && !_confirmBusy) { e.preventDefault(); done(false); }
  });
})();
