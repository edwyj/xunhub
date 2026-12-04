(() => {
  'use strict';
  const storageKey = 'xunhub.navigation.session';
  const namePrefix = 'xunhub-navigation:';
  const pending = new Map();
  let requestId = 0;
  let connection;

  function connect() {
    if (connection !== undefined) return connection;
    connection = null;
    try {
      // An opener can copy sessionStorage, while the new window has its own name.
      if (window.name && !window.name.startsWith(namePrefix)) return null;
      let session = sessionStorage.getItem(storageKey);
      if (!session || window.name !== `${namePrefix}${session}`) {
        session = crypto.randomUUID();
        sessionStorage.setItem(storageKey, session);
        window.name = `${namePrefix}${session}`;
      }
      const worker = new SharedWorker('/static/navigation-cache-worker.js?v=1', {extendedLifetime: true});
      worker.addEventListener('error', () => {
        connection = null;
        for (const finish of pending.values()) finish(null);
      });
      worker.port.onmessage = ({data}) => {
        const finish = pending.get(data.id);
        if (!finish) return;
        let value = null;
        try { value = JSON.parse(data.snapshot); } catch (_) {}
        finish(value);
      };
      connection = {worker, session};
    } catch (_) {
      // A missing worker or unavailable tab storage only disables warm rendering.
    }
    return connection;
  }

  function read(key) {
    const tab = connect();
    if (!tab) return Promise.resolve(null);
    return new Promise(resolve => {
      const id = ++requestId;
      const timer = setTimeout(() => finish(null), 100);
      function finish(value) {
        clearTimeout(timer);
        pending.delete(id);
        resolve(value);
      }
      pending.set(id, finish);
      try {
        tab.worker.port.postMessage({type: 'read', session: tab.session, key, id});
      } catch (_) {
        finish(null);
      }
    });
  }

  function write(key, value, startedAt = performance.timeOrigin + performance.now()) {
    const tab = connect();
    if (!tab) return;
    try {
      const snapshot = JSON.stringify(value);
      if (!snapshot || snapshot.length > 1_000_000) return;
      tab.worker.port.postMessage({type: 'write', session: tab.session, key, snapshot, startedAt});
    } catch (_) {
      // The current page already has its fresh response.
    }
  }

  window.XunhubNavigationCache = {read, write};
})();
