"""Persist and promote bounded local AI reminder decisions."""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import re
from uuid import uuid4

from .analysis import CLOCK
from .local_digest import _scope
from .local_model_transport import LocalModelTransportError
from .local_urgent_judge import eligible_choices, judge_urgent
from .models import IncomingEvent
from .notice_intent import classify_notice
from .notice_validity import automatic_reminder_current


_FRESH = timedelta(minutes=5)
_RETRY = timedelta(seconds=30)
_CLASS_MEMBER = re.compile(r'(?:本班|本课(?:程)?)学生')
_SCHEMA = '''
CREATE TABLE IF NOT EXISTS local_urgent_decisions (
    message_id TEXT PRIMARY KEY REFERENCES messages(id), signature TEXT NOT NULL,
    outcome TEXT NOT NULL, attempts INTEGER NOT NULL, checked_at TEXT NOT NULL,
    retry_after TEXT, occurrence TEXT, deadline TEXT
);
CREATE INDEX IF NOT EXISTS idx_local_urgent_occurrence ON local_urgent_decisions(occurrence);
CREATE INDEX IF NOT EXISTS idx_local_urgent_recent ON messages(source_id,created_at);
CREATE INDEX IF NOT EXISTS idx_local_urgent_reminders ON reminders(item_id);
'''
_ROWS = '''SELECT m.id,m.source_id,m.event_json,m.created_at,m.analysis_finished_at,i.id AS item_id,i.candidate_json,
                  d.signature,d.outcome,d.attempts,d.retry_after
           FROM messages m JOIN items i ON i.message_id=m.id
           LEFT JOIN local_urgent_decisions d ON d.message_id=m.id
           WHERE m.source_id=? AND m.created_at>=? AND m.processing_status='done'
             AND i.status='new' AND json_valid(i.candidate_json)
             AND json_extract(i.candidate_json,'$.priority')='digest'
             AND NOT EXISTS(SELECT 1 FROM reminders r WHERE r.item_id=i.id)'''


def _iso(value):
    return value.astimezone(timezone.utc).isoformat()


def _signature(row, target, role, model):
    event_json = row['event_json']
    if target.platform == 'wechat' and '"sender_name_source":' in event_json:
        try:
            event = json.loads(event_json)
        except ValueError:
            event = None
        raw = event.get('raw') if isinstance(event, dict) else None
        if isinstance(raw, dict) and raw.pop('sender_name_source', None):
            # Display names do not change the urgency decision.
            event['sender'] = '未知发送人'
            event_json = json.dumps(event, ensure_ascii=False, separators=(',', ':'))
    parts = [event_json, row['candidate_json'], _scope(target), target.revision, role, model]
    return sha256(json.dumps(parts, ensure_ascii=False).encode('utf-8')).hexdigest()


def _actor(event):
    return event.raw.get('sender_id' if event.platform == 'qq' else 'platform_actor_id')


@dataclass(frozen=True)
class UrgentJob:
    row: object
    event: IncomingEvent
    choices: tuple
    role: str
    signature: str
    attempts: int
    ready_at: datetime | None


class LocalUrgent:
    def __init__(self, digest, mode):
        self.digest = digest
        self.store = digest.store
        self.mode = mode
        self._retry_after = None
        self.last_wait = None
        with self.store.connection() as db:
            db.executescript(_SCHEMA)

    def _sources(self, db):
        preferences = self.digest._preferences(db)
        sources = {}
        for key, target in self.digest._targets(db).items():
            role = preferences.get(_scope(target), ('', '', None))[0].strip()
            if target.kind == 'group' and _CLASS_MEMBER.fullmatch(role.replace(' ', '')):
                sources[key] = target, role
        return sources

    def _prepare(self, row, target, role, now):
        signature = _signature(row, target, role, self.digest.model)
        previous = row['signature'] == signature
        if previous and (row['outcome'] != 'retry' or row['retry_after'] > _iso(now)):
            return None
        try:
            event = IncomingEvent.model_validate_json(row['event_json'])
        except ValueError:
            return None
        original = event.original_timestamp
        if (original is None or not original <= event.observed_at <= now or now - original >= _FRESH
                or (target.selected_at is not None and original.timestamp() <= target.selected_at)
                or event.capture_method != target.platform + '_db'
                or (target.platform == 'qq' and event.raw.get('account_id') != target.account_id)):
            return None
        if len(CLOCK.findall(event.content)) < 2:
            return None
        choices = eligible_choices(event, now)
        if not choices:
            return None
        try:
            analyzed_at = datetime.fromisoformat(row['analysis_finished_at'] or row['created_at'])
            ready_at = max(event.observed_at, analyzed_at)
        except (TypeError, ValueError):
            ready_at = None  # A legacy timestamp cannot prevent the urgency check.
        return UrgentJob(row, event, choices, role, signature, row['attempts'] if previous else 0, ready_at)

    def _next(self, now):
        best_job, best_rank = None, None
        with self.store.connection() as db:
            db.execute('BEGIN')
            for source_id, (target, role) in self._sources(db).items():
                rows = db.execute(_ROWS + ' ORDER BY m.created_at DESC,m.id LIMIT 96',
                                  (source_id, _iso(now - _FRESH)))
                for row in rows:
                    if job := self._prepare(row, target, role, now):
                        deadline = min(datetime.fromisoformat(choice.deadline) for choice in job.choices)
                        rank = (deadline, job.ready_at or job.event.observed_at, row['id'])
                        if best_rank is None or rank < best_rank:
                            best_job, best_rank = job, rank
        return best_job

    @staticmethod
    def _superseded(db, event, now):
        sender = _actor(event)
        if not event.message_id or not sender:
            return False
        rows = db.execute('''SELECT event_json FROM messages WHERE source_id=? AND created_at>=?
            AND json_extract(event_json,'$.reply_to')=?''',
                          (event.source_id, _iso(now - _FRESH), event.message_id))
        for row in rows:
            correction = IncomingEvent.model_validate_json(row['event_json'])
            if (correction.original_timestamp and event.original_timestamp < correction.original_timestamp <= now
                    and _actor(correction) == sender and classify_notice(correction.content).kind == 'change'):
                return True
        return False

    def _finish(self, job, now, outcome, choice=None):
        with self.store.connection() as db:
            db.execute('BEGIN IMMEDIATE')
            source = self._sources(db).get(job.event.source_id)
            row = db.execute(_ROWS + ' AND m.id=?',
                             (job.event.source_id, _iso(now - _FRESH), job.row['id'])).fetchone()
            if not source or row is None or _signature(row, *source, self.digest.model) != job.signature:
                return
            if row['signature'] == job.signature and row['attempts'] != job.attempts:
                return
            occurrence, deadline = None, None
            if choice is not None:
                if (choice not in eligible_choices(job.event, now) or now - job.event.original_timestamp >= _FRESH
                        or self._superseded(db, job.event, now)):
                    outcome = 'expired_or_changed'
                else:
                    outcome, occurrence = self._promote(db, job, choice, now)
                    deadline = choice.deadline
            retry_after = _iso(now + _RETRY) if outcome == 'retry' else None
            db.execute('''INSERT INTO local_urgent_decisions VALUES(?,?,?,?,?,?,?,?)
                ON CONFLICT(message_id) DO UPDATE SET signature=excluded.signature,outcome=excluded.outcome,
                attempts=excluded.attempts,checked_at=excluded.checked_at,retry_after=excluded.retry_after,
                occurrence=excluded.occurrence,deadline=excluded.deadline''',
                       (job.row['id'], job.signature, outcome, job.attempts + 1, _iso(now), retry_after, occurrence, deadline))

    def _promote(self, db, job, choice, now):
        evidence = re.sub(r'\s+', '', choice.evidence.strip('，。；,;'))
        key = '\0'.join((job.event.source_id, evidence, choice.deadline))
        occurrence = sha256(key.encode('utf-8')).hexdigest()
        prior = db.execute("SELECT 1 FROM local_urgent_decisions WHERE occurrence=? AND outcome='promoted' LIMIT 1",
                           (occurrence,)).fetchone()
        if prior or self._existing_rule(db, job, choice, now, evidence):
            return 'duplicate', occurrence
        candidate = json.loads(job.row['candidate_json'])
        candidate.update(priority='immediate', deadline=choice.deadline, deadline_note='本机模型选取原文时间。' + choice.deadline_note)
        value = json.dumps(candidate, ensure_ascii=False)
        if not automatic_reminder_current(job.row['event_json'], value, _iso(now)):
            return 'expired_or_changed', None
        if self.mode != 'notify':
            return 'observed', occurrence
        db.execute('UPDATE items SET candidate_json=?,updated_at=? WHERE id=?',
                   (value, _iso(now), job.row['item_id']))
        db.execute('INSERT INTO reminders(id,item_id,due_at,created_at) VALUES(?,?,?,?)',
                   (uuid4().hex, job.row['item_id'], _iso(now), _iso(now)))
        return 'promoted', occurrence

    @staticmethod
    def _existing_rule(db, job, choice, now, evidence):
        rows = db.execute('''SELECT m.event_json FROM messages m JOIN items i ON m.id=i.message_id
            WHERE m.source_id=? AND m.created_at>=? AND json_valid(i.candidate_json)
              AND json_extract(i.candidate_json,'$.deadline')=?
              AND EXISTS(SELECT 1 FROM reminders r WHERE r.item_id=i.id)''',
                          (job.event.source_id, _iso(now - _FRESH), choice.deadline))
        for row in rows:
            event = IncomingEvent.model_validate_json(row['event_json'])
            if evidence in re.sub(r'\s+', '', event.content) and _actor(event) == _actor(job.event):
                return True
        return False

    def run_next(self):
        self.last_wait = None
        now = self.digest.clock()
        if self._retry_after and now < self._retry_after:
            return False
        job = self._next(now)
        if job is None:
            return False
        if job.attempts == 0 and job.ready_at is not None:
            self.last_wait = job.ready_at, self.digest.clock()
        try:
            choice = judge_urgent(self.digest.transport, job.event, job.choices, role=job.role)
        except LocalModelTransportError as error:
            now = self.digest.clock()
            if error.retryable:
                self._retry_after = now + _RETRY
            self._finish(job, now, 'retry' if error.retryable and job.attempts == 0 else 'unavailable')
        else:
            self._finish(job, self.digest.clock(), 'declined', choice)
        return True

    def status(self):
        with self.store.connection() as db:
            counts = dict(db.execute('SELECT outcome,count(*) FROM local_urgent_decisions GROUP BY outcome'))
        return {'mode': self.mode, 'decisions': counts}
