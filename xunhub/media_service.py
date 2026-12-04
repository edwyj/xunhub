"""Resolve, decrypt and OCR locally bound images, with per-file result caching.

No client process is opened here: WeChat decryption runs in a short-lived
helper child. OCR text is stored per message/index/file-hash and never feeds
rule items or reminders.
"""
import hashlib
import json
import re
import sqlite3
import sys
import threading
from dataclasses import dataclass
from datetime import datetime, timezone, timedelta
from pathlib import Path
import os
import time
import uuid

from .digest_policy import attachment_policy
from .media_helper import MediaHelper
from .media_ocr import OcrError
from .media_refs import resolve_media
from .models import MediaRef
from .wechat_dat import image_magic

SCHEMA = '''
CREATE TABLE IF NOT EXISTS media_ocr (
    message_id TEXT NOT NULL,
    media_index INTEGER NOT NULL,
    file_sha256 TEXT NOT NULL,
    status TEXT NOT NULL,
    result_json TEXT NOT NULL,
    source_size INTEGER,
    source_mtime_ns INTEGER,
    attempts INTEGER NOT NULL DEFAULT 0,
    attempted_epoch REAL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (message_id, media_index, file_sha256)
);
CREATE INDEX IF NOT EXISTS idx_media_ocr_lookup ON media_ocr(message_id, media_index);
'''

_CONTENT_TYPES = {'jpeg': 'image/jpeg', 'png': 'image/png', 'gif': 'image/gif', 'webp': 'image/webp'}
_READY = ('ready', 'preview_only', 'thumb_only')
_RETRY_SECONDS = 600.0
_SCAN_DAYS = 7
_HELPER_TIMEOUT = 120


@dataclass(frozen=True)
class MediaRead:
    status: str
    data: bytes | None = None
    content_type: str | None = None
    tier: str | None = None
    sha256: str | None = None


def default_media_tmp_root():
    base = Path(os.environ.get('LOCALAPPDATA') or Path.home())
    return base / 'XunHub' / 'media-tmp'


def sweep_media_roots(*roots, now=None, max_age=600.0):
    """Delete stale temp files left by crashes; directories are left alone."""
    current = time.time() if now is None else float(now)
    removed = 0
    for root in roots:
        try:
            entries = list(Path(root).iterdir())
        except OSError:
            continue
        for entry in entries:
            try:
                if entry.is_file() and current - entry.stat().st_mtime > max_age:
                    entry.unlink()
                    removed += 1
            except OSError:
                continue
    return removed


def default_evidence_root():
    base = Path(os.environ.get('LOCALAPPDATA') or Path.home())
    return base / 'XunHub' / 'ocr-evidence'


def _source_id(platform, account_id, kind, target_id):
    if platform == 'qq':
        return (f'qq:{target_id}' if kind == 'group'
                else f'qq:direct:{account_id}:{target_id}')
    identity = json.dumps([account_id, target_id], ensure_ascii=False, separators=(',', ':'))
    return 'wechat-db:' + hashlib.sha256(identity.encode()).hexdigest()


def _scope_hash(platform, account_id, kind, target_id):
    payload = json.dumps([platform, account_id, kind, target_id],
                         ensure_ascii=False, separators=(',', ':'))
    return hashlib.sha256(payload.encode()).hexdigest()


def _binding_account_dir(settings):
    try:
        path = Path(settings.wechat_database.binding_file)
        data = json.loads(path.read_text(encoding='utf-8-sig'))
        account = data.get('account_dir')
        return Path(account) if isinstance(account, str) and account else None
    except (OSError, ValueError, TypeError):
        return None


class MediaService:
    def __init__(self, store, settings, *, ocr=None, decrypt_runner=None, clock=None,
                 qq_account_dir=None, wechat_account_dir=None, media_tmp_root=None,
                 evidence_root=None, helper_factory=None):
        self.store, self.settings = store, settings
        self.ocr = ocr
        self._decrypt = decrypt_runner
        self._helper_factory = helper_factory or (lambda account: MediaHelper(account))
        self._helper = None
        self._helper_lock = threading.Lock()
        self._backfill_at = 0.0
        self._backfilled = False
        self._clock = clock or time.time
        if qq_account_dir is not None:
            self.qq_account_dir = Path(qq_account_dir)
        else:
            configured = getattr(settings.qq_database, 'account_dir', '') if settings else ''
            self.qq_account_dir = Path(configured) if configured else None
        if wechat_account_dir is not None:
            self.wechat_account_dir = Path(wechat_account_dir)
        else:
            self.wechat_account_dir = _binding_account_dir(settings) if settings else None
        self.media_tmp_root = Path(media_tmp_root) if media_tmp_root else default_media_tmp_root()
        self.evidence_root = Path(evidence_root) if evidence_root else default_evidence_root()
        with store.connection() as db:
            db.executescript(SCHEMA)

    # -- lookups -------------------------------------------------------
    def _event(self, message_id):
        with self.store.connection() as db:
            row = db.execute('SELECT event_json FROM messages WHERE id=?', (message_id,)).fetchone()
        if row is None:
            return None
        try:
            event = json.loads(row['event_json'])
        except (TypeError, ValueError):
            return None
        return event if isinstance(event, dict) else None

    @staticmethod
    def _refs(event):
        refs = []
        for index, attachment in enumerate((event or {}).get('attachments') or []):
            if not isinstance(attachment, dict):
                continue
            media = attachment.get('media')
            if not isinstance(media, dict):
                continue
            try:
                refs.append((index, MediaRef.model_validate(media)))
            except ValueError:
                continue
        return refs

    def _lookup(self, ref):
        return resolve_media(ref, qq_account_dir=self.qq_account_dir,
                             wechat_account_dir=self.wechat_account_dir)

    def exists(self, message_id):
        return self._event(message_id) is not None

    def has_ref(self, message_id, index):
        return index in dict(self._refs(self._event(message_id)))

    # -- cached results ------------------------------------------------
    def _rows(self, message_id, index):
        with self.store.connection() as db:
            return db.execute('SELECT * FROM media_ocr WHERE message_id=? AND media_index=? '
                              'ORDER BY created_at DESC, rowid DESC', (message_id, index)).fetchall()

    def _latest(self, message_id, index):
        rows = self._rows(message_id, index)
        return rows[0] if rows else None

    @staticmethod
    def _result(row):
        try:
            return json.loads(row['result_json'])
        except (TypeError, ValueError):
            return {}

    # -- bytes ---------------------------------------------------------
    def _load(self, ref, lookup, *, force=False):
        if lookup.path is None:
            return lookup.status, None
        if ref.platform == 'qq':
            try:
                data = lookup.path.read_bytes()
            except OSError:
                return 'missing', None
        else:
            self.media_tmp_root.mkdir(parents=True, exist_ok=True)
            out = self.media_tmp_root / (uuid.uuid4().hex + '.bin')
            try:
                if self._decrypt is not None:
                    result = self._decrypt(self.wechat_account_dir, lookup.path, out)
                else:
                    result = self._helper_request(lookup.path, out, force=force)
                if result.get('status') != 'ok' or not out.is_file():
                    return str(result.get('status') or 'decrypt_failed'), None
                data = out.read_bytes()
            finally:
                try:
                    out.unlink()
                except OSError:
                    pass
        if image_magic(data) == 'wxgf':
            return 'unsupported', None
        if image_magic(data) is None:
            return 'unsupported', None
        return 'ok', data

    def _helper_request(self, dat_path, out_path, *, force=False):
        if self.wechat_account_dir is None or not self.wechat_account_dir.is_dir():
            return {'status': 'key_unavailable'}
        with self._helper_lock:
            if self._helper is None:
                try:
                    self._helper = self._helper_factory(self.wechat_account_dir)
                except Exception:
                    return {'status': 'key_unavailable'}
            try:
                return self._helper.request(dat_path, out_path, force=force)
            except Exception:
                self._helper = None
                return {'status': 'decrypt_failed'}

    def close(self):
        with self._helper_lock:
            helper, self._helper = self._helper, None
        if helper is not None:
            try:
                helper.close()
            except Exception:
                pass

    def read(self, message_id, index):
        event = self._event(message_id)
        refs = dict(self._refs(event))
        ref = refs.get(index)
        if ref is None:
            return MediaRead('missing')
        lookup = self._lookup(ref)
        if lookup.status not in _READY:
            return MediaRead(lookup.status, tier=lookup.tier)
        status, data = self._load(ref, lookup)
        if status != 'ok':
            return MediaRead(status, tier=lookup.tier)
        return MediaRead('ready', data, _CONTENT_TYPES.get(image_magic(data)), lookup.tier,
                         hashlib.sha256(data).hexdigest())

    # -- OCR -----------------------------------------------------------
    _TERMINAL = ('unsupported', 'key_unavailable', 'decrypt_invalid', 'decrypt_failed',
                 'missing', 'too_large', 'ambiguous')

    def media_list(self, message_id):
        event = self._event(message_id)
        items = []
        for index, ref in self._refs(event):
            lookup = self._lookup(ref)
            status = lookup.status
            latest = self._latest(message_id, index)
            ocr_state, text = 'none', None
            if latest is not None:
                result = self._result(latest)
                attempt = latest['status']
                if attempt == 'ready':
                    ocr_state, text = 'ready', result.get('text')
                elif attempt == 'failed':
                    ocr_state = 'failed'
                elif attempt in self._TERMINAL:
                    ocr_state = attempt if attempt != 'missing' else 'none'
                    if attempt != 'key_unavailable' or status in _READY:
                        status = attempt
            items.append(dict(index=index, md5=ref.md5, status=status, tier=lookup.tier,
                              ocr=ocr_state, text=text))
        return items

    def ocr_result(self, message_id, index):
        latest = self._latest(message_id, index)
        if latest is None:
            return {'index': index, 'status': 'none'}
        result = self._result(latest)
        return {'index': index, 'status': latest['status'], 'text': result.get('text'),
                'tier': result.get('tier')}

    def _record(self, message_id, index, sha, status, result, lookup, attempts):
        now = self._clock()
        stamp = datetime.fromtimestamp(now, timezone.utc).isoformat()
        size = mtime = None
        if lookup.path is not None:
            try:
                info = lookup.path.stat()
                size, mtime = info.st_size, info.st_mtime_ns
            except OSError:
                pass
        with self.store.connection() as db:
            db.execute('''INSERT INTO media_ocr(message_id,media_index,file_sha256,status,
                              result_json,source_size,source_mtime_ns,attempts,attempted_epoch,created_at)
                          VALUES(?,?,?,?,?,?,?,?,?,?)
                          ON CONFLICT(message_id,media_index,file_sha256) DO UPDATE SET
                              status=excluded.status,result_json=excluded.result_json,
                              source_size=excluded.source_size,source_mtime_ns=excluded.source_mtime_ns,
                              attempts=excluded.attempts,attempted_epoch=excluded.attempted_epoch''',
                       (message_id, index, sha, status,
                        json.dumps(result, ensure_ascii=False), size, mtime, attempts, now, stamp))

    def run_ocr(self, message_id, index, *, manual=False):
        event = self._event(message_id)
        refs = dict(self._refs(event))
        ref = refs.get(index)
        if ref is None:
            return {'index': index, 'status': 'missing'}
        lookup = self._lookup(ref)
        if lookup.status not in _READY:
            return {'index': index, 'status': lookup.status, 'tier': lookup.tier}
        latest = self._latest(message_id, index)
        now = self._clock()
        if latest is not None and not manual:
            if latest['status'] in ('failed', 'key_unavailable'):
                attempted = latest['attempted_epoch']
                if isinstance(attempted, (int, float)) and now - attempted < _RETRY_SECONDS:
                    return self.ocr_result(message_id, index)
            if latest['status'] == 'ready' and self._fingerprint_matches(latest, lookup.path):
                return self.ocr_result(message_id, index)
        status, data = self._load(ref, lookup, force=manual)
        if status != 'ok':
            self._record(message_id, index, 'unread:' + status, status,
                         {'status': status, 'tier': lookup.tier}, lookup, 1)
            return {'index': index, 'status': status, 'tier': lookup.tier}
        sha = hashlib.sha256(data).hexdigest()
        existing = next((row for row in self._rows(message_id, index)
                         if row['file_sha256'] == sha and row['status'] == 'ready'), None)
        if existing is not None:
            result = self._result(existing)
            return {'index': index, 'status': 'ready', 'text': result.get('text'),
                    'tier': result.get('tier')}
        if self.ocr is None:
            return {'index': index, 'status': 'ocr_unavailable', 'tier': lookup.tier}
        try:
            text = self.ocr.recognize(data)
        except OcrError as error:
            self._record(message_id, index, sha, 'failed',
                         {'status': 'failed', 'code': error.code, 'tier': lookup.tier}, lookup, 1)
            return {'index': index, 'status': 'failed', 'code': error.code, 'tier': lookup.tier}
        self._record(message_id, index, sha, 'ready',
                     {'status': 'ready', 'text': text, 'tier': lookup.tier}, lookup, 1)
        return {'index': index, 'status': 'ready', 'text': text, 'tier': lookup.tier}

    @staticmethod
    def _fingerprint_matches(row, path):
        if path is None:
            return False
        try:
            info = path.stat()
        except OSError:
            return False
        return (row['source_size'] == info.st_size
                and row['source_mtime_ns'] == info.st_mtime_ns)

    # -- batch ---------------------------------------------------------
    def _policies(self):
        with self.store.connection() as db:
            targets = db.execute('SELECT platform,account_id,kind,target_id '
                                 'FROM monitor_targets WHERE enabled=1').fetchall()
            try:
                preferences = {row['scope']: row['attachment_policy'] for row in
                               db.execute('SELECT scope,attachment_policy FROM local_digest_preferences')}
            except sqlite3.OperationalError:
                preferences = {}
        policies = {}
        for row in targets:
            source = _source_id(row['platform'], row['account_id'], row['kind'], row['target_id'])
            configured = preferences.get(_scope_hash(row['platform'], row['account_id'],
                                                     row['kind'], row['target_id']))
            policies[source] = attachment_policy(configured)
        return policies

    def _helper_names(self, md5s=None):
        if self.wechat_account_dir is None or not self.wechat_account_dir.is_dir():
            return {}
        with self._helper_lock:
            if self._helper is None:
                try:
                    self._helper = self._helper_factory(self.wechat_account_dir)
                except Exception:
                    return {}
            try:
                return self._helper.names(md5s) or {}
            except Exception:
                self._helper = None
                return {}

    def backfill_media(self):
        """Bind stored WeChat image events, including correcting stale containers."""
        now = self._clock()
        if self._backfilled or now - self._backfill_at < _RETRY_SECONDS:
            return 0
        self._backfill_at = now
        entries = []
        with self.store.connection() as db:
            rows = db.execute("SELECT id, event_json FROM messages "
                              "WHERE json_extract(event_json,'$.platform')='wechat' "
                              "AND json_array_length(event_json,'$.attachments')>0").fetchall()
        for row in rows:
            try:
                event = json.loads(row['event_json'])
            except (TypeError, ValueError):
                continue
            attachments = event.get('attachments') or []
            images = [item for item in attachments if isinstance(item, dict)
                      and item.get('kind') == 'image']
            if len(images) != 1:
                continue
            attachment = images[0]
            media = attachment.get('media') if isinstance(attachment.get('media'), dict) else None
            if media and media.get('md5'):
                entries.append((row['id'], event, attachment, media['md5'], media))
                continue
            content = event.get('content')
            match = re.search(r'md5="([0-9a-f]{32})"', content) if isinstance(content, str) else None
            if match:
                entries.append((row['id'], event, attachment, match.group(1), None))
        if not entries:
            self._backfilled = True
            return 0
        bindings = self._helper_names(sorted({md5 for _, _, _, md5, _ in entries}))
        if not bindings:
            return 0
        changed = 0
        with self.store.connection() as db:
            for message_id, event, attachment, md5, current in entries:
                binding = bindings.get(md5)
                if not binding or not binding.get('container'):
                    continue
                value = {'kind': 'image', 'platform': 'wechat', 'md5': md5,
                         'container': binding.get('container', ''),
                         'file_name': binding.get('file_name', '')}
                if current == value:
                    continue
                attachment['media'] = value
                db.execute('UPDATE messages SET event_json=? WHERE id=?',
                           (json.dumps(event, ensure_ascii=False), message_id))
                changed += 1
        if changed or entries:
            self._backfilled = True
        return changed

    def run_batch(self, limit=20):
        self.backfill_media()
        policies = self._policies()
        if not policies:
            return 0
        cutoff = datetime.now(timezone.utc) - timedelta(days=_SCAN_DAYS)
        cutoff_iso = cutoff.isoformat()
        with self.store.connection() as db:
            rows = db.execute('''SELECT id, source_id FROM messages
                                 WHERE json_array_length(event_json,'$.attachments')>0
                                   AND julianday(coalesce(json_extract(event_json,'$.original_timestamp'),
                                        json_extract(event_json,'$.observed_at'))) >= julianday(?)
                                 ORDER BY coalesce(json_extract(event_json,'$.original_timestamp'),
                                        json_extract(event_json,'$.observed_at')), id''',
                              (cutoff_iso,)).fetchall()
        done = 0
        no_key = False
        for row in rows:
            if done >= limit:
                break
            source = row['source_id']
            if source not in policies or policies[source] == 'text_only':
                continue
            event = self._event(row['id'])
            for index, ref in self._refs(event):
                if done >= limit:
                    break
                if no_key and ref.platform == 'wechat':
                    continue
                lookup = self._lookup(ref)
                if lookup.status not in _READY:
                    continue
                latest = self._latest(row['id'], index)
                if latest is not None:
                    if latest['status'] == 'unsupported':
                        continue
                    if latest['status'] == 'ready' and self._fingerprint_matches(latest, lookup.path):
                        continue
                    if (latest['status'] != 'ready'
                            and isinstance(latest['attempted_epoch'], (int, float))
                            and self._clock() - latest['attempted_epoch'] < _RETRY_SECONDS):
                        continue
                try:
                    result = self.run_ocr(row['id'], index)
                except Exception:
                    result = None
                if isinstance(result, dict) and result.get('status') == 'key_unavailable':
                    no_key = True
                done += 1
        return done
