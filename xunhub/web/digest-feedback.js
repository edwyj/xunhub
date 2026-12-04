'use strict';

window.createDigestFeedback = function ({request, node, errorText, isCurrentDay, selectedDay, reflectVote, rereadDigest}) {
  const $ = id => document.getElementById(id);
  const dialog = $('digest-suggestions');
  const list = $('digest-suggestions-list');
  const opener = $('open-digest-suggestions');
  const status = $('digest-suggestions-status');
  const suggestionsUrl = '/api/digest/preference-suggestions';
  const labels = {useful: '有用', irrelevant: '无关'};
  const actions = {apply: '采纳', dismiss: '忽略', undo: '撤回'};
  const done = {apply: '已采纳，将用于下次整理。', dismiss: '已忽略建议。', undo: '已撤回偏好。'};
  const voting = new Set();
  const changing = new Set();
  const votePanel = $('digest-vote-panel');
  const options = [...votePanel.querySelectorAll('[data-vote]')];
  const introKey = 'xunhub-digest-feedback-intro';
  const missedDialog = $('digest-missed');
  const missedForm = $('digest-missed-form');
  const submitMissed = $('save-digest-missed');
  let voteContext = null;
  let sawIntro = false;
  try { sawIntro = localStorage.getItem(introKey) === '1'; } catch { /* This session can still show it once. */ }
  let missedDay = '';
  let readVersion = 0;
  let readPromise = null;
  let listVersion = null;

  function jsonWrite(method, body) {
    return {method, headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)};
  }

  function feedbackControls(entry, day) {
    if (!entry.feedback_key) return null;
    const button = node('button', undefined, 'digest-vote-trigger');
    const label = labels[entry.feedback_vote];
    const name = label ? `评价这条摘要，已标记为${label}` : '评价这条摘要';
    button.type = 'button';
    button.title = name;
    button.dataset.feedbackKey = entry.feedback_key;
    button.dataset.feedbackValue = entry.feedback_vote || '';
    button.setAttribute('aria-label', name);
    button.setAttribute('aria-controls', votePanel.id);
    button.setAttribute('aria-expanded', 'false');
    const glyph = node('span', '···', 'digest-vote-glyph');
    glyph.setAttribute('aria-hidden', 'true');
    button.append(glyph);
    button.addEventListener('click', () => openVote(button, day));
    return button;
  }

  function positionVote() {
    if (!voteContext) return;
    const anchor = voteContext.button.getBoundingClientRect();
    const reader = $('digest-content').getBoundingClientRect();
    if (anchor.bottom <= Math.max(0, reader.top) || anchor.top >= Math.min(window.innerHeight, reader.bottom)) {
      closeVote();
      return;
    }
    const margin = 8;
    const width = votePanel.offsetWidth;
    const height = votePanel.offsetHeight;
    const below = anchor.bottom + 6;
    const top = below + height <= window.innerHeight - margin ? below : anchor.top - height - 6;
    votePanel.style.top = `${Math.max(margin, top)}px`;
    votePanel.style.left = `${Math.max(margin, Math.min(anchor.right - width, window.innerWidth - width - margin))}px`;
  }

  function setVoteOptions() {
    const busy = voting.has(voteContext.key);
    votePanel.setAttribute('aria-busy', String(busy));
    for (const button of options) {
      const selected = button.dataset.vote === voteContext.button.dataset.feedbackValue;
      button.setAttribute('aria-pressed', String(selected));
      button.setAttribute('aria-disabled', String(busy));
      button.title = selected ? '再选一次可取消标记' : '';
    }
  }

  function openVote(button, day) {
    if (voteContext?.button === button) {
      closeVote(true);
      return;
    }
    closeVote();
    voteContext = {button, key: button.dataset.feedbackKey, day};
    $('digest-vote-intro').hidden = sawIntro;
    if (!sawIntro) {
      sawIntro = true;
      try { localStorage.setItem(introKey, '1'); } catch { /* Keep the in-memory value. */ }
    }
    errorText('digest-vote-error');
    setVoteOptions();
    button.setAttribute('aria-expanded', 'true');
    votePanel.showPopover();
    positionVote();
    (options.find(option => option.getAttribute('aria-pressed') === 'true') || options[0]).focus({preventScroll: true});
  }

  function closeVote(focus = false) {
    if (!voteContext) return;
    const {button} = voteContext;
    votePanel.hidePopover();
    if (focus) button.focus({preventScroll: true});
  }

  function syncControls(day, list) {
    if (!voteContext) return;
    const button = voteContext.day === day && list.querySelector(`[data-feedback-key="${CSS.escape(voteContext.key)}"]`);
    if (!button) {
      closeVote();
      return;
    }
    voteContext.button = button;
    button.setAttribute('aria-expanded', 'true');
    setVoteOptions();
    positionVote();
  }

  async function saveVote(button) {
    if (!voteContext) return;
    const {day, key} = voteContext;
    if (voting.has(key) || !isCurrentDay(day)) return;
    const rating = button.dataset.vote;
    const vote = voteContext.button.dataset.feedbackValue === rating ? null : rating;
    voting.add(key);
    setVoteOptions();
    errorText('digest-vote-error');
    errorText('digest-feedback-error');
    const stillOpen = () => voteContext?.day === day && voteContext.key === key;
    try {
      await request('/api/digest/feedback', jsonWrite('PUT', {day, feedback_key: key, vote}));
      await reflectVote(day, key, vote);
      if (stillOpen()) closeVote(true);
      if (isCurrentDay(day)) $('digest-feedback-status').textContent = vote ? `已标记为${labels[rating]}。` : '已取消标记。';
      void loadSuggestions(true);
    } catch (error) {
      if (isCurrentDay(day)) {
        if (error.userMessage) await rereadDigest();
        const message = error.userMessage || '暂时无法确认反馈是否保存。请重试。';
        errorText(stillOpen() ? 'digest-vote-error' : 'digest-feedback-error', message);
        if (stillOpen()) positionVote();
      }
    } finally {
      voting.delete(key);
      if (stillOpen()) setVoteOptions();
    }
  }

  votePanel.addEventListener('beforetoggle', event => {
    if (event.newState !== 'closed' || !voteContext) return;
    voteContext.button.setAttribute('aria-expanded', 'false');
    voteContext = null;
  });
  votePanel.addEventListener('keydown', event => {
    if (event.key === 'Escape') {
      event.preventDefault();
      closeVote(true);
    }
  });
  for (const button of options) button.addEventListener('click', () => void saveVote(button));
  document.addEventListener('scroll', positionVote, {capture: true, passive: true});
  window.addEventListener('resize', positionVote);

  $('open-digest-missed').addEventListener('click', () => {
    closeVote();
    missedDay = selectedDay() || new Intl.DateTimeFormat('sv-SE', {timeZone: 'Asia/Shanghai', dateStyle: 'short'}).format(new Date());
    $('digest-missed-intro').textContent = `消息将补到 ${missedDay} 的摘要。你的选择会保存在本机，方便以后核对类似遗漏。`;
    errorText('digest-missed-error');
    missedDialog.showModal();
  });
  for (const id of ['close-digest-missed', 'cancel-digest-missed']) {
    $(id).addEventListener('click', () => missedDialog.close());
  }
  missedDialog.addEventListener('cancel', event => {
    if (submitMissed.disabled) event.preventDefault();
  });
  missedForm.addEventListener('change', event => {
    if (event.target.name === 'missed') $('digest-missed-reminder-note').hidden = event.target.value !== 'reminder';
  });
  missedForm.addEventListener('submit', async event => {
    event.preventDefault();
    if (submitMissed.disabled) return;
    const data = new FormData(missedForm);
    const content = data.get('content').trim();
    if (!content) {
      errorText('digest-missed-error', '请粘贴需要补记的消息。');
      missedForm.elements.content.focus();
      return;
    }
    const day = missedDay;
    const original = data.get('original_time');
    const payload = {content, digest_day: day, missed: data.get('missed'), platform: data.get('platform'),
      source_name: data.get('source_name').trim() || '补记', original_timestamp: original ? `${original}:00+08:00` : null};
    for (const field of missedForm.elements) field.disabled = true;
    missedForm.setAttribute('aria-busy', 'true');
    submitMissed.textContent = '正在保存…';
    errorText('digest-missed-error');
    try {
      const saved = await request('/api/digest/missed', jsonWrite('POST', payload));
      if (saved.digest_day !== day || !saved.message_id) throw new Error('Incomplete save confirmation');
      missedForm.reset();
      missedForm.querySelector('details').open = false;
      $('digest-missed-reminder-note').hidden = true;
      missedDialog.close();
      $('digest-missed-status').textContent = `已补到 ${day} 的摘要。`;
      await rereadDigest();
      if (isCurrentDay(day)) {
        document.querySelector(`[data-missed-message="${CSS.escape(saved.message_id)}"]`)?.scrollIntoView({block: 'nearest'});
      }
    } catch (error) {
      errorText('digest-missed-error', error.status === 404 ? '请重启 XunHub 后再补记。原文仍保留在这里。' :
        error.status === 422 ? '请核对填入的消息和日期。' : '暂时无法确认补记是否保存。原文已保留，可以重试。');
    } finally {
      for (const field of missedForm.elements) field.disabled = false;
      missedForm.removeAttribute('aria-busy');
      submitMissed.textContent = '补到摘要';
    }
  });

  function suggestionError(message = '') {
    $('digest-suggestions-error').hidden = !message;
    $('digest-suggestions-error-text').textContent = message;
  }

  function renderSuggestions(suggestions) {
    const pending = suggestions.filter(item => item.state === 'pending');
    const applied = suggestions.filter(item => item.state === 'applied');
    opener.textContent = pending.length ? `偏好建议（${pending.length}）` : '偏好建议';
    const signature = JSON.stringify(suggestions);
    if (listVersion === signature) return;
    listVersion = signature;
    const expanded = new Set([...list.querySelectorAll('details[open]')].map(row => row.dataset.id));
    const focused = document.activeElement?.dataset;
    let nextFocus;
    const sections = [];
    for (const [title, items] of [['待确认', pending], ['已采纳', applied]]) {
      if (!items.length) continue;
      const section = node('section', undefined, 'digest-suggestion-section');
      section.append(node('h3', title));
      for (const item of items) {
        const row = node('article', undefined, 'digest-suggestion');
        row.append(node('h4', item.source_name), node('p', item.text), node('p', item.reason, 'digest-suggestion-reason'));
        if (item.examples?.length) {
          const details = node('details');
          details.dataset.id = item.id;
          details.open = expanded.has(item.id);
          const examples = node('ul');
          for (const example of item.examples) examples.append(node('li', `${example.day} · ${example.text}`));
          details.append(node('summary', '查看反馈依据'), examples);
          row.append(details);
        }
        const buttons = node('div', undefined, 'digest-suggestion-actions');
        for (const action of item.state === 'pending' ? ['apply', 'dismiss'] : ['undo']) {
          const button = node('button', actions[action], action === 'apply' ? 'secondary' : 'text-button');
          button.type = 'button';
          button.dataset.suggestionId = item.id;
          button.dataset.action = action;
          button.addEventListener('click', () => changeSuggestion(item.id, action, buttons));
          if (focused?.suggestionId === item.id && (!nextFocus || focused.action === action)) nextFocus = button;
          buttons.append(button);
        }
        row.append(buttons);
        section.append(row);
      }
      sections.push(section);
    }
    list.replaceChildren(...(sections.length ? sections : [node('p', '暂无偏好建议。点摘要旁的反馈图标可以留下评价。', 'digest-empty')]));
    if (dialog.open && focused?.suggestionId) (nextFocus || $('close-digest-suggestions')).focus({preventScroll: true});
  }

  function loadSuggestions(fresh = false) {
    if (readPromise && !fresh) return readPromise;
    const version = ++readVersion;
    readPromise = request(suggestionsUrl, {cache: 'no-store'}).then(data => {
      if (version !== readVersion) return;
      renderSuggestions(data.suggestions);
      suggestionError();
      if (status.textContent === '正在读取…') status.textContent = '';
    }).catch(() => {
      if (version !== readVersion) return;
      if (status.textContent === '正在读取…') status.textContent = '';
      suggestionError('暂时无法读取最新建议。');
    }).finally(() => { if (version === readVersion) readPromise = null; });
    return readPromise;
  }

  async function changeSuggestion(id, action, buttons) {
    if (changing.has(id)) return;
    changing.add(id);
    buttons.setAttribute('aria-busy', 'true');
    suggestionError();
    try {
      await request(`${suggestionsUrl}/${encodeURIComponent(id)}/${action}`, jsonWrite('POST', {}));
      status.textContent = done[action];
      await Promise.all([loadSuggestions(true), action === 'dismiss' ? null : rereadDigest()]);
    } catch (error) {
      if (error.userMessage) {
        status.textContent = error.userMessage;
        await loadSuggestions(true);
      } else {
        suggestionError('操作状态尚未确认，请重新读取建议。');
      }
    } finally {
      buttons.setAttribute('aria-busy', 'false');
      changing.delete(id);
    }
  }

  opener.addEventListener('click', () => {
    dialog.showModal();
    status.textContent = listVersion === null ? '正在读取…' : '';
    void loadSuggestions(true);
  });
  $('close-digest-suggestions').addEventListener('click', () => dialog.close());
  $('retry-digest-suggestions').addEventListener('click', () => void loadSuggestions(true));
  function inlineControls(entry, day) {
    if (!entry.feedback_key) return null;
    const key = entry.feedback_key;
    const box = node('div', undefined, 'digest-inline-feedback');
    const row = node('div', undefined, 'digest-inline-feedback-row');
    const buttons = ['useful', 'irrelevant'].map(rating => {
      const button = node('button', labels[rating], 'digest-inline-vote');
      button.type = 'button';
      button.dataset.vote = rating;
      button.dataset.feedbackKey = key;
      const selected = entry.feedback_vote === rating;
      button.setAttribute('aria-pressed', String(selected));
      button.title = selected ? '再点一次可取消标记' : `标为${labels[rating]}`;
      return button;
    });
    const error = node('p', '', 'form-error digest-inline-feedback-error');
    error.setAttribute('role', 'alert');
    error.hidden = true;
    const intro = node('p', '反馈保存在本机，同类反馈可生成偏好建议，采纳后生效。', 'digest-inline-feedback-note');
    intro.hidden = sawIntro;

    function sync(currentVote) {
      const busy = voting.has(key);
      row.setAttribute('aria-busy', String(busy));
      for (const button of buttons) {
        const selected = button.dataset.vote === currentVote;
        button.setAttribute('aria-pressed', String(selected));
        button.disabled = busy;
        button.title = selected ? '再点一次可取消标记' : `标为${labels[button.dataset.vote]}`;
      }
    }

    for (const button of buttons) {
      button.addEventListener('click', async () => {
        if (voting.has(key) || !isCurrentDay(day)) return;
        const rating = button.dataset.vote;
        const currentVote = buttons.find(item => item.getAttribute('aria-pressed') === 'true')?.dataset.vote || null;
        const nextVote = currentVote === rating ? null : rating;
        voting.add(key);
        sync(currentVote);
        error.hidden = true;
        error.textContent = '';
        errorText('digest-feedback-error');
        try {
          await request('/api/digest/feedback', jsonWrite('PUT', {day, feedback_key: key, vote: nextVote}));
          if (!sawIntro) {
            sawIntro = true;
            intro.hidden = true;
            try { localStorage.setItem(introKey, '1'); } catch { /* Keep the in-memory value. */ }
          }
          await reflectVote(day, key, nextVote);
          if (isCurrentDay(day)) {
            $('digest-feedback-status').textContent = nextVote ? `已标记为${labels[rating]}。` : '已取消标记。';
          }
          void loadSuggestions(true);
        } catch (err) {
          if (isCurrentDay(day)) {
            if (err.userMessage) await rereadDigest();
            error.textContent = err.userMessage || '暂时无法确认反馈是否保存。请重试。';
            error.hidden = false;
          }
        } finally {
          voting.delete(key);
          const refreshed = buttons.find(item => item.getAttribute('aria-pressed') === 'true')?.dataset.vote || null;
          sync(refreshed);
        }
      });
    }

    row.append(...buttons);
    box.append(row, intro, error);
    return box;
  }

  return {controls: feedbackControls, inlineControls, closeVote, syncControls, refreshIfOpen() { if (dialog.open) void loadSuggestions(); }};
};
