'use strict';

(() => {
  if (!document.body.classList.contains('brief-page')) return;
  const element = id => document.getElementById(id);
  const stepCount = 5;
  const inboxPage = () => document.body.classList.contains('inbox-page');
  const digestPage = () => document.body.classList.contains('digest-page');
  const sources = () => window.XunHubSources;
  const sourcesOpen = () => Boolean(sources()?.isOpen());
  const sourceButton = () => element('monitor-button');

  const steps = [
    {
      title: '接入消息来源',
      body: () => sourcesOpen()
        ? '选择微信或 QQ，用「自动查找」接入已登录的账号。'
        : '点「消息来源」，把微信或 QQ 接入 XunHub。',
      target: () => sourcesOpen() ? element('source-account') : sourceButton(),
      inDialog: sourcesOpen,
      noOutline: true,
    },
    {
      title: '选择要接收的会话',
      body: () => sourcesOpen()
        ? '给需要的会话点「关注」，之后的提醒和摘要会参考它。'
        : '在「消息来源」里给需要的会话点「关注」。',
      target: () => sourcesOpen()
        ? (document.querySelector('#monitor-list .monitor-row button') ?? element('monitor-search'))
        : sourceButton(),
      inDialog: sourcesOpen,
      noOutline: true,
      leave: () => {
        if (sourcesOpen()) sources()?.close();
      },
    },
    {
      title: '打开收件箱',
      body: () => inboxPage()
        ? '点开一条通知，查看原文和已读操作；右上角可以导入一条消息。'
        : 'XunHub 会把值得处理的通知收进来。点顶部「收件箱」。',
      target: () => inboxPage()
        ? (document.querySelector('#item-list .item') ?? element('import-button'))
        : document.querySelector('.site-nav a[href="/inbox"] .nav-label'),
    },
    {
      title: '整理今日摘要',
      body: () => digestPage()
        ? '「整理摘要」会把新消息整理成重点；已有摘要点条目可看原文。'
        : '回到概览，看看今天的摘要。',
      target: () => digestPage()
        ? (element('digest-refresh') ?? element('digest-summary-title'))
        : document.querySelector('.site-nav a[href="/"] .nav-label'),
    },
    {
      title: '调整整理与提醒',
      body: '在这里开关本地摘要、调整设置；旁边的铃铛控制桌面提醒。',
      target: () => element('open-model-settings'),
    },
  ];

  let active = false;
  let current = 0;
  let resumeStep = 0;
  let writes = Promise.resolve();
  let layer = null;
  let bubble = null;
  let outline = null;
  let progressLabel = null;
  let titleLabel = null;
  let bodyLabel = null;
  let nextButton = null;
  let skipStepButton = null;
  let exitButton = null;
  let closeButton = null;
  let frame = 0;
  let resizeObserver = null;
  let observed = new Set();
  let reconcileTimer = 0;
  // Incremented whenever a guide run starts or ends. Delayed callbacks capture
  // it together with the step they were scheduled for, so a pause, replay or a
  // second click can never advance a step that is no longer current.
  let run = 0;

  function observe(items) {
    if (!window.ResizeObserver) return;
    if (!resizeObserver) resizeObserver = new ResizeObserver(() => schedule());
    const next = new Set(items.filter(Boolean));
    for (const item of observed) {
      if (!next.has(item)) resizeObserver.unobserve(item);
    }
    for (const item of next) {
      if (!observed.has(item)) resizeObserver.observe(item);
    }
    observed = next;
  }

  function stopObserving() {
    resizeObserver?.disconnect();
    observed = new Set();
    window.clearTimeout(reconcileTimer);
    reconcileTimer = 0;
  }

  function armReconcile() {
    const handle = window.setTimeout(reconcile, 250);
    handle?.unref?.();
    return handle;
  }

  function reconcile() {
    reconcileTimer = 0;
    if (!active) return;
    place();
    reconcileTimer = armReconcile();
  }

  function startReconcile() {
    if (!reconcileTimer) reconcileTimer = armReconcile();
  }

  function persist(status, step) {
    // Queue the request itself, not just its promise: two rapid writes must
    // reach the backend in the order they were made.
    const send = () => fetch('/api/ui-state', {
      method: 'PUT',
      cache: 'no-store',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({onboarding: {status, step}}),
      signal: AbortSignal.timeout(4000),
    }).catch(() => {});
    writes = writes.then(send).catch(() => {});
    return writes;
  }

  async function readState() {
    try {
      const response = await fetch('/api/ui-state', {cache: 'no-store', signal: AbortSignal.timeout(4000)});
      if (!response.ok) return null;
      return await response.json();
    } catch (_) {
      return null;
    }
  }

  function build() {
    if (layer) return;
    document.body.insertAdjacentHTML('beforeend', `
      <div class="guide-layer" id="xunhub-guide" hidden>
        <div class="guide-outline" id="guide-outline" aria-hidden="true" hidden></div>
        <section class="guide-bubble" id="guide-bubble" role="dialog" aria-modal="false" aria-labelledby="guide-title" tabindex="-1">
          <div class="guide-head">
            <span class="guide-progress" id="guide-progress"></span>
            <button type="button" class="guide-close" id="guide-close" aria-label="暂时关闭使用指引">×</button>
          </div>
          <h2 id="guide-title"></h2>
          <p id="guide-body"></p>
          <div class="guide-actions">
            <button type="button" class="text-button" id="guide-exit">跳过引导</button>
            <span class="guide-actions-end">
              <button type="button" class="quiet" id="guide-skip-step">跳过本步</button>
              <button type="button" class="primary" id="guide-next">下一步</button>
            </span>
          </div>
        </section>
      </div>`);
    layer = element('xunhub-guide');
    bubble = element('guide-bubble');
    outline = element('guide-outline');
    progressLabel = element('guide-progress');
    titleLabel = element('guide-title');
    bodyLabel = element('guide-body');
    nextButton = element('guide-next');
    skipStepButton = element('guide-skip-step');
    exitButton = element('guide-exit');
    closeButton = element('guide-close');
    nextButton.addEventListener('click', () => advance());
    skipStepButton.addEventListener('click', () => advance());
    exitButton.addEventListener('click', () => finish('skipped'));
    closeButton.addEventListener('click', () => pause());
    window.addEventListener('resize', schedule);
    window.addEventListener('scroll', schedule, true);
  }

  function targetBox() {
    const step = steps[current - 1];
    const target = step?.target?.();
    if (!target || !target.isConnected) return null;
    const rect = target.getBoundingClientRect();
    if (rect.width < 20 || rect.height < 10) return null;
    if (rect.bottom < 0 || rect.top > window.innerHeight) return null;
    return {target, rect};
  }

  function clamp(value, minimum, maximum) {
    return Math.max(minimum, Math.min(maximum, value));
  }

  function place() {
    frame = 0;
    if (!active || !bubble) return;
    const step = steps[current - 1];
    const container = step.inDialog?.() ? element('monitor-dialog') : document.body;
    if (container && layer.parentElement !== container) container.append(layer);

    const width = Math.min(304, window.innerWidth - 24);
    bubble.style.width = `${width}px`;
    const height = bubble.offsetHeight;
    const item = targetBox();
    let x;
    let y;
    if (item) {
      const {rect} = item;
      const drawOutline = !(step.inDialog?.() && step.noOutline);
      if (drawOutline) {
        outline.hidden = false;
        outline.style.left = `${rect.left - 5}px`;
        outline.style.top = `${rect.top - 5}px`;
        outline.style.width = `${rect.width + 10}px`;
        outline.style.height = `${rect.height + 10}px`;
      } else {
        outline.hidden = true;
      }
      const dialogBox = step.inDialog?.() ? element('monitor-dialog')?.getBoundingClientRect() : null;
      const targetY = clamp(rect.top, 12, Math.max(12, window.innerHeight - height - 12));
      const maxX = Math.max(12, window.innerWidth - width - 12);
      if (dialogBox) {
        const rightSpace = window.innerWidth - dialogBox.right - 12;
        const leftSpace = dialogBox.left - 12;
        const belowSpace = window.innerHeight - dialogBox.bottom - 12;
        if (rightSpace >= width) {
          x = dialogBox.right + 12;
          y = targetY;
        } else if (leftSpace >= width) {
          x = dialogBox.left - width - 12;
          y = targetY;
        } else if (belowSpace >= height) {
          x = clamp(dialogBox.left + 24, 12, maxX);
          y = dialogBox.bottom + 12;
        } else {
          const bottomY = Math.max(12, window.innerHeight - height - 12);
          const topGap = rect.top - 24;
          if (bottomY >= rect.bottom + 4) {
            y = bottomY;
          } else if (topGap >= height) {
            y = rect.top - 12 - height;
          } else {
            y = rect.top > window.innerHeight / 2 ? 12 : bottomY;
          }
          x = clamp(rect.left, 12, maxX);
        }
      } else if (rect.bottom + 12 + height <= window.innerHeight - 12) {
        y = rect.bottom + 12;
        x = clamp(rect.left, 12, maxX);
      } else if (rect.top - 12 - height >= 12) {
        y = rect.top - 12 - height;
        x = clamp(rect.left, 12, maxX);
      } else {
        y = targetY;
        x = clamp(rect.left, 12, maxX);
      }
    } else {
      outline.hidden = true;
      const anchor = step.inDialog?.() ? element('monitor-dialog')?.getBoundingClientRect() : null;
      if (anchor) {
        x = clamp(anchor.left + 24, 12, Math.max(12, window.innerWidth - width - 12));
        y = clamp(anchor.top + 64, 12, Math.max(12, window.innerHeight - height - 12));
      } else {
        x = clamp((window.innerWidth - width) / 2, 12, Math.max(12, window.innerWidth - width - 12));
        y = clamp(96, 12, Math.max(12, window.innerHeight - height - 12));
      }
    }
    bubble.style.left = `${x}px`;
    bubble.style.top = `${y}px`;
    observe([
      item?.target,
      step.inDialog?.() ? element('monitor-dialog') : null,
    ]);
  }

  function schedule() {
    if (!active || frame) return;
    frame = window.requestAnimationFrame(place);
  }

  function render() {
    if (!active) return;
    build();
    const step = steps[current - 1];
    if (!step) {
      finish('done');
      return;
    }
    layer.hidden = false;
    progressLabel.textContent = `${current} / ${stepCount}`;
    titleLabel.textContent = step.title;
    bodyLabel.textContent = typeof step.body === 'function' ? step.body() : step.body;
    nextButton.textContent = current === stepCount ? '完成' : '下一步';
    skipStepButton.hidden = current === stepCount;
    place();
    bubble.focus({preventScroll: true});
    startReconcile();
  }

  function advanceAfter(delay, step) {
    const token = run;
    window.setTimeout(() => {
      if (active && run === token && current === step) advance();
    }, delay);
  }

  function advance() {
    if (!active) return;
    if (current >= stepCount) {
      finish('done');
      return;
    }
    steps[current - 1]?.leave?.();
    current += 1;
    persist('pending', current);
    render();
  }

  function start(step = 1) {
    build();
    run += 1;
    active = true;
    current = Math.min(stepCount, Math.max(1, Number(step) || 1));
    resumeStep = current;
    layer.hidden = false;
    persist('pending', current);
    render();
    document.dispatchEvent(new CustomEvent('xunhub:guide-start', {detail: {step: current}}));
  }

  function pause() {
    if (!active) return;
    run += 1;
    resumeStep = current;
    persist('paused', current);
    active = false;
    stopObserving();
    if (layer) layer.hidden = true;
    outline.hidden = true;
    document.dispatchEvent(new CustomEvent('xunhub:guide-pause', {detail: {step: current}}));
  }

  function finish(status) {
    if (!active && status !== 'done') return;
    run += 1;
    persist(status, current);
    resumeStep = 0;
    active = false;
    stopObserving();
    if (layer) layer.hidden = true;
    if (outline) outline.hidden = true;
    document.dispatchEvent(new CustomEvent('xunhub:guide-finish', {detail: {status, step: current}}));
  }

  element('open-guide')?.addEventListener('click', () => start(resumeStep || 1));
  document.addEventListener('xunhub:sources-opened', () => {
    if (active && current <= 2) render();
  });
  document.addEventListener('xunhub:sources-closed', () => {
    if (active && current <= 2) render();
  });
  document.addEventListener('xunhub:sources-saved', () => {
    if (active && current === 1) advance();
  });
  document.addEventListener('xunhub:sources-skipped', () => {
    if (active && current === 1) advance();
  });
  document.addEventListener('xunhub:sources-followed', event => {
    if (active && current === 2 && event.detail?.enabled) advanceAfter(350, 2);
  });
  document.addEventListener('click', event => {
    if (!active) return;
    if (current === 3 && event.target.closest?.('#item-list .item')) {
      advanceAfter(450, 3);
    } else if (current === 4 && event.target.closest?.('#digest-refresh')) {
      advanceAfter(450, 4);
    }
  }, true);
  document.addEventListener('keydown', event => {
    if (!active || event.key !== 'Escape') return;
    event.preventDefault();
    event.stopPropagation();
    pause();
  }, true);

  void (async () => {
    const state = await readState();
    const onboarding = state?.onboarding;
    if (onboarding?.status === 'paused') {
      // A manual close stays closed on every page; 「使用指引」 resumes here.
      resumeStep = Math.min(stepCount, Math.max(1, Number(onboarding.step) || 1));
      return;
    }
    if (onboarding?.status !== 'pending') return;
    start(onboarding.step || 1);
  })();
})();
