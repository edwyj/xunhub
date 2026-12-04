'use strict';
const $ = (id) => document.getElementById(id);
const state = {
  items: [], unreadCount: null, inboxFresh: false, updatedAt: null, processing: null, online: true,
  sources: [], collectors: [], sourcesStale: true, delivery: null, deliveryStale: false,
  filter: 'unread', search: '', selected: null, trace: null, traceError: null, remoteItem: null,
};
let traceRequest = 0;
let tracePending = null;
let relatedRequest = 0;
let inboxScroll = 0;
let returnItemId = null;
const workspace = $('workspace');
const wideInbox = window.matchMedia('(min-width: 861px) and (min-height: 480px)');
const listPane = workspace.querySelector('.message-column');
const backButton = $('back-to-inbox');
const detailPane = $('detail');
const detailContent = $('detail-content') || detailPane;
const detailPlaceholder = detailContent.firstElementChild?.cloneNode(true);
let openedNotification = '';
let inboxRead = null;
let inboxStatusRead = null;
let inboxResponseReceived = false;
let readWrite = false;
const curatedInbox = '/api/inbox?curated=true';
const curatedItem = id => `/api/items/${encodeURIComponent(id)}?curated=true`;
const inboxViewKey = 'xunhub.inbox.view';
const navigationCache = window.XunhubNavigationCache;
const platformNames = {wechat: '微信', qq: 'QQ', dingtalk: '钉钉', manual: '其他'};
const attachmentTypes = new Map([['image', '图片'], ['file', '文件'], ['video', '视频'], ['audio', '语音'], ['forward', '合并转发']]);
const attachmentPlaceholders = new Set([
  '未命名附件', '未获取附件', '未解析内容', '未解析消息', '引用内容未解析',
  '图片内容未解析', '视频内容未解析', '语音内容未解析', '消息卡片内容未解析',
]);
const cardPreviews = new Set(['链接卡片（仅预览）', '小程序卡片（仅预览）', '动态卡片（仅预览）']);
const incompleteMessageNotes = new Set([
  '当前消息可能不完整，需核对原文',
  '微信正文或消息类型尚未可靠解析，需核对原文，不自动提醒', 'QQ内容尚未完整解析，需核对原文，不自动提醒',
]);
let toastTimer;
const rendered = {list: '', detail: '', detailItemId: null};

function node(tag, className = '', text = '') {
  const element = document.createElement(tag);
  if (className) element.className = className;
  if (text) element.textContent = text;
  return element;
}
const dateOptions = {
  timeZone: 'Asia/Shanghai', month: '2-digit', day: '2-digit',
  hour: '2-digit', minute: '2-digit', hour12: false,
};
const shortDate = new Intl.DateTimeFormat('zh-CN', dateOptions);
const preciseDate = new Intl.DateTimeFormat('zh-CN', {...dateOptions, second: '2-digit'});
function dateText(value, seconds = false) {
  if (!value) return '未确定';
  const date = new Date(value);
  if (!Number.isFinite(date.getTime())) return '需核对';
  return (seconds ? preciseDate : shortDate).format(date);
}
async function api(path, data, method = data === undefined ? 'GET' : 'POST') {
  const response = await fetch(path, {method, cache: 'no-store', headers: data === undefined ? {} : {'Content-Type': 'application/json'}, body: data === undefined ? undefined : JSON.stringify(data), signal: AbortSignal.timeout(10000)});
  if (!response.ok) {
    let message = '请求未完成，请重试';
    try { const payload = await response.json(); if (typeof payload.detail === 'string') message = payload.detail; } catch (_) {}
    throw Object.assign(new Error(message), {status: response.status});
  }
  return response.json();
}
function toast(message) {
  $('toast').textContent = message;
  $('toast').hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => {$('toast').hidden = true;}, 3800);
}
function badges(item, {showUrgency = true} = {}) {
  const wrap = node('div', 'item-meta');
  const platform = node('span', 'platform-label', platformNames[item.message.platform]);
  platform.dataset.platform = item.message.platform;
  wrap.append(platform, node('span', 'source-name', item.message.source_name));
  if (showUrgency && item.urgent_active) wrap.append(node('span', 'badge urgent', '及时留意'));
  if (item.message.capture_method === 'demo') wrap.append(node('span', 'badge demo', '示例'));
  if (item.message.capture_method === 'manual') wrap.append(node('span', 'badge', '手动导入'));
  if (item.message.capture_method === 'wechat_ocr') wrap.append(node('span', 'badge', '图片识别 · 待核对'));
  else if (item.message.observation_only && !item.message.historical_sample) wrap.append(node('span', 'badge', '窗口观察 · 待核对'));
  if (item.message.historical_sample) wrap.append(node('span', 'badge', item.message.observation_kind === 'uncertain' ? '变化待核对' : '历史样本'));
  if (item.message.caught_up) wrap.append(node('span', 'badge', '补采'));
  return wrap;
}
function renderReadControls() {
  $('unread-count').textContent = state.unreadCount || '';
  const readAll = $('read-all-button');
  readAll.hidden = state.filter !== 'unread' || !state.unreadCount;
  readAll.disabled = readWrite || !state.inboxFresh || !state.online || !state.unreadCount;
  const toggle = $('read-toggle');
  if (toggle) toggle.disabled = readWrite || !state.inboxFresh || !state.online;
}
function setFilter(value) {
  const indicator = $('filter-indicator');
  const previous = indicator?.getBoundingClientRect();
  state.filter = value;
  renderReadControls();
  for (const button of $('filters').children) {
    const active = button.dataset.filter === value;
    button.classList.toggle('active', active);
    button.setAttribute('aria-pressed', String(active));
  }
  const selected = $('filters').querySelector('.active');
  if (!indicator || !selected || indicator.parentElement === selected) return;
  // Keep the underline inside the button so it also follows count and font changes.
  indicator.getAnimations().forEach(animation => animation.cancel());
  selected.append(indicator);
  if (!previous.width || !window.matchMedia('(prefers-reduced-motion: no-preference)').matches) return;
  const current = indicator.getBoundingClientRect();
  if (!current.width) return;
  const offset = previous.left - current.left;
  const scale = previous.width / current.width;
  indicator.animate([
    {transform: `translateX(${offset}px) scaleX(${scale})`},
    {transform: 'none'},
  ], {duration: 190, easing: 'cubic-bezier(.22,.78,.24,1)'});
}
function visibleItems() {
  const query = state.search.toLocaleLowerCase();
  const showRead = state.filter === 'read';
  return state.items.filter(item => item.is_read === showRead && (!query || [item.title, item.summary, item.message.source_name].join(' ').toLocaleLowerCase().includes(query)))
    .sort((a, b) => Number(b.urgent_active) - Number(a.urgent_active) || b.created_at.localeCompare(a.created_at));
}
function itemButton(id) {
  return typeof id === 'string' ? $('item-list').querySelector(`[data-item-id="${CSS.escape(id)}"]`) : null;
}
function listScroller() {
  return wideInbox.matches ? listPane : document.scrollingElement;
}
function readInboxView() {
  try {
    return JSON.parse(sessionStorage.getItem(inboxViewKey));
  } catch (_) {
    return null;
  }
}
function saveInboxView() {
  if (state.unreadCount === null || pendingInboxView) return;
  const wide = wideInbox.matches;
  const detailOpen = workspace.dataset.detailOpen === 'true';
  const position = !wide && detailOpen ? {scroll: inboxScroll, offsets: []}
    : window.XunhubReadingPosition.capture($('item-list'), listScroller(), 'data-item-id');
  try {
    sessionStorage.setItem(inboxViewKey, JSON.stringify({
      filter: state.filter, search: state.search, selected: state.selected, detailOpen, returnItemId,
      wide, position, detailScroll: wide ? detailPane.scrollTop : document.scrollingElement.scrollTop,
    }));
  } catch (_) {
    // Navigation still works when browser storage is unavailable.
  }
}
let pendingInboxView = readInboxView();
function renderEmptyState(empty) {
  $('empty-state').hidden = !empty;
  if (!empty || (state.online && state.unreadCount === null)) return;
  const offline = !state.online && !state.items.length;
  const read = state.filter === 'read';
  const searching = Boolean(state.search.trim());
  const noUnread = !offline && !read && !searching && state.unreadCount === 0;
  const unreadTitle = state.unreadCount > 0 ? '当前列表没有显示未读消息' : '暂无未读消息';
  $('empty-title').textContent = offline ? '本地服务暂不可用' : searching ? '没有匹配的消息' : read ? '暂无已读消息' : unreadTitle;
  $('empty-copy').textContent = offline ? '请启动 XunHub，页面会自动尝试恢复。' : searching ? `试试其他关键词，或切换到${read ? '未读' : '已读'}。` : '';
  $('empty-check').hidden = !noUnread;
  $('empty-view-read').hidden = !noUnread || !state.items.some(item => item.is_read);
  $('demo-button').hidden = offline || searching || state.items.length > 0;
}
function renderItem(item, grouped) {
  const button = node('button', 'item');
  button.type = 'button';
  button.dataset.itemId = item.id;
  button.setAttribute('aria-controls', 'detail');
  if (item.id === state.selected) button.setAttribute('aria-current', 'true');
  button.classList.toggle('priority-immediate', grouped);

  const sentAt = item.message.original_timestamp || item.message.observed_at;
  const sent = node('time', 'item-date', dateText(sentAt));
  if (sentAt) sent.dateTime = sentAt;
  const main = node('div', 'item-main');
  const meta = badges(item, {showUrgency: !grouped});
  main.append(node('h2', '', item.title), meta);
  const foot = node('div', 'item-foot');
  if (item.deadline) {
    const deadline = node('time', 'due', dateText(item.deadline));
    deadline.dateTime = item.deadline;
    deadline.setAttribute('aria-label', `截止 ${dateText(item.deadline)}`);
    foot.append(deadline);
  } else {
    const unknown = node('span', 'no-deadline', '—');
    unknown.title = '暂无明确截止';
    foot.append(unknown);
  }
  button.append(sent, main, foot);
  button.addEventListener('click', () => selectItem(item.id));
  return button;
}
function setSelection(id) {
  if (state.selected === id) return;
  itemButton(state.selected)?.removeAttribute('aria-current');
  state.selected = id;
  itemButton(id)?.setAttribute('aria-current', 'true');
  detailPane.scrollTop = 0;
}
function resetReader(id = null) {
  ++relatedRequest;
  ++traceRequest;
  tracePending = null;
  setSelection(id);
  state.remoteItem = null;
  state.trace = null;
  state.traceError = null;
  if (workspace) workspace.dataset.detailOpen = 'false';
}
function renderList({useVisibleSelection = false} = {}) {
  if (useVisibleSelection) listPane.scrollTop = 0;
  const items = visibleItems();
  // A desktop reader can preview the first filtered row without marking it read.
  // An explicitly opened deep link remains readable across background refreshes.
  if (wideInbox.matches && (useVisibleSelection || workspace?.dataset.detailOpen !== 'true')
      && !items.some(item => item.id === state.selected)) {
    const next = items[0]?.id ?? null;
    if (next !== state.selected) {
      resetReader(next);
      renderDetail();
      if (next) void refreshTrace();
    }
  }
  renderEmptyState(items.length === 0);
  const signature = JSON.stringify(items);
  if (signature === rendered.list) return;
  rendered.list = signature;
  const fragment = document.createDocumentFragment();
  const urgent = items.filter(item => item.urgent_active);
  if (urgent.length) {
    const urgentIds = new Set(urgent.map(item => item.id));
    const others = items.filter(item => !urgentIds.has(item.id));
    for (const [title, entries] of [['需及时留意', urgent], ['其他事项', others]]) {
      if (!entries.length) continue;
      const group = node('div', entries === urgent ? 'item-group item-group--urgent' : 'item-group');
      group.append(node('h2', 'item-group-heading', title), ...entries.map(item => renderItem(item, urgentIds.has(item.id))));
      fragment.append(group);
    }
  } else {
    for (const item of items) fragment.append(renderItem(item, false));
  }
  const list = $('item-list');
  const focusId = list.contains(document.activeElement) ? document.activeElement.dataset.itemId : null;
  if (useVisibleSelection) {
    list.replaceChildren(fragment);
  } else {
    window.XunhubReadingPosition.replace(list, [fragment], listScroller(), 'data-item-id');
  }
  itemButton(focusId)?.focus({preventScroll: true});
}
function selectedItem() {
  return state.items.find(item => item.id === state.selected)
    || (state.remoteItem?.id === state.selected ? state.remoteItem : null);
}
function showReader() {
  if (workspace) workspace.dataset.detailOpen = 'true';
  if (wideInbox.matches) {
    detailPane.focus({preventScroll: true});
    return;
  }
  backButton?.focus({preventScroll: true});
  backButton?.scrollIntoView({block: 'nearest'});
}
function selectItem(itemId) {
  pendingInboxView = null;
  ++relatedRequest;
  if (workspace?.dataset.detailOpen !== 'true' || document.activeElement === itemButton(itemId)) {
    $('item-list').querySelector('.just-returned')?.classList.remove('just-returned');
    inboxScroll = window.scrollY;
    returnItemId = itemId;
  }
  if (state.remoteItem?.id !== itemId) state.remoteItem = null;
  setSelection(itemId);
  state.traceError = null;
  renderDetail();
  showReader();
  void refreshTrace();
}
function backToInbox() {
  pendingInboxView = null;
  resetReader();
  renderList();
  renderDetail();
  const row = itemButton(returnItemId);
  row?.classList.add('just-returned');
  (row || $('search')).focus({preventScroll: true});
  if (!wideInbox.matches) window.scrollTo({top: inboxScroll, behavior: 'instant'});
}
async function openRelated(itemId) {
  const request = ++relatedRequest;
  const from = state.selected;
  try {
    const existing = state.items.find(value => value.id === itemId);
    const target = existing || await api(curatedItem(itemId));
    if (request !== relatedRequest || state.selected !== from) return;
    if (!existing) state.remoteItem = target;
    const targetFilter = target.is_read ? 'read' : 'unread';
    const filterChanged = state.filter !== targetFilter;
    if (filterChanged) setFilter(targetFilter);
    const searchCleared = Boolean(state.search && !visibleItems().some(item => item.id === target.id));
    if (searchCleared) {
      state.search = '';
      $('search').value = '';
    }
    selectItem(itemId);
    if (filterChanged || searchCleared) renderList();
    itemButton(itemId)?.scrollIntoView({block: 'nearest'});
  } catch (error) {
    if (request === relatedRequest && state.selected === from) toast(error.status === 404 ? '这条事项当前未列入收件箱。' : '关联事项暂时无法读取，请稍后重试。');
  }
}
function notificationTarget() {
  const target = new URLSearchParams(location.hash.slice(1)).get('item') || new URLSearchParams(location.search).get('item');
  return target && target.length <= 200 && !/[\x00-\x1f]/.test(target) ? target : null;
}
async function openNotificationLink() {
  const target = notificationTarget();
  if (!state.inboxFresh || !target || target === openedNotification) return;
  openedNotification = target;
  await openRelated(target);
}
async function refreshTrace() {
  if (!state.inboxFresh) return;
  const item = selectedItem();
  if (!item) return;
  if (tracePending?.itemId === item.id) return;
  const request = ++traceRequest;
  tracePending = {itemId: item.id, request};
  try {
    const [trace, remote] = await Promise.allSettled([
      api(`/api/messages/${encodeURIComponent(item.message_id)}/trace`),
      state.remoteItem?.id === item.id ? api(curatedItem(item.id)) : null
    ]);
    if (request !== traceRequest || state.selected !== item.id) return;
    if (remote.status === 'rejected' && remote.reason.status === 404) {
      backToInbox();
      return;
    }
    if (remote.value) state.remoteItem = remote.value;
    state.traceError = trace.status === 'rejected' || remote.status === 'rejected' ? item.id : null;
    if (trace.status === 'fulfilled') state.trace = trace.value;
  } catch (_) {
    if (request !== traceRequest || state.selected !== item.id) return;
    state.traceError = item.id;
  } finally {
    if (tracePending?.request === request) tracePending = null;
  }
  renderDetail();
}
function tracePanel(item, expanded) {
  const panel = node('details', 'delivery-trace');
  panel.open = expanded;
  panel.append(node('summary', '', '接收与提醒记录'));
  const trace = state.trace?.message_id === item.message_id ? state.trace : null;
  if (state.traceError === item.id) panel.append(node('p', 'trace-note', trace ? '暂时无法更新，以下为上次读取的记录。' : '记录暂时无法读取，正在自动重试。'));
  if (!trace) {
    if (state.traceError !== item.id) panel.append(node('p', 'trace-note', '正在读取记录…'));
    return panel;
  }
  const rows = node('dl', 'trace-times');
  const row = (label, value) => rows.append(node('dt', '', label), node('dd', '', value));
  row('原消息', dateText(trace.original_at, true));
  row('本机收到', dateText(trace.observed_at, true));
  row('保存', dateText(trace.saved_at, true));
  const analysis = trace.analysis || {};
  row('整理', analysis.status === 'done' ? analysis.finished_at ? dateText(analysis.finished_at, true) : '已完成，未记录时间' : analysis.status === 'failed' ? '整理失败，可重新整理' : analysis.status === 'pending' ? '尚未整理完成' : '整理状态未知');
  if (trace.last_user_action_at) row('最近手动操作', dateText(trace.last_user_action_at, true));
  panel.append(rows);
  if (trace.historical_sample) panel.append(node('p', 'trace-note', '历史记录，不补弹自动提醒。'));
  const reminders = [...(trace.reminders || [])].sort((a, b) => new Date(b.due_at) - new Date(a.due_at));
  if (trace.reminders === null) panel.append(node('p', 'trace-note', '提醒记录暂时无法核对。'));
  else if (!reminders.length) panel.append(node('p', 'trace-note', '这条事项没有创建提醒；普通汇总不会自动弹窗。'));
  for (const reminder of reminders.slice(0, 5)) {
    const line = node('div', 'trace-reminder');
    line.append(node('p', '', `提醒计划 ${dateText(reminder.due_at, true)}${reminder.status === 'cancelled' ? ' · 已取消' : ''}`));
    if (reminder.suppression) {
      line.append(node('p', 'trace-note', reminder.suppression.reason === 'same_sender_same_source_short_repost' ? '同群同发送者短时重发，桌面提醒已折叠；原文仍保留。' : '存在桌面提醒折叠记录，具体原因待核对；原文仍保留。'));
      const representative = reminder.suppression.representative_item_id;
      if (representative) {
        const link = node('button', 'text-button', '查看代表通知');
        link.type = 'button'; link.addEventListener('click', () => {void openRelated(representative);}); line.append(link);
      }
    } else if (reminder.desktop_attempts === null) {
      line.append(node('p', 'trace-note', '桌面提交记录未知。'));
    } else {
      // The server merges legacy and current receipts by time. Ordinals are
      // local to each ledger and cannot order across the migration.
      const attempts = reminder.desktop_attempts || [];
      const latest = attempts[0];
      const label = !latest ? '尚无桌面提交记录。' : latest.status === 'submitted' ? `已提交桌面提醒 ${dateText(latest.submitted_at, true)}，是否看见待确认。` : latest.status === 'failed' ? reminder.status === 'cancelled' ? '曾提交失败，提醒现已取消。' : '提交失败，待重试或在收件箱核对。' : '曾尝试提交，结果未知，请在收件箱核对。';
      line.append(node('p', 'trace-note', label));
    }
    panel.append(line);
  }
  if (reminders.length > 5) panel.append(node('p', 'trace-note', '这里展示最近5次提醒计划。'));
  if (trace.reply_to) {
    panel.append(node('p', 'trace-note', `回复的原消息：${trace.reply_to.title || '原消息'}。关联不代表旧事项已取消。`));
    if (trace.reply_to.item_id) {
      const link = node('button', 'text-button', '查看回复的原事项');
      link.type = 'button'; link.addEventListener('click', () => {void openRelated(trace.reply_to.item_id);}); panel.append(link);
    }
  }
  return panel;
}
function appendAttachments(detail, item) {
  const {message} = item;
  const unavailable = new Set();
  const imageNames = new Set();
  let previewImages = false;
  let unknownParts = false;
  for (const attachment of message.attachments) {
    const title = attachment.name?.trim() || '';
    const type = attachmentTypes.get(attachment.kind);
    const name = title !== type && !attachmentPlaceholders.has(title) ? title : '';
    if (attachment.kind === 'image' && attachment.media && window.XunhubMedia) {
      previewImages = true;
      if (name) imageNames.add(name);
    } else if (attachment.status === 'card_only' && cardPreviews.has(name) && message.content.includes(`[${name}]`)) {
      continue; // Its title and preview are already in the message text.
    } else if (type || name) {
      unavailable.add([type, name].filter(Boolean).join(' · '));
    } else {
      unknownParts = true;
    }
  }
  if (previewImages) {
    if (imageNames.size) detail.append(node('p', 'detail-label', [...imageNames].join('、')));
    detail.append(window.XunhubMedia.blockFor(item.message_id, {platform: message.platform}));
  }
  if (!unavailable.size && !unknownParts) return previewImages;
  const labels = [...unavailable].join('、');
  const row = node('div', 'attachment', labels || (previewImages ? '还有其他内容无法显示' : '这条消息有部分内容无法显示'));
  const hint = labels && unknownParts ? '还有部分内容无法显示，请到原会话查看。'
    : labels ? '这里无法打开，请到原会话查看。' : '请到原会话查看。';
  row.append(node('small', '', hint));
  detail.append(row);
  return true;
}
function appendMessageNotes(detail, item, attachmentsExplained) {
  const notes = new Set();
  for (const note of item.uncertainties) {
    if (note === '规则识别的候选，请核对原文和适用人群') continue;
    if (incompleteMessageNotes.has(note)) {
      if (!attachmentsExplained) notes.add('这条消息的正文可能不完整，请到原会话核对。');
    } else if (note === '附件尚未解析，要求和截止时间可能藏在附件中') {
      if (!attachmentsExplained) notes.add('附件中的要求请到原会话核对。');
    } else if (note === '窗口局部截图经OCR识别，可能漏字或错字；发送者、日期和要求必须对照截图核对') {
      notes.add('截图识别可能有漏字或错字，请以截图为准。');
    } else {
      notes.add(note);
    }
  }
  if (notes.size) {
    const list = node('ul', 'uncertainties');
    list.append(...[...notes].map(note => node('li', '', note)));
    detail.append(list);
  }
}
function renderDetail() {
  const item = selectedItem();
  if (!item) {
    if (rendered.detail) detailContent.replaceChildren(...(detailPlaceholder ? [detailPlaceholder.cloneNode(true)] : []));
    rendered.detail = '';
    rendered.detailItemId = null;
    return;
  }
  const signature = JSON.stringify([item, state.trace?.message_id === item.message_id ? state.trace : null, state.traceError === item.id]);
  if (signature === rendered.detail) return;
  const previousTrace = detailContent.querySelector('.delivery-trace');
  const hadTraceFocus = rendered.detailItemId === item.id
    && document.activeElement === previousTrace?.querySelector('summary');
  rendered.detail = signature;
  rendered.detailItemId = item.id;
  const detail = document.createDocumentFragment();
  detail.append(badges(item), node('h2', '', item.title));
  const sender = item.message.sender;
  const senderLabel = sender && sender !== '未知发送人' ? `${sender}  ·  ` : '';
  detail.append(node('p', 'detail-source', `${senderLabel}原消息 ${item.message.original_timestamp ? dateText(item.message.original_timestamp) : '时间未知'}\n收到于 ${dateText(item.message.observed_at)}`));
  if (item.deadline) detail.append(node('div', 'detail-deadline', `识别到的截止时间：${dateText(item.deadline)}\n${item.deadline_note}`));
  if (item.message.content.trim()) {
    detail.append(node('p', 'detail-label', item.message.capture_method === 'wechat_ocr' ? '截图识别文字' : '消息原文'),
      node('blockquote', 'evidence', item.message.content));
  } else if (!item.message.attachments.length) {
    detail.append(node('p', 'detail-label', '这条消息没有可显示的正文，请到原会话查看。'));
  }
  if (/^[a-f0-9]{64}$/.test(item.message.evidence_id || '')) {
    const link = node('a', 'screenshot-evidence');
    link.href = `/api/evidence/${item.message.evidence_id}`;
    link.target = '_blank'; link.rel = 'noopener';
    const image = node('img');
    image.src = link.href; image.alt = '该次消息区截图，可对照识别文字'; image.loading = 'lazy';
    link.append(image, node('span', '', '查看当时截图'));
    detail.append(link);
  }
  const attachmentsExplained = appendAttachments(detail, item);
  appendMessageNotes(detail, item, attachmentsExplained);
  const actions = node('div', 'detail-actions');
  const button = node('button', item.is_read ? 'quiet' : 'primary', item.is_read ? '标为未读' : '标为已读');
  button.id = 'read-toggle';
  button.type = 'button';
  button.disabled = readWrite || !state.inboxFresh || !state.online;
  button.addEventListener('click', () => void markItemRead(item));
  actions.append(button);
  detail.append(actions, node('p', 'state-caption', item.is_read ? '已读' : '未读'));
  const trace = tracePanel(item, Boolean(previousTrace?.open));
  detail.append(trace);
  const scroll = detailPane.scrollTop;
  detailContent.replaceChildren(detail);
  detailPane.scrollTop = scroll;
  if (hadTraceFocus) trace.querySelector('summary').focus({preventScroll: true});
}
async function changeRead(request, apply) {
  if (readWrite || !state.inboxFresh || !state.online) return;
  readWrite = true;
  renderReadControls();
  try {
    if (inboxRead) await inboxRead;
    const result = await request();
    // A detail request already in flight may still contain the old read state.
    ++traceRequest;
    tracePending = null;
    apply(result);
    renderList();
    renderDetail();
    renderReadControls();
    await refresh({afterWrite: true});
  } catch (error) {
    toast(error.message);
  } finally {
    readWrite = false;
    renderReadControls();
  }
}
async function markItemRead(item) {
  const wasFocused = document.activeElement === $('read-toggle');
  await changeRead(() => api(`/api/items/${encodeURIComponent(item.id)}/read`, {read: !item.is_read}, 'PUT'), result => {
    const update = value => value?.id === result.id ? {...value, is_read: result.is_read} : value;
    state.items = state.items.map(update);
    state.remoteItem = update(state.remoteItem);
    state.unreadCount = Math.max(0, (state.unreadCount ?? 0) + Number(item.is_read) - Number(result.is_read));
    toast(result.is_read ? '已标为已读' : '已标为未读');
  });
  if (wasFocused && state.selected === item.id && document.activeElement === document.body) {
    $('read-toggle')?.focus({preventScroll: true});
  }
}
function publishSources() {
  document.dispatchEvent(new CustomEvent('xunhub:source-status', {
    detail: {sources: state.sources, collectors: state.collectors, delivery: state.delivery,
      stale: state.sourcesStale, deliveryStale: state.deliveryStale},
  }));
}
function renderSources() {
  publishSources();
  if (state.sourcesStale && !state.sources.length) {
    $('coverage-text').textContent = '暂时无法读取接收情况。';
    return;
  }
  const real = state.sources.filter(s => !['demo', 'manual'].includes(s.status) && s.monitoring_enabled !== false);
  const samples = real.filter(s => s.status === 'sample').length;
  $('coverage-text').textContent = real.length ? '可在消息来源查看接收情况。' : '在消息来源选择想关注的会话。';
  if (samples) $('coverage-text').textContent = `${samples} 个来源只有历史样本。`;
  const qqDatabaseActive = state.collectors.some(c => c.id === 'qq_database');
  const wechatDatabaseActive = state.collectors.some(c => c.id === 'wechat_background');
  const activeBackends = [qqDatabaseActive ? 'qq_database' : 'qq_background', wechatDatabaseActive ? 'wechat_background' : 'wechat_db_probe'];
  const backend = state.collectors.find(c => activeBackends.includes(c.id) &&
    (['disconnected', 'stopped', 'unknown'].includes(c.state) || (c.state === 'gap' && !c.id.startsWith('qq_'))));
  const interrupted = state.sources.find(x => ['recovering', 'unreadable', 'unknown', 'disconnected'].includes(x.collector_state));
  const coverage = interrupted || state.sources.find(x => x.platform !== 'qq' && x.collector_state === 'gap');
  const coverageDetail = interrupted?.collector_detail || backend?.detail || coverage?.collector_detail;
  if (coverageDetail) $('coverage-text').textContent = `${coverageDetail.replaceAll('监听', '关注')}。已保存的通知仍可查看。`;
}
function renderInboxFooter() {
  const failed = (state.processing?.failed || 0) + (state.processing?.pending || 0);
  $('retry-button').hidden = !state.online || !failed;
  if (!state.online) $('refresh-status').textContent = '等待恢复连接';
  else if (failed) $('refresh-status').textContent = `${failed} 条尚未整理完成`;
  else if (state.updatedAt) $('refresh-status').textContent = `已更新 ${dateText(state.updatedAt, true)}`;
  else if (state.unreadCount !== null) $('refresh-status').textContent = '正在更新通知…';
}
function restoreInboxSelection(view, itemId, remote = null) {
  pendingInboxView = null;
  if (!itemId) return;
  setSelection(itemId);
  state.remoteItem = remote;
  workspace.dataset.detailOpen = String(Boolean(view.detailOpen));
  returnItemId = view.returnItemId;
}
function renderInbox(inbox, restoredView) {
  state.items = inbox.items;
  state.unreadCount = inbox.unread_count ?? inbox.items.filter(item => !item.is_read).length;
  renderReadControls();
  if (state.selected && !selectedItem()) {
    if (workspace.dataset.detailOpen === 'true') backToInbox();
    else {
      resetReader();
      renderDetail();
    }
  }
  renderList();
  if (state.selected) {
    renderDetail();
    void refreshTrace();
  }
  if (restoredView?.wide === wideInbox.matches) {
    const detailOpen = workspace.dataset.detailOpen === 'true';
    if (!wideInbox.matches && detailOpen) {
      inboxScroll = restoredView.position?.scroll || 0;
      document.scrollingElement.scrollTop = restoredView.detailScroll || 0;
    } else {
      window.XunhubReadingPosition.restore($('item-list'), listScroller(), 'data-item-id', restoredView.position);
      if (detailOpen) detailPane.scrollTop = restoredView.detailScroll || 0;
    }
  }
}
async function showCachedInbox() {
  if (notificationTarget()) return;
  const inbox = await navigationCache?.read('inbox');
  if (!Array.isArray(inbox?.items) || inboxResponseReceived || notificationTarget()) return;
  const view = pendingInboxView;
  const local = inbox.items.find(item => item.id === view?.selected);
  if (local || !view?.detailOpen) restoreInboxSelection(view, local?.id);
  renderInbox(inbox, view);
  renderInboxFooter();
}
async function loadInboxStatus() {
  const healthRead = api('/api/health');
  const results = await Promise.allSettled([
    api('/api/sources'), healthRead,
    healthRead.then(health => health.delivery_status_url ? api('/api/delivery/status') : null),
  ]);
  const [sources, health, delivery] = results.map(result => result.value);
  state.sourcesStale = !Array.isArray(sources?.sources);
  if (!state.sourcesStale) {
    state.sources = sources.sources;
    state.collectors = sources.collectors || [];
  }
  if (delivery) state.delivery = delivery;
  state.deliveryStale = !health || Boolean(health.delivery_status_url && !delivery);
  if (health) state.processing = health.processing;
  renderSources();
  renderInboxFooter();
}
function refreshInboxStatus(afterWrite) {
  if (inboxStatusRead) {
    if (afterWrite) void inboxStatusRead.then(() => refreshInboxStatus(false));
    return;
  }
  inboxStatusRead = loadInboxStatus().finally(() => { inboxStatusRead = null; });
}
async function loadInbox() {
  const startedAt = performance.timeOrigin + performance.now();
  try {
    const inbox = await api(curatedInbox);
    inboxResponseReceived = true;
    navigationCache?.write('inbox', inbox, startedAt);
    const savedView = pendingInboxView;
    let restoredView = null;
    if (savedView && !notificationTarget()) {
      const id = savedView.selected;
      const local = inbox.items.some(item => item.id === id);
      const remote = !local && savedView.detailOpen && typeof id === 'string'
        ? await api(curatedItem(id)).catch(() => null) : null;
      if (pendingInboxView === savedView && !notificationTarget()) {
        restoredView = savedView;
        restoreInboxSelection(savedView, local || remote ? id : null, remote);
      }
    }
    pendingInboxView = null;
    state.inboxFresh = true;
    state.online = true;
    state.updatedAt = new Date();
    $('connection-error').hidden = true;
    renderInbox(inbox, restoredView);
    renderInboxFooter();
    void openNotificationLink();
  } catch (_) {
    state.online = false;
    renderReadControls();
    renderInboxFooter();
    $('connection-error').hidden = false;
    if (!state.items.length) renderList();
  }
}
function refresh({afterWrite = false} = {}) {
  if (readWrite && !afterWrite) return inboxRead;
  if (inboxRead) return afterWrite ? inboxRead.then(() => refresh({afterWrite: true})) : inboxRead;
  $('refresh-status').setAttribute('aria-busy', 'true');
  inboxRead = loadInbox().finally(() => {
    inboxRead = null;
    $('refresh-status').removeAttribute('aria-busy');
  });
  refreshInboxStatus(afterWrite);
  return inboxRead;
}
$('filters').addEventListener('click', event => {
  const button = event.target.closest('[data-filter]');
  if (!button) return;
  pendingInboxView = null;
  setFilter(button.dataset.filter);
  renderList({useVisibleSelection: true});
});
$('empty-view-read').addEventListener('click', () => {
  const tab = $('filters').querySelector('[data-filter="read"]');
  tab.focus({preventScroll: true});
  tab.click();
});
$('read-all-button').addEventListener('click', async event => {
  if (!state.unreadCount) return;
  const wasFocused = document.activeElement === event.currentTarget;
  await changeRead(() => api('/api/inbox/read-all', {}), ({marked}) => {
    state.items = state.items.map(item => item.is_read ? item : {...item, is_read: true});
    if (state.remoteItem) state.remoteItem = {...state.remoteItem, is_read: true};
    state.unreadCount = 0;
    toast(marked ? `已将 ${marked} 条消息标为已读` : '目前没有未读消息');
  });
  if (wasFocused && !state.unreadCount && document.activeElement === document.body) {
    $('filters').querySelector('.active').focus({preventScroll: true});
  }
});
backButton?.addEventListener('click', backToInbox);
$('search').addEventListener('input', event => {
  pendingInboxView = null;
  state.search = event.target.value;
  renderList({useVisibleSelection: true});
});
wideInbox.addEventListener('change', () => renderList());
$('import-button').addEventListener('click', () => $('import-dialog').showModal());
$('import-dialog').addEventListener('cancel', event => {
  if ($('save-import').disabled) event.preventDefault();
});
for (const id of ['close-import', 'cancel-import']) $(id).addEventListener('click', () => $('import-dialog').close());
$('refresh-status').addEventListener('click', () => {void refresh();});
document.addEventListener('xunhub:source-status-request', publishSources);
document.addEventListener('xunhub:refresh-sources', event => {void refresh({afterWrite: Boolean(event.detail?.afterWrite)});});
$('import-form').addEventListener('submit', async event => {
  event.preventDefault();
  const data = new FormData(event.target);
  const original = data.get('original_time');
  $('save-import').disabled = true; $('import-error').hidden = true;
  try {
    const result = await api('/api/messages', {platform: data.get('platform'), source_name: data.get('source_name'), content: data.get('content'), original_timestamp: original ? `${original}:00+08:00` : null});
    setFilter('unread');
    $('import-dialog').close(); event.target.reset();
    toast(result.processing_status === 'failed' ? '原消息已保存，分析需要重试' : result.item_id ? '已保存并整理，请核对原文' : '消息已保存，暂未识别到需要留意的要求');
    await refresh({afterWrite: true});
    if (result.item_id && state.items.some(item => item.id === result.item_id)) selectItem(result.item_id);
  } catch (error) {$('import-error').textContent = error.message; $('import-error').hidden = false;}
  finally {$('save-import').disabled = false;}
});
$('demo-button').addEventListener('click', async () => {
  $('demo-button').disabled = true;
  try {await api('/api/demo', {}); toast('已加入虚构示例，真实来源状态保持独立'); await refresh({afterWrite: true});}
  catch (error) {toast(error.message);}
  finally {$('demo-button').disabled = false;}
});
$('retry-button').addEventListener('click', async () => {
  $('retry-button').disabled = true;
  try {const result = await api('/api/retry', {}); toast(`本次重新整理了 ${result.processed} 条消息`); await refresh({afterWrite: true});}
  catch (error) {toast(error.message);}
  finally {$('retry-button').disabled = false;}
});
window.addEventListener('hashchange', () => {
  openedNotification = '';
  if (notificationTarget() && !state.inboxFresh) {
    resetReader();
    renderDetail();
  }
  void openNotificationLink();
});
window.addEventListener('pagehide', saveInboxView);
if (pendingInboxView) {
  if (pendingInboxView.filter === 'read') setFilter('read');
  if (typeof pendingInboxView.search === 'string') $('search').value = state.search = pendingInboxView.search;
}
refresh();
void showCachedInbox();
setInterval(() => {if (!document.hidden) void refresh();}, 10000);
document.addEventListener('visibilitychange', () => {if (!document.hidden) refresh();});
