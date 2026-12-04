"""Adapter tests use a temporary loopback HTTP server, never a real model."""
from contextlib import contextmanager
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from xunhub.shadow_fixtures import get_suite
from xunhub.shadow_model import LocalShadowAnalyzer
from xunhub.shadow_models import ShadowDraft, ShadowError, ShadowInput


def fixture():
    return get_suite('campus-v1')[2]


def completion(**changes):
    value = dict(model='fake-loopback-model', choices=[dict(finish_reason='stop',
        message=dict(content=json.dumps(fixture()['draft'], ensure_ascii=False)))],
        usage=dict(prompt_tokens=17, completion_tokens=23, total_tokens=40))
    value.update(changes)
    return json.dumps(value, ensure_ascii=False).encode('utf-8')


@contextmanager
def fake_server(body=None, *, status=200, headers=None, delay=0, chunk_delay=0):
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            requests.append(dict(path=self.path, body=self.rfile.read(
                int(self.headers.get('Content-Length', '0')))))
            if delay:
                time.sleep(delay)
            try:
                payload = completion() if body is None else (
                    body(requests[-1]) if callable(body) else body)
                response_status = status
                if isinstance(payload, tuple):
                    response_status, payload = payload
                self.send_response(response_status)
                for name, value in (headers or {}).items():
                    self.send_header(name, value)
                self.end_headers()
                if chunk_delay:
                    for start in range(0, len(payload), 8):
                        self.wfile.write(payload[start:start + 8])
                        self.wfile.flush()
                        time.sleep(chunk_delay)
                else:
                    self.wfile.write(payload)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f'http://127.0.0.1:{server.server_port}', requests
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


class LocalShadowAnalyzerTests(unittest.TestCase):
    def test_generation_contract_is_frozen_and_matches_request(self):
        from xunhub.shadow_model import model_contract_manifest
        import hashlib
        manifest = model_contract_manifest()
        self.assertEqual(set(manifest), {'prompt_sha256', 'schema_sha256', 'request_parameters'})
        with fake_server() as (endpoint, requests):
            _, metadata = LocalShadowAnalyzer(endpoint, 'local-test')(
                ShadowInput.model_validate(fixture()['input']))
        payload = json.loads(requests[0]['body'])
        self.assertEqual(manifest['request_parameters'],
            {'temperature': 0, 'seed': 42, 'max_tokens': 1024, 'stream': False, 'n': 1})
        for key, value in manifest['request_parameters'].items():
            self.assertEqual(payload[key], value)
        self.assertEqual(manifest['prompt_sha256'], hashlib.sha256(
            payload['messages'][0]['content'].encode('utf-8')).hexdigest())
        self.assertEqual(manifest['schema_sha256'], hashlib.sha256(json.dumps(
            payload['response_format']['json_schema']['schema'], sort_keys=True,
            ensure_ascii=False, separators=(',', ':')).encode('utf-8')).hexdigest())
        self.assertEqual(metadata['prompt_sha256'], manifest['prompt_sha256'])
        self.assertEqual(metadata['schema_sha256'], manifest['schema_sha256'])

    def assert_code(self, code, callable):
        with self.assertRaises(ShadowError) as caught:
            callable()
        self.assertEqual(caught.exception.code, code)
        self.assertEqual(str(caught.exception), code)
        return caught.exception

    def test_schema_request_contains_only_registered_input_and_real_call_metadata(self):
        case = fixture()
        with fake_server() as (endpoint, requests):
            draft, metadata = LocalShadowAnalyzer(endpoint + '/v1/', 'requested-name')(
                ShadowInput.model_validate(case['input']))
        self.assertEqual(draft.model_dump(mode='json'), case['draft'])
        self.assertEqual(len(requests), 1)
        self.assertEqual(requests[0]['path'], '/v1/chat/completions')
        sent = json.loads(requests[0]['body'])
        self.assertEqual(sent['model'], 'requested-name')
        self.assertNotIn('tools', sent)
        self.assertEqual(sent['response_format']['json_schema']['schema'],
                         ShadowDraft.model_json_schema())
        self.assertEqual(json.loads(sent['messages'][1]['content']), case['input'])
        self.assertNotIn('expected', requests[0]['body'].decode())
        self.assertNotIn(case['draft']['summary'], requests[0]['body'].decode())
        self.assertEqual(metadata['provider'], 'local')
        self.assertIs(metadata['model_called'], True)
        self.assertEqual(metadata['model'], 'fake-loopback-model')
        self.assertEqual(metadata['requested_model'], 'requested-name')
        self.assertEqual(metadata['usage'], {'prompt_tokens': 17, 'completion_tokens': 23,
                                             'total_tokens': 40})
        self.assertGreaterEqual(metadata['latency_seconds'], 0)

    def test_missing_response_model_is_unknown_instead_of_requested_alias(self):
        body = json.loads(completion())
        body.pop('model')
        with fake_server(json.dumps(body).encode('utf-8')) as (endpoint, _):
            _, metadata = LocalShadowAnalyzer(endpoint, 'requested-alias')(
                ShadowInput.model_validate(fixture()['input']))
        self.assertTrue(metadata['model_called'])
        self.assertEqual(metadata['requested_model'], 'requested-alias')
        self.assertIsNone(metadata['model'])

    def test_invalid_endpoints_are_rejected_before_any_request(self):
        for endpoint in ('https://example.org/v1', 'http://192.168.1.3/v1',
                         'http://127.0.0.1.attacker.invalid/v1',
                         'http://user:pass@127.0.0.1/v1', 'http://127.0.0.1/v1?x=1',
                         'http://127.0.0.1/v1#x', 'http://127.0.0.1/other',
                         'http://127.0.0.1/v1/chat/completions', 'file:///v1',
                         'http://2130706433/v1', 'http://127.1/v1',
                         'http://127.0.0.1:0/v1',
                         'http://localhost.:123/v1', 'http://[::ffff:192.0.2.1]/v1'):
            with self.subTest(endpoint=endpoint):
                self.assert_code('model_endpoint_invalid',
                    lambda: LocalShadowAnalyzer(endpoint, 'fake'))

    def test_localhost_is_resolved_and_actual_peer_must_be_loopback(self):
        with fake_server() as (endpoint, requests):
            port = endpoint.rsplit(':', 1)[1]
            LocalShadowAnalyzer('http://localhost:' + port, 'fake')(
                ShadowInput.model_validate(fixture()['input']))
            self.assertEqual(len(requests), 1)
            with patch.object(socket.socket, 'getpeername', return_value=('192.0.2.1', 80)):
                self.assert_code('model_endpoint_invalid', lambda:
                    LocalShadowAnalyzer(endpoint, 'fake')(
                        ShadowInput.model_validate(fixture()['input'])))
            self.assertEqual(len(requests), 1)

    def test_localhost_connects_without_unbounded_dns_resolution(self):
        with fake_server() as (endpoint, requests):
            port = endpoint.rsplit(':', 1)[1]
            with patch('socket.getaddrinfo', side_effect=AssertionError('DNS must not run')):
                LocalShadowAnalyzer('http://localhost:' + port, 'fake')(
                    ShadowInput.model_validate(fixture()['input']))
            self.assertEqual(len(requests), 1)

    def test_proxy_environment_and_redirect_never_forward_the_request(self):
        source = ShadowInput.model_validate(fixture()['input'])
        with fake_server() as (endpoint, requests):
            with patch.dict(os.environ, {'http_proxy': 'http://192.0.2.1:9',
                                         'HTTP_PROXY': 'http://192.0.2.1:9',
                                         'ALL_PROXY': 'http://192.0.2.1:9',
                                         'NO_PROXY': ''}):
                LocalShadowAnalyzer(endpoint, 'fake')(source)
            self.assertEqual(len(requests), 1)
            with fake_server(status=307, headers={'Location': endpoint + '/stolen'}) as (redirect, _):
                self.assert_code('model_http_error', lambda:
                    LocalShadowAnalyzer(redirect, 'fake')(source))
            self.assertEqual(len(requests), 1)

    def test_unregistered_snapshot_is_rejected_without_http(self):
        value = fixture()['input']
        value['target']['text'] = 'this is not a registered fictional snapshot'
        with fake_server() as (endpoint, requests):
            self.assert_code('unknown_sample', lambda:
                LocalShadowAnalyzer(endpoint, 'fake')(ShadowInput.model_validate(value)))
            self.assertEqual(requests, [])

    def test_bad_json_duplicate_nonfinite_empty_and_incomplete_outputs_have_fixed_errors(self):
        source = ShadowInput.model_validate(fixture()['input'])
        variants = [
            (b'', 'model_invalid_json'), (b'{private error', 'model_invalid_json'),
            (b'{"choices":[],"choices":[]}', 'model_invalid_json'),
            (b'{"choices":[],"secret":NaN}', 'model_invalid_json'),
            (completion(choices=[]), 'invalid_model_output'),
            (completion(choices=[dict(finish_reason='stop', message=dict(content=''))]),
             'invalid_model_output'),
            (completion(choices=[dict(finish_reason='length', message=dict(content='secret'))]),
             'model_incomplete'),
            (completion(choices=[dict(finish_reason='stop', message=dict(
                content='{"kind":"action","kind":"irrelevant"}'))]), 'model_invalid_json'),
            (completion(choices=[dict(finish_reason='stop', message=dict(content='{"score":Infinity}'))]),
             'model_invalid_json'),
            (completion(choices=[dict(finish_reason='stop', message=dict(content='{}'))]),
             'invalid_model_output'),
        ]
        for body, code in variants:
            with self.subTest(code=code, size=len(body)), fake_server(body) as (endpoint, _):
                self.assert_code(code, lambda: LocalShadowAnalyzer(endpoint, 'fake')(source))

    def test_timeout_response_limit_and_http_failure_are_bounded(self):
        source = ShadowInput.model_validate(fixture()['input'])
        with fake_server(delay=.2) as (endpoint, _):
            error = self.assert_code('model_timeout', lambda:
                LocalShadowAnalyzer(endpoint, 'fake', timeout_seconds=.03)(source))
            self.assertTrue(error.retryable)
        with fake_server(b'x' * (65536 + 1)) as (endpoint, _):
            self.assert_code('model_response_too_large', lambda:
                LocalShadowAnalyzer(endpoint, 'fake')(source))
        with fake_server(b'private server traceback', status=503) as (endpoint, _):
            error = self.assert_code('model_http_error', lambda:
                LocalShadowAnalyzer(endpoint, 'fake')(source))
            self.assertTrue(error.retryable)

    def test_total_timeout_stops_a_response_that_keeps_sending_small_chunks(self):
        with fake_server(chunk_delay=.01) as (endpoint, _):
            began = time.monotonic()
            self.assert_code('model_timeout', lambda:
                LocalShadowAnalyzer(endpoint, 'fake', timeout_seconds=.04)(
                    ShadowInput.model_validate(fixture()['input'])))
            self.assertLess(time.monotonic() - began, .4)

    def test_usage_and_model_metadata_are_bounded_without_error_body(self):
        body = completion(model='x' * 1000, usage=dict(prompt_tokens=-1,
            completion_tokens=True, total_tokens=2 ** 100, private_text='secret'))
        with fake_server(body) as (endpoint, _):
            _, metadata = LocalShadowAnalyzer(endpoint, 'request-model')(
                ShadowInput.model_validate(fixture()['input']))
        self.assertIsNone(metadata['model'])
        self.assertEqual(metadata['requested_model'], 'request-model')
        self.assertEqual(metadata['usage'], {})
        self.assertNotIn('secret', json.dumps(metadata))

    def test_local_cli_waits_for_backoff_and_records_model_comparison(self):
        by_id = {case['input']['target']['id']: case['draft'] for case in get_suite('campus-v1')}
        calls = []

        def respond(request):
            calls.append(request)
            if len(calls) == 1:
                return 503, b'private temporary error'
            sent = json.loads(request['body'])
            source = json.loads(sent['messages'][1]['content'])
            draft = by_id[source['target']['id']]
            if draft['deadline']:
                draft['deadline']['at'] = datetime.fromisoformat(
                    draft['deadline']['at']).astimezone(timezone.utc).isoformat()
            return completion(choices=[dict(finish_reason='stop', message=dict(
                content=json.dumps(draft, ensure_ascii=False)))])

        with tempfile.TemporaryDirectory() as root, fake_server(respond) as (endpoint, _):
            output = Path(root) / 'local-report'
            completed = subprocess.run([sys.executable, 'scripts/evaluate_shadow.py',
                '--adapter', 'local', '--endpoint', endpoint, '--model', 'fake-requested',
                '--output', str(output)], cwd=Path(__file__).resolve().parents[1],
                capture_output=True, text=True, encoding='utf-8', timeout=20)
            self.assertEqual(completed.returncode, 0, completed.stderr)
            report = json.loads((output / 'report.json').read_text(encoding='utf-8'))
        self.assertTrue(report['completed'])
        self.assertTrue(report['model_evaluated'])
        self.assertEqual(report['evaluation_type'], 'local_model_comparison')
        self.assertEqual(report['total_claims'], 13)
        self.assertEqual(report['counts']['succeeded'], 12)
        self.assertEqual(report['counts']['retry_wait'], 0)
        self.assertEqual(report['structured']['outputs'], 12)
        self.assertEqual(report['model_comparison']['disposition_differences'], [])
        self.assertEqual(len(calls), 13)
        self.assertEqual(report['attempts'][0]['error_code'], 'model_http_error')
        self.assertNotIn('private temporary error', json.dumps(report))

    def test_local_cli_without_any_model_output_does_not_claim_model_evaluation(self):
        with tempfile.TemporaryDirectory() as root, fake_server(
                b'private failure', status=503) as (endpoint, requests):
            output = Path(root) / 'failed-local-report'
            completed = subprocess.run([sys.executable, 'scripts/evaluate_shadow.py',
                '--adapter', 'local', '--endpoint', endpoint, '--model', 'fake-requested',
                '--output', str(output)], cwd=Path(__file__).resolve().parents[1],
                capture_output=True, text=True, encoding='utf-8', timeout=20)
            self.assertEqual(completed.returncode, 1, completed.stderr)
            report = json.loads((output / 'report.json').read_text(encoding='utf-8'))
        self.assertTrue(report['completed'])
        self.assertFalse(report['model_evaluated'])
        self.assertEqual(report['evaluation_type'], 'local_model_attempt')
        self.assertEqual(report['attempted_jobs'], 12)
        self.assertEqual(report['model_output_jobs'], 0)
        self.assertEqual(report['counts']['failed'], 12)
        self.assertEqual(report['counts']['succeeded'], 0)
        self.assertEqual(report['total_claims'], 36)
        self.assertEqual(len(requests), 36)
        self.assertNotIn('private failure', json.dumps(report))


if __name__ == '__main__':
    unittest.main()
