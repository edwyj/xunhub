"""Long-lived helper process tests; no real client, files or keys."""
import io
import json
import struct
import tempfile
import unittest
from pathlib import Path

from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from xunhub.media_helper import MediaHelper
from xunhub.wechat_media import serve

KEY = '0123456789abcdef'


def v2(plain, aes=KEY, xor=0x88):
    padder = padding.PKCS7(128).padder()
    padded = padder.update(plain[:1024]) + padder.finalize()
    encryptor = Cipher(algorithms.AES(aes.encode()), modes.ECB()).encryptor()
    ciphertext = encryptor.update(padded) + encryptor.finalize()
    rest = plain[1024:-64]
    tail = bytes(b ^ xor for b in plain[-64:])
    header = b'\x07\x08\x56\x32\x08\x07' + struct.pack('<LL', 1024, 64) + b'\x00'
    return header + ciphertext + rest + tail


class FakeSource:
    def __init__(self):
        self.calls = 0

    def resolve(self, probe):
        self.calls += 1
        return KEY, 0x88


class ServeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.account = Path(self.tmp.name, 'account')
        self.attach = self.account / 'msg' / 'attach' / ('a' * 32) / '2026-11' / 'Img'
        self.attach.mkdir(parents=True)
        self.dat = self.attach / ('b' * 32 + '.dat')
        self.dat.write_bytes(v2(b'\xff\xd8\xff' + b'\x00' * 1200 + b'\xff\xd9'))
        self.out_root = Path(self.tmp.name, 'out')
        self.out_root.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def test_two_requests_use_one_key_source_instance(self):
        source = FakeSource()
        out = self.out_root
        stdin = io.StringIO(
            json.dumps({'dat': str(self.dat), 'out': str(out / 'one.bin')}) + '\n'
            + json.dumps({'dat': str(self.dat), 'out': str(out / 'two.bin')}) + '\n')
        stdout = io.StringIO()
        serve(self.account, instream=stdin, outstream=stdout, key_source=source,
              out_root=self.out_root)
        lines = [json.loads(line) for line in stdout.getvalue().splitlines()]
        self.assertEqual([line['status'] for line in lines], ['ok', 'ok'])
        self.assertEqual(source.calls, 2)  # key caching lives inside the source
        self.assertTrue((out / 'one.bin').exists() and (out / 'two.bin').exists())

    def test_names_action_uses_injected_loader(self):
        stdin = io.StringIO(json.dumps({'action': 'names'}) + '\n')
        stdout = io.StringIO()
        serve(self.account, instream=stdin, outstream=stdout, key_source=FakeSource(),
              out_root=self.out_root,
              names_loader=lambda account, md5s: {'a' * 32: {'file_name': 'x_h.dat',
                                                       'container': 'b' * 32},
                                            'c' * 32: {'file_name': 'y_h.dat',
                                                       'container': 'b' * 32}})
        line = json.loads(stdout.getvalue().splitlines()[0])
        self.assertEqual(line['status'], 'ok')
        self.assertEqual(line['bindings']['a' * 32]['file_name'], 'x_h.dat')
        self.assertEqual(len(line['bindings']), 2)

    def test_names_filter_limits_response(self):
        stdin = io.StringIO(json.dumps({'action': 'names', 'md5s': ['a' * 32]}) + '\n')
        stdout = io.StringIO()
        serve(self.account, instream=stdin, outstream=stdout, key_source=FakeSource(),
              out_root=self.out_root,
              names_loader=lambda account, md5s: {'a' * 32: {'file_name': 'x_h.dat',
                                                       'container': 'b' * 32},
                                            'c' * 32: {'file_name': 'y_h.dat',
                                                       'container': 'b' * 32}})
        line = json.loads(stdout.getvalue().splitlines()[0])
        self.assertEqual(list(line['bindings']), ['a' * 32])

    def test_bad_request_does_not_stop_the_loop(self):
        source = FakeSource()
        stdin = io.StringIO('not-json\n'
                            + json.dumps({'dat': str(self.dat), 'out': str(self.out_root / 'x.bin')}) + '\n')
        stdout = io.StringIO()
        serve(self.account, instream=stdin, outstream=stdout, key_source=source,
              out_root=self.out_root)
        lines = [json.loads(line) for line in stdout.getvalue().splitlines()]
        self.assertEqual(lines[0]['status'], 'invalid_request')
        self.assertEqual(lines[1]['status'], 'ok')


class FakeWorker:
    def __init__(self, response=None, error=None):
        self.response = response or {'status': 'ok', 'bytes': 1}
        self.error = error
        self.requests = []
        self.closed = False

    def request(self, payload):
        if self.error:
            raise RuntimeError('fictional')
        self.requests.append(payload)
        return self.response

    def close(self, force=False):
        self.closed = True


class HelperTests(unittest.TestCase):
    def test_worker_is_started_once_and_reused(self):
        created = []

        def factory(account):
            worker = FakeWorker()
            created.append(worker)
            return worker

        helper = MediaHelper(Path('.'), worker_factory=factory)
        helper.request(Path('a.dat'), Path('out.bin'))
        helper.request(Path('b.dat'), Path('out.bin'))
        self.assertEqual(len(created), 1)
        self.assertEqual(len(created[0].requests), 2)
        helper.close()
        self.assertTrue(created[0].closed)

    def test_failed_request_restarts_worker(self):
        created = []

        def factory(account):
            worker = FakeWorker(error=len(created) == 0)
            created.append(worker)
            return worker

        helper = MediaHelper(Path('.'), worker_factory=factory)
        with self.assertRaises(RuntimeError):
            helper.request(Path('a.dat'), Path('out.bin'))
        helper.request(Path('a.dat'), Path('out.bin'))
        self.assertEqual(len(created), 2)
        helper.close()


if __name__ == '__main__':
    unittest.main()
