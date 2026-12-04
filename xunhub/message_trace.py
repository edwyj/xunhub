"""Bounded, read-only metadata for one retained message and its reminders."""
import json
import re
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path

from .message_display import event_display, presentation_candidate


def _object(value):
    try:
        parsed = json.loads(value)
        return parsed if isinstance(parsed, dict) else {}
    except (TypeError, ValueError, RecursionError):
        return {}


def _text(value, limit=200):
    return value[:limit] if isinstance(value, str) else None


def _time(value):
    if not isinstance(value, str) or len(value) > 80:
        return None
    try:
        parsed = datetime.fromisoformat(value)
        return parsed.isoformat() if parsed.tzinfo is not None and parsed.utcoffset() is not None else None
    except (ValueError, OverflowError):
        return None


def _error_type(value):
    return value if isinstance(value, str) and re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]{0,79}', value) else None


def _state(value, allowed):
    return value if isinstance(value, str) and value in allowed else 'unknown'


def _rows(db, query, parameters=()):
    # Optional desktop/history tables may not exist in a retained older store.
    try:
        return [dict(row) for row in db.execute(query, parameters).fetchall()]
    except sqlite3.DatabaseError:
        return None


def _attempts(db, reminder_id):
    rows = _rows(db, '''SELECT id,status,attempt_number,attempted_at,submitted_at,retry_after,error_type
        FROM desktop_notification_attempts WHERE reminder_id=?
        ORDER BY attempt_number DESC,id DESC LIMIT 50''', (reminder_id,))
    if rows is None:
        return None
    return [{
        'id': _text(row['id']),
        'status': _state(row['status'], ('attempt', 'failed', 'submitted')),
        'attempt_number': row['attempt_number'] if type(row['attempt_number']) is int and row['attempt_number'] > 0 else None,
        'attempted_at': _time(row['attempted_at']),
        'submitted_at': _time(row['submitted_at']),
        'retry_after': _time(row['retry_after']),
        'error_type': _error_type(row['error_type']),
    } for row in rows]


def _suppression(db, reminder_id):
    rows = _rows(db, '''SELECT representative_reminder_id,reason,created_at
        FROM desktop_notification_suppressions WHERE reminder_id=? LIMIT 1''', (reminder_id,))
    if not rows:
        return None
    row = rows[0]
    target = _rows(db, 'SELECT item_id FROM reminders WHERE id=? LIMIT 1',
                   (row['representative_reminder_id'],))
    return {
        'representative_reminder_id': _text(row['representative_reminder_id']),
        'representative_item_id': _text(target[0]['item_id']) if target else None,
        'reason': _state(row['reason'], ('same_sender_same_source_short_repost',)),
        'created_at': _time(row['created_at']),
    }


def _reminders(db, item_id):
    if item_id is None:
        return []
    rows = _rows(db, '''SELECT id,due_at,status FROM reminders WHERE item_id=?
        ORDER BY created_at DESC,id DESC LIMIT 50''', (item_id,))
    if rows is None:
        return None
    return [{
        'id': _text(row['id']), 'due_at': _time(row['due_at']),
        'status': _state(row['status'], ('pending', 'cancelled')),
        'desktop_attempts': _attempts(db, row['id']),
        'suppression': _suppression(db, row['id']),
    } for row in rows]


def _reply(db, message, event):
    external = event.get('reply_to')
    if not isinstance(external, str) or not external or len(external) > 200:
        return None
    targets = _rows(db, '''SELECT id,event_json FROM messages
        WHERE source_id=? AND external_id COLLATE BINARY=? AND id!=? LIMIT 2''',
        (message['source_id'], external, message['id']))
    if not targets or len(targets) != 1:
        return None
    target = targets[0]
    target_event = _object(target['event_json'])
    items = _rows(db, 'SELECT id,candidate_json FROM items WHERE message_id=? LIMIT 1', (target['id'],))
    candidate = _object(items[0]['candidate_json']) if items else {}
    preview = event_display(target_event)
    if preview:
        candidate = presentation_candidate(candidate, target_event, qq=preview)
    return {
        'message_id': _text(target['id']), 'item_id': _text(items[0]['id']) if items else None,
        'title': _text(candidate.get('title'), 60) or _text(preview.text if preview else target_event.get('content'), 60),
        'original_at': _time(target_event.get('original_timestamp')),
    }


def message_trace(store, message_id: str) -> dict | None:
    """Never migrate, analyze, claim, submit, acknowledge or mutate evidence."""
    with closing(sqlite3.connect(Path(store.path).resolve().as_uri() + '?mode=ro', uri=True, timeout=2)) as db:
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA query_only=ON')
        db.execute('BEGIN')
        messages = _rows(db, 'SELECT * FROM messages WHERE id=? LIMIT 1', (message_id,))
        if not messages:
            return None
        message = messages[0]
        event = _object(message.get('event_json'))
        raw = event.get('raw') if isinstance(event.get('raw'), dict) else {}
        sources = _rows(db, 'SELECT name,platform FROM sources WHERE id=? LIMIT 1', (message.get('source_id'),))
        source = sources[0] if sources else {}
        items = _rows(db, 'SELECT id,status,candidate_json FROM items WHERE message_id=? LIMIT 1', (message_id,))
        item = items[0] if items else None
        candidate = _object(item['candidate_json']) if item else {}
        history = _rows(db, '''SELECT created_at FROM item_history
            WHERE item_id=? AND reason='user_state_change' ORDER BY rowid DESC LIMIT 1''',
            (item['id'],)) if item else None
        return {
            'message_id': _text(message['id']),
            'source_name': _text(event.get('source_name'), 120) or _text(source.get('name'), 120),
            'platform': _state(event.get('platform') or source.get('platform'), ('wechat', 'qq', 'dingtalk', 'manual')),
            'historical_sample': raw.get('historical_sample') is True,
            'original_at': _time(event.get('original_timestamp')),
            'observed_at': _time(event.get('observed_at')),
            'saved_at': _time(message.get('created_at')),
            'analysis': {
                'status': _state(message.get('processing_status'), ('pending', 'done', 'failed')),
                'finished_at': _time(message.get('analysis_finished_at')),
                'error_type': _error_type(message.get('processing_error')),
            },
            'item': {
                'id': _text(item['id']),
                'status': _state(item['status'], ('new', 'acknowledged', 'done', 'dismissed', 'snoozed', 'withdrawn')),
                'priority': candidate.get('priority') if candidate.get('priority') in ('immediate', 'digest') else None,
            } if item else None,
            'reminders': _reminders(db, item['id'] if item else None),
            'last_user_action_at': _time(history[0]['created_at']) if history else None,
            'reply_to': _reply(db, message, event),
        }
