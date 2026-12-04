from datetime import datetime, timezone

from ..models import Attachment, IncomingEvent


def normalize_onebot(payload, groups):
    if payload.get('post_type') != 'message' or payload.get('message_type') != 'group':
        return None
    group_id = str(payload.get('group_id', ''))
    if group_id not in groups:
        return None
    message_id = payload.get('message_id')
    if message_id is None:
        raise ValueError('群消息缺少message_id')
    timestamp = payload.get('time')
    if isinstance(timestamp, bool) or not isinstance(timestamp, (int, float)):
        raise ValueError('群消息时间无效')
    try:
        original = datetime.fromtimestamp(timestamp, timezone.utc)
    except (OverflowError, OSError, ValueError) as error:
        raise ValueError('群消息时间无效') from error
    segments = payload.get('message', [])
    text = []
    attachments = []
    reply_to = None
    partial = False
    if isinstance(segments, str):
        # CQ-code strings are not silently treated as complete plain text.
        text.append(segments)
        partial = True
    elif isinstance(segments, list):
        for segment in segments:
            if not isinstance(segment, dict) or not isinstance(segment.get('data', {}), dict):
                raise ValueError('消息段格式无效')
            kind = segment.get('type')
            data = segment.get('data', {})
            if kind == 'text':
                text.append(str(data.get('text', '')))
            elif kind == 'reply':
                reply_to = str(data.get('id', '')) or None
            elif kind == 'at':
                text.append('@全体成员 ' if str(data.get('qq')) == 'all' else '@成员 ')
            else:
                partial = True
                attachment_kind = {'image': 'image', 'file': 'file', 'video': 'video',
                                   'record': 'audio', 'forward': 'forward'}.get(kind, 'other')
                name = str(data.get('name') or data.get('file') or '未获取附件')[:240]
                attachments.append(Attachment(kind=attachment_kind, name=name, status='card_only'))
                text.append(f'[{dict(image="图片",file="文件",video="视频",audio="语音",forward="合并转发",other="未解析消息")[attachment_kind]}]')
    else:
        raise ValueError('消息格式无效')
    sender = payload.get('sender') or {}
    if not isinstance(sender, dict):
        raise ValueError('发送人格式无效')
    account = str(payload.get('self_id', ''))
    scoped_id = f'{account}:{message_id}' if account else str(message_id)
    if reply_to and account:
        reply_to = f'{account}:{reply_to}'
    return IncomingEvent(platform='qq', source_id=f'qq:{group_id}', source_name=groups[group_id],
                         message_id=scoped_id, sender=str(sender.get('card') or sender.get('nickname') or '未知发送人')[:120],
                         content=''.join(text), original_timestamp=original, capture_method='onebot',
                         completeness='partial' if partial else 'full', attachments=attachments,
                         reply_to=reply_to, raw=payload)
