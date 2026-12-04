import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock, patch

from xunhub.local_digest import LocalDigest, _scope
from xunhub.local_digest_summary import summarize_day_batch
from xunhub.models import IncomingEvent
from xunhub.monitoring import MonitorRegistry
from xunhub.notice_validity import CHINA
from xunhub.store import Store


class DigestFeedbackPromptTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store = Store(Path(directory.name) / 'hub.sqlite3')
        self.now = datetime(2026, 11, 29, 12, tzinfo=CHINA)
        self.day = self.now.date().isoformat()
        self.model = Mock()
        self.model.request_json.return_value = {'entries': []}, {}
        self.digest = LocalDigest(self.store, {'qq': '1000'}, transport=self.model, clock=lambda: self.now)
        registry = MonitorRegistry(self.store)
        registry.seed('qq', '1000', [('group', '1234', '资料群'), ('group', '5678', '活动群')])
        self.targets = registry.active('qq', '1000')
        self.rules = {}
        self.enterContext(patch('xunhub.local_digest.approved_guidelines',
                                side_effect=lambda db, scope: self.rules.get(scope, ())))

    def add_message(self, target):
        self.store.save_event(IncomingEvent(
            platform='qq', source_id=target.source_id, source_name=target.name,
            message_id=target.target_id, original_timestamp=self.now, observed_at=self.now,
            raw={'account_id': target.account_id}, completeness='full', capture_method='qq_db',
            content=target.name + '的公益活动开放报名。'))

    def last_body(self):
        payload = self.model.request_json.call_args.args[0]
        return json.loads(payload['messages'][-1]['content'])

    def test_apply_and_undo_reopen_only_the_affected_conversation(self):
        for target in self.targets:
            self.add_message(target)
            self.assertTrue(self.digest.run_batch(self.day))
            self.assertNotIn('approved_guidelines', self.last_body())
        self.assertFalse(self.digest.run_batch(self.day))

        followed = self.targets[0]
        self.rules[_scope(followed)] = ('优先保留志愿服务类资讯',)
        self.assertTrue(self.digest.run_batch(self.day))
        body = self.last_body()
        self.assertEqual(body['approved_guidelines'], ['优先保留志愿服务类资讯'])
        self.assertIn(followed.name, body['messages'][0]['text'])
        self.assertFalse(self.digest.run_batch(self.day))

        self.rules.clear()
        self.assertTrue(self.digest.run_batch(self.day))
        body = self.last_body()
        self.assertNotIn('approved_guidelines', body)
        self.assertIn(followed.name, body['messages'][0]['text'])
        self.assertFalse(self.digest.run_batch(self.day))

    def test_change_during_inference_discards_result_for_old_preferences(self):
        target = self.targets[0]
        self.add_message(target)
        def change_while_running(payload):
            self.rules[_scope(target)] = ('减少二手买卖类普通资讯',)
            return {'entries': []}, {}

        self.model.request_json.side_effect = change_while_running
        self.assertTrue(self.digest.run_batch(self.day))
        self.assertEqual(self.digest.view(self.day)['pending'], 1)
        with self.store.connection() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM local_digest_summaries').fetchone()[0], 0)
        self.model.request_json.side_effect = None
        self.assertTrue(self.digest.run_batch(self.day))
        self.assertEqual(self.last_body()['approved_guidelines'], ['减少二手买卖类普通资讯'])
        self.assertEqual(self.digest.view(self.day)['status'], 'ready')

    def test_daily_consolidation_keeps_preferred_information(self):
        self.model.request_json.return_value = {'entries': [
            {'kind': 'info', 'text': '图书馆开放', 'refs': [2]},
        ]}, {}
        topics = [
            {'kind': 'info', 'text': '志愿服务招募', 'evidence_ids': ['a'], 'preferred': True},
            {'kind': 'info', 'text': '图书馆开放', 'evidence_ids': ['b']},
        ]
        self.assertEqual([item['text'] for item in summarize_day_batch(self.model, topics)],
                         ['志愿服务招募', '图书馆开放'])
