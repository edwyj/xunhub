"""Visible fields from QQ JSON cards, independently decoded without URL access."""
import json
import math
import unicodedata
from urllib.parse import urlsplit


MAX_CARD_BYTES = 65536
MAX_CARD_DEPTH = 16
MAX_CARD_NODES = 2048
_TRUNCATED = '…（已截断）'
_SCHEMAS = {
    'com.tencent.structmsg': ('news', 'news', 'link', 'title', 'desc', ('jumpUrl',)),
    'com.tencent.miniapp_01': ('view_8C8E89B49BE609866298ADDFF2DBABA4',
                              'detail_1', 'miniapp', 'desc', None, ('qqdocurl',)),
    'com.tencent.feed.lua': ('feed', 'feed', 'feed', 'title', 'forwardMessage',
                             ('jumpUrl', 'pcJumpUrl', 'legacyUrl')),
}


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('duplicate_key')
        result[key] = value
    return result


def _invalid_constant(_value):
    raise ValueError('nonfinite_number')


def _bounded_tree(value):
    # Count keys as well as values, and count the JSON root as depth one.
    pending = [(value, 1)]
    nodes = 0
    while pending:
        item, depth = pending.pop()
        nodes += 1
        if nodes > MAX_CARD_NODES or depth > MAX_CARD_DEPTH:
            return False
        if isinstance(item, str):
            for char in item:
                if (0xD800 <= ord(char) <= 0xDFFF or
                        unicodedata.category(char) == 'Cc' and char not in '\t\r\n'):
                    return False
        elif isinstance(item, float) and not math.isfinite(item):
            return False
        elif isinstance(item, dict):
            pending.extend((key, depth + 1) for key in item)
            pending.extend((child, depth + 1) for child in item.values())
        elif isinstance(item, list):
            pending.extend((child, depth + 1) for child in item)
    return True


def _text(value, limit, *, multiline=False):
    if not isinstance(value, str):
        return None
    if multiline:
        lines = value.replace('\r\n', '\n').replace('\r', '\n').split('\n')
        value = '\n'.join(' '.join(line.split()) for line in lines).strip()
    else:
        value = ' '.join(value.split())
    if len(value) > limit:
        value = value[:limit - len(_TRUNCATED)] + _TRUNCATED
    return value


def _safe_url(value):
    if not isinstance(value, str) or not value or len(value) > 4096:
        return None
    if any(char.isspace() or unicodedata.category(char) == 'Cc' for char in value):
        return None
    if '\\' in value:
        return None
    try:
        parsed = urlsplit(value)
        if (parsed.scheme.lower() not in ('http', 'https') or not parsed.hostname or
                parsed.username is not None or parsed.password is not None):
            return None
        # Accessing port also validates malformed and out-of-range ports.
        parsed.port
    except ValueError:
        return None
    return value


def parse_qq_json_card(payload: bytes) -> dict | None:
    """Return a supported preview or None; never expand encodings or fetch URLs."""
    if not isinstance(payload, bytes) or len(payload) > MAX_CARD_BYTES:
        return None
    try:
        value = json.loads(payload.decode('utf-8', errors='strict'),
                           object_pairs_hook=_unique_object,
                           parse_constant=_invalid_constant)
    except (ValueError, UnicodeDecodeError, RecursionError):
        return None
    if not _bounded_tree(value) or not isinstance(value, dict):
        return None
    app = value.get('app')
    if not isinstance(app, str) or app not in _SCHEMAS:
        return None
    view, schema, kind, title_field, description_field, urls = _SCHEMAS[app]
    if value.get('view') != view:
        return None
    meta = value.get('meta')
    fields = meta.get(schema) if isinstance(meta, dict) else None
    if not isinstance(fields, dict):
        return None
    title = _text(fields.get(title_field), 240)
    description = (_text(fields.get(description_field, ''), 2000, multiline=True)
                   if description_field else '')
    if not title or description is None:
        return None
    result = {'kind': kind, 'title': title, 'description': description}
    for field in urls:
        url = _safe_url(fields.get(field))
        if url is not None:
            result['url'] = url
            break
    if kind == 'miniapp':
        app_name = _text(fields.get('title'), 240)
        if app_name:
            result['app_name'] = app_name
    return result
