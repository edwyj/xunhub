"""Exercise consent from saved digest entries through the normal local API."""
from datetime import datetime, timedelta
import json
from pathlib import Path
import tempfile
import unittest

from fastapi.testclient import TestClient

from xunhub.app import create_app
from xunhub.config import Settings
from xunhub.local_digest import LocalDigest
from xunhub.models import IncomingEvent
from xunhub.notice_validity import CHINA


class EchoSummary:
    def request_json(self, payload):
        messages = json.loads(payload['messages'][-1]['content'])['messages']
        return {'entries': [{'kind': 'info', 'text': row['text'], 'refs': [row['id']]}
                            for row in messages if row['focus']]}, {}


class FeedbackApiTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name)
        account = '10001'
        settings = Settings(qq_account_id=account, qq_groups={'12345': '虚构校园群'},
                            qq_database={'enabled': True, 'account_dir': str(path / account)},
                            media={'enabled': False})
        self.app = create_app(path, settings)
        self.client = TestClient(self.app, base_url='http://127.0.0.1')
        self.addCleanup(self.client.close)
        store = self.app.state.store
        digest = LocalDigest(store, {'qq': account}, transport=EchoSummary(), model=settings.local_digest.model)
        self.days = ['2020-03-04', '2020-03-05']
        for day, text in zip(self.days, ['二手闲置台灯转让', '二手闲置书架转让']):
            store.save_event(IncomingEvent(platform='qq', source_id='qq:12345', source_name='虚构校园群',
                message_id=day, capture_method='qq_db', completeness='full', content=text,
                original_timestamp=datetime.fromisoformat(day).replace(hour=12, tzinfo=CHINA),
                raw={'account_id': account}))
            self.assertTrue(digest.run_batch(day))

    def entry(self, day):
        response = self.client.get('/api/digest', params={'day': day})
        self.assertEqual(response.status_code, 200)
        return response.json()['entries'][0]

    def test_vote_review_and_undo_over_http(self):
        url = '/api/digest/preference-suggestions'
        for day in self.days:
            data = {'day': day, 'feedback_key': self.entry(day)['feedback_key'], 'vote': 'irrelevant'}
            self.assertEqual(self.client.put('/api/digest/feedback', json=data).status_code, 200)
            self.assertEqual(self.entry(day)['feedback_vote'], 'irrelevant')
        proposal, = self.client.get(url).json()['suggestions']
        self.assertEqual(proposal['state'], 'pending')
        self.assertEqual(proposal['source_name'], '虚构校园群')
        self.assertTrue(proposal['text'] and proposal['reason'])
        action_url = f"{url}/{proposal['id']}"
        self.assertEqual(self.client.post(action_url + '/apply', json={}).status_code, 200)
        self.assertEqual(self.client.get(url).json()['suggestions'][0]['state'], 'applied')
        self.assertEqual(self.client.post(action_url + '/undo', json={}).status_code, 200)
        self.assertEqual(self.client.get(url).json()['suggestions'], [])

    def test_stale_or_invalid_votes_do_not_count(self):
        day = self.days[0]
        data = {'day': day, 'feedback_key': self.entry(day)['feedback_key'], 'vote': 'useful'}
        self.assertEqual(self.client.put('/api/digest/feedback', json=dict(data, feedback_key='stale')).status_code, 409)
        self.assertEqual(self.client.put('/api/digest/feedback', json=dict(data, vote='apply')).status_code, 422)
        self.assertIsNone(self.entry(day)['feedback_vote'])


class MissedMessageApiTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.app = create_app(Path(tmp.name), Settings(media={'enabled': False}))
        self.client = TestClient(self.app, base_url='http://127.0.0.1')
        self.addCleanup(self.client.close)
        self.store = self.app.state.store
        self.path = '/api/digest/missed'
        self.data = {'content': '紧急签到：请同学现在登记。', 'missed': 'reminder', 'digest_day': '2020-03-04'}

    def test_record_survives_retry_and_is_visible_without_model_or_sources(self):
        saved = self.client.post(self.path, json=self.data)
        self.assertEqual(saved.status_code, 201)
        self.assertEqual(saved.json()['digest_day'], self.data['digest_day'])
        again = self.client.post(self.path, json=self.data).json()
        self.assertTrue(again['duplicate'])
        self.assertEqual(again['message_id'], saved.json()['message_id'])
        self.assertEqual(self.store.message_count(), 1)
        self.assertEqual(self.store.list_reminders(), [])

        digest = self.client.get('/api/digest').json()
        self.assertEqual(digest['mode'], 'topics')
        self.assertEqual(digest['day'], self.data['digest_day'])
        self.assertEqual(digest['status'], 'disabled')
        entry, = digest['entries']
        self.assertEqual(entry['missed'], 'reminder')
        self.assertEqual(entry['text'], self.data['content'])
        self.assertEqual(entry['evidence'][0]['source'], '补记')
        self.assertEqual(entry['evidence'][0]['id'], saved.json()['message_id'])
        self.assertNotIn('feedback_key', entry)
        self.assertEqual(self.client.get('/api/digest', params={'day': '2020-03-05'}).json()['entries'], [])
        self.assertEqual(self.client.get('/api/digest/preference-suggestions').json()['suggestions'], [])

    def test_regular_import_and_local_collection_do_not_become_missed_feedback(self):
        shared = {'platform': 'qq', 'source_name': '虚构班群', 'content': self.data['content']}
        ordinary = self.client.post('/api/messages', json=shared)
        self.assertEqual(ordinary.status_code, 201)
        native_id, _ = self.store.save_event(IncomingEvent(
            **shared, source_id='qq:12345', message_id='fiction-native', capture_method='qq_db'))
        self.assertEqual(self.client.get('/api/digest').json()['entries'], [])
        report = self.client.post(self.path, json=dict(shared, missed='summary', digest_day='2020-03-04'))
        self.assertEqual(report.status_code, 201)
        ids = {ordinary.json()['message_id'], native_id, report.json()['message_id']}
        self.assertEqual(len(ids), 3)
        entry, = self.client.get('/api/digest').json()['entries']
        self.assertEqual(entry['missed'], 'summary')
        self.assertEqual(entry['evidence'][0]['id'], report.json()['message_id'])

    def test_rejects_empty_future_or_unrecognized_feedback(self):
        tomorrow = (datetime.now(CHINA).date() + timedelta(days=1)).isoformat()
        for fields in ({'content': '  '}, {'digest_day': tomorrow}, {'missed': 'urgent'}, {'raw': {'priority': 'immediate'}}):
            with self.subTest(fields=fields):
                self.assertEqual(self.client.post(self.path, json=dict(self.data, **fields)).status_code, 422)
        self.assertEqual(self.store.message_count(), 0)
