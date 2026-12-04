"""Exact repost evidence, never fuzzy matching or a card-title identity."""
import hashlib
import json
from datetime import datetime, timedelta, timezone
from .notice_validity import qq_automatic_text

CHINA = timezone(timedelta(hours=8))
REPOST_SECONDS = 180


def _identifier(value):
    return (isinstance(value, int) and not isinstance(value, bool) and value > 0
            or isinstance(value, str) and len(value) <= 32 and value.isascii() and value.isdigit()
            and int(value) > 0)


def duplicate_notice_key(event):
    if not isinstance(event, dict):
        return None
    raw = event.get('raw')
    method = event.get('capture_method')
    if (event.get('platform') != 'qq' or method not in ('onebot', 'qq_db')
            or event.get('completeness') != 'full' or event.get('attachments')
            or event.get('reply_to') or not isinstance(raw, dict)
            or raw.get('historical_sample') is True or raw.get('sample_only') is True):
        return None
    account, sender = ((raw.get('account_id'), raw.get('sender_id')) if method == 'qq_db'
                       else (raw.get('self_id'), raw.get('user_id')))
    if not _identifier(account) or not _identifier(sender):
        return None
    if method == 'qq_db':
        if not qq_automatic_text(raw, event.get('completeness')):
            return None
    else:
        segments = raw.get('message')
        if (not isinstance(segments, list) or not segments or any(
                not isinstance(segment, dict) or segment.get('type') != 'text'
                or not isinstance(segment.get('data'), dict)
                or not isinstance(segment['data'].get('text'), str) for segment in segments)):
            return None
    content, source = event.get('content'), event.get('source_id')
    if not isinstance(content, str) or not content.strip() or not isinstance(source, str) or not source:
        return None
    try:
        original = datetime.fromisoformat(event['original_timestamp'])
        if original.tzinfo is None or original.utcoffset() is None:
            return None
        day = original.astimezone(CHINA).date().isoformat()
    except (KeyError, TypeError, ValueError, OverflowError):
        return None
    value = [str(account), source, str(sender),
             day, content]
    return hashlib.sha256(json.dumps(value, ensure_ascii=False).encode()).hexdigest()


def same_repost_window(first, second):
    try:
        left = datetime.fromisoformat(first['original_timestamp'])
        right = datetime.fromisoformat(second['original_timestamp'])
        return abs((left - right).total_seconds()) <= REPOST_SECONDS
    except (KeyError, TypeError, ValueError, OverflowError):
        return False
