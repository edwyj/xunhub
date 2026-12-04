"""Fictional databases only; SQLite and copied WAL checks stay real."""
import os
import io
from pathlib import Path
import sqlite3
import struct
import tempfile
import unittest
from unittest.mock import patch

from xunhub.sqlite_wal import _checksum
from xunhub import qq_provider
from xunhub.qq_provider import QQDatabaseProvider, ProviderError


def row(message_id=1, *, group=9001, timestamp=100, sequence=None, reply=None):
    return (message_id, message_id if sequence is None else sequence, group, 20001,
            timestamp, 2, b'fictional wire', '虚构发送人', '', reply)


def image(rows=(), *, direct=None):
    db = sqlite3.connect(':memory:')
    try:
        db.execute('PRAGMA page_size=4096')
        db.execute('CREATE TABLE group_msg_table ("40001" INTEGER PRIMARY KEY,"40003" INTEGER,'
                   '"40030" INTEGER,"40033" INTEGER,"40050" INTEGER,"40011" INTEGER,'
                   '"40800" BLOB,"40090" TEXT,"40093" TEXT,"40850" INTEGER)')
        db.executemany('INSERT INTO group_msg_table VALUES(?,?,?,?,?,?,?,?,?,?)', rows)
        if direct is None:
            db.execute('CREATE TABLE c2c_msg_table(secret TEXT)')
            db.execute('INSERT INTO c2c_msg_table VALUES("must never be queried")')
        else:
            db.execute('CREATE TABLE c2c_msg_table ("40001" INTEGER PRIMARY KEY,"40003" INTEGER,'
                       '"40030" INTEGER,"40033" INTEGER,"40050" INTEGER,"40011" INTEGER,'
                       '"40800" BLOB,"40090" TEXT,"40093" TEXT,"40850" INTEGER)')
            db.executemany('INSERT INTO c2c_msg_table VALUES(?,?,?,?,?,?,?,?,?,?)', direct)
        db.commit()
        return db.serialize()
    finally:
        db.close()


def wal_index(pages, *, database_pages=None, stale_tail=False):
    salts = b'abcdefgh'
    header = struct.pack('>4I', 0x377f0682, 3007000, 4096, 1) + salts
    rolling = _checksum(header, '<', (0, 0))
    wal = header + struct.pack('>II', *rolling)
    size = database_pages if database_pages is not None else max((n for n, _ in pages), default=0)
    for index, (number, page) in enumerate(pages):
        frame = struct.pack('>II', number, size if index == len(pages)-1 else 0)
        rolling = _checksum(frame + page, '<', rolling)
        wal += frame + salts + struct.pack('>II', *rolling) + page
    first = struct.pack('<III', 3007000, 0, 9) + struct.pack('<BBH', 1, 0, 4096)
    first += struct.pack('<IIII', len(pages), size, *(rolling if pages else (0, 0))) + salts
    first += struct.pack('<II', *_checksum(first, '<', (0, 0)))
    if stale_tail:
        wal += struct.pack('>II', 1, size+1) + b'oldsalts' + bytes(4104)
    return wal, first * 2 + bytes(40)


class Keys:
    def __init__(self):
        self.calls = []

    def key_for(self, first_page):
        self.calls.append(first_page)
        return object()


class QQProviderTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.account = Path(self.temp.name)/'10001'
        self.path = self.account/'nt_qq'/'nt_db'/'nt_msg.db'
        self.path.parent.mkdir(parents=True)
        self.keys = Keys()
        # Real page authentication is covered in test_qq_crypto. Isolate
        # only that dependency while retaining real SQLite and WAL checks.
        codec = patch('xunhub.qq_provider.decrypt_page', side_effect=lambda page, number, key: page)
        codec.start()
        self.addCleanup(codec.stop)

    def write(self, data):
        self.path.write_bytes(bytes(1024) + data)

    def provider(self, **changes):
        options = dict(key_source=self.keys)
        options.update(changes)
        return QQDatabaseProvider(self.account, '10001', {'9001':'虚构群','9002':'另一虚构群'}, **options)

    def test_constructor_does_not_read_client_and_binding_is_explicit(self):
        with patch.object(Path, 'stat', side_effect=AssertionError('constructor read')):
            self.provider()
        for account, groups in [('different', {'9001':'群'}), ('10001', {}),
                                ('10001', {'0':'群'}), ('10001', {'９００１':'群'})]:
            with self.subTest(account=account, groups=groups), self.assertRaises(ProviderError):
                QQDatabaseProvider(self.account, account, groups, key_source=self.keys)

    def test_initial_twenty_are_ascending_and_all_sql_is_selected_group_only(self):
        self.write(image([row(i, timestamp=100+i//3) for i in range(1,31)] +
                         [row(99, group=9999), row(100, group=9002)]))
        original = sqlite3.connect
        statements = []

        def memory_only(target, *args, **kwargs):
            self.assertEqual(target, ':memory:')
            connection = original(target, *args, **kwargs)
            connection.set_trace_callback(statements.append)
            return connection

        before = set(self.path.parent.iterdir())
        with patch('xunhub.qq_provider.sqlite3.connect', side_effect=memory_only):
            result = self.provider().read()
        self.assertEqual([r['message_id'] for r in result['9001']], [str(i) for i in range(11,31)])
        self.assertEqual(result['9002'][0]['group_id'], '9002')
        self.assertEqual(set(self.path.parent.iterdir()), before)
        selected = [s for s in statements if 'FROM group_msg_table' in s]
        self.assertTrue(selected)
        self.assertTrue(all('"40030"=' in s for s in selected))
        self.assertFalse(any('c2c_msg_table' in s for s in statements))

    def test_inclusive_same_second_order_exceeds_two_hundred_without_loss(self):
        self.write(image([row(i, timestamp=100) for i in range(1,241)] + [row(500, timestamp=99)]))
        result = self.provider().read({'9001':100,'9002':100})
        self.assertEqual([r['message_id'] for r in result['9001']], [str(i) for i in range(1,241)])
        self.assertEqual(result['9002'], ())

    def test_private_and_group_namespaces_do_not_share_rows_or_reaction_targets(self):
        self.write(image([row(1), row(99, group=9999)],
                         direct=[row(2, reply=1), row(3, group=9999)]))
        provider = self.provider(people={'9001': '虚构私聊'})
        result = provider.read({'9001': 0, '9002': 0, 'direct:9001': 0})

        self.assertEqual([r['message_id'] for r in result['9001']], ['1'])
        self.assertEqual([r['message_id'] for r in result['direct:9001']], ['2'])
        self.assertEqual(result['direct:9001'][0]['peer_id'], '9001')
        self.assertIsNone(result['direct:9001'][0]['reply_to_id'])

    def test_catalog_discovers_local_metadata_without_selecting_unmonitored_body(self):
        personal = list(row(8, group=1234))
        personal[3], personal[8] = 1234, '虚构联系人'
        self.write(image([row(1), row(99, group=9999)], direct=[personal]))
        original = sqlite3.connect
        statements = []

        def recorded(*args, **kwargs):
            connection = original(*args, **kwargs)
            connection.set_trace_callback(statements.append)
            return connection

        provider = self.provider()
        provider.set_targets({}, {})
        catalog = []
        with patch('xunhub.qq_provider.sqlite3.connect', side_effect=recorded):
            self.assertEqual(provider.read({}, discover=catalog.extend), {})
        self.assertIn(('group', '9999', 'QQ群 9999'), catalog)
        self.assertIn(('direct', '1234', '虚构联系人'), catalog)
        self.assertFalse(any('"40800"' in s for s in statements))

    def test_catalog_reads_group_names_and_buddy_remarks_from_optional_local_databases(self):
        self.write(image([row(99, group=9999)]))
        for filename, script in (
            ('group_info.db', '''CREATE TABLE group_list("60001" INTEGER PRIMARY KEY,"60007" TEXT);
                INSERT INTO group_list VALUES (9999,'虚构群名称'),(5555,'无近期消息的虚构群');'''),
            ('profile_info.db', '''CREATE TABLE buddy_list("1002" INTEGER PRIMARY KEY);
                CREATE TABLE profile_info_v6("1002" INTEGER PRIMARY KEY,"20002" TEXT,"20009" TEXT);
                INSERT INTO buddy_list VALUES (1234),(1235);
                INSERT INTO profile_info_v6 VALUES (1234,'昵称','自定义备注'),(1235,'另一个昵称',NULL),
                    (9876,'不在好友列表',NULL);'''),
        ):
            with sqlite3.connect(':memory:') as db:
                db.executescript(script)
                self.path.with_name(filename).write_bytes(bytes(1024) + db.serialize())
            db.close()
        provider = self.provider()
        provider.set_targets({}, {})
        catalog = []
        self.assertEqual(provider.read({}, discover=catalog.extend), {})
        self.assertEqual(set(catalog), {('group', '9999', '虚构群名称'), ('group', '5555', '无近期消息的虚构群'),
            ('direct', '1234', '自定义备注'), ('direct', '1235', '另一个昵称')})

    def test_optional_group_database_failure_does_not_interrupt_messages(self):
        self.write(image([row(1), row(99, group=9999)]))
        self.path.with_name('group_info.db').write_bytes(b'unsupported fictional format')
        catalog = []
        result = self.provider().read(discover=catalog.extend)
        self.assertEqual(result['9001'][0]['message_id'], '1')
        self.assertIn(('group', '9999', 'QQ群 9999'), catalog)

    def test_unsupported_private_table_preserves_valid_group_rows_and_reports_private_failure(self):
        self.write(image([row(1)]))
        result = self.provider(people={'9001': '虚构私聊'}).read({'9001': 0, '9002': 0, 'direct:9001': 0})

        self.assertEqual(result['9001'][0]['message_id'], '1')
        self.assertEqual(result['direct:9001'].code, 'selected_table_schema_unsupported')

    def test_ten_thousand_limit_is_explicit_overflow_not_a_truncated_success(self):
        self.write(image([row(i) for i in range(1,10002)]))
        with self.assertRaisesRegex(ProviderError, '^selected_rows_overflow$'):
            self.provider().read({'9001':0,'9002':0})

    def test_reply_sequence_is_resolved_only_when_unique_in_same_group(self):
        self.write(image([row(1, sequence=10), row(2, sequence=20, reply=10),
                         row(3, sequence=30), row(4, sequence=30), row(5, reply=30),
                         row(6, group=9002, sequence=50), row(7, reply=50)]))
        rows = {r['message_id']:r for r in self.provider().read()['9001']}
        self.assertEqual(rows['2']['reply_to_id'], '1')
        self.assertIsNone(rows['5']['reply_to_id'])
        self.assertIsNone(rows['7']['reply_to_id'])

    def test_null_body_remains_bounded_undecoded_evidence_without_blocking_later_row(self):
        first = list(row())
        first[6] = None
        self.write(image([first,row(2)]))
        rows = self.provider().read()['9001']
        self.assertEqual(rows[0]['body'],b'')
        self.assertEqual(rows[1]['message_id'],'2')

    def test_named_view_cannot_redirect_selected_group_queries_to_another_table(self):
        db = sqlite3.connect(':memory:')
        try:
            db.deserialize(image([row()]))
            db.execute('ALTER TABLE group_msg_table RENAME TO private_unselected')
            db.execute('CREATE VIEW group_msg_table AS SELECT * FROM private_unselected')
            db.commit()
            self.write(db.serialize())
        finally:
            db.close()
        with self.assertRaisesRegex(ProviderError, '^selected_table_schema_unsupported$'):
            self.provider().read()

    def test_authentication_error_is_safe_and_creates_no_plaintext_file(self):
        from xunhub.qq_crypto import QQCipherError
        self.write(image([row()]))
        before = set(self.path.parent.iterdir())
        with patch('xunhub.qq_provider.decrypt_page',side_effect=QQCipherError('page_hmac_mismatch')):
            with self.assertRaisesRegex(ProviderError, '^database_page_authentication_failed$'):
                self.provider().read()
        self.assertEqual(set(self.path.parent.iterdir()),before)

    def test_read_failure_codes_require_reviewed_provider_errors_not_arbitrary_text(self):
        for code in ('database_page_authentication_failed', 'source_did_not_stabilize',
                     'wal_snapshot_invalid', 'selected_rows_overflow', 'qq_snapshot_failed'):
            with self.subTest(code=code):
                self.assertEqual(qq_provider.read_failure_code(ProviderError(code)), code)

        class UnprintableError(Exception):
            def __str__(self):
                raise AssertionError('failure text must not be inspected')

        private_type = type('fictional_private_key_path', (RuntimeError,), {})
        errors = [ProviderError('fictional-secret-path-and-body'),
                  ProviderError('unreviewed_but_plausible_error'),
                  ProviderError('selected_rows_overflow', 'fictional-secret'),
                  ValueError('selected_rows_overflow'), private_type('fictional-secret'),
                  UnprintableError()]
        for error in errors:
            with self.subTest(error_type=type(error).__name__):
                self.assertEqual(qq_provider.read_failure_code(error), 'read_failed')

    def test_stable_double_copy_rejects_byte_change_before_key_lookup(self):
        self.write(image([row()]))
        original = Path.open
        count = 0

        def changing(path,*args,**kwargs):
            nonlocal count
            stream = original(path,*args,**kwargs)
            if path == self.path:
                value = stream.read()
                stream.close()
                count += 1
                return io.BytesIO(value[:-1]+bytes([count % 2]))
            return stream

        with patch.object(Path, 'open', changing), self.assertRaisesRegex(
                ProviderError, '^source_did_not_stabilize$'):
            self.provider().read()
        self.assertEqual(self.keys.calls, [])

    def test_copy_reads_have_an_explicit_size_bound_even_if_file_grows_after_stat(self):
        self.write(image([row()]))
        original = Path.open
        expected = self.path.stat().st_size
        requested = []

        class GrowingRead:
            def __init__(self, stream):
                self.stream = stream

            def __enter__(self):
                return self

            def __exit__(self, *args):
                self.stream.close()

            def read(self, size=-1):
                requested.append(size)
                # Model growth after stat without allocating a large fixture.
                value = self.stream.read()+bytes(8192)
                return value if size < 0 else value[:size]

        def opening(path,*args,**kwargs):
            stream = original(path,*args,**kwargs)
            return GrowingRead(stream) if path==self.path else stream

        with patch.object(Path,'open',opening), self.assertRaises(ProviderError):
            self.provider().read()
        self.assertTrue(requested)
        self.assertTrue(all(0 < size <= expected+1 for size in requested),requested)
        self.assertEqual(self.keys.calls,[])

    def test_middle_stat_size_limit_is_checked_before_second_copy(self):
        self.write(image([row()]))
        provider = self.provider()
        before = provider.signature()
        excessive = list(before)
        excessive[0] = (*before[0][:2],700000000,*before[0][3:])
        signatures = [before,tuple(excessive),tuple(excessive)]
        reads = []
        original = Path.open

        def opening(path,*args,**kwargs):
            if path==self.path:
                reads.append(path)
            return original(path,*args,**kwargs)

        with patch.object(provider,'signature',side_effect=signatures), patch.object(Path,'open',opening):
            with self.assertRaisesRegex(ProviderError,'^snapshot_size_limit$'):
                provider.read()
        self.assertEqual(len(reads),1)
        self.assertEqual(self.keys.calls,[])

    def test_signature_is_safe_metadata_and_does_not_read_message_bytes(self):
        self.write(image([row()]))
        provider = self.provider()
        with patch.object(Path, 'open', side_effect=AssertionError('metadata only')):
            first = provider.signature()
        data = self.path.read_bytes()
        replacement = self.path.parent/'replacement'
        replacement.write_bytes(data)
        os.replace(replacement, self.path)
        self.assertNotEqual(provider.signature(), first)
        self.assertNotIn(str(self.account), repr(first))
        self.assertEqual(self.keys.calls, [])

    def test_effective_wal_page_one_allows_growth_before_logical_bound(self):
        old = image([row()])
        grown = image([row(i) for i in range(1,401)])
        self.assertGreater(len(grown), len(old))
        self.write(old)
        parts = [(n+1,grown[n*4096:(n+1)*4096]) for n in range(len(grown)//4096)]
        wal, shm = wal_index(parts, stale_tail=True)
        Path(str(self.path)+'-wal').write_bytes(wal)
        Path(str(self.path)+'-shm').write_bytes(shm)
        result = self.provider().read({'9001':0,'9002':0})
        self.assertEqual(len(result['9001']), 400)
        self.assertEqual(self.keys.calls[0], grown[:4096])

    def test_effective_wal_page_one_allows_zero_preallocated_shrink(self):
        current = image([row(2)])
        main = bytearray(image([row(1)]))
        struct.pack_into('>I', main, 28, len(main)//4096+2)
        self.write(main + bytes(2*4096))
        wal, shm = wal_index([(1,current[:4096])], database_pages=len(main)//4096+2)
        Path(str(self.path)+'-wal').write_bytes(wal)
        Path(str(self.path)+'-shm').write_bytes(shm)
        # Table pages must also be current; page1 and ordinary effective
        # pages come from the same committed snapshot.
        wal, shm = wal_index([(n+1,current[n*4096:(n+1)*4096])
                              for n in range(len(current)//4096)], database_pages=len(main)//4096+2)
        Path(str(self.path)+'-wal').write_bytes(wal)
        Path(str(self.path)+'-shm').write_bytes(shm)
        self.assertEqual(self.provider().read()['9001'][0]['message_id'], '2')

    def test_nonzero_outside_current_logical_bound_is_not_ignored(self):
        current = image([row()])
        self.write(current + b'X' + bytes(4095))
        with self.assertRaisesRegex(ProviderError, '^nonzero_pages_outside_logical_bound$'):
            self.provider().read()
        self.write(current + bytes(4096))
        high = len(current)//4096+1
        wal, shm = wal_index([(high,b'X'+bytes(4095))], database_pages=high)
        Path(str(self.path)+'-wal').write_bytes(wal)
        Path(str(self.path)+'-shm').write_bytes(shm)
        with self.assertRaisesRegex(ProviderError, '^nonzero_pages_outside_logical_bound$'):
            self.provider().read()

    def test_zero_tail_requires_version_valid_page_one_and_wal_index_matches(self):
        plain = bytearray(image([row()]))
        plain[92] ^= 1
        self.write(plain+bytes(4096))
        with self.assertRaisesRegex(ProviderError, '^logical_page_bound_unverified$'):
            self.provider().read()
        self.write(image([row()]))
        wal, shm = wal_index([], stale_tail=True)
        Path(str(self.path)+'-wal').write_bytes(wal)
        Path(str(self.path)+'-shm').write_bytes(b'X'+shm[1:])
        with self.assertRaisesRegex(ProviderError, '^wal_snapshot_invalid$'):
            self.provider().read()


if __name__ == '__main__':
    unittest.main()
