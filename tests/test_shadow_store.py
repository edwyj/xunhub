"""Durability and lease boundaries for the isolated fictional queue."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta, timezone
import importlib
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from xunhub.shadow_models import (ShadowDraft, ShadowError, ShadowInput,
                                  validate_draft)


NOW = datetime(2026, 10, 22, 4, 0, tzinfo=timezone.utc)


def source(text='这是一条虚构消息。'):
    return ShadowInput.model_validate(dict(target=dict(id='m1',
        source='fictional:class', text=text, original_at=NOW.isoformat()), now=NOW))


def result():
    return validate_draft(source(), ShadowDraft(kind='information', title='虚构信息',
        summary='这是一条虚构消息。', evidence=[dict(message_id='m1', quote='虚构消息')]))


class ShadowStoreTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / 'shadow.sqlite3'
        try:
            self.store_type = importlib.import_module('xunhub.shadow_store').ShadowStore
        except ModuleNotFoundError:
            self.fail('ShadowStore durable queue is not implemented')
        self.store = self.store_type(self.path)

    def create(self, cases=None, provider='scripted'):
        return self.store.create_run('fictional-test-v1', provider,
            cases if cases is not None else [dict(case_id='one', input=source())])

    def test_snapshot_reopens_with_versions_hash_order_and_no_public_lease(self):
        payload = source().model_dump(mode='json')
        run_id = self.create([dict(case_id='one', input=payload),
                              dict(case_id='two', input=source())])
        payload['target']['text'] = 'outside mutation'
        reopened = self.store_type(self.path)
        run = reopened.get_run(run_id)
        self.assertEqual(run['provider'], 'scripted')
        self.assertEqual(run['suite_id'], 'fictional-test-v1')
        self.assertEqual(run['policy_version'], 'shadow-v1')
        self.assertEqual(run['schema_version'], '1')
        self.assertEqual([job['sequence'] for job in run['jobs']], [0, 1])
        self.assertEqual(run['jobs'][0]['input']['target']['text'], '这是一条虚构消息。')
        self.assertEqual(len(run['jobs'][0]['input_hash']), 64)
        self.assertEqual(run['jobs'][0]['input_hash'], run['jobs'][1]['input_hash'])
        self.assertEqual(run['counts'], dict(queued=2, running=0, retry_wait=0,
                                             succeeded=0, failed=0))
        claim = reopened.claim_job(run_id, now=NOW)
        self.assertEqual(claim['case_id'], 'one')
        self.assertTrue(claim['lease_token'])
        self.assertNotIn('lease_token', json.dumps(reopened.get_run(run_id)))
        self.assertNotIn('lease_token', json.dumps(reopened.list_runs()))
        self.assertNotIn('jobs', reopened.list_runs()[0])
        self.assertIsNone(reopened.get_run('missing'))

    def test_all_cases_validate_before_transaction_and_bad_providers_are_rejected(self):
        invalids = [[], [dict(case_id=str(i), input=source()) for i in range(25)],
            [dict(case_id='same', input=source()), dict(case_id='same', input=source())],
            [dict(case_id='good', input=source()), dict(case_id='bad', input={'secret': 'bad'})],
            [dict(case_id='bad', input=source(), expected='urgent')],
            [dict(case_id=123, input=source())]]
        for cases in invalids:
            with self.subTest(size=len(cases)), self.assertRaises(ShadowError) as caught:
                self.create(cases)
            self.assertEqual(str(caught.exception), 'invalid_input')
        with self.assertRaises(ShadowError):
            self.create(provider='cloud')
        self.assertEqual(self.store.list_runs(), [])
        with closing(sqlite3.connect(self.path)) as connection:
            self.assertEqual(connection.execute('SELECT count(*) FROM shadow_jobs').fetchone()[0], 0)

    def test_two_connections_cannot_claim_the_same_live_job(self):
        run_id = self.create()
        other = self.store_type(self.path)
        with ThreadPoolExecutor(max_workers=2) as executor:
            claims = list(executor.map(lambda store: store.claim_job(run_id, now=NOW),
                                       [self.store, other]))
        self.assertEqual(sum(value is not None for value in claims), 1)
        self.assertEqual(self.store.get_run(run_id)['counts']['running'], 1)

    def test_two_completions_with_one_token_can_only_write_one_result(self):
        run_id = self.create()
        claim = self.store.claim_job(run_id, now=NOW)
        other = self.store_type(self.path)
        with ThreadPoolExecutor(max_workers=2) as executor:
            completed = list(executor.map(lambda store: store.complete_job(
                claim['id'], claim['lease_token'], result(), {}, now=NOW), [self.store, other]))
        self.assertEqual(sorted(completed), [False, True])
        run = self.store.get_run(run_id)
        self.assertEqual(run['counts']['succeeded'], 1)
        self.assertEqual(run['jobs'][0]['attempts'], 1)

    def test_expired_lease_cannot_commit_even_before_reclaim_and_old_token_cannot_overwrite(self):
        run_id = self.create()
        first = self.store.claim_job(run_id, now=NOW, lease_seconds=1)
        expired = NOW + timedelta(seconds=1)
        self.assertFalse(self.store.complete_job(first['id'], first['lease_token'], result(), {},
                                                 now=expired))
        self.assertFalse(self.store.fail_job(first['id'], first['lease_token'], 'model_timeout',
                                             now=expired))
        second = self.store_type(self.path).claim_job(run_id, now=expired)
        self.assertEqual(second['id'], first['id'])
        self.assertNotEqual(second['lease_token'], first['lease_token'])
        self.assertEqual(second['attempts'], 2)
        self.assertFalse(self.store.complete_job(first['id'], first['lease_token'], result(), {},
                                                 now=expired))
        self.assertTrue(self.store.complete_job(second['id'], second['lease_token'], result(),
                                                {'provider': 'scripted', 'model_called': False},
                                                now=expired))
        self.assertFalse(self.store.complete_job(second['id'], second['lease_token'], result(), {},
                                                 now=expired))
        job = self.store.get_run(run_id)['jobs'][0]
        self.assertEqual(job['status'], 'succeeded')
        self.assertEqual(job['result']['decision'], 'digest')
        self.assertFalse(job['metadata']['model_called'])

    def test_retry_backoff_exhausts_at_three_and_manual_retry_preserves_total_attempts(self):
        run_id = self.create()
        now = NOW
        for attempt, delay in ((1, 2), (2, 4), (3, None)):
            claim = self.store.claim_job(run_id, now=now)
            self.assertEqual(claim['attempts'], attempt)
            self.assertTrue(self.store.fail_job(claim['id'], claim['lease_token'],
                'private path and credential must never persist', now=now))
            job = self.store.get_run(run_id)['jobs'][0]
            self.assertEqual(job['error_code'], 'analysis_failed')
            self.assertIsNone(job['result'])
            self.assertNotIn('private path', json.dumps(job))
            if delay:
                self.assertEqual(job['status'], 'retry_wait')
                self.assertIsNone(self.store.claim_job(run_id, now=now + timedelta(seconds=delay - 1)))
                now += timedelta(seconds=delay)
            else:
                self.assertEqual(job['status'], 'failed')
        self.assertIsNone(self.store.claim_job(run_id, now=now + timedelta(days=1)))
        self.assertEqual(self.store.retry_failed(run_id), 1)
        retried = self.store.claim_job(run_id, now=now + timedelta(days=1))
        self.assertEqual(retried['attempts'], 1)
        self.assertEqual(retried['total_attempts'], 4)
        with closing(sqlite3.connect(self.path)) as connection:
            self.assertEqual(connection.execute('''SELECT number,state,error_code
                FROM shadow_attempts WHERE job_id=? ORDER BY number''',
                (retried['id'],)).fetchall(), [
                    (1, 'failed', 'analysis_failed'), (2, 'failed', 'analysis_failed'),
                    (3, 'failed', 'analysis_failed'), (4, 'running', None)])
        self.assertTrue(self.store.complete_job(retried['id'], retried['lease_token'], result(), {},
                                                now=now + timedelta(days=1)))
        self.assertEqual(self.store.retry_failed(run_id), 0)

    def test_nonretryable_failure_stays_failed_and_crashed_last_attempt_finishes(self):
        run_id = self.create()
        first = self.store.claim_job(run_id, now=NOW)
        self.assertTrue(self.store.fail_job(first['id'], first['lease_token'],
                                            'invalid_evidence', retryable=False, now=NOW))
        self.assertEqual(self.store.get_run(run_id)['counts']['failed'], 1)
        self.store.retry_failed(run_id)
        for offset in (0, 1, 2):
            self.assertIsNotNone(self.store.claim_job(run_id,
                now=NOW + timedelta(seconds=offset), lease_seconds=1))
        self.assertIsNone(self.store.claim_job(run_id, now=NOW + timedelta(seconds=3)))
        job = self.store.get_run(run_id)['jobs'][0]
        self.assertEqual(job['status'], 'failed')
        self.assertEqual(job['error_code'], 'stale_lease')
        self.assertEqual(job['total_attempts'], 4)

    def test_next_run_searches_all_pending_runs_and_respects_provider_and_retry_due(self):
        oldest = self.create()
        for _ in range(22):
            self.create(provider='local')
        self.assertEqual(self.store.next_run(provider='scripted', now=NOW), oldest)
        claim = self.store.claim_job(oldest, now=NOW)
        self.store.fail_job(claim['id'], claim['lease_token'], 'model_timeout', now=NOW)
        self.assertIsNone(self.store.next_run(provider='scripted', now=NOW))
        self.assertEqual(self.store.next_run(provider='scripted', now=NOW + timedelta(seconds=2)), oldest)
        self.assertEqual(len(self.store.list_runs()), 20)
        self.assertNotEqual(self.store.next_run(provider='local', now=NOW), oldest)

    def test_completion_validates_result_and_safe_bounded_metadata_before_writing(self):
        run_id = self.create()
        claim = self.store.claim_job(run_id, now=NOW)
        bad_metadata = [{'token': object()}, {'secret': 'x' * 8192}, {'latency': float('nan')},
                        {'nested': {'credential': 'bad'}}, {'api_key': 'do-not-save'}]
        for metadata in bad_metadata:
            with self.subTest(keys=list(metadata)), self.assertRaises(ShadowError):
                self.store.complete_job(claim['id'], claim['lease_token'], result(), metadata, now=NOW)
        with self.assertRaises(ShadowError):
            self.store.complete_job(claim['id'], claim['lease_token'], {'decision': 'silent'}, {}, now=NOW)
        self.assertEqual(self.store.get_run(run_id)['counts']['running'], 1)
        self.assertTrue(self.store.complete_job(claim['id'], claim['lease_token'], result(),
            {'provider': 'scripted', 'model_called': False, 'usage': {'total_tokens': 4},
             'latency_seconds': 0.1}, now=NOW))

    def test_aware_time_required_and_shadow_writes_leave_other_database_unchanged(self):
        main_path = Path(self.directory.name) / 'main.sqlite3'
        with closing(sqlite3.connect(main_path)) as connection:
            connection.executescript('CREATE TABLE items(id TEXT); CREATE TABLE reminders(id TEXT);'
                                     "INSERT INTO items VALUES ('real-item'); INSERT INTO reminders VALUES ('real-reminder');")
        before = main_path.read_bytes()
        run_id = self.create()
        with self.assertRaises(ShadowError):
            self.store.claim_job(run_id, now=datetime(2026, 10, 22))
        claim = self.store.claim_job(run_id, now=NOW)
        self.store.complete_job(claim['id'], claim['lease_token'], result(), {}, now=NOW)
        self.assertEqual(main_path.read_bytes(), before)


if __name__ == '__main__':
    unittest.main()
