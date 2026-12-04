"""SQLite-generated fictional WALs; no client, account, or private files."""
import sqlite3
import struct
import tempfile
import unittest
from contextlib import closing
from pathlib import Path


def checksum(data, seed=(0, 0), endian="<"):
    # Independent fixture encoder, following SQLite fileformat2.html section 4.2.
    words = struct.unpack(endian + "I" * (len(data) // 4), data)
    a, b = seed
    for i in range(0, len(words), 2):
        a = (a + words[i] + b) & 0xffffffff
        b = (b + words[i + 1] + a) & 0xffffffff
    return a, b


def rewrite_checksums(data, *, big_endian=False):
    """Keep SQLite's real page payloads, recode WAL checksum byte order."""
    result = bytearray(data)
    struct.pack_into(">I", result, 0, 0x377f0683 if big_endian else 0x377f0682)
    endian = ">" if big_endian else "<"
    state = checksum(result[:24], endian=endian)
    struct.pack_into(">II", result, 24, *state)
    size = struct.unpack_from(">I", result, 8)[0]
    for offset in range(32, len(result) - (24 + size) + 1, 24 + size):
        state = checksum(result[offset:offset + 8], state, endian)
        state = checksum(result[offset + 24:offset + 24 + size], state, endian)
        struct.pack_into(">II", result, offset + 16, *state)
    return bytes(result)


class WalTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "fictional.sqlite3"
        self.db = sqlite3.connect(self.path)
        self.addCleanup(self.db.close)
        self.db.execute("PRAGMA page_size=512")
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA wal_autocheckpoint=0")
        self.db.execute("CREATE TABLE messages (value TEXT)")
        self.db.commit()
        self.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        self.base = self.path.read_bytes()

    def wal(self):
        return Path(str(self.path) + "-wal").read_bytes()

    def insert(self, value):
        self.db.execute("INSERT INTO messages VALUES (?)", (value,))
        self.db.commit()

    def parse(self, data):
        from xunhub.sqlite_wal import parse_wal
        return parse_wal(data)

    def query_snapshot(self, snapshot):
        merged = bytearray(self.base)
        size = snapshot.database_pages * snapshot.page_size
        merged.extend(bytes(max(0, size - len(merged))))
        for page_number, page in snapshot.pages.items():
            start = (page_number - 1) * snapshot.page_size
            merged[start:start + snapshot.page_size] = page
        del merged[size:]
        merged_path = Path(self.temp.name) / "merged.sqlite3"
        merged_path.write_bytes(merged)
        with closing(sqlite3.connect(f"file:{merged_path.as_posix()}?mode=ro", uri=True)) as db:
            self.assertEqual(db.execute("PRAGMA quick_check").fetchone()[0], "ok")
            return db.execute("SELECT value FROM messages ORDER BY rowid").fetchall()

    def test_real_sqlite_multiple_commits_reconstruct_latest_database(self):
        self.insert("first fictional notice")
        first = self.wal()
        self.insert("second fictional notice")
        snapshot = self.parse(self.wal())
        self.assertEqual(snapshot.page_size, 512)
        self.assertEqual(snapshot.database_pages, 2)
        self.assertGreater(snapshot.committed_frame_count, self.parse(first).committed_frame_count)
        self.assertEqual(snapshot.validated_frame_count, snapshot.committed_frame_count)
        self.assertIsNone(snapshot.tail_reason)
        self.assertEqual(self.query_snapshot(snapshot),
                         [("first fictional notice",), ("second fictional notice",)])

    def test_actual_spilled_uncommitted_frames_never_replace_committed_pages(self):
        self.insert("committed")
        committed = self.parse(self.wal())
        self.db.execute("PRAGMA cache_size=5")
        self.db.execute("PRAGMA cache_spill=ON")
        self.db.execute("BEGIN")
        self.db.executemany("INSERT INTO messages VALUES (?)", [("x" * 700,)] * 80)
        data = self.wal()
        snapshot = self.parse(data)
        self.assertGreater(snapshot.validated_frame_count, committed.validated_frame_count)
        self.assertEqual(snapshot.committed_frame_count, committed.committed_frame_count)
        self.assertEqual(snapshot.pages, committed.pages)
        self.assertEqual(snapshot.tail_reason, "uncommitted_frames")
        self.assertEqual(self.query_snapshot(snapshot), [("committed",)])
        self.db.rollback()

    def test_half_frame_after_commit_is_not_applied(self):
        self.insert("committed")
        committed_wal = self.wal()
        self.insert("not fully copied")
        snapshot = self.parse(self.wal()[:-1])
        self.assertEqual(snapshot.pages, self.parse(committed_wal).pages)
        self.assertEqual(snapshot.tail_reason, "partial_frame")
        self.assertEqual(self.query_snapshot(snapshot), [("committed",)])

    def test_header_only_and_empty_wal_have_no_commit(self):
        self.insert("fictional")
        for data, reason in [(b"", "empty"), (self.wal()[:32], None)]:
            with self.subTest(reason=reason):
                snapshot = self.parse(data)
                self.assertIsNone(snapshot.database_pages)
                self.assertEqual(snapshot.pages, {})
                self.assertEqual(snapshot.committed_frame_count, 0)
                self.assertEqual(snapshot.tail_reason, reason)

    def test_valid_uncommitted_only_wal_has_no_commit(self):
        self.insert("fictional")
        data = bytearray(self.wal())
        for offset in range(32, len(data), 536):
            struct.pack_into(">I", data, offset + 4, 0)
        snapshot = self.parse(rewrite_checksums(data))
        self.assertIsNone(snapshot.database_pages)
        self.assertEqual(snapshot.pages, {})
        self.assertGreater(snapshot.validated_frame_count, 0)
        self.assertEqual(snapshot.committed_frame_count, 0)
        self.assertEqual(snapshot.tail_reason, "uncommitted_frames")

    def test_complete_frame_checksum_corruption_fails_even_after_earlier_commit(self):
        from xunhub.sqlite_wal import WalFormatError
        self.insert("first")
        self.insert("second")
        data = bytearray(self.wal())
        data[-1] ^= 1
        with self.assertRaisesRegex(WalFormatError, "frame.*checksum"):
            self.parse(bytes(data))

    def test_uncommitted_frame_checksum_corruption_also_fails(self):
        from xunhub.sqlite_wal import WalFormatError
        self.insert("committed")
        self.insert("uncommitted in fixture")
        data = bytearray(self.wal())
        struct.pack_into(">I", data, len(data) - 536 + 4, 0)
        data = bytearray(rewrite_checksums(data))
        data[-1] ^= 1
        with self.assertRaisesRegex(WalFormatError, "frame.*checksum"):
            self.parse(bytes(data))

    def test_header_checksum_corruption_fails(self):
        from xunhub.sqlite_wal import WalFormatError
        self.insert("fictional")
        data = bytearray(self.wal())
        data[12] ^= 1
        with self.assertRaisesRegex(WalFormatError, "header checksum"):
            self.parse(bytes(data))

    def test_invalid_magic_version_page_size_and_short_header_fail(self):
        from xunhub.sqlite_wal import WalFormatError
        self.insert("fictional")
        for offset, value in [(0, 0), (4, 0), (8, 0), (8, 1), (8, 513), (8, 131072)]:
            with self.subTest(offset=offset, value=value):
                data = bytearray(self.wal())
                struct.pack_into(">I", data, offset, value)
                with self.assertRaises(WalFormatError):
                    self.parse(bytes(data))
        for length in (1, 24, 31):
            with self.subTest(length=length), self.assertRaises(WalFormatError):
                self.parse(self.wal()[:length])

    def test_both_checksum_byte_orders_with_sqlite_generated_payloads(self):
        self.insert("fictional")
        for big_endian in (False, True):
            with self.subTest(big_endian=big_endian):
                snapshot = self.parse(rewrite_checksums(self.wal(), big_endian=big_endian))
                self.assertEqual(self.query_snapshot(snapshot), [("fictional",)])

    def test_real_sqlite_larger_page_sizes(self):
        for page_size in (4096, 65536):
            with self.subTest(page_size=page_size):
                path = Path(self.temp.name) / f"fictional-{page_size}.sqlite3"
                with closing(sqlite3.connect(path)) as db:
                    db.execute(f"PRAGMA page_size={page_size}")
                    db.execute("PRAGMA journal_mode=WAL")
                    db.execute("CREATE TABLE fictional (value)")
                    db.commit()
                    snapshot = self.parse(Path(str(path) + "-wal").read_bytes())
                    self.assertEqual(snapshot.page_size, page_size)
                    self.assertEqual(snapshot.database_pages, 2)
                    self.assertEqual(len(snapshot.pages[1]), page_size)

    def test_database_shrink_discards_old_pages_beyond_last_commit_size(self):
        self.db.executemany("INSERT INTO messages VALUES (?)", [("x" * 700,)] * 80)
        self.db.commit()
        before = self.parse(self.wal())
        self.db.execute("DELETE FROM messages")
        self.db.commit()
        self.db.execute("VACUUM")
        after = self.parse(self.wal())
        self.assertLess(after.database_pages, before.database_pages)
        self.assertTrue(all(number <= after.database_pages for number in after.pages))
        self.assertEqual(self.query_snapshot(after), [])

    def test_old_salt_after_real_restart_is_reported_and_not_replayed(self):
        self.db.executemany("INSERT INTO messages VALUES (?)", [("old" * 300,)] * 30)
        self.db.commit()
        previous_length = len(self.wal())
        self.db.execute("PRAGMA wal_checkpoint(RESTART)")
        self.base = self.path.read_bytes()
        self.insert("new generation")
        self.assertEqual(len(self.wal()), previous_length)
        snapshot = self.parse(self.wal())
        self.assertEqual(snapshot.tail_reason, "salt_mismatch")
        self.assertEqual(len(self.query_snapshot(snapshot)), 31)
        self.assertEqual(self.query_snapshot(snapshot)[-1], ("new generation",))

    def test_zero_preallocated_tail_is_reported(self):
        self.insert("fictional")
        committed = self.parse(self.wal())
        snapshot = self.parse(self.wal() + bytes(536 * 2))
        self.assertEqual(snapshot.pages, committed.pages)
        self.assertEqual(snapshot.tail_reason, "zeroed_tail")

    def test_zero_and_reserved_page_numbers_are_rejected(self):
        from xunhub.sqlite_wal import WalFormatError
        self.insert("fictional")
        for page_number in (0, 0xffffffff):
            with self.subTest(page_number=page_number):
                data = bytearray(self.wal())
                struct.pack_into(">I", data, 32, page_number)
                with self.assertRaisesRegex(WalFormatError, "page number"):
                    self.parse(rewrite_checksums(data))

    def test_reserved_commit_database_size_is_rejected(self):
        from xunhub.sqlite_wal import WalFormatError
        self.insert("fictional")
        data = bytearray(self.wal())
        struct.pack_into(">I", data, 36, 0xffffffff)
        with self.assertRaisesRegex(WalFormatError, "database size"):
            self.parse(rewrite_checksums(data))

    def test_only_bytes_are_accepted(self):
        for data in ("some/file/wal", bytearray(), memoryview(b""), None):
            with self.subTest(type=type(data)), self.assertRaises(TypeError):
                self.parse(data)


if __name__ == "__main__":
    unittest.main()
