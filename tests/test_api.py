import hashlib
import hmac
import json
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from xunhub.app import create_app
from xunhub.config import Settings
from xunhub.window_reader import collector_key
from xunhub.models import IncomingEvent


class APITests(unittest.TestCase):
    def test_native_notification_preference_and_managed_health(self):
        self.app.state.store.collector_state('desktop-notifier', 'ready', '测试本机提醒')
        health = self.client.get('/api/health').json()
        self.assertEqual(health['notification_scope'], 'desktop_runtime')
        self.assertTrue(health['desktop_notifications']['managed'])
        self.assertTrue(health['desktop_notifications']['enabled'])
        response = self.client.post('/api/notifications/desktop', json={'enabled': False})
        self.assertEqual(response.status_code, 200)
        self.assertFalse(self.client.get('/api/health').json()['desktop_notifications']['enabled'])
        from xunhub.desktop_notify import get_desktop_enabled
        self.assertFalse(get_desktop_enabled(self.tmp.name))

    def test_ocr_frame_increment_does_not_claim_verified_live_source(self):
        from xunhub.window_reader import build_ocr_event
        self.app.state.hub.ingest(build_ocr_event('测试群', {'kind': 'increment', 'content': '通知：请签到'}, 'a' * 64))
        source = next(s for s in self.client.get('/api/sources').json()['sources'] if s['platform'] == 'wechat')
        self.assertEqual(source['status'], 'sample')
        self.assertEqual(self.client.get('/api/reminders').json()['reminders'], [])

    def test_evidence_requires_association_and_blocks_foreign_website_embedding(self):
        evidence_dir = Path(self.tmp.name) / 'evidence'
        evidence_dir.mkdir()
        image_id = 'a' * 64
        from PIL import Image
        Image.new('RGB', (10, 10), 'white').save(evidence_dir / (image_id + '.png'))
        self.assertEqual(self.client.get('/api/evidence/' + image_id).status_code, 404)
        self.app.state.hub.ingest(IncomingEvent(platform='wechat', source_id='wechat:test', source_name='测试群',
            capture_method='wechat_ocr', content='通知：签到', raw={'evidence_id': image_id, 'historical_sample': True}))
        item = self.client.get('/api/inbox').json()['items'][0]
        self.assertEqual(item['message']['evidence_id'], image_id)
        response = self.client.get('/api/evidence/' + image_id)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers['content-type'], 'image/png')
        self.assertEqual(response.headers['cross-origin-resource-policy'], 'same-origin')
        self.assertEqual(self.client.get('/api/evidence/' + image_id, headers={'Sec-Fetch-Site': 'cross-site'}).status_code, 403)
        self.assertEqual(self.client.get('/api/evidence/' + 'b' * 64).status_code, 404)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        settings = Settings(qq_groups={'123': '测试通知群'}, onebot_secret='unit-test-secret')
        self.app = create_app(Path(self.tmp.name), settings)
        self.client = TestClient(self.app, base_url='http://127.0.0.1:8765')

    def tearDown(self):
        self.client.close()
        self.tmp.cleanup()

    def send_onebot(self, payload, secret='unit-test-secret'):
        body = json.dumps(payload, ensure_ascii=False).encode()
        signature = hmac.new(secret.encode(), body, hashlib.sha1).hexdigest()
        return self.client.post('/ingest/onebot', content=body,
                                headers={'Content-Type': 'application/json', 'X-Signature': 'sha1=' + signature})

    @staticmethod
    def payload(group='123'):
        return dict(post_type='message', message_type='group', group_id=group,
                    message_id=10, time=1792404000, user_id=42,
                    sender={'nickname': '老师'}, message=[
                        {'type': 'text', 'data': {'text': '通知：今晚20:00前签到'}},
                        {'type': 'image', 'data': {'file': 'image.png', 'url': 'https://invalid.test/private'}},
                    ])

    def test_manual_import_produces_queryable_item_and_evidence(self):
        response = self.client.post('/api/messages', json=dict(platform='dingtalk', source_name='手动群', content='通知：请明天12:00前提交作业'))
        self.assertEqual(response.status_code, 201)
        items = self.client.get('/api/inbox').json()['items']
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]['message']['capture_method'], 'manual')
        self.assertIsNone(items[0]['deadline'])

    def test_manual_import_cannot_impersonate_live_source(self):
        response = self.client.post('/api/messages', json=dict(platform='qq', source_name='测试通知群', content='通知：签到', capture_method='onebot'))
        self.assertEqual(response.status_code, 422)

    def test_allowlisted_onebot_event_keeps_attachment_unparsed(self):
        response = self.send_onebot(self.payload())
        self.assertEqual(response.status_code, 200)
        item = self.client.get('/api/inbox').json()['items'][0]
        self.assertEqual(item['message']['attachments'][0]['status'], 'card_only')
        self.assertEqual(item['message']['source_name'], '测试通知群')
        self.assertEqual(item['message']['completeness'], 'partial')
        self.assertNotIn('https://invalid.test/private', item['evidence'])

    def test_repeated_onebot_delivery_is_idempotent(self):
        self.send_onebot(self.payload())
        response = self.send_onebot(self.payload())
        self.assertTrue(response.json()['duplicate'])
        self.assertEqual(self.client.get('/api/health').json()['messages'], 1)

    def test_invalid_signature_cannot_write_messages(self):
        self.assertEqual(self.send_onebot(self.payload(), 'wrong').status_code, 401)
        self.assertEqual(self.client.get('/api/health').json()['messages'], 0)

    def test_unselected_group_is_not_stored(self):
        response = self.send_onebot(self.payload('999'))
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()['ignored'])
        self.assertEqual(self.client.get('/api/health').json()['messages'], 0)

    def test_disabled_receiver_rejects_request(self):
        app = create_app(Path(self.tmp.name) / 'disabled', Settings())
        with TestClient(app, base_url='http://127.0.0.1:8765') as client:
            response = client.post('/ingest/onebot', json=self.payload())
        self.assertEqual(response.status_code, 503)

    def test_untrusted_website_cannot_mutate_local_inbox(self):
        response = self.client.post('/api/demo', headers={'Origin': 'https://evil.example'})
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.client.get('/api/health').json()['messages'], 0)

    def test_untrusted_host_is_blocked(self):
        self.assertEqual(self.client.get('/api/inbox', headers={'Host': 'evil.example'}).status_code, 400)

    def test_oversize_body_is_rejected_before_storage(self):
        response = self.client.post('/api/messages', content=b'x' * 300000,
                                    headers={'Content-Type': 'application/json'})
        self.assertEqual(response.status_code, 413)

    def test_demo_does_not_mark_real_sources_connected(self):
        self.client.post('/api/demo')
        sources = self.client.get('/api/sources').json()['sources']
        real = [s for s in sources if s.get('id') == 'qq:123'][0]
        self.assertEqual(real['status'], 'not_received')
        self.assertTrue(any(s.get('method') == 'demo' for s in sources))

    def test_confirm_and_refresh_persists_state(self):
        response = self.client.post('/api/messages', json=dict(platform='qq', source_name='手动群', content='通知：签到'))
        item_id = response.json()['item_id']
        self.assertEqual(self.client.post(f'/api/items/{item_id}/state', json={'state': 'done'}).status_code, 200)
        self.assertEqual(self.client.get('/api/inbox').json()['items'][0]['status'], 'done')
        self.assertEqual(self.client.get('/api/reminders').json()['reminders'], [])

    def test_unknown_item_and_invalid_state_are_clear_errors(self):
        self.assertEqual(self.client.post('/api/items/missing/state', json={'state': 'done'}).status_code, 404)
        self.assertEqual(self.client.post('/api/items/missing/state', json={'state': 'invalid'}).status_code, 422)

    def test_malformed_onebot_is_rejected_without_server_error(self):
        payload = self.payload()
        payload['time'] = 'not-a-timestamp'
        self.assertEqual(self.send_onebot(payload).status_code, 422)

    def test_regular_messages_are_queryable_without_becoming_items(self):
        self.client.post('/api/messages', json=dict(platform='qq', source_name='手动群', content='午饭不错'))
        recent = self.client.get('/api/messages/recent').json()['messages']
        self.assertEqual(recent[0]['event']['content'], '午饭不错')
        self.assertNotIn('raw', recent[0]['event'])
        self.assertEqual(self.client.get('/api/inbox').json()['items'], [])

    def test_different_accounts_cannot_collide_on_same_message_id(self):
        payload = self.payload()
        payload['self_id'] = 9
        self.send_onebot(payload)
        payload['self_id'] = 10
        self.send_onebot(payload)
        self.assertEqual(self.client.get('/api/health').json()['messages'], 2)

    def test_one_window_failure_is_not_hidden_by_another_receiving_window(self):
        app = create_app(Path(self.tmp.name) / 'multi-window', Settings(qq_group_names=['甲群', '乙群']))
        app.state.store.collector_state(collector_key('qq', '甲群'), 'unreadable', '当前窗口不可读')
        app.state.store.collector_state(collector_key('qq', '乙群'), 'receiving', '连接有活动')
        with TestClient(app, base_url='http://127.0.0.1:8765') as client:
            data = client.get('/api/sources').json()
        self.assertEqual(len(data['collectors']), 2)
        source = next(s for s in data['sources'] if s['name'] == '甲群')
        self.assertEqual(source['collector_state'], 'unreadable')

    def test_background_failure_is_not_replaced_by_legacy_window_status(self):
        store = self.app.state.store
        self.app.state.hub.ingest(IncomingEvent(platform='qq', source_id='qq:123',
            source_name='测试通知群', message_id='9:1', content='通知：测试', capture_method='onebot'))
        store.collector_state(collector_key('qq', '测试通知群'), 'receiving', '旧窗口可读')
        store.collector_state('qq_background', 'disconnected', '后台中断；存在未核对缺口')
        source = next(s for s in self.client.get('/api/sources').json()['sources'] if s['id'] == 'qq:123')
        self.assertEqual(source['collector_state'], 'disconnected')
        self.assertIn('缺口', source['collector_detail'])

    def test_stale_background_gap_heartbeat_is_unknown_and_retains_gap_detail(self):
        store = self.app.state.store
        store.collector_state('qq_background', 'gap', '存在未核对缺口')
        with store.connection() as db:
            db.execute("UPDATE collectors SET updated_at='2000-01-01T00:00:00+00:00' WHERE id='qq_background'")
        backend = next(c for c in self.client.get('/api/sources').json()['collectors'] if c['id'] == 'qq_background')
        self.assertEqual(backend['state'], 'unknown')
        self.assertIn('缺口', backend['detail'])

    def test_wechat_database_sample_resolves_configured_source_and_keeps_probe_status(self):
        app = create_app(Path(self.tmp.name) / 'wechat-db', Settings(wechat_chats=['虚构班群']))
        app.state.hub.ingest(IncomingEvent(platform='wechat', source_id='wechat-db:fictional',
            source_name='虚构班群', message_id='fictional:1', content='通知：虚构历史样本',
            capture_method='wechat_db', raw={'historical_sample': True}))
        app.state.store.collector_state(collector_key('wechat', '虚构班群'), 'receiving', '旧窗口可读')
        app.state.store.collector_state('wechat_db_probe', 'stopped', '数据库样本验证结束；实时仍未验收')
        with TestClient(app, base_url='http://127.0.0.1:8765') as client:
            data = client.get('/api/sources').json()
        matching = [s for s in data['sources'] if s['name'] == '虚构班群']
        self.assertEqual(len(matching), 1)
        self.assertEqual(matching[0]['id'], 'wechat-db:fictional')
        self.assertEqual(matching[0]['status'], 'sample')
        self.assertEqual(matching[0]['collector_state'], 'stopped')
        self.assertIn('未验收', matching[0]['collector_detail'])

    def test_database_source_replaces_legacy_display_but_keeps_both_records(self):
        app = create_app(Path(self.tmp.name) / 'wechat-upgrade', Settings(wechat_chats=['虚构班群']))
        for source_id, method in [('wechat:legacy', 'wechat_ocr'), ('wechat-db:fictional', 'wechat_db')]:
            app.state.hub.ingest(IncomingEvent(platform='wechat', source_id=source_id,
                source_name='虚构班群', message_id=source_id, content='虚构历史记录',
                capture_method=method, raw={'historical_sample': True}))
        with TestClient(app, base_url='http://127.0.0.1:8765') as client:
            matching = [s for s in client.get('/api/sources').json()['sources'] if s['name'] == '虚构班群']
            self.assertEqual(len(matching), 1)
            self.assertEqual(matching[0]['method'], 'wechat_db')
            self.assertEqual(len(client.get('/api/messages/recent').json()['messages']), 2)

    def test_named_qq_source_prefers_backend_over_older_window_source(self):
        app = create_app(Path(self.tmp.name) / 'qq-upgrade', Settings(qq_group_names=['虚构通知群']))
        for source_id, method in [('qq:legacy', 'qq_ui'), ('qq:123', 'onebot')]:
            app.state.hub.ingest(IncomingEvent(platform='qq', source_id=source_id,
                source_name='虚构通知群', message_id=source_id, content='虚构历史记录',
                capture_method=method, raw={'historical_sample': True}))
        app.state.store.collector_state('qq_background', 'disconnected', '后台尚未恢复')
        with TestClient(app, base_url='http://127.0.0.1:8765') as client:
            matching = [s for s in client.get('/api/sources').json()['sources'] if s['name'] == '虚构通知群']
            self.assertEqual(len(matching), 1)
            self.assertEqual(matching[0]['method'], 'onebot')
            self.assertEqual(matching[0]['collector_state'], 'disconnected')
            self.assertEqual(len(client.get('/api/messages/recent').json()['messages']), 2)

    def test_stale_recovery_heartbeat_does_not_claim_active_retries(self):
        store = self.app.state.store
        key = collector_key('qq', '测试通知群')
        store.collector_state(key, 'recovering', '正在重试')
        with store.connection() as db:
            db.execute('UPDATE collectors SET updated_at=? WHERE id=?', ('2000-01-01T00:00:00+00:00', key))
        source = next(s for s in self.client.get('/api/sources').json()['sources'] if s['name'] == '测试通知群')
        self.assertEqual(source['collector_state'], 'unknown')

    def test_historical_samples_do_not_mark_live_source_as_verified(self):
        self.app.state.hub.ingest(IncomingEvent(platform='qq', source_id='qq:123', source_name='测试通知群',
            content='通知：签到', capture_method='qq_ui', raw={'historical_sample': True}))
        source = next(s for s in self.client.get('/api/sources').json()['sources'] if s['id']=='qq:123')
        self.assertEqual(source['status'], 'sample')
        item = self.client.get('/api/inbox').json()['items'][0]
        self.assertTrue(item['message']['historical_sample'])

    def test_newly_observed_window_row_is_not_verified_live_delivery(self):
        self.app.state.hub.ingest(IncomingEvent(platform='qq', source_id='qq:123', source_name='测试通知群',
            content='通知：签到', capture_method='qq_ui', raw={'sample_only': True}))
        source = next(s for s in self.client.get('/api/sources').json()['sources'] if s['id'] == 'qq:123')
        self.assertEqual(source['status'], 'sample')
        self.assertEqual(source['live_count'], 0)
        item = self.client.get('/api/inbox').json()['items'][0]
        self.assertTrue(item['message']['observation_only'])
        self.assertFalse(item['message']['historical_sample'])

    def test_legacy_window_reminder_is_not_dispatched_without_explicit_snooze(self):
        from xunhub.models import Candidate
        store = self.app.state.store
        message_id, _ = store.save_event(IncomingEvent(platform='qq', source_id='qq:123',
            source_name='测试通知群', content='通知：签到', capture_method='qq_ui'))
        store.finish_analysis(message_id, Candidate(title='旧窗口观察', summary='通知：签到',
            evidence='通知：签到', priority='immediate'))
        self.assertEqual(len(store.list_reminders()), 1)
        self.assertEqual(self.client.get('/api/reminders').json()['reminders'], [])
        item_id = store.item_for_message(message_id)
        store.set_state(item_id, 'snoozed', '2099-01-01T00:00:00+00:00')
        self.assertEqual(len(self.client.get('/api/reminders').json()['reminders']), 1)

    def test_old_pending_backlog_does_not_hide_a_fresh_reminder(self):
        from xunhub.models import Candidate
        store = self.app.state.store
        event = IncomingEvent(platform='manual', source_id='backlog', source_name='虚构旧队列', content='通知')
        expired = Candidate(title='过期虚构事项', summary='旧通知', evidence='旧通知',
                            priority='immediate', deadline='2000-01-01T00:00:00+00:00')
        with store.connection() as db:
            db.executemany('INSERT INTO messages(id,source_id,event_json,created_at) VALUES(?,?,?,?)',
                [(f'm{n}', 'backlog', event.model_dump_json(), '2000-01-01') for n in range(500)])
            db.executemany('INSERT INTO items(id,message_id,candidate_json,created_at,updated_at) VALUES(?,?,?,?,?)',
                [(f'i{n}', f'm{n}', expired.model_dump_json(), '2000-01-01', '2000-01-01') for n in range(500)])
            db.executemany('INSERT INTO reminders(id,item_id,due_at,created_at) VALUES(?,?,?,?)',
                [(f'r{n}', f'i{n}', '2000-01-01T00:00:00+00:00', '2000-01-01') for n in range(500)])
        new = self.client.post('/api/messages', json=dict(platform='manual', source_name='虚构新通知', content='通知：请签到')).json()
        reminders = self.client.get('/api/reminders').json()['reminders']
        self.assertEqual([r['item_id'] for r in reminders], [new['item_id']])

    def test_legacy_native_backlog_without_deadlines_is_filtered_before_web_limit(self):
        from xunhub.models import Candidate
        store = self.app.state.store
        event = IncomingEvent(platform='qq', source_id='fictional:old-native',
            source_name='虚构旧后台队列', capture_method='onebot', content='通知：今晚签到',
            original_timestamp='2000-01-01T20:00:00+08:00',
            observed_at='2000-01-01T20:00:01+08:00')
        old = Candidate(title='虚构旧签到', summary=event.content,
                        evidence=event.content, priority='immediate')
        with store.connection() as db:
            db.executemany('INSERT INTO messages(id,source_id,event_json,created_at) VALUES(?,?,?,?)',
                [(f'native-m{n}', event.source_id, event.model_dump_json(), '2000-01-01') for n in range(500)])
            db.executemany('INSERT INTO items(id,message_id,candidate_json,created_at,updated_at) VALUES(?,?,?,?,?)',
                [(f'native-i{n}', f'native-m{n}', old.model_dump_json(), '2000-01-01', '2000-01-01') for n in range(500)])
            db.executemany('INSERT INTO reminders(id,item_id,due_at,created_at) VALUES(?,?,?,?)',
                [(f'native-r{n}', f'native-i{n}', '2000-01-01T00:00:00+00:00', '2000-01-01') for n in range(500)])
        fresh = self.client.post('/api/messages', json=dict(platform='manual',
            source_name='虚构新手动通知', content='通知：请签到')).json()
        reminders = self.client.get('/api/reminders').json()['reminders']
        self.assertEqual([row['item_id'] for row in reminders], [fresh['item_id']])
        self.assertEqual(store.message_count(), 501)
        self.assertEqual(store.get_item('native-i0')['priority'], 'immediate')


if __name__ == '__main__':
    unittest.main()
