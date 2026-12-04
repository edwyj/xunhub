"""Runtime model settings: database overrides on top of file defaults."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from xunhub.model_settings import ModelController, ModelSettingsStore, PRESETS, SettingsError, resolve
from xunhub.store import Store


class SettingsStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / 'x.sqlite3')
        self.settings = ModelSettingsStore(self.store)
        self.base = SimpleNamespace(enabled=True, threads=2, idle_seconds=15, urgent_mode='notify',
                                    battery_policy='keep_running', refresh_hours=5)

    def tearDown(self):
        self.tmp.cleanup()

    def test_overrides_win_and_reset_restores_file_value(self):
        self.assertEqual(resolve(self.base, {}), dict(model_enabled=True, threads=2,
                                                      idle_seconds=15, urgent_mode='notify',
                                                      battery_policy='keep_running',
                                                      refresh_hours=5))
        self.settings.save({'threads': 6})
        self.assertEqual(resolve(self.base, self.settings.load())['threads'], 6)
        self.assertEqual(self.settings.sources()['threads'], 'database')
        self.settings.reset(['threads'])
        self.assertEqual(resolve(self.base, self.settings.load())['threads'], 2)
        self.assertEqual(self.settings.sources()['threads'], 'config')

    def test_invalid_values_are_rejected_before_writing(self):
        for changes in ({'threads': 17}, {'threads': 0}, {'idle_seconds': 4},
                        {'urgent_mode': 'loud'}, {'model_enabled': 'yes'}, {'unknown': 1},
                        {'battery_policy': 'sometimes'}, {'refresh_hours': 0},
                        {'refresh_hours': 25}):
            with self.assertRaises(SettingsError):
                self.settings.save(changes)
        self.assertEqual(self.settings.load(), {})

    def test_presets_match_the_agreed_values(self):
        self.assertEqual(PRESETS['standard'], dict(model_enabled=True, threads=6,
                                                   idle_seconds=60, urgent_mode='notify',
                                                   battery_policy='keep_running',
                                                   refresh_hours=5))
        self.assertEqual(PRESETS['saver'], dict(model_enabled=True, threads=4,
                                                idle_seconds=15, urgent_mode='off',
                                                battery_policy='defer_scheduled',
                                                refresh_hours=5))
        self.assertEqual(PRESETS['off'], dict(model_enabled=False))

    def test_apply_preset_rejects_a_non_string_name_with_a_settings_error(self):
        from types import SimpleNamespace
        controller = ModelController(SimpleNamespace(transport=None), SimpleNamespace(
            enabled=False, set_enabled=lambda v: None, set_urgent=lambda v: None),
            self.base, self.settings, transport_factory=lambda: None,
            urgent_factory=lambda mode: None, configured=True)
        with self.assertRaises(SettingsError) as raised:
            controller.apply_preset(['standard'])
        self.assertEqual(raised.exception.code, 'unknown_preset')

    def test_corrupt_override_rows_are_ignored(self):
        with self.store.connection() as db:
            db.execute("INSERT INTO app_settings VALUES('threads','99999','2026-11-27T00:00:00+00:00')")
            db.execute("INSERT INTO app_settings VALUES('urgent_mode',?,?)",
                       ('"loud"', '2026-11-27T00:00:00+00:00'))
        self.assertEqual(self.settings.load(), {})

    def test_rejects_bool_as_thread_count(self):
        with self.assertRaises(SettingsError):
            self.settings.save({'threads': True})


class ConfigBoundsTests(unittest.TestCase):
    def test_file_config_accepts_sixteen_threads_and_defaults_to_six(self):
        from pydantic import ValidationError
        from xunhub.config import LocalDigestSettings
        self.assertEqual(LocalDigestSettings().threads, 6)
        self.assertEqual(LocalDigestSettings().battery_policy, 'keep_running')
        self.assertEqual(LocalDigestSettings().refresh_hours, 5)
        self.assertEqual(LocalDigestSettings(refresh_hours=24).refresh_hours, 24)
        self.assertEqual(LocalDigestSettings(threads=16).threads, 16)
        with self.assertRaises(ValidationError):
            LocalDigestSettings(threads=17)


if __name__ == '__main__':
    unittest.main()
