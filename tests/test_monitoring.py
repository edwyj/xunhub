import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from xunhub.app import create_app
from xunhub.config import Settings
from xunhub.models import IncomingEvent


class MonitorSelectionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.data = Path(self.temp.name)
        binding = self.data / 'wechat-test.json'
        binding.write_text(json.dumps(dict(account_dir=str(self.data / 'wx-test'),
            account_id='a' * 20, chats=[dict(chat_id='123@chatroom', source_name='虚构班群')],
            since=1, poll_seconds=5)), encoding='utf-8')
        self.settings = Settings(qq_account_id='9001', qq_groups={'8001': '虚构通知群'},
            qq_database=dict(enabled=True, account_dir=str(self.data / '9001')),
            wechat_database=dict(enabled=True, binding_file=str(binding)))
        self.app = create_app(self.data, self.settings)
        self.client = TestClient(self.app, base_url='http://127.0.0.1:8765')

    def change(self, platform, kind, target_id, enabled, **fields):
        return self.client.put('/api/monitoring', json=dict(platform=platform, kind=kind,
            target_id=target_id, enabled=enabled, **fields))

    def test_legacy_selections_survive_and_can_both_be_paused(self):
        state = self.client.get('/api/monitoring').json()
        self.assertEqual(state['platforms'], {'qq': True, 'wechat': True})
        self.assertEqual({(t['target_id'], t['enabled']) for t in state['targets']},
                         {('8001', True), ('123@chatroom', True)})
        for t in state['targets']:
            response = self.change(t['platform'], t['kind'], t['target_id'], False, revision=t['revision'])
            self.assertEqual(response.status_code, 200)
        reopened = TestClient(create_app(self.data, self.settings), base_url='http://127.0.0.1:8765')
        after_restart = reopened.get('/api/monitoring').json()['targets']
        self.assertEqual(len(after_restart), 2)
        self.assertTrue(all(not t['enabled'] for t in after_restart))

    def test_overview_reception_reads_only_followed_scopes_without_scanning_messages(self):
        store = self.app.state.store
        store.collector_state('qq_database:9001:group:8001', 'gap', '虚构缺口')
        store.collector_state('wechat_background', 'recovering', '虚构重连')
        query = '/api/sources?status_only=true'
        with patch.object(store, 'list_sources', side_effect=AssertionError('message history scanned')):
            view = self.client.get(query).json()['sources']
            self.assertEqual({row['platform']: row['collector_state'] for row in view},
                             {'qq': 'gap', 'wechat': 'recovering'})
            self.assertTrue(all(row['monitoring_enabled'] for row in view))
            self.assertEqual(self.change('qq', 'group', '8001', False).status_code, 200)
            store.collector_state('wechat_background', 'receiving', '平台运行，尚未核对所选会话')
            [followed] = self.client.get(query).json()['sources']
            self.assertEqual((followed['platform'], followed['collector_state']), ('wechat', 'unknown'))

    def test_qq_backfill_status_expires_and_disconnect_overrides_it(self):
        store = self.app.state.store
        scope = 'qq_database:9001:group:8001'
        states = store.list_collectors

        def qq_state():
            view = self.client.get('/api/sources?status_only=true').json()['sources']
            return next(row['collector_state'] for row in view if row['platform'] == 'qq')

        store.collector_state(scope, 'catching_up_with_gap', '虚构补采')
        self.assertEqual(qq_state(), 'catching_up_with_gap')
        stale = datetime.now(timezone.utc) - timedelta(seconds=61)
        with patch.object(store, 'list_collectors', side_effect=lambda: [
            dict(row, updated_at=stale.isoformat()) for row in states()
        ]):
            self.assertEqual(qq_state(), 'unknown')
        store.collector_state('qq_database', 'disconnected', '虚构中断')
        self.assertEqual(qq_state(), 'disconnected')

    def test_discovery_does_not_enable_and_same_qq_number_can_be_group_and_direct(self):
        from xunhub.monitoring import MonitorRegistry
        registry = MonitorRegistry(self.app.state.store)
        registry.discover('qq', '9001', [('group', '8001', '其他别名'), ('direct', '8001', '虚构同学')])
        registry.discover('qq', '9002', [('group', '4444', '其他账号')])
        state = self.client.get('/api/monitoring').json()['targets']
        self.assertFalse(any(t['target_id'] == '4444' for t in state))
        group, = [t for t in state if t['platform'] == 'qq' and t['kind'] == 'group']
        peer, = [t for t in state if t['platform'] == 'qq' and t['kind'] == 'direct']
        self.assertEqual(group['name'], '虚构通知群')
        self.assertFalse(peer['enabled'])
        response = self.change('qq', 'direct', '8001', True, revision=peer['revision'])
        self.assertEqual(response.status_code, 200)
        self.assertEqual({t.source_id for t in registry.active('qq', '9001')}, {'qq:8001', 'qq:direct:9001:8001'})
        self.assertEqual(self.change('qq', 'direct', '8001', False, revision=peer['revision']).status_code, 409)

    def test_qq_discovery_replaces_numbers_but_preserves_custom_and_selected_state(self):
        from xunhub.monitoring import MonitorRegistry
        registry = MonitorRegistry(self.app.state.store)
        registry.discover('qq', '9001', [('group', '8100', 'QQ群 8100'), ('direct', '7001', 'QQ私聊 7001')])
        self.assertEqual(self.change('qq', 'group', '8100', True, revision=0).status_code, 200)
        self.assertEqual(self.change('qq', 'direct', '7001', True, revision=0, name='我写的备注').status_code, 200)
        old = next(t for t in registry.active('qq', '9001') if t.target_id == '8100')
        registry.discover('qq', '9001', [('group', '8100', '官方群名'), ('direct', '7001', 'QQ 官方备注')])
        current = {t.target_id: t for t in registry.active('qq', '9001')}
        self.assertEqual(current['8100'].name, '官方群名')
        self.assertEqual(current['8100'].revision, old.revision)
        self.assertEqual(current['8100'].selected_at, old.selected_at)
        self.assertEqual(current['7001'].name, '我写的备注')

    def test_new_selection_keeps_existing_history_and_drops_in_flight_events_after_pause(self):
        from xunhub.monitoring import MonitorRegistry
        self.assertEqual(self.change('qq', 'direct', '7001', True, name='虚构好友').status_code, 200)
        registry = MonitorRegistry(self.app.state.store)
        target, = [t for t in registry.active('qq', '9001') if t.kind == 'direct']
        now = datetime.now(timezone.utc)

        def event(identity, offset):
            return IncomingEvent(platform='qq', source_id='qq:direct:9001:7001', source_name='虚构好友',
                capture_method='qq_db', message_id=identity, content='虚构文字',
                original_timestamp=now + timedelta(seconds=offset))

        hub = self.app.state.hub
        self.assertTrue(hub.ingest(event('old', -60), monitor=target)['ignored'])
        kept = hub.ingest(event('new', 1), monitor=target)['message_id']
        self.assertEqual(self.change('qq', 'direct', '7001', False, revision=target.revision).status_code, 200)
        self.assertTrue(hub.ingest(event('in-flight', 2), monitor=target)['ignored'])
        sources = self.client.get('/api/sources').json()['sources']
        self.assertFalse(next(source for source in sources if source['id'] == target.source_id)['monitoring_enabled'])
        self.assertEqual(self.app.state.store.message_count(), 1)
        self.assertIsNotNone(self.app.state.store.get_message(kept))

    def test_manual_ids_are_typed_and_cannot_cross_account(self):
        self.assertEqual(self.change('qq', 'direct', '9001', True, name='自己').status_code, 422)
        self.assertEqual(self.change('wechat', 'group', 'wxid_test', True, name='类型错误').status_code, 422)
        self.assertEqual(self.change('wechat', 'direct', 'wxid_test', True, name='虚构同学').status_code, 200)
        unconfigured = TestClient(create_app(self.data / 'other', Settings()), base_url='http://127.0.0.1:8765')
        self.assertEqual(unconfigured.put('/api/monitoring', json=dict(platform='qq', kind='group',
            target_id='8001', enabled=True, name='虚构群')).status_code, 409)
