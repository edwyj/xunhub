"""Conservative date evidence for native notices; no clock, I/O or state changes."""
import json
import re
from datetime import datetime, timedelta, timezone

from .notice_intent import classify_notice

CHINA = timezone(timedelta(hours=8))
LOCAL_DATABASE_METHODS = ('wechat_db', 'qq_db')
NATIVE_METHODS = ('onebot', *LOCAL_DATABASE_METHODS)
_CATCHUP_DELAY = timedelta(minutes=5)
_UNDATED_REMINDER_WINDOW = timedelta(minutes=30)
_DATE = re.compile(r'(?<!\d)(?:(20\d{2})[年/\-])?(\d{1,2})[月/\-](\d{1,2})(?:日|号)?(?!\d)')
_RELATIVE = re.compile(r'今天|今日|今晚|明天|明日|后天|昨天|昨日|前天')
_DAYS = {'今天': 0, '今日': 0, '今晚': 0, '明天': 1, '明日': 1,
         '后天': 2, '昨天': -1, '昨日': -1, '前天': -2}


def explicit_date_parts(text):
    """Read literal dates without assigning a year."""
    return {(int(year) if year else None, int(month), int(day))
            for year, month, day in _DATE.findall(text)}


def relative_day_offsets(text):
    return {_DAYS[match[0]] for match in _RELATIVE.finditer(text)}


def wechat_automatic_text(raw):
    """Allow decoded text or the reviewed visible fields of links/miniapps.

    XML titles, quotes and backend metadata are not automatically trusted.
    The card parser must explicitly attest that only visible fields survived.
    """
    if not isinstance(raw, dict) or raw.get('decoded') is not True:
        return False
    local_type = raw.get('local_type')
    if isinstance(local_type, bool) or not isinstance(local_type, int) or local_type < 0:
        return False
    kind = local_type & 0xffffffff
    return kind == 1 or (kind == 49 and raw.get('card_type') in ('5', '33', '36')
                          and raw.get('card_text_parsed') is True)


def qq_automatic_text(raw, completeness):
    return (completeness == 'full' and isinstance(raw, dict)
            and raw.get('decoded') is True and raw.get('text_complete') is True
            and type(raw.get('msg_type')) is int and raw['msg_type'] == 2)


def _aware(value):
    parsed = datetime.fromisoformat(value) if isinstance(value, str) else value
    if not isinstance(parsed, datetime) or parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError('An aware timestamp is required')
    return parsed.astimezone(CHINA)


def native_catchup(original_timestamp, observed_at):
    """Mark delayed intake without guessing when the client was offline."""
    try:
        return _aware(observed_at) - _aware(original_timestamp) >= _CATCHUP_DELAY
    except (TypeError, ValueError, OverflowError):
        return False


def temporal_validity(content, original_timestamp, now, deadline=None, *, limit_undated_age=False):
    """Return (may_be_current, review_note), without inventing a cutoff time.

    A confirmed future cutoff is stronger evidence than the message's age.
    Otherwise relative days belong to the original sender's date. Multiple
    dates cannot establish the effective requirement of a cross-day backfill.
    """
    clock = _aware(now)
    if deadline:
        try:
            if _aware(deadline) <= clock:
                return False, '原文所述截止时间已过，保留记录供核对'
            return True, ''
        except (TypeError, ValueError, OverflowError):
            return False, '截止时间无效，需核对原文'
    if original_timestamp is None:
        return False, '缺少可靠原消息时间，无法确认通知当前有效'
    try:
        original = _aware(original_timestamp)
    except (TypeError, ValueError, OverflowError):
        return False, '原消息时间无效，需核对原文'
    if original.date() > clock.date():
        return False, '原消息日期晚于当前日期，需核对时间'
    dates = set()
    try:
        for year, month, day in explicit_date_parts(content):
            dates.add(datetime(year or original.year, month, day, tzinfo=CHINA).date())
        dates.update((original + timedelta(days=offset)).date() for offset in relative_day_offsets(content))
    except (ValueError, OverflowError):
        return False, '原文日期无效，需人工核对'
    if len(dates) == 1:
        if next(iter(dates)) < clock.date():
            return False, '原文所指日期已过，保留记录供核对，不自动提醒'
        return True, ''
    if original.date() == clock.date():
        if limit_undated_age and clock - original >= _UNDATED_REMINDER_WINDOW:
            return False, '消息补入或等待提醒已满30分钟，缺少明确有效时间，请核对原文'
        return True, ''
    if dates:
        return False, '跨日消息涉及多个日期，无法确认当前有效要求，请核对原文'
    return False, '消息跨日补入且有效日期不明确，请核对原文'


def automatic_reminder_current(event_json, candidate_json, now_iso):
    """SQLite predicate; malformed persisted evidence cannot break a whole query.

    Explicit user snoozes are handled by the caller outside this automatic
    predicate. Manual/notification/demo inputs keep their existing semantics.
    """
    try:
        event, candidate = json.loads(event_json), json.loads(candidate_json)
        if not isinstance(event, dict) or not isinstance(candidate, dict):
            return 0
        clock = _aware(now_iso)
        if candidate.get('priority') != 'immediate':
            return 0
        raw = event.get('raw', {})
        if not isinstance(raw, dict) or raw.get('historical_sample') is True or raw.get('sample_only') is True:
            return 0
        method = event.get('capture_method')
        if method == 'qq_db' and not qq_automatic_text(raw, event.get('completeness')):
            return 0
        if (method == 'qq_db' and event.get('original_timestamp') is not None
                and _aware(event['original_timestamp']) > clock + timedelta(seconds=5)):
            return 0
        text = event.get('content')
        if isinstance(text, str) and classify_notice(text).kind in ('question', 'feedback'):
            return 0
        deadline = candidate.get('deadline')
        if deadline is not None and not isinstance(deadline, str):
            return 0
        if method == 'wechat_db':
            if not wechat_automatic_text(raw):
                return 0
            if raw['local_type'] & 0xffffffff == 49:
                # A cached card candidate may predate the visible-field-only
                # policy. Its deadline cannot renew an old card's validity.
                deadline = None
        if deadline and _aware(deadline) <= clock:
            return 0
        if method in NATIVE_METHODS:
            if not isinstance(event.get('content'), str):
                return 0
            if method in LOCAL_DATABASE_METHODS and not event['content'].strip():
                return 0
            if event.get('original_timestamp') is not None:
                _aware(event['original_timestamp'])
            current, _ = temporal_validity(event['content'], event.get('original_timestamp'), clock, deadline,
                                           limit_undated_age=method in LOCAL_DATABASE_METHODS)
            return int(current)
        return int(method in ('manual', 'notification', 'demo'))
    except (TypeError, ValueError, KeyError, OverflowError):
        return 0
