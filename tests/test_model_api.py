"""Model settings HTTP tests with fake digest/worker and a temp store."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from xunhub.model_api import create_model_controller, create_model_router
from xunhub.model_settings import ModelController, ModelSettingsStore
from xunhub.store import Store


class FakeTransport:
    def __init__(self):
        self._process = None
        self.threads = 2
        self.idle_seconds = 60
        self.fail = False

    def reconfigure(self, **kwargs):
        if self.fail:
            from xunhub.local_model_transport import LocalModelTransportError
            raise LocalModelTransportError('model_unavailable', retryable=True)


class FakeDigest:
    def __init__(self):
        self.transport = FakeTransport()


class FakeWorker:
    def __init__(self):
        self.enabled = True
        self.urgent = object()
        self.stats = {}

    def set_enabled(self, value):
        self.enabled = bool(value)
        if not self.enabled:
            self.urgent = None

    def set_urgent(self, value):
        self.urgent = value


class ModelApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / 'x.sqlite3')
        self.settings_store = ModelSettingsStore(self.store)
        self.digest = FakeDigest()
        self.worker = FakeWorker()
        self.base = SimpleNamespace(enabled=True, threads=2, idle_seconds=60, urgent_mode='notify')
        self.configured = True
        self.client = TestClient(self.app(), base_url='http://127.0.0.1:8767')

    def tearDown(self):
        self.tmp.cleanup()

    def app(self):
        controller = ModelController(self.digest, self.worker, self.base, self.settings_store,
                                     transport_factory=FakeTransport,
                                     urgent_factory=lambda mode: SimpleNamespace(mode=mode),
                                     configured=self.configured)
        app = FastAPI()
        app.include_router(create_model_router(controller))
        return app

    def test_get_returns_resolved_settings_and_state(self):
        body = self.client.get('/api/model/settings').json()
        self.assertEqual(set(body), {'settings', 'state'})
        self.assertEqual(body['settings']['threads'], 2)
        self.assertEqual(body['settings']['battery_policy'], 'keep_running')
        self.assertEqual(body['settings']['refresh_hours'], 5)
        self.assertIn('loaded', body['state'])
        self.assertEqual(body['state']['sources']['threads'], 'config')

    def test_put_rejects_non_json_with_415(self):
        response = self.client.put('/api/model/settings', content=b'threads=6',
                                   headers={'content-type': 'text/plain'})
        self.assertEqual(response.status_code, 415)

    def test_put_rejects_invalid_threads_with_422_naming_the_field(self):
        response = self.client.put('/api/model/settings', json={'threads': 17})
        self.assertEqual(response.status_code, 422)
        self.assertIn('threads', str(response.json()))

    def test_put_enable_without_runtime_is_409(self):
        self.configured = False
        self.client = TestClient(self.app(), base_url='http://127.0.0.1:8767')
        response = self.client.put('/api/model/settings', json={'model_enabled': True})
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()['detail']['code'], 'not_configured')

    def test_put_applies_and_returns_new_state(self):
        response = self.client.put('/api/model/settings', json={'threads': 6})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['settings']['threads'], 6)
        self.assertEqual(response.json()['state']['sources']['threads'], 'database')

    def test_reset_restores_file_values(self):
        self.client.put('/api/model/settings', json={'threads': 6})
        response = self.client.post('/api/model/settings/reset', json={'keys': ['threads']})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['settings']['threads'], 2)
        self.assertEqual(response.json()['state']['sources']['threads'], 'config')

    def test_put_maps_transport_failure_to_409_and_keeps_store_clean(self):
        self.digest.transport.fail = True
        response = self.client.put('/api/model/settings', json={'threads': 6})
        self.assertEqual(response.status_code, 409)
        self.assertEqual(self.settings_store.load(), {})

    def test_endpoint_mode_can_be_enabled(self):
        from types import SimpleNamespace as NS
        base = NS(enabled=False, threads=2, idle_seconds=15, urgent_mode='off',
                  server_file='', model_file='', model='m',
                  endpoint='http://127.0.0.1:8146')
        digest, worker = FakeDigest(), FakeWorker()
        controller = create_model_controller(self.store, NS(local_digest=base), digest, worker)
        self.assertTrue(controller.state()['configured'])
        state = controller.apply({'model_enabled': True})
        self.assertTrue(state['model_enabled'])

    def test_preset_endpoint_applies_known_preset(self):
        response = self.client.post('/api/model/settings/preset', json={'name': 'saver'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['settings']['urgent_mode'], 'off')


if __name__ == '__main__':
    unittest.main()
