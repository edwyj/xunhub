'use strict';

(() => {
  const element = id => document.getElementById(id);
  if (!element('monitor-dialog')) document.body.insertAdjacentHTML('beforeend', `\n  <dialog id="monitor-dialog" aria-labelledby="monitor-title">
    <div class="dialog-heading"><h2 id="monitor-title">消息来源</h2><button type="button" class="icon-button" id="close-monitor" aria-label="关闭消息来源">×</button></div>
    <p class="dialog-intro">查看会话的最近接收时间，也可以关注或取消关注。</p>
    <div class="monitor-platforms" role="group" aria-label="消息平台">
      <button type="button" id="monitor-tab-wechat" aria-pressed="true" aria-controls="monitor-list">微信</button>
      <button type="button" id="monitor-tab-qq" aria-pressed="false" aria-controls="monitor-list">QQ</button>
    </div>
    <div class="monitor-toolbar">
      <label><span class="sr-only">搜索会话</span><input id="monitor-search" type="search" placeholder="搜索会话名称" autocomplete="off"></label>
      <button type="button" id="monitor-refresh" class="quiet">刷新列表</button>
    </div>
    <p class="monitor-message" id="monitor-status" role="status"></p>
    <p class="form-error" id="monitor-error" role="alert" hidden></p>
    <p class="monitor-message" id="monitor-collector" role="status"></p>
    <ul id="monitor-list" class="monitor-list" aria-label="会话列表"></ul>
  </dialog>`);
  const dialog = element('monitor-dialog');
  const search = element('monitor-search');
  const list = element('monitor-list');
  const status = element('monitor-status');
  const error = element('monitor-error');
  const refresh = element('monitor-refresh');
  const collectorStatus = element('monitor-collector');
  const platforms = {wechat: '微信', qq: 'QQ'};
  const platformButtons = {wechat: element('monitor-tab-wechat'), qq: element('monitor-tab-qq')};
  const kinds = {group: '群聊', direct: '私聊'};
  const collectorLabels = {starting: '正在连接', connecting: '正在核对消息', receiving: '读取中', gap: '接收中，有缺口', recovering: '中断重试中', disconnected: '接收中断', stopped: '已停止', unreadable: '暂不可读取', unknown: '状态未知'};
  const qqCollectorLabels = {
    catching_up: 'XunHub 正在自动补采',
    catching_up_with_gap: 'XunHub 正在自动补采，更早的消息可能没收全',
    gap: '新消息接收正常。此前有一段时间的消息无法确认是否收全',
  };
  const timeFormat = new Intl.DateTimeFormat('zh-CN', {timeZone: 'Asia/Shanghai', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false});
  const searchQueries = {};
  const visibleSources = new Map();
  let activePlatform = 'wechat';
  let catalog = null;
  let sourceSnapshot = null;
  let busy = false;
  let current = false;

  function node(tag, className, text = '') {
    const item = document.createElement(tag);
    item.className = className;
    item.textContent = text;
    return item;
  }

  async function request(method, body) {
    const response = await fetch('/api/monitoring', {
      method,
      cache: 'no-store',
      headers: body ? {'Content-Type': 'application/json'} : {},
      body: body ? JSON.stringify(body) : undefined,
      signal: AbortSignal.timeout(10000),
    });
    if (response.ok) return response.json();
    const payload = await response.json().catch(() => null);
    const problem = new Error(typeof payload?.detail === 'string' ? payload.detail : '请求未完成，请刷新列表后重试。');
    problem.status = response.status;
    throw problem;
  }

  function showError(message = '') {
    error.textContent = message;
    error.hidden = !message;
  }

  function collectorLabel(platform, state) {
    if (platform === 'qq' && Object.hasOwn(qqCollectorLabels, state)) return qqCollectorLabels[state];
    return Object.hasOwn(collectorLabels, state) ? collectorLabels[state] : '状态未知';
  }

  function sourceNotes(source, enabled) {
    if (!source) return enabled ? ['尚无接收记录'] : [];
    const received = source.last_received_at && new Date(source.last_received_at);
    const time = received && Number.isFinite(received.getTime()) ? timeFormat.format(received) : '';
    const stamp = !time ? '尚无接收记录' : source.status === 'sample' ? `仅有历史样本 · ${time}` : `最近收到 ${time}`;
    const qqStatus = source.platform === 'qq';
    const state = enabled !== false && source.collector_state && !(qqStatus && sourceSnapshot?.stale)
      ? collectorLabel(source.platform, source.collector_state) : '';
    const notes = [[stamp, state].filter(Boolean).join(' · ')];
    if (state && !['receiving', 'starting', 'connecting'].includes(source.collector_state) && source.collector_detail &&
        !(qqStatus && Object.hasOwn(qqCollectorLabels, source.collector_state))) {
      notes.push(source.collector_detail.replaceAll('监听', '关注'));
    }
    const delivery = sourceSnapshot?.delivery?.sources?.find(record => record.source_id === source.id);
    if (delivery?.phase === 'paused') notes.push('提醒已暂停');
    if (delivery?.unconfirmed) notes.push(`${delivery.unconfirmed} 条提醒的提交结果待核对`);
    if (delivery?.observation?.state === 'unavailable') notes.push('整理记录暂时无法核对');
    if (delivery?.intake?.state === 'ready') {
      const waiting = (delivery.intake.feed_pending || 0) + (delivery.intake.queued_pending || 0);
      if (waiting) notes.push(`${waiting} 条消息等待整理`);
      if (delivery.intake.queued_failed) notes.push(`${delivery.intake.queued_failed} 条消息整理失败`);
    }
    return notes;
  }

  function renderReception() {
    if (!sourceSnapshot) return;
    const {sources, collectors, stale, deliveryStale} = sourceSnapshot;
    const lookup = new Map(sources.map(source => [source.id, source]));
    const backends = activePlatform === 'qq' ? ['qq_database', 'qq_background'] : ['wechat_background', 'wechat_db_probe'];
    const collector = backends.map(id => collectors.find(value => value.id === id)).find(Boolean);
    const statusText = collector && !(stale && activePlatform === 'qq')
      ? `${platforms[activePlatform]}接收 · ${collectorLabel(activePlatform, collector.state)}` : '';
    const staleNote = sources.some(source => visibleSources.has(source.id)) ? '显示上次接收记录' : '暂时无法核对接收情况';
    const noAction = statusText && activePlatform === 'qq' && collector.state === 'catching_up_with_gap';
    const message = [statusText, noAction ? '无需操作' : '', stale ? staleNote : deliveryStale ? '提醒状态待重新核对' : '']
      .filter(Boolean).join(' · ');
    if (collectorStatus.textContent !== message) collectorStatus.textContent = message;
    for (const [id, {meta, enabled}] of visibleSources) {
      const message = sourceNotes(lookup.get(id), enabled).join('。');
      if (meta.textContent !== message) meta.textContent = message;
    }
  }

  function render(targetToFocus = null) {
    refresh.disabled = busy;
    visibleSources.clear();
    list.setAttribute('aria-label', `${platforms[activePlatform]}会话列表`);
    if (!catalog) {
      list.replaceChildren();
      return;
    }
    const query = search.value.trim().toLocaleLowerCase();
    const targets = catalog.targets.filter(t => t.platform === activePlatform &&
      `${t.name} ${t.target_id} ${kinds[t.kind]}`.toLocaleLowerCase().includes(query)
    ).sort((left, right) => Number(right.enabled) - Number(left.enabled));
    let focus = null;
    const rows = targets.map(target => {
      const row = node('li', 'monitor-row');
      const body = node('div', 'monitor-row-body');
      body.append(node('strong', '', target.name), node('small', '', `${kinds[target.kind]} · ${target.target_id}`));
      const meta = node('small', 'monitor-reception');
      if (target.source_id) visibleSources.set(target.source_id, {meta, enabled: target.enabled});
      body.append(meta);
      const action = node('button', target.enabled ? 'quiet' : 'secondary', target.enabled ? '取消关注' : '关注');
      action.type = 'button';
      action.disabled = busy || !current || (!target.enabled && !catalog.platforms[target.platform]);
      action.setAttribute('aria-label', `${action.textContent} ${target.name} (${platforms[target.platform]}${kinds[target.kind]})`);
      action.addEventListener('click', () => save({
        platform: target.platform,
        kind: target.kind,
        target_id: target.target_id,
        enabled: !target.enabled,
        revision: target.revision,
      }));
      if (targetToFocus && target.platform === targetToFocus.platform && target.kind === targetToFocus.kind && target.target_id === targetToFocus.target_id) focus = action;
      row.append(body, action);
      return row;
    });
    if (!rows.length) {
      const message = query ? '没有匹配的会话。' : `暂无可选会话。请确认已登录${platforms[activePlatform]}，再刷新列表。`;
      rows.push(node('li', 'monitor-empty', message));
    }
    const scroll = list.scrollTop;
    list.replaceChildren(...rows);
    list.scrollTop = scroll;
    renderReception();
    if (focus && !focus.disabled && dialog.open) focus.focus({preventScroll: true});
  }

  function selectPlatform(next) {
    if (next === activePlatform) return;
    searchQueries[activePlatform] = search.value;
    platformButtons[activePlatform].setAttribute('aria-pressed', 'false');
    activePlatform = next;
    platformButtons[activePlatform].setAttribute('aria-pressed', 'true');
    search.value = searchQueries[activePlatform] ?? '';
    list.scrollTop = 0;
    render();
  }

  function setBusy(value) {
    busy = value;
    list.setAttribute('aria-busy', String(value));
  }

  async function load() {
    if (busy) return;
    document.dispatchEvent(new CustomEvent('xunhub:refresh-sources'));
    setBusy(true);
    status.textContent = '正在读取会话…';
    showError();
    render();
    try {
      catalog = await request('GET');
      current = true;
      status.textContent = '';
    } catch (_) {
      current = false;
      status.textContent = '';
      showError('暂时无法读取消息来源，请刷新列表。');
    } finally {
      setBusy(false);
      render();
    }
  }

  async function save(update) {
    if (busy || !current) return;
    setBusy(true);
    status.textContent = '正在保存…';
    showError();
    render();
    try {
      catalog = await request('PUT', update);
      status.textContent = update.enabled ? '已关注会话。' : '已取消关注。';
      document.dispatchEvent(new CustomEvent('xunhub:refresh-sources', {detail: {afterWrite: true}}));
    } catch (problem) {
      status.textContent = '';
      if (problem.status === 409) {
        setBusy(false);
        await load();
        if (current) status.textContent = '关注设置已更新，请重新选择。';
      } else if (!problem.status) {
        current = false;
        showError('暂时无法确认是否保存成功，请刷新列表核对。');
      } else {
        showError(problem.message);
      }
    } finally {
      setBusy(false);
      render(update);
    }
  }

  async function openMonitor() {
    if (!dialog.open) dialog.showModal();
    await load();
  }
  document.addEventListener('xunhub:source-status', event => {
    sourceSnapshot = event.detail;
    if (dialog.open) renderReception();
  });
  document.dispatchEvent(new CustomEvent('xunhub:source-status-request'));
  element('monitor-button').addEventListener('click', openMonitor);
  element('close-monitor').addEventListener('click', () => dialog.close());
  refresh.addEventListener('click', load);
  search.addEventListener('input', () => render());
  for (const [value, button] of Object.entries(platformButtons)) {
    button.addEventListener('click', () => selectPlatform(value));
  }
  if (new URLSearchParams(location.search).get('view') === 'monitor') void openMonitor();
})();
