"""Replay the matching fictional attribution fixture through both native adapters."""

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import replay_digest
from tests.test_qq_database_adapter import body, text
from xunhub.adapters.qq_database import normalize_qq_database
from xunhub.adapters.wechat_db import normalize_wechat_db
from xunhub.local_digest import LocalDigest


class ReplayDigest(LocalDigest):
    def preferences(self, source_id, role, topics, *, attachment_policy=None):
        return super().preferences(source_id, '本班学生', topics, attachment_policy=attachment_policy)


def normalized_event(**event):
    number = int(event['message_id'].removeprefix('fiction-'))
    timestamp = int(event['original_timestamp'].timestamp())
    account = event['raw']['account_id']
    name = event['source_name']
    original = event['content']
    observed = event['observed_at']

    if event['platform'] == 'wechat':
        row = dict(shard='message_0.db', local_id=number, server_id=number,
                   sort_seq=number, create_time=timestamp, local_type=1,
                   content=original, sender='未知发送人', decoded=True)
        normalized = normalize_wechat_db(row, account, 'fictional_class@chatroom', name,
                                         historical=False)
        return normalized.model_copy(update={'observed_at': observed})

    senders = {'虚构通知发布者': '9300041', '虚构群友': '9300042', '虚构用户本人': account}
    group = event['source_id'].removeprefix('qq:')
    row = dict(message_id=str(number), sequence=number, group_id=group, timestamp=timestamp,
               sender_id=senders[event['sender']], sender_name=event['sender'], msg_type=2,
               body=body(text(original)), reply_to_id=None)
    return normalize_qq_database(row, {group: name}, account, observed_at=observed)


if __name__ == '__main__':
    replay_digest.IncomingEvent = normalized_event
    replay_digest.LocalDigest = ReplayDigest
    replay_digest.NAMES['club'] = replay_digest.NAMES['class']
    sys.exit(replay_digest.main())
