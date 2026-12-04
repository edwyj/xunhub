"""Runtime overrides for the local model, stored beside the message database.

``config/local.json`` stays the default source; this store only records what
the user changed in the settings panel. Deleting a row restores the file value.
"""
import json
from datetime import datetime, timezone
from threading import Lock

SCHEMA = '''
CREATE TABLE IF NOT EXISTS app_settings (
    key TEXT PRIMARY KEY,
    value_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
'''

KEYS = ('model_enabled', 'threads', 'idle_seconds', 'urgent_mode',
        'battery_policy', 'refresh_hours')
THREADS_RANGE = (1, 16)
IDLE_RANGE = (5, 120)
URGENT_MODES = ('off', 'observe', 'notify')
BATTERY_POLICIES = ('defer_scheduled', 'keep_running')
REFRESH_RANGE = (1, 24)

PRESETS = {
    'standard': dict(model_enabled=True, threads=6, idle_seconds=60, urgent_mode='notify',
                     battery_policy='keep_running', refresh_hours=5),
    'saver': dict(model_enabled=True, threads=4, idle_seconds=15, urgent_mode='off',
                  battery_policy='defer_scheduled', refresh_hours=5),
    'off': dict(model_enabled=False),
}


class SettingsError(ValueError):
    """A validation or state failure with a stable machine-readable code."""

    def __init__(self, code, field=None):
        self.code = code
        self.field = field
        super().__init__(code)


def _validate(key, value):
    if key == 'model_enabled':
        if type(value) is not bool:
            raise SettingsError('invalid_value', key)
        return value
    if key == 'threads':
        if type(value) is not int or not THREADS_RANGE[0] <= value <= THREADS_RANGE[1]:
            raise SettingsError('invalid_value', key)
        return value
    if key == 'idle_seconds':
        if type(value) is not int or not IDLE_RANGE[0] <= value <= IDLE_RANGE[1]:
            raise SettingsError('invalid_value', key)
        return value
    if key == 'urgent_mode':
        if value not in URGENT_MODES:
            raise SettingsError('invalid_value', key)
        return value
    if key == 'battery_policy':
        if value not in BATTERY_POLICIES:
            raise SettingsError('invalid_value', key)
        return value
    if key == 'refresh_hours':
        if type(value) is not int or not REFRESH_RANGE[0] <= value <= REFRESH_RANGE[1]:
            raise SettingsError('invalid_value', key)
        return value
    raise SettingsError('unknown_key', key)


def resolve(base, overrides):
    """Merge file defaults with stored overrides into the four runtime values."""
    values = dict(model_enabled=bool(base.enabled), threads=int(base.threads),
                  idle_seconds=int(base.idle_seconds), urgent_mode=str(base.urgent_mode),
                  battery_policy=str(getattr(base, 'battery_policy', 'keep_running')),
                  refresh_hours=int(getattr(base, 'refresh_hours', 5)))
    for key in KEYS:
        if key in overrides:
            values[key] = _validate(key, overrides[key])
    return values


class ModelSettingsStore:
    def __init__(self, store):
        self.store = store
        with store.connection() as db:
            db.executescript(SCHEMA)

    def load(self):
        with self.store.connection() as db:
            rows = db.execute('SELECT key, value_json FROM app_settings').fetchall()
        values = {}
        for row in rows:
            if row['key'] not in KEYS:
                continue
            try:
                value = json.loads(row['value_json'])
                values[row['key']] = _validate(row['key'], value)
            except (TypeError, ValueError, SettingsError):
                continue
        return values

    def save(self, changes):
        if not isinstance(changes, dict) or not changes:
            raise SettingsError('invalid_changes')
        cleaned = {key: _validate(key, value) for key, value in changes.items()}
        stamp = datetime.now(timezone.utc).isoformat()
        with self.store.connection() as db:
            for key, value in cleaned.items():
                db.execute('''INSERT INTO app_settings(key, value_json, updated_at) VALUES(?,?,?)
                              ON CONFLICT(key) DO UPDATE SET
                                  value_json=excluded.value_json, updated_at=excluded.updated_at''',
                           (key, json.dumps(value), stamp))
        return self.load()

    def reset(self, keys):
        if not isinstance(keys, (list, tuple)) or not keys:
            raise SettingsError('invalid_changes')
        for key in keys:
            if key not in KEYS:
                raise SettingsError('unknown_key', key)
        with self.store.connection() as db:
            db.executemany('DELETE FROM app_settings WHERE key=?', [(key,) for key in keys])
        return self.load()

    def sources(self):
        stored = self.load()
        return {key: 'database' if key in stored else 'config' for key in KEYS}


class ModelController:
    """Owns the live model state: transport attachment, worker switches, urgent judge."""

    def __init__(self, digest, worker, base, store, *, transport_factory, urgent_factory,
                 configured=True):
        self.digest, self.worker, self.base = digest, worker, base
        self.store = store
        self._transport_factory = transport_factory
        self._urgent_factory = urgent_factory
        self._configured = bool(configured)
        self._changes = Lock()

    def settings(self):
        return resolve(self.base, self.store.load())

    def state(self):
        current = self.settings()
        transport = self.digest.transport
        return dict(current,
                    configured=self._configured,
                    loaded=getattr(transport, '_process', None) is not None,
                    sources=self.store.sources(),
                    stats=getattr(self.worker, 'stats', {}))

    def apply_preset(self, name):
        if not isinstance(name, str) or name not in PRESETS:
            raise SettingsError('unknown_preset')
        return self.apply(dict(PRESETS[name]))

    def apply(self, changes):
        if not isinstance(changes, dict) or not changes:
            raise SettingsError('invalid_changes')
        cleaned = {key: _validate(key, value) for key, value in changes.items()}
        with self._changes:
            target = {**self.settings(), **cleaned}
            self._apply_runtime(target)
            self.store.save(cleaned)
            return self.state()

    def reconcile(self):
        """Apply stored overrides to the live runtime (called once at startup)."""
        with self._changes:
            self._apply_runtime(self.settings())
            return self.state()

    def _apply_runtime(self, target):
        if not target['model_enabled']:
            self._disable()
            return
        if not self._configured:
            raise SettingsError('not_configured')
        if self.digest.transport is None:
            self.digest.transport = self._transport_factory()
        transport = self.digest.transport
        changed = {}
        if getattr(transport, 'threads', target['threads']) != target['threads']:
            changed['threads'] = target['threads']
        if getattr(transport, 'idle_seconds', target['idle_seconds']) != target['idle_seconds']:
            changed['idle_seconds'] = target['idle_seconds']
        if changed:
            transport.reconfigure(**changed)
        set_refresh = getattr(self.worker, 'set_refresh_hours', None)
        if set_refresh is not None and target['refresh_hours'] != getattr(self.worker, 'refresh_hours', None):
            set_refresh(target['refresh_hours'])
        set_battery = getattr(self.worker, 'set_battery_policy', None)
        if set_battery is not None:
            set_battery(target['battery_policy'])
        self.worker.set_enabled(True)
        self._set_urgent(target['urgent_mode'])
        start = getattr(self.worker, 'start', None)
        if start is not None:
            start()

    def _disable(self):
        self.worker.set_enabled(False)
        self.worker.set_urgent(None)
        transport, self.digest.transport = self.digest.transport, None
        close = getattr(transport, 'close', None)
        if close is not None:
            close()

    def reset(self, keys):
        if not isinstance(keys, (list, tuple)) or not keys:
            raise SettingsError('invalid_changes')
        for key in keys:
            if key not in KEYS:
                raise SettingsError('unknown_key', key)
        with self._changes:
            overrides = self.store.load()
            for key in keys:
                overrides.pop(key, None)
            self._apply_runtime(resolve(self.base, overrides))
            self.store.reset(keys)
            return self.state()

    def close(self):
        with self._changes:
            transport, self.digest.transport = self.digest.transport, None
            close = getattr(transport, 'close', None)
            if close is not None:
                close()

    def _set_urgent(self, mode):
        if not self.worker.enabled or mode == 'off':
            self.worker.set_urgent(None)
            return
        self.worker.set_urgent(self._urgent_factory(mode))
