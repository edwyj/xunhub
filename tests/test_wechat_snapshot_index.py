"""Current-generation selection, including WCDB checkpoint header-only reset."""
import struct
from pathlib import Path
import sqlite3
import tempfile
import unittest

from xunhub.sqlite_wal import _checksum


def wal_and_index(*, frames=0, stale_tail=False):
    salts = b'abcdefgh'
    header = struct.pack('>4I', 0x377f0682, 3007000, 4096, 7) + salts
    rolling = _checksum(header, '<', (0, 0))
    wal = header + struct.pack('>II', *rolling)
    final = (0, 0)
    for n in range(frames):
        commit = 2 if n == frames - 1 else 0
        part = struct.pack('>II', n + 1, commit)
        page = bytes([n + 1]) * 4096
        rolling = _checksum(part + page, '<', rolling)
        wal += part + salts + struct.pack('>II', *rolling) + page
        final = rolling
    if stale_tail:
        wal += struct.pack('>II', 1, 3) + b'oldsalts' + b'\0' * (8 + 4096)
    first = struct.pack('<III', 3007000, 0, 9) + struct.pack('<BBH', 1, 0, 4096)
    first += struct.pack('<IIII', frames, 2, *final) + salts
    first += struct.pack('<II', *_checksum(first, '<', (0, 0)))
    return wal, first * 2 + struct.pack('<I', 0) + b'\0' * 36


class WalIndexTests(unittest.TestCase):
    def current(self, wal, shm):
        from xunhub.wechat_snapshot import current_wal
        return current_wal(wal, shm)

    def test_wcdb_empty_generation_ignores_old_physical_frames(self):
        wal, shm = wal_and_index(stale_tail=True)
        result = self.current(wal, shm)
        self.assertEqual(result.committed_frame_count, 0)
        self.assertEqual(dict(result.pages), {})

    def test_recovered_empty_index_may_not_have_learned_a_page_size(self):
        wal, shm = wal_and_index(stale_tail=True)
        header = bytearray(shm[:48])
        header[14:24] = b'\0' * 10
        header[40:48] = struct.pack('<II', *_checksum(bytes(header[:40]), '<', (0, 0)))
        result = self.current(wal, bytes(header) * 2 + shm[96:])
        self.assertEqual(result.committed_frame_count, 0)
        self.assertEqual(result.page_size, 4096)

    def test_only_indexed_committed_prefix_is_applied(self):
        wal, shm = wal_and_index(frames=2, stale_tail=True)
        result = self.current(wal, shm)
        self.assertEqual(result.committed_frame_count, 2)
        self.assertEqual(result.database_pages, 2)
        self.assertEqual(set(result.pages), {1, 2})

    def test_inconsistent_or_corrupt_index_never_falls_back_to_main(self):
        wal, shm = wal_and_index(frames=2)
        variants = [shm[:50], b'X' + shm[1:], shm[:48] + b'X' + shm[49:],
                    shm[:96] + struct.pack('<I', 3) + shm[100:]]
        for data in variants:
            with self.subTest(data_length=len(data)), self.assertRaises(ValueError):
                self.current(wal, data)
        with self.assertRaises(ValueError):
            self.current(wal[:-100], shm)

    def test_wal_and_shm_must_belong_to_same_generation(self):
        wal, shm = wal_and_index(frames=1)
        changed = bytearray(shm[:48]); changed[32] ^= 1
        changed[40:48] = struct.pack('<II', *_checksum(bytes(changed[:40]), '<', (0, 0)))
        with self.assertRaises(ValueError):
            self.current(wal, bytes(changed) * 2 + shm[96:])

    def test_actual_sqlite_index_reconstructs_a_committed_database(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'fiction.db'
            db = sqlite3.connect(path)
            try:
                db.execute('PRAGMA page_size=4096')
                db.execute('PRAGMA journal_mode=WAL')
                db.execute('PRAGMA wal_autocheckpoint=0')
                db.execute('CREATE TABLE evidence(value INTEGER)')
                db.execute('INSERT INTO evidence VALUES(42)')
                db.commit()
                parsed = self.current(Path(str(path)+'-wal').read_bytes(),
                                      Path(str(path)+'-shm').read_bytes())
                self.assertGreater(parsed.committed_frame_count, 0)
                base = path.read_bytes()
                rebuilt = bytearray(b''.join(parsed.pages.get(n, base[(n-1)*4096:n*4096])
                                            for n in range(1, parsed.database_pages+1)))
                rebuilt[18:20] = b'\x01\x01'
                memory = sqlite3.connect(':memory:')
                try:
                    memory.deserialize(rebuilt)
                    self.assertEqual(memory.execute('PRAGMA quick_check').fetchone()[0], 'ok')
                    self.assertEqual(memory.execute('SELECT value FROM evidence').fetchall(), [(42,)])
                finally:
                    memory.close()
            finally:
                db.close()


if __name__ == '__main__':
    unittest.main()
