"""Consume explicitly selected, immutable, already-decoded WeChat snapshots.

This module does not discover accounts, read processes, open client databases,
handle keys, or access the network. A separately reviewed provider must create a
consistent snapshot and query only ``scope``. Its context manager owns every
connection and temporary file and MUST close/remove them on all exits.

``snapshot_id`` identifies the complete immutable snapshot, including all shard
contents and the manifest; it must change when any selected data changes.
``generation`` identifies a shard's incarnation, not each WAL commit. Page rows
must be strictly ordered by (sort_seq, local_id), after the supplied exclusive
cursor. Returning an empty page is an assertion that this fixed snapshot has no
more selected rows. New snapshots always rescan the selected conversation from
the beginning: no sort_seq insertion monotonicity or bounded tail is assumed.

Use one consumer per scope. This is a consumption kernel, not a production
snapshot provider or an automatically started background service. A provider's
``committed`` WAL label is evidence supplied by that provider, not a compatibility
claim made by this module; overall platform coverage remains unknown.
"""
from contextlib import nullcontext
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import re
from typing import ContextManager, Literal, Protocol, Sequence

from .adapters.wechat_db import normalize_wechat_db
from .service import HubService


class SnapshotValidationError(ValueError):
    """A provider violated the selected-scope or immutable-page contract."""


@dataclass(frozen=True)
class WechatScope:
    account_id: str
    chat_id: str
    source_name: str


@dataclass(frozen=True, order=True)
class WechatCursor:
    sort_seq: int
    local_id: int


@dataclass(frozen=True)
class WechatShard:
    name: str
    generation: str
    wal_coverage: Literal['committed', 'main_only', 'unknown'] = 'unknown'


class WechatSnapshot(Protocol):
    scope: WechatScope
    snapshot_id: str
    shards: Sequence[WechatShard]

    def read_page(self, shard: WechatShard, after: WechatCursor | None,
                  limit: int) -> Sequence[dict]: ...


class WechatSnapshotProvider(Protocol):
    def open_snapshot(self, scope: WechatScope) -> ContextManager[WechatSnapshot]: ...


@dataclass(frozen=True)
class WechatPollResult:
    processed: int
    duplicates: int
    analysis_failed: int
    snapshot_exhausted: bool
    gap_reasons: tuple[str, ...]
    coverage: str = 'unknown'


def _text(value):
    return isinstance(value, str) and bool(value.strip()) and not re.search(r'[\x00-\x1f]', value)


class WechatSnapshotConsumer:
    """Durably consume a single explicitly configured account/conversation.

    Raw events commit before their cursor. A crash between those two commits
    replays an event through normal message-ID deduplication. Analysis failures
    are retained by HubService and can be retried independently. A replaced
    unfinished snapshot, a lost shard or an unproved WAL state leaves a sticky
    diagnostic; later successful polls never erase it.
    """

    def __init__(self, store, provider: WechatSnapshotProvider, scope: WechatScope,
                 *, hub=None, clock=None, page_size=200, monitor=None):
        if (not isinstance(scope, WechatScope)
                or not all(_text(value) for value in (scope.account_id, scope.chat_id, scope.source_name))):
            raise SnapshotValidationError('invalid_selected_scope')
        if isinstance(page_size, bool) or not isinstance(page_size, int) or not 1 <= page_size <= 1000:
            raise ValueError('page_size must be between 1 and 1000')
        if hub is not None and getattr(hub, 'store', None) is not store:
            raise ValueError('hub and cursors must use the same store')
        self.store, self.provider, self.scope = store, provider, scope
        self.hub = hub if hub is not None else HubService(store)
        self.monitor = monitor
        self.selected_at = monitor.selected_at if monitor is not None else None
        self.clock = clock if clock is not None else lambda: datetime.now(timezone.utc)
        self.page_size = page_size
        # Match normalize_wechat_db's source-ID scope exactly, including its
        # Unicode encoding and whitespace normalization. Display names are not
        # identities and cannot change the collector or baseline binding.
        self.scope_key = hashlib.sha256(json.dumps([scope.account_id.strip(), scope.chat_id.strip()],
                                                    ensure_ascii=False,
                                                    separators=(',', ':')).encode()).hexdigest()
        self.collector_id = 'wechat-background:' + self.scope_key
        with self.store.connection() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS wechat_reader_baselines (
                    scope_key TEXT PRIMARY KEY, baseline_time REAL NOT NULL,
                    initial_snapshot_id TEXT NOT NULL, gap_reasons_json TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS wechat_shard_cursors (
                    scope_key TEXT NOT NULL, shard TEXT NOT NULL,
                    generation TEXT NOT NULL, snapshot_id TEXT NOT NULL,
                    sort_seq INTEGER, local_id INTEGER,
                    complete INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY(scope_key,shard));
            ''')

    def _state(self, state, detail):
        """Update this scope and the conservative platform summary atomically.

        Each scope has its own status. A different successful scope cannot erase
        a disconnected or uncertain scope. Persisted coverage doubts remain in
        details even after stop/restart; the all-stopped summary is stopped.
        """
        with self.store.connection() as db:
            db.execute('BEGIN IMMEDIATE')
            baseline = db.execute(
                'SELECT gap_reasons_json FROM wechat_reader_baselines WHERE scope_key=?',
                (self.scope_key,)).fetchone()
            if baseline and json.loads(baseline[0]) and '持久覆盖疑点' not in detail:
                detail += '；存在持久覆盖疑点'
            current = datetime.now(timezone.utc)
            timestamp = current.isoformat()
            db.execute('''INSERT INTO collectors VALUES(?,?,?,?) ON CONFLICT(id) DO UPDATE SET
                          state=excluded.state,detail=excluded.detail,updated_at=excluded.updated_at''',
                       (self.collector_id, state, detail, timestamp))
            states = []
            active_states = ('starting', 'connecting', 'receiving', 'recovering', 'gap')
            for row in db.execute(
                    "SELECT state,updated_at FROM collectors WHERE id GLOB 'wechat-background:*'"):
                effective = row['state']
                if effective in active_states:
                    try:
                        if (current - datetime.fromisoformat(row['updated_at'])).total_seconds() > 60:
                            effective = 'unknown'
                    except (ValueError, TypeError):
                        effective = 'unknown'
                if effective in ('starting', 'recovering'):
                    effective = 'connecting'
                if effective not in ('receiving', 'connecting', 'disconnected', 'gap', 'stopped'):
                    effective = 'unknown'
                states.append(effective)
            counts = {name: states.count(name) for name in
                      ('receiving', 'connecting', 'disconnected', 'gap', 'stopped', 'unknown')}
            gap_query = 'SELECT gap_reasons_json FROM wechat_reader_baselines'
            if self.monitor is not None:
                gap_query += " JOIN collectors ON collectors.id='wechat-background:' || scope_key"
            persistent_gap = any(json.loads(row[0]) for row in db.execute(gap_query))
            if counts['stopped'] == len(states):
                summary = 'stopped'
            elif counts['disconnected']:
                summary = 'disconnected'
            elif counts['gap'] or persistent_gap or counts['stopped']:
                summary = 'gap'
            elif counts['unknown']:
                summary = 'unknown'
            elif counts['connecting']:
                summary = 'connecting'
            elif counts['receiving'] == len(states):
                summary = 'receiving'
            else:
                summary = 'unknown'
            summary_detail = (f"会话状态：接收中{counts['receiving']}、连接中{counts['connecting']}、"
                              f"中断{counts['disconnected']}、疑点{counts['gap']}、已停{counts['stopped']}、"
                              f"未知{counts['unknown']}；"
                              '平台覆盖未知' + ('；存在持久覆盖疑点' if persistent_gap else ''))
            db.execute('''INSERT INTO collectors VALUES(?,?,?,?) ON CONFLICT(id) DO UPDATE SET
                          state=excluded.state,detail=excluded.detail,updated_at=excluded.updated_at''',
                       ('wechat_background', summary, summary_detail, timestamp))

    def _validated_snapshot(self, snapshot):
        if snapshot.scope != self.scope:
            raise SnapshotValidationError('snapshot_scope_mismatch')
        if not _text(snapshot.snapshot_id):
            raise SnapshotValidationError('invalid_snapshot_identity')
        shards = tuple(snapshot.shards)
        names = set()
        for shard in shards:
            if (not isinstance(shard, WechatShard) or not _text(shard.name)
                    or not re.fullmatch(r'message_[0-9]+\.db', shard.name)
                    or shard.name in names or not _text(shard.generation)
                    or shard.wal_coverage not in ('committed', 'main_only', 'unknown')):
                raise SnapshotValidationError('invalid_shard_manifest')
            names.add(shard.name)
        return shards

    def _baseline(self, snapshot_id, now):
        cutoff = now.timestamp() if self.selected_at is None else self.selected_at
        with self.store.connection() as db:
            db.execute('INSERT OR IGNORE INTO wechat_reader_baselines VALUES(?,?,?,?)',
                       (self.scope_key, cutoff, snapshot_id, '[]'))
            return dict(db.execute('SELECT * FROM wechat_reader_baselines WHERE scope_key=?',
                                   (self.scope_key,)).fetchone())

    def _gap(self, reason):
        with self.store.connection() as db:
            row = db.execute('SELECT gap_reasons_json FROM wechat_reader_baselines WHERE scope_key=?',
                             (self.scope_key,)).fetchone()
            reasons = set(json.loads(row[0]))
            reasons.add(reason)
            db.execute('UPDATE wechat_reader_baselines SET gap_reasons_json=? WHERE scope_key=?',
                       (json.dumps(sorted(reasons)), self.scope_key))

    def _checkpoint(self, shard, snapshot_id, cursor, complete=False):
        with self.store.connection() as db:
            db.execute('''INSERT INTO wechat_shard_cursors VALUES(?,?,?,?,?,?,?)
                          ON CONFLICT(scope_key,shard) DO UPDATE SET
                          generation=excluded.generation,snapshot_id=excluded.snapshot_id,
                          sort_seq=excluded.sort_seq,local_id=excluded.local_id,
                          complete=excluded.complete''',
                       (self.scope_key, shard.name, shard.generation, snapshot_id,
                        cursor.sort_seq if cursor else None,
                        cursor.local_id if cursor else None, int(complete)))

    def _page(self, snapshot, shard, after, historical, now, baseline_time):
        rows = snapshot.read_page(shard, after, self.page_size)
        if not isinstance(rows, Sequence) or isinstance(rows, (str, bytes)) or len(rows) > self.page_size:
            raise SnapshotValidationError('invalid_snapshot_page')
        prepared, previous = [], after
        for row in rows:
            if not isinstance(row, dict) or row.get('shard') != shard.name:
                raise SnapshotValidationError('row_shard_mismatch')
            try:
                # Normalization validates all required metadata before cursors
                # or raw records can be changed by this page.
                event = normalize_wechat_db(row, self.scope.account_id, self.scope.chat_id,
                                            self.scope.source_name, historical=True)
            except (ValueError, TypeError):
                # Pydantic validation details can contain the original content.
                raise SnapshotValidationError('invalid_decoded_row') from None
            cursor = WechatCursor(row['sort_seq'], row['local_id'])
            if previous is not None and cursor <= previous:
                raise SnapshotValidationError('non_advancing_snapshot_page')
            previous = cursor
            event.observed_at = now
            event.raw['historical_sample'] = historical or row['create_time'] <= baseline_time
            if event.raw['local_id_fallback']:
                # A replaced shard may reuse a local ID. Unlike server IDs,
                # this fallback is meaningful only within one incarnation.
                identity = [self.scope.account_id.strip(), shard.name, shard.generation, row['local_id']]
                event.message_id = 'wdb:local:' + hashlib.sha256(
                    json.dumps(identity, separators=(',', ':')).encode()).hexdigest()
            # Only a provider's explicit successful decode can establish a
            # complete text body. Sender identity and platform coverage remain
            # independent uncertainties; media/cards retain partial evidence.
            if row.get('decoded') is not True:
                event.completeness = 'partial'
            prepared.append((event, cursor))
        return prepared

    def poll(self, prepared_snapshot=None) -> WechatPollResult:
        now = self.clock()
        if not isinstance(now, datetime) or now.tzinfo is None or now.utcoffset() is None:
            raise ValueError('clock must return an aware datetime')
        processed = duplicates = analysis_failed = 0
        self._state('connecting', '正在获取选定会话的只读快照；覆盖未知')
        try:
            if isinstance(prepared_snapshot, Exception):
                raise prepared_snapshot
            # In particular, scope/page/write failures all leave this context.
            # The provider must close SQLite handles before deleting its copies.
            context = (self.provider.open_snapshot(self.scope) if prepared_snapshot is None
                       else nullcontext(prepared_snapshot))
            with context as snapshot:
                shards = self._validated_snapshot(snapshot)
                baseline = self._baseline(snapshot.snapshot_id, now)
                historical_snapshot = (self.selected_at is None
                                       and snapshot.snapshot_id == baseline['initial_snapshot_id'])
                baseline_time = (baseline['baseline_time'] if self.selected_at is None
                                 else max(baseline['baseline_time'], self.selected_at))
                with self.store.connection() as db:
                    previous = {row['shard']: dict(row) for row in db.execute(
                        'SELECT * FROM wechat_shard_cursors WHERE scope_key=?', (self.scope_key,))}
                current_names = {shard.name for shard in shards}
                if set(previous) - current_names:
                    self._gap('shard_disappeared')
                if not shards:
                    self._gap('no_message_shards')
                for shard in shards:
                    saved = previous.get(shard.name)
                    if shard.wal_coverage != 'committed':
                        self._gap('wal_coverage_unknown')
                    if saved and saved['generation'] != shard.generation:
                        self._gap('shard_generation_changed')
                    same = bool(saved and saved['generation'] == shard.generation
                                and saved['snapshot_id'] == snapshot.snapshot_id)
                    if saved and not same and not saved['complete']:
                        self._gap('unfinished_snapshot_replaced')
                    if same and saved['complete']:
                        continue
                    after = (WechatCursor(saved['sort_seq'], saved['local_id'])
                             if same and saved['sort_seq'] is not None else None)
                    self._checkpoint(shard, snapshot.snapshot_id, after)
                    while True:
                        page = self._page(snapshot, shard, after, historical_snapshot, now, baseline_time)
                        if not page:
                            self._checkpoint(shard, snapshot.snapshot_id, after, complete=True)
                            break
                        for event, cursor in page:
                            outcome = (self.hub.ingest(event, monitor=self.monitor) if self.monitor is not None
                                       else self.hub.ingest(event))
                            if outcome.get('monitor_changed'):
                                # An outdated poll must not advance past a denied row.
                                return WechatPollResult(processed, duplicates, analysis_failed, False, ())
                            # HubService catches analysis errors, not raw writes.
                            # Cursor persistence happens only after ingest saved raw.
                            self._checkpoint(shard, snapshot.snapshot_id, cursor)
                            after = cursor
                            if outcome.get('ignored'):
                                continue
                            processed += 1
                            duplicates += int(outcome['duplicate'])
                            analysis_failed += int(outcome['processing_status'] != 'done')
                with self.store.connection() as db:
                    reasons = tuple(json.loads(db.execute(
                        'SELECT gap_reasons_json FROM wechat_reader_baselines WHERE scope_key=?',
                        (self.scope_key,)).fetchone()[0]))
            self._state('gap' if reasons else 'receiving',
                        f'选定会话快照已核对，处理{processed}条；平台覆盖未知'
                        + ('；存在持久覆盖疑点' if reasons else ''))
            return WechatPollResult(processed, duplicates, analysis_failed, True, reasons)
        except BaseException as error:
            self._state('disconnected',
                        '选定会话快照处理失败：' + type(error).__name__ + '；覆盖未知')
            raise

    def stop(self):
        self._state('stopped', '快照消费已停止；停止期间覆盖未知')
