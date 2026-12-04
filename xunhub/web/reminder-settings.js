'use strict';

(() => {
  const byId = id => document.getElementById(id);
  document.body.insertAdjacentHTML('beforeend', `
    <dialog id="reminder-settings" aria-labelledby="reminder-settings-title" aria-describedby="reminder-description">
      <div class="reminder-heading">
        <h2 id="reminder-settings-title">桌面提醒</h2>
        <button type="button" id="close-reminder-settings" class="reminder-close" aria-label="关闭桌面提醒设置" autofocus>
          <svg viewBox="0 0 20 20" width="17" height="17" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" aria-hidden="true"><path d="m5 5 10 10M15 5 5 15"/></svg>
        </button>
      </div>
      <p id="reminder-description">XunHub 在后台运行时，新的紧急事项可在 Windows 桌面弹出提醒。</p>
      <div class="reminder-control">
        <div>
          <p id="reminder-switch-label">接收桌面提醒</p>
          <p id="notification-note" role="status">正在读取…</p>
        </div>
        <button type="button" id="notification-button" class="reminder-toggle" role="switch"
          aria-labelledby="reminder-switch-label" aria-checked="false" aria-disabled="true">
          <span class="reminder-track" aria-hidden="true"></span>
        </button>
      </div>
      <button type="button" id="retry-reminder-settings" class="text-button" hidden>重新读取</button>
    </dialog>`);
  const dialog = byId('reminder-settings');
  const toggle = byId('notification-button');
  const note = byId('notification-note');
  const retry = byId('retry-reminder-settings');
  let desktop = null;
  let busy = false;

  async function request(path, options = {}) {
    const response = await fetch(path, {cache: 'no-store', signal: AbortSignal.timeout(10000), ...options});
    if (!response.ok) throw new Error('Desktop reminder request failed');
    return response.json();
  }

  function render(message, failed = false) {
    toggle.setAttribute('aria-disabled', String(busy || desktop === null));
    toggle.setAttribute('aria-checked', String(desktop?.enabled === true));
    dialog.dataset.unavailable = String(desktop === null);
    retry.hidden = !failed;
    note.textContent = message || (desktop.enabled
      ? desktop.available ? '已开启' : '已开启，等待后台就绪'
      : '已关闭');
  }

  async function load() {
    if (busy) return;
    busy = true;
    desktop = null;
    render('正在读取…');
    try {
      desktop = (await request('/api/health')).desktop_notifications ?? null;
    } catch (_) {
      desktop = null;
    } finally {
      busy = false;
    }
    render(desktop === null ? '暂时无法读取设置' : '', desktop === null);
  }

  byId('open-reminder-settings').addEventListener('click', () => {
    dialog.showModal();
    void load();
  });

  byId('close-reminder-settings').addEventListener('click', () => dialog.close());
  retry.addEventListener('click', async () => {
    await load();
    if (dialog.open) (desktop ? toggle : retry).focus();
  });
  toggle.addEventListener('click', async () => {
    if (busy || desktop === null) return;
    busy = true;
    render('正在保存…');
    try {
      const result = await request('/api/notifications/desktop', {method: 'POST',
        headers: {'Content-Type': 'application/json'}, body: JSON.stringify({enabled: !desktop.enabled})});
      desktop = {...desktop, enabled: result.enabled};
    } catch (_) {
      desktop = null;
    } finally {
      busy = false;
    }
    render(desktop === null ? '暂时无法确认是否已保存' : '', desktop === null);
  });
})();
