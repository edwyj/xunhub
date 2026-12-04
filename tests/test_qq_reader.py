"""Fictional rows with real Store, Hub and normalizer; no client is opened."""
import json
import os
from datetime import datetime, timezone
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from xunhub.config import Settings
from xunhub.qq_provider import ProviderError, ScopeReadFailure
from xunhub.qq_reader import QQReader, main, run_reader
from xunhub.store import Store


def varint(value):
    result = bytearray()
    while value > 127:
        result.append((value & 127)|128)
        value >>= 7
    return bytes(result)+bytes([value])


def text_body(text):
    raw = text.encode()
    segment = varint(45002 << 3)+b'\x01'+varint((45101 << 3)|2)+varint(len(raw))+raw
    return varint((40800 << 3)|2)+varint(len(segment))+segment


def message(identity, timestamp, group='9001'):
    return dict(message_id=str(identity), sequence=identity, group_id=group, sender_id='20001',
                sender_name='虚构人', timestamp=timestamp, msg_type=2,
                body=text_body('通知：现在请签到'), reply_to_id=None)


class Provider:
    def __init__(self, rows=()):
        self.rows = list(rows)
        self.calls = []
        self.failure = None
        self.before_read = None

    def read(self, since=None, *, fallback_since=None):
        self.calls.append(since)
        if self.before_read:
            self.before_read()
        if self.failure:
            raise self.failure
        result = {}
        for group in ('9001','9002'):
            rows = sorted((r for r in self.rows if r['group_id']==group),
                          key=lambda r:(r['timestamp'],int(r['message_id'])))
            result[group] = tuple(rows[-20:] if since is None else
                                  (r for r in rows if r['timestamp'] >= since[group]))
        return result


class QQReaderTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.store = Store(self.root/'hub.sqlite3')
        self.settings = Settings(qq_account_id='10001', qq_groups={'9001':'虚构群','9002':'另一个虚构群'},
            qq_database=dict(enabled=True,account_dir=str(self.root/'10001')))
        self.now = 1000
        self.provider = Provider()

    def reader(self):
        return QQReader(self.store,self.settings,self.provider,clock=lambda:self.now)

    def state(self, group='9001'):
        return self.store.qq_database_checkpoint('10001',group)

    def stored(self):
        with self.store.connection() as db:
            return [json.loads(r[0]) for r in db.execute('SELECT event_json FROM messages ORDER BY rowid')]

    def test_first_baseline_commits_before_read_including_empty_groups(self):
        self.provider.rows = [message(1,1001)]
        self.provider.before_read = lambda: self.assertEqual(self.state('9002')['baseline_time'],1000)
        result = self.reader().poll()
        self.assertEqual(result['processed'],1)
        self.assertTrue(self.stored()[0]['raw']['historical_sample'])
        self.assertEqual(self.state()['last_time'],1000)
        self.assertEqual(self.state('9002')['last_time'],1000)

    def test_failed_initial_read_restarts_with_recent_history_sample_not_empty_increment(self):
        self.provider.failure = OSError('client unavailable')
        with self.assertRaises(OSError):
            self.reader().poll()
        self.assertEqual(self.state()['baseline_time'],1000)
        self.provider.failure = None
        self.provider.rows = [message(1,900)]
        self.now = 1100
        self.assertEqual(self.reader().poll()['processed'],1)
        self.assertTrue(self.stored()[0]['raw']['historical_sample'])
        self.assertIsNone(self.provider.calls[-1])

    def test_after_initial_sample_native_new_text_can_remind_and_duplicates_replay_safely(self):
        self.provider.rows = [message(1,999)]
        reader = self.reader()
        reader.poll()
        self.now = 1010
        self.provider.rows += [message(2,1005)]
        self.assertEqual(reader.poll()['processed'],1)
        self.assertFalse(self.stored()[1]['raw'].get('historical_sample',False))
        self.assertEqual(self.state()['last_time'],1005)
        self.assertEqual(reader.poll()['processed'],0)
        self.assertEqual(self.store.message_count(),2)

    def test_same_second_more_than_two_hundred_rows_and_restart_do_not_drop_ids(self):
        reader = self.reader()
        reader.poll()
        self.now = 1010
        self.provider.rows = [message(i,1005) for i in range(1,241)]
        self.assertEqual(reader.poll()['processed'],240)
        reopened = self.reader()
        self.assertEqual(reopened.poll()['processed'],0)
        self.assertEqual(self.store.message_count(),240)
        self.assertEqual(self.state()['last_id'],'240')

    def test_raw_persistence_failure_does_not_advance_checkpoint_and_replay_is_idempotent(self):
        reader = self.reader()
        reader.poll()
        before = self.state()
        self.now = 1010
        self.provider.rows = [message(1,1005),message(2,1006)]
        save = self.store.save_event

        def fail_second(event):
            if event.message_id == 'nt:2':
                raise OSError('private-path-and-body-not-for-log')
            return save(event)

        with patch.object(self.store,'save_event',side_effect=fail_second), self.assertRaises(OSError):
            reader.poll()
        self.assertEqual(self.state(),before)
        self.assertEqual(self.store.message_count(),1)
        self.assertEqual(reader.poll()['processed'],1)
        self.assertEqual(self.store.message_count(),2)
        self.assertEqual(self.state()['last_time'],1006)

    def test_future_record_is_kept_without_poisoning_legal_cursor(self):
        reader = self.reader()
        reader.poll()
        self.now = 1010
        self.provider.rows = [message(1,999999),message(2,1006)]
        reader.poll()
        self.assertEqual(self.store.message_count(),2)
        self.assertEqual(self.state()['last_time'],1006)
        self.provider.rows += [message(3,1007)]
        self.assertEqual(reader.poll()['processed'],1)

    def test_message_arriving_during_snapshot_uses_trusted_clock_after_read(self):
        reader = self.reader()
        reader.poll()
        self.now = 1010
        self.provider.rows = [message(1,1015)]
        self.provider.before_read = lambda:setattr(self,'now',1020)
        reader.poll()
        self.assertEqual(self.state()['last_time'],1015)
        self.assertFalse(self.stored()[0]['raw'].get('historical_sample',False))

    def test_late_record_after_baseline_is_found_by_sixty_second_reconciliation(self):
        reader = self.reader()
        reader.poll()
        self.now = 1400
        self.provider.rows = [message(1,1395)]
        reader.poll()
        self.now = 1410
        self.provider.rows += [message(2,1100)]
        self.assertEqual(reader.poll()['processed'],0)
        self.now = 1461
        self.assertEqual(reader.poll()['processed'],1)
        late = next(r for r in self.stored() if r['message_id']=='nt:2')
        self.assertFalse(late['raw'].get('historical_sample',False))
        self.assertEqual(self.state()['last_time'],1395)
        self.assertEqual(self.provider.calls[-1],{'9001':1000,'9002':1000})

    def test_restart_reconciliation_includes_late_id_and_baseline_rows_stay_history(self):
        reader = self.reader()
        reader.poll()
        self.now = 1400
        self.provider.rows = [message(1,1395)]
        reader.poll()
        self.now = 1410
        self.provider.rows += [message(2,1100),message(3,1000)]
        self.provider.before_read = lambda: self.assertEqual(
            next(row['state'] for row in self.store.list_collectors() if row['id'] == 'qq_database'),
            'catching_up')
        self.assertEqual(self.reader().poll()['processed'],2)
        bodies = {r['message_id']:r for r in self.stored()}
        self.assertFalse(bodies['nt:2']['raw'].get('historical_sample',False))
        self.assertTrue(bodies['nt:3']['raw']['historical_sample'])

    def test_read_failure_records_disconnected_and_gap_survives_success(self):
        reader = self.reader()
        reader.poll()
        positions = {group: self.state(group) for group in ('9001','9002')}
        self.provider.failure = ProviderError('selected_rows_overflow')
        before = datetime.now(timezone.utc)
        with self.assertRaises(ProviderError) as caught:
            reader.poll()
        self.assertIs(caught.exception, self.provider.failure)
        after = datetime.now(timezone.utc)
        for group, previous in positions.items():
            state = self.state(group)
            failure = state.pop('last_read_failure', None)
            self.assertIsInstance(failure, dict)
            self.assertEqual(state, {**previous, 'gap': True})
            self.assertEqual(set(failure), {'code','observed_at'})
            self.assertEqual(failure['code'], 'selected_rows_overflow')
            observed = datetime.fromisoformat(failure['observed_at'])
            self.assertEqual(observed.tzinfo, timezone.utc)
            self.assertLessEqual(before, observed)
            self.assertLessEqual(observed, after)
        retained = self.state()['last_read_failure']
        self.assertEqual(next(r for r in self.store.list_collectors() if r['id']=='qq_database')['state'],
                         'disconnected')
        self.provider.failure = None
        self.now = 1100
        self.store = Store(self.store.path)
        restarted = self.reader()
        backfill_states = []
        self.provider.before_read = lambda: backfill_states.append(
            next(row['state'] for row in self.store.list_collectors() if row['id'] == 'qq_database'))
        restarted.poll()
        self.assertEqual(backfill_states, ['catching_up_with_gap'])
        self.now += 61
        restarted.poll()
        self.assertEqual(backfill_states, ['catching_up_with_gap', 'gap'])
        for group, previous in positions.items():
            state = self.state(group)
            self.assertTrue(state['gap'])
            self.assertEqual(state['last_read_failure'], retained)
            self.assertEqual((state['baseline_time'], state['last_time'], state['last_id']),
                             (previous['baseline_time'], previous['last_time'], previous['last_id']))
        self.assertEqual(next(r for r in self.store.list_collectors() if r['id']=='qq_database')['state'],'gap')

    def test_unknown_read_failure_keeps_only_generic_code_and_utc_time(self):
        class UnprintableError(Exception):
            def __str__(self):
                raise AssertionError('private failure text must not be inspected')

        private_type = type('fictional_private_key_path', (RuntimeError,), {})
        for error in (ProviderError('fictional-private-path-message-and-key'),
                      ValueError('selected_rows_overflow'), private_type('fictional-secret'),
                      UnprintableError()):
            self.provider.failure = error
            before = datetime.now(timezone.utc)
            with self.subTest(error_type=type(error).__name__):
                with self.assertRaises(Exception) as caught:
                    self.reader().poll()
                self.assertIs(caught.exception, error)
                failure = self.state().get('last_read_failure')
                self.assertIsInstance(failure, dict)
                self.assertEqual(set(failure), {'code','observed_at'})
                self.assertEqual(failure['code'], 'read_failed')
                observed = datetime.fromisoformat(failure['observed_at'])
                self.assertEqual(observed.tzinfo, timezone.utc)
                self.assertLessEqual(before, observed)
                self.assertLessEqual(observed, datetime.now(timezone.utc))

    def test_diagnostic_storage_failures_never_replace_the_original_read_failure(self):
        reader = self.reader()
        reader.poll()
        positions = {group: self.state(group) for group in ('9001','9002')}
        original = ProviderError('database_page_authentication_failed')
        self.provider.failure = original
        with patch.object(self.store, 'save_qq_database_checkpoint',
                          side_effect=OSError('fictional diagnostic storage failure')), \
                patch.object(self.store, 'collector_state',
                             side_effect=RuntimeError('fictional status storage failure')):
            with self.assertRaises(Exception) as caught:
                reader.poll()
        self.assertIs(caught.exception, original)
        self.assertEqual({group: self.state(group) for group in positions}, positions)

    def test_analysis_failure_retains_committed_raw_and_allows_safe_checkpoint(self):
        reader = self.reader()
        reader.poll()
        self.now = 1010
        self.provider.rows = [message(1,1006)]
        with patch.object(reader.hub,'analyzer',side_effect=ValueError('private text')):
            result = reader.poll()
        self.assertEqual(result['analysis_failed'],1)
        self.assertEqual(self.store.message_count(),1)
        self.assertEqual(self.state()['last_time'],1006)

    def test_cli_stop_precedes_settings_read_and_errors_do_not_echo_private_exception(self):
        stop = self.root/'stop'
        stop.touch()
        with patch('xunhub.qq_reader.Settings.load',side_effect=AssertionError('must not load')):
            self.assertEqual(main(['--config',str(self.root/'none'),'--data-dir',str(self.root),
                                   '--stop-file',str(stop)]),0)
        stop.unlink()
        with patch('xunhub.qq_reader.Settings.load',side_effect=ValueError('private-secret-123')), \
                patch('sys.stderr') as errors:
            self.assertEqual(main(['--config',str(self.root/'none'),'--data-dir',str(self.root),
                                   '--stop-file',str(stop)]),1)
        self.assertNotIn('private-secret-123',''.join(str(c) for c in errors.write.call_args_list))

    def test_runner_retries_disconnected_without_echoing_and_heartbeats_within_ten_seconds(self):
        self.provider.failure = OSError('private-key-path')
        self.settings.qq_database.poll_seconds = 25
        stop = self.root/'stop'
        waits,states,emitted = [],[],[]

        def wait(path,seconds):
            waits.append(seconds)
            states.append(next(r for r in self.store.list_collectors() if r['id']=='qq_database')['state'])
            if len(waits)==1:
                self.provider.failure = None
            if len(waits)==4:
                path.touch()
                return True
            return False

        result = run_reader(self.settings,self.root,stop,
            _provider_factory=lambda *args:self.provider,_store_factory=lambda path:self.store,
            _reader_factory=lambda *args:self.reader(),_waiter=wait,_emit=emitted.append)
        self.assertEqual(result['failures'],1)
        self.assertEqual(waits,[2,10,10,5])
        self.assertEqual(states[0],'disconnected')
        self.assertNotIn('private-key-path',repr(emitted))
        self.assertTrue(all(value<=10 for value in waits))

    def test_runner_rejects_output_junction_into_account_before_creating_store(self):
        account = self.root/'10001'
        account.mkdir()
        alias = self.root/'output-alias'
        if os.name=='nt':
            import _winapi
            _winapi.CreateJunction(str(account),str(alias))
        else:
            alias.symlink_to(account,target_is_directory=True)
        for data_dir,stop_file in ((alias,self.root/'stop'),(self.root/'safe-output',alias/'stop')):
            with self.subTest(data_dir=data_dir,stop_file=stop_file):
                with self.assertRaisesRegex(ValueError,'^qq_database_output_path_invalid$'):
                    run_reader(self.settings,data_dir,stop_file,once=True,
                        _provider_factory=lambda *args:self.provider,_emit=lambda value:None)
        self.assertFalse((account/'xunhub.sqlite3').exists())
        self.assertFalse((self.root/'safe-output'/'xunhub.sqlite3').exists())

    def test_restart_recovers_records_older_than_a_day_since_last_successful_read(self):
        baseline = self.now
        reader = self.reader()
        reader.poll()
        self.now += 3600
        reader.poll()
        last_success = self.now
        self.now += 2 * 86400
        self.provider.rows = [message(1, last_success + 1)]
        self.assertEqual(self.reader().poll()['processed'], 1)
        self.assertFalse(self.state()['gap'])
        self.assertFalse(self.stored()[0]['raw']['historical_sample'])
        self.assertEqual(self.state()['baseline_time'], baseline)
        self.assertEqual(self.reader().poll()['processed'], 0)

    def test_quiet_group_with_successful_reads_does_not_create_a_gap(self):
        reader = self.reader()
        reader.poll()
        self.now += 23 * 3600
        reader.poll()
        self.now += 2 * 3600
        reader.poll()
        self.assertFalse(self.state()['gap'])

    def test_delayed_sync_uses_the_persisted_recovery_window_until_it_expires(self):
        baseline = self.now
        self.reader().poll()
        self.now += 2 * 86400
        restart = self.now
        reader = self.reader()
        self.assertEqual(reader.poll()['processed'], 0)

        self.now += 61
        self.provider.rows = [message(1, baseline + 1)]
        self.assertEqual(reader.poll()['processed'], 1)
        self.now += 61
        self.provider.rows.append(message(2, baseline + 2))
        self.assertEqual(self.reader().poll()['processed'], 1)

        self.now = restart + 601
        self.provider.rows.append(message(3, baseline + 3))
        self.assertEqual(self.reader().poll()['processed'], 0)

    def test_week_window_remains_bounded_after_a_successful_empty_restart(self):
        baseline = self.now
        self.reader().poll()
        self.now += 8 * 86400
        self.provider.rows = [message(1, baseline + 1)]
        reader = self.reader()
        self.assertEqual(reader.poll()['processed'], 0)
        self.assertEqual(self.provider.calls[-1]['9001'], self.now - 7 * 86400)
        self.assertTrue(self.state()['gap'])
        self.now += 5
        self.assertEqual(reader.poll()['processed'], 0)
        self.assertGreaterEqual(self.provider.calls[-1]['9001'], self.now - 86400)
        self.assertTrue(self.state()['gap'])

    def test_new_private_target_ingests_only_messages_after_selection_on_first_poll(self):
        target = SimpleNamespace(kind='direct', target_id='9001', name='虚构私聊',
                                 selected_at=970.5, revision=1)
        registry = SimpleNamespace(active=lambda platform, account: (target,),
                                   discover=lambda *args: None)
        raw = message(2, 971)
        raw['peer_id'] = raw.pop('group_id')

        class SelectedProvider:
            def set_targets(self, groups, people):
                self.targets = groups, people

            def read(self, since=None, *, discover=None):
                self.since = since
                return {'direct:9001': (raw,)}

        provider = SelectedProvider()
        reader = QQReader(self.store, self.settings, provider, clock=lambda: self.now, registry=registry)
        saved = []

        def ingest(event, *, monitor):
            saved.append((event, monitor))
            return {'duplicate': False, 'processing_status': 'processed'}

        with patch.object(reader.hub, 'ingest', side_effect=ingest):
            self.assertEqual(reader.poll()['processed'], 1)

        self.assertEqual(provider.targets, ({}, {'9001': '虚构私聊'}))
        self.assertEqual(provider.since, {'direct:9001': 971})
        event, monitor = saved[0]
        self.assertIs(monitor, target)
        self.assertEqual(event.source_id, 'qq:direct:10001:9001')
        self.assertFalse(event.raw['historical_sample'])
        self.assertEqual(self.state('direct:9001')['last_time'], 971)

    def test_racing_disable_reenable_leaves_cursor_and_reads_new_window_next_poll(self):
        class SwitchingProvider:
            def __init__(self):
                self.calls = []

            def set_targets(self, groups, people):
                pass

            def read(self, since=None, *, discover=None):
                self.calls.append(since)
                if discover:
                    discover(())
                return {'9001': (message(1, 986), message(2, 996))}

        selection = SimpleNamespace(kind='group', target_id='9001', name='虚构群',
                                    selected_at=980.5, revision=1)
        registry = SimpleNamespace(active=lambda platform, account: (selection,),
                                   discover=lambda *args: None)
        provider = SwitchingProvider()
        reader = QQReader(self.store, self.settings, provider, clock=lambda: self.now, registry=registry)
        rejected = dict(ignored=True, duplicate=True, monitor_changed=True)
        with patch.object(reader.hub, 'ingest', return_value=rejected):
            self.assertEqual(reader.poll()['processed'], 0)
        self.assertEqual(self.state()['last_time'], 980)

        selection = SimpleNamespace(kind='group', target_id='9001', name='虚构群',
                                    selected_at=990.5, revision=3)
        result = dict(duplicate=False, processing_status='done')
        with patch.object(reader.hub, 'ingest', return_value=result) as ingest:
            self.assertEqual(reader.poll()['processed'], 1)
        self.assertEqual(provider.calls, [{'9001': 981}, {'9001': 991}])
        self.assertEqual(ingest.call_args.args[0].message_id, 'nt:2')
        self.assertEqual(self.state()['last_time'], 996)

    def test_mixed_scope_failure_is_visible_without_stopping_other_targets(self):
        group = SimpleNamespace(kind='group', target_id='9001', name='虚构群',
                                selected_at=None, revision=0)
        direct = SimpleNamespace(kind='direct', target_id='9001', name='虚构私聊',
                                 selected_at=980.5, revision=1)
        registry = SimpleNamespace(active=lambda *args: (group, direct), discover=lambda *args: None)
        provider = SimpleNamespace(set_targets=lambda *args: None, read=lambda *args, **kwargs: {
            '9001': (message(1, 991),), 'direct:9001': ScopeReadFailure('selected_table_schema_unsupported'),
        })
        reader = QQReader(self.store, self.settings, provider, clock=lambda: self.now, registry=registry)
        with patch.object(reader.hub, 'ingest', return_value={'duplicate': False, 'processing_status': 'done'}):
            self.assertEqual(reader.poll()['processed'], 1)
        states = {row['id']: row['state'] for row in self.store.list_collectors()}
        self.assertEqual(states['qq_database:10001:direct:9001'], 'disconnected')
        self.assertEqual(states['qq_database:10001:group:9001'], 'receiving')
        mark = self.state('direct:9001')
        self.assertTrue(mark['gap'])
        self.assertEqual(mark['last_read_failure']['code'], 'selected_table_schema_unsupported')


if __name__ == '__main__':
    unittest.main()
