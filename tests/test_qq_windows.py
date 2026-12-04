"""Fictional memory and injected process inventory; never inspect a client."""
import hashlib
import hmac
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch

from xunhub.qq_windows import KeySourceError, WindowsQQKeySource


RAW = bytes(range(32))
OTHER = bytes(range(32, 64))
SALT = bytes(range(64, 80))
ANCHOR = b'\x09HMAC_SHA1'
PASSWORD = b'#AbcDEF12345@xyz'


def page(raw=RAW, salt=SALT):
    data = salt + bytes(4032) + bytes(range(16))
    mac_key = hashlib.pbkdf2_hmac('sha512', raw,
        bytes(value ^ 0x3a for value in salt), 2, dklen=32)
    return data + hmac.new(mac_key, data[16:] + struct.pack('<I', 1), hashlib.sha1).digest() + bytes(12)


def process(pid=321, created=10.0, **changes):
    return dict(pid=pid, name='QQ.exe', create_time=created,
                exe=r'C:\Program Files\Tencent\QQNT\QQ.exe', cmdline=['QQ.exe'], **changes)


class Memory:
    def __init__(self, raw=RAW, *, size=4096, literal=True):
        self.base, self.data = 0x10000, bytearray(size)
        self.identity = (321, 10.0, 'QQ.exe')
        self.opened, self.closed, self.reads = [], [], []
        self.region_calls = 0
        self.error = None
        if literal:
            self.put(80, b"x'" + raw.hex().encode() + SALT.hex().encode() + b"'")

    def put(self, offset, value):
        self.data[offset:offset + len(value)] = value

    def open_process(self, access, pid):
        self.opened.append((access, pid))
        return 123

    def close_handle(self, handle):
        self.closed.append(handle)

    def handle_identity(self, handle):
        return self.identity

    def regions(self, handle):
        self.region_calls += 1
        yield self.base, len(self.data), 0x1000, 0x04

    def read_memory(self, handle, address, size):
        self.reads.append((address, size))
        if self.error:
            raise self.error
        offset = address - self.base
        return bytes(self.data[offset:offset + size])


class QQWindowsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.account = Path(self.temp.name) / '10001'
        self.account.mkdir()
        self.memory = Memory()
        self.rows = [process(), process(pid=322, created=10.1)]
        self.rows[1]['cmdline'] = ['QQ.exe', '--type=renderer']

    def source(self, **kwargs):
        return WindowsQQKeySource(self.account, _kernel=self.memory,
                                  _processes=lambda: self.rows, **kwargs)

    def test_construction_does_not_probe_and_scan_uses_only_read_query_permissions(self):
        source = self.source()
        self.assertEqual(self.memory.opened, [])
        key = source.key_for(page())
        self.assertEqual(key.raw_key, RAW)
        self.assertEqual(self.memory.opened, [(0x0400 | 0x0010, 321)])
        self.assertEqual(self.memory.closed, [123])
        self.assertEqual(list(self.account.iterdir()), [])

    def test_hmac_anchor_derives_password_with_4000_rounds(self):
        self.memory = Memory(literal=False)
        self.memory.put(64, PASSWORD)
        self.memory.put(129, ANCHOR)
        raw = hashlib.pbkdf2_hmac('sha512', PASSWORD, SALT, 4000, dklen=32)
        self.assertEqual(self.source().key_for(page(raw)).raw_key, raw)

    def test_salt_mismatched_literal_cannot_supply_a_key(self):
        self.memory.put(80, b"x'" + RAW.hex().encode() + bytes(16).hex().encode() + b"'")
        with self.assertRaisesRegex(KeySourceError, '^qq_key_unavailable$'):
            self.source().key_for(page())

    def test_literal_and_anchor_neighborhood_cross_chunk_boundaries(self):
        for mode in ('literal', 'anchor_before', 'anchor_after'):
            with self.subTest(mode=mode):
                self.memory = Memory(size=1024 * 1024 + 4096, literal=False)
                if mode == 'literal':
                    self.memory.put(1024 * 1024 - 13,
                        b"X'" + RAW.hex().upper().encode() + SALT.hex().upper().encode() + b"'")
                    raw = RAW
                else:
                    boundary = 1024 * 1024
                    self.memory.put(boundary + (1 if mode == 'anchor_after' else -127), ANCHOR)
                    self.memory.put(boundary + (-64 if mode == 'anchor_after' else 64), PASSWORD)
                    raw = hashlib.pbkdf2_hmac('sha512', PASSWORD, SALT, 4000, dklen=32)
                self.assertEqual(self.source().key_for(page(raw)).raw_key, raw)
                self.assertLessEqual(max(size for _, size in self.memory.reads), 1024 * 1024)

    def test_cache_revalidates_handle_identity_page_and_process_creation(self):
        source = self.source()
        source.key_for(page())
        reads = len(self.memory.reads)
        source.key_for(page())
        self.assertEqual(len(self.memory.reads), reads)
        self.assertEqual(len(self.memory.opened), 2)
        self.memory.identity = (321, 20.0, 'QQ.exe')
        with self.assertRaisesRegex(KeySourceError, '^qq_process_changed$'):
            source.key_for(page())
        self.rows[0]['create_time'] = 20.0
        self.memory.put(80, b"x'" + OTHER.hex().encode() + SALT.hex().encode() + b"'")
        self.assertEqual(source.key_for(page(OTHER)).raw_key, OTHER)
        self.assertGreater(len(self.memory.reads), reads)

    def test_hmac_cache_failure_rescans_and_new_salt_cannot_reuse_old_key(self):
        source = self.source()
        source.key_for(page())
        self.memory.put(80, b"x'" + OTHER.hex().encode() + SALT.hex().encode() + b"'")
        self.assertEqual(source.key_for(page(OTHER)).raw_key, OTHER)
        with self.assertRaisesRegex(KeySourceError, '^qq_key_unavailable$'):
            source.key_for(page(OTHER, bytes(range(80, 96))))

    def test_only_one_official_main_is_allowed_before_memory_access(self):
        variants = [([], 'qq_process_not_found'),
                    ([process(), process(pid=999)], 'qq_process_ambiguous')]
        for value, code in variants:
            with self.subTest(code=code):
                self.rows = value
                with self.assertRaisesRegex(KeySourceError, '^' + code + '$'):
                    self.source().key_for(page())
        for field, value in [('exe', r'C:\private\QQ.exe'),
                             ('exe', r'C:\Program Files\Tencent\QQNT-evil\QQ.exe'),
                             ('cmdline', ['QQ.exe', '--type=gpu-process'])]:
            self.rows = [process()]
            self.rows[0][field] = value
            with self.subTest(field=field), self.assertRaises(KeySourceError):
                self.source().key_for(page())
        self.assertEqual(self.memory.opened, [])

    def test_invalid_process_and_open_handle_identity_fail_before_memory_query(self):
        for created in (float('nan'), float('inf'), True, 0):
            self.rows = [process(created=created)]
            with self.subTest(created=created), self.assertRaises(KeySourceError):
                self.source().key_for(page())
        self.assertEqual(self.memory.opened, [])
        self.rows = [process()]
        for identity in ((999, 10.0, 'QQ.exe'), (321, 20.0, 'QQ.exe'),
                         (321, 10.0, 'not-QQ.exe'), (321, float('nan'), 'QQ.exe')):
            self.memory.identity = identity
            with self.subTest(identity=identity), self.assertRaisesRegex(KeySourceError, '^qq_process_changed$'):
                self.source().key_for(page())
        self.assertEqual(self.memory.region_calls, 0)
        self.assertEqual(self.memory.reads, [])

    def test_process_changed_after_scan_is_never_cached_or_returned(self):
        source = self.source()
        calls = 0
        def inventory():
            nonlocal calls
            calls += 1
            return [process(created=10.0 if calls == 1 else 20.0)]
        source._processes = inventory
        with self.assertRaisesRegex(KeySourceError, '^qq_process_changed$'):
            source.key_for(page())
        self.assertEqual(self.memory.closed, [123])

    def test_byte_candidate_and_time_budgets_fail_closed_and_close_handles(self):
        self.memory = Memory(size=4096, literal=False)
        self.memory.put(80, b"x'" + OTHER.hex().encode() + SALT.hex().encode() + b"'")
        self.memory.put(300, b"x'" + RAW.hex().encode() + SALT.hex().encode() + b"'")
        with self.assertRaisesRegex(KeySourceError, '^qq_key_scan_limit$'):
            self.source(_max_candidates=1).key_for(page())
        self.assertEqual(self.memory.closed, [123])
        self.memory = Memory(size=4096)
        with self.assertRaisesRegex(KeySourceError, '^qq_key_scan_limit$'):
            self.source(_max_bytes=64).key_for(page())
        self.assertLessEqual(sum(size for _, size in self.memory.reads), 64)
        self.assertEqual(self.memory.closed, [123])
        self.memory = Memory()
        ticks = iter([0.0, 0.0, 41.0])
        with self.assertRaisesRegex(KeySourceError, '^qq_key_scan_timeout$'):
            self.source(_clock=lambda: next(ticks)).key_for(page())
        self.assertEqual(self.memory.closed, [123])

    def test_invalid_budgets_account_paths_and_page_fail_before_process_access(self):
        for option in ({'_timeout': 41}, {'_timeout': float('nan')}, {'_timeout': True},
                       {'_max_bytes': 2 * 1024**3 + 1}, {'_max_candidates': 1201}):
            with self.subTest(option=option), self.assertRaises(KeySourceError):
                self.source(**option)
        for account in (self.account.parent, self.account / '..' / '10001'):
            with self.subTest(kind='account'), self.assertRaises(KeySourceError):
                WindowsQQKeySource(account, _kernel=self.memory, _processes=lambda: self.rows)
        with self.assertRaises(KeySourceError):
            self.source().key_for(b'short')
        self.assertEqual(self.memory.opened, [])

    def test_os_errors_never_leak_material_and_always_close_handle(self):
        self.memory.error = PermissionError('private-key-and-account-path')
        with self.assertRaisesRegex(KeySourceError, '^qq_memory_scan_failed$') as caught:
            self.source().key_for(page())
        self.assertNotIn('private', str(caught.exception))
        self.assertEqual(self.memory.closed, [123])
        self.memory = Memory()
        def identity(handle):
            raise OSError('private-key-and-account-path')
        self.memory.handle_identity = identity
        with self.assertRaisesRegex(KeySourceError, '^qq_process_identity_failed$'):
            self.source().key_for(page())
        self.assertEqual(self.memory.reads, [])
        self.assertEqual(self.memory.closed, [123])

    def test_guard_and_uncommitted_memory_is_not_read(self):
        self.memory.regions = lambda handle: iter([
            (self.memory.base, 4096, 0x1000, 0x104),
            (self.memory.base, 4096, 0x2000, 0x04)])
        with self.assertRaisesRegex(KeySourceError, '^qq_key_unavailable$'):
            self.source().key_for(page())
        self.assertEqual(self.memory.reads, [])


if __name__ == '__main__':
    unittest.main()
