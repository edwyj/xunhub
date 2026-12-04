"""Prepare readable messages without changing the stored capture or its analysis."""

import base64
from dataclasses import dataclass

from .adapters.qq_database import GENERIC_LABELS, MAX_CONTENT, MAX_RAW_BODY_BYTES, _BodyDecoder
from .wechat_display import presentation_candidate as wechat_candidate


QQ_PLACEHOLDERS = tuple(f'[{label}]' for label in GENERIC_LABELS)
_DECORATION_WARNINGS = frozenset((
    '当前消息可能不完整，需核对原文',
    '附件尚未解析，要求和截止时间可能藏在附件中',
    'QQ内容尚未完整解析，需核对原文，不自动提醒',
))


@dataclass(frozen=True)
class QQDisplay:
    text: str
    omitted_attachments: frozenset[int]
    removable_markers: tuple[str, ...]
    all_text_visible: bool
    has_unreadable_content: bool


def qq_display(text, attachments, encoded, *, truncated, has_reply=False, msg_type=2):
    """Match captured wire parts to stored text before simplifying placeholders."""
    if (not isinstance(text, str) or not any(mark in text for mark in QQ_PLACEHOLDERS)
            or not isinstance(encoded, str) or truncated or len(encoded) > 4 * ((MAX_RAW_BODY_BYTES + 2) // 3)):
        return None
    try:
        data = base64.b64decode(encoded, validate=True)
    except ValueError:
        return None
    if len(data) > MAX_RAW_BODY_BYTES:
        return None
    decoder = _BodyDecoder()
    decoder.parse(data)
    if msg_type != 2 or has_reply:
        decoder.placeholder(decorative=msg_type == 2 and has_reply)
    if (not decoder.generic_parts or len(decoder.attachments) != attachments
            or ''.join(decoder.parts) != text):
        return None
    visible = ''.join(part for index, part in enumerate(decoder.parts) if index not in decoder.generic_parts)
    removable = tuple(mark for mark in QQ_PLACEHOLDERS if mark in text and mark not in visible)
    complete = (bool(visible.strip()) and decoder.decoded and not decoder.has_other_placeholders
                and not decoder.card_previews and decoder.length < MAX_CONTENT)
    return QQDisplay(visible, frozenset(decoder.decorative_attachments), removable, complete,
                     decoder.has_unreadable_generic)


def event_display(event):
    if event.get('capture_method') != 'qq_db':
        return None
    raw, attachments = event.get('raw', {}), event.get('attachments', [])
    if not isinstance(raw, dict) or not isinstance(attachments, list):
        return None
    visible = qq_display(event.get('content'), len(attachments), raw.get('body_base64'),
                         truncated=raw.get('body_truncated'), has_reply=bool(event.get('reply_to')),
                         msg_type=raw.get('msg_type'))
    if visible and all(isinstance(attachments[index], dict) and attachments[index].get('kind') == 'other'
                       and not attachments[index].get('media')
                       and attachments[index].get('status') == 'unparsed'
                       and attachments[index].get('name') in GENERIC_LABELS
                       for index in visible.omitted_attachments):
        return visible
    return None


def without_markers(text, markers):
    if isinstance(text, str):
        for marker in markers:
            text = text.replace(marker, '')
    return text


def presentation_candidate(candidate, event, prefix='', *, qq=None):
    if event.get('capture_method') != 'qq_db':
        return wechat_candidate(candidate, event, prefix)
    if qq is None:
        qq = event_display(event)
    if qq is None:
        return candidate
    visible = dict(candidate)
    for key in ('title', 'summary', 'evidence'):
        if key in visible:
            visible[key] = without_markers(visible[key], qq.removable_markers)
    original = event['content'].strip()
    if candidate.get('title') == ' '.join(original.split())[:60]:
        visible['title'] = ' '.join(qq.text.split())[:60] or '查看原消息'
    for key, size in (('summary', 500), ('evidence', 2000)):
        if candidate.get(key) == original[:size]:
            visible[key] = qq.text.strip()[:size]
    if qq.all_text_visible and isinstance(visible.get('uncertainties'), list):
        visible['uncertainties'] = [note for note in visible['uncertainties']
                                    if not isinstance(note, str) or note not in _DECORATION_WARNINGS]
    return visible
