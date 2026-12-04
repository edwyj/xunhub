"""ModelController tests with fake digest/worker/transport objects."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from xunhub.model_settings import ModelController, ModelSettingsStore, SettingsError
from xunhub.store import Store


class FakeTransport:
    def __init__(self, threads=2, idle_seconds=60):
        self.threads = threads
        self.idle_seconds = idle_seconds
        self._process = None
        self.reconfigured = []
        self.closed = False
        self.fail = False

    def reconfigure(self, *, threads=None, idle_seconds=None):
        from xunhub.local_model_transport import LocalModelTransportError
        if self.fail:
            raise LocalModelTransportError('model_unavailable', retryable=True)
        self.reconfigured.append((threads, idle_seconds))
        if threads is not None:
            self.threads = threads
        if idle_seconds is not None:
            self.idle_seconds = idle_seconds

    def close(self):
        self.closed = True


class FakeDigest:
    def __init__(self, transport):
        self.transport = transport


class FakeWorker:
    def __init__(self, urgent=None, enabled=True):
        self.enabled = enabled
        self.urgent = urgent
        self.starts = 0
        self.stats = {}

    def set_enabled(self, value):
        self.enabled = bool(value)
        if not self.enabled:
            self.urgent = None

    def start(self):
        self.starts += 1

    def set_refresh_hours(self, hours):
        self.refresh_hours = hours

    def set_battery_policy(self, policy):
        self.battery_policy = policy

    def set_urgent(self, value):
        self.urgent = value


class ControllerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.settings_store = ModelSettingsStore(Store(Path(self.tmp.name) / 'x.sqlite3'))
        self.transport = FakeTransport()
        self.digest = FakeDigest(self.transport)
        self.worker = FakeWorker(urgent=object())
        self.base = SimpleNamespace(enabled=True, threads=2, idle_seconds=60, urgent_mode='notify',
                                    battery_policy='keep_running', refresh_hours=5)

    def tearDown(self):
        self.tmp.cleanup()

    def controller(self, *, server_file='llama-server.exe', urgent_factory=None):
        factory = urgent_factory or (lambda mode: SimpleNamespace(mode=mode))
        return ModelController(self.digest, self.worker, self.base, self.settings_store,
                               transport_factory=lambda: self.transport,
                               urgent_factory=factory,
                               configured=bool(server_file))

    def test_disabling_detaches_transport_and_stops_urgent(self):
        controller = self.controller()
        controller.apply({'model_enabled': False})
        self.assertIsNone(self.digest.transport)
        self.assertFalse(self.worker.enabled)
        self.assertIsNone(self.worker.urgent)

    def test_reenabling_restores_the_transport(self):
        controller = self.controller()
        controller.apply({'model_enabled': False})
        controller.apply({'model_enabled': True})
        self.assertIs(self.digest.transport, self.transport)
        self.assertTrue(self.worker.enabled)
        self.assertIsNotNone(self.worker.urgent)

    def test_enabling_without_configured_runtime_is_refused(self):
        controller = self.controller(server_file='')
        with self.assertRaises(SettingsError) as raised:
            controller.apply({'model_enabled': True})
        self.assertEqual(raised.exception.code, 'not_configured')

    def test_thread_change_calls_reconfigure(self):
        controller = self.controller()
        controller.apply({'threads': 6})
        self.assertEqual(self.transport.reconfigured, [(6, None)])
        self.assertEqual(controller.state()['threads'], 6)

    def test_urgent_mode_change_rebuilds_the_judge(self):
        built = []

        def urgent_factory(mode):
            built.append(mode)
            return SimpleNamespace(mode=mode)

        controller = self.controller(urgent_factory=urgent_factory)
        controller.apply({'urgent_mode': 'off'})
        self.assertIsNone(self.worker.urgent)
        controller.apply({'urgent_mode': 'observe'})
        self.assertEqual(self.worker.urgent.mode, 'observe')
        self.assertEqual(built, ['observe'])

    def test_enabling_starts_the_worker_thread(self):
        self.worker.set_enabled(False)
        controller = self.controller()
        controller.apply({'model_enabled': True})
        self.assertEqual(self.worker.starts, 1)

    def test_reconcile_applies_stored_overrides(self):
        self.settings_store.save({'model_enabled': False, 'threads': 6})
        controller = self.controller()
        state = controller.reconcile()
        self.assertFalse(state['model_enabled'])
        self.assertIsNone(self.digest.transport)
        self.assertFalse(self.worker.enabled)

    def test_reconcile_reconfigures_threads_once(self):
        self.settings_store.save({'threads': 6})
        controller = self.controller()
        controller.reconcile()
        self.assertEqual(self.transport.reconfigured, [(6, None)])

    def test_failed_apply_does_not_persist_the_change(self):
        self.transport.fail = True
        controller = self.controller()
        with self.assertRaises(Exception):
            controller.apply({'threads': 6})
        self.assertEqual(self.settings_store.load(), {})

    def test_reset_failure_keeps_the_override(self):
        self.settings_store.save({'threads': 6})
        self.transport.threads = 6
        self.transport.fail = True
        controller = self.controller()
        with self.assertRaises(Exception):
            controller.reset(['threads'])
        self.assertEqual(self.settings_store.load(), {'threads': 6})

    def test_battery_policy_and_refresh_reach_the_worker(self):
        controller = self.controller()
        controller.apply({'battery_policy': 'defer_scheduled', 'refresh_hours': 8})
        self.assertEqual(self.worker.battery_policy, 'defer_scheduled')
        self.assertEqual(self.worker.refresh_hours, 8)

    def test_preset_applies_all_fields(self):
        controller = self.controller()
        state = controller.apply_preset('saver')
        self.assertEqual((state['threads'], state['idle_seconds'], state['urgent_mode']),
                         (4, 15, 'off'))

    def test_saver_preset_defers_on_battery(self):
        state = self.controller().apply_preset('saver')
        self.assertEqual(state['battery_policy'], 'defer_scheduled')
        self.assertEqual(self.worker.battery_policy, 'defer_scheduled')

    def test_state_reports_sources_and_configuration(self):
        controller = self.controller()
        state = controller.state()
        self.assertTrue(state['configured'])
        self.assertIn('loaded', state)
        self.assertEqual(state['sources']['threads'], 'config')


if __name__ == '__main__':
    unittest.main()
