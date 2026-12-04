"""Fictional, decoded snapshots only; no WeChat files, processes or keys."""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import importlib
import importlib.util
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace

from xunhub.service import HubService
from xunhub.store import Store
from xunhub.adapters.wechat_db import normalize_wechat_db


NOW = datetime(2026, 10, 20, 4, tzinfo=timezone.utc)


def decoded(local_id, sort_seq=None, server_id=None, timestamp=None, shard='message_0.db'):
    return dict(shard=shard, local_id=local_id, server_id=server_id or local_id,
                sort_seq=local_id if sort_seq is None else sort_seq,
                create_time=(timestamp or NOW - timedelta(days=1)).timestamp(),
                local_type=1, content='虚构通知：请今晚签到', sender='虚构老师')


class FictionalProvider:
    def __init__(self, module, scope, rows=(), snapshot_id='snapshot-1',
                 generation='generation-1', wal_coverage='committed'):
        self.module, self.scope = module, scope
        self.rows = {'message_0.db': list(rows)}
        self.snapshot_id, self.generation, self.wal_coverage = snapshot_id, generation, wal_coverage
        self.reads = []
        self.cleaned = False
        self.path = None
        self.open_count = 0

    @contextmanager
    def open_snapshot(self, scope):
        self.open_count += 1
        self.cleaned = False
        with tempfile.TemporaryDirectory(prefix='fiction-wechat-snapshot-') as directory:
            self.path = Path(directory)
            (self.path / 'fictional-snapshot.txt').write_text('fictional', encoding='utf-8')
            provider = self

            class Snapshot:
                snapshot_id = provider.snapshot_id
                scope = provider.scope
                shards = tuple(provider.module.WechatShard(name, provider.generation,
                                                           provider.wal_coverage)
                               for name in provider.rows)

                def read_page(self, shard, after, limit):
                    provider.reads.append((self.snapshot_id, shard.name, after))
                    rows = sorted(provider.rows[shard.name],
                                  key=lambda row: (row['sort_seq'], row['local_id']))
                    if after is not None:
                        rows = [row for row in rows
                                if (row['sort_seq'], row['local_id']) >
                                (after.sort_seq, after.local_id)]
                    return rows[:limit]

            try:
                yield Snapshot()
            finally:
                self.cleaned = True


class WechatBackgroundTests(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(importlib.util.find_spec('xunhub.wechat_background'),
                             '微信快照消费内核尚未实现')
        self.module = importlib.import_module('xunhub.wechat_background')
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.store = Store(Path(self.directory.name) / 'hub.sqlite3')
        self.scope = self.module.WechatScope('fiction-account', 'fiction-chat', '虚构班群')

    def reader(self, provider, hub=None, clock=lambda: NOW, page_size=200):
        return self.module.WechatSnapshotConsumer(self.store, provider, self.scope,
                                                  hub=hub, clock=clock, page_size=page_size)

    def raw_events(self):
        import json
        with self.store.connection() as db:
            return [json.loads(row[0]) for row in db.execute('SELECT event_json FROM messages')]

    def collector(self, key='wechat_background'):
        with self.store.connection() as db:
            result = db.execute('SELECT * FROM collectors WHERE id=?', (key,)).fetchone()
        return dict(result) if result else None

    def other_reader(self):
        scope = self.module.WechatScope('fiction-account', 'fiction-other-chat', '另一个虚构班群')
        provider = FictionalProvider(self.module, scope, [decoded(1)])
        return self.module.WechatSnapshotConsumer(self.store, provider, scope, clock=lambda: NOW)

    def test_selected_time_makes_first_poll_new_message_live_and_ingest_guarded(self):
        selected_at = NOW - timedelta(seconds=10)
        target = SimpleNamespace(selected_at=selected_at.timestamp())
        rows = [decoded(1, timestamp=selected_at - timedelta(seconds=1)), decoded(2, timestamp=NOW)]
        provider = FictionalProvider(self.module, self.scope, rows)
        seen = []

        def ingest(event, *, monitor):
            seen.append((event.raw['historical_sample'], monitor))
            if event.original_timestamp <= selected_at:
                return {'ignored': True}
            return {'duplicate': False, 'processing_status': 'done'}

        consumer = self.module.WechatSnapshotConsumer(
            self.store, provider, self.scope, monitor=target, clock=lambda: NOW,
            hub=SimpleNamespace(store=self.store, ingest=ingest))
        self.assertEqual(consumer.poll().processed, 1)
        self.assertEqual(seen, [(True, target), (False, target)])

    def test_stale_monitor_does_not_advance_unchanged_snapshot_past_new_message(self):
        provider = FictionalProvider(self.module, self.scope, [decoded(1, timestamp=NOW)])
        target = SimpleNamespace(selected_at=(NOW - timedelta(seconds=1)).timestamp())
        seen = []

        def ingest(event, *, monitor):
            seen.append(event.message_id)
            if len(seen) == 1:
                return {'ignored': True, 'monitor_changed': True}
            return {'duplicate': False, 'processing_status': 'done'}

        consumer = self.module.WechatSnapshotConsumer(
            self.store, provider, self.scope, monitor=target, clock=lambda: NOW,
            hub=SimpleNamespace(store=self.store, ingest=ingest))
        self.assertFalse(consumer.poll().snapshot_exhausted)
        self.assertEqual(consumer.poll().processed, 1)
        self.assertEqual(len(seen), 2)

    def test_201_equal_sort_sequences_are_all_saved_and_snapshot_is_cleaned(self):
        provider = FictionalProvider(self.module, self.scope,
                                     [decoded(i, sort_seq=7) for i in range(1, 202)])
        result = self.reader(provider).poll()
        self.assertEqual(self.store.message_count(), 201)
        self.assertEqual(result.processed, 201)
        self.assertTrue(result.snapshot_exhausted)
        self.assertTrue(provider.cleaned)
        self.assertFalse(provider.path.exists())
        self.assertTrue(all(event['raw']['historical_sample'] for event in self.raw_events()))
        self.assertEqual(self.store.eligible_reminders(), [])

    def test_cross_shard_equal_local_ids_with_no_server_id_do_not_collide(self):
        first = decoded(1)
        second = decoded(1, shard='message_1.db')
        first['server_id'] = second['server_id'] = 0
        provider = FictionalProvider(self.module, self.scope, [first])
        provider.rows['message_1.db'] = [second]
        self.reader(provider).poll()
        self.assertEqual(self.store.message_count(), 2)

    def test_same_server_message_in_two_shards_is_not_duplicated(self):
        provider = FictionalProvider(self.module, self.scope, [decoded(1, server_id=777)])
        provider.rows['message_1.db'] = [decoded(9, server_id=777, shard='message_1.db')]
        self.reader(provider).poll()
        self.assertEqual(self.store.message_count(), 1)

    def test_new_snapshot_rescans_from_start_and_catches_lower_sequence_late_row(self):
        provider = FictionalProvider(self.module, self.scope, [decoded(50, sort_seq=500)])
        reader = self.reader(provider)
        reader.poll()
        provider.snapshot_id = 'snapshot-2'
        provider.rows['message_0.db'].append(decoded(51, sort_seq=5))
        result = reader.poll()
        self.assertEqual(self.store.message_count(), 2)
        self.assertEqual(result.processed, 2)
        self.assertIsNone([read for read in provider.reads if read[0] == 'snapshot-2'][0][2])

    def test_empty_snapshot_establishes_persistent_baseline_and_old_rows_stay_history(self):
        provider = FictionalProvider(self.module, self.scope)
        self.reader(provider).poll()
        provider.snapshot_id = 'snapshot-2'
        provider.rows['message_0.db'] = [decoded(1, timestamp=NOW - timedelta(seconds=1)),
                                        decoded(2, timestamp=NOW + timedelta(seconds=1))]
        # A new consumer proves the baseline survived process re-creation.
        self.reader(provider, clock=lambda: NOW + timedelta(hours=1)).poll()
        flags = {event['raw']['local_id']: event['raw']['historical_sample']
                 for event in self.raw_events()}
        self.assertEqual(flags, {1: True, 2: False})

    def test_verified_text_and_visible_mini_program_survive_consumer_to_reminder(self):
        provider = FictionalProvider(self.module, self.scope)
        reader = self.reader(provider)
        reader.poll()
        text = decoded(1, timestamp=NOW + timedelta(seconds=1))
        text['decoded'] = True
        card = decoded(2, timestamp=NOW + timedelta(seconds=2))
        card.update(decoded=True, local_type=49,
                    content='<msg><appmsg><title>课堂打卡</title><type>33</type></appmsg></msg>')
        provider.rows['message_0.db'] = [text, card]
        provider.snapshot_id = 'with-current-notices'
        self.reader(provider, clock=lambda: NOW + timedelta(minutes=1)).poll()
        events = self.raw_events()
        self.assertEqual([event['completeness'] for event in events], ['full', 'partial'])
        self.assertTrue(all(event['raw']['decoded'] is True for event in events))
        self.assertFalse(any(event['raw']['historical_sample'] for event in events))
        self.assertEqual(len(self.store.eligible_reminders(NOW + timedelta(minutes=1))), 2)

    def test_first_snapshot_is_history_even_if_source_clock_is_ahead(self):
        provider = FictionalProvider(self.module, self.scope,
                                     [decoded(1, timestamp=NOW + timedelta(seconds=1))])
        self.reader(provider).poll()
        self.assertTrue(self.raw_events()[0]['raw']['historical_sample'])

    def test_same_completed_snapshot_is_skipped_after_restart(self):
        provider = FictionalProvider(self.module, self.scope, [decoded(1)])
        self.reader(provider).poll()
        read_count = len(provider.reads)
        self.reader(provider).poll()
        self.assertEqual(len(provider.reads), read_count)
        with self.store.connection() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM observations').fetchone()[0], 1)

    def test_raw_save_failure_does_not_advance_failed_row_and_resume_replays_it(self):
        provider = FictionalProvider(self.module, self.scope, [decoded(1), decoded(2), decoded(3)])
        original = self.store.save_event

        def fail_second(event):
            if event.raw['local_id'] == 2:
                raise OSError('fictional storage failure')
            return original(event)

        self.store.save_event = fail_second
        with self.assertRaises(OSError):
            self.reader(provider, page_size=2).poll()
        self.assertTrue(provider.cleaned)
        self.assertFalse(provider.path.exists())
        self.assertEqual(self.store.message_count(), 1)
        self.store.save_event = original
        provider.reads.clear()
        self.reader(provider, page_size=2).poll()
        self.assertEqual(self.store.message_count(), 3)
        self.assertEqual(provider.reads[0][2], self.module.WechatCursor(1, 1))

    def test_analysis_failure_advances_raw_cursor_and_can_be_retried(self):
        provider = FictionalProvider(self.module, self.scope, [decoded(1)])

        def broken_analyzer(event):
            raise RuntimeError('fictional analysis failure')

        result = self.reader(provider, hub=HubService(self.store, analyzer=broken_analyzer)).poll()
        self.assertEqual(result.analysis_failed, 1)
        self.assertTrue(result.snapshot_exhausted)
        self.assertEqual(self.store.message_count(), 1)
        self.assertEqual(HubService(self.store).retry_failed(), 1)

    def test_generation_change_is_sticky_and_new_snapshot_starts_at_beginning(self):
        provider = FictionalProvider(self.module, self.scope, [decoded(7)])
        reader = self.reader(provider)
        reader.poll()
        provider.generation = 'generation-2'
        provider.snapshot_id = 'snapshot-2'
        provider.rows['message_0.db'] = [decoded(1, server_id=888)]
        result = reader.poll()
        self.assertIn('shard_generation_changed', result.gap_reasons)
        self.assertEqual(self.store.message_count(), 2)
        provider.snapshot_id = 'snapshot-3'
        self.assertIn('shard_generation_changed', self.reader(provider).poll().gap_reasons)

    def test_unknown_wal_remains_unknown_after_a_later_committed_snapshot(self):
        provider = FictionalProvider(self.module, self.scope, [decoded(1)], wal_coverage='main_only')
        result = self.reader(provider).poll()
        self.assertIn('wal_coverage_unknown', result.gap_reasons)
        self.assertEqual(result.coverage, 'unknown')
        provider.wal_coverage = 'committed'
        provider.snapshot_id = 'snapshot-2'
        self.assertIn('wal_coverage_unknown', self.reader(provider).poll().gap_reasons)

    def test_incomplete_old_snapshot_replaced_by_new_one_marks_gap_and_rescans(self):
        provider = FictionalProvider(self.module, self.scope, [decoded(1), decoded(2)])
        original = self.store.save_event

        def fail_second(event):
            if event.raw['local_id'] == 2:
                raise OSError('fictional storage failure')
            return original(event)

        self.store.save_event = fail_second
        with self.assertRaises(OSError):
            self.reader(provider).poll()
        self.store.save_event = original
        provider.snapshot_id = 'snapshot-2'
        provider.rows['message_0.db'].append(decoded(3, sort_seq=0))
        result = self.reader(provider).poll()
        self.assertEqual(self.store.message_count(), 3)
        self.assertIn('unfinished_snapshot_replaced', result.gap_reasons)

    def test_wrong_scope_fails_before_rows_or_baseline_and_still_cleans_up(self):
        other = self.module.WechatScope('other-account', 'fiction-chat', '虚构班群')
        provider = FictionalProvider(self.module, other, [decoded(1)])
        with self.assertRaises(self.module.SnapshotValidationError):
            self.reader(provider).poll()
        self.assertEqual(self.store.message_count(), 0)
        self.assertEqual(provider.reads, [])
        self.assertTrue(provider.cleaned)
        self.assertFalse(provider.path.exists())
        with self.store.connection() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM wechat_reader_baselines').fetchone()[0], 0)

    def test_shard_path_or_duplicate_shard_is_rejected_before_any_rows(self):
        for names in (['../message_0.db'], ['message_0.db', 'message_0.db']):
            with self.subTest(names=names):
                provider = FictionalProvider(self.module, self.scope)
                shard = self.module.WechatShard(names[0], 'generation-1', 'committed')
                snapshot = type('Snapshot', (), dict(scope=self.scope, snapshot_id='snapshot-1',
                                                     shards=tuple(shard for _ in names)))()

                @contextmanager
                def open_snapshot(scope):
                    yield snapshot

                provider.open_snapshot = open_snapshot
                with self.assertRaises(self.module.SnapshotValidationError):
                    self.reader(provider).poll()
        self.assertEqual(self.store.message_count(), 0)

    def test_provider_cannot_mix_a_row_from_another_shard(self):
        provider = FictionalProvider(self.module, self.scope, [decoded(1, shard='message_9.db')])
        with self.assertRaises(self.module.SnapshotValidationError):
            self.reader(provider).poll()
        self.assertEqual(self.store.message_count(), 0)
        self.assertTrue(provider.cleaned)

    def test_repeated_cursor_or_unsorted_page_is_rejected_instead_of_looping(self):
        provider = FictionalProvider(self.module, self.scope, [decoded(1), decoded(1)])
        with self.assertRaises(self.module.SnapshotValidationError):
            self.reader(provider).poll()
        self.assertEqual(self.store.message_count(), 0)
        self.assertTrue(provider.cleaned)

    def test_disappeared_shard_is_a_sticky_gap(self):
        provider = FictionalProvider(self.module, self.scope, [decoded(1)])
        reader = self.reader(provider)
        reader.poll()
        provider.snapshot_id = 'snapshot-2'
        provider.rows = {}
        result = reader.poll()
        self.assertIn('shard_disappeared', result.gap_reasons)
        self.assertEqual(result.coverage, 'unknown')

    def test_reused_fallback_local_id_in_a_new_generation_retains_both_messages(self):
        first = decoded(1)
        first['server_id'] = 0
        provider = FictionalProvider(self.module, self.scope, [first])
        reader = self.reader(provider)
        reader.poll()
        second = decoded(1)
        second['server_id'] = 0
        second['content'] = '虚构的下一代不同通知'
        provider.rows['message_0.db'] = [second]
        provider.snapshot_id, provider.generation = 'snapshot-2', 'generation-2'
        reader.poll()
        self.assertEqual(self.store.message_count(), 2)
        self.assertEqual({event['content'] for event in self.raw_events()},
                         {first['content'], second['content']})

    def test_page_read_failure_cleans_snapshot_and_reports_disconnected_unknown(self):
        provider = FictionalProvider(self.module, self.scope, [decoded(1)])
        open_original = provider.open_snapshot

        @contextmanager
        def broken_page(scope):
            with open_original(scope) as snapshot:
                def fail_read(*args):
                    raise OSError('fictional private error must not be logged')
                snapshot.read_page = fail_read
                yield snapshot

        provider.open_snapshot = broken_page
        with self.assertRaises(OSError):
            self.reader(provider).poll()
        self.assertTrue(provider.cleaned)
        self.assertFalse(provider.path.exists())
        with self.store.connection() as db:
            state = dict(db.execute('SELECT * FROM collectors WHERE id=?',
                                    ('wechat_background',)).fetchone())
        self.assertEqual(state['state'], 'disconnected')
        self.assertIn('覆盖未知', state['detail'])
        self.assertNotIn('private error', state['detail'])

    def test_invalid_clock_or_selection_does_not_open_provider(self):
        provider = FictionalProvider(self.module, self.scope)
        with self.assertRaises(ValueError):
            self.reader(provider, clock=lambda: datetime(2026, 10, 20)).poll()
        self.assertEqual(provider.open_count, 0)
        for scope in (self.module.WechatScope('', 'fiction-chat', '虚构班群'),
                      self.module.WechatScope('fiction-account', 'fiction-chat\nother', '虚构班群')):
            with self.subTest(scope=scope), self.assertRaises(self.module.SnapshotValidationError):
                self.module.WechatSnapshotConsumer(self.store, provider, scope)

    def test_stop_reports_only_unknown_coverage(self):
        self.reader(FictionalProvider(self.module, self.scope)).stop()
        with self.store.connection() as db:
            state = dict(db.execute('SELECT * FROM collectors WHERE id=?',
                                    ('wechat_background',)).fetchone())
        self.assertEqual(state['state'], 'stopped')
        self.assertIn('覆盖未知', state['detail'])

    def test_hub_bound_to_a_different_store_is_rejected_before_any_cursor(self):
        other = Store(Path(self.directory.name) / 'other.sqlite3')
        provider = FictionalProvider(self.module, self.scope, [decoded(1)])
        with self.assertRaises(ValueError):
            self.reader(provider, hub=HubService(other))
        self.assertEqual(provider.open_count, 0)

    def test_other_scope_success_cannot_cover_a_gap_in_platform_summary(self):
        first = self.reader(FictionalProvider(self.module, self.scope, [decoded(1)],
                                             wal_coverage='main_only'))
        first.poll()
        second = self.other_reader()
        second.poll()
        self.assertEqual(self.collector()['state'], 'gap')
        self.assertEqual(self.collector(first.collector_id)['state'], 'gap')
        self.assertEqual(self.collector(second.collector_id)['state'], 'receiving')
        self.assertIn('持久覆盖疑点', self.collector()['detail'])

    def test_other_scope_success_cannot_cover_a_disconnection(self):
        first = self.reader(FictionalProvider(self.module, self.scope,
                                             [decoded(1, shard='message_9.db')]))
        with self.assertRaises(self.module.SnapshotValidationError):
            first.poll()
        second = self.other_reader()
        second.poll()
        self.assertEqual(self.collector()['state'], 'disconnected')
        self.assertEqual(self.collector(first.collector_id)['state'], 'disconnected')
        self.assertEqual(self.collector(second.collector_id)['state'], 'receiving')

    def test_scope_collector_id_uses_the_same_unicode_hash_as_source_id(self):
        scope = self.module.WechatScope(' 虚构账号 ', ' 虚构会话 ', '虚构班群')
        provider = FictionalProvider(self.module, scope)
        reader = self.module.WechatSnapshotConsumer(self.store, provider, scope)
        event = normalize_wechat_db(decoded(1), scope.account_id, scope.chat_id, scope.source_name)
        expected = 'wechat-background:' + event.source_id.removeprefix('wechat-db:')
        self.assertEqual(getattr(reader, 'collector_id', None), expected)

    def test_partial_stop_does_not_change_other_scope_and_all_stopped_is_stopped(self):
        first = self.reader(FictionalProvider(self.module, self.scope, [decoded(1)]))
        second = self.other_reader()
        first.poll()
        second.poll()
        first.stop()
        self.assertEqual(self.collector(first.collector_id)['state'], 'stopped')
        self.assertEqual(self.collector(second.collector_id)['state'], 'receiving')
        self.assertEqual(self.collector()['state'], 'gap')
        second.stop()
        self.assertEqual(self.collector()['state'], 'stopped')
        self.assertIn('覆盖未知', self.collector()['detail'])

    def test_stopping_after_restart_keeps_the_scopes_persistent_gap_detail(self):
        provider = FictionalProvider(self.module, self.scope, [decoded(1)], wal_coverage='main_only')
        self.reader(provider).poll()
        restarted = self.reader(provider)
        restarted.stop()
        self.assertEqual(self.collector()['state'], 'stopped')
        self.assertIn('持久覆盖疑点', self.collector(restarted.collector_id)['detail'])
        self.assertIn('持久覆盖疑点', self.collector()['detail'])

    def test_stale_scope_cannot_be_refreshed_by_another_scopes_success(self):
        first = self.reader(FictionalProvider(self.module, self.scope, [decoded(1)]))
        first.poll()
        with self.store.connection() as db:
            db.execute('UPDATE collectors SET updated_at=? WHERE id=?',
                       ('2000-01-01T00:00:00+00:00', first.collector_id))
        second = self.other_reader()
        second.poll()
        self.assertEqual(self.collector()['state'], 'unknown')
        self.assertIn('未知1', self.collector()['detail'])
        self.assertIn('接收中1', self.collector()['detail'])
        # Summarizing freshness must not rewrite the original scope evidence.
        self.assertEqual(self.collector(first.collector_id)['state'], 'receiving')
        self.assertEqual(self.collector(first.collector_id)['updated_at'],
                         '2000-01-01T00:00:00+00:00')

    def test_all_stale_active_states_and_invalid_timestamps_are_unknown_in_summary(self):
        first = self.reader(FictionalProvider(self.module, self.scope, [decoded(1)]))
        first.poll()
        second = self.other_reader()
        for state in ('starting', 'connecting', 'receiving', 'recovering', 'gap'):
            for timestamp in ('2000-01-01T00:00:00+00:00', 'malformed'):
                with self.subTest(state=state, timestamp=timestamp):
                    with self.store.connection() as db:
                        db.execute('UPDATE collectors SET state=?,updated_at=? WHERE id=?',
                                   (state, timestamp, first.collector_id))
                    second.poll()
                    self.assertEqual(self.collector()['state'], 'unknown')
                    self.assertIn('未知1', self.collector()['detail'])
                    self.assertEqual(self.collector(first.collector_id)['state'], state)

    def test_unknown_scope_does_not_hide_a_disconnected_scope(self):
        first = self.reader(FictionalProvider(self.module, self.scope,
                                             [decoded(1, shard='message_9.db')]))
        with self.assertRaises(self.module.SnapshotValidationError):
            first.poll()
        self.store.collector_state('wechat-background:fictional-stale-scope', 'receiving', '虚构状态')
        with self.store.connection() as db:
            db.execute('UPDATE collectors SET updated_at=? WHERE id=?',
                       ('2000-01-01T00:00:00+00:00', 'wechat-background:fictional-stale-scope'))
        self.other_reader().poll()
        self.assertEqual(self.collector()['state'], 'disconnected')
        self.assertIn('未知1', self.collector()['detail'])


if __name__ == '__main__':
    unittest.main()
