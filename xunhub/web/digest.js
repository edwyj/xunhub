(() => {
  function itemPath(id) { return `/inbox?item=${encodeURIComponent(id)}`; }
  function redirectOldItem() {
    const id = new URLSearchParams(location.hash.slice(1)).get('item');
    if (location.pathname !== '/' || !id) return false;
    location.replace(itemPath(id));
    return true;
  }
  if (redirectOldItem()) return;
  window.addEventListener('hashchange', redirectOldItem);

  const $ = id => document.getElementById(id);
  const dateInput = $('digest-date');
  const dateTrigger = $('digest-date-trigger');
  const dateLabel = $('digest-date-label');
  const returnToday = $('digest-today');
  const refresh = $('digest-refresh');
  const emptyPanel = $('digest-empty');
  const emptyTitle = $('digest-empty-title');
  const emptyCopy = $('digest-empty-copy');
  const reload = $('digest-last-checked');
  const workspace = $('digest-workspace');
  const reader = $('digest-content');
  const drawer = $('digest-drawer');
  const drawerMeta = $('digest-drawer-meta');
  const drawerBody = $('digest-drawer-body');
  const drawerClose = $('digest-drawer-close');
  const drawerDialog = $('digest-drawer-dialog');
  const drawerDialogMeta = $('digest-drawer-dialog-meta');
  const drawerDialogBody = $('digest-drawer-dialog-body');
  const drawerDialogClose = $('digest-drawer-dialog-close');
  const narrowViewport = window.matchMedia('(max-width: 860px)');
  const dialog = $('digest-preferences');
  const preferenceSource = $('digest-preferences-source');
  const preferenceDrafts = new Map();
  const statusText = {
    disabled: '本地摘要已关闭。',
    pending: '还有消息待整理。',
    ready: '摘要已整理。',
    running: '正在整理，已保存的结果仍可阅读。',
    unavailable: '本地整理暂时不可用，可稍后再试。',
    resource_wait: '可用内存暂时不足，XunHub 会稍后继续整理。',
    battery_wait: '正在使用电池，接电后会继续自动整理。也可以现在手动整理。',
  };
  const kinds = {action: '可能需要处理', update: '安排有变', info: '可以关注', verify: '需要核对'};
  const platforms = {wechat: '微信', qq: 'QQ', dingtalk: '钉钉', manual: '手动导入'};
  const coverageLabels = {
    disconnected: '有会话接收中断', stopped: '有会话停止接收', unreadable: '有会话暂不可读取',
    gap: '有接收缺口待核对', recovering: '正在恢复接收', starting: '正在连接',
    connecting: '正在核对接收', unknown: '接收状态未确认',
  };
  const qqBackfillStates = new Set(['catching_up', 'catching_up_with_gap']);
  const qqInterruptedStates = new Set(['disconnected', 'stopped', 'unreadable', 'recovering', ...qqBackfillStates]);
  const qqRecoveryDuration = 6_000;
  const attachmentPolicies = new Set(['text_only', 'context', 'watch']);
  const dateFormat = new Intl.DateTimeFormat('zh-CN', {
    timeZone: 'Asia/Shanghai', month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
  });
  const editionFormat = new Intl.DateTimeFormat('zh-CN', {timeZone: 'Asia/Shanghai', month: 'long', day: 'numeric', weekday: 'long'});
  const deadlineDay = new Intl.DateTimeFormat('zh-CN', {timeZone: 'Asia/Shanghai', month: 'long', day: 'numeric'});
  const clockFormat = new Intl.DateTimeFormat('zh-CN', {timeZone: 'Asia/Shanghai', hour: '2-digit', minute: '2-digit', hourCycle: 'h23'});
  const today = new Intl.DateTimeFormat('sv-SE', {timeZone: 'Asia/Shanghai', dateStyle: 'short'}).format(new Date());
  const dateSessionKey = 'xunhub.overview.day';
  const requestedDay = new URLSearchParams(location.search).get('day');
  dateInput.max = today;
  dateInput.value = requestedDay ?? readOverviewDay();
  if (!dateInput.validity.valid) dateInput.value = today;
  let day = dateInput.value === today ? '' : dateInput.value;
  let snapshot = null;
  let summaryPreview = null;
  let entryVersion = '';
  let ongoingVersion = '';
  let ongoingExpanded = false;
  let sourceVersion = '';
  let urgentVersion = '';
  let urgentCount = 0;
  let urgentTitles = new Map();
  let summaryRead = null;
  let urgentRead = null;
  let dashboardRead = null;
  let receptionRead = null;
  let reception = {sources: [], collectors: []};
  const qqAwaitingRecovery = new Set();
  let qqRecoveryTimer = null;
  let generation = null;
  let pollTimer;
  let editingSource = null;
  let selectedSegmentId = null;
  let selectedDrawerSignature = '';
  let lastSelectedRecord = null;
  let activeSegmentMap = new Map();
  let ongoingSegmentMap = new Map();
  const isCurrentDay = value => snapshot?.day === value && value === (day || dateInput.max);
  const feedback = window.createDigestFeedback?.({node, request, errorText, isCurrentDay, selectedDay: () => day || snapshot?.today,
    async reflectVote(votedDay, key, vote) {
      await summaryRead?.promise;
      if (!isCurrentDay(votedDay)) return;
      for (const entry of snapshot.entries) {
        if (entry.feedback_key === key) entry.feedback_vote = vote;
      }
      renderResult(snapshot);
    },
    async rereadDigest() {
      await summaryRead?.promise;
      return load();
    },
  });

  const keyTimePattern = (() => {
    const datePart = '(?:(?:20\\d{2}\\s*年\\s*)?(?:1[0-2]|0?[1-9])\\s*月\\s*(?:3[01]|[12]\\d|0?[1-9])\\s*[日号]|(?<![A-Za-z0-9.])(?:1[0-2]|0?[1-9])[./](?:3[01]|[12]\\d|0?[1-9])(?![0-9.%分倍万千百元米秒])|(?:大?后天|明[天日早晚]|今[天日早晚]|(?:本|这|下)?(?:周|星期|礼拜)[一二三四五六日天末]))';
    const period = '(?:凌晨|早[上晨]?|上午|中午|下午|傍晚|晚[上间]?)';
    const digitClock = '(?:(?:[01]?\\d|2[0-3])\\s*[:：]\\s*[0-5]\\d|(?<![\\u4e00-\\u9fff0-9.])(?:2[0-3]|1\\d|[0-9])\\s*点(?:\\s*(?:半|整|[0-5]?\\d\\s*分?))?)';
    const cnClock = '(?:(?:十[一二]|[二三四五六七八九十两])\\s*点(?:\\s*(?:半|整|[0-5]?\\d\\s*分?))?|一\\s*点\\s*(?:半|整|[0-5]?\\d\\s*分))';
    const periodClock = `${period}\\s*(?:${digitClock}|[一二三四五六七八九十两]{1,3}\\s*点(?:\\s*(?:半|整|[0-5]?\\d\\s*分?))?)`;
    const clock = `(?:${digitClock}|${cnClock})`;
    const point = `(?:${datePart}(?:\\s*${period})?(?:\\s*${clock})?|${periodClock}|${clock})`;
    return new RegExp(`${point}(?:\\s*[～~—–\\-至到]\\s*${point})?(?:\\s*(?:之前|前(?!往)|截止|截至))?`, 'g');
  })();

  function node(tag, value, className) {
    const element = document.createElement(tag);
    if (value !== undefined) element.textContent = value;
    if (className) element.className = className;
    return element;
  }

  function appendKeyText(parent, text, highlights) {
    const value = String(text || '');
    if (Array.isArray(highlights)) {
      const candidates = [];
      for (const kw of highlights) {
        if (typeof kw !== 'string' || !kw) continue;
        let from = 0;
        let idx;
        while ((idx = value.indexOf(kw, from)) !== -1) {
          candidates.push({start: idx, end: idx + kw.length});
          from = idx + kw.length;
        }
      }
      candidates.sort((a, b) => (b.end - b.start) - (a.end - a.start) || a.start - b.start);
      const selected = [];
      for (const cand of candidates) {
        if (selected.some(s => !(cand.end <= s.start || cand.start >= s.end))) continue;
        selected.push(cand);
      }
      selected.sort((a, b) => a.start - b.start);
      let pos = 0;
      for (const {start, end} of selected) {
        if (start > pos) parent.append(document.createTextNode(value.slice(pos, start)));
        parent.append(node('span', value.slice(start, end), 'brief-key'));
        pos = end;
      }
      if (pos < value.length) parent.append(document.createTextNode(value.slice(pos)));
      return;
    }
    keyTimePattern.lastIndex = 0;
    let last = 0;
    let match;
    while ((match = keyTimePattern.exec(value)) !== null) {
      if (match.index > last) parent.append(document.createTextNode(value.slice(last, match.index)));
      parent.append(node('span', match[0], 'brief-key'));
      last = match.index + match[0].length;
    }
    if (last < value.length) parent.append(document.createTextNode(value.slice(last)));
  }

  function normLineText(text) {
    return String(text || '').replace(/\s+/g, '').replace(/[～~—－-]/g, '~').toLowerCase();
  }

  function stripForMatch(text) {
    return String(text || '').replace(/[^\u4e00-\u9fffA-Za-z0-9]/g, '').toLowerCase();
  }

  function provenanceLines(summary, original) {
    if (!summary || !original) return null;
    const lines = String(original).split(/\r?\n/);
    if (lines.length < 2) return null;
    const timeTerms = [];
    for (const match of String(summary).matchAll(keyTimePattern)) {
      const normalized = normLineText(match[0]);
      if (normalized) timeTerms.push(normalized);
    }
    const compactSummary = stripForMatch(summary);
    const compactOriginal = stripForMatch(original);
    const textTerms = [];
    let pos = 0;
    while (pos <= compactSummary.length - 4) {
      let best = '';
      for (let end = compactSummary.length; end >= pos + 4; end--) {
        const candidate = compactSummary.slice(pos, end);
        if (compactOriginal.includes(candidate)) {
          best = candidate;
          break;
        }
      }
      if (best) {
        textTerms.push(best);
        pos += best.length;
      } else {
        pos += 1;
      }
    }
    if (!timeTerms.length && !textTerms.length) return null;
    const hits = lines.map(line => {
      const lineNorm = normLineText(line);
      const lineCompact = stripForMatch(line);
      return timeTerms.some(term => lineNorm.includes(term)) || textTerms.some(term => lineCompact.includes(term));
    });
    if (!hits.some(Boolean) || !lines.some((line, idx) => line.trim() && !hits[idx])) return null;
    return lines.map((line, idx) => ({line, hit: hits[idx]}));
  }

  function timeText(value) {
    const date = new Date(value || '');
    return Number.isFinite(date.getTime()) ? dateFormat.format(date) : '';
  }

  function readOverviewDay() {
    try { return sessionStorage.getItem(dateSessionKey) ?? ''; }
    catch (_) { return ''; }
  }

  function rememberOverviewDay() {
    try {
      if (day) sessionStorage.setItem(dateSessionKey, day);
      else sessionStorage.removeItem(dateSessionKey);
    } catch (_) { /* The calendar remains usable when session storage is unavailable. */ }
  }

  function updateDayUrl() {
    const url = new URL(location.href);
    if (day) url.searchParams.set('day', day);
    else url.searchParams.delete('day');
    history.replaceState(history.state, '', url);
  }

  function renderEdition(selected, today, issue = null) {
    const headline = $('digest-headline');
    const isToday = selected === today;
    const title = isToday ? '今日简报' : '当日简报';
    if (headline.textContent !== title) headline.textContent = title;
    returnToday.hidden = isToday;
    const displayedDate = selected.replaceAll('-', '/');
    if (dateLabel.textContent !== displayedDate) dateLabel.textContent = displayedDate;
    const date = new Date(`${selected}T12:00:00+08:00`);
    const edition = $('digest-edition');
    const baseLabel = Number.isFinite(date.getTime()) ? editionFormat.format(date) : '';
    const label = baseLabel && Number.isInteger(issue) && issue > 0 ? `${baseLabel} · 第 ${issue} 期` : baseLabel;
    if (edition.textContent !== label) edition.textContent = label;
  }

  function errorText(id, message = '') {
    const element = $(id);
    element.textContent = message;
    element.hidden = !message;
  }

  async function request(path, options = {}) {
    const response = await fetch(path, {signal: AbortSignal.timeout(10000), ...options});
    const value = await response.json();
    if (!response.ok) {
      const error = new Error(`HTTP ${response.status}`);
      error.status = response.status;
      if (response.status === 409 && typeof value.detail === 'string') error.userMessage = value.detail;
      throw error;
    }
    return value;
  }

  function query(value = day) {
    return value ? `?day=${encodeURIComponent(value)}` : '';
  }

  function updateControls() {
    const current = isCurrentDay(snapshot?.day) ? snapshot : null;
    const running = current !== null && (generation?.day === current.day || current.status === 'running');
    const label = running ? '整理中' : '整理摘要';
    if (refresh.textContent !== label) refresh.textContent = label;
    refresh.setAttribute('aria-busy', String(running));
    refresh.disabled = !current || running || ['disabled', 'resource_wait'].includes(current.status);
  }

  function syncUrgentVisibility() {
    const section = $('digest-urgent');
    const visible = urgentCount > 0 || !$('digest-urgent-error').hidden;
    section.toggleAttribute('data-visible', visible);
    section.inert = !visible;
    section.setAttribute('aria-hidden', String(!visible));
  }

  function checkGlyph() {
    const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    svg.setAttribute('viewBox', '0 0 14 14');
    svg.setAttribute('width', '13');
    svg.setAttribute('height', '13');
    svg.setAttribute('fill', 'none');
    svg.setAttribute('stroke', 'currentColor');
    svg.setAttribute('stroke-width', '1.6');
    svg.setAttribute('stroke-linecap', 'round');
    svg.setAttribute('stroke-linejoin', 'round');
    svg.setAttribute('aria-hidden', 'true');
    const path = document.createElementNS('http://www.w3.org/2000/svg', 'path');
    path.setAttribute('d', 'M2.7 7.2 5.7 10.2 11.4 4.1');
    svg.append(path);
    return svg;
  }

  async function acknowledgeUrgent(item, button, labelEl) {
    if (button.disabled) return;
    button.disabled = true;
    labelEl.textContent = '处理中…';
    errorText('digest-urgent-error');
    try {
      await request(`/api/items/${encodeURIComponent(item.id)}/state`, {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({state: 'acknowledged'}),
      });
      await loadUrgent({force: true});
    } catch (_) {
      button.disabled = false;
      labelEl.textContent = '知道了';
      errorText('digest-urgent-error', '暂时无法确认这条紧急事项，请稍后重试。');
      syncUrgentVisibility();
    }
  }

  function renderUrgent(value) {
    const list = $('digest-urgent-list');
    const urgent = value.items.filter(item => item.urgent_active === true).map(item => ({
      id: item.id,
      title: item.title,
      source: item.message.source_name,
      platform: item.message.platform,
      deadline: item.deadline,
    }));
    urgentCount = urgent.length;
    const signature = JSON.stringify(urgent);
    if (signature === urgentVersion) {
      syncUrgentVisibility();
      return;
    }
    urgentVersion = signature;
    urgentTitles = new Map(urgent.map(item => [item.id, item.title]));
    $('digest-urgent-count').textContent = urgent.length ? `当前 ${urgent.length} 项待留意` : '';
    const focused = document.activeElement?.dataset?.urgentId;
    let nextFocus;
    const rows = urgent.map(item => {
      const card = node('article', undefined, 'digest-urgent-item');
      const description = node('div', undefined, 'digest-urgent-description');
      const source = [platforms[item.platform], item.source].filter(Boolean).join(' · ');
      if (source) description.append(node('span', source, 'digest-urgent-source'));
      const titleLink = node('a', undefined, 'digest-urgent-title-link');
      titleLink.href = itemPath(item.id);
      titleLink.dataset.urgentId = item.id;
      if (item.id === focused) nextFocus = titleLink;
      titleLink.append(node('h3', item.title, 'digest-urgent-name'));
      const cue = node('a', '查看通知', 'digest-urgent-link');
      cue.href = itemPath(item.id);
      const arrow = node('span', ' ↗');
      arrow.setAttribute('aria-hidden', 'true');
      cue.append(arrow);
      description.append(titleLink, cue);
      card.append(description);

      const side = node('div', undefined, 'digest-urgent-side');
      const deadline = new Date(item.deadline || '');
      if (Number.isFinite(deadline.getTime())) {
        const time = node('time', undefined, 'digest-urgent-deadline');
        time.dateTime = item.deadline;
        time.append(node('strong', clockFormat.format(deadline)), node('small', `${deadlineDay.format(deadline)}截止`));
        side.append(time);
      }
      const ack = node('button', undefined, 'digest-urgent-ack');
      ack.type = 'button';
      const labelEl = node('span', '知道了');
      ack.append(checkGlyph(), labelEl);
      ack.addEventListener('click', () => { void acknowledgeUrgent(item, ack, labelEl); });
      side.append(ack);
      card.append(side);
      return card;
    });
    list.replaceChildren(...rows);
    syncUrgentVisibility();
    nextFocus?.focus({preventScroll: true});
    if (snapshot && isCurrentDay(snapshot.day)) render(snapshot);
    else if (summaryPreview) render(summaryPreview, {preview: true});
  }

  function quote(part, summaryText = '') {
    const figure = node('figure', undefined, 'digest-quote');
    const figcaption = node('figcaption');
    if (part.memory_stage) {
      const stage = node('span', part.memory_stage, 'digest-quote-stage');
      stage.dataset.stage = part.memory_stage;
      figcaption.append(stage);
    }
    const caption = [platforms[part.platform], part.source, timeText(part.sent_at) || '发送时间未记录'];
    figcaption.append(document.createTextNode(caption.filter(Boolean).join(' / ')));
    figure.append(figcaption);
    const blockquote = node('blockquote', undefined, 'evidence');
    const matched = part.text ? provenanceLines(summaryText, part.text) : null;
    if (matched) {
      matched.forEach(({line, hit}, idx) => {
        if (idx > 0) blockquote.append(document.createTextNode('\n'));
        blockquote.append(node(hit ? 'mark' : 'span', line, hit ? 'evidence-hit' : 'evidence-dim'));
      });
    } else {
      blockquote.textContent = part.text || '没有保存可读的消息正文。';
    }
    figure.append(blockquote);
    if (part.more_in_original) figure.append(node('small', '部分内容请在 QQ 原会话查看。'));
    if (part.has_media && window.XunhubMedia) {
      figure.append(window.XunhubMedia.blockFor(part.id, {platform: part.platform}));
    }
    return {figure, highlighted: Boolean(matched)};
  }

  function isRepeatedUrgent(entry) {
    const refs = entry?.evidence || [];
    return Boolean(entry && entry.kind === 'action' && refs.length === 1 && urgentTitles.get(refs[0].item_id) === entry.text);
  }

  function buildParagraphs(value) {
    const entries = Array.isArray(value.entries) ? value.entries : [];
    const sourceParagraphs = value.brief?.paragraphs;
    let rawParagraphs;
    if (Array.isArray(sourceParagraphs)) {
      rawParagraphs = sourceParagraphs.map(group => ({
        group: group.group || 'all',
        label: group.label || '',
        segments: (group.segments || []).map(seg => ({seg, entry: entries[seg.entry_index]})).filter(item => item.entry),
      }));
    } else {
      rawParagraphs = [{
        group: 'all',
        label: '',
        segments: entries.map((entry, index) => ({
          seg: {
            id: entry.feedback_key || `entry:${index}:${entry.kind}:${entry.text}`,
            entry_index: index,
            kind: entry.kind,
            text: entry.text,
            overview_change: Boolean(entry.overview_change),
            missed: entry.missed,
          },
          entry,
        })),
      }];
    }

    let hiddenUrgent = false;
    const filtered = rawParagraphs.map(group => {
      const kept = [];
      for (const item of group.segments) {
        if (!item.seg.verification && isRepeatedUrgent(item.entry)) {
          hiddenUrgent = true;
          continue;
        }
        kept.push(item);
      }
      return {...group, segments: kept};
    }).filter(group => group.segments.length > 0);

    const total = filtered.reduce((sum, group) => sum + group.segments.length, 0);
    const hasMissed = filtered.some(group => group.group === 'missed' || group.segments.some(item => item.entry.missed));
    if (total > 0 && total <= 3 && !hasMissed) {
      return {
        paragraphs: [{group: 'all', label: '', segments: filtered.flatMap(group => group.segments)}],
        repeatedUrgent: hiddenUrgent,
        total,
      };
    }
    if (filtered.length === 1 && filtered[0].group !== 'missed') {
      filtered[0] = {...filtered[0], label: ''};
    }
    return {paragraphs: filtered, repeatedUrgent: hiddenUrgent, total};
  }

  function verificationText(entry, seg) {
    return entry.missed || seg?.verification === '需核对原文' ? '' : seg?.verification;
  }

  function entryMetaText(entry, seg = null) {
    const references = entry.evidence || [];
    const sources = [...new Set(references.map(part => [platforms[part.platform], part.source].filter(Boolean).join(' · ')).filter(Boolean))];
    const kind = seg?.kind || entry.kind;
    const verification = verificationText(entry, seg);
    const label = entry.missed === 'reminder' ? '补记 · 本该提醒' : entry.missed ? '补记消息'
      : kind === 'verify' && seg?.verification ? '' : kinds[kind];
    return [label, verification, sources.join('、')].filter(Boolean).join('　/　');
  }

  function fillDrawer(metaEl, bodyEl, record, stale = false) {
    const {seg, entry, day: recordDay} = record;
    const meta = entryMetaText(entry, seg) || '消息来源与原文';
    metaEl.textContent = meta;
    const parts = [];
    if (stale) {
      parts.push(node('p', '这条摘要已随最新整理更新，以下为先前查看的原文。', 'digest-drawer-stale'));
    }
    if (entry.memory_origin) {
      parts.push(node('p', `关联自 ${entry.memory_origin}`, 'digest-drawer-origin'));
    }
    const references = entry.evidence || [];
    if (references.length) {
      const rendered = references.map(part => quote(part, seg?.text || entry.text || ''));
      if (rendered.some(item => item.highlighted)) {
        parts.push(node('p', '已标出摘要依据的原文', 'digest-provenance-note'));
      }
      const list = node('div', undefined, 'digest-drawer-quotes');
      list.append(...rendered.map(item => item.figure));
      parts.push(list);
    } else {
      parts.push(node('p', '没有保存可读的消息原文。', 'digest-empty'));
    }
    const footer = node('div', undefined, 'digest-drawer-footer');
    if (!stale && isCurrentDay(recordDay) && entry.feedback_key) {
      const controls = feedback?.inlineControls?.(entry, recordDay);
      if (controls) footer.append(controls);
    }
    const linked = references.find(part => part.item_id);
    if (linked) {
      const link = node('a', '在收件箱查看 ↗', 'digest-drawer-inbox-link');
      link.href = itemPath(linked.item_id);
      footer.append(link);
    }
    if (footer.childNodes.length) parts.push(footer);
    bodyEl.replaceChildren(...parts);
  }

  function syncSegmentHighlight() {
    for (const button of reader.querySelectorAll('[data-segment-id]')) {
      const active = button.dataset.segmentId === selectedSegmentId;
      button.setAttribute('aria-pressed', String(active));
      button.setAttribute('aria-expanded', String(active));
    }
  }

  function closeDrawer(restoreFocus = false) {
    const previousId = selectedSegmentId;
    selectedSegmentId = null;
    selectedDrawerSignature = '';
    lastSelectedRecord = null;
    delete workspace.dataset.drawerOpen;
    drawer.hidden = true;
    drawerBody.replaceChildren();
    if (drawerDialog.open) drawerDialog.close();
    syncSegmentHighlight();
    if (restoreFocus && previousId) {
      const trigger = reader.querySelector(`[data-segment-id="${CSS.escape(previousId)}"]`);
      trigger?.focus({preventScroll: true});
    }
  }

  function presentDrawer(record, {stale = false, force = false} = {}) {
    const signature = JSON.stringify([record.seg.id, record.seg.kind, record.seg.verification, record.day, stale,
      isCurrentDay(record.day), record.entry.feedback_vote, record.entry.text, record.entry.memory_origin || '',
      record.entry.evidence]);
    const isNarrow = narrowViewport.matches;
    if (isNarrow) {
      delete workspace.dataset.drawerOpen;
      drawer.hidden = true;
      if (force || signature !== selectedDrawerSignature || !drawerDialog.open) {
        fillDrawer(drawerDialogMeta, drawerDialogBody, record, stale);
        selectedDrawerSignature = signature;
      }
      if (!drawerDialog.open) drawerDialog.showModal();
    } else {
      if (drawerDialog.open) drawerDialog.close();
      workspace.dataset.drawerOpen = 'true';
      drawer.hidden = false;
      if (force || signature !== selectedDrawerSignature) {
        fillDrawer(drawerMeta, drawerBody, record, stale);
        drawerBody.scrollTop = 0;
        selectedDrawerSignature = signature;
      }
    }
    syncSegmentHighlight();
  }

  function selectSegment(segmentId) {
    if (selectedSegmentId === segmentId) {
      closeDrawer(true);
      return;
    }
    const record = activeSegmentMap.get(segmentId) || ongoingSegmentMap.get(segmentId);
    if (!record) return;
    selectedSegmentId = segmentId;
    lastSelectedRecord = record;
    presentDrawer(record, {force: true});
  }

  function renderCompressionLead(value, total) {
    const lead = $('digest-lead-count');
    const show = value.mode === 'topics' && total > 0;
    lead.hidden = !show;
    if (!show) {
      if (lead.childNodes.length) lead.replaceChildren();
      return false;
    }
    const scanned = Number.isFinite(Number(value.scanned)) ? Number(value.scanned) : 0;
    const nodes = [
      document.createTextNode('从 '),
      node('strong', String(scanned), 'digest-compression-num'),
      document.createTextNode(' 条消息里整理出 '),
      node('strong', String(total), 'digest-compression-num'),
      document.createTextNode(' 件事'),
    ];
    if (value.pending > 0) {
      nodes.push(document.createTextNode(`，还有 ${value.pending} 条待整理`));
    }
    lead.replaceChildren(...nodes);
    return true;
  }

  function renderResult(value) {
    const panel = $('digest-result');
    if (value.mode !== 'topics') {
      renderCompressionLead(value, 0);
      panel.hidden = true;
      $('digest-generated').textContent = '';
      if (entryVersion) $('digest-entries').replaceChildren();
      activeSegmentMap.clear();
      closeDrawer(false);
      feedback?.closeVote();
      entryVersion = '';
      return false;
    }
    panel.hidden = false;
    panel.dataset.mode = 'topics';
    $('digest-result-title').textContent = `${value.day} 的综合摘要`;
    const savedAt = timeText(value.generated_at);
    $('digest-generated').textContent = savedAt ? `生成于 ${savedAt}` : '';

    const {paragraphs, repeatedUrgent, total} = buildParagraphs(value);
    const showLeadCount = renderCompressionLead(value, total);
    const signature = JSON.stringify([value.day, paragraphs, repeatedUrgent, Boolean(value.pending), Boolean(value.sources.length)]);
    if (signature === entryVersion) {
      const selected = activeSegmentMap.get(selectedSegmentId);
      if (selected) presentDrawer(selected);
      return showLeadCount;
    }
    entryVersion = signature;

    const list = $('digest-entries');
    const focusedSegment = document.activeElement?.dataset?.segmentId;
    let nextFocus;
    activeSegmentMap = new Map();

    const groups = paragraphs.map(group => {
      const section = node('section', undefined, 'digest-brief-group');
      section.dataset.group = group.group;
      section.dataset.readingKey = `${group.group}:${group.segments.map(item => item.seg.id).join('|')}`;
      if (group.label) {
        section.append(node('h4', group.label, 'digest-brief-label'));
      }
      const para = node('p', undefined, 'digest-brief-paragraph');
      group.segments.forEach((item, idx) => {
        const {seg, entry} = item;
        const record = {seg, entry, day: value.day};
        activeSegmentMap.set(seg.id, record);
        const button = node('span', undefined, 'digest-segment');
        button.setAttribute('role', 'button');
        button.tabIndex = 0;
        button.dataset.segmentId = seg.id;
        button.dataset.kind = seg.kind || 'info';
        if (seg.overview_change) button.classList.add('is-change');
        if (entry.missed && entry.evidence?.[0]) {
          button.dataset.missedMessage = entry.evidence[0].id;
          button.classList.add('is-missed');
        }
        button.setAttribute('aria-pressed', String(seg.id === selectedSegmentId));
        button.setAttribute('aria-expanded', String(seg.id === selectedSegmentId));
        button.setAttribute('aria-controls', narrowViewport.matches ? drawerDialog.id : drawer.id);
        if (entry.missed) {
          button.append(node('span', entry.missed === 'reminder' ? '补记·提醒' : '补记', 'digest-segment-badge'));
        }
        appendKeyText(button, seg.text, seg.highlights);
        const verification = verificationText(entry, seg);
        if (verification && !seg.text.includes(verification)) {
          button.append(node('span', `（${verification}）`, 'digest-segment-verification'));
        }
        button.addEventListener('click', () => selectSegment(seg.id));
        button.addEventListener('keydown', event => {
          if (event.key === 'Enter' || event.key === ' ') {
            event.preventDefault();
            selectSegment(seg.id);
          }
        });
        if (seg.id === focusedSegment) nextFocus = button;
        para.append(button);
        if (idx < group.segments.length - 1) {
          const punct = node('span', '/', 'digest-segment-sep');
          punct.setAttribute('aria-hidden', 'true');
          para.append(punct);
        }
      });
      section.append(para);
      return section;
    });

    const emptyText = repeatedUrgent ? '已整理的待办见上方紧急事项。' : value.pending ? '已整理的消息中暂无需要留意的内容。'
      : value.sources.length ? '本机当天收到的消息中暂无需要留意的内容。' : '请到「消息来源」关注会话。';
    const rows = groups.length ? groups : [node('p', emptyText, 'digest-empty')];
    if (groups.length) {
      const hint = node('p', '点击任意句子可在右侧查看消息来源与原文。', 'digest-brief-hint');
      rows.push(hint);
    }
    if (list.dataset.day === value.day) {
      const scroller = getComputedStyle(reader).overflowY === 'auto' ? reader : document.scrollingElement;
      window.XunhubReadingPosition.replace(list, rows, scroller, 'data-reading-key');
    } else {
      list.replaceChildren(...rows);
    }
    list.dataset.day = value.day;

    if (selectedSegmentId) {
      const updated = activeSegmentMap.get(selectedSegmentId) || ongoingSegmentMap.get(selectedSegmentId);
      if (updated) {
        lastSelectedRecord = updated;
        presentDrawer(updated);
      } else if (lastSelectedRecord && lastSelectedRecord.day === value.day && !String(selectedSegmentId).startsWith('ongoing:')) {
        presentDrawer(lastSelectedRecord, {stale: true});
      } else {
        closeDrawer(false);
      }
    }
    nextFocus?.focus({preventScroll: true});
    return showLeadCount;
  }

  async function markOngoingDone(task, button) {
    if (button.disabled) return;
    button.disabled = true;
    errorText('digest-error');
    try {
      await request(`/api/digest/memory/${encodeURIComponent(task.memory_key)}/state`, {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({state: 'done'}),
      });
      if (snapshot && Array.isArray(snapshot.ongoing_tasks)) {
        snapshot.ongoing_tasks = snapshot.ongoing_tasks.filter(item => item.memory_key !== task.memory_key);
      }
      if (selectedSegmentId === `ongoing:${task.memory_key}`) closeDrawer(false);
      if (snapshot) renderOngoingTasks(snapshot, {force: true});
    } catch (error) {
      button.disabled = false;
      errorText('digest-error', error.userMessage || '暂时无法标记完成，请稍后重试。');
    }
  }

  function renderOngoingTasks(value, {force = false} = {}) {
    const section = $('digest-ongoing');
    const list = $('digest-ongoing-list');
    const toggle = $('digest-ongoing-toggle');
    const countEl = $('digest-ongoing-count');
    if (!section || !list || !toggle || !countEl) return;

    const tasks = Array.isArray(value?.ongoing_tasks) ? value.ongoing_tasks : [];
    const signature = JSON.stringify([value?.day || '', ongoingExpanded, tasks]);
    if (!force && signature === ongoingVersion) return;
    ongoingVersion = signature;

    ongoingSegmentMap = new Map();
    if (!tasks.length) {
      section.hidden = true;
      list.replaceChildren();
      toggle.hidden = true;
      if (String(selectedSegmentId || '').startsWith('ongoing:')) closeDrawer(false);
      return;
    }

    section.hidden = false;
    countEl.textContent = `${tasks.length} 项`;
    const visible = ongoingExpanded ? tasks : tasks.slice(0, 3);
    const items = visible.map(task => {
      const segId = `ongoing:${task.memory_key}`;
      const record = {
        seg: {id: segId, kind: task.kind || 'action', text: task.text},
        entry: {
          kind: task.kind || 'action',
          text: task.text,
          memory_origin: task.memory_origin,
          evidence: Array.isArray(task.evidence) ? task.evidence : [],
        },
        day: task.origin_day || value.day,
      };
      ongoingSegmentMap.set(segId, record);

      const li = node('li', undefined, 'digest-ongoing-item');
      const openBtn = node('button', undefined, 'digest-ongoing-open');
      openBtn.type = 'button';
      openBtn.dataset.segmentId = segId;
      openBtn.setAttribute('aria-pressed', String(segId === selectedSegmentId));
      openBtn.setAttribute('aria-expanded', String(segId === selectedSegmentId));
      openBtn.setAttribute('aria-controls', narrowViewport.matches ? drawerDialog.id : drawer.id);

      const mainLine = node('div', undefined, 'digest-ongoing-text');
      appendKeyText(mainLine, task.text);
      const metaLine = node('div', undefined, 'digest-ongoing-meta');
      if (task.deadline_label) metaLine.append(node('span', task.deadline_label, 'digest-ongoing-deadline'));
      if (task.memory_origin) metaLine.append(node('span', task.memory_origin, 'digest-ongoing-origin'));
      openBtn.append(mainLine, metaLine);
      openBtn.addEventListener('click', () => selectSegment(segId));

      const doneBtn = node('button', undefined, 'digest-ongoing-done');
      doneBtn.type = 'button';
      doneBtn.setAttribute('aria-label', '标记已完成');
      doneBtn.append(checkGlyph(), node('span', '完成'));
      doneBtn.addEventListener('click', () => { void markOngoingDone(task, doneBtn); });

      li.append(openBtn, doneBtn);
      return li;
    });
    list.replaceChildren(...items);

    const extra = tasks.length - 3;
    if (extra > 0) {
      toggle.hidden = false;
      toggle.textContent = ongoingExpanded ? '收起部分事项' : `展开其余 ${extra} 项`;
      toggle.setAttribute('aria-expanded', String(ongoingExpanded));
    } else {
      toggle.hidden = true;
    }

    if (String(selectedSegmentId || '').startsWith('ongoing:')) {
      const updated = ongoingSegmentMap.get(selectedSegmentId);
      if (updated) {
        lastSelectedRecord = updated;
        presentDrawer(updated);
      } else {
        closeDrawer(false);
      }
    }
  }

  function preferenceFields() {
    return {role: $('digest-role').value, topics: $('digest-topics').value,
      attachment_policy: $('digest-attachment-policy').value};
  }

  function editSource(source) {
    editingSource = source ? {id: source.id} : null;
    $('digest-preferences-fields').hidden = !source;
    $('digest-preferences-save').hidden = !source;
    errorText('digest-preferences-error');
    if (!source) return;
    const fields = preferenceDrafts.get(source.id) || source;
    $('digest-role').value = fields.role || '';
    $('digest-topics').value = fields.topics || '';
    $('digest-attachment-policy').value = attachmentPolicies.has(fields.attachment_policy) ? fields.attachment_policy : 'context';
  }

  function renderSources(value) {
    const signature = JSON.stringify(value.sources.map(({id, name, platform, role, topics, attachment_policy}) =>
      [id, name, platform, role, topics, attachment_policy]));
    if (signature === sourceVersion) return;
    sourceVersion = signature;
    const source = value.sources.find(item => item.id === preferenceSource.value) || value.sources[0];
    const options = value.sources.map(item => new Option(
      [platforms[item.platform], item.name].filter(Boolean).join(' / '), item.id));
    preferenceSource.replaceChildren(...(options.length ? options : [new Option('暂无已关注的会话', '')]));
    preferenceSource.disabled = !source;
    $('digest-preferences-empty').hidden = Boolean(source);
    if (source) preferenceSource.value = source.id;
    if (!dialog.open || source?.id !== editingSource?.id) editSource(source);
  }

  function renderEmpty(value) {
    const empty = Boolean(value) && value.status === 'ready' && value.mode !== 'topics';
    emptyPanel.hidden = !empty;
    $('digest-status').classList.toggle('sr-only', empty);
    if (!empty) return;
    const today = value.day === (value.today || dateInput.max);
    const scanned = Number(value.scanned) || 0;
    const pending = Number(value.pending) || 0;
    let title = today ? '今天还没有综合摘要' : '这一天还没有综合摘要';
    let copy = today
      ? '接入的会话收到新消息后，XunHub 会先在本机整理，把值得处理的内容汇总在这里'
      : '这一天的会话没有收到新消息，可以切换到其他日期查看';
    if (!(value.sources || []).length) {
      title = '还没有可整理的会话';
      copy = '先在「消息来源」接入微信或 QQ，关注需要留意的会话，摘要会参考这些会话生成';
    } else if (scanned || pending) {
      const parts = [];
      if (scanned) parts.push(`已在本机整理 ${scanned} 条消息`);
      if (pending) parts.push(`另有 ${pending} 条待整理`);
      copy = `${parts.join('，')}。点「整理摘要」生成${today ? '今天' : '这一天'}的重点`;
    }
    if (emptyTitle.textContent !== title) emptyTitle.textContent = title;
    if (emptyCopy.textContent !== copy) emptyCopy.textContent = copy;
  }

  function render(value, {preview = false} = {}) {
    renderEdition(value.day, preview ? dateInput.max : value.today, value.edition);
    const showLeadCount = renderResult(value);
    renderOngoingTasks(value);
    const counts = [];
    if (value.scanned) counts.push(`已整理 ${value.scanned} 条`);
    if (value.pending) counts.push(`${value.pending} 条待整理`);
    const empty = value.status === 'ready' && value.mode !== 'topics';
    const status = empty ? '这一天暂无综合摘要。' : statusText[value.status] || statusText.unavailable;
    const countsLine = counts.length ? `${counts.join('，')}。` : '';
    const line = showLeadCount
      ? (value.status === 'ready' ? '' : status)
      : (value.status === 'ready' && !empty && countsLine ? countsLine : [status, countsLine].filter(Boolean).join(' '));
    $('digest-status').classList.toggle('digest-status-footnote', value.mode === 'topics' && value.status === 'ready');
    if ($('digest-status').textContent !== line) $('digest-status').textContent = line;
    renderEmpty(preview ? null : value);
    if (!preview) renderSources(value);
  }

  async function readSummaryPreview(read) {
    if (isCurrentDay(read.selected) || summaryPreview?.day === read.selected) return;
    try {
      const value = await window.XunhubNavigationCache?.read(`digest:${read.selected}`);
      if (summaryRead !== read || isCurrentDay(read.selected) || value?.day !== read.selected || value.mode !== 'topics') return;
      summaryPreview = value;
      render(value, {preview: true});
    } catch (_) {
      // The live summary request continues if the preview is unavailable.
    }
  }

  async function loadSummary(read) {
    const startedAt = performance.timeOrigin + performance.now();
    const preview = readSummaryPreview(read);
    try {
      const value = await request(`/api/digest${query(read.day)}`);
      if (summaryRead !== read) return null;
      errorText('digest-error');
      snapshot = value;
      summaryPreview = null;
      dateInput.max = value.today;
      if (dateInput !== document.activeElement && dateInput.value !== value.day) dateInput.value = value.day;
      render(value);
      window.XunhubNavigationCache?.write(`digest:${value.day}`, value, startedAt);
      return value;
    } catch (_) {
      await preview;
      if (summaryRead !== read) return null;
      errorText('digest-error', summaryPreview ? '暂时无法更新，仍可查看上次的摘要。' : '暂时无法读取这一天的摘要，请稍后重试。');
      if (!isCurrentDay(read.selected) && !summaryPreview) {
        $('digest-status').textContent = '';
        preferenceSource.options[0].textContent = '暂时无法读取会话';
      }
      return null;
    } finally {
      if (summaryRead === read) {
        summaryRead = null;
        updateControls();
      }
    }
  }

  function load() {
    if (summaryRead?.day === day) return summaryRead.promise;
    const read = {day, selected: day || dateInput.max};
    summaryRead = read;
    read.promise = loadSummary(read);
    return read.promise;
  }

  async function loadUrgent({force = false} = {}) {
    if (force && urgentRead) {
      try { await urgentRead; } catch (_) {}
    }
    urgentRead ??= request('/api/inbox?curated=true').then(value => {
      errorText('digest-urgent-error');
      renderUrgent(value);
      return true;
    }).catch(() => {
      errorText('digest-urgent-error', '暂时无法读取紧急事项，可稍后刷新。');
      if (!urgentVersion) $('digest-urgent-list').replaceChildren();
      syncUrgentVisibility();
      return false;
    }).finally(() => { urgentRead = null; });
    return urgentRead;
  }

  function refreshDashboard() {
    if ($('monitor-dialog')?.open) void readReception();
    feedback?.refreshIfOpen();
    if (dashboardRead) return dashboardRead;
    reload.setAttribute('aria-busy', 'true');
    dashboardRead = Promise.all([load(), loadUrgent(), readCoverage()]).then(([summary, urgent]) => {
      if (summary && urgent) $('digest-last-checked').textContent = `上次刷新 ${timeText(Date.now())}`;
    }).finally(() => {
      reload.setAttribute('aria-busy', 'false');
      dashboardRead = null;
    });
    return dashboardRead;
  }

  function renderCoverageNotice(message, warning) {
    const panel = $('digest-coverage');
    const note = $('digest-coverage-note');
    if (message) {
      panel.dataset.tone = warning ? 'warning' : 'notice';
      if (note.textContent !== message) note.textContent = message;
    }
    panel.toggleAttribute('data-visible', Boolean(message));
  }

  function showQqRecovery(visible) {
    if (visible) $('digest-qq-recovery-note').textContent = 'QQ 已恢复接收。';
    $('digest-qq-recovery').toggleAttribute('data-visible', visible);
  }

  function trackQqRecovery(sources) {
    if (sources) {
      const followedIds = new Set(sources.map(source => source.id));
      for (const id of qqAwaitingRecovery) {
        if (!followedIds.has(id)) qqAwaitingRecovery.delete(id);
      }
      for (const source of sources) {
        if (qqInterruptedStates.has(source.collector_state)) qqAwaitingRecovery.add(source.id);
      }
      // A QQ historical gap can persist even while the conversation is receiving normally.
      if (sources.length && sources.every(({collector_state: state}) => state === 'receiving' || state === 'gap')) {
        if (qqAwaitingRecovery.size) {
          qqAwaitingRecovery.clear();
          showQqRecovery(true);
          qqRecoveryTimer = setTimeout(() => {
            qqRecoveryTimer = null;
            showQqRecovery(false);
          }, qqRecoveryDuration);
        }
        return;
      }
    }
    clearTimeout(qqRecoveryTimer);
    qqRecoveryTimer = null;
    showQqRecovery(false);
  }

  function renderCoverage(sources) {
    const followed = Array.isArray(sources) ? sources.filter(source => source.monitoring_enabled === true) : null;
    trackQqRecovery(followed?.filter(source => source.platform === 'qq'));
    let message = '暂时无法核对消息接收状态。';
    let warning = true;
    if (followed) {
      const issues = [];
      warning = false;
      for (const platform of ['wechat', 'qq']) {
        const states = followed.filter(source => source.platform === platform).map(source => source.collector_state);
        const isQq = platform === 'qq';
        const warnings = new Set(states.filter(state => state !== 'receiving' &&
          !(isQq && (state === 'gap' || qqBackfillStates.has(state))))
          .map(state => Object.hasOwn(coverageLabels, state) ? state : 'unknown'));
        const issue = Object.keys(coverageLabels).find(key => warnings.has(key));
        if (issue) {
          issues.push(`${platforms[platform]} ${coverageLabels[issue]}`);
          warning = true;
        }
        if (isQq && states.some(state => qqBackfillStates.has(state))) issues.push('XunHub 正在自动补采 QQ 消息');
      }
      message = issues.length
        ? `${issues.join('。')}。${warning ? '接收异常期间的消息可能有遗漏。' : ''}`
        : '';
    }
    renderCoverageNotice(message, warning);
  }

  async function readCoverage() {
    try {
      const value = await request('/api/sources?status_only=true', {cache: 'no-store'});
      renderCoverage(value.sources);
    } catch (_) {
      renderCoverage(null);
    }
  }

  function readReception() {
    if (receptionRead) return receptionRead;
    receptionRead = request('/api/sources', {cache: 'no-store'}).then(value => {
      reception = {sources: value.sources, collectors: value.collectors || [], stale: false};
    }).catch(() => {
      reception = {...reception, stale: true};
    }).then(() => {
      document.dispatchEvent(new CustomEvent('xunhub:source-status', {detail: reception}));
    }).finally(() => { receptionRead = null; });
    return receptionRead;
  }

  document.addEventListener('xunhub:refresh-sources', async event => {
    if (!event.detail?.afterWrite) {
      await readReception();
      return;
    }
    // Let reads started before the preference write finish so they cannot mask the update.
    await Promise.all([receptionRead, dashboardRead, summaryRead?.promise, urgentRead]);
    await Promise.all([readReception(), refreshDashboard()]);
  });

  function stopPolling() {
    clearTimeout(pollTimer);
    pollTimer = null;
    generation = null;
    updateControls();
  }

  async function checkGeneration(attempt) {
    if (generation !== attempt) return;
    if (document.hidden) {
      pollTimer = null;
      return;
    }
    const value = await load();
    if (generation !== attempt) return;
    if (value && (value.day !== attempt.day || ['disabled', 'unavailable', 'resource_wait'].includes(value.status) ||
      (value.status === 'ready' && value.pending === 0))) {
      stopPolling();
      render(value);
    } else if (!value || Date.now() >= attempt.until) {
      stopPolling();
      if (value) $('digest-status').textContent = '整理仍在后台进行，完成后会自动更新。';
    } else {
      if (value.status !== 'running') $('digest-status').textContent = statusText.running;
      pollTimer = setTimeout(() => void checkGeneration(attempt), 3500);
    }
  }

  refresh.addEventListener('click', async () => {
    if (refresh.disabled) return;
    const attempt = {day: snapshot.day, until: Date.now() + 180_000};
    generation = attempt;
    updateControls();
    renderEmpty(null);
    errorText('digest-error');
    try {
      const result = await request(`/api/digest/refresh${query(attempt.day)}`, {method: 'POST'});
      if (generation !== attempt) return;
      if (!result.queued) throw new Error('Refresh was not queued');
      await checkGeneration(attempt);
    } catch (error) {
      if (generation !== attempt) return;
      stopPolling();
      errorText('digest-error', error.userMessage || '暂时无法开始整理，可稍后再试。');
    }
  });

  rememberOverviewDay();
  if (requestedDay === null && day) updateDayUrl();
  renderEdition(dateInput.value, today);
  if (typeof dateInput.showPicker === 'function') {
    // Keep the native calendar anchored to the visible button.
    dateInput.classList.add('digest-date-native');
    dateInput.tabIndex = -1;
    dateInput.setAttribute('aria-hidden', 'true');
    dateTrigger.hidden = false;
    dateTrigger.addEventListener('click', () => dateInput.showPicker());
  }
  function selectDay(selected) {
    const nextDay = selected === dateInput.max ? '' : selected;
    if (day === nextDay) return;
    day = nextDay;
    summaryPreview = null;
    dateInput.value = selected;
    stopPolling();
    closeDrawer(false);
    feedback?.closeVote();
    rememberOverviewDay();
    updateDayUrl();
    renderEdition(selected, dateInput.max);
    $('digest-lead-count').hidden = true;
    $('digest-lead-count').replaceChildren();
    $('digest-result').hidden = true;
    reader.scrollTop = 0;
    $('digest-generated').textContent = '';
    errorText('digest-feedback-error');
    $('digest-feedback-status').textContent = '';
    renderEmpty(null);
    $('digest-status').textContent = `正在读取 ${selected} 的摘要…`;
    errorText('digest-error');
    updateControls();
    void load();
  }
  dateInput.addEventListener('change', () => {
    if (dateInput.validity.valid) selectDay(dateInput.value);
  });
  returnToday.addEventListener('click', () => {
    selectDay(dateInput.max);
    (dateTrigger.hidden ? dateInput : dateTrigger).focus({preventScroll: true});
  });
  drawerClose.addEventListener('click', () => closeDrawer(true));
  drawerDialogClose.addEventListener('click', () => closeDrawer(true));
  drawerDialog.addEventListener('cancel', event => {
    event.preventDefault();
    closeDrawer(true);
  });
  document.addEventListener('keydown', event => {
    if (event.key !== 'Escape' || !selectedSegmentId || drawerDialog.open) return;
    if (document.querySelector('dialog[open]')) return;
    event.preventDefault();
    closeDrawer(true);
  });
  narrowViewport.addEventListener('change', () => {
    if (!selectedSegmentId || !lastSelectedRecord) return;
    const stale = !(activeSegmentMap.has(selectedSegmentId) || ongoingSegmentMap.has(selectedSegmentId));
    presentDrawer(lastSelectedRecord, {stale, force: true});
  });
  $('digest-ongoing-toggle')?.addEventListener('click', () => {
    ongoingExpanded = !ongoingExpanded;
    if (snapshot) renderOngoingTasks(snapshot, {force: true});
    else if (summaryPreview) renderOngoingTasks(summaryPreview, {force: true});
  });
  reload.addEventListener('click', () => void refreshDashboard());
  $('open-digest-preferences').addEventListener('click', () => {
    preferenceDrafts.clear();
    editSource(snapshot?.sources.find(item => item.id === preferenceSource.value));
    dialog.showModal();
    if (!snapshot) void load();
  });
  preferenceSource.addEventListener('change', () => {
    if (editingSource) preferenceDrafts.set(editingSource.id, preferenceFields());
    editSource(snapshot?.sources.find(item => item.id === preferenceSource.value));
  });
  $('digest-preferences-close').addEventListener('click', () => dialog.close());
  $('digest-preferences-form').addEventListener('submit', async event => {
    event.preventDefault();
    const save = $('digest-preferences-save');
    if (save.disabled || editingSource === null) return;
    const source = editingSource;
    const fields = preferenceFields();
    save.disabled = true;
    errorText('digest-preferences-error');
    try {
      await request('/api/digest/preferences', {method: 'PUT', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({source_id: source.id, role: fields.role.trim(), topics: fields.topics.trim(),
          attachment_policy: fields.attachment_policy})});
    } catch (error) {
      if (dialog.open && source === editingSource) {
        errorText('digest-preferences-error', error.userMessage || '暂时无法保存偏好，已保留你填写的内容。');
      }
      return;
    } finally {
      save.disabled = false;
    }
    if (dialog.open && source === editingSource) dialog.close();
    await load();
  });

  document.addEventListener('visibilitychange', () => {
    if (document.hidden) return;
    void refreshDashboard();
    if (generation && !pollTimer) void checkGeneration(generation);
  });
  setInterval(() => { if (!document.hidden) void refreshDashboard(); }, 15_000);
  void refreshDashboard();
})();
