"""Only fictional process memory; never inspect a real client."""
import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cryptography.hazmat.primitives import hashes, hmac
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

from xunhub.wechat_crypto import verify_page_key as authenticate_page
from xunhub.wechat_windows import (CONFIG_CIPHER_NAME, CONFIG_XOR_MASK,
                                   KeySourceError, WindowsKeySource,
                                   _parse_config_blob)


RAW = bytes(range(32))
OTHER = bytes(range(32, 64))
SALT = b'S' * 16


def page(raw=RAW, salt=SALT):
    return salt + raw + bytes(4096 - 48)


def verify(first, key):
    return key.raw_key == first[16:48] and key.salt == first[:16]


class Memory:
    def __init__(self, raw=RAW, *, boundary=False):
        self.base = 0x10000
        self.data = bytearray(2 * 1024 * 1024 + 1024)
        self.opened, self.closed, self.read_sizes = [], [], []
        self.identity = (321, 10.0, 'Weixin.exe')
        self.region_calls = 0
        self.error = None
        needle = self.base + ((1024 * 1024 - 7) if boundary else 100)
        node = self.base + 2 * 1024 * 1024
        config, objdata = self.base + 500, self.base + 1000
        self.put(needle, CONFIG_CIPHER_NAME)
        self.put(node + 0x10, struct.pack('<QQ', needle, len(CONFIG_CIPHER_NAME)))
        self.put(node + 0x28, struct.pack('<Q', config))
        plain = b"PRAGMA key=x'" + raw.hex().encode() + b"'"
        encoded = bytes(value ^ CONFIG_XOR_MASK[i % len(CONFIG_XOR_MASK)]
                        for i, value in enumerate(plain))
        self.put(config + 0x90, struct.pack('<QQ', objdata, len(encoded)))
        self.put(objdata, encoded)

    def put(self, address, value):
        offset = address - self.base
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
        self.read_sizes.append(size)
        if self.error:
            raise self.error
        start = address - self.base
        return bytes(self.data[max(0, start):max(0, start) + size])


class KeySourceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.account = Path(self.temp.name) / 'fictional-account'
        self.storage = self.account / 'db_storage'
        self.storage.mkdir(parents=True)
        self.path = self.storage / 'message_0.db'
        self.path.write_bytes(b'fictional placeholder')
        self.identities = [dict(pid=321, ppid=1, name='Weixin.exe', create_time=10.0),
                           dict(pid=322, ppid=321, name='Weixin.exe', create_time=10.1)]
        self.memory = Memory()
        self.patcher = patch('xunhub.wechat_windows.verify_page_key', side_effect=verify)
        self.patcher.start()
        self.addCleanup(self.patcher.stop)

    def source(self, **kwargs):
        return WindowsKeySource(self.account, _kernel=self.memory,
                                _processes=lambda: self.identities, **kwargs)

    def test_only_read_permissions_and_handle_closed_after_success(self):
        found = self.source().keys_for({self.path: page()})
        self.assertEqual(found[self.path].raw_key, RAW)
        self.assertEqual(self.memory.opened, [(0x0010 | 0x0400, 321)])
        self.assertEqual(self.memory.closed, [123])
        self.assertLessEqual(max(self.memory.read_sizes), 1024 * 1024)

    def test_same_process_reuses_in_memory_keys_without_opening(self):
        source = self.source()
        first = source.keys_for({self.path: page()})
        self.assertEqual(source.keys_for({self.path: page()}), first)
        self.assertEqual(len(self.memory.opened), 1)
        self.assertEqual(list(self.account.rglob('*')), [self.storage, self.path])

    def test_same_pid_new_creation_invalidates_memory_cache(self):
        source = self.source()
        source.keys_for({self.path: page()})
        self.identities[0]['create_time'] = 20.0
        self.memory = Memory(OTHER)
        self.memory.identity = (321, 20.0, 'Weixin.exe')
        source._kernel = self.memory
        self.assertEqual(source.keys_for({self.path: page(OTHER)})[self.path].raw_key, OTHER)
        self.assertEqual(len(self.memory.opened), 1)

    def test_hmac_failure_invalidates_candidates_and_scans_again(self):
        source = self.source()
        source.keys_for({self.path: page()})
        self.memory = Memory(OTHER)
        source._kernel = self.memory
        self.assertEqual(source.keys_for({self.path: page(OTHER)})[self.path].raw_key, OTHER)
        self.assertEqual(len(self.memory.opened), 1)

    def test_boundary_needle_is_found_without_region_sized_reads(self):
        self.memory = Memory(boundary=True)
        self.assertEqual(self.source().keys_for({self.path: page()})[self.path].raw_key, RAW)
        self.assertLessEqual(max(self.memory.read_sizes), 1024 * 1024)

    def test_pointer_pair_crossing_chunk_boundary_is_found(self):
        old = bytes(self.memory.data[2 * 1024 * 1024:2 * 1024 * 1024 + 0x50])
        self.memory.put(self.memory.base + 1024 * 1024 - 0x18, old)
        self.memory.put(self.memory.base + 2 * 1024 * 1024, bytes(0x50))
        self.assertEqual(self.source().keys_for({self.path: page()})[self.path].raw_key, RAW)

    def put_pointer_copies(self, count, *, offset=4096):
        pair = struct.pack('<QQ', self.memory.base + 100, len(CONFIG_CIPHER_NAME))
        for index in range(count):
            # Ordinary copies of the name pointer/length are not config nodes.
            self.memory.put(self.memory.base + offset + index * 0x60 + 0x10, pair)

    def test_valid_key_after_more_than_256_unrelated_pointer_copies(self):
        self.put_pointer_copies(300)
        found = self.source().keys_for({self.path: page()})
        self.assertEqual(found[self.path].raw_key, RAW)
        self.assertEqual(self.memory.closed, [123])

    def test_pointer_candidate_budget_is_bounded_and_fails_closed(self):
        self.put_pointer_copies(4097)
        source = self.source()
        with self.assertRaisesRegex(KeySourceError, '^wechat_memory_scan_limit$'):
            source.keys_for({self.path: page()})
        self.assertEqual(self.memory.read_sizes.count(0x50), 4096)
        self.assertEqual(source._keys, {})
        self.assertIsNone(source._candidates)
        self.assertEqual(self.memory.closed, [123])

    def test_authenticated_key_stops_before_later_pointer_budget_exhaustion(self):
        node = bytes(self.memory.data[2 * 1024 * 1024:2 * 1024 * 1024 + 0x50])
        self.memory.put(self.memory.base + 4096, node)
        self.memory.put(self.memory.base + 2 * 1024 * 1024, bytes(0x50))
        self.put_pointer_copies(4097, offset=8192)
        found = self.source().keys_for({self.path: page()})
        self.assertEqual(found[self.path].raw_key, RAW)
        self.assertEqual(self.memory.read_sizes.count(0x50), 1)

    def test_early_stop_waits_for_every_selected_page_to_authenticate(self):
        contact = self.storage / 'contact.db'
        contact.write_bytes(b'fictional')
        node = bytes(self.memory.data[2 * 1024 * 1024:2 * 1024 * 1024 + 0x50])
        self.memory.put(self.memory.base + 4096, node)
        # The first node authenticates message_0, while contact uses a later key.
        config, objdata = self.memory.base + 1500, self.memory.base + 2000
        literal = b"x'" + OTHER.hex().encode() + b"'"
        encoded = bytes(value ^ CONFIG_XOR_MASK[i % len(CONFIG_XOR_MASK)]
                        for i, value in enumerate(literal))
        self.memory.put(self.memory.base + 2 * 1024 * 1024 + 0x28,
                        struct.pack('<Q', config))
        self.memory.put(config + 0x90, struct.pack('<QQ', objdata, len(encoded)))
        self.memory.put(objdata, encoded)
        self.put_pointer_copies(300, offset=8192)
        found = self.source().keys_for({self.path: page(), contact: page(OTHER)})
        self.assertEqual(found[self.path].raw_key, RAW)
        self.assertEqual(found[contact].raw_key, OTHER)

    def test_wrong_key_after_pointer_copies_is_not_accepted(self):
        self.put_pointer_copies(300)
        source = self.source()
        with self.assertRaisesRegex(KeySourceError, '^wechat_keys_incomplete$'):
            source.keys_for({self.path: page(OTHER)})
        self.assertEqual(source._keys, {})
        self.assertIsNone(source._candidates)
        self.assertEqual(self.memory.closed, [123])

    def test_streaming_candidates_require_real_page_hmac(self):
        first = SALT + bytes(4096 - 16 - 64)
        mac_key = PBKDF2HMAC(algorithm=hashes.SHA512(), length=32,
                            salt=bytes(value ^ 0x3a for value in SALT),
                            iterations=2).derive(RAW)
        signature = hmac.HMAC(mac_key, hashes.SHA512())
        signature.update(first[16:] + struct.pack('<I', 1))
        first += signature.finalize()
        for tampered in (False, True):
            with self.subTest(tampered=tampered):
                self.memory = Memory()
                self.put_pointer_copies(300)
                source = self.source()
                selected = first if not tampered else first[:-1] + bytes([first[-1] ^ 1])
                with patch('xunhub.wechat_windows.verify_page_key', side_effect=authenticate_page):
                    if tampered:
                        with self.assertRaisesRegex(KeySourceError, '^wechat_keys_incomplete$'):
                            source.keys_for({self.path: selected})
                        self.assertEqual(source._keys, {})
                        self.assertIsNone(source._candidates)
                    else:
                        found = source.keys_for({self.path: selected})
                        self.assertEqual(found[self.path].raw_key, RAW)
                self.assertEqual(self.memory.closed, [123])

    def test_first_pass_name_anchor_budget_is_preserved(self):
        for index in range(257):
            self.memory.put(self.memory.base + 4096 + index * 0x40, CONFIG_CIPHER_NAME)
        with self.assertRaisesRegex(KeySourceError, '^wechat_memory_scan_limit$'):
            self.source().keys_for({self.path: page()})
        self.assertEqual(self.memory.read_sizes.count(0x50), 0)
        self.assertEqual(self.memory.closed, [123])

    def test_new_selected_file_reuses_or_refreshes_candidates(self):
        source = self.source()
        source.keys_for({self.path: page()})
        contact = self.storage / 'contact.db'
        contact.write_bytes(b'fictional')
        # A new database's key may only have appeared after the earlier scan.
        source._kernel = self.memory = Memory(OTHER)
        found = source.keys_for({self.path: page(), contact: page(OTHER)})
        self.assertEqual(found[contact].raw_key, OTHER)
        self.assertEqual(found[self.path].raw_key, RAW)
        self.assertEqual(len(self.memory.opened), 1)

    def test_fresh_partial_scan_does_not_scan_twice(self):
        contact = self.storage / 'contact.db'
        contact.write_bytes(b'fictional')
        with self.assertRaisesRegex(KeySourceError, '^wechat_keys_incomplete$'):
            self.source().keys_for({self.path: page(), contact: page(OTHER)})
        self.assertEqual(len(self.memory.opened), 1)

    def test_explicit_salt_uses_plaintext_header_mode(self):
        first = b'SQLite format 3\x00' + RAW + bytes(4096 - 48)
        literal = b"x'" + RAW.hex().encode() + SALT.hex().encode() + b"'"
        encoded = bytes(value ^ CONFIG_XOR_MASK[i % len(CONFIG_XOR_MASK)]
                        for i, value in enumerate(literal))
        self.memory.put(self.memory.base + 500 + 0x90,
                        struct.pack('<QQ', self.memory.base + 1000, len(encoded)))
        self.memory.put(self.memory.base + 1000, encoded)
        def explicit_verify(value, key):
            return key.raw_key == RAW and key.salt == SALT and key.plaintext_header
        with patch('xunhub.wechat_windows.verify_page_key', side_effect=explicit_verify):
            found = self.source().keys_for({self.path: first})
        self.assertTrue(found[self.path].plaintext_header)

    def test_unexpected_os_errors_are_hidden_and_handles_closed(self):
        self.memory.error = OSError('secret account and key should not escape')
        with self.assertRaisesRegex(KeySourceError, '^wechat_memory_scan_failed$') as caught:
            self.source().keys_for({self.path: page()})
        self.assertNotIn('secret', str(caught.exception))
        self.assertEqual(self.memory.closed, [123])

    def test_timeout_closes_handle(self):
        ticks = iter([0.0, 1.0, 61.0, 62.0])
        with self.assertRaisesRegex(KeySourceError, '^wechat_key_scan_timeout$'):
            self.source(_clock=lambda: next(ticks)).keys_for({self.path: page()})
        self.assertEqual(self.memory.closed, [123])

    def test_no_or_multiple_main_processes_fail_before_memory_access(self):
        for identities, code in [([], 'wechat_process_not_found'),
                                 ([self.identities[0], dict(pid=777, ppid=1,
                                   name='Weixin.exe', create_time=30.0)], 'wechat_process_ambiguous')]:
            self.identities = identities
            with self.subTest(code=code), self.assertRaisesRegex(KeySourceError, '^' + code + '$'):
                self.source().keys_for({self.path: page()})
        self.assertFalse(self.memory.opened)

    def test_open_denied_reports_code_without_os_details(self):
        self.memory.open_process = lambda *args: None
        with self.assertRaisesRegex(KeySourceError, '^wechat_process_access_denied$'):
            self.source().keys_for({self.path: page()})
        self.assertFalse(self.memory.closed)

    def test_handle_close_exception_is_sanitized(self):
        def close(handle):
            raise OSError('secret close detail')
        self.memory.close_handle = close
        with self.assertRaisesRegex(KeySourceError, '^wechat_process_handle_close_failed$'):
            self.source().keys_for({self.path: page()})

    def test_invalid_creation_time_does_not_open_a_process(self):
        for created in (float('nan'), float('inf'), True):
            self.identities[0]['create_time'] = created
            with self.subTest(created=created), self.assertRaisesRegex(
                    KeySourceError, '^wechat_process_identity_invalid$'):
                self.source().keys_for({self.path: page()})
        self.assertFalse(self.memory.opened)

    def test_missing_matching_key_fails_closed(self):
        with self.assertRaisesRegex(KeySourceError, '^wechat_keys_incomplete$'):
            self.source().keys_for({self.path: page(OTHER)})
        self.assertEqual(self.memory.closed, [123])

    def test_unselected_path_names_and_bad_pages_fail_before_scan(self):
        for path, first in [(self.account / 'message_0.db', page()),
                            (self.storage / 'session.db', page()),
                            (self.path, b'short'),
                            (self.storage / '..' / 'db_storage' / 'message_0.db', page())]:
            with self.subTest(path=path.name), self.assertRaises(KeySourceError):
                self.source().keys_for({path: first})
        self.assertFalse(self.memory.opened)

    def test_identity_changed_during_scan_discards_result(self):
        calls = 0
        def processes():
            nonlocal calls
            calls += 1
            return [dict(pid=321, ppid=1, name='Weixin.exe', create_time=float(calls))]
        self.memory.identity = (321, 1.0, 'Weixin.exe')
        source = WindowsKeySource(self.account, _kernel=self.memory, _processes=processes)
        with self.assertRaisesRegex(KeySourceError, '^wechat_process_changed$'):
            source.keys_for({self.path: page()})
        self.assertEqual(self.memory.closed, [123])

    def test_open_handle_identity_mismatch_is_rejected_before_any_memory_query(self):
        for identity in [(999, 10.0, 'Weixin.exe'), (321, 20.0, 'Weixin.exe'),
                         (321, 10.0, 'unrelated.exe'), (321, float('nan'), 'Weixin.exe')]:
            with self.subTest(identity=identity):
                self.memory = Memory()
                self.memory.identity = identity
                with self.assertRaisesRegex(KeySourceError, '^wechat_process_changed$'):
                    self.source().keys_for({self.path: page()})
                self.assertEqual(self.memory.region_calls, 0)
                self.assertEqual(self.memory.read_sizes, [])
                self.assertEqual(self.memory.closed, [123])

    def test_handle_identity_query_error_is_sanitized_before_memory_scan(self):
        def identity(handle):
            raise PermissionError('fictional-private-process-path')
        self.memory.handle_identity = identity
        with self.assertRaisesRegex(KeySourceError, '^wechat_process_identity_failed$') as caught:
            self.source().keys_for({self.path: page()})
        self.assertNotIn('private', str(caught.exception))
        self.assertEqual(self.memory.region_calls, 0)
        self.assertEqual(self.memory.read_sizes, [])
        self.assertEqual(self.memory.closed, [123])

    def test_selected_file_os_error_is_sanitized_before_opening_process(self):
        source = self.source()
        with patch.object(Path, 'is_file', side_effect=PermissionError('fictional-private-account-path')):
            with self.assertRaisesRegex(KeySourceError, '^wechat_selected_pages_invalid$') as caught:
                source.keys_for({self.path: page()})
        self.assertNotIn('private', str(caught.exception))
        self.assertEqual(self.memory.opened, [])

    def test_selected_storage_os_error_is_sanitized_before_opening_process(self):
        with patch.object(Path, 'is_dir', side_effect=PermissionError('fictional-private-account-path')):
            with self.assertRaisesRegex(KeySourceError, '^wechat_selected_path_invalid$') as caught:
                self.source()
        self.assertNotIn('private', str(caught.exception))
        self.assertEqual(self.memory.opened, [])


class ConfigBlobTests(unittest.TestCase):
    def test_explicit_salt_and_duplicate_raw_candidates_are_preserved(self):
        literal = b"x'" + RAW.hex().encode() + SALT.hex().encode() + b"'"
        blob = bytes(value ^ CONFIG_XOR_MASK[i % len(CONFIG_XOR_MASK)]
                     for i, value in enumerate(literal))
        self.assertIn((RAW, None), _parse_config_blob(blob))
        self.assertIn((RAW, SALT), _parse_config_blob(blob))

    def test_invalid_or_low_entropy_literals_are_rejected(self):
        literal = b"x'" + bytes(32).hex().encode() + b"'"
        blob = bytes(value ^ CONFIG_XOR_MASK[i % len(CONFIG_XOR_MASK)]
                     for i, value in enumerate(literal))
        self.assertEqual(_parse_config_blob(blob), set())
