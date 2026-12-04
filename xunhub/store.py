import json
import re
import sqlite3
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from .inbox_curation import inbox_supported
from .models import IncomingEvent
from .monitoring import wechat_group_accounts
from .message_display import event_display, presentation_candidate
from .wechat_display import readable_wechat_text, stored_sender_prefix, without_sender_prefix
from .wechat_contacts import SENDER_NAME_RANKS
from .notice_validity import (
    LOCAL_DATABASE_METHODS, automatic_reminder_current, native_catchup, wechat_automatic_text,
)


_CURATED_ITEM = """i.status!='withdrawn' AND m.processing_status='done'
    AND CASE WHEN json_valid(i.candidate_json) THEN json_type(i.candidate_json)='object' ELSE 0 END
    AND xunhub_inbox_supported(m.event_json)=1"""
_INBOX_READ = "COALESCE(i.inbox_read, i.status IN ('acknowledged','done','dismissed'))"


def now_iso():
    return datetime.now(timezone.utc).isoformat()


def observation_evidence(payload):
    """Ignore collection time/classification when comparing retained evidence."""
    value = {key: field for key, field in payload.items() if key != 'observed_at'}
    value['raw'] = {key: field for key, field in payload.get('raw', {}).items()
                    if key != 'historical_sample'}
    return value


class Store:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connection() as db:
            db.executescript('''
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS sources (
                    id TEXT PRIMARY KEY, name TEXT NOT NULL, platform TEXT NOT NULL,
                    method TEXT NOT NULL, last_received_at TEXT NOT NULL,
                    coverage TEXT NOT NULL DEFAULT 'unknown');
                CREATE TABLE IF NOT EXISTS messages (
                    id TEXT PRIMARY KEY, source_id TEXT NOT NULL, external_id TEXT,
                    event_json TEXT NOT NULL, processing_status TEXT NOT NULL DEFAULT 'pending',
                    processing_error TEXT, created_at TEXT NOT NULL,
                    UNIQUE(source_id, external_id));
                CREATE TABLE IF NOT EXISTS items (
                    id TEXT PRIMARY KEY, message_id TEXT NOT NULL UNIQUE REFERENCES messages(id),
                    candidate_json TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'new',
                    snoozed_until TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS reminders (
                    id TEXT PRIMARY KEY, item_id TEXT NOT NULL REFERENCES items(id),
                    due_at TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending',
                    created_at TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS idx_reminders_due ON reminders(status,due_at);
                CREATE TABLE IF NOT EXISTS observations (
                    id TEXT PRIMARY KEY, message_id TEXT NOT NULL REFERENCES messages(id),
                    event_json TEXT NOT NULL, created_at TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS idx_observations_message ON observations(message_id,created_at);
                CREATE TABLE IF NOT EXISTS collectors (
                    id TEXT PRIMARY KEY, state TEXT NOT NULL, detail TEXT NOT NULL,
                    updated_at TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS qq_history_windows (
                    account TEXT NOT NULL, group_id TEXT NOT NULL, ids_json TEXT NOT NULL,
                    gap INTEGER NOT NULL DEFAULT 0, updated_at TEXT NOT NULL,
                    baseline_time INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY(account,group_id));
                CREATE TABLE IF NOT EXISTS item_history (
                    id TEXT PRIMARY KEY, item_id TEXT NOT NULL REFERENCES items(id),
                    previous_state TEXT NOT NULL, reason TEXT NOT NULL, created_at TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS qq_database_checkpoints (
                    account TEXT NOT NULL, group_id TEXT NOT NULL, state_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL, PRIMARY KEY(account,group_id));
            ''')
            from .monitoring import SCHEMA as monitoring_schema
            db.executescript(monitoring_schema)
            db.execute('BEGIN IMMEDIATE')
            message_columns = {row['name'] for row in db.execute('PRAGMA table_info(messages)')}
            if 'analysis_finished_at' not in message_columns:
                db.execute('ALTER TABLE messages ADD COLUMN analysis_finished_at TEXT')
            item_columns = {row['name'] for row in db.execute('PRAGMA table_info(items)')}
            if 'inbox_read' not in item_columns:
                db.execute('ALTER TABLE items ADD COLUMN inbox_read INTEGER CHECK(inbox_read IN (0,1))')
            columns = {row['name'] for row in db.execute('PRAGMA table_info(qq_history_windows)')}
            if 'baseline_time' not in columns:
                db.execute('ALTER TABLE qq_history_windows ADD COLUMN baseline_time INTEGER NOT NULL DEFAULT 0')

    @contextmanager
    def connection(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        db.create_function('xunhub_reminder_current', 3, automatic_reminder_current)
        db.execute('PRAGMA foreign_keys=ON')
        try:
            with db:
                yield db
        finally:
            db.close()

    def save_event(self, event, *, monitor=None):
        message_id = uuid.uuid4().hex
        payload = event.model_dump_json()
        with self.connection() as db:
            db.execute('BEGIN IMMEDIATE')
            if monitor is not None:
                from .monitoring import monitor_rejection
                if rejection := monitor_rejection(db, monitor, event):
                    return None, rejection
            existing = db.execute('SELECT * FROM messages WHERE source_id=? AND external_id=?',
                                  (event.source_id, event.message_id)).fetchone() if event.message_id else None
            if existing:
                previous = json.loads(existing['event_json'])
                previous_raw = previous.get('raw', {})
                ranks = {'unknown': 0, 'notification_only': 1, 'partial': 2, 'full': 3}
                native_wechat = (previous['capture_method'] == event.capture_method == 'wechat_db'
                                 and previous['platform'] == event.platform == 'wechat')
                card_upgrade = (
                    native_wechat
                    and ranks[event.completeness] >= ranks[previous['completeness']]
                    and all(type(kind) is int and kind >= 0 and kind & 0xffffffff == 49
                            for kind in (previous_raw.get('local_type'), event.raw.get('local_type')))
                    and not wechat_automatic_text(previous_raw)
                    and wechat_automatic_text(event.raw)
                )
                if card_upgrade and previous_raw.get('historical_sample') is True:
                    # HubService analyzes this same object after save_event, so
                    # preserve history in both the retained and analyzed event.
                    event.raw = {**event.raw, 'historical_sample': True}
                    payload = event.model_dump_json()
                latest = db.execute('SELECT event_json FROM observations WHERE message_id=? '
                                    'ORDER BY created_at DESC,rowid DESC LIMIT 1', (existing['id'],)).fetchone()
                incoming = json.loads(payload)
                upgrade = ranks[event.completeness] > ranks[previous['completeness']] or card_upgrade
                if (native_wechat and event.original_timestamp is not None
                        and previous.get('original_timestamp') == incoming['original_timestamp']):
                    actor, previous_actor = (raw.get('platform_actor_id') for raw in (event.raw, previous_raw))
                    source, previous_source = (raw.get('sender_name_source') for raw in (event.raw, previous_raw))
                    rank, previous_rank = (SENDER_NAME_RANKS.get(value, 0) if isinstance(value, str) else 0
                                           for value in (source, previous_source))
                    if upgrade and previous_actor and (not actor or actor == previous_actor):
                        event.raw['platform_actor_id'] = previous_actor
                        if previous_rank > rank:
                            event.sender = previous['sender']
                            event.raw['sender_name_source'] = previous_source
                        payload = event.model_dump_json()
                        incoming = json.loads(payload)
                    elif (not upgrade and previous['content'] == event.content
                          and isinstance(actor, str) and re.fullmatch(r'wechat-actor:[0-9a-f]{32}', actor)
                          and (not previous_actor or previous_actor == actor)):
                        better_name = rank and rank >= previous_rank and (
                            event.sender != previous['sender'] or source != previous_source)
                        if not previous_actor or better_name:
                            previous_raw['platform_actor_id'] = actor
                            if better_name:
                                previous['sender'] = event.sender
                                previous_raw['sender_name_source'] = source
                            # Sender metadata does not reset analysis or inbox state.
                            db.execute('UPDATE messages SET event_json=? WHERE id=?',
                                       (json.dumps(previous, ensure_ascii=False, separators=(',', ':')), existing['id']))
                if not card_upgrade and observation_evidence(json.loads(latest['event_json'] if latest else existing['event_json'])) == observation_evidence(incoming):
                    return existing['id'], True
            db.execute('''INSERT INTO sources(id,name,platform,method,last_received_at)
                          VALUES(?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET
                          name=excluded.name,method=excluded.method,last_received_at=excluded.last_received_at''',
                       (event.source_id, event.source_name, event.platform, event.capture_method,
                        event.observed_at.astimezone(timezone.utc).isoformat()))
            if existing:
                # Keep later observations, including content a preview may have omitted.
                db.execute('INSERT INTO observations VALUES(?,?,?,?)',
                           (uuid.uuid4().hex, existing['id'], payload, now_iso()))
                if upgrade:
                    db.execute("UPDATE messages SET event_json=?,processing_status='pending',analysis_finished_at=NULL WHERE id=?",
                               (payload, existing['id']))
                    return existing['id'], False
                return existing['id'], True
            db.execute('INSERT INTO messages(id,source_id,external_id,event_json,created_at) VALUES(?,?,?,?,?)',
                       (message_id, event.source_id, event.message_id, payload, now_iso()))
            db.execute('INSERT INTO observations VALUES(?,?,?,?)',
                       (uuid.uuid4().hex, message_id, payload, now_iso()))
        return message_id, False

    def get_message(self, message_id):
        with self.connection() as db:
            row = db.execute('SELECT * FROM messages WHERE id=?', (message_id,)).fetchone()
        return dict(row) if row else None

    def message_count(self):
        with self.connection() as db:
            return db.execute('SELECT count(*) FROM messages').fetchone()[0]

    def recent_messages(self, limit=50):
        with self.connection() as db:
            rows = db.execute('SELECT id,event_json,processing_status FROM messages ORDER BY created_at DESC LIMIT ?', (limit,)).fetchall()
            wechat_groups = wechat_group_accounts(db)
        result = []
        for row in rows:
            event = json.loads(row['event_json'])
            event = self.public_event(event, stored_sender_prefix(event, wechat_groups))
            result.append(dict(id=row['id'], event=event, processing_status=row['processing_status']))
        return result

    @staticmethod
    def public_event(event, sender_prefix='', *, qq=None):
        if qq is None:
            qq = event_display(event)
        raw = event.pop('raw', {})
        if sender_prefix:
            event['content'] = without_sender_prefix(event['content'], sender_prefix)
        if event.get('capture_method') == 'wechat_db':
            if friendly := readable_wechat_text(event.get('content', ''), local_type=raw.get('local_type')):
                event['content'] = friendly
        if qq:
            event['content'] = qq.text.strip()
            event['attachments'] = [attachment for index, attachment in enumerate(event['attachments'])
                                    if index not in qq.omitted_attachments]
            if qq.all_text_visible:
                event['completeness'] = 'full'
        event['historical_sample'] = raw.get('historical_sample') is True
        event['caught_up'] = (event.get('capture_method') in LOCAL_DATABASE_METHODS
                              and not event['historical_sample']
                              and native_catchup(event.get('original_timestamp'), event.get('observed_at')))
        event['observation_only'] = (raw.get('sample_only') is True
                                     or event.get('capture_method') in ('wechat_ui', 'wechat_ocr', 'qq_ui'))
        evidence_id = raw.get('evidence_id', '')
        if isinstance(evidence_id, str) and re.fullmatch('[a-f0-9]{64}', evidence_id):
            event['evidence_id'] = evidence_id
        if raw.get('ocr_kind') in ('baseline', 'increment', 'uncertain'):
            event['observation_kind'] = raw['ocr_kind']
        return event

    def has_evidence(self, evidence_id):
        with self.connection() as db:
            return db.execute("SELECT 1 FROM messages WHERE json_extract(event_json,'$.raw.evidence_id')=? LIMIT 1",
                              (evidence_id,)).fetchone() is not None

    def finish_analysis(self, message_id, candidate):
        with self.connection() as db:
            existing = db.execute('SELECT id,candidate_json,status FROM items WHERE message_id=?', (message_id,)).fetchone()
            if candidate:
                changed = True
                refresh_reminder = True
                if not existing:
                    item_id = uuid.uuid4().hex
                    db.execute('INSERT INTO items(id,message_id,candidate_json,created_at,updated_at) VALUES(?,?,?,?,?)',
                               (item_id, message_id, candidate.model_dump_json(), now_iso(), now_iso()))
                else:
                    item_id = existing['id']
                    previous = json.loads(existing['candidate_json'])
                    changed = (previous.get('fingerprint') != candidate.fingerprint) if previous.get('fingerprint') else previous.get('evidence') != candidate.evidence
                    refresh_reminder = changed or (existing['status'] == 'new' and previous.get('priority') != candidate.priority)
                    if changed:
                        db.execute('INSERT INTO item_history VALUES(?,?,?,?,?)', (uuid.uuid4().hex, item_id, existing['status'], 'content_changed', now_iso()))
                        db.execute("UPDATE items SET candidate_json=?,status='new',inbox_read=NULL,snoozed_until=NULL,updated_at=? WHERE id=?",
                                   (candidate.model_dump_json(), now_iso(), item_id))
                        db.execute("UPDATE reminders SET status='cancelled' WHERE item_id=? AND status='pending'", (item_id,))
                    else:
                        db.execute('UPDATE items SET candidate_json=?,updated_at=? WHERE id=?', (candidate.model_dump_json(), now_iso(), item_id))
                        if refresh_reminder:
                            # A newly resolved deadline may change urgency without changing text.
                            db.execute("UPDATE reminders SET status='cancelled' WHERE item_id=? AND status='pending'", (item_id,))
                if refresh_reminder and candidate.priority == 'immediate':
                    db.execute('INSERT INTO reminders(id,item_id,due_at,created_at) VALUES(?,?,?,?)',
                               (uuid.uuid4().hex, item_id, now_iso(), now_iso()))
            elif existing:
                current = json.loads(db.execute('SELECT event_json FROM messages WHERE id=?', (message_id,)).fetchone()[0])
                withdrawn = json.loads(existing['candidate_json'])
                withdrawn.update(title=current['content'][:60] or '已撤下的候选', summary=current['content'][:500],
                                 evidence=current['content'][:2000], priority='digest', deadline=None, deadline_note='')
                withdrawn['uncertainties'] = ['正文补全后未再识别到待处理要求，候选已撤下，原始观察仍保留']
                db.execute('INSERT INTO item_history VALUES(?,?,?,?,?)', (uuid.uuid4().hex, existing['id'], existing['status'], 'candidate_withdrawn', now_iso()))
                db.execute("UPDATE items SET candidate_json=?,status='withdrawn',snoozed_until=NULL,updated_at=? WHERE id=?", (json.dumps(withdrawn, ensure_ascii=False), now_iso(), existing['id']))
                db.execute("UPDATE reminders SET status='cancelled' WHERE item_id=? AND status='pending'", (existing['id'],))
            db.execute("UPDATE messages SET processing_status='done',processing_error=NULL,analysis_finished_at=? WHERE id=?", (now_iso(), message_id))

    def fail_analysis(self, message_id, error_type):
        with self.connection() as db:
            db.execute("UPDATE messages SET processing_status='failed',processing_error=?,analysis_finished_at=NULL WHERE id=?", (error_type, message_id))

    def pending_messages(self, after_id=''):
        with self.connection() as db:
            return [dict(row) for row in db.execute("SELECT * FROM messages WHERE processing_status IN ('pending','failed') AND id>? ORDER BY id LIMIT 100", (after_id,))]

    @staticmethod
    def _item(row, wechat_groups, *, include_message=True):
        result = dict(row)
        result.pop('inbox_read', None)
        candidate = json.loads(result.pop('candidate_json'))
        if 'event_json' in result:
            event = json.loads(result.pop('event_json'))
            prefix = stored_sender_prefix(event, wechat_groups)
            qq = event_display(event)
            candidate = presentation_candidate(candidate, event, prefix, qq=qq)
            if include_message:
                result['message'] = Store.public_event(event, prefix, qq=qq)
        result.update(candidate)
        return result

    def list_items(self):
        with self.connection() as db:
            rows = db.execute('''SELECT items.*,messages.event_json FROM items JOIN messages
                                 ON messages.id=items.message_id ORDER BY items.created_at DESC LIMIT 500''').fetchall()
            wechat_groups = wechat_group_accounts(db)
        return [self._item(row, wechat_groups) for row in rows]

    def get_item(self, item_id):
        with self.connection() as db:
            row = db.execute('''SELECT items.*,messages.event_json FROM items JOIN messages
                                ON messages.id=items.message_id WHERE items.id=?''', (item_id,)).fetchone()
            return self._item(row, wechat_group_accounts(db)) if row else None

    def curated_inbox(self, policies, *, item_id=None, now=None):
        clock = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat()
        with self.connection() as db:
            db.create_function('xunhub_inbox_supported', 1, lambda event: int(inbox_supported(event, policies)))
            rows = db.execute(f'''SELECT i.*,m.event_json,{_INBOX_READ} AS is_read,
                     COUNT(CASE WHEN {_INBOX_READ}=0 THEN 1 END) OVER () AS unread_count,
                     CASE WHEN i.status='new' OR (i.status='snoozed' AND julianday(i.snoozed_until)<=julianday(?1))
                          THEN xunhub_reminder_current(m.event_json,i.candidate_json,?1) ELSE 0 END AS urgent_active
                FROM items i JOIN messages m ON m.id=i.message_id
                WHERE (?2 IS NULL OR i.id=?2) AND {_CURATED_ITEM}
                ORDER BY urgent_active DESC,i.created_at DESC,i.id LIMIT 500''', (clock, item_id)).fetchall()
            wechat_groups = wechat_group_accounts(db)
        items = [self._item(row, wechat_groups) for row in rows]
        for item in items:
            item.pop('unread_count')
            item['is_read'] = bool(item['is_read'])
            item['urgent_active'] = bool(item['urgent_active'])
        return {'items': items, 'unread_count': rows[0]['unread_count'] if rows else 0}

    def mark_inbox_read(self, policies, *, read, item_id=None):
        with self.connection() as db:
            db.create_function('xunhub_inbox_supported', 1, lambda event: int(inbox_supported(event, policies)))
            return db.execute(f'''UPDATE items AS i SET inbox_read=?1
                WHERE ((?2 IS NULL AND {_INBOX_READ}=0) OR i.id=?2)
                    AND EXISTS (SELECT 1 FROM messages m WHERE m.id=i.message_id AND {_CURATED_ITEM})''',
                              (int(read), item_id)).rowcount

    def item_for_message(self, message_id):
        with self.connection() as db:
            row = db.execute('SELECT id FROM items WHERE message_id=?', (message_id,)).fetchone()
        return row['id'] if row else None

    def set_state(self, item_id, state, until=None):
        with self.connection() as db:
            old = db.execute('SELECT status FROM items WHERE id=?', (item_id,)).fetchone()
            if not old:
                raise KeyError(item_id)
            db.execute('INSERT INTO item_history VALUES(?,?,?,?,?)', (uuid.uuid4().hex, item_id, old['status'], 'user_state_change', now_iso()))
            result = db.execute('UPDATE items SET status=?,inbox_read=NULL,snoozed_until=?,updated_at=? WHERE id=?',
                                (state, until, now_iso(), item_id))
            if not result.rowcount:
                raise KeyError(item_id)
            db.execute("UPDATE reminders SET status='cancelled' WHERE item_id=? AND status='pending'", (item_id,))
            if state == 'snoozed':
                db.execute('INSERT INTO reminders(id,item_id,due_at,created_at) VALUES(?,?,?,?)',
                           (uuid.uuid4().hex, item_id, until, now_iso()))

    def list_reminders(self):
        with self.connection() as db:
            rows = db.execute('''SELECT reminders.*,items.candidate_json,items.status AS item_status,
                                 messages.event_json,
                                 json_extract(messages.event_json,'$.capture_method') AS capture_method FROM reminders
                                 JOIN items ON items.id=reminders.item_id
                                 JOIN messages ON messages.id=items.message_id WHERE reminders.status='pending'
                                 ORDER BY reminders.due_at LIMIT 500''').fetchall()
            wechat_groups = wechat_group_accounts(db)
        return [self._item(row, wechat_groups, include_message=False) for row in rows]

    def eligible_reminders(self, now=None):
        clock = now or datetime.now(timezone.utc)
        # Filter before LIMIT: an old pending backlog must not hide fresh work.
        with self.connection() as db:
            rows = db.execute('''SELECT r.*,i.candidate_json,i.status AS item_status,m.event_json,
                    CASE WHEN json_valid(m.event_json)
                         THEN json_extract(m.event_json,'$.capture_method') END AS capture_method
                FROM reminders r JOIN items i ON i.id=r.item_id JOIN messages m ON m.id=i.message_id
                WHERE r.status='pending'
                    AND CASE WHEN json_valid(m.event_json) AND json_valid(i.candidate_json)
                        THEN json_type(m.event_json)='object' AND json_type(i.candidate_json)='object'
                        ELSE 0 END
                    AND
                    (i.status='snoozed' OR (i.status='new'
                        AND xunhub_reminder_current(m.event_json,i.candidate_json,?)=1))
                ORDER BY julianday(r.due_at),r.id LIMIT 500''',
                (clock.astimezone(timezone.utc).isoformat(),)).fetchall()
            wechat_groups = wechat_group_accounts(db)
        return [self._item(row, wechat_groups, include_message=False) for row in rows]

    def list_sources(self):
        with self.connection() as db:
            rows = db.execute('''SELECT sources.*,
                (SELECT count(*) FROM messages WHERE source_id=sources.id
                 AND (json_extract(event_json,'$.raw.historical_sample')=1
                      OR json_extract(event_json,'$.raw.sample_only')=1
                      OR json_extract(event_json,'$.capture_method') IN ('wechat_ui','wechat_ocr','qq_ui'))) AS sample_count,
                (SELECT count(*) FROM messages WHERE source_id=sources.id
                 AND COALESCE(json_extract(event_json,'$.raw.historical_sample'),0)!=1
                 AND COALESCE(json_extract(event_json,'$.raw.sample_only'),0)!=1
                 AND json_extract(event_json,'$.capture_method') NOT IN ('wechat_ui','wechat_ocr','qq_ui')) AS live_count
                FROM sources ORDER BY name''').fetchall()
        return [dict(row) for row in rows]

    def processing_counts(self):
        with self.connection() as db:
            return dict(db.execute('SELECT processing_status,count(*) FROM messages GROUP BY processing_status').fetchall())

    def collector_state(self, key, state, detail):
        with self.connection() as db:
            db.execute('''INSERT INTO collectors VALUES(?,?,?,?) ON CONFLICT(id) DO UPDATE SET
                          state=excluded.state,detail=excluded.detail,updated_at=excluded.updated_at''',
                       (key, state, detail, now_iso()))

    def list_collectors(self):
        with self.connection() as db:
            return [dict(row) for row in db.execute('SELECT * FROM collectors')]

    def qq_database_checkpoint(self, account, group):
        with self.connection() as db:
            row = db.execute('SELECT state_json FROM qq_database_checkpoints WHERE account=? AND group_id=?',
                             (account, group)).fetchone()
            return json.loads(row['state_json']) if row else None

    def save_qq_database_checkpoint(self, account, group, state):
        if (not isinstance(state, dict)
                or any(type(state.get(k)) is not int or state[k] < 0 for k in ('baseline_time', 'last_time'))
                or not isinstance(state.get('last_id'), str) or type(state.get('gap')) is not bool):
            raise ValueError('Invalid QQ database checkpoint')
        with self.connection() as db:
            db.execute('''INSERT INTO qq_database_checkpoints VALUES(?,?,?,?)
                ON CONFLICT(account,group_id) DO UPDATE SET state_json=excluded.state_json,
                updated_at=excluded.updated_at''', (account, group, json.dumps(state), now_iso()))

    def qq_history_window(self, account, group):
        with self.connection() as db:
            row = db.execute('SELECT * FROM qq_history_windows WHERE account=? AND group_id=?',
                             (account, group)).fetchone()
        return dict(ids=json.loads(row['ids_json']), gap=bool(row['gap']),
                    baseline_time=row['baseline_time']) if row else None

    def save_qq_history_window(self, account, group, ids, gap=False, baseline_time=None):
        with self.connection() as db:
            db.execute('''INSERT INTO qq_history_windows(account,group_id,ids_json,gap,updated_at,baseline_time)
                VALUES(?,?,?,?,?,?)
                ON CONFLICT(account,group_id) DO UPDATE SET ids_json=excluded.ids_json,
                gap=MAX(qq_history_windows.gap,excluded.gap),updated_at=excluded.updated_at,
                baseline_time=CASE WHEN qq_history_windows.baseline_time=0 THEN excluded.baseline_time
                                  ELSE qq_history_windows.baseline_time END''',
                (account, group, json.dumps(ids), int(gap), now_iso(),
                 int(time.time()) if baseline_time is None else baseline_time))
