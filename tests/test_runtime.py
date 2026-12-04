import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request
import sqlite3
from unittest.mock import Mock, patch
from pathlib import Path

from xunhub.config import Settings
from xunhub.store import Store


def eventually(predicate, timeout=5):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.03)
    raise AssertionError('expected runtime condition did not become true')


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_only_deduplicated_explicit_sources_are_launched(self):
        from xunhub.runtime import selected_sources
        settings = Settings(wechat_chats=['班群', '班群', ''],
                            qq_group_names=['通知群'], qq_groups={'123': '通知群', '456': '市场群'},
                            window_titles={'qq': {'未选择群': '另一个窗口'}})
        sources = selected_sources(settings)
        self.assertEqual([(source.platform, source.chat) for source in sources],
                         [('wechat', '班群'), ('qq', '通知群'), ('qq', '市场群')])

    def test_instance_lock_is_released_without_deleting_stale_file(self):
        from xunhub.runtime import InstanceLock, AlreadyRunning
        lock_path = self.data / 'runtime.lock'
        with InstanceLock(lock_path, port=8765):
            with self.assertRaises(AlreadyRunning):
                with InstanceLock(lock_path, port=8766):
                    self.fail('a second owner acquired the lock')
        self.assertTrue(lock_path.exists())
        with InstanceLock(lock_path, port=8766):
            pass
        self.assertEqual(json.loads(lock_path.read_text())['port'], 8766)

    def test_busy_port_fails_without_touching_the_other_listener(self):
        from xunhub.runtime import bind_loopback, PortInUse
        with socket.socket() as other:
            other.bind(('127.0.0.1', 0))
            other.listen()
            with self.assertRaises(PortInUse):
                bind_loopback(other.getsockname()[1])
            with socket.create_connection(other.getsockname(), timeout=1):
                pass

    def test_collector_restart_records_gap_and_stop_interrupts_backoff(self):
        from xunhub.runtime import CollectorSupervisor
        count_file = self.data / 'attempts'
        script = self.data / 'fails.py'
        script.write_text('from pathlib import Path\nimport sys\np=Path(sys.argv[1])\n'
                          'with p.open("a") as f: f.write("attempt\\n")\nraise SystemExit(1)\n')
        supervisor = CollectorSupervisor(Settings(qq_group_names=['测试群']), self.data,
            command_builder=lambda source, stop_file: [sys.executable, str(script), str(count_file)],
            retry_initial=0.15, retry_max=0.6)
        try:
            supervisor.start()
            eventually(lambda: count_file.exists() and len(count_file.read_text().splitlines()) >= 3)
            eventually(lambda: Store(self.data / 'xunhub.sqlite3').list_collectors()[0]['state'] == 'recovering')
            began = time.monotonic()
            supervisor.stop()
            self.assertLess(time.monotonic() - began, 1)
            attempts = count_file.read_text()
            time.sleep(0.25)
            self.assertEqual(count_file.read_text(), attempts)
            self.assertEqual(Store(self.data / 'xunhub.sqlite3').list_collectors()[0]['state'], 'stopped')
        finally:
            supervisor.stop()

    def test_temporary_status_write_failure_retries_instead_of_losing_reader_thread(self):
        from xunhub.runtime import CollectorSupervisor
        started = self.data / 'started'
        script = self.data / 'reader.py'
        script.write_text('from pathlib import Path\nimport sys,time\n'
                          'Path(sys.argv[1]).write_text("started")\ntime.sleep(10)\n')
        supervisor = CollectorSupervisor(Settings(qq_group_names=['测试群']), self.data,
            command_builder=lambda source, stop: [sys.executable, str(script), str(started)],
            retry_initial=0.1, retry_max=0.2, shutdown_grace=0.1)
        real_write = supervisor.store.collector_state
        def status_write(key, state, detail):
            if not getattr(status_write, 'failed', False):
                status_write.failed = True
                raise sqlite3.OperationalError('database is locked')
            return real_write(key, state, detail)
        try:
            with patch.object(supervisor.store, 'collector_state', side_effect=status_write):
                supervisor.start()
                eventually(started.exists, timeout=2)
                supervisor.stop()
            self.assertEqual(supervisor.store.list_collectors()[0]['state'], 'stopped')
        finally:
            supervisor.stop()

    def test_stop_terminates_only_owned_children_even_if_they_ignore_stop_file(self):
        from xunhub.runtime import CollectorSupervisor
        script = self.data / 'hang.py'
        pid_file = self.data / 'owned.pid'
        script.write_text('import os,sys,time\nfrom pathlib import Path\n'
                          'Path(sys.argv[1]).write_text(str(os.getpid()))\n'
                          'while True: time.sleep(0.1)\n')
        other = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])
        supervisor = CollectorSupervisor(Settings(qq_group_names=['测试群']), self.data,
            command_builder=lambda source, stop_file: [sys.executable, str(script), str(pid_file)],
            shutdown_grace=0.15)
        try:
            supervisor.start()
            eventually(pid_file.exists)
            owned = list(supervisor.children.values())[0]
            supervisor.stop()
            self.assertIsNotNone(owned.poll())
            self.assertIsNone(other.poll())
        finally:
            supervisor.stop()
            other.terminate()
            other.wait(timeout=5)

    def test_stop_still_reaps_owned_child_if_stop_marker_cannot_be_written(self):
        from xunhub.runtime import CollectorSupervisor
        pid_file = self.data / 'owned.pid'
        script = self.data / 'hang.py'
        script.write_text('import os,sys,time\nfrom pathlib import Path\n'
                          'Path(sys.argv[1]).write_text(str(os.getpid()))\ntime.sleep(30)\n')
        supervisor = CollectorSupervisor(Settings(qq_group_names=['测试群']), self.data,
            command_builder=lambda source, stop: [sys.executable, str(script), str(pid_file)],
            shutdown_grace=0.1)
        try:
            supervisor.start()
            eventually(pid_file.exists)
            owned = list(supervisor.children.values())[0]
            with patch.object(Path, 'touch', side_effect=OSError('disk full')):
                supervisor.stop()
            self.assertIsNotNone(owned.poll())
        finally:
            supervisor.stop()

    def test_cooperative_stop_file_allows_child_to_finish(self):
        from xunhub.runtime import CollectorSupervisor
        done = self.data / 'finished'
        pid_file = self.data / 'pid'
        script = self.data / 'cooperate.py'
        script.write_text('import os,sys,time\nfrom pathlib import Path\n'
            'Path(sys.argv[3]).write_text(str(os.getpid()))\n'
            'while not Path(sys.argv[1]).exists(): time.sleep(0.02)\n'
            'Path(sys.argv[2]).write_text("clean")\n')
        supervisor = CollectorSupervisor(Settings(wechat_chats=['测试群']), self.data,
            command_builder=lambda source, stop_file: [sys.executable, str(script), str(stop_file), str(done), str(pid_file)])
        try:
            supervisor.start()
            eventually(pid_file.exists)
            supervisor.stop()
            self.assertEqual(done.read_text(), 'clean')
        finally:
            supervisor.stop()

    def test_alive_reader_without_heartbeat_is_reaped_and_restarted_with_gap(self):
        from xunhub.runtime import CollectorSupervisor
        attempts = self.data / 'attempts'
        script = self.data / 'hang.py'
        script.write_text('import os,sys,time\nfrom pathlib import Path\n'
                          'with Path(sys.argv[1]).open("a") as f: f.write(str(os.getpid())+"\\n")\n'
                          'time.sleep(30)\n')
        supervisor = CollectorSupervisor(Settings(qq_group_names=['测试群']), self.data,
            command_builder=lambda source, stop: [sys.executable, str(script), str(attempts)],
            heartbeat_timeout=0.5, retry_initial=0.4, retry_max=0.4, shutdown_grace=0.1)
        try:
            supervisor.start()
            eventually(attempts.exists)
            first = list(supervisor.children.values())[0]
            eventually(lambda: supervisor.store.list_collectors()[0]['state'] == 'recovering')
            row = supervisor.store.list_collectors()[0]
            self.assertIn('心跳', row['detail'])
            self.assertIn('漏采', row['detail'])
            eventually(lambda: first.poll() is not None)
            self.assertIsNotNone(first.poll())
            eventually(lambda: len(attempts.read_text().splitlines()) >= 2)
        finally:
            supervisor.stop()

    def test_regular_heartbeat_keeps_idle_reader_alive_despite_old_wall_clock(self):
        from xunhub.runtime import CollectorSupervisor
        attempts = self.data / 'attempts'
        script = self.data / 'heartbeat.py'
        script.write_text('import os,sqlite3,sys,time\nfrom pathlib import Path\n'
            'with Path(sys.argv[1]).open("a") as f: f.write(str(os.getpid())+"\\n")\n'
            'db=sqlite3.connect(sys.argv[2], timeout=2)\ni=0\n'
            'while True:\n'
            ' db.execute("UPDATE collectors SET state=\'receiving\',updated_at=? WHERE id=?", '
            '("1900-01-01T00:00:%02d+00:00" % (i%60), sys.argv[3]))\n'
            ' db.commit()\n i+=1\n time.sleep(.05)\n')
        supervisor = CollectorSupervisor(Settings(qq_group_names=['测试群']), self.data,
            command_builder=lambda source, stop: [sys.executable, str(script), str(attempts),
                                                 str(self.data / 'xunhub.sqlite3'), source.key],
            heartbeat_timeout=0.6, retry_initial=0.1, retry_max=0.1, shutdown_grace=0.1)
        try:
            supervisor.start()
            eventually(lambda: any(row['state'] == 'receiving' for row in supervisor.store.list_collectors()))
            first = list(supervisor.children.values())[0]
            time.sleep(1.2)
            self.assertEqual(len(attempts.read_text().splitlines()), 1)
            self.assertIsNone(first.poll())
        finally:
            supervisor.stop()

    def test_failed_heartbeat_reads_do_not_mark_stuck_reader_healthy(self):
        from xunhub.runtime import CollectorSupervisor
        started = self.data / 'pid'
        script = self.data / 'hang.py'
        script.write_text('import os,sys,time\nfrom pathlib import Path\n'
                          'Path(sys.argv[1]).write_text(str(os.getpid()))\ntime.sleep(30)\n')
        supervisor = CollectorSupervisor(Settings(qq_group_names=['测试群']), self.data,
            command_builder=lambda source, stop: [sys.executable, str(script), str(started)],
            heartbeat_timeout=0.4, retry_initial=1, retry_max=1, shutdown_grace=0.1)
        try:
            supervisor.start()
            eventually(started.exists)
            first = list(supervisor.children.values())[0]
            with patch.object(supervisor.store, 'list_collectors', side_effect=sqlite3.OperationalError('database unavailable')):
                eventually(lambda: first.poll() is not None, timeout=2)
            row = supervisor.store.list_collectors()[0]
            self.assertEqual(row['state'], 'recovering')
            self.assertIn('心跳', row['detail'])
        finally:
            supervisor.stop()

    @unittest.skipUnless(os.name == 'nt', 'Windows nested Job source attempt ownership')
    def test_timeout_reaps_that_readers_helpers_without_stopping_other_source(self):
        import ctypes
        from ctypes import wintypes
        from xunhub.runtime import CollectorSupervisor
        from xunhub.window_reader import collector_key
        script = self.data / 'reader_with_helper.py'
        helper_pid = self.data / 'helper.pid'
        script.write_text('import os,sqlite3,subprocess,sys,time\nfrom pathlib import Path\n'
            'if sys.argv[1] == "hung":\n'
            ' helper=subprocess.Popen([sys.executable,"-c","import time;time.sleep(30)"])\n'
            ' Path(sys.argv[2]).write_text(str(helper.pid))\n time.sleep(30)\n'
            'else:\n'
            ' db=sqlite3.connect(sys.argv[3],timeout=2)\n i=0\n'
            ' while True:\n'
            '  db.execute("UPDATE collectors SET state=\'receiving\',updated_at=? WHERE id=?",(str(i),sys.argv[4]))\n'
            '  db.commit()\n  i+=1\n  time.sleep(.05)\n')
        supervisor = CollectorSupervisor(Settings(qq_group_names=['hung', 'healthy']), self.data,
            command_builder=lambda source, stop: [sys.executable, str(script), source.chat,
                 str(helper_pid), str(self.data / 'xunhub.sqlite3'), source.key],
            heartbeat_timeout=0.6, retry_initial=1, retry_max=1, shutdown_grace=0.1)
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel.WaitForSingleObject.restype = wintypes.DWORD
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = None
        try:
            supervisor.start()
            eventually(lambda: helper_pid.exists() and helper_pid.read_text().strip().isdigit())
            handle = kernel.OpenProcess(0x100000, False, int(helper_pid.read_text()))
            self.assertTrue(handle)
            eventually(lambda: collector_key('qq', 'healthy') in supervisor.children)
            healthy = supervisor.children[collector_key('qq', 'healthy')]
            self.assertEqual(kernel.WaitForSingleObject(handle, 2500), 0,
                             'timed out reader left its OCR-like helper running')
            self.assertIsNone(healthy.poll())
        finally:
            supervisor.stop()
            if handle:
                kernel.CloseHandle(handle)

    def test_second_runtime_cannot_take_over_existing_instance_and_bounded_exit_releases_port(self):
        from xunhub.runtime import bind_loopback
        config = self.data / 'config.json'
        config.write_text('{}')
        with socket.socket() as reserve:
            reserve.bind(('127.0.0.1', 0))
            port = reserve.getsockname()[1]
        command = [sys.executable, '-m', 'xunhub.runtime', '--data-dir', str(self.data / 'runtime-data'),
                   '--config', str(config), '--port', str(port), '--no-browser', '--duration', '3']
        first = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        def healthy():
            try:
                with urllib.request.urlopen(f'http://127.0.0.1:{port}/api/health', timeout=0.2) as response:
                    return response.status == 200
            except (OSError, urllib.error.URLError):
                return False
        try:
            eventually(healthy)
            second = subprocess.run(command, capture_output=True, timeout=5)
            self.assertEqual(second.returncode, 1)
            self.assertIsNone(first.poll())
            self.assertTrue(healthy())
            first.communicate(timeout=8)
            self.assertEqual(first.returncode, 0)
            with bind_loopback(port):
                pass
        finally:
            if first.poll() is None:
                first.terminate()
            first.communicate(timeout=5)

    @unittest.skipUnless(os.name == 'nt', 'Windows close-window process ownership protection')
    def test_force_closed_parent_does_not_leave_its_ui_reader_running(self):
        import ctypes
        from ctypes import wintypes
        pid_file = self.data / 'reader.pid'
        child = self.data / 'reader.py'
        child.write_text('import os,sys,time\nfrom pathlib import Path\n'
                         'Path(sys.argv[1]).write_text(str(os.getpid()))\ntime.sleep(60)\n')
        parent = self.data / 'parent.py'
        parent.write_text('import sys,time\nfrom xunhub.runtime import CollectorSupervisor\n'
                          'from xunhub.config import Settings\n'
                          's=CollectorSupervisor(Settings(qq_group_names=["test"]),sys.argv[1],\n'
                          'command_builder=lambda source,stop:[sys.executable,sys.argv[2],sys.argv[3]])\n'
                          's.start()\ntime.sleep(60)\n')
        # A separate interpreter models closing the terminal, not normal stop().
        process = subprocess.Popen([sys.executable, str(parent), str(self.data / 'owned'),
                                    str(child), str(pid_file)], cwd=Path(__file__).resolve().parent.parent,
                                   env={**os.environ, 'PYTHONPATH': str(Path(__file__).resolve().parent.parent)},
                                   stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel.WaitForSingleObject.restype = wintypes.DWORD
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = None
        try:
            eventually(pid_file.exists)
            handle = kernel.OpenProcess(0x100000, False, int(pid_file.read_text()))
            self.assertTrue(handle)
            process.kill()
            process.communicate(timeout=5)
            self.assertEqual(kernel.WaitForSingleObject(handle, 3000), 0,
                             'reader remained running after parent was forcibly closed')
        finally:
            if process.poll() is None:
                process.kill()
            process.communicate(timeout=5)
            if handle:
                kernel.CloseHandle(handle)

    def test_bind_loopback_retries_transient_error_and_reports_cause(self):
        from xunhub.runtime import PortInUse, bind_loopback

        first_sock = Mock()
        first_sock.bind.side_effect = OSError('WinError 10048')
        second_sock = Mock()
        with patch('xunhub.runtime.socket.socket', side_effect=[first_sock, second_sock]), \
                patch('xunhub.runtime.time.sleep') as sleep:
            bound = bind_loopback(18767, retries=2, retry_delay=0.1)
        self.assertIs(bound, second_sock)
        first_sock.close.assert_called_once_with()
        second_sock.bind.assert_called_once_with(('127.0.0.1', 18767))
        second_sock.listen.assert_called_once_with(128)
        sleep.assert_called_once_with(0.1)

        with socket.socket() as blocker:
            blocker.bind(('127.0.0.1', 0))
            port = blocker.getsockname()[1]
            with patch('xunhub.runtime.time.sleep') as sleep, \
                    self.assertRaises(PortInUse) as raised:
                bind_loopback(port, retries=1, retry_delay=0.05)
        self.assertIn(f'本机端口 {port} 已被占用', str(raised.exception))
        sleep.assert_called_once_with(0.05)


if __name__ == '__main__':
    unittest.main()
