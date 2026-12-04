'use strict';

(function (global) {
  const READY = new Set(['ready', 'preview_only', 'thumb_only']);
  const CHAT = {qq: 'QQ 原会话', wechat: '微信原会话'};

  function node(tag, className, text) {
    const element = document.createElement(tag);
    if (className) element.className = className;
    if (text !== undefined) element.textContent = text;
    return element;
  }

  async function getJson(url, options) {
    const response = await fetch(url, options);
    if (!response.ok) throw new Error('media_request_failed');
    return response.json();
  }

  function blockFor(messageId, {platform, details} = {}) {
    const block = node('div', 'media-evidence');
    block.dataset.state = 'loading';
    const title = node('p', 'detail-label', '消息里的图片');
    const chat = CHAT[platform] || '原会话';
    const base = `/api/messages/${encodeURIComponent(messageId)}/media`;

    async function refresh() {
      try {
        const payload = await getJson(base);
        render(payload.media || []);
        block.dataset.state = 'ready';
      } catch (_) {
        block.replaceChildren(title, node('p', 'media-note', `暂时无法加载图片，请到${chat}查看。`));
        block.dataset.state = 'error';
      }
    }

    async function retry(item, button) {
      button.disabled = true;
      try {
        await getJson(`${base}/${item.index}/ocr`, { method: 'POST' });
      } catch (_) { /* fall through to refresh */ }
      await refresh();
    }

    function render(items) {
      if (!items.length) {
        block.replaceChildren(title, node('p', 'media-note', `这里无法显示图片，请到${chat}查看。`));
        return;
      }
      const unavailable = new Set();
      const note = node('p', 'media-note');
      note.setAttribute('role', 'status');
      function updateNote() {
        const count = unavailable.size;
        note.hidden = !count;
        note.textContent = count ? `${count} 张图片无法在 XunHub 中显示，请到${chat}查看。` : '';
      }
      const figures = items.flatMap((item, position) => {
        const available = READY.has(item.status);
        const extracted = item.ocr === 'ready' && item.text;
        const retryable = available && ['none', 'failed', 'key_unavailable'].includes(item.ocr);
        if (!available) unavailable.add(position);
        if (!available && !extracted && !retryable) return [];
        const figure = node('figure', 'media-item');
        figure.dataset.tier = item.tier || '';
        const number = items.length > 1 ? `第 ${position + 1} 张` : '';
        const tier = item.status === 'thumb_only' ? '缩略图' : item.status === 'preview_only' ? '预览图' : '';
        if (number || tier) figure.append(node('figcaption', 'media-caption', [number, tier].filter(Boolean).join(' · ')));
        if (available) {
          const image = node('img', 'media-image');
          image.alt = number ? `消息里的${number}图片` : '消息里的图片';
          image.loading = 'lazy';
          image.addEventListener('error', () => {
            image.remove();
            unavailable.add(position);
            updateNote();
            if (!extracted && !retryable) figure.remove();
          });
          image.src = `${base}/${item.index}`;
          figure.append(image);
        }
        if (extracted) {
          const quote = node('div', 'media-ocr');
          quote.append(node('span', 'media-ocr-label', available ? '图中文字（识别结果，可能有误）'
            : '此前识别的图中文字（可能有误）'),
            node('p', 'media-ocr-text', item.text));
          figure.append(quote);
        }
        if (available && item.ocr === 'ready' && !extracted) {
          figure.append(node('p', 'media-note', '未识别到文字。'));
        }
        if (retryable) {
          const label = item.ocr === 'none' ? '读取图片文字' : '重新识别文字';
          const button = node('button', 'text-button', label);
          button.type = 'button';
          button.addEventListener('click', () => { void retry(item, button); });
          figure.append(button);
        }
        return [figure];
      });
      updateNote();
      block.replaceChildren(title, ...figures, note);
    }

    if (details && !details.open) {
      function onOpen() {
        if (!details.open) return;
        details.removeEventListener('toggle', onOpen);
        void refresh();
      }
      details.addEventListener('toggle', onOpen);
    } else {
      void refresh();
    }
    return block;
  }

  global.XunhubMedia = { blockFor };
})(window);
