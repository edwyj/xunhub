import asyncio
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from xunhub.config import Settings
from xunhub.store import Store


def eventually(predicate, timeout=5):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(.03)
    raise AssertionError('expected background runtime condition did not become true')


class BackgroundConfigurationTests(unittest.TestCase):
    def test_background_configuration_is_explicit_and_disabled_by_default(self):
        settings = Settings(qq_group_names=['fictional'], wechat_chats=['fictional'])
        self.assertTrue(hasattr(settings, 'qq_background'), 'missing explicit background configuration')
        self.assertFalse(settings.qq_background.enabled)
        self.assertFalse(settings.wechat_database.enabled)

    def test_private_paths_resolve_relative_to_configuration_not_current_directory(self):
        with tempfile.TemporaryDirectory() as temp:
            file = Path(temp) / 'local.json'
            file.write_text(json.dumps(dict(qq_background=dict(token_file='private/qq.token'),
                wechat_database=dict(binding_file='private/wechat.json'))))
            settings = Settings.load(file)
            self.assertTrue(hasattr(settings, 'qq_background'), 'missing private backend path handling')
            config_dir = file.parent.resolve()
            self.assertEqual(settings.qq_background.token_file, str(config_dir / 'private/qq.token'))
            self.assertEqual(settings.wechat_database.binding_file, str(config_dir / 'private/wechat.json'))

    def test_enabled_background_requires_explicit_identity_and_whitelist(self):
        with self.assertRaises(ValueError):
            Settings(qq_background=dict(enabled=True))
        with self.assertRaises(ValueError):
            Settings(wechat_database=dict(enabled=True))

    def test_runtime_config_errors_do_not_echo_endpoint_credentials(self):
        with tempfile.TemporaryDirectory() as temp:
            config = Path(temp) / 'local.json'
            config.write_text(json.dumps({'qq_background': {'url':'ws://user:fictional-private-token@127.0.0.1:1'}}))
            result = subprocess.run([sys.executable, '-m', 'xunhub.runtime', '--config', str(config),
                '--data-dir', str(Path(temp) / 'data'), '--no-browser', '--duration', '1'],
                capture_output=True, timeout=8)
            self.assertEqual(result.returncode, 1)
            self.assertNotIn(b'fictional-private-token', result.stderr + result.stdout)
            self.assertNotIn(b'Traceback', result.stderr)


class BackgroundRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.data = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def test_default_runtime_starts_no_window_readers_for_old_whitelist(self):
        import xunhub.runtime as runtime
        self.assertTrue(hasattr(runtime, 'BackgroundSupervisor'), 'default still has no background supervisor')
        supervisor = runtime.BackgroundSupervisor(Settings(qq_group_names=['fictional'],
            wechat_chats=['fictional']), self.data)
        try:
            self.assertEqual(supervisor.sources, [])
        finally:
            supervisor.stop()

    def test_one_qq_consumer_and_one_wechat_reader_have_cooperative_stop_and_private_paths(self):
        import xunhub.runtime as runtime
        self.assertTrue(hasattr(runtime, 'BackgroundSupervisor'), 'missing multi-backend runtime')
        settings = Settings(qq_account_id='9', qq_groups={'123': 'a', '456': 'b'},
            qq_background=dict(enabled=True, token_file=str(self.data / 'qq.token')),
            wechat_database=dict(enabled=True, binding_file=str(self.data / 'wechat.json')))
        supervisor = runtime.BackgroundSupervisor(settings, self.data)
        try:
            self.assertEqual({source.key for source in supervisor.sources},
                             {'qq_background', 'wechat_background'})
            commands = {source.key: supervisor._command(source, self.data / 'stop')
                        for source in supervisor.sources}
            qq = commands['qq_background']
            self.assertIn('xunhub.qq_background', qq)
            self.assertIn('--stop-file', qq)
            self.assertIn('--token-file', qq)
            self.assertIn('ws://127.0.0.1:3101', qq)
            self.assertNotIn('xunhub.window_reader', qq)
            wechat = commands['wechat_background']
            self.assertIn('xunhub.wechat_reader', wechat)
            self.assertEqual(wechat[wechat.index('--binding-file') + 1], str(self.data / 'wechat.json'))
        finally:
            supervisor.stop()

    def test_background_child_failure_retries_then_stops_only_owned_process(self):
        import xunhub.runtime as runtime
        self.assertTrue(hasattr(runtime, 'BackgroundSupervisor'), 'missing managed backend lifetime')
        attempts = self.data / 'attempts'
        script = self.data / 'reader.py'
        script.write_text('from pathlib import Path\nimport sys,time\n'
            'with Path(sys.argv[1]).open("a") as file: file.write("attempt\\n")\n'
            'time.sleep(.08)\nraise SystemExit(1)\n')
        supervisor = runtime.BackgroundSupervisor(Settings(qq_account_id='9', qq_groups={'123':'a'},
            qq_background=dict(enabled=True)), self.data,
            command_builder=lambda source, stop: [sys.executable, str(script), str(attempts)],
            retry_initial=.08, retry_max=.15, shutdown_grace=.1)
        other = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(20)'])
        try:
            supervisor.start()
            eventually(lambda: attempts.exists() and len(attempts.read_text().splitlines()) >= 2)
            supervisor.stop()
            self.assertIsNone(other.poll())
            state = next(row for row in supervisor.store.list_collectors() if row['id']=='qq_background')
            self.assertEqual(state['state'], 'stopped')
            self.assertFalse(supervisor.children)
        finally:
            supervisor.stop()
            other.terminate()
            other.wait(timeout=3)


class CooperativeQqStopTests(unittest.IsolatedAsyncioTestCase):
    async def test_stop_marker_interrupts_long_connection_backoff_and_records_stopped(self):
        import xunhub.qq_background as qq
        self.assertTrue(hasattr(qq, 'run_until_stopped'), 'QQ CLI has no cooperative stop')
        with tempfile.TemporaryDirectory() as temp:
            stop = Path(temp) / 'stop'
            store = Store(Path(temp) / 'hub.sqlite3')
            task = asyncio.create_task(qq.run_until_stopped(
                qq.collect_background_qq('ws://127.0.0.1:1', store,
                    Settings(qq_account_id='9', qq_groups={'123':'fictional'}), retry_seconds=20), stop))
            await asyncio.sleep(.1)
            stop.touch()
            await asyncio.wait_for(task, timeout=1)
            self.assertEqual(store.list_collectors()[0]['state'], 'stopped')

    async def test_existing_stop_marker_does_not_open_connection(self):
        import xunhub.qq_background as qq
        self.assertTrue(hasattr(qq, 'run_until_stopped'), 'QQ CLI has no cooperative stop')
        with tempfile.TemporaryDirectory() as temp:
            stop = Path(temp) / 'stop'
            stop.touch()
            ran = []
            async def action():
                ran.append(True)
            await qq.run_until_stopped(action(), stop)
            self.assertEqual(ran, [])

    async def test_stop_marker_cancels_active_peer_without_extra_rpc_or_leaked_connection(self):
        from websockets.asyncio.server import serve
        import xunhub.qq_background as qq
        with tempfile.TemporaryDirectory() as temp:
            stop = Path(temp) / 'stop'
            store = Store(Path(temp) / 'hub.sqlite3')
            initialized = asyncio.Event()
            closed = asyncio.Event()
            async def peer(socket):
                try:
                    async for raw in socket:
                        request = json.loads(raw)
                        action = request['action']
                        if action == 'get_login_info':
                            value = {'user_id': 9}
                        elif action == 'get_status':
                            value = {'online': True}
                        elif action == 'get_group_list':
                            value = [{'group_id': 123, 'group_name': 'fictional'}]
                        else:
                            self.assertEqual(action, 'get_group_msg_history')
                            value = {'messages': []}
                            initialized.set()
                        await socket.send(json.dumps(dict(status='ok', retcode=0,
                            echo=request['echo'], data=value)))
                finally:
                    closed.set()
            async with serve(peer, '127.0.0.1', 0) as server:
                port = server.sockets[0].getsockname()[1]
                task = asyncio.create_task(qq.run_until_stopped(qq.collect_background_qq(
                    f'ws://127.0.0.1:{port}', store,
                    Settings(qq_account_id='9', qq_groups={'123':'fictional'})), stop))
                await asyncio.wait_for(initialized.wait(), 2)
                stop.touch()
                await asyncio.wait_for(task, 1)
                await asyncio.wait_for(closed.wait(), 1)
            self.assertEqual(store.list_collectors()[0]['state'], 'stopped')


if __name__ == '__main__':
    unittest.main()
