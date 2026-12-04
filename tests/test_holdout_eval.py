"""Bounded holdout runs use only fictional inputs and a separate queue."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from xunhub.shadow_models import Evidence, ShadowDraft, ShadowError
from xunhub.shadow_store import ShadowStore


NOW = datetime(2026, 10, 22, 4, tzinfo=timezone.utc)


class Clock:
    def __init__(self):
        self.seconds = 0
        self.sleeps = []

    def monotonic(self):
        return self.seconds

    def now(self):
        return NOW + timedelta(seconds=self.seconds)

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.seconds += seconds


def information(source):
    return ShadowDraft(kind='information', title='虚构通知', summary='仅作测试的通知',
        evidence=[dict(message_id=source.target.id, quote=source.target.text)])


class HoldoutEvalTests(unittest.TestCase):
    def setUp(self):
        try:
            self.module = importlib.import_module('xunhub.holdout_eval')
        except ModuleNotFoundError:
            self.fail('independent holdout evaluator is not implemented')
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.output = self.root / 'report'
        self.clock = Clock()
        self.inputs = [dict(case_id=f'test-{index:02}', input=dict(
            target=dict(id=f'test-{index:02}', source='fictional:holdout-test',
                        text=f'现在提交第{index}份虚构表格。', original_at='2026-10-22T04:00:00Z',
                        completeness='full', reply_to=None),
            context=[], now='2026-10-22T04:00:00Z', context_truncated=False)) for index in range(60)]
        self.references = [dict(case_id=f'test-{index:02}', category='test-information',
            expected=dict(kind='information', decision='digest', deadline_at=None),
            review_points=['语义复核提醒不能用于字符串打分。']) for index in range(60)]
        self.manifest = dict(suite_id='campus-holdout-v1', case_count=60,
                             inputs_sha256='a' * 64, reference_sha256='b' * 64)
        for name, value in (('get_holdout_inputs', self.inputs),
                            ('get_holdout_references', self.references),
                            ('holdout_manifest', self.manifest)):
            self.addCleanup(patch.stopall)
            patch.object(self.module, name, side_effect=lambda value=value: value).start()

    def evaluate(self, analyzer=None, **changes):
        return self.module.evaluate_holdout('http://127.0.0.1:8082/v1', 'test-model',
            self.output, analyzer=analyzer or (lambda source: (information(source),
                dict(provider='test', model_called=False))), clock=self.clock, **changes)

    def test_sixty_inputs_become_three_local_runs_without_reference_leak_or_fake_model_claim(self):
        seen = []
        progress = []

        def analyzer(source):
            seen.append(source.model_dump(mode='json'))
            return information(source), dict(provider='local', model='pretend',
                requested_model='test-model', model_called=True, usage=dict(total_tokens=3))

        report = self.evaluate(analyzer, progress=progress.append)
        store = ShadowStore(self.output / 'shadow.sqlite3')
        self.assertEqual(len(report['run_ids']), 3)
        self.assertEqual([store.get_run(run)['counts']['succeeded'] for run in report['run_ids']], [20, 20, 20])
        self.assertTrue(all(store.get_run(run)['provider'] == 'local' for run in report['run_ids']))
        self.assertEqual(report['denominator'], 60)
        self.assertEqual(report['counts']['succeeded'], 60)
        self.assertEqual(report['final_metrics']['all_fields_match'], 60)
        self.assertEqual(report['first_attempt_metrics']['validated_jobs'], 60)
        self.assertFalse(report['model_evaluated'])
        self.assertEqual(report['evaluation_type'], 'test_injected_analyzer')
        self.assertEqual(report['dataset'], self.manifest)
        self.assertEqual(len(seen), 60)
        self.assertEqual(seen[0], self.inputs[0]['input'])
        self.assertNotIn('expected', json.dumps(seen))
        self.assertNotIn('review_points', json.dumps(seen))
        self.assertEqual([event['completed_jobs'] for event in progress], [10, 20, 30, 40, 50, 60])
        self.assertTrue(all(event['completed_jobs'] == event['counts']['succeeded']
                            + event['counts']['failed'] for event in progress))
        self.assertNotIn('summary', json.dumps(progress))
        self.assertEqual(json.loads((self.output / 'report.json').read_text(encoding='utf-8')), report)

    def test_retry_wait_is_not_completion_and_first_attempt_failure_survives_later_success(self):
        called = {}

        def analyzer(source):
            key = source.target.id
            called[key] = called.get(key, 0) + 1
            if key == 'test-00' and called[key] == 1 or key == 'test-02':
                raise ShadowError('model_timeout', retryable=True)
            if key == 'test-01':
                return information(source).model_copy(update={'evidence': [
                    Evidence(message_id=key, quote='未出现在消息里的证据')]}), {}
            return information(source), dict(model_called=False)

        report = self.evaluate(analyzer)
        self.assertTrue(report['completed'])
        self.assertEqual(report['counts']['succeeded'], 58)
        self.assertEqual(report['counts']['failed'], 2)
        self.assertEqual(report['total_claims'], 63)
        self.assertEqual(report['denominator'], 60)
        self.assertEqual(report['first_attempt_metrics']['validated_jobs'], 57)
        self.assertEqual(report['final_metrics']['validated_jobs'], 58)
        self.assertEqual(report['first_attempt_metrics']['all_fields_match'], 57)
        self.assertEqual(report['final_metrics']['all_fields_match'], 58)
        self.assertGreaterEqual(sum(self.clock.sleeps), 6)
        failed = {job['case_id']: job for job in report['jobs'] if job['status'] == 'failed'}
        self.assertEqual(failed['test-02']['attempts'], 3)
        self.assertEqual(failed['test-02']['error_code'], 'model_timeout')
        self.assertEqual(failed['test-01']['error_code'], 'invalid_evidence')
        self.assertIsNotNone(failed['test-01']['actual_draft'])
        self.assertIsNone(failed['test-01']['result'])
        self.assertEqual(failed['test-01']['validation']['error_code'], 'invalid_evidence')

    def test_disposition_kind_and_deadline_differences_include_failure_in_denominator(self):
        self.references[0]['expected'] = dict(kind='action', decision='urgent', deadline_at=NOW.isoformat())
        self.references[2]['expected'] = dict(kind='needs_context', decision='needs_context', deadline_at=None)

        def analyzer(source):
            if source.target.id == 'test-01':
                return information(source).model_copy(update={'kind': 'action', 'immediate': True}), {}
            if source.target.id == 'test-02':
                raise ShadowError('model_invalid_json')
            if source.target.id == 'test-03':
                return information(source).model_copy(update={'kind': 'needs_context'}), {}
            return information(source), {}

        report = self.evaluate(analyzer)
        metrics = report['final_metrics']
        self.assertEqual(metrics['denominator'], 60)
        self.assertEqual(metrics['urgent_misses'], 1)
        self.assertEqual(metrics['false_urgent'], 1)
        self.assertEqual(metrics['failed_jobs'], 1)
        self.assertEqual(metrics['needs_context_jobs'], 1)
        self.assertEqual(metrics['kind_matches'], 56)
        self.assertEqual(metrics['decision_matches'], 56)
        self.assertEqual(metrics['deadline_matches'], 58)
        self.assertEqual(len(report['differences']['kind']), 4)
        self.assertEqual(len(report['differences']['decision']), 4)
        self.assertEqual(len(report['differences']['deadline_at']), 2)

    def test_budget_expiry_records_remaining_points_instead_of_dropping_them(self):
        def slow(source):
            self.clock.seconds += 1201
            raise ShadowError('model_timeout')

        report = self.evaluate(slow)
        self.assertFalse(report['completed'])
        self.assertEqual(report['stop_reason'], 'time_budget_exhausted')
        self.assertEqual(report['total_claims'], 1)
        self.assertEqual(report['counts']['queued'], 59)
        self.assertEqual(len(report['jobs']), 60)
        self.assertEqual(report['final_metrics']['denominator'], 60)
        self.assertEqual(report['final_metrics']['all_fields_match'], 0)

    def test_rejected_metadata_does_not_count_as_available_validated_result(self):
        def analyzer(source):
            metadata = dict(model_called=False)
            if source.target.id == 'test-00':
                metadata['secret'] = 'must not appear in the report'
            return information(source), metadata

        report = self.evaluate(analyzer)
        self.assertEqual(report['counts']['failed'], 1)
        self.assertEqual(report['first_attempt_metrics']['validated_jobs'], 59)
        self.assertEqual(report['final_metrics']['validated_jobs'], 59)
        self.assertEqual(report['final_metrics']['all_fields_match'], 59)
        self.assertEqual(report['jobs'][0]['error_code'], 'invalid_model_output')
        self.assertNotIn('must not appear', json.dumps(report))

    def test_unknown_failures_exhaust_three_attempts_without_disclosing_exception_or_exceeding_claim_budget(self):
        def broken(source):
            raise RuntimeError('private path and credentials must not escape')

        report = self.evaluate(broken)
        self.assertTrue(report['completed'])
        self.assertEqual(report['counts']['failed'], 60)
        self.assertEqual(report['total_claims'], 180)
        self.assertTrue(all(job['attempts'] == 3 and job['error_code'] == 'analysis_failed'
                            for job in report['jobs']))
        self.assertEqual(report['first_attempt_metrics']['failed_jobs'], 60)
        self.assertEqual(report['final_metrics']['failed_jobs'], 60)
        self.assertNotIn('private path', json.dumps(report))

    def test_each_real_adapter_call_uses_at_most_twenty_seconds_and_remaining_budget(self):
        timeouts = []
        calls = []

        def adapter(endpoint, model, timeout_seconds=20):
            timeouts.append(timeout_seconds)

            def analyze(source):
                calls.append(source.target.id)
                self.clock.seconds += 1195 if len(calls) == 1 else 6
                return information(source), dict(model_called=False)

            return analyze

        with patch.object(self.module, 'LocalShadowAnalyzer', side_effect=adapter):
            report = self.module.evaluate_holdout('http://127.0.0.1:8082/v1', 'test-model',
                                                  self.output, clock=self.clock)
        self.assertEqual(timeouts, [20, 20, 5])
        self.assertEqual(report['total_claims'], 2)
        self.assertFalse(report['completed'])
        self.assertFalse(report['model_evaluated'])

    def test_preflight_rejects_existing_output_and_remote_endpoint_before_side_effects(self):
        self.output.mkdir()
        marker = self.output / 'keep.txt'
        marker.write_text('keep', encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'output_exists'):
            self.evaluate()
        self.assertEqual(marker.read_text(), 'keep')
        self.assertEqual(len(list(self.output.iterdir())), 1)
        other = self.root / 'remote-report'
        with self.assertRaises(ShadowError):
            self.module.evaluate_holdout('http://192.0.2.1/v1', 'model', other)
        self.assertFalse(other.exists())

    def test_publish_uses_only_shadow_database_and_keeps_main_database_bytes(self):
        publish = self.root / 'data'
        publish.mkdir()
        main = publish / 'main.sqlite3'
        with closing(sqlite3.connect(main)) as connection:
            connection.executescript("CREATE TABLE messages(id TEXT); INSERT INTO messages VALUES ('private');")
            connection.commit()
        original = main.read_bytes()
        report = self.evaluate(publish_data_dir=publish)
        self.assertEqual(main.read_bytes(), original)
        self.assertFalse((self.output / 'shadow.sqlite3').exists())
        self.assertEqual(len(ShadowStore(publish / 'shadow.sqlite3').list_runs()), 3)
        self.assertEqual(Path(report['store_path']), publish / 'shadow.sqlite3')

    def test_publish_rejects_main_schema_and_link_before_creating_output(self):
        publish = self.root / 'data'
        publish.mkdir()
        database = publish / 'shadow.sqlite3'
        with closing(sqlite3.connect(database)) as connection:
            connection.execute('CREATE TABLE items(id TEXT)')
            connection.commit()
        original = database.read_bytes()
        with self.assertRaisesRegex(ValueError, 'unsafe_publish_database'):
            self.evaluate(publish_data_dir=publish)
        self.assertFalse(self.output.exists())
        self.assertEqual(database.read_bytes(), original)
        database.unlink()
        main = self.root / 'real.sqlite3'
        main.write_bytes(original)
        try:
            database.symlink_to(main)
        except OSError:
            self.skipTest('symlink permission is unavailable')
        with self.assertRaisesRegex(ValueError, 'unsafe_publish_database'):
            self.evaluate(publish_data_dir=publish)
        self.assertFalse(self.output.exists())
        self.assertEqual(main.read_bytes(), original)

    def test_publish_preflight_works_without_python312_junction_api(self):
        publish = self.root / 'data'
        publish.mkdir()
        with patch.object(Path, 'is_junction', create=True,
                          side_effect=AttributeError('Python 3.11 has no is_junction')):
            try:
                result = self.module._publish_path(publish)
            except AttributeError:
                self.fail('publish preflight requires Python 3.12 instead of supported 3.11')
            self.assertEqual(result, publish / 'shadow.sqlite3')

    def test_windows_reparse_attributes_are_detected_without_a_junction_method(self):
        class LegacyPath:
            def is_symlink(self):
                return False

            def lstat(self):
                return SimpleNamespace(st_file_attributes=0x400)

        try:
            result = self.module._linked(LegacyPath())
        except AttributeError:
            self.fail('Windows reparse detection requires an unavailable newer junction API')
        self.assertTrue(result)

    def test_real_adapter_loopback_http_keeps_answers_out_and_records_actual_model_and_usage(self):
        # Only replace dataset loading/registration; use real HTTP, analyzer,
        # worker, validation, and SQLite to exercise the full evaluator boundary.
        requests = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(handler):
                request = json.loads(handler.rfile.read(int(handler.headers['Content-Length'])))
                requests.append(request)
                source = json.loads(request['messages'][1]['content'])
                draft = dict(kind='information', title='回环测试', summary='虚构通知',
                    evidence=[dict(message_id=source['target']['id'], quote=source['target']['text'])])
                payload = json.dumps(dict(model='actual-loopback-model', choices=[dict(
                    finish_reason='stop', message=dict(content=json.dumps(draft, ensure_ascii=False)))],
                    usage=dict(prompt_tokens=2, completion_tokens=3, total_tokens=5))).encode('utf-8')
                handler.send_response(200)
                handler.send_header('Content-Length', str(len(payload)))
                handler.end_headers()
                handler.wfile.write(payload)

            def log_message(handler, *args):
                pass

        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with patch('xunhub.shadow_model.ensure_registered_input', lambda value: None):
                report = self.module.evaluate_holdout(
                    f'http://127.0.0.1:{server.server_port}/v1', 'requested-loopback-model',
                    self.output, clock=self.clock)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)
        self.assertTrue(report['model_evaluated'])
        self.assertEqual(report['model_output_jobs'], 60)
        self.assertEqual(report['actual_models'], ['actual-loopback-model'])
        self.assertEqual(report['requested_model'], 'requested-loopback-model')
        self.assertEqual(report['usage'], dict(prompt_tokens=120, completion_tokens=180, total_tokens=300))
        self.assertEqual(report['latency_seconds']['count'], 60)
        self.assertIsNotNone(report['latency_seconds']['p95'])
        self.assertEqual(len(report['model_contract']['prompt_sha256']), 64)
        self.assertEqual(len(report['model_contract']['schema_sha256']), 64)
        self.assertEqual(len(requests), 60)
        for request in requests:
            source = json.loads(request['messages'][1]['content'])
            self.assertEqual(set(source), {'target', 'context', 'now', 'context_truncated'})
            self.assertNotIn('expected', json.dumps(request, ensure_ascii=False))
            self.assertNotIn('review_points', json.dumps(request, ensure_ascii=False))

    def test_cli_rejects_missing_parameters_and_reference_replay_switch_without_model_calls(self):
        script = Path(__file__).resolve().parents[1] / 'scripts/evaluate_holdout.py'
        for arguments in (['--output', str(self.output)],
                          ['--endpoint', 'http://127.0.0.1:1/v1', '--model', 'test',
                           '--output', str(self.output), '--adapter', 'scripted']):
            result = subprocess.run([sys.executable, str(script), *arguments],
                capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, 2)
            self.assertFalse(self.output.exists())


if __name__ == '__main__':
    unittest.main()
