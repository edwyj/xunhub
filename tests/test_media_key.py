"""Image key derivation/scanning and helper CLI tests with fake process memory."""
import hashlib
import io
import json
import struct
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from xunhub import wechat_media
from xunhub.media_key import ImageKeySource, derive_image_key, derive_xor_key

KEY = '0123456789abcdef'


def encrypt_block(plain16, key=KEY):
    encryptor = Cipher(algorithms.AES(key.encode()), modes.ECB()).encryptor()
    return encryptor.update(plain16) + encryptor.finalize()


def probe_for(magic=b'\xff\xd8\xff', key=KEY):
    return encrypt_block(magic + b'\x00' * 13, key)


class FakeKernel:
    def __init__(self, memory, *, identity=(1234, 56.0), readable=True):
        self.memory = memory
        self.identity = identity
        self.readable = readable
        self.region_calls = 0

    def open_process(self, access, pid):
        return 1 if self.readable else 0

    def handle_identity(self, handle):
        return self.identity[0], self.identity[1], 'Weixin.exe'

    def regions(self, handle):
        self.region_calls += 1
        yield 0x10000, len(self.memory), 0x1000, 0x04

    def read_memory(self, handle, base, size):
        offset = base - 0x10000
        return self.memory[offset:offset + size]

    def close_handle(self, handle):
        pass


def processes(identity=(1234, 56.0)):
    return [dict(pid=identity[0], ppid=1, name='Weixin.exe', create_time=identity[1])]


class FakeClock:
    def __init__(self, now=1000.0):
        self.now = now

    def __call__(self):
        return self.now


class DerivationTests(unittest.TestCase):
    def test_vector_matches_reference_formula(self):
        aes, xor = derive_image_key(123456789, 'wxid_abc')
        self.assertEqual(aes, hashlib.md5(b'123456789wxid_abc').hexdigest()[:16])
        self.assertEqual(xor, 123456789 & 0xFF)

    def test_invalid_inputs_are_rejected(self):
        with self.assertRaises(ValueError):
            derive_image_key(0, 'wxid')
        with self.assertRaises(ValueError):
            derive_image_key(1, '')

    def test_xor_key_from_thumbnail_tail(self):
        with tempfile.TemporaryDirectory() as tmp:
            attached = Path(tmp, 'msg', 'attach', 'a' * 32, '2026-11', 'Img')
            attached.mkdir(parents=True)
            for index in range(3):
                # plaintext JPEG tail FF D9, XORed with 0x2A
                (attached / f'{index:032x}_t.dat').write_bytes(bytes([0xFF ^ 0x2A, 0xD9 ^ 0x2A]))
            self.assertEqual(derive_xor_key(Path(tmp)), 0x2A)

    def test_xor_key_default_without_templates(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(derive_xor_key(Path(tmp)), 0x88)


class ScanTests(unittest.TestCase):
    def test_scan_finds_planted_key(self):
        memory = b'\x00' * 64 + b' junk ' + (KEY + 'x' * 16).encode() + b' ' + b'x' * 64
        source = ImageKeySource(Path('.'), kernel=FakeKernel(memory), processes=processes,
                                clock=FakeClock())
        found = source.resolve(probe_for())
        self.assertEqual(found[0], KEY)

    def test_scan_ignores_keys_that_fail_the_probe(self):
        memory = b'\x00' * 32 + b'ffffffffffffffffffffffffffffffff' + b'\x00' * 32
        source = ImageKeySource(Path('.'), kernel=FakeKernel(memory), processes=processes,
                                clock=FakeClock())
        self.assertIsNone(source.resolve(probe_for()))

    def test_timeout_returns_none(self):
        clock = FakeClock()
        source = ImageKeySource(Path('.'), kernel=FakeKernel(b'\x00' * 64), processes=processes,
                                clock=clock, timeout=0.0)
        self.assertIsNone(source.resolve(probe_for()))

    def test_failure_is_rate_limited_until_forced(self):
        kernel = FakeKernel(b'\x00' * 64)
        clock = FakeClock()
        source = ImageKeySource(Path('.'), kernel=kernel, processes=processes,
                                clock=clock, retry_seconds=600.0)
        self.assertIsNone(source.resolve(probe_for()))
        first = kernel.region_calls
        self.assertIsNone(source.resolve(probe_for()))
        self.assertEqual(kernel.region_calls, first)
        clock.now += 601
        self.assertIsNone(source.resolve(probe_for()))
        self.assertGreater(kernel.region_calls, first)
        before = kernel.region_calls
        source.resolve(probe_for(), force=True)
        self.assertGreater(kernel.region_calls, before)

    def test_process_change_invalidates_cached_key(self):
        memory = b'\x00' * 32 + b' ' + (KEY + 'x' * 16).encode() + b' ' + b'\x00' * 32
        kernel = FakeKernel(memory)
        source = ImageKeySource(Path('.'), kernel=kernel, processes=processes,
                                clock=FakeClock())
        self.assertEqual(source.resolve(probe_for())[0], KEY)
        kernel.identity = (999, 99.0)
        source._processes = lambda: processes((999, 99.0))
        self.assertEqual(source.resolve(probe_for())[0], KEY)


class HelperTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.account = Path(self.tmp.name, 'account')
        self.attach = self.account / 'msg' / 'attach' / ('a' * 32) / '2026-11' / 'Img'
        self.attach.mkdir(parents=True)
        self.out_root = Path(self.tmp.name, 'out')
        self.out_root.mkdir()
        self.dat = self.attach / ('b' * 32 + '.dat')
        plain = b'\xff\xd8\xff' + b'\x00' * 1200 + b'\xff\xd9'
        ciphertext = self._v2(plain)
        self.dat.write_bytes(ciphertext)
        self.plain = plain

    def tearDown(self):
        self.tmp.cleanup()

    @staticmethod
    def _v2(plain, key=KEY, xor=0x88):
        padder = padding.PKCS7(128).padder()
        padded = padder.update(plain[:1024]) + padder.finalize()
        encryptor = Cipher(algorithms.AES(key.encode()), modes.ECB()).encryptor()
        ciphertext = encryptor.update(padded) + encryptor.finalize()
        rest = plain[1024:-64]
        tail = bytes(b ^ xor for b in plain[-64:])
        header = b'\x07\x08\x56\x32\x08\x07' + struct.pack('<LL', 1024, 64) + b'\x00'
        return header + ciphertext + rest + tail

    def test_run_decrypt_writes_plain_image_and_not_the_key(self):
        out = self.out_root / 'media.bin'
        stream = io.StringIO()
        with redirect_stdout(stream):
            result = wechat_media.run_decrypt(self.account, self.dat, out, out_root=self.out_root,
                                              keys=(KEY, 0x88))
            print(json.dumps(result))
        self.assertEqual(result['status'], 'ok')
        self.assertEqual(out.read_bytes(), self.plain)
        self.assertNotIn(KEY, stream.getvalue())

    def test_run_decrypt_reports_key_unavailable(self):
        out = self.out_root / 'media.bin'
        result = wechat_media.run_decrypt(self.account, self.dat, out, out_root=self.out_root,
                                          keys=None, key_resolver=lambda probe: None)
        self.assertEqual(result['status'], 'key_unavailable')
        self.assertFalse(out.exists())

    def test_key_scan_failure_maps_to_key_unavailable(self):
        from xunhub.media_key import KeyScanError

        def resolver(probe):
            raise KeyScanError('wechat_process_not_found')

        out = self.out_root / 'media.bin'
        result = wechat_media.run_decrypt(self.account, self.dat, out, out_root=self.out_root,
                                          keys=None, key_resolver=resolver)
        self.assertEqual(result['status'], 'key_unavailable')

    def test_dat_outside_account_is_rejected(self):
        outside = Path(self.tmp.name, 'outside.dat')
        outside.write_bytes(self.dat.read_bytes())
        result = wechat_media.run_decrypt(self.account, outside, self.out_root / 'x.bin',
                                          out_root=self.out_root, keys=(KEY, 0x88))
        self.assertEqual(result['status'], 'invalid_path')

    def test_out_outside_root_is_rejected(self):
        result = wechat_media.run_decrypt(self.account, self.dat, Path(self.tmp.name, 'escape.bin'),
                                          out_root=self.out_root, keys=(KEY, 0x88))
        self.assertEqual(result['status'], 'invalid_path')


if __name__ == '__main__':
    unittest.main()
