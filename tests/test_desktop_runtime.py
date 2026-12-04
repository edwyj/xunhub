import io
import os
from pathlib import Path
import tempfile
import threading
import unittest
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from unittest.mock import Mock, patch

from xunhub.config import ROOT, Settings
from xunhub.runtime import InstanceLock, main


class DesktopRuntimeTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name).resolve()
        self.data = root / 'data'
        self.log = self.data / 'desktop-runtime.log'
        self.window = root / 'XunHub Test.exe'
        self.window.touch()
        self.port = 8765
        self.activated = threading.Event()
        self.server = Mock(started=False, should_exit=False)
        self.server.run.side_effect = self.run_server
        self.notifier = Mock()
        self.notifier_factory = Mock(return_value=self.notifier)
        self.supervisor = Mock(sources=[])
        self.app_factory = Mock()
        self.window_stop = Mock()
        self.launch = Mock(side_effect=lambda *args, **kwargs: self.activated.set())
        self.browser = Mock(side_effect=lambda *args: self.activated.set())

        stack = ExitStack()
        self.addCleanup(stack.close)
        for target, replacement in (
            ('xunhub.runtime.Settings.load', Mock(return_value=Settings())),
            ('xunhub.runtime.bind_loopback', Mock()),
            ('xunhub.runtime.BackgroundSupervisor', Mock(return_value=self.supervisor)),
            ('xunhub.app.create_app', self.app_factory),
            ('uvicorn.Server', Mock(return_value=self.server)),
            ('xunhub.desktop_identity.signal_desktop_window_stop', self.window_stop),
            ('xunhub.desktop_notify.DesktopNotifier', self.notifier_factory),
            ('xunhub.runtime.subprocess.Popen', self.launch),
            ('xunhub.runtime.webbrowser.open', self.browser),
        ):
            stack.enter_context(patch(target, replacement))
        stack.enter_context(redirect_stdout(io.StringIO()))
        stack.enter_context(redirect_stderr(io.StringIO()))

    def start(self, *args):
        return main(['--data-dir', str(self.data), '--port', str(self.port), *args])

    def run_server(self, *, sockets):
        self.server.started = True
        self.assertTrue(self.activated.wait(2), 'The interface did not open')

    def assert_native_open(self):
        self.launch.assert_called_once()
        self.assertEqual(self.launch.call_args.args[0], [
            str(self.window), '--window-only', '--port', str(self.port),
            '--project-dir', str(ROOT), '--data-dir', str(self.data),
        ])
        self.assertFalse(self.launch.call_args.kwargs.get('shell', False))
        if os.name == 'nt':
            from subprocess import CREATE_NO_WINDOW
            self.assertEqual(self.launch.call_args.kwargs['creationflags'], CREATE_NO_WINDOW)
        self.browser.assert_not_called()

    def test_desktop_mode_opens_native_window_once_ready(self):
        self.assertEqual(self.start('--desktop-window', str(self.window)), 0)
        self.assert_native_open()

    def test_no_browser_disables_automatic_window_and_tray_can_open_and_exit(self):
        def simulate_tray(*, sockets):
            self.server.started = True
            self.assertFalse(self.activated.wait(.25), 'The window opened automatically')
            callbacks = self.notifier_factory.call_args.kwargs
            callbacks['on_activate']()
            self.assertFalse(self.server.should_exit)
            callbacks['on_exit']()
            self.assertTrue(self.server.should_exit)

        self.server.run.side_effect = simulate_tray
        self.assertEqual(self.start('--desktop-window', str(self.window), '--no-browser'), 0)
        self.assert_native_open()
        self.assertTrue(self.app_factory.call_args.kwargs['desktop_host'])
        self.window_stop.assert_called_once_with(self.data)
        self.notifier.stop.assert_called_once_with()
        self.supervisor.stop.assert_called_once_with()

    def test_cli_uses_the_existing_browser_behavior(self):
        self.assertEqual(self.start(), 0)
        self.browser.assert_called_once_with(f'http://127.0.0.1:{self.port}')
        self.launch.assert_not_called()
        self.assertFalse(self.app_factory.call_args.kwargs['desktop_host'])
        self.window_stop.assert_not_called()
        self.assertIsNone(self.notifier_factory.call_args.kwargs.get('on_exit'))

    def test_log_is_fresh_and_keeps_startup_and_runtime_error(self):
        self.data.mkdir()
        self.log.write_text('stale log', encoding='utf-8')
        self.server.run.side_effect = ValueError('private test payload')

        self.assertEqual(self.start('--desktop-window', str(self.window), '--desktop-log',
                                    str(self.log), '--no-browser'), 1)

        log = self.log.read_text(encoding='utf-8')
        self.assertIn('XunHub 已启动', log)
        self.assertIn('ValueError', log)
        self.assertNotIn('stale log', log)
        self.assertNotIn('private test payload', log)

    def test_duplicate_start_preserves_current_owners_log(self):
        with InstanceLock(self.data / 'runtime.lock', self.port):
            self.log.write_text('current owner', encoding='utf-8')
            self.assertEqual(self.start('--desktop-window', str(self.window), '--desktop-log',
                                        str(self.log), '--no-browser'), 1)
            self.assertEqual(self.log.read_text(encoding='utf-8'), 'current owner')
        self.notifier_factory.assert_not_called()


if __name__ == '__main__':
    unittest.main()
