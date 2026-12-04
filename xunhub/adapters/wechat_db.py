"""Normalize already-decoded, explicitly selected WeChat database rows.

This module performs no database, client-process, filesystem or network access.
"""
import hashlib
import json
import math
import re
from datetime import datetime, timezone

from ..models import Attachment, IncomingEvent, MediaRef
from ..wechat_cards import parse_card
from ..wechat_contacts import SENDER_NAME_RANKS
from ..wechat_display import wechat_actor_id

_IMAGE_MD5 = re.compile(r'md5="([0-9a-f]{32})"')
_IMAGE_LENGTH = re.compile(r'(?<![a-z])length="([0-9]{1,10})"')


def _required_text(value, field):
    if not isinstance(value, str) or not value.strip() or '\0' in value:
        raise ValueError(f'{field}必须是非空字符串')
    return value.strip()


def _integer(value, field, minimum=0):
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise ValueError(f'{field}整数无效')
    return value


def _digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False,
                                    separators=(',', ':')).encode('utf-8')).hexdigest()


def _actor_username(value):
    if (type(value) is str and value != '0' and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.@-]{0,127}', value)
            and not value.casefold().endswith('@chatroom')):
        return value
    return None


def normalize_wechat_db(row: dict, account_id: str, chat_id: str, source_name: str,
                        historical=True) -> IncomingEvent:
    """Return a historical event unless a caller explicitly opts into live use.

    The caller owns account/chat selection and decoding. Unknown row columns are
    deliberately excluded, so binary database columns cannot leak into raw JSON.
    """
    if not isinstance(row, dict):
        raise ValueError('数据库消息行必须是字典')
    account = _required_text(account_id, '账号')
    chat = _required_text(chat_id, '会话')
    name = _required_text(source_name, '来源名称')
    if not isinstance(historical, bool):
        raise ValueError('historical必须为布尔值')
    shard = _required_text(row.get('shard'), '数据库分片')
    if (shard in ('.', '..') or re.search(r'[\x00-\x1f<>:"/\\|?*]', shard)
            or shard.endswith('.') or shard != row['shard']):
        raise ValueError('数据库分片必须是文件basename')
    local_id = _integer(row.get('local_id'), 'local_id', minimum=1)
    sort_seq = _integer(row.get('sort_seq'), 'sort_seq')
    local_type = _integer(row.get('local_type'), 'local_type')
    server = row.get('server_id')
    if server is None:
        server = 0
    elif isinstance(server, bool) or not isinstance(server, (int, str)):
        raise ValueError('server_id类型无效')
    elif isinstance(server, str):
        if not re.fullmatch(r'-?[0-9]{1,20}', server):
            raise ValueError('server_id格式无效')
        server = int(server)
    if not -(2 ** 63) <= server <= 2 ** 64 - 1:
        raise ValueError('server_id超出64位范围')
    timestamp = row.get('create_time')
    if (isinstance(timestamp, bool) or not isinstance(timestamp, (int, float))
            or (isinstance(timestamp, float) and not math.isfinite(timestamp))):
        raise ValueError('原消息时间无效')
    try:
        original = datetime.fromtimestamp(timestamp, timezone.utc)
    except (OverflowError, OSError, ValueError) as error:
        raise ValueError('原消息时间无效') from error
    content = row.get('content')
    if not isinstance(content, str):
        raise ValueError('content必须是已解码字符串')
    sender = row.get('sender', '未知发送人')
    if not isinstance(sender, str):
        raise ValueError('sender必须是字符串')
    sender = sender.strip() or '未知发送人'
    account_scope = _digest(account)
    fallback = server == 0
    message_id = (f'wdb:{account_scope}:local:{_digest(shard)}:{local_id}' if fallback
                  else f'wdb:{account_scope}:server:{server}')
    message_type = local_type & 0xffffffff
    decoded = row.get('decoded') is True
    complete = (message_type == 1 and bool(content.strip())
                and row.get('decoded', True) is True)
    card = parse_card(content) if message_type == 49 and row.get('decoded') is not False else None
    original_card = content if message_type == 49 else None
    if message_type == 49:
        content = card.text if card else '[未解析的微信消息卡片，请在微信核对]'
    attachments = []
    if not complete:
        kind = {3: 'image', 34: 'audio', 43: 'video', 62: 'video'}.get(message_type, 'other')
        label = {'image': '图片', 'audio': '语音', 'video': '视频', 'other': '消息卡片'}[kind]
        media = None
        if kind == 'image':
            digest = _IMAGE_MD5.search(content)
            if digest:
                size = _IMAGE_LENGTH.search(content)
                length = int(size.group(1)) if size and int(size.group(1)) <= 64 * 1024 * 1024 else None
                file_name = row.get('media_file_name')
                if not isinstance(file_name, str):
                    file_name = ''
                try:
                    media = MediaRef(platform='wechat', md5=digest.group(1),
                                     container=hashlib.md5(chat.encode('utf-8')).hexdigest(),
                                     length=length, file_name=file_name)
                except ValueError:
                    media = MediaRef(platform='wechat', md5=digest.group(1),
                                     container=hashlib.md5(chat.encode('utf-8')).hexdigest(),
                                     length=length)
        attachments.append(Attachment(kind=kind, name=f'{label}内容未解析', status='card_only',
                                      media=media))
    raw = dict(shard=shard, local_id=local_id, server_id=str(server), sort_seq=sort_seq,
               create_time=timestamp, local_type=local_type,
               local_id_fallback=fallback, historical_sample=historical, decoded=decoded)
    if actor := _actor_username(row.get('platform_actor_username')):
        raw['platform_actor_id'] = wechat_actor_id(account, actor)
        source = row.get('sender_name_source')
        if isinstance(source, str) and source in SENDER_NAME_RANKS and sender != '未知发送人':
            raw['sender_name_source'] = source
    if message_type == 49:
        raw.update(card_xml=original_card, card_type=card.kind if card else '',
                   card_text_parsed=card.parsed if card else False)
    return IncomingEvent(platform='wechat', source_id='wechat-db:' + _digest([account, chat]),
                         source_name=name, message_id=message_id, sender=sender, content=content,
                         original_timestamp=original, capture_method='wechat_db',
                         completeness='full' if complete else 'partial',
                         attachments=attachments, raw=raw)
