"""Bounded normalization of selected QQ database rows, with no client access.

The MsgBody -> repeated 40800/MsgContent layout was checked against the
MIT-licensed 1zyao/ntqq-db-toolkit at fe1b9893557f79b1d77e19bfa167a47ba1b7c73a
and q957506633/qq-nt-export at bec1504170f99e2752793320711c5653f3803670.
This decoder is independent: unknown fields never authorize complete text.
"""
import base64
import re
from datetime import datetime, timezone

from ..models import Attachment, IncomingEvent, MediaRef
from ..protobuf_wire import WireError as _WireError, read_field
from ..qq_cards import parse_qq_json_card


MAX_BODY_BYTES = 1024 * 1024
MAX_RAW_BODY_BYTES = 65536
MAX_FIELDS = 4096
MAX_SEGMENTS = 256
MAX_DEPTH = 8
MAX_CONTENT = 20000
MAX_ATTACHMENTS = 30

_FACE_FIELDS = {45001: 0, 45002: 0, 45003: 0, 47601: 0, 47602: 2}
_AT_ALL_FIELDS = {45001: 0, 45002: 0, 45101: 2, 45102: 0, 45103: 0, 45104: 0,
                  45105: 2, 45106: 0, 45108: 0, 45109: 0, 45110: 2, 45111: 0}
GENERIC_LABELS = ('未解析消息', '未解析内容')


def _known_fields(fields, expected):
    return (len({number for number, _, _ in fields}) == len(fields)
            and all(expected.get(number) == wire for number, wire, _ in fields))


class _BodyDecoder:
    def __init__(self):
        self.decoded = True
        self.complete = True
        self.fields = 0
        self.segments = 0
        self.parts = []
        self.length = 0
        self.attachments = []
        self.card_previews = []
        self.errors = []
        self.generic_parts = set()
        self.decorative_attachments = set()
        self.has_other_placeholders = False
        self.has_unreadable_generic = False

    def error(self, reason):
        self.decoded = False
        self.complete = False
        if reason not in self.errors and len(self.errors) < 16:
            self.errors.append(reason)

    def append(self, value):
        remaining = MAX_CONTENT - self.length
        self.parts.append(value[:remaining])
        self.length += min(remaining, len(value))
        if len(value) > remaining:
            self.complete = False

    def placeholder(self, kind='other', label='未解析内容', media=None, *, decorative=False):
        self.complete = False
        if label in GENERIC_LABELS:
            self.generic_parts.add(len(self.parts))
            if not decorative:
                self.has_unreadable_generic = True
        if decorative:
            if len(self.attachments) < MAX_ATTACHMENTS:
                self.decorative_attachments.add(len(self.attachments))
        else:
            self.has_other_placeholders = True
        if len(self.attachments) < MAX_ATTACHMENTS:
            self.attachments.append(Attachment(kind=kind, name=label, status='unparsed',
                                               media=media))
        self.append('[' + label + ']')

    def card(self, preview):
        self.complete = False
        if len(self.card_previews) < MAX_ATTACHMENTS:
            self.card_previews.append(preview)
        label = {'link': '链接卡片', 'miniapp': '小程序卡片', 'feed': '动态卡片'}[preview['kind']]
        if len(self.attachments) < MAX_ATTACHMENTS:
            self.attachments.append(Attachment(kind='other', name=label + '（仅预览）',
                                               status='card_only'))
        lines = ['[' + label + '（仅预览）]', '标题：' + preview['title']]
        if preview.get('app_name'):
            lines.append('应用：' + preview['app_name'])
        if preview['description']:
            lines.append('简介：' + preview['description'])
        if preview.get('url'):
            lines.append('链接：' + preview['url'])
        visible = '\n' + '\n'.join(lines) + '\n'
        remaining = MAX_CONTENT - self.length
        if len(visible) > remaining:
            marker = '…（已截断）'
            if remaining < len(marker):
                # Make the omitted card visible even when prior text filled the budget.
                self.parts = [''.join(self.parts)[:MAX_CONTENT - len(marker)]]
                self.length = len(self.parts[0])
                self.append(marker)
                return
            visible = visible[:remaining - len(marker)] + marker
        self.append(visible)

    def wire(self, data):
        offset = 0
        while offset < len(data):
            self.fields += 1
            if self.fields > MAX_FIELDS:
                raise _WireError('field_limit')
            number, wire, value, offset = read_field(data, offset)
            yield number, wire, value

    def content(self, data, depth=1, emit=True):
        if depth > MAX_DEPTH:
            self.error('depth_limit')
            return
        fields = []
        valid = True
        try:
            fields.extend(self.wire(data))
        except _WireError as error:
            self.error(str(error))
            valid = False

        types = [value for number, wire, value in fields if number == 45002 and wire == 0]
        texts = [value for number, wire, value in fields if number == 45101 and wire == 2]
        kind = types[0] if len(types) == 1 else None
        if len(types) != 1 or len(texts) > 1:
            valid = False
        # Only these scalar fields have understood semantics for plain text.
        expected = {45001: 0, 45002: 0, 45101: 2, 45102: 0, 49154: 2, 49155: 0}
        seen = set()
        understood = True
        for number, wire, value in fields:
            if number in expected:
                if expected[number] != wire or number in seen:
                    self.error('invalid_text_field')
                    valid = False
                seen.add(number)
                if number == 45102 and value != 0:
                    understood = False
                if number == 49154 and wire == 2:
                    try:
                        value.decode('utf-8', errors='strict')
                    except UnicodeDecodeError:
                        self.error('invalid_utf8')
                        valid = False
            else:
                understood = False
            if number == 47710:
                if wire != 2:
                    self.error('invalid_reference_field')
                else:
                    # Validate known nested MsgContent but never emit its quote.
                    self.content(value, depth + 1, emit=False)

        own_text = None
        if len(texts) == 1:
            try:
                own_text = texts[0].decode('utf-8', errors='strict')
            except UnicodeDecodeError:
                self.error('invalid_utf8')
                valid = False
        if not emit:
            return
        cards = [(wire, value) for number, wire, value in fields if number == 47901]
        if kind == 10 and valid and len(cards) == 1 and cards[0][0] == 2:
            preview = parse_qq_json_card(cards[0][1])
            if preview is not None:
                self.card(preview)
                return
        if kind == 1 and own_text is not None:
            self.append(own_text)
            if valid and understood and own_text.strip():
                return
            at_all = (valid and own_text.strip() in ('@全体成员', '@所有人')
                      and _known_fields(fields, _AT_ALL_FIELDS)
                      and any(number == 45102 and value == 1 for number, _, value in fields))
            self.placeholder(decorative=at_all)
            return

        width = any(number in (45411, 45412) and wire == 0 and value > 0
                    for number, wire, value in fields)
        attachment, label = {3: ('file', '文件'), 7: ('other', '引用内容未解析'),
                             9: ('video', '视频'), 16: ('forward', '合并转发')}.get(
                                 kind, ('other', '未解析消息'))
        media = None
        if kind == 2 and width:
            attachment, label = 'image', '图片'
            media = self._image_media(fields)
        face = (kind == 6 and valid and _known_fields(fields, _FACE_FIELDS)
                and any(number == 47601 for number, _, _ in fields))
        self.placeholder(attachment, label, media, decorative=face)

    @staticmethod
    def _image_media(fields):
        digests = [value for number, wire, value in fields
                   if number == 45406 and wire == 2 and isinstance(value, bytes) and len(value) == 16]
        sizes = [value for number, wire, value in fields if number == 45405 and wire == 0]
        if len(digests) != 1 or len(sizes) > 1:
            return None
        try:
            return MediaRef(platform='qq', md5=digests[0].hex(),
                            length=sizes[0] if sizes and 0 <= sizes[0] <= 64 * 1024 * 1024 else None)
        except ValueError:
            return None

    def parse(self, data):
        if len(data) > MAX_BODY_BYTES:
            self.error('body_limit')
            self.placeholder()
            return
        try:
            for number, wire, value in self.wire(data):
                if number != 40800 or wire != 2:
                    self.placeholder()
                    if number == 40800:
                        self.error('invalid_content_field')
                    continue
                self.segments += 1
                if self.segments > MAX_SEGMENTS:
                    raise _WireError('segment_limit')
                self.content(value)
        except _WireError as error:
            self.error(str(error))
            self.placeholder()
        if not self.segments:
            self.placeholder()


def _identity(value, field, *, zero=False, signed=False):
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        raise ValueError(f'{field}标识无效')
    result = str(value)
    if not re.fullmatch(r'-?(?:0|[1-9][0-9]{0,19})', result):
        raise ValueError(f'{field}标识无效')
    number = int(result)
    minimum = -(1 << 63) if signed else 0
    if not minimum <= number <= (1 << 64) - 1 or (not zero and number == 0):
        raise ValueError(f'{field}标识无效')
    if number < 0 and not signed or result == '-0':
        raise ValueError(f'{field}标识无效')
    return result


def _integer(value, field):
    if type(value) is not int or not 0 <= value <= (1 << 64) - 1:
        raise ValueError(f'{field}整数无效')
    return value


def _timestamp(value):
    if type(value) is not int or value <= 0:
        return None
    try:
        return datetime.fromtimestamp(value, timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None


def normalize_qq_database(row: dict, groups: dict[str, str], account_id: str, *,
                          observed_at=None, historical_sample=False, direct=False) -> IncomingEvent:
    """Normalize one explicitly bound row; malformed bodies remain visible partials.

    The provider owns same-account/same-group reference resolution. Private
    conversations do not use that group reference field.
    """
    if not isinstance(row, dict) or not isinstance(groups, dict):
        raise ValueError('QQ数据库消息行与群绑定必须是字典')
    if not isinstance(account_id, str):
        raise ValueError('账号必须是字符串')
    account = _identity(account_id, '账号')
    target = _identity(row.get('peer_id' if direct else 'group_id'), '会话')
    scope = 'direct:' + target if direct else target
    name = groups.get(scope)
    if not isinstance(name, str) or not name.strip():
        raise ValueError('消息不属于已绑定会话')
    if not isinstance(historical_sample, bool):
        raise ValueError('historical_sample必须为布尔值')
    native = _identity(row.get('message_id'), '消息', signed=True)
    sequence = _integer(row.get('sequence'), 'sequence')
    msg_type = _integer(row.get('msg_type'), 'msg_type')
    sender_id = _identity(row.get('sender_id', 0), '发送人', zero=True)
    sender = row.get('sender_name', '')
    if not isinstance(sender, str):
        raise ValueError('发送人名称必须是字符串')
    sender = sender.strip() or '未知发送人'
    data = row.get('body')
    if not isinstance(data, bytes):
        raise ValueError('body必须是protobuf字节')
    resolved = None if direct else row.get('reply_to_id')
    reply_to = None if resolved is None else 'nt:' + _identity(resolved, '引用消息', signed=True)

    decoder = _BodyDecoder()
    decoder.parse(data)
    if msg_type != 2 or reply_to:
        decoder.placeholder()
    content = ''.join(decoder.parts)
    complete = (decoder.complete and decoder.decoded and bool(content.strip()))
    if not complete and not decoder.attachments:
        decoder.placeholder()
        content = ''.join(decoder.parts)
    raw = dict(account_id=account, native_message_id=native, sequence=sequence,
               sender_id=sender_id, msg_type=msg_type, decoded=decoder.decoded,
               text_complete=complete, historical_sample=historical_sample,
               body_base64=base64.b64encode(data[:MAX_RAW_BODY_BYTES]).decode('ascii'),
               body_size=len(data), body_truncated=len(data) > MAX_RAW_BODY_BYTES,
               parse_status='full' if complete else ('partial' if decoder.decoded else 'error'))
    if decoder.card_previews:
        raw['card_previews'] = decoder.card_previews
    if decoder.errors:
        raw['parse_errors'] = decoder.errors
    kwargs = {} if observed_at is None else {'observed_at': observed_at}
    source_id = f'qq:direct:{account}:{target}' if direct else f'qq:{target}'
    return IncomingEvent(platform='qq', source_id=source_id, source_name=name.strip()[:120],
                         message_id='nt:' + native, sender=sender[:120], content=content,
                         original_timestamp=_timestamp(row.get('timestamp')),
                         capture_method='qq_db', completeness='full' if complete else 'partial',
                         attachments=decoder.attachments, reply_to=reply_to, raw=raw, **kwargs)
