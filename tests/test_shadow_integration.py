"""Shadow analysis must remain independent of the real inbox/notification path."""
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from pydantic import ValidationError

from xunhub.app import create_app
from xunhub.config import Settings
from xunhub.shadow_api import _public_run


class ShadowIntegrationTests(unittest.TestCase):
    def client(self, directory):
        return TestClient(create_app(directory, Settings(shadow={'enabled': True})),
            base_url='http://127.0.0.1:8765')

    def wait_run(self, client, run_id, status='succeeded'):
        end = time.monotonic() + 5
        while time.monotonic() < end:
            response = client.get('/api/shadow/runs/' + run_id)
            self.assertEqual(response.status_code, 200)
            run = response.json()
            if run['counts'][status] == 12:
                return run
            time.sleep(.02)
        self.fail('shadow jobs did not reach expected state')

    def test_fictional_run_persists_without_creating_real_messages_items_or_reminders(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.client(directory) as client:
                self.assertEqual(client.get('/api/shadow/runs').json()['runs'], [])
                response = client.post('/api/shadow/runs', json={'suite': 'campus-v1'})
                self.assertEqual(response.status_code, 201)
                self.assertFalse(response.json()['model_called'])
                run_id = response.json()['run_id']
                run = self.wait_run(client, run_id)
                for route, field in (('/api/inbox', 'items'), ('/api/reminders', 'reminders')):
                    self.assertEqual(client.get(route).json()[field], [])
                self.assertEqual(client.get('/api/health').json()['messages'], 0)
                self.assertEqual(client.get('/api/health').json()['analysis'], 'rules')
                self.assertNotIn('lease_token', str(run))
                self.assertNotIn('expected', str(run))
                before = run['summary_version']
            with self.client(directory) as client:
                run = client.get('/api/shadow/runs/' + run_id).json()
                self.assertEqual(run['counts']['succeeded'], 12)
                self.assertEqual(run['summary_version'], before)
                self.assertEqual(len(client.get('/api/shadow/runs').json()['runs']), 1)
                self.assertEqual(client.get('/api/health').json()['messages'], 0)

    def test_rejects_unregistered_payload_without_echoing_its_content(self):
        with tempfile.TemporaryDirectory() as directory, self.client(directory) as client:
            for payload in ({'suite': 'secret-private-text'},
                            {'suite': 'campus-v1', 'content': 'secret-private-text'},
                            {'suite': 'campus-v1', 'endpoint': 'secret-private-text'}, ['secret-private-text']):
                response = client.post('/api/shadow/runs', json=payload)
                self.assertEqual(response.status_code, 422)
                self.assertNotIn('secret-private-text', response.text)
            self.assertEqual(client.post('/api/shadow/runs', json={'suite': 'campus-v1'},
                headers={'Origin': 'https://foreign.test'}).status_code, 403)
            self.assertEqual(client.get('/api/shadow/runs').json()['runs'], [])
            response = client.post('/api/shadow/runs', content='[' * 5000 + ']' * 5000,
                                   headers={'Content-Type': 'application/json'})
            self.assertEqual(response.status_code, 422)

    def test_slow_analyzer_does_not_hold_inbox_or_ingestion(self):
        from xunhub.shadow_fixtures import scripted_analyzer
        entered, release = threading.Event(), threading.Event()
        def slow(value):
            entered.set()
            release.wait(3)
            return scripted_analyzer(value)
        with tempfile.TemporaryDirectory() as directory:
            with patch('xunhub.shadow_api.scripted_analyzer', slow):
                with self.client(directory) as client:
                    try:
                        self.assertEqual(client.post('/api/shadow/runs', json={'suite': 'campus-v1'}).status_code, 201)
                        self.assertTrue(entered.wait(2))
                        start = time.monotonic()
                        response = client.post('/api/messages', json={'source_name': '测试源',
                            'content': '今天午饭不错', 'completeness': 'full'})
                        self.assertEqual(response.status_code, 201)
                        self.assertEqual(client.get('/api/health').json()['messages'], 1)
                        self.assertEqual(client.get('/api/inbox').status_code, 200)
                        self.assertLess(time.monotonic() - start, 1.5)
                    finally:
                        release.set()

    def test_shadow_storage_failure_does_not_prevent_normal_app_start(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch('xunhub.shadow_api.ShadowStore', side_effect=OSError('secret-private-path')):
                with self.client(directory) as client:
                    self.assertEqual(client.get('/api/health').status_code, 200)
                    response = client.get('/api/shadow/runs')
                    self.assertEqual(response.status_code, 503)
                    self.assertNotIn('secret-private-path', response.text)

    def test_shutdown_waits_for_inflight_shadow_database_read(self):
        from xunhub.shadow_store import ShadowStore

        reading = threading.Event()
        with tempfile.TemporaryDirectory() as directory:
            client = self.client(directory)
            controller = client.app.state.shadow

            def slow_read(store, **_):
                with store._connection() as connection:
                    connection.execute('SELECT 1').fetchone()
                    reading.set()
                    controller._stop.wait(5)
                    # Keep the connection open past the previous one-second join.
                    time.sleep(1.5)

            with patch.object(ShadowStore, 'next_run', slow_read):
                try:
                    with client:
                        self.assertTrue(reading.wait(5))
                    self.assertFalse(controller._thread.is_alive(), 'lifespan returned with SQLite still open')
                finally:
                    controller._thread.join(5)

    def test_shadow_thread_start_failure_does_not_prevent_normal_app_start(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch('xunhub.shadow_api.ShadowController.start', side_effect=RuntimeError('thread unavailable')):
                with self.client(directory) as client:
                    self.assertEqual(client.get('/api/health').status_code, 200)
                    self.assertEqual(client.get('/api/shadow/runs').status_code, 503)

    def test_summary_version_changes_only_when_results_change(self):
        job = dict(id='a', status='queued', result=None, error_code=None)
        version = _public_run(dict(jobs=[job]))['summary_version']
        for status, error in (('running', None), ('retry_wait', 'analysis_failed'),
                              ('failed', 'invalid_evidence')):
            self.assertEqual(_public_run(dict(jobs=[{**job, 'status': status, 'error_code': error}]))
                ['summary_version'], version)
        self.assertNotEqual(_public_run(dict(jobs=[{**job, 'status': 'succeeded',
            'result': {'decision': 'digest'}}]))['summary_version'], version)

    def test_web_worker_does_not_claim_local_model_jobs(self):
        from xunhub.shadow_fixtures import queue_cases
        from xunhub.shadow_store import ShadowStore
        with tempfile.TemporaryDirectory() as directory:
            store = ShadowStore(Path(directory) / 'shadow.sqlite3')
            run_id = store.create_run('campus-v1', 'local', queue_cases('campus-v1'))
            with self.client(directory) as client:
                for _ in range(3):
                    run = client.get('/api/shadow/runs/' + run_id).json()
                    self.assertEqual(run['counts']['queued'], 12)
                    time.sleep(.03)
                self.assertEqual(client.post('/api/shadow/runs/' + run_id + '/retry').status_code, 409)

    def test_invalid_analysis_is_visible_as_failed_and_can_be_retried(self):
        from xunhub.shadow_models import ShadowError
        with tempfile.TemporaryDirectory() as directory:
            with patch('xunhub.shadow_api.scripted_analyzer', side_effect=ShadowError('invalid_evidence')):
                with self.client(directory) as client:
                    run_id = client.post('/api/shadow/runs', json={'suite': 'campus-v1'}).json()['run_id']
                    run = self.wait_run(client, run_id, 'failed')
                    self.assertTrue(all(j['error_code'] == 'invalid_evidence' for j in run['jobs']))
                    self.assertEqual(client.get('/api/reminders').json()['reminders'], [])
            with self.client(directory) as client:
                self.assertEqual(client.post('/api/shadow/runs/' + run_id + '/retry').json()['retried'], 12)
                self.wait_run(client, run_id)


class ShadowDefaultOffTests(unittest.TestCase):
    def client(self, directory, settings=None):
        return TestClient(create_app(directory, settings or Settings()), base_url='http://127.0.0.1:8765')

    def test_shadow_is_off_by_default_and_touches_no_storage(self):
        with tempfile.TemporaryDirectory() as directory:
            self.assertFalse(Settings().shadow.enabled)
            with self.client(directory) as client:
                controller = client.app.state.shadow
                self.assertFalse(controller.enabled)
                self.assertIsNone(controller._thread)
                for response in (client.get('/api/shadow/runs'),
                                 client.post('/api/shadow/runs', json={'suite': 'campus-v1'}),
                                 client.get('/api/shadow/runs/' + 'a' * 32),
                                 client.post('/api/shadow/runs/' + 'a' * 32 + '/retry')):
                    self.assertEqual(response.status_code, 404)
                    self.assertEqual(response.json()['detail']['code'], 'shadow_disabled')
                self.assertEqual(client.get('/shadow').status_code, 200)
                self.assertEqual(client.get('/api/health').status_code, 200)
            self.assertEqual([p.name for p in Path(directory).glob('shadow*')], [])

    def test_non_boolean_shadow_enabled_is_a_config_error(self):
        with self.assertRaises(ValidationError):
            Settings.model_validate({'shadow': {'enabled': 'yes'}})

    def test_explicitly_enabled_shadow_runs_the_fictional_suite(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.client(directory, Settings(shadow={'enabled': True})) as client:
                self.assertTrue(client.app.state.shadow.enabled)
                self.assertIsNotNone(client.app.state.shadow._thread)
                self.assertEqual(client.post('/api/shadow/runs', json={'suite': 'campus-v1'}).status_code, 201)


if __name__ == '__main__':
    unittest.main()
