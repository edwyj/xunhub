"""Idle sampling script tests; no real waiting and no real llama processes."""
import json
import runpy
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'scripts' / 'sample_idle.py'


def load():
    return runpy.run_path(str(SCRIPT))


class SampleIdleTests(unittest.TestCase):
    def test_one_sample_has_every_documented_field(self):
        module = load()
        row = module['sample_once'](queue_depth=2, last_batch_seconds=3.5, child_pids=[1, 2],
                                    power_plugged=True)
        self.assertEqual(set(row), {'timestamp', 'cpu_percent', 'rss_mib', 'model_children',
                                    'queue_depth', 'power_plugged', 'last_batch_seconds'})
        self.assertEqual(row['model_children'], 2)
        self.assertEqual(row['queue_depth'], 2)

    def test_minutes_above_the_cap_is_refused(self):
        module = load()
        with self.assertRaises(ValueError):
            module['parse_args'](['--minutes', '241', '--output', 'x.json'])
        with self.assertRaises(ValueError):
            module['parse_args'](['--minutes', '0', '--output', 'x.json'])

    def test_service_stats_reads_queue_and_last_batch(self):
        import json
        import threading
        from http.server import BaseHTTPRequestHandler, HTTPServer
        payload = json.dumps({'settings': {}, 'state': {'stats': {
            'digest': {'queue_depth': 3, 'last_seconds': 12.5}}}}).encode()

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *args):
                pass

        server = HTTPServer(('127.0.0.1', 0), Handler)
        thread = threading.Thread(target=server.handle_request, daemon=True)
        thread.start()
        module = load()
        stats = module['service_stats'](8767, port_override=server.server_port)
        server.server_close()
        self.assertEqual(stats, {'queue_depth': 3, 'last_batch_seconds': 12.5})

    def test_output_file_is_valid_json(self):
        import tempfile
        module = load()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'sample.json'
            module['write_report'](path, [module['sample_once'](queue_depth=0)])
            data = json.loads(path.read_text(encoding='utf-8'))
        self.assertEqual(len(data['samples']), 1)
        self.assertIn('summary', data)


if __name__ == '__main__':
    unittest.main()
