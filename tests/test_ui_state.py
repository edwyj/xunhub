"""Per-profile UI state shared by the first-run sources prompt and the guide."""
import json
import tempfile
import threading
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from xunhub.app import create_app
from xunhub.config import Settings
from xunhub.ui_state import UiStateStore


class UiStateStoreTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.data = Path(folder.name)
        self.store = UiStateStore(self.data)

    def test_missing_file_is_quiet(self):
        self.assertEqual(self.store.load(), {
            'version': 1,
            'sources_intro_shown': True,
            'onboarding': {'status': 'done', 'step': 0},
        })

    def test_updates_are_partial_and_persisted(self):
        self.store.update({'sources_intro_shown': False})
        state = self.store.update({'onboarding': {'status': 'pending', 'step': 2}})
        self.assertFalse(state['sources_intro_shown'])
        self.assertEqual(state['onboarding'], {'status': 'pending', 'step': 2})
        on_disk = json.loads((self.data / 'ui-state.json').read_text(encoding='utf-8'))
        self.assertEqual(on_disk['onboarding'], {'status': 'pending', 'step': 2})
        self.assertFalse(on_disk['sources_intro_shown'])

    def test_paused_guide_keeps_its_step(self):
        state = self.store.update({'onboarding': {'status': 'paused', 'step': 3}})
        self.assertEqual(state['onboarding'], {'status': 'paused', 'step': 3})
        self.assertEqual(self.store.load()['onboarding'], {'status': 'paused', 'step': 3})

    def test_concurrent_updates_keep_both_fields(self):
        # Two first-launch writers used to read the same snapshot and replace
        # the file; on Windows the racing os.replace could also fail outright.
        errors = []
        start = threading.Barrier(2)

        def write(patch):
            try:
                start.wait(timeout=5)
                for _ in range(40):
                    self.store.update(patch)
            except Exception as error:  # noqa: BLE001 - reported below
                errors.append(error)

        threads = [
            threading.Thread(target=write, args=({'sources_intro_shown': False},)),
            threading.Thread(target=write, args=({'onboarding': {'status': 'paused', 'step': 2}},)),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=15)
            self.assertFalse(thread.is_alive(), 'concurrent update did not finish')
        self.assertEqual(errors, [])
        state = self.store.load()
        self.assertFalse(state['sources_intro_shown'])
        self.assertEqual(state['onboarding'], {'status': 'paused', 'step': 2})

    def test_invalid_values_are_rejected_and_do_not_change_the_file(self):
        self.store.update({'onboarding': {'status': 'pending', 'step': 1}})
        with self.assertRaises(ValueError):
            self.store.update({'onboarding': {'status': 'unknown', 'step': 1}})
        with self.assertRaises(ValueError):
            self.store.update({'onboarding': {'status': 'pending', 'step': 9}})
        with self.assertRaises(ValueError):
            self.store.update({'sources_intro_shown': 'yes'})
        self.assertEqual(self.store.load()['onboarding'], {'status': 'pending', 'step': 1})

    def test_corrupt_file_falls_back_to_defaults(self):
        (self.data / 'ui-state.json').write_text('{broken', encoding='utf-8')
        self.assertEqual(self.store.load()['onboarding'], {'status': 'done', 'step': 0})

    def test_unknown_fields_are_ignored(self):
        (self.data / 'ui-state.json').write_text(json.dumps({
            'sources_intro_shown': False,
            'onboarding': {'status': 'pending', 'step': 3, 'extra': 'ignored'},
            'unexpected': True,
        }), encoding='utf-8')
        self.assertEqual(self.store.load(), {
            'version': 1,
            'sources_intro_shown': False,
            'onboarding': {'status': 'pending', 'step': 3},
        })


class UiStateApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.data = Path(self.tmp.name)
        self.app = create_app(self.data, Settings())
        self.client = TestClient(self.app, base_url='http://127.0.0.1:8765')

    def test_partial_updates_do_not_clobber_each_other(self):
        response = self.client.put('/api/ui-state', json={'sources_intro_shown': False})
        self.assertEqual(response.status_code, 200)
        response = self.client.put('/api/ui-state', json={'onboarding': {'status': 'pending', 'step': 2}})
        self.assertEqual(response.status_code, 200)
        state = self.client.get('/api/ui-state').json()
        self.assertFalse(state['sources_intro_shown'])
        self.assertEqual(state['onboarding'], {'status': 'pending', 'step': 2})

    def test_paused_status_is_accepted(self):
        response = self.client.put('/api/ui-state', json={'onboarding': {'status': 'paused', 'step': 3}})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['onboarding'], {'status': 'paused', 'step': 3})
        self.assertEqual(self.client.get('/api/ui-state').json()['onboarding'], {'status': 'paused', 'step': 3})

    def test_invalid_payload_is_rejected(self):
        self.assertEqual(self.client.put('/api/ui-state', json={'onboarding': {'status': 'x', 'step': 1}}).status_code, 422)
        self.assertEqual(self.client.put('/api/ui-state', json={'onboarding': {'status': 'pending', 'step': 6}}).status_code, 422)
        self.assertEqual(self.client.put('/api/ui-state', json={'onboarding': {'status': 'pending', 'step': True}}).status_code, 422)
        self.assertEqual(self.client.put('/api/ui-state', json={'sources_intro_shown': 'yes'}).status_code, 422)
        self.assertEqual(self.client.put('/api/ui-state', json={'unexpected': 1}).status_code, 422)


if __name__ == '__main__':
    unittest.main()
