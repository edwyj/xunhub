"""Fictional binding and injected collectors; no client/process/database access."""
import io
import json
import tempfile
import threading
import time
import unittest
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from xunhub.wechat_reader import (BindingError, load_binding, main, run_reader,
                                  wait_for_stop)


class FakeStore:
    def __init__(self, path):
        self.path = path
        self.states = {}

    def collector_state(self, key, state, detail):
        self.states[key] = dict(id=key, state=state, detail=detail)

    def list_collectors(self):
        return list(self.states.values())


class ReaderTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.path = self.root / 'binding.private.json'
        self.stop = self.root / 'stop'
        self.data = self.root / 'data'
        self.payload = dict(account_dir=str(self.root / 'fictional-account'),
                            account_id='a' * 20, since=100, poll_seconds=10,
                            chats=[dict(chat_id='fictional@chatroom', source_name='虚构班级')])
        self.write()
        self.binding = load_binding(self.path)
        self.store = FakeStore(self.data / 'xunhub.sqlite3')
        self.provider = SimpleNamespace(scope=object())
        self.consumer = Mock()
        self.consumer.poll.return_value = SimpleNamespace(processed=2, duplicates=1,
                                                          analysis_failed=0)
        self.key_factory = Mock(return_value=object())
        self.provider_factory = Mock(return_value=self.provider)
        self.consumer_factory = Mock(return_value=self.consumer)
        self.messages = []

    def write(self):
        self.path.write_text(json.dumps(self.payload), encoding='utf-8')

    def run_reader(self, **kwargs):
        return run_reader(self.binding, self.data, self.stop,
                          _store_factory=lambda path: self.store,
                          _key_source_factory=self.key_factory,
                          _provider_factory=self.provider_factory,
                          _consumer_factory=self.consumer_factory,
                          _emit=self.messages.append, **kwargs)

    def test_loads_one_explicit_scope_and_stable_account_identity(self):
        self.assertEqual(self.binding.account_dir, Path(self.payload['account_dir']))
        self.assertEqual(self.binding.account_id, 'a' * 20)
        self.assertEqual(self.binding.chats[0].chat_id, 'fictional@chatroom')
        self.assertEqual(self.binding.since, 100)

    def test_registry_bootstrap_accepts_empty_configured_conversations(self):
        self.payload['chats'] = []
        self.write()
        self.assertEqual(load_binding(self.path, allow_empty=True).chats, ())

    def test_running_registry_polls_new_selection_and_stops_removed_target(self):
        from xunhub.store import Store

        group = SimpleNamespace(target_id='fictional@chatroom', kind='group', name='虚构群',
                                revision=1, selected_at=None)
        direct = SimpleNamespace(target_id='wxid_fictional_private', kind='direct', name='虚构私聊',
                                 revision=1, selected_at=200.5)
        registry = Mock()
        registry.active.side_effect = [(group,), (direct,), ()]
        provider = SimpleNamespace()
        rounds = []

        @contextmanager
        def open_snapshots(selections, *, discover=False):
            rounds.append(([(scope.chat_id, cutoff) for scope, cutoff in selections.items()], discover))
            yield ({scope: object() for scope in selections}, [('direct', direct.target_id, direct.name)])

        provider.open_snapshots = open_snapshots
        factory = Mock(side_effect=lambda *args, **kwargs: Mock(
            collector_id='wechat-background:' + args[2].chat_id,
            **{'poll.return_value': SimpleNamespace(processed=0, duplicates=0, analysis_failed=0)}))
        stores = []

        def store_factory(path):
            self.data.mkdir()
            stores.append(Store(path))
            return stores[0]

        def wait(path, seconds):
            return registry.active.call_count >= 3

        run_reader(self.binding, self.data, self.stop, _store_factory=store_factory,
                   _provider_factory=lambda *args, **kwargs: provider,
                   _key_source_factory=lambda path: object(), _consumer_factory=factory,
                   _registry_factory=lambda store: registry, _waiter=wait, _emit=self.messages.append)
        registry.seed.assert_called_once_with('wechat', 'a' * 20, [('group', 'fictional@chatroom', '虚构班级')])
        registry.discover.assert_called_once_with('wechat', 'a' * 20, [('direct', direct.target_id, direct.name)])
        self.assertEqual(rounds, [([(group.target_id, 100)], True), ([(direct.target_id, 200.5)], False)])
        self.assertEqual([call.kwargs['monitor'] for call in factory.call_args_list], [group, direct])
        self.assertFalse(any(state['id'].startswith('wechat-background:') for state in stores[0].list_collectors()))

    def test_invalid_binding_is_rejected_without_private_error_details(self):
        cases = [('account_dir', 'relative/private'), ('account_id', 'secret account'),
                 ('since', True), ('since', -1), ('since', 1.5),
                 ('since', float('inf')), ('poll_seconds', True), ('poll_seconds', 0),
                 ('poll_seconds', 61), ('poll_seconds', float('nan')),
                 ('chats', []), ('chats', [self.payload['chats'][0]] * 2),
                 ('chats', [dict(chat_id='', source_name='private')]),
                 ('chats', [dict(chat_id='private', source_name='bad\nname')])]
        original = dict(self.payload)
        for field, value in cases:
            self.payload = {**original, field: value}
            self.write()
            with self.subTest(field=field, value=value), self.assertRaisesRegex(
                    BindingError, '^wechat_binding_invalid$'):
                load_binding(self.path)

    def test_duplicate_json_keys_and_oversized_input_are_rejected(self):
        for raw in ['{"account_dir":"private","account_dir":"another"}', ' ' * 65537]:
            self.path.write_text(raw, encoding='utf-8')
            with self.subTest(length=len(raw)), self.assertRaises(BindingError):
                load_binding(self.path)

    def test_preexisting_stop_never_constructs_store_keysource_or_provider(self):
        self.stop.touch()
        factory = Mock(side_effect=AssertionError('must not construct'))
        result = run_reader(self.binding, self.data, self.stop, _store_factory=factory,
                            _key_source_factory=factory, _provider_factory=factory,
                            _consumer_factory=factory, _emit=self.messages.append)
        self.assertTrue(result['stopped'])
        factory.assert_not_called()

    def test_once_uses_shared_store_and_keysource_then_stops(self):
        result = self.run_reader(once=True)
        self.key_factory.assert_called_once_with(self.binding.account_dir)
        self.provider_factory.assert_called_once_with(self.binding.account_dir,
            'fictional@chatroom', '虚构班级', account_id='a' * 20,
            since=100, key_source=self.key_factory.return_value)
        self.consumer_factory.assert_called_once_with(self.store, self.provider, self.provider.scope)
        self.consumer.poll.assert_called_once_with()
        self.consumer.stop.assert_called_once_with()
        self.assertEqual(result['processed'], 2)
        self.assertEqual(self.store.states['wechat_background']['state'], 'stopped')
        self.assertNotIn('fictional', json.dumps(result))

    def test_failures_backoff_then_success_resets_delay_and_can_stop(self):
        self.consumer.poll.side_effect = [ValueError('private body'), RuntimeError('private key'),
                                         SimpleNamespace(processed=3, duplicates=0, analysis_failed=0),
                                         OSError('private path')]
        waits = []
        def wait(path, seconds):
            waits.append(seconds)
            return len(waits) == 4
        result = self.run_reader(_waiter=wait)
        self.assertEqual(waits, [2, 4, 10, 2])
        self.assertEqual(result['failures'], 3)
        self.assertEqual(result['polls'], 1)
        self.consumer.stop.assert_called_once()
        self.assertNotIn('private', json.dumps(self.messages))

    def test_backoff_is_capped_at_thirty_seconds(self):
        elapsed, attempts, waits = 0, [], []
        def poll():
            attempts.append(elapsed)
            raise OSError('private path')
        self.consumer.poll.side_effect = poll
        def wait(path, seconds):
            nonlocal elapsed
            waits.append(seconds)
            elapsed += seconds
            return len(attempts) == 7
        self.run_reader(_waiter=wait)
        self.assertEqual([later - earlier for earlier, later in zip(attempts, attempts[1:])],
                         [2, 4, 8, 16, 30, 30])

    def test_long_idle_wait_refreshes_only_own_scope_and_global_without_another_snapshot(self):
        from dataclasses import replace
        self.binding = replace(self.binding, poll_seconds=60)
        own = 'wechat-background:fictional'
        self.consumer.collector_id = own
        elapsed, writes, waits = 0, [], []
        original_state = self.store.collector_state
        def state(key, status, detail):
            writes.append((elapsed, key, status, detail))
            original_state(key, status, detail)
        self.store.collector_state = state
        def poll():
            state(own, 'gap', '存在持久覆盖疑点')
            state('wechat_background', 'gap', '会话存在持久覆盖疑点')
            state('wechat-background:other', 'receiving', '其他scope')
            return SimpleNamespace(processed=0, duplicates=0, analysis_failed=0)
        self.consumer.poll.side_effect = poll
        def wait(path, seconds):
            nonlocal elapsed
            waits.append(seconds)
            elapsed += seconds
            return elapsed >= 60
        self.run_reader(_waiter=wait)
        self.consumer.poll.assert_called_once()
        self.assertLessEqual(max(waits), 10)
        self.assertEqual([t for t, key, status, _ in writes if key == own and status == 'gap'],
                         [0, 10, 20, 30, 40, 50])
        self.assertEqual([t for t, key, status, _ in writes
                          if key == 'wechat_background' and status == 'gap'],
                         [0, 10, 20, 30, 40, 50])
        self.assertEqual([t for t, key, _, _ in writes if key == 'wechat-background:other'], [0])
        self.assertTrue(all('持久覆盖疑点' in detail for _, key, _, detail in writes
                            if key in (own, 'wechat_background')))
        self.assertEqual(self.store.states['wechat_background']['state'], 'stopped')

    def test_backoff_heartbeat_keeps_disconnected_and_stop_prevents_live_state_refresh(self):
        own = 'wechat-background:fictional'
        self.consumer.collector_id = own
        elapsed, writes = 0, []
        original_state = self.store.collector_state
        def state(key, status, detail):
            writes.append((elapsed, status))
            original_state(key, status, detail)
        self.store.collector_state = state
        def poll():
            state(own, 'disconnected', '失败；存在持久覆盖疑点')
            state('wechat_background', 'disconnected', '失败；存在持久覆盖疑点')
            raise OSError('private path')
        self.consumer.poll.side_effect = poll
        def wait(path, seconds):
            nonlocal elapsed
            elapsed += seconds
            if elapsed >= 24:
                self.stop.touch()
            return False  # Also check the stop path even if a custom waiter misses it.
        self.run_reader(_waiter=wait)
        self.assertIn((24, 'stopped'), writes)
        self.assertNotIn((24, 'disconnected'), writes)
        self.assertNotIn('receiving', [status for _, status in writes])

    def test_once_failure_is_bounded_and_cleanup_still_runs(self):
        self.consumer.poll.side_effect = ValueError('private body')
        with self.assertRaisesRegex(ValueError, 'private body'):
            self.run_reader(once=True)
        self.consumer.stop.assert_called_once()
        self.assertNotIn('private', json.dumps(self.messages))

    def test_stop_created_by_poll_exits_before_waiting(self):
        def poll():
            self.stop.touch()
            return SimpleNamespace(processed=1, duplicates=0, analysis_failed=0)
        self.consumer.poll.side_effect = poll
        waiter = Mock(side_effect=AssertionError('must not sleep'))
        self.run_reader(_waiter=waiter)
        waiter.assert_not_called()
        self.consumer.stop.assert_called_once()

    def test_stop_cleanup_preserves_existing_gap_details(self):
        self.store.collector_state('wechat_background', 'gap', '存在持久覆盖疑点')
        self.run_reader(once=True)
        self.assertIn('持久覆盖疑点', self.store.states['wechat_background']['detail'])

    def test_consumer_cleanup_failure_is_hidden_and_global_stops(self):
        self.consumer.stop.side_effect = RuntimeError('private key')
        result = self.run_reader(once=True)
        self.assertEqual(result['cleanup_errors'], 1)
        self.assertEqual(self.store.states['wechat_background']['state'], 'stopped')
        self.assertNotIn('private', json.dumps(self.messages))

    def test_stop_interrupts_real_sleep_within_half_a_second(self):
        timer = threading.Timer(.03, self.stop.touch)
        self.addCleanup(timer.cancel)
        started = time.monotonic()
        timer.start()
        self.assertTrue(wait_for_stop(self.stop, 30))
        self.assertLess(time.monotonic() - started, .5)

    def test_cli_has_safe_failure_output(self):
        output, errors = io.StringIO(), io.StringIO()
        with redirect_stdout(output), redirect_stderr(errors):
            code = main(['--binding-file', str(self.path), '--data-dir', str(self.data),
                         '--stop-file', str(self.stop), '--once'],
                        _runner=Mock(side_effect=ValueError('private key and body')))
        self.assertEqual(code, 1)
        self.assertNotIn('private', errors.getvalue())
        self.assertNotIn(str(self.root), errors.getvalue())
        self.assertIn('ValueError', errors.getvalue())

    def test_cli_preexisting_stop_skips_even_binding_read(self):
        self.stop.touch()
        output = io.StringIO()
        runner = Mock(side_effect=AssertionError('must not run'))
        with redirect_stdout(output):
            code = main(['--binding-file', str(self.root / 'missing'), '--data-dir', str(self.data),
                         '--stop-file', str(self.stop)], _runner=runner)
        self.assertEqual(code, 0)
        runner.assert_not_called()

    def test_once_with_real_store_and_consumer_keeps_history_and_closes_snapshot(self):
        from xunhub.store import Store
        from xunhub.wechat_background import WechatScope, WechatShard
        closed = []
        row = dict(shard='message_0.db', local_id=1, server_id=10001, sort_seq=1,
                   create_time=101, local_type=1, content='虚构通知：今晚签到')
        class Provider:
            scope = WechatScope('a' * 20, 'fictional@chatroom', '虚构班级')
            @contextmanager
            def open_snapshot(self, scope):
                self_outer.assertEqual(scope, self.scope)
                snapshot = SimpleNamespace(scope=self.scope, snapshot_id='fictional-snapshot',
                    shards=[WechatShard('message_0.db', 'fictional-generation', 'committed')],
                    read_page=lambda shard, after, limit: [row] if after is None else [])
                try:
                    yield snapshot
                finally:
                    closed.append(True)
        self_outer = self
        result = run_reader(self.binding, self.data, self.stop, once=True,
                            _key_source_factory=self.key_factory,
                            _provider_factory=lambda *args, **kwargs: Provider(),
                            _emit=self.messages.append)
        store = Store(self.data / 'xunhub.sqlite3')
        self.assertEqual(store.message_count(), 1)
        self.assertEqual(store.eligible_reminders(), [])
        self.assertEqual(result['processed'], 1)
        self.assertEqual(result['cleanup_errors'], 0)
        self.assertEqual(closed, [True])
        self.assertEqual(next(row['state'] for row in store.list_collectors()
                              if row['id'] == 'wechat_background'), 'stopped')
