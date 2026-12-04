'use strict';
const lifetime = 120_000;
const sessionLimit = 6;
const snapshotsPerSession = 4;
const sessions = new Map();
let expiryTimer;

function expire() {
  const now = Date.now();
  let nextExpiry = Infinity;
  for (const [session, snapshots] of sessions) {
    for (const [key, entry] of snapshots) {
      if (entry.expires <= now) snapshots.delete(key);
      else nextExpiry = Math.min(nextExpiry, entry.expires);
    }
    if (!snapshots.size) sessions.delete(session);
  }
  clearTimeout(expiryTimer);
  if (Number.isFinite(nextExpiry)) expiryTimer = setTimeout(expire, nextExpiry - now);
}

self.onconnect = ({ports: [port]}) => {
  port.onmessage = ({data}) => {
    if (!data || typeof data.session !== 'string' || !/^[a-f\d-]{36}$/.test(data.session)
      || typeof data.key !== 'string' || data.key.length > 100) return;
    const {session, key} = data;
    expire();
    const snapshots = sessions.get(session) ?? new Map();
    const entry = snapshots.get(key);
    if (data.type === 'read') {
      port.postMessage({id: data.id, snapshot: entry?.snapshot ?? null});
      return;
    }
    if (data.type !== 'write' || typeof data.snapshot !== 'string' || data.snapshot.length > 1_000_000
      || !Number.isFinite(data.startedAt) || (entry && data.startedAt < entry.startedAt)) return;
    snapshots.delete(key);
    snapshots.set(key, {snapshot: data.snapshot, startedAt: data.startedAt, expires: Date.now() + lifetime});
    if (snapshots.size > snapshotsPerSession) snapshots.delete(snapshots.keys().next().value);
    sessions.delete(session);
    sessions.set(session, snapshots);
    if (sessions.size > sessionLimit) sessions.delete(sessions.keys().next().value);
    expire();
  };
};
