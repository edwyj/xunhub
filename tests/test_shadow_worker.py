"""Exercise the real fictional worker/store without services or model calls."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta, timezone
import importlib
import json
from pathlib import Path
import sqlite3
import tempfile
from threading import Event
import unittest

from xunhub.shadow_models import ShadowDraft, ShadowError, ShadowInput
from xunhub.shadow_store import ShadowStore


NOW = datetime(2026, 10, 22, 4, 0, tzinfo=timezone.utc)


def source():
    return ShadowInput.model_validate(dict(target=dict(id='m1',
        source='fictional:class', text='这是一条虚构消息。', original_at=NOW.isoformat()), now=NOW))


def draft(**changes):
    value = dict(kind='information', title='虚构信息', summary='这是一条虚构消息。',
                 evidence=[dict(message_id='m1', quote='虚构消息')])
    value.update(changes)
    return ShadowDraft.model_validate(value)


class ShadowWorkerTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / 'shadow.sqlite3'
        self.store = ShadowStore(self.path)
        try:
            self.worker_type = importlib.import_module('xunhub.shadow_worker').ShadowWorker
        except ModuleNotFoundError:
            self.fail('ShadowWorker bounded analysis is not implemented')
        self.now = NOW

    def create(self, provider='scripted', count=1):
        return self.store.create_run('fictional-test-v1', provider,
            [dict(case_id=str(i), input=source()) for i in range(count)])

    def worker(self, run_id, analyzer):
        return self.worker_type(self.store, analyzer, run_id, clock=lambda: self.now)

    def test_success_is_validated_persisted_once_and_other_provider_run_is_untouched(self):
        run_id = self.create()
        local_id = self.create(provider='local')
        seen = []

        def analyzer(value):
            self.assertIsInstance(value, ShadowInput)
            seen.append(value.target.id)
            return draft(), dict(provider='scripted', model_called=False)

        worker = self.worker(run_id, analyzer)
        self.assertTrue(worker.run_once())
        self.assertFalse(worker.run_once())
        self.assertEqual(seen, ['m1'])
        reopened = ShadowStore(self.path)
        job = reopened.get_run(run_id)['jobs'][0]
        self.assertEqual(job['status'], 'succeeded')
        self.assertEqual(job['result']['decision'], 'digest')
        self.assertFalse(job['metadata']['model_called'])
        self.assertEqual(reopened.get_run(local_id)['counts']['queued'], 1)

    def test_bad_evidence_fails_without_result_or_retry_and_cannot_become_silent(self):
        run_id = self.create()
        worker = self.worker(run_id, lambda value: (draft(kind='irrelevant',
            evidence=[dict(message_id='m1', quote='不存在的引用')]), {}))
        self.assertTrue(worker.run_once())
        job = self.store.get_run(run_id)['jobs'][0]
        self.assertEqual(job['status'], 'failed')
        self.assertEqual(job['error_code'], 'invalid_evidence')
        self.assertIsNone(job['result'])
        self.assertFalse(worker.run_once())

    def test_unknown_exception_is_fixed_retryable_code_then_exhausts_without_secret_text(self):
        run_id = self.create()

        def analyzer(value):
            raise RuntimeError('secret token and private file path must not persist')

        worker = self.worker(run_id, analyzer)
        self.assertEqual(worker.run_until_idle(), 1)
        self.assertFalse(worker.run_once())
        self.assertEqual(self.store.get_run(run_id)['counts']['retry_wait'], 1)
        self.now += timedelta(seconds=2)
        self.assertEqual(worker.run_until_idle(), 1)
        self.now += timedelta(seconds=4)
        self.assertTrue(worker.run_once())
        run = self.store.get_run(run_id)
        self.assertEqual(run['counts']['failed'], 1)
        self.assertEqual(run['jobs'][0]['attempts'], 3)
        self.assertEqual(run['jobs'][0]['error_code'], 'analysis_failed')
        self.assertNotIn('secret token', json.dumps(run))
        self.assertIsNone(run['jobs'][0]['result'])
        with closing(sqlite3.connect(self.path)) as connection:
            stored = '\n'.join(connection.iterdump())
        self.assertNotIn('secret token', stored)

    def test_contract_error_obeys_retryable_and_malformed_tuple_is_fixed_contract_failure(self):
        for retryable, status in ((False, 'failed'), (True, 'retry_wait')):
            run_id = self.create()

            def analyzer(value):
                raise ShadowError('model_timeout', retryable=retryable)

            self.assertTrue(self.worker(run_id, analyzer).run_once())
            job = self.store.get_run(run_id)['jobs'][0]
            self.assertEqual(job['status'], status)
            self.assertEqual(job['error_code'], 'model_timeout')
        for output in (None, (draft(),), ({'secret': 'invalid'}, {}), (draft(), 'private')):
            run_id = self.create()
            self.assertTrue(self.worker(run_id, lambda value: output).run_once())
            job = self.store.get_run(run_id)['jobs'][0]
            self.assertEqual(job['status'], 'failed')
            self.assertEqual(job['error_code'], 'invalid_model_output')
            self.assertIsNone(job['result'])

    def test_clock_is_read_after_analyzer_so_expired_worker_cannot_commit(self):
        run_id = self.create()

        def slow(value):
            self.now += timedelta(seconds=60)
            return draft(), {}

        self.assertTrue(self.worker(run_id, slow).run_once())
        self.assertEqual(self.store.get_run(run_id)['counts']['running'], 1)
        replacement = self.worker(run_id, lambda value: (draft(), {}))
        self.assertTrue(replacement.run_once())
        job = self.store.get_run(run_id)['jobs'][0]
        self.assertEqual(job['status'], 'succeeded')
        self.assertEqual(job['attempts'], 2)

    def test_slow_analyzer_holds_no_queue_lock_and_main_ingest_can_finish_unchanged(self):
        main_path = Path(self.directory.name) / 'main.sqlite3'
        with closing(sqlite3.connect(main_path)) as connection:
            connection.executescript('CREATE TABLE items(id TEXT); CREATE TABLE reminders(id TEXT);'
                                     "INSERT INTO items VALUES ('real-item'); INSERT INTO reminders VALUES ('real-reminder');")
            connection.commit()
        before = main_path.read_bytes()
        run_id = self.create()
        entered = Event()
        release = Event()

        def slow(value):
            entered.set()
            if not release.wait(3):
                raise RuntimeError('analyzer test release timed out')
            return draft(), {}

        worker = self.worker(run_id, slow)
        with ThreadPoolExecutor(max_workers=2) as executor:
            analysis = executor.submit(worker.run_once)
            self.assertTrue(entered.wait(1))
            try:
                # This would time out if the analyzer retained BEGIN IMMEDIATE.
                queued = executor.submit(self.create)
                self.assertIsInstance(queued.result(timeout=1), str)
                with closing(sqlite3.connect(main_path, timeout=0.1)) as connection:
                    connection.execute('BEGIN IMMEDIATE')
                    connection.execute("INSERT INTO items VALUES ('would-ingest')")
                    connection.rollback()
                self.assertEqual(main_path.read_bytes(), before)
            finally:
                release.set()
            self.assertTrue(analysis.result(timeout=1))
        self.assertEqual(self.store.get_run(run_id)['counts']['succeeded'], 1)
        self.assertEqual(main_path.read_bytes(), before)

    def test_until_idle_stops_after_24_claims_even_with_a_reclaiming_store(self):
        run_id = self.create(count=24)
        self.assertEqual(self.worker(run_id, lambda value: (draft(), {})).run_until_idle(), 24)
        self.assertEqual(self.store.get_run(run_id)['counts']['succeeded'], 24)

        class ReclaimingStore:
            """Inject only queue protocol to expose the loop's hard bound."""
            def __init__(self):
                self.claims = 0

            def claim_job(self, selected, now=None):
                self.claims += 1
                return dict(id='loop', input=source().model_dump(mode='json'), lease_token='lease')

            def complete_job(self, *args, **kwargs):
                return False

        queue = ReclaimingStore()
        worker = self.worker_type(queue, lambda value: (draft(), {}), run_id,
                                  clock=lambda: self.now)
        self.assertEqual(worker.run_until_idle(), 24)
        self.assertEqual(queue.claims, 24)


if __name__ == '__main__':
    unittest.main()
