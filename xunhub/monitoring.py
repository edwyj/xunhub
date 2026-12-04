"""Local conversation choices shared by the Web UI and Windows readers."""
from dataclasses import dataclass
import hashlib
import json
import re
import time


SCHEMA = '''
CREATE TABLE IF NOT EXISTS monitor_targets (
    platform TEXT NOT NULL, account_id TEXT NOT NULL, kind TEXT NOT NULL,
    target_id TEXT NOT NULL, name TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 0,
    revision INTEGER NOT NULL DEFAULT 0, selected_at REAL,
    PRIMARY KEY (platform, account_id, kind, target_id)
);
'''


class MonitorConflict(ValueError):
    pass


@dataclass(frozen=True, repr=False)
class MonitorTarget:
    platform: str
    account_id: str
    kind: str
    target_id: str
    name: str
    enabled: bool
    revision: int
    selected_at: float | None

    @property
    def source_id(self):
        if self.platform == 'qq':
            return (f'qq:{self.target_id}' if self.kind == 'group'
                    else f'qq:direct:{self.account_id}:{self.target_id}')
        identity = json.dumps([self.account_id, self.target_id], ensure_ascii=False, separators=(',', ':'))
        return 'wechat-db:' + hashlib.sha256(identity.encode()).hexdigest()

    def for_ui(self):
        return dict(platform=self.platform, kind=self.kind, target_id=self.target_id,
                    name=self.name, enabled=self.enabled, revision=self.revision)


def _validate_identity(platform, account_id, kind, target_id):
    valid = False
    if kind not in ('group', 'direct'):
        raise ValueError('请选择群聊或私聊')
    if platform == 'qq':
        valid = (re.fullmatch(r'[1-9][0-9]{0,18}', target_id) is not None
                 and int(target_id) < 2 ** 63 and (kind == 'group' or target_id != account_id))
    elif platform == 'wechat':
        valid = (re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.@-]{0,127}', target_id) is not None
                 and target_id.casefold().endswith('@chatroom') == (kind == 'group'))
    if not valid:
        raise ValueError('会话标识无效，请填写对应的群号或联系人标识')


def _name(value):
    if value and (clean := ' '.join(value.split())) and not re.search(r'[\x00-\x1f\x7f]', clean):
        return clean[:120]
    raise ValueError('请填写会话名称')


def _target(row):
    return MonitorTarget(row['platform'], row['account_id'], row['kind'], row['target_id'],
                         row['name'], bool(row['enabled']), row['revision'], row['selected_at'])


def wechat_group_accounts(db):
    return {target.source_id: target.account_id for target in map(_target, db.execute(
        "SELECT * FROM monitor_targets WHERE platform='wechat' AND kind='group'"))}


class MonitorRegistry:
    def __init__(self, store):
        self.store = store

    def _register(self, platform, account_id, targets, *, enabled):
        rows = []
        for kind, target_id, name in targets:
            try:
                # The existing WeChat binding loader already validated its IDs.
                # Preserve those bindings even if they predate stricter manual entry.
                if not enabled or platform != 'wechat':
                    _validate_identity(platform, account_id, kind, target_id)
                name = _name(name)
            except ValueError:
                if enabled:
                    raise
                continue
            rows.append((platform, account_id, kind, target_id, name, int(enabled)))
        if rows:
            conflict = 'ON CONFLICT DO NOTHING'
            if not enabled and platform == 'qq':
                conflict = '''ON CONFLICT DO UPDATE SET name=excluded.name
                              WHERE monitor_targets.name = (CASE excluded.kind WHEN 'group'
                                  THEN 'QQ群 ' ELSE 'QQ私聊 ' END) || excluded.target_id
                                AND monitor_targets.name <> excluded.name'''
            with self.store.connection() as db:
                db.executemany('''INSERT INTO monitor_targets(platform,account_id,kind,target_id,name,enabled)
                                  VALUES(?,?,?,?,?,?) ''' + conflict, rows)

    def seed(self, platform, account_id, targets):
        self._register(platform, account_id, targets, enabled=True)

    def discover(self, platform, account_id, targets):
        self._register(platform, account_id, targets, enabled=False)

    def list(self, platform, account_id, *, active_only=False):
        with self.store.connection() as db:
            rows = db.execute('''SELECT * FROM monitor_targets WHERE platform=? AND account_id=?
                                 AND (?=0 OR enabled=1)
                                 ORDER BY enabled DESC, name COLLATE NOCASE, kind, target_id''',
                              (platform, account_id, int(active_only)))
            return tuple(_target(row) for row in rows)

    def active(self, platform, account_id):
        return self.list(platform, account_id, active_only=True)

    def configure(self, platform, account_id, kind, target_id, enabled, *, name=None, revision=None):
        key = (platform, account_id, kind, target_id)
        with self.store.connection() as db:
            db.execute('BEGIN IMMEDIATE')
            current = db.execute('''SELECT * FROM monitor_targets
                                    WHERE platform=? AND account_id=? AND kind=? AND target_id=?''', key).fetchone()
            if revision is not None and (current is None or revision != current['revision']):
                raise MonitorConflict('关注设置已变化，请重新加载')
            if current is None:
                _validate_identity(platform, account_id, kind, target_id)
                if not enabled:
                    raise MonitorConflict('找不到这个会话，请重新加载')
                db.execute('''INSERT INTO monitor_targets
                              (platform,account_id,kind,target_id,name,enabled,revision,selected_at)
                              VALUES(?,?,?,?,?,1,1,?)''', (*key, _name(name), time.time()))
            elif enabled != bool(current['enabled']):
                label = _name(name) if enabled and name is not None else current['name']
                db.execute('''UPDATE monitor_targets SET enabled=?, revision=revision+1, selected_at=?, name=?
                              WHERE platform=? AND account_id=? AND kind=? AND target_id=?''',
                           (int(enabled), time.time() if enabled else None, label, *key))


def monitor_rejection(db, monitor, event):
    if event.platform != monitor.platform or event.source_id != monitor.source_id:
        return 'monitor_changed'
    current = db.execute('''SELECT enabled,revision,selected_at FROM monitor_targets
                            WHERE platform=? AND account_id=? AND kind=? AND target_id=?''',
                         (monitor.platform, monitor.account_id, monitor.kind, monitor.target_id)).fetchone()
    if current is None or not current['enabled'] or current['revision'] != monitor.revision:
        return 'monitor_changed'
    selected_at = current['selected_at']
    if selected_at is not None and (event.original_timestamp is None
                                    or event.original_timestamp.timestamp() <= selected_at):
        return 'before_selection'
    return None
