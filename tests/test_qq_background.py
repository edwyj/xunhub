"""Fictional local OneBot peers: verifies our collector, not QQ compatibility."""
import asyncio
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from websockets.asyncio.server import serve

from xunhub.config import Settings
from xunhub.store import Store


def message(identifier, group=123, account=9):
    return dict(post_type='message', message_type='group', group_id=group,
                self_id=account, message_id=identifier, time=int(time.time()),
                sender={'nickname': '虚构老师'},
                message=[dict(type='text', data={'text': '通知：请今晚签到'})])


class BackgroundTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.temp.name) / 'hub.sqlite3')

    async def asyncTearDown(self):
        self.temp.cleanup()

    async def run_peer(self, history, account=9, interrupt=None, groups=None, store=None):
        from xunhub.qq_background import collect_background_qq

        actions = []
        async def server(socket):
            async for data in socket:
                request = json.loads(data)
                action = request['action']
                actions.append(action)
                if action == 'get_login_info':
                    result = {'user_id': account}
                elif action == 'get_status':
                    result = {'online': True}
                elif action == 'get_group_list':
                    result = [{'group_id': 123, 'group_name': '通知群'},
                              {'group_id': 456, 'group_name': '签到群'},
                              {'group_id': 999, 'group_name': '其他群'}]
                elif action == 'get_group_msg_history':
                    self.assertIn(str(request['params']['group_id']), ('123', '456'))
                    self.assertEqual(request['params']['count'], 100)
                    if interrupt is not None:
                        await socket.send(json.dumps(interrupt))
                    selected = history.get(str(request['params']['group_id']), []) if isinstance(history, dict) else history
                    result = {'messages': selected}
                else:
                    self.fail('非只读动作：' + action)
                await socket.send(json.dumps(dict(status='ok', retcode=0, echo=request['echo'], data=result)))

        async with serve(server, '127.0.0.1', 0) as endpoint:
            port = endpoint.sockets[0].getsockname()[1]
            settings = Settings(qq_account_id='9', qq_group_names=groups or ['通知群'])
            result = await asyncio.wait_for(collect_background_qq(f'ws://127.0.0.1:{port}',
                store or self.store, settings, once=True), timeout=30)
        return result, actions

    async def test_requires_expected_account_before_connecting(self):
        from xunhub.qq_background import collect_background_qq
        with self.assertRaises(ValueError):
            await collect_background_qq('ws://127.0.0.1:1', self.store,
                                        Settings(qq_group_names=['通知群']), once=True)

    async def test_idle_connection_heartbeats_without_shortening_long_history_poll(self):
        await self.idle_heartbeat()

    async def test_idle_heartbeat_preserves_existing_gap(self):
        await self.idle_heartbeat(persistent_gap=True)

    async def idle_heartbeat(self, persistent_gap=False):
        from xunhub.qq_background import collect_background_qq
        initialized = asyncio.Event()
        repeated = asyncio.Event()
        states, actions = [], []
        expected = 'gap' if persistent_gap else 'receiving'
        class RecordingStore(Store):
            def collector_state(inner, key, state, detail):
                super().collector_state(key, state, detail)
                states.append(state)
                if state == expected:
                    initialized.set()
                if states.count(expected) >= 4:
                    repeated.set()
        store = RecordingStore(self.store.path)
        if persistent_gap:
            store.save_qq_history_window('9', '123', ['old'], gap=True, baseline_time=int(time.time()))
        async def peer(socket):
            async for raw in socket:
                request = json.loads(raw)
                action = request['action']
                actions.append(action)
                if action == 'get_login_info':
                    value = {'user_id': 9}
                elif action == 'get_status':
                    value = {'online': True}
                elif action == 'get_group_list':
                    value = [{'group_id':123, 'group_name':'通知群'}]
                else:
                    self.assertEqual(action, 'get_group_msg_history')
                    value = {'messages': []}
                await socket.send(json.dumps(dict(status='ok', retcode=0,
                    echo=request['echo'], data=value)))
        async with serve(peer, '127.0.0.1', 0) as endpoint:
            port = endpoint.sockets[0].getsockname()[1]
            # Accelerate only the idle heartbeat cadence; the configured
            # history interval remains a full 300 seconds throughout.
            with patch('xunhub.qq_background.HEARTBEAT_SECONDS', .03, create=True):
                task = asyncio.create_task(collect_background_qq(f'ws://127.0.0.1:{port}', store,
                    Settings(qq_account_id='9', qq_groups={'123':'通知群'}), poll_seconds=300))
                try:
                    await asyncio.wait_for(initialized.wait(), timeout=5)
                    try:
                        await asyncio.wait_for(repeated.wait(), timeout=3)
                    except asyncio.TimeoutError:
                        self.fail('idle connection did not refresh its heartbeat')
                    self.assertEqual(actions.count('get_group_msg_history'), 1)
                    if persistent_gap:
                        self.assertNotIn('receiving', states)
                        self.assertTrue(store.qq_history_window('9', '123')['gap'])
                finally:
                    task.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await task
                states_after_stop = list(states)
                await asyncio.sleep(.07)
                self.assertEqual(states, states_after_stop)
        self.assertEqual(states[-1], 'stopped')

    async def test_wrong_login_never_reads_group_history(self):
        with self.assertRaises(ValueError):
            await self.run_peer([message(1)], account=77)
        self.assertEqual(self.store.message_count(), 0)

    async def test_first_history_is_digest_and_multiple_groups_share_connection(self):
        result, actions = await self.run_peer({'123': [message(5)], '456': [message(7, group=456)]},
                                             groups=['通知群', '签到群'])
        self.assertEqual(result['matched_groups'], 2)
        self.assertEqual(actions.count('get_login_info'), 1)
        self.assertEqual(self.store.message_count(), 2)
        self.assertEqual({item['priority'] for item in self.store.list_items()}, {'digest'})
        self.assertEqual(self.store.eligible_reminders(), [])

    async def test_reopen_recovers_history_without_duplicate_and_without_numeric_id_order(self):
        await self.run_peer([message(99), message(-4)])
        # Window order and IDs deliberately disagree. IDs are opaque identifiers.
        await self.run_peer([message(2), message(-4), message(99)])
        reopened = Store(self.store.path)
        self.assertEqual(reopened.message_count(), 3)
        window = reopened.qq_history_window('9', '123')
        self.assertEqual(set(window['ids']), {'2', '-4', '99'})
        self.assertFalse(window['gap'])
        recovered = [item for item in reopened.list_items() if item['message']['message_id'] == '9:2']
        self.assertEqual(len(recovered), 1)
        self.assertEqual(recovered[0]['priority'], 'immediate')

    async def test_nonoverlap_gap_survives_later_overlap_and_restart(self):
        await self.run_peer([message(1)])
        await self.run_peer([message(900)])
        await self.run_peer([message(901), message(900)])
        self.assertTrue(Store(self.store.path).qq_history_window('9', '123')['gap'])
        self.assertIn('缺口', self.store.list_collectors()[0]['detail'])

    async def test_event_during_rpc_and_history_replay_is_saved_once_other_group_ignored(self):
        await self.run_peer([message(1)], interrupt=message(5))
        await self.run_peer([message(5), message(1)], interrupt=message(88, group=999))
        self.assertEqual(self.store.message_count(), 2)
        self.assertEqual({m['event']['source_id'] for m in self.store.recent_messages()}, {'qq:123'})
        self.assertFalse(self.store.qq_history_window('9', '123')['gap'])

    async def test_old_event_before_first_window_is_digest_and_history_deduplicates(self):
        old = message(1)
        old['time'] -= 86400
        await self.run_peer([old], interrupt=old)
        await self.run_peer([old], interrupt=old)
        self.assertEqual(self.store.message_count(), 1)
        items = self.store.list_items()
        self.assertEqual(len(items), 1)
        item = items[0]
        self.assertTrue(item['message']['historical_sample'])
        self.assertEqual(item['priority'], 'digest')
        self.assertEqual(self.store.eligible_reminders(), [])
        self.assertEqual(self.store.list_reminders(), [])
        with self.store.connection() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM observations').fetchone()[0], 1)

    async def test_history_missing_source_fields_are_filled(self):
        row = message(1)
        for key in ('post_type', 'message_type', 'group_id', 'self_id'):
            row.pop(key)
        await self.run_peer([row])
        saved = self.store.recent_messages()[0]
        self.assertEqual(saved['event']['source_id'], 'qq:123')
        self.assertEqual(saved['event']['message_id'], '9:1')
        raw = json.loads(self.store.get_message(saved['id'])['event_json'])['raw']
        self.assertEqual({key: raw[key] for key in ('post_type', 'message_type', 'group_id', 'self_id')},
                         dict(post_type='message', message_type='group', group_id='123', self_id='9'))

    async def test_own_sent_history_keeps_page_and_other_selected_group_receiving(self):
        own = message(2, group=456)
        own.update(post_type='message_sent', user_id=9)
        history = {'123': [message(1)], '456': [own, message(3, group=456)]}
        for _ in range(2):
            await self.run_peer(history, groups=['通知群', '签到群'])
        self.assertEqual(self.store.message_count(), 3)
        self.assertEqual(self.store.qq_history_window('9', '456')['ids'], ['2', '3'])
        own_row = next(row for row in self.store.recent_messages()
                       if row['event']['message_id'] == '9:2')
        own_saved = json.loads(self.store.get_message(own_row['id'])['event_json'])
        self.assertEqual(own_saved['raw']['post_type'], 'message_sent')
        self.assertEqual(own_saved['raw']['user_id'], 9)

    async def test_sent_history_requires_own_sender_and_preserves_window_on_failure(self):
        await self.run_peer([message(1)])
        for sender in (7, None):
            with self.subTest(sender=sender):
                sent = message(3)
                sent.update(post_type='message_sent', user_id=sender)
                with self.assertRaises(ValueError):
                    await self.run_peer([message(2), sent])
                self.assertEqual(self.store.message_count(), 1)
                self.assertEqual(self.store.qq_history_window('9', '123')['ids'], ['1'])

    async def test_history_wrong_source_fields_are_rejected_before_saving(self):
        for key, value in [('post_type', 'notice'), ('message_type', 'private'),
                           ('group_id', 999), ('self_id', 77)]:
            with self.subTest(field=key):
                row = message(1)
                row[key] = value
                with self.assertRaises(ValueError):
                    await self.run_peer([row])
                self.assertEqual(self.store.message_count(), 0)
                self.assertIsNone(self.store.qq_history_window('9', '123'))

    async def test_event_replay_uses_persisted_account_and_group_baseline(self):
        from xunhub.qq_background import _Session

        started_at = int(time.time())
        # Keep every timestamp on the local day of the test run: a one-hour
        # offset crosses midnight and legitimately downgrades to 'digest'.
        baseline = started_at - 2
        self.store.save_qq_history_window('9', '123', [], baseline_time=baseline)
        self.store.save_qq_history_window('77', '123', [], baseline_time=started_at + 3600)
        self.store.save_qq_history_window('9', '456', [], baseline_time=started_at + 3600)
        session = _Session(None, self.store, Settings(qq_account_id='9'), started_at)
        session.groups = {'123': '通知群'}
        for identifier, timestamp in [(1, baseline - 1), (2, baseline), (3, baseline + 1)]:
            event = message(identifier)
            event['time'] = timestamp
            session.event(event)
        by_id = {item['message']['message_id']: item for item in self.store.list_items()}
        self.assertTrue(by_id['9:1']['message']['historical_sample'])
        self.assertEqual(by_id['9:1']['priority'], 'digest')
        for identifier in ('9:2', '9:3'):
            self.assertFalse(by_id[identifier]['message']['historical_sample'])
            self.assertEqual(by_id[identifier]['priority'], 'immediate')
        self.assertEqual(len(self.store.eligible_reminders()), 2)

    async def test_event_in_startup_second_remains_immediate_without_saved_window(self):
        from xunhub.qq_background import _Session

        started_at = int(time.time())
        session = _Session(None, self.store, Settings(qq_account_id='9'), started_at)
        session.groups = {'123': '通知群'}
        for identifier, timestamp in [(1, started_at), (2, started_at + 1)]:
            event = message(identifier)
            event['time'] = timestamp
            session.event(event)
        self.assertIsNone(self.store.qq_history_window('9', '123'))
        self.assertEqual({item['priority'] for item in self.store.list_items()}, {'immediate'})
        self.assertFalse(any(item['message']['historical_sample'] for item in self.store.list_items()))
        self.assertEqual(len(self.store.eligible_reminders()), 2)

    async def test_wrong_account_event_is_rejected(self):
        with self.assertRaises(ValueError):
            await self.run_peer([message(1)], interrupt=message(5, account=77))
        self.assertIsNone(self.store.qq_history_window('9', '123'))

    async def test_failed_raw_save_does_not_advance_window_and_replay_recovers(self):
        await self.run_peer([message(1)])
        class FailingStore(Store):
            def save_event(self, event):
                if event.message_id == '9:3':
                    raise OSError('fictional disk failure')
                return super().save_event(event)
        with self.assertRaises(OSError):
            await self.run_peer([message(1), message(2), message(3)], store=FailingStore(self.store.path))
        self.assertEqual(self.store.qq_history_window('9', '123')['ids'], ['1'])
        await self.run_peer([message(1), message(2), message(3)])
        self.assertEqual(self.store.message_count(), 3)

    async def test_invalid_history_does_not_advance_saved_window(self):
        await self.run_peer([message(1)])
        invalid = message(2)
        invalid.pop('time')
        with self.assertRaises(ValueError):
            await self.run_peer([message(1), invalid])
        self.assertEqual(self.store.qq_history_window('9', '123')['ids'], ['1'])

    async def test_history_cannot_import_an_unselected_group(self):
        with self.assertRaises(ValueError):
            await self.run_peer([message(5, group=999)])
        self.assertEqual(self.store.message_count(), 0)

    async def test_empty_history_does_not_erase_previous_window_or_hide_gap(self):
        await self.run_peer([message(1)])
        await self.run_peer([])
        state = self.store.qq_history_window('9', '123')
        self.assertEqual(state['ids'], ['1'])
        self.assertTrue(state['gap'])

    async def test_empty_initial_history_still_establishes_baseline(self):
        await self.run_peer([])
        self.assertIsNotNone(self.store.qq_history_window('9', '123'))
        await self.run_peer([message(1)])
        self.assertEqual(self.store.list_items()[0]['priority'], 'immediate')
        self.assertFalse(self.store.qq_history_window('9', '123')['gap'])

    async def test_later_expansion_of_old_history_does_not_trigger_immediate_reminder(self):
        await self.run_peer([message(1)])
        old = message(8)
        old['time'] -= 86400
        await self.run_peer([old, message(1), message(2)])
        by_id = {item['message']['message_id']: item for item in self.store.list_items()}
        self.assertEqual(by_id['9:8']['priority'], 'digest')
        self.assertEqual(by_id['9:2']['priority'], 'immediate')

    async def test_empty_baseline_then_full_window_reports_possible_truncation(self):
        await self.run_peer([])
        await self.run_peer([message(i) for i in range(100)])
        self.assertTrue(self.store.qq_history_window('9', '123')['gap'])

    async def test_first_history_can_recover_message_created_after_initialization_started(self):
        arrived = message(1)
        arrived['time'] += 3
        await self.run_peer([arrived])
        self.assertEqual(self.store.list_items()[0]['priority'], 'immediate')

    async def test_unchanged_polling_does_not_accumulate_duplicate_observations(self):
        rows = [message(1), message(2)]
        for _ in range(3):
            await self.run_peer(rows)
        with self.store.connection() as db:
            count = db.execute('SELECT count(*) FROM observations').fetchone()[0]
        self.assertEqual(count, 2)

    async def test_transient_offline_status_retries_and_rechecks_login(self):
        from xunhub.qq_background import collect_background_qq
        connected, logins = 0, 0
        recovered = asyncio.Event()
        async def server(socket):
            nonlocal connected, logins
            connected += 1
            current = connected
            async for data in socket:
                request = json.loads(data)
                action = request['action']
                if action == 'get_login_info':
                    logins += 1
                    result = {'user_id': 9}
                elif action == 'get_status':
                    result = {'online': current > 1}
                elif action == 'get_group_list':
                    result = [{'group_id': 123, 'group_name': '通知群'}]
                else:
                    self.assertEqual(action, 'get_group_msg_history')
                    result = {'messages': [message(1)]}
                    recovered.set()
                await socket.send(json.dumps(dict(status='ok', retcode=0, echo=request['echo'], data=result)))
        async with serve(server, '127.0.0.1', 0) as endpoint:
            port = endpoint.sockets[0].getsockname()[1]
            task = asyncio.create_task(collect_background_qq(f'ws://127.0.0.1:{port}', self.store,
                Settings(qq_account_id='9', qq_group_names=['通知群']), retry_seconds=0.01))
            try:
                await asyncio.wait_for(asyncio.shield(task) if task.done() else recovered.wait(), 3)
                self.assertGreaterEqual(logins, 2)
            finally:
                if not task.done():
                    task.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await task
                else:
                    await task

    async def test_truncated_handshake_retries_then_saves_selected_history(self):
        from xunhub.qq_background import collect_background_qq

        connections = 0
        saved = asyncio.Event()
        async def server(socket):
            async for data in socket:
                request = json.loads(data)
                action = request['action']
                if action == 'get_login_info':
                    result = {'user_id': 9}
                elif action == 'get_status':
                    result = {'online': True}
                elif action == 'get_group_list':
                    result = [{'group_id': 123, 'group_name': '通知群'}]
                else:
                    self.assertEqual(action, 'get_group_msg_history')
                    result = {'messages': [message(1)]}
                await socket.send(json.dumps(dict(status='ok', retcode=0,
                    echo=request['echo'], data=result)))
                if action == 'get_group_msg_history':
                    while self.store.message_count() == 0:
                        await asyncio.sleep(0.01)
                    saved.set()

        async with serve(server, '127.0.0.1', 0) as endpoint:
            backend_port = endpoint.sockets[0].getsockname()[1]
            async def tunnel(reader, writer):
                nonlocal connections
                connections += 1
                if connections == 1:
                    # An SSH forwarding socket may accept TCP before its target is ready.
                    await reader.readuntil(b'\r\n\r\n')
                    writer.close()
                    await writer.wait_closed()
                    return
                upstream_reader, upstream_writer = await asyncio.open_connection('127.0.0.1', backend_port)
                async def copy(source, destination):
                    try:
                        while chunk := await source.read(65536):
                            destination.write(chunk)
                            await destination.drain()
                    finally:
                        destination.close()
                try:
                    await asyncio.gather(copy(reader, upstream_writer), copy(upstream_reader, writer))
                finally:
                    await asyncio.gather(upstream_writer.wait_closed(), writer.wait_closed())

            async with await asyncio.start_server(tunnel, '127.0.0.1', 0) as gateway:
                port = gateway.sockets[0].getsockname()[1]
                task = asyncio.create_task(collect_background_qq(f'ws://127.0.0.1:{port}',
                    self.store, Settings(qq_account_id='9', qq_group_names=['通知群']),
                    retry_seconds=0.01))
                saved_waiter = asyncio.create_task(saved.wait())
                try:
                    done, _ = await asyncio.wait([task, saved_waiter],
                                                 timeout=3, return_when=asyncio.FIRST_COMPLETED)
                    if task in done:
                        await task
                    self.assertTrue(saved.is_set(), '没有在握手截断后恢复历史采集')
                    self.assertEqual(connections, 2)
                    self.assertEqual(self.store.message_count(), 1)
                    self.assertEqual(self.store.qq_history_window('9', '123')['ids'], ['1'])
                finally:
                    saved_waiter.cancel()
                    await asyncio.gather(saved_waiter, return_exceptions=True)
                    if not task.done():
                        task.cancel()
                        with self.assertRaises(asyncio.CancelledError):
                            await task

    async def test_rejected_or_malformed_handshake_stops_instead_of_retrying(self):
        from websockets.exceptions import InvalidMessage, InvalidStatus
        from xunhub.qq_background import collect_background_qq

        for response, exception in [
            (b'HTTP/1.1 401 Unauthorized\r\nContent-Length: 0\r\n\r\n', InvalidStatus),
            (b'not an HTTP response\r\n\r\n', InvalidMessage),
        ]:
            with self.subTest(exception=exception.__name__):
                connections = 0
                async def reject(reader, writer):
                    nonlocal connections
                    connections += 1
                    await reader.readuntil(b'\r\n\r\n')
                    writer.write(response)
                    await writer.drain()
                    writer.close()
                    await writer.wait_closed()
                async with await asyncio.start_server(reject, '127.0.0.1', 0) as endpoint:
                    port = endpoint.sockets[0].getsockname()[1]
                    with self.assertRaises(exception):
                        await asyncio.wait_for(collect_background_qq(f'ws://127.0.0.1:{port}',
                            self.store, Settings(qq_account_id='9', qq_group_names=['通知群']),
                            retry_seconds=0.01), timeout=1)
                self.assertEqual(connections, 1)
                self.assertEqual(self.store.message_count(), 0)

    async def test_reconnect_and_periodic_history_recover_silent_missing_events(self):
        from xunhub.qq_background import collect_background_qq
        connections, pulls = 0, 0
        completed = asyncio.Event()
        authorization = []
        async def server(socket):
            nonlocal connections, pulls
            connections += 1
            connection = connections
            authorization.append(socket.request.headers.get('Authorization'))
            async for data in socket:
                request = json.loads(data)
                action = request['action']
                if action == 'get_login_info':
                    result = {'user_id': 9}
                elif action == 'get_status':
                    result = {'online': True}
                elif action == 'get_group_list':
                    result = [{'group_id': 123, 'group_name': '通知群'}]
                else:
                    self.assertEqual(action, 'get_group_msg_history')
                    pulls += 1
                    result = {'messages': [message(i) for i in range(1, pulls + 1)]}
                await socket.send(json.dumps(dict(status='ok', retcode=0, echo=request['echo'], data=result)))
                if action == 'get_group_msg_history' and connection == 1:
                    await socket.close()
                    return
                if pulls == 3:
                    # Third message arrives only through polling, with no WS message event.
                    completed.set()

        async with serve(server, '127.0.0.1', 0) as endpoint:
            port = endpoint.sockets[0].getsockname()[1]
            task = asyncio.create_task(collect_background_qq(f'ws://127.0.0.1:{port}',
                self.store, Settings(qq_account_id='9', qq_group_names=['通知群']),
                access_token='fictional-token', poll_seconds=0.05, retry_seconds=0.01))
            try:
                await asyncio.wait_for(completed.wait(), timeout=8)
                for _ in range(100):
                    if self.store.message_count() == 3:
                        break
                    await asyncio.sleep(0.01)
                self.assertEqual(self.store.message_count(), 3)
                self.assertFalse(self.store.qq_history_window('9', '123')['gap'])
                self.assertEqual(authorization[:2], ['Bearer fictional-token'] * 2)
            finally:
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
        self.assertEqual(self.store.list_collectors()[0]['state'], 'stopped')


if __name__ == '__main__':
    unittest.main()
