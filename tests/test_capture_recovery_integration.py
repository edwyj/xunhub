"""Fictional client bytes through real providers, consumers and durable stores.

Only page crypto/key lookup and the named storage failures are replaced. These
tests exercise recovery, not Windows quiet mode or actual platform delivery.
"""
import json
from datetime import datetime, timezone
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tests.test_notice_duplicates import RecordingSink
from tests.test_qq_provider import Keys as QQKeys, image, row, wal_index
from tests.test_qq_reader import text_body
from tests.test_wechat_provider import (
    CHAT, Keys as WechatKeys, database, indexed_wal, message as wechat_message,
)
from xunhub.config import Settings
from xunhub.desktop_notify import DesktopNotifier
from xunhub.qq_crypto import QQCipherError
from xunhub.qq_provider import ProviderError, QQDatabaseProvider
from xunhub.qq_reader import QQReader
from xunhub.service import HubService
from xunhub.store import Store
from xunhub.wechat_background import WechatSnapshotConsumer
from xunhub.wechat_provider import WechatDatabaseProvider


def qq_message(identity, timestamp, group=9001):
    values = list(row(identity, group=group, timestamp=timestamp))
    values[6] = text_body(f'通知：现在请完成虚构事项{identity}签到。')
    return tuple(values)


class CaptureRecoveryIntegrationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.store = Store(self.root / 'xunhub.sqlite3')
        self.now = int(datetime(2030, 1, 1, 10, tzinfo=timezone.utc).timestamp())
        self.account = self.root / '10001'
        self.qq_path = self.account / 'nt_qq' / 'nt_db' / 'nt_msg.db'
        self.qq_path.parent.mkdir(parents=True)
        self.settings = Settings(qq_account_id='10001',
            qq_groups={'9001': '虚构甲群', '9002': '虚构乙群'},
            qq_database=dict(enabled=True, account_dir=str(self.account)))
        # AES/HMAC fixture tests cover the real codecs. Keep copied bytes,
        # WAL validation, SQLite queries, normalization and persistence real.
        for target in ('xunhub.qq_provider.decrypt_page',
                       'xunhub.wechat_provider.decrypt_page'):
            codec = patch(target, side_effect=lambda page, number, key: page)
            codec.start()
            self.addCleanup(codec.stop)

    def clock(self):
        return datetime.fromtimestamp(self.now, timezone.utc)

    def qq_reader(self):
        provider = QQDatabaseProvider(self.account, '10001', self.settings.qq_groups,
                                      key_source=QQKeys())
        return QQReader(self.store, self.settings, provider, clock=lambda: self.now)

    def write_qq_main(self, rows=()):
        self.qq_path.write_bytes(bytes(1024) + image(rows))

    def write_qq_wal(self, rows):
        current = image(rows)
        pages = [(i // 4096 + 1, current[i:i + 4096])
                 for i in range(0, len(current), 4096)]
        wal, shm = wal_index(pages, stale_tail=True)
        Path(str(self.qq_path) + '-wal').write_bytes(wal)
        Path(str(self.qq_path) + '-shm').write_bytes(shm)

    def messages(self):
        with self.store.connection() as db:
            return {r['external_id']: dict(r) for r in db.execute('SELECT * FROM messages')}

    def submissions(self):
        with self.store.connection() as db:
            return dict(db.execute('''SELECT m.external_id,count(*)
                FROM desktop_notification_attempts a
                JOIN reminders r ON r.id=a.reminder_id
                JOIN items i ON i.id=r.item_id JOIN messages m ON m.id=i.message_id
                WHERE a.status='submitted' GROUP BY m.external_id'''))

    def checkpoint(self, group='9001'):
        return self.store.qq_database_checkpoint('10001', group)

    def test_extended_qq_scan_overflow_falls_back_only_for_the_busy_conversation(self):
        baseline = self.now
        self.write_qq_main()
        self.qq_reader().poll()
        self.now += 2 * 86400
        self.write_qq_main([qq_message(1, baseline + 1), qq_message(2, baseline + 2),
            qq_message(3, self.now - 30), qq_message(4, baseline + 5, 9002)])

        with patch('xunhub.qq_provider._ROW_LIMIT', 2):
            reader = self.qq_reader()
            self.assertEqual(reader.poll()['processed'], 2)
            self.assertEqual(set(self.messages()), {'nt:3', 'nt:4'})
            self.assertTrue(self.checkpoint()['gap'])
            self.assertFalse(self.checkpoint('9002')['gap'])
            self.assertEqual(reader.poll()['processed'], 0)
            self.assertTrue(self.checkpoint()['gap'])
        # Once the wider scan overflowed, skip it throughout the grace window
        # even if the next ordinary scan would find very old rows under the cap.
        self.now += 61
        self.assertEqual(self.qq_reader().poll()['processed'], 0)
        self.assertEqual(set(self.messages()), {'nt:3', 'nt:4'})

    def test_qq_message_bearing_interruption_replays_selected_wal_once_and_keeps_gap(self):
        baseline = self.now
        history = [qq_message(1, baseline - 10), qq_message(2, baseline - 9, 9002)]
        self.write_qq_main(history + [qq_message(90, baseline - 8, 9999)])
        reader = self.qq_reader()
        self.assertEqual(reader.poll()['processed'], 2)
        notifier = DesktopNotifier(self.root, throttle_seconds=0)
        sink = RecordingSink()
        self.assertEqual(notifier.poll_once(sink, now=self.clock()), 'idle')
        old = self.messages()
        positions = {group: self.checkpoint(group) for group in ('9001', '9002')}

        # New selected and unselected messages exist in committed WAL while
        # authentication fails; the main file still contains only history.
        self.now += 10
        self.write_qq_wal(history + [qq_message(3, baseline + 5),
            qq_message(4, baseline + 6, 9002), qq_message(99, baseline + 7, 9999)])
        failed_at = datetime.now(timezone.utc)
        with patch('xunhub.qq_provider.decrypt_page',
                   side_effect=QQCipherError('page_hmac_mismatch')):
            with self.assertRaisesRegex(ProviderError, '^database_page_authentication_failed$'):
                reader.poll()
        self.assertEqual(self.messages(), old)
        for group, previous in positions.items():
            failed = self.checkpoint(group)
            failure = failed.pop('last_read_failure')
            self.assertEqual(failed, {**previous, 'gap': True})
            self.assertEqual(failure['code'], 'database_page_authentication_failed')
            self.assertLessEqual(failed_at, datetime.fromisoformat(failure['observed_at']))
            self.assertLessEqual(datetime.fromisoformat(failure['observed_at']),
                                 datetime.now(timezone.utc))

        self.store = Store(self.store.path)
        self.assertEqual(self.qq_reader().poll()['processed'], 2)
        recovered = self.messages()
        self.assertEqual(set(recovered), {'nt:1', 'nt:2', 'nt:3', 'nt:4'})
        for identity in ('nt:1', 'nt:2'):
            self.assertEqual(recovered[identity]['event_json'], old[identity]['event_json'])
            self.assertTrue(json.loads(recovered[identity]['event_json'])['raw']['historical_sample'])
        notifier = DesktopNotifier(self.root, throttle_seconds=0)
        self.assertEqual([notifier.poll_once(sink, now=self.clock()) for _ in range(3)],
                         ['submitted', 'submitted', 'idle'])

        self.assertEqual(self.qq_reader().poll()['processed'], 0)
        restarted_notifier = DesktopNotifier(self.root, throttle_seconds=0)
        self.assertEqual(restarted_notifier.poll_once(sink, now=self.clock()), 'idle')
        self.assertEqual(self.submissions(), {'nt:3': 1, 'nt:4': 1})
        self.assertEqual(len(sink.messages), 2)
        for group in ('9001', '9002'):
            self.assertEqual(self.checkpoint(group)['baseline_time'], baseline)
            self.assertTrue(self.checkpoint(group)['gap'])
            self.assertEqual(self.checkpoint(group)['last_read_failure']['code'],
                             'database_page_authentication_failed')
        self.assertEqual(next(r['state'] for r in self.store.list_collectors()
                              if r['id'] == 'qq_database'), 'gap')

    def test_qq_lost_checkpoint_preserves_raw_states_and_same_second_late_lower_id(self):
        baseline = self.now
        self.write_qq_main()
        reader = self.qq_reader()
        reader.poll()
        previous = self.checkpoint()
        rows = [qq_message(20, baseline + 5), qq_message(30, baseline + 5),
                qq_message(40, baseline + 5)]
        self.write_qq_wal(rows)
        self.now += 10
        save_checkpoint = self.store.save_qq_database_checkpoint

        def fail_after_durable_raw(account, group, state):
            if group == '9001' and state['last_time'] > baseline:
                raise OSError('fictional checkpoint commit failure')
            return save_checkpoint(account, group, state)

        with patch.object(self.store, 'save_qq_database_checkpoint',
                          side_effect=fail_after_durable_raw):
            with self.assertRaisesRegex(OSError, '^fictional checkpoint commit failure$'):
                reader.poll()
        self.assertEqual(self.checkpoint(), previous)
        durable = self.messages()
        self.assertEqual(set(durable), {'nt:20', 'nt:30', 'nt:40'})
        self.assertEqual({r['processing_status'] for r in durable.values()}, {'done'})
        sink = RecordingSink()
        notifier = DesktopNotifier(self.root, throttle_seconds=0)
        self.assertEqual([notifier.poll_once(sink, now=self.clock()) for _ in range(4)],
                         ['submitted', 'submitted', 'submitted', 'idle'])

        items = {identity: self.store.item_for_message(r['id']) for identity, r in durable.items()}
        hub = HubService(self.store)
        hub.set_state(items['nt:20'], 'acknowledged')
        hub.set_state(items['nt:30'], 'done')
        until = datetime.fromtimestamp(baseline + 3600, timezone.utc).isoformat()
        self.store.set_state(items['nt:40'], 'snoozed', until)
        preserved = {identity: (item, self.store.get_item(item)['status'],
                               self.store.get_item(item)['snoozed_until'])
                     for identity, item in items.items()}

        self.store = Store(self.store.path)
        reader = self.qq_reader()
        self.assertEqual(reader.poll(), dict(processed=0, duplicates=3, analysis_failed=0))
        self.assertEqual(self.checkpoint()['last_id'], '40')
        notifier = DesktopNotifier(self.root, throttle_seconds=0)
        self.assertEqual(notifier.poll_once(sink, now=self.clock()), 'idle')

        # Arrive only after recovery saved ID 40. An exclusive timestamp or
        # numeric-ID high-water filter would now lose this same-second ID 5.
        self.now += 10
        self.write_qq_wal(rows + [qq_message(5, baseline + 5)])
        self.assertEqual(reader.poll()['processed'], 1)
        self.assertEqual(notifier.poll_once(sink, now=self.clock()), 'submitted')
        self.assertEqual(self.qq_reader().poll()['processed'], 0)
        self.assertEqual(DesktopNotifier(self.root, throttle_seconds=0).poll_once(
            sink, now=self.clock()), 'idle')
        recovered = self.messages()
        self.assertEqual(set(recovered), {'nt:5', 'nt:20', 'nt:30', 'nt:40'})
        for identity, (item, state, snoozed_until) in preserved.items():
            restored = self.store.get_item(item)
            self.assertEqual((restored['status'], restored['snoozed_until']), (state, snoozed_until))
            self.assertEqual(recovered[identity]['event_json'], durable[identity]['event_json'])
        self.assertEqual(self.checkpoint()['baseline_time'], baseline)
        self.assertEqual(self.checkpoint()['last_id'], '40')
        self.assertEqual(self.submissions(), {'nt:5': 1, 'nt:20': 1, 'nt:30': 1, 'nt:40': 1})
        self.assertEqual(len(sink.messages), 4)

    def test_wechat_new_wal_replaces_unfinished_snapshot_and_recovers_low_sequence(self):
        baseline = self.now
        account = self.root / 'fictional-wechat-account'
        path = account / 'db_storage' / 'message' / 'message_0.db'
        path.parent.mkdir(parents=True)
        rows = [wechat_message(1, sort_seq=10, create_time=baseline - 10),
                wechat_message(2, sort_seq=20, create_time=baseline - 9),
                wechat_message(3, sort_seq=30, create_time=baseline - 8)]
        database(path, rows)
        wal, shm = indexed_wal()
        Path(str(path) + '-wal').write_bytes(wal)
        Path(str(path) + '-shm').write_bytes(shm)

        def provider():
            return WechatDatabaseProvider(account, CHAT, '虚构微信群',
                account_id='fictional-wechat', since=baseline - 60, key_source=WechatKeys())

        source = provider()
        consumer = WechatSnapshotConsumer(self.store, source, source.scope,
                                          page_size=1, clock=self.clock)
        save_event = self.store.save_event

        def interrupt_second_raw(event):
            if event.raw['local_id'] == 2:
                raise OSError('fictional raw persistence interruption')
            return save_event(event)

        with patch.object(self.store, 'save_event', side_effect=interrupt_second_raw):
            with self.assertRaisesRegex(OSError, '^fictional raw persistence interruption$'):
                consumer.poll()
        self.assertEqual(self.store.message_count(), 1)
        with self.store.connection() as db:
            unfinished = dict(db.execute('SELECT * FROM wechat_shard_cursors').fetchone())
            initial = dict(db.execute('SELECT * FROM wechat_reader_baselines').fetchone())
        self.assertEqual((unfinished['sort_seq'], unfinished['local_id'], unfinished['complete']),
                         (10, 1, 0))

        # Preserve the main database incarnation; only a new committed WAL
        # brings the late row, before the durable cursor in sort order.
        late = wechat_message(4, sort_seq=5, create_time=baseline + 5,
                              content='通知：现在请完成虚构迟到签到。')
        due = wechat_message(5, sort_seq=6, create_time=baseline + 6,
                             content='通知：请今天22:00前完成虚构签到。')
        newer = self.root / 'fictional-newer.sqlite3'
        database(newer, rows + [late, due])
        current = newer.read_bytes()
        wal, shm = indexed_wal([current[i:i + 4096]
                               for i in range(0, len(current), 4096)], stale_tail=True)
        Path(str(path) + '-wal').write_bytes(wal)
        Path(str(path) + '-shm').write_bytes(shm)
        self.now += 2 * 3600
        self.store = Store(self.store.path)
        source = provider()
        consumer = WechatSnapshotConsumer(self.store, source, source.scope,
                                          page_size=1, clock=self.clock)
        result = consumer.poll()
        self.assertEqual((result.processed, result.duplicates), (5, 1))
        self.assertEqual(result.gap_reasons, ('unfinished_snapshot_replaced',))
        events = [json.loads(r['event_json']) for r in self.messages().values()]
        self.assertEqual({e['raw']['local_id'] for e in events}, {1, 2, 3, 4, 5})
        self.assertEqual({e['raw']['local_id'] for e in events if e['raw']['historical_sample']}, {1, 2, 3})
        sink = RecordingSink()
        notifier = DesktopNotifier(self.root, throttle_seconds=0)
        self.assertEqual(notifier.poll_once(sink, now=self.clock()), 'submitted')
        self.assertIn('22:00前', sink.messages[0][0])
        self.assertEqual(notifier.poll_once(sink, now=self.clock()), 'idle')
        with self.store.connection() as db:
            completed = dict(db.execute('SELECT * FROM wechat_shard_cursors').fetchone())
            retained = dict(db.execute('SELECT * FROM wechat_reader_baselines').fetchone())
        self.assertEqual((completed['sort_seq'], completed['local_id'], completed['complete']), (30, 3, 1))
        self.assertEqual(completed['generation'], unfinished['generation'])
        self.assertNotEqual(completed['snapshot_id'], unfinished['snapshot_id'])
        self.assertEqual(retained['initial_snapshot_id'], initial['initial_snapshot_id'])
        self.assertEqual(retained['baseline_time'], baseline)

        consumer.stop()
        source = provider()
        restarted = WechatSnapshotConsumer(Store(self.store.path), source, source.scope,
                                           page_size=1, clock=self.clock)
        restarted_result = restarted.poll()
        self.assertEqual((restarted_result.processed, restarted_result.gap_reasons),
                         (0, ('unfinished_snapshot_replaced',)))
        self.assertEqual(DesktopNotifier(self.root, throttle_seconds=0).poll_once(
            sink, now=self.clock()), 'idle')
        states = {r['id']: r for r in self.store.list_collectors()}
        for identity in (restarted.collector_id, 'wechat_background'):
            self.assertEqual(states[identity]['state'], 'gap')
            self.assertIn('持久覆盖疑点', states[identity]['detail'])


if __name__ == '__main__':
    unittest.main()
