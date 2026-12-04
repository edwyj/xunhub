'use strict';

(() => {
  const byId = id => document.getElementById(id);
  document.body.insertAdjacentHTML('beforeend', `
    <dialog id="model-settings" aria-labelledby="model-settings-title">
      <div class="reminder-heading">
        <h2 id="model-settings-title">整理与模型</h2>
        <button type="button" id="close-model-settings" class="reminder-close" aria-label="关闭模型设置">
          <svg viewBox="0 0 20 20" width="17" height="17" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" aria-hidden="true"><path d="m5 5 10 10M15 5 5 15"/></svg>
        </button>
      </div>
      <p class="dialog-intro">本地模型负责每日摘要和即时判断。关闭后采集、规则事项和桌面提醒照常。</p>
      <div class="reminder-control">
        <div><p>启用本地模型</p><p id="model-state-note" role="status">正在读取…</p></div>
        <button type="button" id="model-enabled" class="reminder-toggle" role="switch" aria-checked="true">
          <span class="reminder-track" aria-hidden="true"></span>
        </button>
      </div>
      <div class="model-presets" role="group" aria-label="预设">
        <button type="button" data-preset="standard">标准（6 线程）</button>
        <button type="button" data-preset="saver">省电（4 线程）</button>
        <button type="button" data-preset="off">关闭</button>
      </div>
      <div class="model-grid">
        <label>CPU 线程 <select id="model-threads"></select>
          <small id="model-threads-source"></small></label>
        <label>保持加载（秒）<input id="model-idle" type="number" min="5" max="120" step="1">
          <small>请求后继续留在内存的时间；改值后会重新加载。</small></label>
      </div>
      <div class="model-grid">
        <label>即时提醒 <select id="model-urgent">
          <option value="off">关闭（不判断）</option>
          <option value="observe">仅记录（不弹窗）</option>
          <option value="notify">开启（允许弹窗）</option>
        </select></label>
        <label>摘要刷新 <select id="model-refresh"></select>
          <small>当前这一天每隔多久重新整理一次；推荐 5 小时。</small></label>
      </div>
      <div class="reminder-control">
        <div><p>电池上继续自动整理</p><small>关闭后使用电池时推迟自动摘要，接电继续；手动整理不受影响。</small></div>
        <button type="button" id="model-battery" class="reminder-toggle" role="switch" aria-checked="true">
          <span class="reminder-track" aria-hidden="true"></span>
        </button>
      </div>
      <p id="model-stats" class="trace-note"></p>
      <p id="model-error" class="form-error" role="alert" hidden></p>
      <div class="dialog-actions">
        <button type="button" class="quiet" id="model-reset">恢复默认</button>
        <button type="button" class="primary" id="model-save">保存</button>
      </div>
    </dialog>`);

  const dialog = byId('model-settings');
  const toggle = byId('model-enabled');
  const threads = byId('model-threads');
  const idle = byId('model-idle');
  const urgent = byId('model-urgent');
  const refresh = byId('model-refresh');
  const battery = byId('model-battery');
  const note = byId('model-state-note');
  const stats = byId('model-stats');
  const errorBox = byId('model-error');
  const save = byId('model-save');
  const reset = byId('model-reset');
  let current = null;
  let busy = false;

  for (const value of [1, 2, 4, 6, 8, 12, 16]) {
    const option = document.createElement('option');
    option.value = String(value);
    option.textContent = String(value);
    threads.append(option);
  }
  for (const value of [1, 3, 5, 8, 12, 24]) {
    const option = document.createElement('option');
    option.value = String(value);
    option.textContent = value === 5 ? '5 小时（推荐）' : `${value} 小时`;
    refresh.append(option);
  }

  async function request(path, options = {}) {
    const response = await fetch(path, {cache: 'no-store', signal: AbortSignal.timeout(15000), ...options});
    let body = {};
    try { body = await response.json(); } catch (_) {}
    if (!response.ok) {
      const detail = body.detail;
      const field = detail && typeof detail === 'object' ? detail.field : '';
      throw new Error(field ? `参数「${field}」无效。` : '保存失败，请稍后再试。');
    }
    return body;
  }

  function errorText(message = '') {
    errorBox.hidden = !message;
    errorBox.textContent = message;
  }

  function render(payload) {
    current = payload;
    const settings = payload.settings || {};
    const state = payload.state || {};
    toggle.setAttribute('aria-checked', String(Boolean(settings.model_enabled)));
    const threadValue = String(settings.threads);
    if (![...threads.options].some(option => option.value === threadValue)) {
      const extra = document.createElement('option');
      extra.value = threadValue;
      extra.textContent = threadValue;
      threads.append(extra);
    }
    threads.value = threadValue;
    idle.value = String(settings.idle_seconds);
    urgent.value = settings.urgent_mode;
    const refreshValue = String(settings.refresh_hours);
    if (![...refresh.options].some(option => option.value === refreshValue)) {
      const extra = document.createElement('option');
      extra.value = refreshValue;
      extra.textContent = `${refreshValue} 小时`;
      refresh.append(extra);
    }
    refresh.value = refreshValue;
    battery.setAttribute('aria-checked', String(settings.battery_policy !== 'defer_scheduled'));
    const sources = state.sources || {};
    byId('model-threads-source').textContent =
      sources.threads === 'database' ? '当前来自：设置' : '当前来自：配置文件';
    note.textContent = !state.configured
      ? '未配置本地推理程序，无法开启。'
      : state.loaded ? '模型已加载' : settings.model_enabled ? '模型未加载（按需启动）' : '模型已关闭';
    const digest = (state.stats || {}).digest || {};
    const parts = [];
    if (digest.last_seconds != null) parts.push(`上次整理用时 ${digest.last_seconds} 秒`);
    if (digest.queue_depth) parts.push(`排队 ${digest.queue_depth}`);
    if ((state.stats || {}).resumed_at) parts.push(`休眠恢复于 ${state.stats.resumed_at.slice(11, 16)}`);
    stats.textContent = parts.join(' · ');
    toggle.setAttribute('aria-disabled', String(busy));
    save.disabled = busy;
    reset.disabled = busy;
  }

  async function load() {
    try {
      render(await request('/api/model/settings'));
      errorText('');
    } catch (error) {
      note.textContent = '暂时无法读取模型设置。';
      errorText(error.message);
    }
  }

  async function submit(changes, requestFn) {
    if (busy) return;
    busy = true;
    if (current) render(current);
    errorText('');
    let saved = false;
    try {
      render(await requestFn(changes));
      saved = true;
    } catch (error) {
      errorText(error.message);
    } finally {
      busy = false;
      // On failure keep the user's edits; only clear the busy state.
      if (saved && current) render(current);
      else {
        save.disabled = false;
        reset.disabled = false;
        toggle.setAttribute('aria-disabled', 'false');
      }
    }
  }

  byId('open-model-settings').addEventListener('click', () => {
    dialog.showModal();
    void load();
  });
  byId('close-model-settings').addEventListener('click', () => dialog.close());
  dialog.addEventListener('cancel', event => { if (busy) event.preventDefault(); });

  battery.addEventListener('click', () => {
    if (busy || !current) return;
    const next = battery.getAttribute('aria-checked') !== 'true';
    void submit({battery_policy: next ? 'keep_running' : 'defer_scheduled'},
      body => request('/api/model/settings', {
        method: 'PUT', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)}));
  });

  toggle.addEventListener('click', () => {
    if (busy || !current) return;
    const next = toggle.getAttribute('aria-checked') !== 'true';
    void submit({model_enabled: next}, body => request('/api/model/settings', {
      method: 'PUT', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)}));
  });

  function applyPreset(name) {
    return submit({name}, body => request('/api/model/settings/preset', {
      method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)}));
  }

  for (const button of dialog.querySelectorAll('[data-preset]')) {
    button.addEventListener('click', () => void applyPreset(button.dataset.preset));
  }

  save.addEventListener('click', () => {
    if (busy) return;
    void submit({
      threads: Number(threads.value),
      idle_seconds: Number(idle.value),
      urgent_mode: urgent.value,
      refresh_hours: Number(refresh.value),
      battery_policy: battery.getAttribute('aria-checked') === 'true'
        ? 'keep_running' : 'defer_scheduled',
    }, body => request('/api/model/settings', {
      method: 'PUT', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)}));
  });

  reset.addEventListener('click', () => void applyPreset('standard'));
})();
