"""A user vote can influence a source's digest only after an explicit decision."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import json
from pathlib import Path
import tempfile
import unittest

from xunhub.digest_feedback import approved_guidelines, decide, set_feedback, suggestions
from xunhub.local_digest import LocalDigest, _scope
from xunhub.models import IncomingEvent
from xunhub.monitoring import MonitorRegistry
from xunhub.store import Store


ACCOUNT = '70000'


class FictionalSummary:
    def __init__(self):
        self.entries = None

    def request_json(self, payload):
        messages = json.loads(payload['messages'][1]['content'])['messages']
        entries = self.entries or [dict(kind='info', text=row['text'], refs=[row['id']]) for row in messages]
        return {'entries': entries}, {}


class FeedbackTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Store(Path(tmp.name) / 'feedback.sqlite3')
        self.registry = MonitorRegistry(self.store)
        self.registry.seed('qq', ACCOUNT, [('group', '71001', '虚构集市'), ('group', '71002', '虚构班群')])
        self.transport = FictionalSummary()
        self.digest = LocalDigest(self.store, {'qq': ACCOUNT}, model='stub', transport=self.transport,
                                  clock=lambda: datetime.fromisoformat('2026-11-29T17:00:00+08:00'))

    def add_day(self, day, text, group='71001'):
        self.store.save_event(IncomingEvent(platform='qq', source_id='qq:' + group, source_name='虚构会话',
            message_id=day, content=text, capture_method='qq_db', completeness='full', raw={'account_id': ACCOUNT},
            original_timestamp=datetime.fromisoformat(day + 'T10:00:00+08:00')))
        self.assertTrue(self.digest.run_batch(day))
        return self.digest.view(day)['entries']

    def mark(self, day, entry, value):
        return set_feedback(self.digest, day, entry['feedback_key'], value)

    def guidelines(self, source='qq:71001'):
        with self.store.connection() as db:
            return approved_guidelines(db, _scope(self.digest._targets(db)[source]))

    def test_review_apply_retries_and_undo_survive_restart(self):
        for day, text in [('2026-11-25', '二手桌灯出售。'), ('2026-11-26', '转让二手书架。')]:
            point = self.add_day(day, text)[0]
            self.mark(day, point, 'irrelevant')
            self.mark(day, point, 'irrelevant')
            self.assertEqual(self.digest.view(day)['entries'][0]['feedback_vote'], 'irrelevant')
        proposal, = suggestions(self.digest)
        self.assertEqual((proposal['state'], proposal['source_name']), ('pending', '虚构集市'))
        self.assertEqual(len(proposal['examples']), 2)
        self.assertFalse(self.guidelines())
        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(lambda _: decide(self.digest, proposal['id'], 'apply'), range(2)))
        self.digest = LocalDigest(self.store, {'qq': ACCOUNT})
        self.assertEqual(self.guidelines(), ('减少二手买卖类普通资讯',))
        self.assertFalse(self.guidelines('qq:71002'))
        self.assertEqual(suggestions(self.digest)[0]['state'], 'applied')
        for _ in range(2):
            decide(self.digest, proposal['id'], 'undo')
        self.assertFalse(self.guidelines())
        self.assertEqual(suggestions(self.digest), [])
        with self.assertRaises(ValueError):
            decide(self.digest, proposal['id'], 'apply')

    def test_conflicting_votes_clear_and_stale_proposal(self):
        day = '2026-11-26'
        self.mark('2026-11-25', self.add_day('2026-11-25', '校园讲座开放。')[0], 'useful')
        point = self.add_day(day, '数学讲座开放。')[0]
        self.mark(day, point, 'irrelevant')
        self.assertFalse(suggestions(self.digest))
        self.mark(day, point, 'useful')
        proposal, = suggestions(self.digest)
        self.mark(day, point, None)
        with self.assertRaises(ValueError):
            decide(self.digest, proposal['id'], 'apply')
        self.mark(day, point, 'useful')
        decide(self.digest, proposal['id'], 'dismiss')
        self.assertFalse(suggestions(self.digest))
        self.assertFalse(self.guidelines())

    def test_evidence_overlap_unsupported_topic_and_unfollow(self):
        day = '2026-11-26'
        self.transport.entries = [
            dict(kind='info', text='出售二手台灯', refs=[1]),
            dict(kind='info', text='转让闲置台灯', refs=[1]),
        ]
        for entry in self.add_day(day, '转让二手台灯'):
            self.mark(day, entry, 'irrelevant')
        self.assertFalse(suggestions(self.digest))
        self.transport.entries = [dict(kind='info', text='二手桌椅出售', refs=[1])]
        self.mark('2026-11-27', self.add_day('2026-11-27', '今天门口集合。')[0], 'irrelevant')
        self.assertFalse(suggestions(self.digest))
        with self.assertRaises(ValueError):
            set_feedback(self.digest, day, 'forged', 'useful')
        with self.store.connection() as db:
            db.execute('UPDATE monitor_targets SET enabled=0')
        with self.assertRaises(ValueError):
            self.mark(day, entry, 'useful')
        self.assertFalse(suggestions(self.digest))

    def test_same_words_in_another_account_or_chat_do_not_contribute(self):
        for day, group in [('2026-11-25', '71001'), ('2026-11-26', '71002')]:
            self.mark(day, self.add_day(day, '志愿者招募开始。', group)[0], 'useful')
        self.assertFalse(suggestions(self.digest))
        day = '2026-11-27'
        point = self.add_day(day, '图书馆发布志愿服务招募。')[0]
        self.mark(day, point, 'useful')
        proposal, = suggestions(self.digest)
        self.registry.seed('qq', '80000', [('group', '71001', '另一账号同名群')])
        other = LocalDigest(self.store, {'qq': '80000'})
        self.assertEqual(suggestions(other), [])
        with self.assertRaises(ValueError):
            decide(other, proposal['id'], 'apply')


if __name__ == '__main__':
    unittest.main()
