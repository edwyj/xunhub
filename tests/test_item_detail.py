import json
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from xunhub.app import create_app
from xunhub.config import Settings
from xunhub.models import IncomingEvent


class ItemDetailTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.app = create_app(Path(self.directory.name), Settings())
        self.store = self.app.state.store
        self.client = TestClient(self.app, base_url='http://127.0.0.1:8765')
        self.result = self.app.state.hub.ingest(IncomingEvent(
            platform='wechat', source_id='fictional:detail', source_name='虚构通知群',
            message_id='target', content='通知：虚构关联事项', capture_method='manual',
            raw={'token': 'PRIVATE_DETAIL_TOKEN', 'self_id': 'PRIVATE_DETAIL_ACCOUNT',
                 'card_xml': '<secret>PRIVATE_DETAIL_XML</secret>'}))
        self.item_id = self.result['item_id']

    def tearDown(self):
        self.client.close()
        self.directory.cleanup()

    def test_old_item_outside_latest_five_hundred_remains_fetchable_with_inbox_shape(self):
        recent_time = '2026-10-20T12:00:00+00:00'
        event = IncomingEvent(platform='wechat', source_id='fictional:detail',
                              source_name='虚构通知群', content='普通虚构通知',
                              capture_method='manual').model_dump(mode='json')
        candidate = json.dumps({'title': '较新的虚构事项', 'summary': '虚构内容',
            'priority': 'digest', 'deadline': None, 'deadline_note': '',
            'uncertainties': [], 'evidence': '虚构内容', 'fingerprint': 'fixture'})
        with self.store.connection() as db:
            db.execute('UPDATE items SET created_at=? WHERE id=?',
                       ('2000-01-01T00:00:00+00:00', self.item_id))
            for index in range(500):
                message_id = f'new-message-{index}'
                payload = json.dumps({**event, 'message_id': message_id})
                db.execute('''INSERT INTO messages(id,source_id,external_id,event_json,processing_status,created_at)
                    VALUES(?,?,?,?,?,?)''', (message_id, 'fictional:detail', message_id, payload, 'done', recent_time))
                db.execute('''INSERT INTO items(id,message_id,candidate_json,created_at,updated_at)
                    VALUES(?,?,?,?,?)''', (f'new-item-{index}', message_id, candidate, recent_time, recent_time))
        inbox = self.client.get('/api/inbox').json()['items']
        self.assertEqual(len(inbox), 500)
        self.assertNotIn(self.item_id, {item['id'] for item in inbox})
        response = self.client.get(f'/api/items/{self.item_id}')
        self.assertEqual(response.status_code, 200)
        detail = response.json()
        self.assertEqual(detail['id'], self.item_id)
        self.assertEqual(detail['message_id'], self.result['message_id'])
        self.assertEqual(detail['title'], '通知：虚构关联事项')
        self.assertEqual(detail['status'], 'new')
        self.assertEqual(set(detail), set(inbox[0]))
        self.assertEqual(detail['message']['content'], '通知：虚构关联事项')

    def test_item_detail_uses_public_event_and_never_returns_raw_secrets(self):
        response = self.client.get(f'/api/items/{self.item_id}')
        self.assertEqual(response.status_code, 200)
        self.assertNotIn('raw', response.json()['message'])
        for secret in ('PRIVATE_DETAIL_TOKEN', 'PRIVATE_DETAIL_ACCOUNT', 'PRIVATE_DETAIL_XML', 'card_xml'):
            self.assertNotIn(secret, response.text)

    def test_item_detail_labels_delayed_native_messages_with_reliable_times(self):
        observed = '2026-10-20T08:00:00+08:00'
        delayed = '2026-10-20T07:55:00+08:00'
        cases = (
            ('qq_db', delayed, False, True),
            ('wechat_db', delayed, False, True),
            ('qq_db', '2026-10-20T07:55:01+08:00', False, False),
            ('qq_db', delayed, True, False),
            ('wechat_db', None, False, False),
            ('manual', delayed, False, False),
        )
        for index, (method, original, historical, expected) in enumerate(cases):
            with self.subTest(method=method, original=original, historical=historical):
                result = self.app.state.hub.ingest(IncomingEvent(
                    platform='qq' if method == 'qq_db' else 'wechat',
                    source_id='fictional:catchup', source_name='虚构通知群',
                    message_id=f'catchup-{index}', content='通知：请明天签到',
                    capture_method=method, original_timestamp=original, observed_at=observed,
                    raw={'historical_sample': historical}))
                response = self.client.get(f"/api/items/{result['item_id']}")
                self.assertEqual(response.status_code, 200)
                self.assertIs(response.json()['message'].get('caught_up'), expected)

    def test_unknown_item_returns_404(self):
        self.assertEqual(self.client.get('/api/items/missing').status_code, 404)

    def test_cross_site_api_remains_blocked_even_with_top_level_navigation_headers(self):
        for headers in ({'Origin': 'https://foreign.example'},
                        {'Sec-Fetch-Site': 'cross-site', 'Sec-Fetch-Mode': 'navigate',
                         'Sec-Fetch-Dest': 'document'}):
            with self.subTest(headers=headers):
                response = self.client.get(f'/api/items/{self.item_id}', headers=headers)
                self.assertEqual(response.status_code, 403)
        self.assertEqual(self.store.get_item(self.item_id)['status'], 'new')


if __name__ == '__main__':
    unittest.main()
