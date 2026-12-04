"""Separate the group sender envelope from text shown to the user."""

import hashlib
import json
import re


_NATIVE_HEADER = re.compile(r'\A(wxid_[A-Za-z0-9_-]{1,123}):[ \t]*\r?\n')
_NON_ATTACHMENT_TYPES = frozenset((47, 10000, 10002, 11000))
# WeChat 4.x packs appmsg sub-type in the upper 32 bits of local_type (base 49):
# 8 = custom emoji sticker, 62 = pat (拍一拍), 2001 = red packet (红包).
_NON_ATTACHMENT_APPMSG_SUBTYPES = frozenset((8, 62, 2001))
_PAT_TEXT = re.compile(r'\A(?:["“][^"”\r\n]{1,80}["”]\s*拍了拍|你拍了拍)')
_RAW_XML_START = re.compile(r'\A(?:<\?xml\b|<msg\b|<sysmsg\b|<appmsg\b|<revokemsg\b)', re.IGNORECASE)


def _base_type(local_type):
    if isinstance(local_type, int) and not isinstance(local_type, bool) and local_type >= 0:
        return local_type & 0xffffffff
    return None


def _appmsg_subtype(local_type):
    if isinstance(local_type, int) and not isinstance(local_type, bool) and local_type >= 0 and (local_type & 0xffffffff) == 49:
        return local_type >> 32
    return None


def wechat_non_attachment_type(local_type, text=''):
    """Return True for stickers, pats, red packets and system notices that are not user attachments."""
    if _base_type(local_type) in _NON_ATTACHMENT_TYPES or _appmsg_subtype(local_type) in _NON_ATTACHMENT_APPMSG_SUBTYPES:
        return True
    if not isinstance(text, str):
        return False
    stripped = text.lstrip()
    if _PAT_TEXT.match(stripped):
        return True
    lower = stripped[:200].casefold()
    return lower.startswith('<sysmsg') or '<emoji ' in lower or '<pat>' in lower or '<revokemsg>' in lower


def readable_wechat_text(text, *, local_type=None):
    """Map raw WeChat XML/system payloads to concise Chinese, or None for normal text."""
    if not isinstance(text, str):
        return None
    stripped = text.strip()
    if not stripped or not _RAW_XML_START.match(stripped):
        return None
    kind = _base_type(local_type)
    head = stripped[:600].casefold()
    if kind == 3 or '<img ' in head or '<img>' in head:
        return '图片消息'
    if kind == 47 or '<emoji ' in head or '<emoji>' in head:
        return '动画表情（请在微信查看）'
    if kind == 34 or '<voicemsg ' in head:
        return '语音消息（请在微信查看）'
    if kind in (43, 62) or '<videomsg ' in head:
        return '视频消息（请在微信查看）'
    if '<pat>' in head or 'type="pat"' in head:
        return '拍一拍提醒'
    if '<revokemsg>' in head or 'type="revokemsg"' in head:
        return '撤回了一条消息'
    if kind in (10000, 10002, 11000) or head.startswith('<sysmsg'):
        return '系统消息（请在微信查看）'
    return '此消息暂无法解析，请在微信查看'


def wechat_actor_id(account, username):
    identity = json.dumps([account, username], ensure_ascii=False, separators=(',', ':'))
    return 'wechat-actor:' + hashlib.sha256(identity.encode('utf-8')).hexdigest()[:32]


def group_sender_prefix(text, account, actor):
    if not account or not isinstance(text, str) or not (match := _NATIVE_HEADER.match(text)):
        return ''
    if actor and actor != wechat_actor_id(account, match[1]):
        return ''
    return match[1] + ':'


def stored_sender_prefix(event, group_accounts):
    if event.get('capture_method') != 'wechat_db':
        return ''
    return group_sender_prefix(event.get('content'), group_accounts.get(event.get('source_id')),
                               event.get('raw', {}).get('platform_actor_id'))


def without_sender_prefix(text, prefix):
    if not prefix or not isinstance(text, str) or not text.startswith(prefix):
        return text
    rest = text[len(prefix):]
    header_end = rest.lstrip(' \t')
    if header_end.startswith('\r\n'):
        return header_end[2:]
    if header_end.startswith('\n'):
        return header_end[1:]
    # Old titles flattened the newline to a space.
    return header_end if not rest or rest.startswith((' ', '\t')) else text


def presentation_candidate(candidate, event, prefix):
    local_type = event.get('raw', {}).get('local_type') if isinstance(event.get('raw'), dict) else None
    stripped_content = without_sender_prefix(event.get('content', ''), prefix) if prefix else event.get('content', '')
    friendly = (readable_wechat_text(stripped_content, local_type=local_type)
                if event.get('capture_method') == 'wechat_db' else None)
    if not prefix and not friendly:
        return candidate
    visible = dict(candidate)
    if friendly:
        visible['title'] = friendly
        visible['summary'] = friendly
        visible['evidence'] = friendly
        return visible
    for field in ('title', 'summary', 'evidence'):
        if field in visible:
            visible[field] = without_sender_prefix(visible[field], prefix)
    if visible.get('title') != candidate.get('title'):
        text = without_sender_prefix(event['content'], prefix)
        visible['title'] = ' '.join(text.split())[:60] or '需要核对的新通知'
    return visible
