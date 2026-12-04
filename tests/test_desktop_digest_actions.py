import unittest
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from xunhub.config import LocalDigestSettings
from xunhub.desktop_digest_actions import DesktopDigestActions
from xunhub.local_digest_worker import DigestWorker
from xunhub.model_api import create_model_router
from xunhub.model_settings import ModelController, ModelSettingsStore
from xunhub.store import Store


class DesktopDigestActionsTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        base = LocalDigestSettings(enabled=True)
        self.digest = SimpleNamespace(
            clock=lambda: datetime(2026, 11, 30, 17, tzinfo=timezone.utc),
            transport=None,
        )
        self.worker = Mock(stats={})
        self.worker.status.return_value = None
        self.store = ModelSettingsStore(Store(Path(folder.name) / 'test.sqlite3'))
        self.controller = ModelController(
            self.digest, self.worker, base, self.store,
            transport_factory=Mock, urgent_factory=Mock,
        )
        app = FastAPI()
        app.include_router(create_model_router(self.controller))
        self.web = TestClient(app)
        self.addCleanup(self.web.close)
        self.actions = DesktopDigestActions(self.controller, self.digest, self.worker)
        self.actions.start()

    def test_tray_and_web_share_settings_and_keep_other_overrides(self):
        self.assertEqual(self.web.put('/api/model/settings', json={'threads': 8}).status_code, 200)
        model, battery, _ = self.actions()
        self.assertTrue(model.checked)
        self.assertTrue(battery.checked)
        self.assertEqual(battery.activate(), '电池供电时暂缓自动整理')
        model.activate()
        state = self.web.get('/api/model/settings').json()['settings']
        self.assertEqual(state['threads'], 8)
        self.assertEqual(state['battery_policy'], 'defer_scheduled')
        self.assertFalse(state['model_enabled'])
        model, battery, now = self.actions()
        self.assertFalse(model.checked)
        self.assertFalse(battery.checked)
        self.assertIsNone(now.activate)

    def test_manual_summary_uses_local_day_and_can_run_on_battery(self):
        self.worker.status.return_value = 'battery_wait'
        self.worker.request.return_value = True
        self.assertEqual(self.actions()[2].activate(), '已安排整理今日摘要')
        self.worker.request.assert_called_once_with('2026-12-01', manual=True)
        self.worker.status.return_value = 'running'
        self.assertIsNone(self.actions()[2].activate)

    def test_shutdown_blocks_actions_from_an_old_menu(self):
        old_menu = self.actions()
        self.actions.stop()
        self.assertEqual(self.actions(), ())
        old_menu[0].activate()
        old_menu[2].activate()
        self.assertEqual(self.store.load(), {})
        self.worker.request.assert_not_called()

    def test_turning_off_model_prevents_followup_of_an_inflight_batch(self):
        entered = Event()
        release = Event()
        repeated = Event()

        def run_batch(_):
            if entered.is_set():
                repeated.set()
                return False
            entered.set()
            release.wait(2)
            return True

        self.digest.recovery_marker = lambda *_: None
        self.digest.run_batch = run_batch
        worker = DigestWorker(self.digest, enabled=True, clock=self.digest.clock)
        try:
            worker.start()
            self.assertTrue(entered.wait(2))
            worker.set_enabled(False)
            release.set()
            self.assertFalse(repeated.wait(0.2))
        finally:
            release.set()
            worker.stop()
