"""Independent durable storage for bounded fictional analysis jobs.

Every operation owns a short connection/transaction. Analyzer calls belong in
the worker and never run under a SQLite write lock.
"""
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import sqlite3
from uuid import uuid4

from pydantic import ValidationError

from .shadow_models import (POLICY_VERSION, SCHEMA_VERSION, ShadowError,
                            ShadowInput, ValidatedShadow, input_fingerprint)


_STATUSES = ('queued', 'running', 'retry_wait', 'succeeded', 'failed')
_SENSITIVE_KEYS = frozenset({'api_key', 'apikey', 'access_token', 'token',
    'credential', 'credentials', 'authorization', 'password', 'secret',
    'endpoint', 'base_url'})


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(',', ':'), allow_nan=False)


def _time(now=None):
    value = datetime.now(timezone.utc) if now is None else now
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ShadowError('invalid_input')
    try:
        stamp = value.timestamp()
    except (ValueError, OverflowError, OSError):
        raise ShadowError('invalid_input') from None
    if not math.isfinite(stamp):
        raise ShadowError('invalid_input')
    return stamp


def _iso(stamp):
    return None if stamp is None else datetime.fromtimestamp(stamp, timezone.utc).isoformat()


def _identifier(value):
    if (type(value) is not str or not value.strip() or len(value) > 120
            or any(ord(c) < 32 or ord(c) == 127 or 0xD800 <= ord(c) <= 0xDFFF for c in value)):
        raise ShadowError('invalid_input')
    return value


def _provider(value):
    if type(value) is not str or value not in ('scripted', 'local'):
        raise ShadowError('invalid_input')
    return value


def _metadata(value):
    """Keep small JSON diagnostics; never accept credential-shaped fields."""
    def inspect(item, depth=0):
        if depth > 12:
            raise ShadowError('invalid_model_output')
        if isinstance(item, dict):
            for key, child in item.items():
                if type(key) is not str or key.casefold().replace('-', '_') in _SENSITIVE_KEYS:
                    raise ShadowError('invalid_model_output')
                inspect(child, depth + 1)
        elif isinstance(item, list):
            for child in item:
                inspect(child, depth + 1)
        elif item is not None and type(item) not in (str, int, float, bool):
            raise ShadowError('invalid_model_output')

    if type(value) is not dict:
        raise ShadowError('invalid_model_output')
    try:
        inspect(value)
        encoded = _json(value)
        if len(encoded.encode('utf-8')) > 8192:
            raise ShadowError('invalid_model_output')
    except (ValueError, TypeError, UnicodeError, RecursionError):
        raise ShadowError('invalid_model_output') from None
    return encoded


class ShadowStore:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connection() as connection:
            connection.execute('PRAGMA journal_mode=WAL')
            connection.executescript('''
                CREATE TABLE IF NOT EXISTS shadow_runs (
                    id TEXT PRIMARY KEY,
                    suite_id TEXT NOT NULL,
                    provider TEXT NOT NULL CHECK(provider IN ('scripted','local')),
                    created_at REAL NOT NULL,
                    policy_version TEXT NOT NULL,
                    schema_version TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS shadow_jobs (
                    id TEXT PRIMARY KEY,
                    run_id TEXT NOT NULL REFERENCES shadow_runs(id),
                    case_id TEXT NOT NULL,
                    sequence INTEGER NOT NULL,
                    input_json TEXT NOT NULL,
                    input_hash TEXT NOT NULL,
                    policy_version TEXT NOT NULL,
                    schema_version TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN
                        ('queued','running','retry_wait','succeeded','failed')),
                    attempts INTEGER NOT NULL DEFAULT 0,
                    total_attempts INTEGER NOT NULL DEFAULT 0,
                    error_code TEXT,
                    next_attempt_at REAL,
                    lease_token TEXT,
                    lease_expires_at REAL,
                    result_json TEXT,
                    metadata_json TEXT NOT NULL DEFAULT '{}',
                    UNIQUE(run_id,case_id),
                    UNIQUE(run_id,sequence)
                );
                CREATE INDEX IF NOT EXISTS shadow_jobs_ready
                    ON shadow_jobs(run_id,status,sequence);
                CREATE TABLE IF NOT EXISTS shadow_attempts (
                    job_id TEXT NOT NULL REFERENCES shadow_jobs(id),
                    number INTEGER NOT NULL,
                    started_at REAL NOT NULL,
                    finished_at REAL,
                    state TEXT NOT NULL,
                    error_code TEXT,
                    PRIMARY KEY(job_id,number)
                );
            ''')

    @contextmanager
    def _connection(self):
        connection = sqlite3.connect(self.path, timeout=5)
        connection.row_factory = sqlite3.Row
        connection.execute('PRAGMA foreign_keys=ON')
        try:
            yield connection
            connection.commit()
        except BaseException:
            connection.rollback()
            raise
        finally:
            connection.close()

    def create_run(self, suite_id, provider, cases):
        suite_id = _identifier(suite_id)
        provider = _provider(provider)
        if type(cases) is not list or not 1 <= len(cases) <= 24:
            raise ShadowError('invalid_input')
        snapshots = []
        seen = set()
        # Freeze/validate the entire batch before entering its single transaction.
        for case in cases:
            if type(case) is not dict or set(case) != {'case_id', 'input'}:
                raise ShadowError('invalid_input')
            case_id = _identifier(case['case_id'])
            if case_id in seen:
                raise ShadowError('invalid_input')
            seen.add(case_id)
            value = case['input']
            try:
                if isinstance(value, ShadowInput):
                    value = value.model_dump(mode='json')
                value = ShadowInput.model_validate(value)
                snapshots.append((case_id, _json(value.model_dump(mode='json')),
                                  input_fingerprint(value)))
            except (ValidationError, ValueError, TypeError, UnicodeError):
                raise ShadowError('invalid_input') from None
        run_id = uuid4().hex
        with self._connection() as connection:
            connection.execute('BEGIN IMMEDIATE')
            connection.execute('INSERT INTO shadow_runs VALUES (?,?,?,?,?,?)',
                (run_id, suite_id, provider, _time(), POLICY_VERSION, SCHEMA_VERSION))
            for sequence, (case_id, snapshot, fingerprint) in enumerate(snapshots):
                connection.execute('''INSERT INTO shadow_jobs
                    (id,run_id,case_id,sequence,input_json,input_hash,policy_version,
                     schema_version,status) VALUES (?,?,?,?,?,?,?,?, 'queued')''',
                    (uuid4().hex, run_id, case_id, sequence, snapshot, fingerprint,
                     POLICY_VERSION, SCHEMA_VERSION))
        return run_id

    def claim_job(self, run_id, now=None, lease_seconds=60):
        stamp = _time(now)
        if (type(lease_seconds) not in (int, float) or not math.isfinite(lease_seconds)
                or lease_seconds <= 0):
            raise ShadowError('invalid_input')
        with self._connection() as connection:
            connection.execute('BEGIN IMMEDIATE')
            while True:
                row = connection.execute('''SELECT * FROM shadow_jobs WHERE run_id=? AND
                    (status='queued' OR (status='retry_wait' AND next_attempt_at<=?) OR
                     (status='running' AND lease_expires_at<=?))
                    ORDER BY sequence LIMIT 1''', (run_id, stamp, stamp)).fetchone()
                if row is None:
                    return None
                if row['status'] == 'running':
                    connection.execute('''UPDATE shadow_attempts SET finished_at=?,
                        state='expired',error_code='stale_lease'
                        WHERE job_id=? AND number=? AND finished_at IS NULL''',
                        (stamp, row['id'], row['total_attempts']))
                if row['attempts'] >= 3:
                    connection.execute('''UPDATE shadow_jobs SET status='failed',
                        error_code='stale_lease',lease_token=NULL,lease_expires_at=NULL,
                        next_attempt_at=NULL WHERE id=?''', (row['id'],))
                    continue
                token = uuid4().hex
                connection.execute('''UPDATE shadow_jobs SET status='running',
                    attempts=attempts+1,total_attempts=total_attempts+1,lease_token=?,
                    lease_expires_at=?,next_attempt_at=NULL,error_code=NULL WHERE id=?''',
                    (token, stamp + lease_seconds, row['id']))
                connection.execute('''INSERT INTO shadow_attempts
                    (job_id,number,started_at,state) VALUES (?,?,?,'running')''',
                    (row['id'], row['total_attempts'] + 1, stamp))
                return dict(id=row['id'], run_id=row['run_id'], case_id=row['case_id'],
                    sequence=row['sequence'], input=json.loads(row['input_json']),
                    input_hash=row['input_hash'], lease_token=token,
                    attempts=row['attempts'] + 1, total_attempts=row['total_attempts'] + 1,
                    lease_expires_at=_iso(stamp + lease_seconds))

    def complete_job(self, job_id, lease_token, result, metadata, now=None):
        stamp = _time(now)
        try:
            if isinstance(result, ValidatedShadow):
                result = result.model_dump(mode='json')
            validated = ValidatedShadow.model_validate(result)
            result_json = _json(validated.model_dump(mode='json'))
        except (ValidationError, ValueError, TypeError, UnicodeError):
            raise ShadowError('invalid_model_output') from None
        metadata_json = _metadata(metadata)
        with self._connection() as connection:
            connection.execute('BEGIN IMMEDIATE')
            changed = connection.execute('''UPDATE shadow_jobs SET status='succeeded',
                result_json=?,metadata_json=?,error_code=NULL,next_attempt_at=NULL,
                lease_token=NULL,lease_expires_at=NULL
                WHERE id=? AND status='running' AND lease_token=? AND lease_expires_at>?''',
                (result_json, metadata_json, job_id, lease_token, stamp)).rowcount
            if changed:
                connection.execute('''UPDATE shadow_attempts SET state='succeeded',finished_at=?
                    WHERE job_id=? AND finished_at IS NULL''', (stamp, job_id))
            return bool(changed)

    def fail_job(self, job_id, lease_token, code, retryable=True, now=None):
        stamp = _time(now)
        code = ShadowError(code).code
        with self._connection() as connection:
            connection.execute('BEGIN IMMEDIATE')
            row = connection.execute('''SELECT attempts,total_attempts FROM shadow_jobs
                WHERE id=? AND status='running' AND lease_token=? AND lease_expires_at>?''',
                (job_id, lease_token, stamp)).fetchone()
            if row is None:
                return False
            will_retry = retryable is True and row['attempts'] < 3
            connection.execute('''UPDATE shadow_jobs SET status=?,error_code=?,
                next_attempt_at=?,lease_token=NULL,lease_expires_at=NULL WHERE id=?''',
                ('retry_wait' if will_retry else 'failed', code,
                 stamp + 2 ** row['attempts'] if will_retry else None, job_id))
            connection.execute('''UPDATE shadow_attempts SET state='failed',error_code=?,
                finished_at=? WHERE job_id=? AND number=?''',
                (code, stamp, job_id, row['total_attempts']))
            return True

    @staticmethod
    def _run(connection, row, include_jobs):
        run = dict(row)
        run['created_at'] = _iso(run['created_at'])
        counts = dict.fromkeys(_STATUSES, 0)
        for count in connection.execute('''SELECT status,count(*) AS count FROM shadow_jobs
                WHERE run_id=? GROUP BY status''', (row['id'],)):
            counts[count['status']] = count['count']
        run['counts'] = counts
        if include_jobs:
            jobs = []
            for item in connection.execute('''SELECT id,case_id,sequence,input_json,input_hash,
                    policy_version,schema_version,status,attempts,total_attempts,error_code,
                    next_attempt_at,result_json,metadata_json FROM shadow_jobs
                    WHERE run_id=? ORDER BY sequence LIMIT 24''', (row['id'],)):
                job = dict(item)
                job['input'] = json.loads(job.pop('input_json'))
                job['result'] = json.loads(job.pop('result_json') or 'null')
                job['metadata'] = json.loads(job.pop('metadata_json'))
                job['next_attempt_at'] = _iso(job['next_attempt_at'])
                jobs.append(job)
            run['jobs'] = jobs
        return run

    def get_run(self, run_id):
        with self._connection() as connection:
            connection.execute('BEGIN')
            row = connection.execute('SELECT * FROM shadow_runs WHERE id=?', (run_id,)).fetchone()
            return None if row is None else self._run(connection, row, True)

    def list_runs(self, limit=20):
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ShadowError('invalid_input')
        with self._connection() as connection:
            connection.execute('BEGIN')
            rows = connection.execute('''SELECT * FROM shadow_runs
                ORDER BY created_at DESC,rowid DESC LIMIT ?''', (limit,)).fetchall()
            return [self._run(connection, row, False) for row in rows]

    def next_run(self, provider='scripted', now=None):
        provider = _provider(provider)
        stamp = _time(now)
        with self._connection() as connection:
            row = connection.execute('''SELECT r.id FROM shadow_runs r
                JOIN shadow_jobs j ON j.run_id=r.id WHERE r.provider=? AND
                (j.status='queued' OR (j.status='retry_wait' AND j.next_attempt_at<=?) OR
                 (j.status='running' AND j.lease_expires_at<=?))
                ORDER BY r.created_at,r.rowid,j.sequence LIMIT 1''',
                (provider, stamp, stamp)).fetchone()
            return None if row is None else row['id']

    def retry_failed(self, run_id):
        with self._connection() as connection:
            connection.execute('BEGIN IMMEDIATE')
            return connection.execute('''UPDATE shadow_jobs SET status='queued',attempts=0,
                error_code=NULL,next_attempt_at=NULL,lease_token=NULL,lease_expires_at=NULL,
                result_json=NULL,metadata_json='{}' WHERE run_id=? AND status='failed' ''',
                (run_id,)).rowcount
