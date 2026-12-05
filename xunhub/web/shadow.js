'use strict';

(() => {
  const $ = id => document.getElementById(id);
  const statuses = ['queued', 'running', 'retry_wait', 'succeeded', 'failed'];
  const statusNames = {queued: '待处理', running: '处理中', retry_wait: '等待重试', succeeded: '已完成', failed: '失败'};
  const completenessNames = {full: '内容完整', partial: '内容不全', unknown: '完整性待核对', notification_only: '仅通知预览'};
  const errors = {
    invalid_input: '样本输入未能通过核对。', invalid_model_output: '返回内容未能通过格式核对。',
    invalid_evidence: '原文证据未能通过核对。', deadline_unverified: '截止时间未能通过核对。',
    model_unavailable: '本地模型暂时无法连接。', model_timeout: '本地模型响应超时。',
    model_http_error: '本地模型请求未完成。', model_response_too_large: '本地模型返回的内容过长。',
    model_invalid_json: '本地模型返回的格式无法读取。', model_incomplete: '本地模型返回的内容不完整。',
    model_endpoint_invalid: '本地模型连接设置未通过检查。', queue_error: '本次处理暂时中断。',
    stale_lease: '本次处理已中断，等待重新处理。', unknown_suite: '这组虚构场景暂时不可用。',
    unknown_sample: '这个虚构场景暂时不可用。', analysis_failed: '本次整理未完成。'
  };
  const state = {
    runs: [], selectedId: null, run: null, cache: new Map(), openDetails: new Set(),
    listPending: false, createPending: false, retryPending: false, detailPending: null,
    epoch: 0, readFailures: 0, rendered: '', pollTimer: null, disabled: false
  };
  const disabledTitle = '影子试用未启用';
  const disabledMessage = '影子试用是开发功能，默认关闭；如需使用请在本地配置中将shadow.enabled设为true后重启。';

  function node(tag, className = '', text = '') {
    const element = document.createElement(tag);
    if (className) element.className = className;
    if (text !== '') element.textContent = String(text);
    return element;
  }

  function text(value, fallback = '') {
    return typeof value === 'string' ? value : fallback;
  }

  function dateText(value) {
    if (!value) return '未记录';
    const date = new Date(value);
    if (!Number.isFinite(date.getTime())) return '时间待核对';
    return new Intl.DateTimeFormat('zh-CN', {
      timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit',
      hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23'
    }).format(date);
  }

  function jobsFor(run) { return Array.isArray(run?.jobs) ? run.jobs : []; }

  function countsFor(run) {
    const counts = Object.fromEntries(statuses.map(status => [status, 0]));
    if (run?.counts && typeof run.counts === 'object') {
      for (const status of statuses) {
        const value = run.counts[status];
        counts[status] = Number.isSafeInteger(value) && value >= 0 ? value : 0;
      }
    } else {
      for (const job of jobsFor(run)) if (statuses.includes(job.status)) counts[job.status]++;
    }
    return counts;
  }

  function unfinished(run) {
    const counts = countsFor(run);
    return counts.queued + counts.running + counts.retry_wait;
  }

  function providerText(run) {
    return run?.provider === 'scripted' ? '预设回放' : run?.provider === 'local' ? '本地模型' : '来源待核对';
  }

  function runStatus(run) {
    const counts = countsFor(run);
    if (unfinished(run)) return '处理中';
    if (counts.failed) return counts.succeeded ? '部分场景失败' : '处理失败';
    return counts.succeeded ? '已完成' : '等待处理';
  }

  function actionStatus(message) {
    $('action-status').textContent = message;
    $('action-status').hidden = !message;
  }

  function readError(message) {
    $('read-error').textContent = message;
    $('read-error').hidden = !message;
  }

  function showDisabled() {
    state.disabled = true;
    state.selectedId = null;
    state.run = null;
    clearTimeout(state.pollTimer);
    readError('');
    actionStatus('');
    $('history-status').classList.remove('is-error');
    $('history-status').textContent = '影子试用未启用。';
    $('run-view').hidden = true;
    showEmpty(disabledTitle, disabledMessage);
    updateButtons();
  }

  async function request(path, body) {
    const response = await fetch(path, {
      method: body === undefined ? 'GET' : 'POST', cache: 'no-store',
      headers: body === undefined ? {} : {'Content-Type': 'application/json'},
      body: body === undefined ? undefined : JSON.stringify(body),
      signal: AbortSignal.timeout(10000)
    });
    if (!response.ok) {
      if (response.status === 404) {
        let payload = null;
        try {
          payload = await response.json();
        } catch (_) {
          payload = null;
        }
        if (payload?.detail?.code === 'shadow_disabled') throw new Error('shadow_disabled');
      }
      throw new Error('request_failed');
    }
    const payload = await response.json();
    if (!payload || typeof payload !== 'object' || Array.isArray(payload)) throw new Error('invalid_response');
    return payload;
  }

  function updateURL(id) {
    const url = new URL(window.location.href);
    if (id) url.searchParams.set('run', id);
    else url.searchParams.delete('run');
    window.history.replaceState(null, '', `${url.pathname}${url.search}${url.hash}`);
  }

  function renderHistory() {
    const select = $('run-select');
    const fragment = document.createDocumentFragment();
    if (!state.runs.length && !state.selectedId) {
      fragment.append(node('option', '', state.listPending ? '正在读取历史记录…' : '暂无回放记录'));
      fragment.firstChild.value = '';
    } else {
      for (const run of state.runs) {
        const option = node('option', '', `${dateText(run.created_at)} / ${providerText(run)} / ${runStatus(run)}`);
        option.value = run.id;
        fragment.append(option);
      }
      if (state.selectedId && !state.runs.some(run => run.id === state.selectedId)) {
        const cached = state.cache.get(state.selectedId);
        const option = node('option', '', cached ? `${dateText(cached.created_at)} / ${providerText(cached)}` : '正在查看链接中的记录');
        option.value = state.selectedId;
        fragment.prepend(option);
      }
    }
    select.replaceChildren(fragment);
    if (state.selectedId) select.value = state.selectedId;
    select.disabled = !state.runs.length && !state.selectedId;
  }

  function updateButtons() {
    $('create-run').disabled = state.createPending || state.disabled;
    $('create-run').textContent = state.createPending ? '正在创建回放…' : '运行虚构场景';
    $('refresh-runs').disabled = state.listPending || !!state.detailPending;
    $('refresh-runs').textContent = state.listPending || state.detailPending ? '正在读取…' : '重新读取';
    const canRetry = state.run?.id === state.selectedId && state.run?.provider === 'scripted' && countsFor(state.run).failed > 0;
    $('retry-failed').hidden = !canRetry;
    $('retry-failed').disabled = state.retryPending;
    $('retry-failed').textContent = state.retryPending ? '正在提交重试…' : '重试失败场景';
  }

  function showEmpty(title, message) {
    $('no-run').hidden = !!state.run;
    $('no-run').querySelector('h2').textContent = title;
    $('no-run').querySelector('p').textContent = message;
  }

  function evidencePanel(job, run) {
    const panel = node('details', 'shadow-evidence-panel');
    const key = `${run.id}/${job.id}`;
    panel.open = state.openDetails.has(key);
    panel.addEventListener('toggle', () => {
      if (panel.open) state.openDetails.add(key);
      else state.openDetails.delete(key);
    });
    panel.append(node('summary', '', '核对原文、证据与时间'));
    const content = node('div', 'shadow-evidence-content');
    const input = job.input || {};
    const target = input.target || {};
    const times = node('dl', 'shadow-time-grid');
    const timeRow = (label, value) => times.append(node('dt', '', label), node('dd', '', value));
    timeRow('原消息时间', dateText(target.original_at));
    timeRow('样本判断时刻', dateText(input.now));
    timeRow('内容完整性', completenessNames[target.completeness] || '完整性待核对');
    if (input.context_truncated === true) timeRow('上下文', '已截断，需核对');
    if (job.result?.deadline_at) timeRow('核对后的截止', dateText(job.result.deadline_at));
    if (target.reply_to) timeRow('回复的消息', text(target.reply_to));
    content.append(times, node('h5', '', '当前消息原文'));
    content.append(node('p', 'shadow-source-meta', `来源：${text(target.source, '未记录')}`));
    content.append(node('pre', 'shadow-original', text(target.text, '原文暂时无法读取。')));

    const context = Array.isArray(input.context) ? input.context : [];
    const messages = new Map([target, ...context].map(message => [message.id, message]));
    const evidence = Array.isArray(job.result?.draft?.evidence) ? job.result.draft.evidence : [];
    if (evidence.length) {
      content.append(node('h5', '', '结论引用的逐字证据'));
      for (const item of evidence) {
        const citation = node('div', 'shadow-citation');
        const source = messages.get(item.message_id);
        citation.append(node('p', 'shadow-source-meta', `${item.message_id === target.id ? '当前消息' : '上下文消息'} / ${dateText(source?.original_at)}`));
        citation.append(node('blockquote', 'shadow-quote', text(item.quote, '证据暂时无法读取。')));
        content.append(citation);
      }
    }
    const deadline = job.result?.draft?.deadline;
    if (deadline) {
      content.append(node('h5', '', '截止时间证据'), node('blockquote', 'shadow-quote', text(deadline.quote)));
    }
    if (context.length) {
      content.append(node('h5', '', '当时可用的上下文'));
      for (const message of context) {
        const part = node('div', 'shadow-context-message');
        part.append(node('p', 'shadow-source-meta', `${dateText(message.original_at)} / ${completenessNames[message.completeness] || '完整性待核对'}`));
        part.append(node('pre', 'shadow-original', text(message.text)));
        content.append(part);
      }
    }
    panel.append(content);
    return panel;
  }

  function resultRow(job, run) {
    const article = node('article', 'shadow-result');
    const draft = job.result?.draft || {};
    const heading = node('div', 'shadow-result-title');
    const sequence = Number.isSafeInteger(job.sequence) ? job.sequence + 1 : jobsFor(run).indexOf(job) + 1;
    heading.append(node('h4', '', text(draft.title, `场景 ${sequence}`)), node('span', 'shadow-sequence', `场景 ${sequence}`));
    article.append(heading);
    if (job.status === 'succeeded' && job.result) {
      article.append(node('p', 'shadow-summary', text(draft.summary, '结果内容待核对。')));
      if (job.result.deadline_at) article.append(node('p', 'shadow-result-deadline', `样本截止 ${dateText(job.result.deadline_at)}`));
      const notes = [...(Array.isArray(job.result.validation_notes) ? job.result.validation_notes : []),
        ...(Array.isArray(draft.uncertainties) ? draft.uncertainties : [])].filter(value => typeof value === 'string');
      if (notes.length) {
        const list = node('ul', 'shadow-notes');
        for (const note of [...new Set(notes)]) list.append(node('li', '', note));
        article.append(list);
      }
    } else {
      const status = job.status === 'failed' ? errors[job.error_code] || '本次整理未完成。' : statusNames[job.status] || '处理状态待核对';
      article.append(node('p', `shadow-job-status${job.status === 'failed' ? ' is-failed' : ''}`, status));
      const attempt = Number.isSafeInteger(job.attempts) ? job.attempts : 0;
      if (attempt) article.append(node('p', 'shadow-caption', `本轮已尝试 ${attempt} 次${job.status === 'retry_wait' && job.next_attempt_at ? `，下次尝试 ${dateText(job.next_attempt_at)}` : ''}`));
    }
    article.append(evidencePanel(job, run));
    return article;
  }

  function group(title, className, jobs, run, emptyMessage) {
    const section = node('section', `shadow-group ${className}`);
    const heading = node('div', 'shadow-group-heading');
    heading.append(node('h3', '', title), node('span', 'shadow-group-count', `${jobs.length} 条`));
    section.append(heading);
    if (!jobs.length) section.append(node('p', 'shadow-group-empty', emptyMessage));
    for (const job of jobs) section.append(resultRow(job, run));
    return section;
  }

  function renderRun(run) {
    $('run-view').hidden = false;
    $('no-run').hidden = true;
    $('run-title').textContent = `查看${providerText(run)}记录`;
    const actualModels = [...new Set(jobsFor(run).map(job => job.metadata?.model)
      .filter(model => typeof model === 'string' && model.length > 0 && model.length <= 200))];
    if (run.provider === 'local' && actualModels.length) $('run-title').textContent += ` · ${actualModels.join(' / ')}`;
    $('run-meta').textContent = `${dateText(run.created_at)} / ${jobsFor(run).length} 个虚构场景`;
    $('run-status').textContent = runStatus(run);
    const modelCalled = run.provider === 'local' && jobsFor(run).some(job => job.metadata?.model_called === true);
    $('provider-state').textContent = run.provider === 'local' ? '本地模型记录' : providerText(run);
    $('model-state').textContent = run.provider === 'scripted' ? '尚未调用模型' : modelCalled ? '已调用本地模型' : '未记录模型调用';
    $('provider-note').textContent = run.provider === 'scripted'
      ? '预设回放：展示预先登记的结果，未调用模型，不能用来衡量模型准确率。'
      : run.provider === 'local'
        ? modelCalled ? '本地模型记录：已实际调用本地模型，只分析虚构样本。此页只读，不会再次调用模型。'
          : '本地模型记录：暂无已确认的模型调用记录。此页只读，不会发起模型请求。'
        : '这条记录的分析来源待核对。此页仅展示已保存的虚构场景结果。';
    const counts = countsFor(run);
    const silent = jobsFor(run).filter(job => job.status === 'succeeded' && job.result?.decision === 'silent');
    const fragment = document.createDocumentFragment();
    for (const [label, value] of [...statuses.map(status => [statusNames[status], counts[status]]), ['静默', silent.length]]) {
      const part = node('div');
      part.append(node('dt', '', label), node('dd', '', value));
      fragment.append(part);
    }
    $('run-counts').replaceChildren(fragment);
    $('result-version').textContent = run.summary_version ? `结果版本 ${text(run.summary_version).slice(0, 12)}` : '结果按本次记录保留';
    updateButtons();
    const signature = JSON.stringify([run.id, run.jobs, run.summary_version]);
    if (signature === state.rendered) return;
    state.rendered = signature;
    const results = document.createDocumentFragment();
    const pending = jobsFor(run).filter(job => ['queued', 'running', 'retry_wait'].includes(job.status));
    const failed = jobsFor(run).filter(job => job.status === 'failed');
    if (pending.length) results.append(group('正在整理', 'shadow-group-pending', pending, run, ''));
    if (failed.length) {
      const failures = group('未完成的场景', 'shadow-group-failed', failed, run, '');
      if (run.provider !== 'scripted') failures.append(node('p', 'shadow-group-empty', '本地模型记录在此页只读。如需重跑，请使用本地评估工具。'));
      results.append(failures);
    }
    const completed = jobsFor(run).filter(job => job.status === 'succeeded');
    results.append(group('紧急候选', 'shadow-group-urgent', completed.filter(job => job.result?.decision === 'urgent'), run, '本次尚无紧急候选。'));
    results.append(group('摘要', 'shadow-group-digest', completed.filter(job => job.result?.decision === 'digest'), run, '本次尚无普通摘要。'));
    results.append(group('待核对', 'shadow-group-context', completed.filter(job => !['urgent', 'digest', 'silent'].includes(job.result?.decision)), run, '本次尚无需要补充核对的结果。'));
    const fold = node('details', 'shadow-silent');
    const foldKey = `${run.id}/silent`;
    fold.open = state.openDetails.has(foldKey);
    fold.addEventListener('toggle', () => {
      if (fold.open) state.openDetails.add(foldKey);
      else state.openDetails.delete(foldKey);
    });
    fold.append(node('summary', '', `静默场景 ${silent.length} 条，展开核对`));
    const quiet = node('div', 'shadow-silent-content');
    if (!silent.length) quiet.append(node('p', 'shadow-group-empty', '本次尚无静默结果。'));
    for (const job of silent) quiet.append(resultRow(job, run));
    fold.append(quiet);
    results.append(fold);
    $('run-results').replaceChildren(results);
  }

  function schedulePoll() {
    clearTimeout(state.pollTimer);
    if (state.disabled || document.hidden || !state.selectedId || state.readFailures >= 3) return;
    if (state.run?.id === state.selectedId && unfinished(state.run)) {
      state.pollTimer = setTimeout(() => { void refreshRun(); }, 1000);
    }
  }

  async function refreshRun() {
    const id = state.selectedId;
    if (!id) return;
    const epoch = state.epoch;
    if (state.detailPending?.id === id && state.detailPending.epoch === epoch) return state.detailPending.promise;
    clearTimeout(state.pollTimer);
    const pending = {id, epoch, promise: null};
    state.detailPending = pending;
    updateButtons();
    pending.promise = (async () => {
      try {
        const run = await request(`/api/shadow/runs/${encodeURIComponent(id)}`);
        if (state.epoch !== epoch || state.selectedId !== id) return;
        if (run.id !== id || !Array.isArray(run.jobs)) throw new Error('invalid_response');
        state.run = run;
        state.cache.set(id, run);
        state.readFailures = 0;
        readError('');
        const index = state.runs.findIndex(item => item.id === id);
        if (index >= 0) state.runs[index] = {...state.runs[index], ...run};
        else state.runs.unshift(run);
        renderHistory();
        renderRun(run);
      } catch (error) {
        if (state.epoch !== epoch || state.selectedId !== id) return;
        if (error?.message === 'shadow_disabled') {
          showDisabled();
          return;
        }
        state.readFailures++;
        readError(state.run ? '所选记录暂时无法更新，以下保留上次成功读取的结果。请重新读取。' : '暂时无法读取这条记录。请重新读取，或从历史记录选择其他回放。');
        showEmpty('记录暂时无法读取', '运行记录仍保存在本地服务中；重新读取不会新建回放。');
      } finally {
        if (state.detailPending === pending) state.detailPending = null;
        updateButtons();
        if (state.epoch === epoch) schedulePoll();
      }
    })();
    return pending.promise;
  }

  function selectRun(id) {
    if (!id) return;
    ++state.epoch;
    state.selectedId = id;
    state.readFailures = 0;
    clearTimeout(state.pollTimer);
    updateURL(id);
    readError('');
    const cached = state.cache.get(id);
    if (cached) {
      state.run = cached;
      renderRun(cached);
    } else if (state.run) {
      readError('正在读取所选记录，以下暂时保留上次成功读取的结果。');
    } else {
      showEmpty('正在读取所选记录', '读取不会新建回放，也不会触发模型。');
    }
    renderHistory();
    updateButtons();
    return refreshRun();
  }

  async function refreshRuns({autoSelect = true} = {}) {
    if (state.listPending) return;
    state.listPending = true;
    $('history-status').classList.remove('is-error');
    $('history-status').textContent = '正在读取历史记录，已有结果会保留。';
    updateButtons();
    try {
      const payload = await request('/api/shadow/runs');
      if (!Array.isArray(payload.runs)) throw new Error('invalid_response');
      state.runs = payload.runs.filter(run => typeof run?.id === 'string' && run.id.length > 0);
      $('history-status').textContent = state.runs.length ? '选择一条记录继续查看；刷新页面会恢复当前选择。' : '还没有记录。运行一组虚构场景，就能看到整理结果。';
      if (!state.selectedId && autoSelect && state.runs.length) void selectRun(state.runs[0].id);
      if (!state.selectedId && !state.runs.length) showEmpty('还没有回放记录', '点击“运行虚构场景”开始。本页不会读取真实群聊。');
    } catch (error) {
      if (error?.message === 'shadow_disabled') {
        showDisabled();
        return;
      }
      $('history-status').classList.add('is-error');
      $('history-status').textContent = '历史记录暂时无法更新，已有记录和结果已保留。请重新读取。';
      if (!state.run && !state.selectedId) showEmpty('历史记录暂时无法读取', '请重新读取；这不会新建回放或调用模型。');
    } finally {
      state.listPending = false;
      renderHistory();
      updateButtons();
    }
  }

  async function createRun() {
    if (state.createPending) return;
    const epoch = state.epoch;
    state.createPending = true;
    actionStatus('正在创建虚构场景回放…');
    updateButtons();
    try {
      const payload = await request('/api/shadow/runs', {suite: 'campus-v1'});
      if (typeof payload.run_id !== 'string' || !payload.run_id) throw new Error('invalid_response');
      actionStatus('回放已创建。结果会逐条出现，关闭页面后仍可回来查看。');
      if (state.epoch === epoch) void selectRun(payload.run_id);
      else actionStatus('新回放已创建，可从历史记录选择查看。');
      void refreshRuns({autoSelect: false});
    } catch (error) {
      if (error?.message === 'shadow_disabled') {
        showDisabled();
        return;
      }
      actionStatus('创建请求未能确认，可能已创建。请先重新读取历史记录，再决定是否新建；此页不会自动重发。');
    } finally {
      state.createPending = false;
      updateButtons();
    }
  }

  async function retryFailed() {
    const run = state.run;
    if (state.retryPending || run?.id !== state.selectedId || run?.provider !== 'scripted' || !countsFor(run).failed) return;
    state.retryPending = true;
    const epoch = state.epoch;
    updateButtons();
    try {
      const payload = await request(`/api/shadow/runs/${encodeURIComponent(run.id)}/retry`, {});
      const count = Number.isSafeInteger(payload.retried) && payload.retried >= 0 ? payload.retried : 0;
      actionStatus(count ? `已重新排入 ${count} 个失败场景，已有成功结果保留。` : '没有可重试的场景。请重新读取当前状态。');
      if (state.epoch === epoch) {
        ++state.epoch;
        state.detailPending = null;
        state.readFailures = 0;
        void refreshRun();
      }
      void refreshRuns({autoSelect: false});
    } catch (error) {
      if (error?.message === 'shadow_disabled') {
        showDisabled();
        return;
      }
      actionStatus('重试请求未能确认。请先重新读取当前状态；此页不会自动重发重试请求。');
    } finally {
      state.retryPending = false;
      updateButtons();
    }
  }

  $('create-run').addEventListener('click', () => { void createRun(); });
  $('retry-failed').addEventListener('click', () => { void retryFailed(); });
  $('run-select').addEventListener('change', event => { void selectRun(event.target.value); });
  $('refresh-runs').addEventListener('click', () => {
    state.readFailures = 0;
    void refreshRuns();
    if (state.selectedId) void refreshRun();
  });
  document.addEventListener('visibilitychange', () => {
    clearTimeout(state.pollTimer);
    if (!document.hidden && state.run?.id === state.selectedId && unfinished(state.run)) {
      state.readFailures = 0;
      void refreshRun();
    }
  });
  window.addEventListener('pagehide', () => { clearTimeout(state.pollTimer); });
  window.addEventListener('pageshow', event => {
    if (event.persisted) {
      void refreshRuns();
      if (state.selectedId) void refreshRun();
    }
  });

  const initialId = new URL(window.location.href).searchParams.get('run');
  if (initialId && initialId.length <= 120) void selectRun(initialId);
  void refreshRuns();
})();
