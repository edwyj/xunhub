"""Live model reload tests with fake child processes and no real llama runtime."""
import tempfile
import unittest
from pathlib import Path

from xunhub.config import Settings
from xunhub.local_digest_runtime import ManagedDigestTransport
from xunhub.local_model_transport import LocalModelTransportError


class FakeProcess:
    def __init__(self):
        self.terminated = False
        self.killed = False

    def poll(self):
        return 0 if self.terminated or self.killed else None

    def terminate(self):
        self.terminated = True

    def kill(self):
        self.killed = True

    def wait(self, timeout=None):
        return 0


class ReconfigureTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.server = self.root / 'llama-server.exe'
        self.model = self.root / 'model.gguf'
        self.server.write_bytes(b'x')
        self.model.write_bytes(b'x')

    def tearDown(self):
        self.tmp.cleanup()

    def transport(self, **kwargs):
        return ManagedDigestTransport(self.server, self.model, 'test-model', **kwargs)

    def test_six_threads_are_allowed(self):
        runtime = self.transport(threads=6)
        self.assertEqual(runtime.threads, 6)

    def test_reconfigure_closes_the_owned_child_and_updates_fields(self):
        runtime = self.transport(threads=2, idle_seconds=15)
        child = FakeProcess()
        runtime._process = child
        runtime.reconfigure(threads=6, idle_seconds=60)
        self.assertIsNone(runtime._process)
        self.assertEqual((runtime.threads, runtime.idle_seconds), (6, 60))
        self.assertTrue(child.terminated)

    def test_reconfigure_after_close_is_refused(self):
        runtime = self.transport(threads=2)
        runtime.close()
        with self.assertRaises(LocalModelTransportError):
            runtime.reconfigure(threads=4)

    def test_reconfigure_rejects_out_of_range_values(self):
        runtime = self.transport(threads=2)
        for changes in ({'threads': 17}, {'threads': 0}, {'idle_seconds': 4}, {'idle_seconds': 121}):
            with self.assertRaises(LocalModelTransportError):
                runtime.reconfigure(**changes)
        self.assertEqual((runtime.threads, runtime.idle_seconds), (2, 30))

    def test_discard_dead_child_only_clears_exited_processes(self):
        runtime = self.transport(threads=2)
        dead = FakeProcess()
        dead.terminated = True
        runtime._process = dead
        runtime.discard_dead_child()
        self.assertIsNone(runtime._process)
        alive = FakeProcess()
        runtime._process = alive
        runtime.discard_dead_child()
        self.assertIs(runtime._process, alive)


class LegacyHourSettingsTests(unittest.TestCase):
    def test_legacy_hour_key_is_tolerated_and_no_longer_a_field(self):
        settings = Settings.model_validate({'local_digest': {'hour': 20}})
        self.assertNotIn('hour', type(settings.local_digest).model_fields)
        self.assertEqual(settings.local_digest.refresh_hours, 5)


if __name__ == '__main__':
    unittest.main()
