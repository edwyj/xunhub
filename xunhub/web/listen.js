'use strict';

(() => {
  const element = id => document.getElementById(id);
  if (!element('monitor-dialog')) document.body.insertAdjacentHTML('beforeend', `\n  <dialog id="monitor-dialog" aria-labelledby="monitor-title">
    <div class="dialog-heading"><h2 id="monitor-title">消息来源</h2><button type="button" class="icon-button" id="close-monitor" aria-label="关闭消息来源">×</button></div>
    <p class="dialog-intro" id="monitor-intro">先接入账号，再选希望接收通知的会话。</p>
    <div class="monitor-platforms" role="group" aria-label="消息平台">
      <button type="button" id="monitor-tab-wechat" aria-pressed="true" aria-controls="monitor-list">微信</button>
      <button type="button" id="monitor-tab-qq" aria-pressed="false" aria-controls="monitor-list">QQ</button>
    </div>
    <section class="source-account" id="source-account" aria-label="账号接入">
      <p class="monitor-message" id="source-account-status" role="status"></p>
      <p class="form-error" id="source-account-error" role="alert" hidden></p>
      <div class="source-account-empty" id="source-account-empty">
        <button type="button" id="source-connect-auto" class="primary">自动查找账号</button>
        <button type="button" id="source-connect-manual" class="quiet">手动选择</button>
        <button type="button" id="source-cancel-change" class="text-button" hidden>取消更换</button>
      </div>
      <p class="source-browser-note" id="source-browser-note" hidden>接入账号请在 XunHub 桌面版操作；在浏览器里仍可管理会话。</p>
      <div class="source-consent" id="source-consent" hidden>
        <p>XunHub 只在本机查找已登录的微信或 QQ 账号数据，用于读取消息，不会上传。是否继续？</p>
        <div class="dialog-actions">
          <button type="button" id="source-consent-cancel" class="quiet">取消</button>
          <button type="button" id="source-consent-start" class="primary">开始查找</button>
        </div>
      </div>
      <div class="source-candidates" id="source-candidates" hidden>
        <p class="monitor-message" id="source-candidates-note">找到这些账号，选择一个接入。</p>
        <div id="source-candidate-list" role="radiogroup" aria-label="找到的账号"></div>
        <div class="dialog-actions">
          <button type="button" id="source-candidates-cancel" class="quiet">取消</button>
          <button type="button" id="source-candidates-save" class="primary">接入所选账号</button>
        </div>
      </div>
      <div class="source-connected" id="source-connected" hidden>
        <span class="source-connected-dot" aria-hidden="true"></span>
        <div class="source-connected-body"><strong id="source-connected-name"></strong><small id="source-connected-note"></small></div>
        <button type="button" id="source-change" class="quiet">更换账号</button>
        <button type="button" id="source-disconnect" class="text-button">解除接入</button>
      </div>
    </section>
    <div class="monitor-toolbar">
      <label><span class="sr-only">搜索会话</span><input id="monitor-search" type="search" placeholder="搜索会话名称" autocomplete="off"></label>
      <button type="button" id="monitor-refresh" class="quiet">刷新列表</button>
    </div>
    <p class="monitor-message" id="monitor-status" role="status"></p>
    <p class="form-error" id="monitor-error" role="alert" hidden></p>
    <p class="monitor-message" id="monitor-collector" role="status"></p>
    <ul id="monitor-list" class="monitor-list" aria-label="会话列表"></ul>
    <div class="dialog-actions source-footer"><button type="button" id="source-later" class="quiet" hidden>稍后接入</button></div>
  </dialog>`);
  const dialog = element('monitor-dialog');
  const intro = element('monitor-intro');
  const search = element('monitor-search');
  const list = element('monitor-list');
  const status = element('monitor-status');
  const error = element('monitor-error');
  const refresh = element('monitor-refresh');
  const collectorStatus = element('monitor-collector');
  const platformNames = {wechat: '微信', qq: 'QQ'};
  const platformButtons = {wechat: element('monitor-tab-wechat'), qq: element('monitor-tab-qq')};
  const kinds = {group: '群聊', direct: '私聊'};
  const accountStatus = element('source-account-status');
  const accountError = element('source-account-error');
  const accountEmpty = element('source-account-empty');
  const browserNote = element('source-browser-note');
  const consent = element('source-consent');
  const candidatesPanel = element('source-candidates');
  const candidateList = element('source-candidate-list');
  const candidatesNote = element('source-candidates-note');
  const connected = element('source-connected');
  const connectedName = element('source-connected-name');
  const connectedNote = element('source-connected-note');
  const laterButton = element('source-later');
  const collectorLabels = {starting: '正在连接', connecting: '正在核对消息', receiving: '读取中', gap: '接收中，有缺口', recovering: '中断重试中', disconnected: '接收中断', stopped: '已停止', unreadable: '暂不可读取', unknown: '状态未知'};
  const qqCollectorLabels = {
    catching_up: 'XunHub 正在自动补采',
    catching_up_with_gap: 'XunHub 正在自动补采，更早的消息可能没收全',
    gap: '新消息接收正常。此前有一段时间的消息无法确认是否收全',
  };
  const timeFormat = new Intl.DateTimeFormat('zh-CN', {timeZone: 'Asia/Shanghai', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false});
  const searchQueries = {};
  const visibleSources = new Map();
  const host = window.chrome?.webview ?? null;
  const account = {
    wechat: {known: false, configured: false, name: '', discovering: false, consent: false, candidates: null, selected: '', error: '', saving: false, editing: false},
    qq: {known: false, configured: false, name: '', discovering: false, consent: false, candidates: null, selected: '', error: '', saving: false, editing: false},
  };
  const pending = new Map();
  let requestSequence = 0;
  let uiState = null;
  let activePlatform = 'wechat';
  let catalog = null;
  let sourceSnapshot = null;
  let busy = false;
  let current = false;
  // The desktop host serializes account changes per profile. Mirror that in
  // the page: while any platform is being written, both platforms' account
  // actions stay disabled and switching tabs still works.
  let accountWrite = '';
  let accountWriteStatus = '';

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

  function hostRequest(command, payload = {}) {
    if (!host) {
      return Promise.reject(Object.assign(new Error('接入账号请在 XunHub 桌面版操作。'), {code: 'desktop_required'}));
    }
    const id = String(++requestSequence);
    return new Promise((resolve, reject) => {
      const timer = window.setTimeout(() => {
        pending.delete(id);
        reject(Object.assign(new Error('桌面程序没有及时响应，请重试。'), {code: 'timeout'}));
      }, 30000);
      pending.set(id, {resolve, reject, timer});
      host.postMessage({type: 'xunhub:sources', id, command, ...payload});
    });
  }

  host?.addEventListener('message', event => {
    const message = event.data;
    if (!message || typeof message !== 'object') return;
    if (message.type === 'xunhub:sources-open') {
      void openMonitor();
      return;
    }
    if (message.type !== 'xunhub:sources-reply') return;
    const entry = pending.get(message.id);
    if (!entry) return;
    pending.delete(message.id);
    window.clearTimeout(entry.timer);
    entry.resolve(message);
  });

  function showError(message = '') {
    error.textContent = message;
    error.hidden = !message;
  }

  function platformName(platform = activePlatform) {
    return platformNames[platform] ?? platform;
  }

  function accountConfigured(platform = activePlatform) {
    return host ? Boolean(account[platform]?.configured) : Boolean(catalog?.platforms?.[platform]);
  }

  function setAccountStatus(message = '') {
    accountStatus.textContent = message;
  }

  function setAccountError(message = '') {
    const state = account[activePlatform];
    if (state) state.error = message;
    renderAccount();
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
      ? `${platformNames[activePlatform]}接收 · ${collectorLabel(activePlatform, collector.state)}` : '';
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
    list.setAttribute('aria-label', `${platformNames[activePlatform]}会话列表`);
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
      action.setAttribute('aria-label', `${action.textContent} ${target.name} (${platformNames[target.platform]}${kinds[target.kind]})`);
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
      const message = query ? '没有匹配的会话。'
        : accountConfigured() ? `暂无可选会话。请确认已登录${platformName()}，再刷新列表。`
        : `先在上方接入${platformName()}账号，再刷新列表。`;
      rows.push(node('li', 'monitor-empty', message));
    }
    const scroll = list.scrollTop;
    list.replaceChildren(...rows);
    list.scrollTop = scroll;
    renderReception();
    if (focus && !focus.disabled && dialog.open) focus.focus({preventScroll: true});
  }

  function renderCandidateList(state) {
    const candidates = state.candidates ?? [];
    const rows = candidates.map((candidate, index) => {
      const label = node('label', 'source-candidate');
      const radio = document.createElement('input');
      radio.type = 'radio';
      radio.name = 'source-account';
      radio.value = candidate.path;
      radio.checked = candidate.path === state.selected || (!state.selected && index === 0);
      if (radio.checked) state.selected = candidate.path;
      radio.addEventListener('change', () => {
        state.selected = candidate.path;
      });
      const body = node('span', 'source-candidate-body');
      body.append(node('strong', '', candidate.account), node('small', '', `${platformName()}账号 · 本地账号数据`));
      label.append(radio, body);
      return label;
    });
    candidateList.replaceChildren(...rows);
  }

  function renderAccount() {
    const state = account[activePlatform];
    const configured = accountConfigured();
    const locked = Boolean(accountWrite) || state.saving;
    intro.textContent = configured
      ? `已接入${platformName()}。选择希望接收通知的会话。`
      : '先接入账号，再选希望接收通知的会话。';
    accountError.textContent = state.error;
    accountError.hidden = !state.error;
    browserNote.hidden = Boolean(host) || configured;
    const showingCandidates = Boolean(state.candidates && state.candidates.length);
    accountEmpty.hidden = (configured && !state.editing) || !host || state.discovering || showingCandidates || state.consent;
    consent.hidden = !host || !state.consent;
    candidatesPanel.hidden = !host || !showingCandidates;
    connected.hidden = !configured || state.editing;
    connectedName.textContent = host ? (state.name || '已接入账号') : `${platformName()}已接入`;
    connectedNote.textContent = host ? '消息接收已开启' : '可在 XunHub 桌面版更换账号';
    element('source-cancel-change').hidden = !state.editing;
    if (showingCandidates) {
      candidatesNote.textContent = state.candidates.length > 1
        ? `找到 ${state.candidates.length} 个账号，选择一个接入。`
        : '确认接入这个账号。';
      renderCandidateList(state);
    }
    const save = element('source-candidates-save');
    save.disabled = locked || !state.selected;
    element('source-connect-auto').disabled = locked;
    element('source-connect-manual').disabled = locked;
    element('source-consent-start').disabled = locked;
    element('source-consent-cancel').disabled = locked;
    element('source-change').disabled = locked;
    element('source-disconnect').disabled = locked;
    element('source-candidates-cancel').disabled = locked;
    element('source-cancel-change').disabled = locked;
    element('source-disconnect').hidden = !host;
    element('source-disconnect').setAttribute('aria-label', `解除${platformName()}账号接入`);
    if (accountWrite) {
      accountWriteStatus = accountWrite === activePlatform
        ? '正在保存接入设置…'
        : `正在更新${platformNames[accountWrite]}的接入设置…`;
      setAccountStatus(accountWriteStatus);
    } else if (accountWriteStatus) {
      if (accountStatus.textContent === accountWriteStatus) setAccountStatus('');
      accountWriteStatus = '';
    }
    const consentCopy = consent.querySelector?.('p');
    if (consentCopy) {
      consentCopy.textContent =
        `XunHub 只在本机查找已登录的${platformName()}账号数据，用于读取消息，不会上传。是否继续？`;
    }
    laterButton.hidden = !(host && uiState?.onboarding?.status === 'pending' && !configured);
    if (laterButton.parentElement) laterButton.parentElement.hidden = laterButton.hidden;
  }

  function selectPlatform(next) {
    if (next === activePlatform) return;
    searchQueries[activePlatform] = search.value;
    platformButtons[activePlatform].setAttribute('aria-pressed', 'false');
    activePlatform = next;
    platformButtons[activePlatform].setAttribute('aria-pressed', 'true');
    search.value = searchQueries[activePlatform] ?? '';
    list.scrollTop = 0;
    setAccountStatus('');
    renderAccount();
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
      renderAccount();
    }
  }

  async function refreshAccount() {
    if (!host) {
      renderAccount();
      return;
    }
    try {
      const reply = await hostRequest('state');
      if (reply.ok) {
        for (const name of ['wechat', 'qq']) {
          const value = reply.platforms?.[name];
          if (!value) continue;
          Object.assign(account[name], {known: true, configured: Boolean(value.configured), name: value.account || ''});
        }
        for (const name of ['wechat', 'qq']) account[name].error = '';
      } else {
        account[activePlatform].error = reply.message || '暂时无法读取账号状态。';
      }
    } catch (problem) {
      account[activePlatform].error = problem.message;
    }
    renderAccount();
  }

  async function startDiscovery(platform) {
    const state = account[platform];
    state.consent = false;
    state.discovering = true;
    state.error = '';
    state.candidates = null;
    state.selected = '';
    if (platform === activePlatform) {
      setAccountStatus(`正在查找已登录的${platformNames[platform]}账号…`);
      renderAccount();
    }
    try {
      const reply = await hostRequest('discover', {platform});
      if (reply.ok) {
        const found = Array.isArray(reply.candidates) ? reply.candidates : [];
        state.candidates = found;
        state.selected = found[0]?.path ?? '';
        if (!found.length) {
          state.error = `没有找到已登录的${platformNames[platform]}账号。请先登录${platformNames[platform]}，或手动选择账号文件夹。`;
        }
      } else {
        state.error = reply.message || `暂时无法自动查找${platformNames[platform]}账号。`;
      }
    } catch (problem) {
      state.error = problem.message;
    } finally {
      state.discovering = false;
      if (platform === activePlatform) {
        setAccountStatus('');
        renderAccount();
      }
    }
  }

  async function chooseFolder(platform) {
    const state = account[platform];
    state.error = '';
    try {
      const reply = await hostRequest('choose', {platform});
      if (reply.ok) {
        state.candidates = [{path: reply.path, account: reply.account}];
        state.selected = reply.path;
      } else if (reply.code !== 'cancelled') {
        state.error = reply.message || '这个文件夹里没有找到对应的账号数据。';
      }
    } catch (problem) {
      state.error = problem.message;
    }
    if (platform === activePlatform) renderAccount();
  }

  async function saveAccount(platform, path) {
    const state = account[platform];
    if (!path || state.saving || accountWrite) return;
    state.saving = true;
    state.error = '';
    accountWrite = platform;
    setBusy(true);
    if (platform === activePlatform) renderAccount();
    let reply = null;
    let failure = null;
    try {
      reply = await hostRequest('save', {platform, path});
      if (!reply.ok) failure = reply;
    } catch (problem) {
      failure = {message: problem.message, code: problem.code};
    }
    state.saving = false;
    accountWrite = '';
    setBusy(false);

    if (!reply?.ok) {
      state.error = failure?.message || '接入没有保存，请重试。';
      renderAccount();
      return;
    }

    state.configured = true;
    state.name = reply.account || state.name;
    state.candidates = null;
    state.selected = '';
    state.editing = false;
    if (reply.platforms) {
      for (const name of ['wechat', 'qq']) {
        const value = reply.platforms[name];
        if (!value) continue;
        Object.assign(account[name], {known: true, configured: Boolean(value.configured), name: value.account || ''});
      }
    }
    document.dispatchEvent(new CustomEvent('xunhub:sources-saved', {detail: {platform, account: state.name}}));
    await load();
    if (platform === activePlatform) {
      const chats = catalog?.targets?.filter(target => target.platform === platform).length ?? 0;
      setAccountStatus(chats
        ? `已接入${platformNames[platform]}账号。`
        : `账号已接入，正在等待${platformNames[platform]}同步会话。保持客户端登录，稍后点「刷新列表」。`);
      renderAccount();
    }
  }

  async function disconnectAccount(platform) {
    const state = account[platform];
    if (!host || !accountConfigured(platform) || state.saving || accountWrite) return;
    if (!window.confirm(`停止接收此${platformNames[platform]}账号的新消息。已收录的通知仍可查看。`)) return;
    state.saving = true;
    state.error = '';
    accountWrite = platform;
    setBusy(true);
    if (platform === activePlatform) renderAccount();
    let reply = null;
    let failure = null;
    try {
      reply = await hostRequest('disconnect', {platform});
      if (!reply.ok) failure = reply;
    } catch (problem) {
      failure = {message: problem.message, code: problem.code};
    }
    state.saving = false;
    accountWrite = '';
    setBusy(false);

    if (!reply?.ok) {
      state.error = failure?.message || '解除没有完成，请重试。';
      renderAccount();
      return;
    }

    state.configured = false;
    state.name = '';
    state.candidates = null;
    state.selected = '';
    state.editing = false;
    if (reply.platforms) {
      for (const name of ['wechat', 'qq']) {
        const value = reply.platforms[name];
        if (!value) continue;
        Object.assign(account[name], {known: true, configured: Boolean(value.configured), name: value.account || ''});
      }
    }
    await load();
    if (platform === activePlatform) setAccountStatus(`已停止接收${platformNames[platform]}的消息。`);
    renderAccount();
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
      document.dispatchEvent(new CustomEvent('xunhub:sources-followed', {detail: update}));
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

  async function openMonitor(options = {}) {
    if (!dialog.open) {
      dialog.showModal();
      document.dispatchEvent(new CustomEvent('xunhub:sources-opened', {detail: {firstRun: uiState?.onboarding?.status === 'pending'}}));
    }
    setAccountStatus('');
    showError();
    renderAccount();
    await Promise.all([refreshAccount(), load()]);
    if (options.firstRun) laterButton.focus({preventScroll: true});
  }

  function closeMonitor() {
    if (dialog.open) dialog.close();
  }

  async function readUiState() {
    try {
      const response = await fetch('/api/ui-state', {cache: 'no-store', signal: AbortSignal.timeout(4000)});
      if (response.ok) uiState = await response.json();
    } catch (_) {
      // The guide and the first-run prompt simply stay quiet without the endpoint.
    }
  }

  async function markIntroShown() {
    if (uiState?.sources_intro_shown !== false) return;
    uiState.sources_intro_shown = true;
    try {
      await fetch('/api/ui-state', {
        method: 'PUT',
        cache: 'no-store',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({sources_intro_shown: true}),
        signal: AbortSignal.timeout(4000),
      });
    } catch (_) {
      // A later launch may offer the prompt once more.
    }
  }

  document.addEventListener('xunhub:source-status', event => {
    sourceSnapshot = event.detail;
    if (dialog.open) renderReception();
  });
  document.addEventListener('xunhub:open-sources', () => void openMonitor());
  document.dispatchEvent(new CustomEvent('xunhub:source-status-request'));
  element('monitor-button').addEventListener('click', () => openMonitor());
  element('close-monitor').addEventListener('click', closeMonitor);
  element('source-later').addEventListener('click', () => {
    document.dispatchEvent(new CustomEvent('xunhub:sources-skipped'));
    closeMonitor();
  });
  element('source-connect-auto').addEventListener('click', () => {
    account[activePlatform].consent = true;
    account[activePlatform].error = '';
    renderAccount();
  });
  element('source-connect-manual').addEventListener('click', () => {
    account[activePlatform].error = '';
    return chooseFolder(activePlatform);
  });
  element('source-consent-cancel').addEventListener('click', () => {
    account[activePlatform].consent = false;
    renderAccount();
  });
  element('source-consent-start').addEventListener('click', () => startDiscovery(activePlatform));
  element('source-candidates-cancel').addEventListener('click', () => {
    const state = account[activePlatform];
    state.candidates = null;
    state.selected = '';
    state.editing = false;
    setAccountStatus('');
    renderAccount();
  });
  element('source-candidates-save').addEventListener('click', () => saveAccount(activePlatform, account[activePlatform].selected));
  element('source-change').addEventListener('click', () => {
    account[activePlatform].editing = true;
    account[activePlatform].error = '';
    renderAccount();
  });
  element('source-disconnect').addEventListener('click', () => {
    void disconnectAccount(activePlatform);
  });
  element('source-cancel-change').addEventListener('click', () => {
    account[activePlatform].editing = false;
    renderAccount();
  });
  dialog.addEventListener('close', () => {
    setAccountStatus('');
    document.dispatchEvent(new CustomEvent('xunhub:sources-closed'));
  });
  refresh.addEventListener('click', () => {
    void refreshAccount();
    void load();
  });
  search.addEventListener('input', () => render());
  for (const [value, button] of Object.entries(platformButtons)) {
    button.addEventListener('click', () => selectPlatform(value));
  }

  window.XunHubSources = {
    open: openMonitor,
    close: closeMonitor,
    isOpen: () => dialog.open,
    platform: () => activePlatform,
    platformName,
    hasAccount: platform => accountConfigured(platform),
    anyAccount: () => accountConfigured('wechat') || accountConfigured('qq'),
  };

  void (async () => {
    await readUiState();
    const deepLink = new URLSearchParams(location.search).get('view') === 'monitor';
    if (host && (deepLink || uiState?.sources_intro_shown === false)) {
      await markIntroShown();
      await openMonitor({firstRun: !deepLink && uiState?.onboarding?.status === 'pending'});
    }
  })();
})();
