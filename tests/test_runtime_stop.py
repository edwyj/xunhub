"""Runtime stop requests use only fictional empty configurations and temp data."""
import io
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch
import urllib.error
import urllib.request

from xunhub.config import ROOT, Settings
from xunhub.runtime import InstanceLock, main


class RuntimeStopTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.data = self.root / 'data'
        self.config = self.root / 'empty.json'
        self.config.write_text('{}', encoding='utf-8')
        with socket.socket() as reserve:
            reserve.bind(('127.0.0.1', 0))
            self.port = reserve.getsockname()[1]

    def command(self, *extra):
        return [sys.executable, '-m', 'xunhub.runtime', '--data-dir', str(self.data),
                '--config', str(self.config), '--no-browser', '--port', str(self.port), *extra]

    def start(self, *extra, bootstrap=None):
        command = self.command('--duration', '20', *extra)
        if bootstrap is not None:
            command = [sys.executable, '-c', bootstrap, *command[3:]]
        process = subprocess.Popen(command, cwd=ROOT,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.addCleanup(self.cleanup_process, process)
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        deadline = time.monotonic() + 6
        while time.monotonic() < deadline:
            if process.poll() is not None:
                output, errors = process.communicate(timeout=1)
                self.fail(f'fictional runtime exited: {output!r} {errors!r}')
            try:
                with opener.open(f'http://127.0.0.1:{self.port}/api/health', timeout=.3) as response:
                    if response.status == 200:
                        return process
            except (OSError, urllib.error.URLError):
                pass
            time.sleep(.03)
        self.fail('fictional runtime did not start')

    def cleanup_process(self, process):
        if process.poll() is None:
            process.terminate()
        process.communicate(timeout=5)

    def request_stop(self, *extra):
        result = subprocess.run(self.command('--stop', *extra), cwd=ROOT,
                                capture_output=True, timeout=5)
        self.assertEqual(result.returncode, 0, result.stderr)

    def assert_exits(self, process):
        output, errors = process.communicate(timeout=5)
        self.assertEqual(process.returncode, 0, (output, errors))
        with socket.socket() as released:
            if os.name == 'nt':
                released.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            released.bind(('127.0.0.1', self.port))

    def test_stop_request_touches_only_marker_without_loading_settings_or_store(self):
        with patch('xunhub.runtime.Settings.load', side_effect=AssertionError('must not load')):
            with patch('xunhub.runtime.Store', side_effect=AssertionError('must not open store')):
                with patch('xunhub.runtime.InstanceLock', side_effect=AssertionError('must not lock')):
                    with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                        try:
                            result = main(['--data-dir', str(self.data), '--stop'])
                        except SystemExit as error:
                            self.fail(f'stop request is not supported: {error.code}')
        self.assertEqual(result, 0)
        self.assertEqual(list(self.data.iterdir()), [self.data / 'runtime.stop'])

    def test_start_and_stop_with_non_utf8_redirected_streams(self):
        with patch.dict(os.environ, {'PYTHONIOENCODING': 'cp1252:strict'}):
            process = self.start()
            self.request_stop()
        self.assert_exits(process)

    def test_default_stop_releases_server_and_old_marker_does_not_block_restart(self):
        first = self.start()
        self.request_stop()
        self.assert_exits(first)
        marker = self.data / 'runtime.stop'
        self.assertTrue(marker.exists())
        second = self.start()
        self.assertFalse(marker.exists())
        self.request_stop()
        self.assert_exits(second)

    def test_custom_stop_marker_stops_server(self):
        marker = self.root / 'custom.stop'
        process = self.start('--stop-file', str(marker))
        self.request_stop('--stop-file', str(marker))
        self.assertTrue(marker.exists())
        self.assert_exits(process)

    def test_stop_request_waits_for_owned_reader_cooperative_cleanup(self):
        child = self.root / 'fictional_reader.py'
        child.write_text('import sys,time\nfrom pathlib import Path\n'
                         'stop,started,finished=map(Path,sys.argv[1:])\n'
                         'started.touch()\n'
                         'while not stop.exists(): time.sleep(.02)\n'
                         'finished.touch()\n', encoding='utf-8')
        started, finished = self.root / 'reader.started', self.root / 'reader.finished'
        bootstrap = ('import sys\nfrom pathlib import Path\nimport xunhub.runtime as runtime\n'
                     'from xunhub.config import Settings\n'
                     'original=runtime.BackgroundSupervisor\n'
                     'class FictionalSupervisor(original):\n'
                     ' def __init__(self,settings,data_dir,config_path):\n'
                     '  root=Path(data_dir).parent\n'
                     '  settings=Settings(qq_account_id="9",qq_groups={"123":"fictional"},'
                     'qq_background={"enabled":True})\n'
                     '  super().__init__(settings,data_dir,config_path,command_builder=lambda source,stop:'
                     '[sys.executable,str(root/"fictional_reader.py"),str(stop),'
                     'str(root/"reader.started"),str(root/"reader.finished")])\n'
                     'runtime.BackgroundSupervisor=FictionalSupervisor\n'
                     'raise SystemExit(runtime.main(sys.argv[1:]))\n')
        process = self.start(bootstrap=bootstrap)
        deadline = time.monotonic() + 3
        while not started.exists() and time.monotonic() < deadline:
            time.sleep(.02)
        self.assertTrue(started.exists())
        self.request_stop()
        self.assert_exits(process)
        self.assertTrue(finished.exists(), 'owned reader did not receive its cooperative stop')

    def test_stalled_connection_close_cannot_prevent_owned_reader_cleanup(self):
        child = self.root / 'fictional_reader.py'
        child.write_text('import sys,time\nfrom pathlib import Path\n'
                         'stop,started,finished=map(Path,sys.argv[1:])\n'
                         'started.touch()\n'
                         'while not stop.exists(): time.sleep(.02)\n'
                         'finished.touch()\n', encoding='utf-8')
        bootstrap = ('import asyncio,sys\nfrom pathlib import Path\nimport uvicorn\n'
                     'import xunhub.runtime as runtime\nfrom xunhub.config import Settings\n'
                     'async def stalled_connection_close(self):\n'
                     ' await asyncio.Event().wait()\n'
                     'uvicorn.Server._wait_tasks_to_complete=stalled_connection_close\n'
                     'original=runtime.BackgroundSupervisor\n'
                     'class FictionalSupervisor(original):\n'
                     ' def __init__(self,settings,data_dir,config_path):\n'
                     '  root=Path(data_dir).parent\n'
                     '  settings=Settings(qq_account_id="9",qq_groups={"123":"fictional"},'
                     'qq_background={"enabled":True})\n'
                     '  super().__init__(settings,data_dir,config_path,command_builder=lambda source,stop:'
                     '[sys.executable,str(root/"fictional_reader.py"),str(stop),'
                     'str(root/"reader.started"),str(root/"reader.finished")])\n'
                     'runtime.BackgroundSupervisor=FictionalSupervisor\n'
                     'raise SystemExit(runtime.main(sys.argv[1:]))\n')
        process = self.start(bootstrap=bootstrap)
        started, finished = self.root / 'reader.started', self.root / 'reader.finished'
        deadline = time.monotonic() + 3
        while not started.exists() and time.monotonic() < deadline:
            time.sleep(.02)
        self.assertTrue(started.exists())
        self.request_stop()
        self.assert_exits(process)
        self.assertTrue(finished.exists())

    def test_second_start_cannot_clear_stop_request_while_owner_holds_lock(self):
        with InstanceLock(self.data / 'runtime.lock', self.port):
            marker = self.data / 'runtime.stop'
            marker.touch()
            with patch('xunhub.runtime.Settings.load', return_value=Settings()):
                with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                    result = main(['--data-dir', str(self.data), '--port', str(self.port), '--no-browser'])
            self.assertEqual(result, 1)
            self.assertTrue(marker.exists())

    @unittest.skipUnless(os.name == 'nt', 'Windows stop.cmd entry point')
    def test_stop_script_uses_the_same_data_directory_request(self):
        result = subprocess.run(['cmd.exe', '/c', str(ROOT / 'stop.cmd'),
                                 '--data-dir', str(self.data)], cwd=self.root,
                                capture_output=True, timeout=5)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.data / 'runtime.stop').is_file())


if __name__ == '__main__':
    unittest.main()
