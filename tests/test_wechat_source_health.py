import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from xunhub.app import create_app
from xunhub.config import Settings
from xunhub.models import IncomingEvent


class WechatBackgroundHealthTests(unittest.TestCase):
    def test_backend_failure_or_stop_overrides_still_active_scope_without_erasing_diagnostic(self):
        with tempfile.TemporaryDirectory() as directory:
            app = create_app(Path(directory), Settings(wechat_chats=['虚构班群']))
            app.state.hub.ingest(IncomingEvent(platform='wechat', source_id='wechat-db:fictional',
                source_name='虚构班群', content='虚构历史记录', capture_method='wechat_db',
                raw={'historical_sample': True}))
            with TestClient(app, base_url='http://127.0.0.1:8765') as client:
                for backend_state in ('recovering', 'disconnected', 'stopped'):
                    for scope_state in ('receiving', 'connecting', 'gap', 'starting', 'recovering'):
                        with self.subTest(backend=backend_state, scope=scope_state):
                            app.state.store.collector_state('wechat_background', backend_state,
                                                           '实际读取进程已中断或停止')
                            app.state.store.collector_state('wechat-background:fictional', scope_state,
                                                           '该群先前存在未核对缺口')
                            source = client.get('/api/sources').json()['sources'][0]
                            self.assertEqual(source['collector_state'], backend_state)
                            self.assertIn('实际读取进程', source['collector_detail'])
                            self.assertIn('未核对缺口', source['collector_detail'])
                            stored = next(row for row in app.state.store.list_collectors()
                                          if row['id'] == 'wechat-background:fictional')
                            self.assertEqual(stored['state'], scope_state)
                            self.assertEqual(stored['detail'], '该群先前存在未核对缺口')

    def test_backend_receiving_does_not_hide_scope_failure_or_gap(self):
        with tempfile.TemporaryDirectory() as directory:
            app = create_app(Path(directory), Settings(wechat_chats=['虚构班群']))
            app.state.hub.ingest(IncomingEvent(platform='wechat', source_id='wechat-db:fictional',
                source_name='虚构班群', content='虚构历史记录', capture_method='wechat_db',
                raw={'historical_sample': True}))
            app.state.store.collector_state('wechat_background', 'receiving', '另一个群仍在接收')
            app.state.store.collector_state('wechat_db_probe', 'receiving', '此前旧验证')
            with TestClient(app, base_url='http://127.0.0.1:8765') as client:
                for state in ('disconnected', 'gap'):
                    with self.subTest(scope=state):
                        app.state.store.collector_state('wechat-background:fictional', state,
                                                       '仅该群读取失败或存在缺口')
                        source = client.get('/api/sources').json()['sources'][0]
                        self.assertEqual(source['collector_state'], state)
                        self.assertIn('仅该群', source['collector_detail'])

    def test_each_database_source_uses_its_own_background_state(self):
        with tempfile.TemporaryDirectory() as directory:
            app = create_app(Path(directory), Settings(wechat_chats=['虚构甲群', '虚构乙群']))
            for suffix, name in [('a', '虚构甲群'), ('b', '虚构乙群')]:
                app.state.hub.ingest(IncomingEvent(platform='wechat', source_id='wechat-db:' + suffix,
                    source_name=name, content='虚构历史记录', capture_method='wechat_db',
                    raw={'historical_sample': True}))
            app.state.store.collector_state('wechat_background', 'gap', '至少一个会话存在疑点；覆盖未知')
            app.state.store.collector_state('wechat-background:a', 'gap', '甲群存在未核对缺口')
            app.state.store.collector_state('wechat-background:b', 'receiving', '乙群快照已核对；覆盖未知')
            with TestClient(app, base_url='http://127.0.0.1:8765') as client:
                sources = {row['id']: row for row in client.get('/api/sources').json()['sources']}
            self.assertEqual(sources['wechat-db:a']['collector_state'], 'gap')
            self.assertIn('甲群', sources['wechat-db:a']['collector_detail'])
            self.assertEqual(sources['wechat-db:b']['collector_state'], 'receiving')
            self.assertIn('乙群', sources['wechat-db:b']['collector_detail'])

    def test_current_background_health_takes_precedence_over_probe_and_window(self):
        with tempfile.TemporaryDirectory() as directory:
            app = create_app(Path(directory), Settings(wechat_chats=['虚构班群']))
            app.state.hub.ingest(IncomingEvent(platform='wechat', source_id='wechat-db:fictional',
                source_name='虚构班群', content='虚构历史记录', capture_method='wechat_db',
                raw={'historical_sample': True}))
            app.state.store.collector_state('wechat_db_probe', 'receiving', '此前历史验证记录')
            app.state.store.collector_state('wechat_background', 'disconnected', '当前读取中断；覆盖未知')
            with TestClient(app, base_url='http://127.0.0.1:8765') as client:
                sources = client.get('/api/sources').json()['sources']
            matching = [row for row in sources if row['name'] == '虚构班群']
            self.assertEqual(len(matching), 1)
            self.assertEqual(matching[0]['collector_state'], 'disconnected')
            self.assertIn('覆盖未知', matching[0]['collector_detail'])
            self.assertEqual(matching[0]['coverage'], 'unknown')

    def test_stale_new_background_never_falls_back_to_healthy_old_probe(self):
        with tempfile.TemporaryDirectory() as directory:
            app = create_app(Path(directory), Settings(wechat_chats=['虚构班群']))
            app.state.hub.ingest(IncomingEvent(platform='wechat', source_id='wechat-db:fictional',
                source_name='虚构班群', content='虚构历史记录', capture_method='wechat_db',
                raw={'historical_sample': True}))
            app.state.store.collector_state('wechat_db_probe', 'receiving', '此前验证')
            app.state.store.collector_state('wechat_background', 'gap', '先前存在未核对缺口；覆盖未知')
            with app.state.store.connection() as db:
                db.execute("UPDATE collectors SET updated_at='2000-01-01T00:00:00+00:00' WHERE id='wechat_background'")
            with TestClient(app, base_url='http://127.0.0.1:8765') as client:
                source = client.get('/api/sources').json()['sources'][0]
            self.assertEqual(source['collector_state'], 'unknown')
            self.assertIn('缺口', source['collector_detail'])


if __name__ == '__main__':
    unittest.main()
