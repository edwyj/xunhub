"""Only fictional SQLite databases and synthetic WAL/index bytes."""
import hashlib
from contextlib import closing
import os
from pathlib import Path
import sqlite3
import struct
import tempfile
import unittest
from unittest.mock import patch

from xunhub.sqlite_wal import _checksum
from xunhub.wechat_background import WechatCursor, WechatScope, WechatShard
from xunhub.wechat_crypto import CipherError, CipherKey
from xunhub.wechat_provider import ProviderError, WechatDatabaseProvider


CHAT = 'fictional-selected@chatroom'
TABLE = 'Msg_' + hashlib.md5(CHAT.encode()).hexdigest()
RAW, SALT = bytes(range(32)), b'fictional-salt12'


def message(local_id=1, *, sort_seq=1, create_time=100, content='虚构通知'):
    return (local_id, local_id + 100, sort_seq, create_time, 1, content)


def database(path, rows=(), *, table=TABLE):
    with closing(sqlite3.connect(path)) as db, db:
        db.execute('PRAGMA page_size=4096')
        db.execute(f'CREATE TABLE "{table}" (local_id INTEGER PRIMARY KEY, server_id INTEGER, '
                   'sort_seq INTEGER, create_time INTEGER, local_type INTEGER, message_content)')
        db.executemany(f'INSERT INTO "{table}" VALUES (?,?,?,?,?,?)', rows)
        db.execute('CREATE TABLE unrelated_chat (message_content TEXT)')
        db.execute('INSERT INTO unrelated_chat VALUES (?)', ('其他聊天不可返回',))


def indexed_wal(pages=(), *, stale_tail=False):
    salts = b'abcdefgh'
    header = struct.pack('>4I', 0x377f0682, 3007000, 4096, 7) + salts
    rolling = _checksum(header, '<', (0, 0))
    wal = header + struct.pack('>II', *rolling)
    final = (0, 0)
    for number, page in enumerate(pages, 1):
        frame = struct.pack('>II', number, len(pages) if number == len(pages) else 0)
        rolling = _checksum(frame + page, '<', rolling)
        wal += frame + salts + struct.pack('>II', *rolling) + page
        final = rolling
    if stale_tail:
        wal += struct.pack('>II', 1, 50) + b'oldsalts' + bytes(8 + 4096)
    first = struct.pack('<III', 3007000, 0, 9) + struct.pack('<BBH', 1, 0, 4096)
    first += struct.pack('<IIII', len(pages), len(pages), *final) + salts
    first += struct.pack('<II', *_checksum(first, '<', (0, 0)))
    return wal, first * 2 + bytes(40)


class Keys:
    def __init__(self):
        self.calls = []

    def keys_for(self, first_pages):
        self.calls.append(dict(first_pages))
        return {path: CipherKey(RAW, SALT, plaintext_header=True) for path in first_pages}


class WechatProviderTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        temp_dir = Path(self.temp.name).resolve()
        self.account = temp_dir / 'fictional-account'
        self.storage = self.account / 'db_storage' / 'message'
        self.storage.mkdir(parents=True)
        self.plain_root = temp_dir / 'snapshots'
        self.plain_root.mkdir()
        self.path = self.storage / 'message_0.db'
        self.keys = Keys()
        # Crypto's real AES/HMAC path has its own fixture tests. Here real
        # SQLite parsing/querying and real WAL/index validation remain active.
        codec = patch('xunhub.wechat_provider.decrypt_page', side_effect=lambda page, number, key: page)
        codec.start()
        self.addCleanup(codec.stop)

    def provider(self, **changes):
        options = dict(key_source=self.keys, temp_root=self.plain_root)
        options.update(changes)
        return WechatDatabaseProvider(self.account, CHAT, '虚构选定群', **options)

    def test_batched_snapshots_and_catalog_only_query_selected_message_bodies(self):
        database(self.path, [message(content='监控群内容')])
        peer_id, other_id = 'wxid_fictional_peer', 'wxid_fictional_unselected'
        peer_table, other_table = ('Msg_' + hashlib.md5(value.encode()).hexdigest()
                                   for value in (peer_id, other_id))
        with closing(sqlite3.connect(self.path)) as db, db:
            for table in (peer_table, other_table):
                db.execute(f'CREATE TABLE "{table}" AS SELECT * FROM "{TABLE}"')
            db.execute(f'UPDATE "{peer_table}" SET message_content=?', ('监控私聊内容',))
            db.execute(f'UPDATE "{other_table}" SET message_content=?', ('未选私聊正文',))
            db.execute('CREATE TABLE Name2Id (user_name TEXT)')
            db.executemany('INSERT INTO Name2Id VALUES (?)',
                           [(CHAT,), (peer_id,), (other_id,), ('wxid_仅发送者',), ('filehelper',)])
        contact = self.account / 'db_storage' / 'contact' / 'contact.db'
        contact.parent.mkdir()
        with closing(sqlite3.connect(contact)) as db, db:
            db.execute('PRAGMA page_size=4096')
            db.execute('CREATE TABLE contact (username TEXT, nick_name TEXT, remark TEXT)')
            db.executemany('INSERT INTO contact VALUES (?, ?, ?)',
                           [(CHAT, '普通群名', '常用群名'), (peer_id, '朋友昵称', '')])
        provider = self.provider(since=100)
        peer = WechatScope(provider.scope.account_id, peer_id, '显式私聊')
        trace = []
        real_connect = sqlite3.connect

        def observed_connect(*args, **kwargs):
            connection = real_connect(*args, **kwargs)
            connection.set_trace_callback(trace.append)
            return connection

        with patch('xunhub.wechat_provider.sqlite3.connect', side_effect=observed_connect):
            with provider.open_snapshots({provider.scope: 100, peer: 100}, discover=True) as (snapshots, catalog):
                contents = {scope: snapshot.read_page(snapshot.shards[0], None, 10)[0]['content']
                            for scope, snapshot in snapshots.items()}
        self.assertEqual(contents, {provider.scope: '监控群内容', peer: '监控私聊内容'})
        self.assertCountEqual(catalog, [('group', CHAT, '常用群名'), ('direct', peer_id, '朋友昵称'),
                                        ('direct', other_id, other_id)])
        self.assertFalse(any(other_table in query and 'message_content' in query for query in trace))
        self.assertEqual(sum(self.path in keys for keys in self.keys.calls), 1)

    def test_batched_snapshots_use_each_conversations_own_cutoff_and_isolate_bad_schema(self):
        database(self.path, [message(create_time=100), message(2, sort_seq=2, create_time=110)])
        broken_id = 'wxid_fictional_broken'
        broken_table = 'Msg_' + hashlib.md5(broken_id.encode()).hexdigest()
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute(f'CREATE TABLE "{broken_table}"(unrecognized INTEGER)')
        provider = self.provider(since=0)
        broken = WechatScope(provider.scope.account_id, broken_id, '不兼容的私聊')
        with provider.open_snapshots({provider.scope: 105.5, broken: 0}) as (snapshots, _):
            good = snapshots[provider.scope]
            self.assertEqual([row['create_time'] for row in good.read_page(good.shards[0], None, 10)], [110])
            self.assertIsInstance(snapshots[broken], ProviderError)

    def test_selected_table_fixed_since_and_strict_composite_pagination(self):
        database(self.path, [message(3, sort_seq=10), message(1, sort_seq=10),
                             message(2, sort_seq=9, create_time=99),
                             message(4, sort_seq=11)])
        provider = self.provider(since=100)
        expected_account = hashlib.sha256(self.account.name.encode()).hexdigest()[:20]
        self.assertEqual(provider.scope, WechatScope(expected_account, CHAT, '虚构选定群'))
        with provider.open_snapshot(provider.scope) as snapshot:
            shard, = snapshot.shards
            self.assertEqual(shard.wal_coverage, 'main_only')
            self.assertEqual([r['local_id'] for r in snapshot.read_page(shard, None, 2)], [1, 3])
            page = snapshot.read_page(shard, WechatCursor(10, 1), 2)
            self.assertEqual([r['local_id'] for r in page], [3, 4])
            self.assertEqual(page[0]['sender'], '未知发送人')
            self.assertEqual(page[0]['shard'], 'message_0.db')
            self.assertEqual(snapshot.read_page(shard, WechatCursor(11, 4), 2), [])
            page[0]['content'] = 'caller mutation'
            self.assertEqual(snapshot.read_page(shard, WechatCursor(10, 1), 1)[0]['content'], '虚构通知')
            self.assertEqual(list(self.plain_root.iterdir()), [])
        with self.assertRaisesRegex(ProviderError, '^snapshot_closed$'):
            snapshot.read_page(shard, None, 1)

    def test_contact_and_unrelated_chat_databases_are_not_selected(self):
        database(self.path, [message()])
        (self.storage / 'contact.db').write_bytes(b'not a selected database')
        database(self.storage / 'message_1.db', [message(content='其他群消息')], table='Msg_other')
        with self.provider().open_snapshot(self.provider().scope) as snapshot:
            self.assertEqual([s.name for s in snapshot.shards], ['message_0.db'])
            self.assertEqual(snapshot.read_page(snapshot.shards[0], None, 10)[0]['content'], '虚构通知')
        self.assertEqual(set(self.keys.calls[0]), {self.path, self.storage / 'message_1.db'})

    def test_actor_mapping_rescans_selected_messages_without_reprocessing(self):
        import json
        from xunhub.store import Store
        from xunhub.wechat_background import WechatSnapshotConsumer

        database(self.path, [message(), message(2, sort_seq=2),
                             message(3, sort_seq=3), message(4, sort_seq=4, create_time=99)])
        provider = self.provider(since=100)
        store = Store(Path(self.temp.name) / 'hub-actor.sqlite3')
        consumer = WechatSnapshotConsumer(store, provider, provider.scope)
        self.assertEqual(consumer.poll().processed, 3)
        with store.connection() as db:
            initial = [dict(row) for row in db.execute('SELECT * FROM messages ORDER BY rowid')]
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute(f'ALTER TABLE "{TABLE}" ADD COLUMN real_sender_id')
            db.execute(f'UPDATE "{TABLE}" SET real_sender_id = local_id + 6')
            db.execute('CREATE TABLE Name2Id (user_name TEXT)')
            db.executemany('INSERT INTO Name2Id(rowid,user_name) VALUES(?,?)',
                           [(7, 'wxid_fictional_one'), (8, 'wxid_fictional_two'),
                            (9, 'fiction@chatroom'), (10, 'wxid_unselected_actor')])
        trace = []
        connect = sqlite3.connect

        def observed_connect(*args, **kwargs):
            connection = connect(*args, **kwargs)
            connection.set_trace_callback(trace.append)
            return connection

        with patch('xunhub.wechat_provider.sqlite3.connect', side_effect=observed_connect):
            with provider.open_snapshot(provider.scope) as snapshot:
                rows = snapshot.read_page(snapshot.shards[0], None, 10)
        self.assertEqual([row.get('platform_actor_username') for row in rows],
                         ['wxid_fictional_one', 'wxid_fictional_two', None])
        actor_queries = [query for query in trace if query.upper().startswith('SELECT USER_NAME FROM')]
        self.assertEqual(len(actor_queries), 3)
        self.assertFalse(any('rowid=10' in query for query in actor_queries))

        result = consumer.poll()
        self.assertEqual((result.processed, result.duplicates), (3, 3))
        self.assertEqual(consumer.poll().processed, 0)
        with store.connection() as db:
            updated = [dict(row) for row in db.execute('SELECT * FROM messages ORDER BY rowid')]
        actors = []
        for before, after in zip(initial, updated, strict=True):
            original, enriched = (json.loads(record.pop('event_json')) for record in (before, after))
            actors.append(enriched['raw'].pop('platform_actor_id', None))
            self.assertEqual(original, enriched)
            self.assertEqual(before, after)
        self.assertRegex(actors[0] or '', r'^wechat-actor:[0-9a-f]{32}$')
        self.assertRegex(actors[1] or '', r'^wechat-actor:[0-9a-f]{32}$')
        self.assertNotEqual(actors[0], actors[1])
        self.assertIsNone(actors[2])

    def test_sender_display_uses_each_rooms_nickname_and_local_contact_fallback(self):
        from datetime import datetime, timezone

        from xunhub.store import Store
        from xunhub.wechat_background import WechatSnapshotConsumer

        other_room = 'fictional-second@chatroom'
        other_table = 'Msg_' + hashlib.md5(other_room.encode()).hexdigest()
        author, contact, stranger = 'wxid_first', 'wxid_contact', 'wxid_stranger'
        database(self.path, [message(), message(2, sort_seq=2), message(3, sort_seq=3)])
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute(f'ALTER TABLE "{TABLE}" ADD COLUMN real_sender_id')
            db.execute(f'UPDATE "{TABLE}" SET real_sender_id=local_id')
            db.execute(f'CREATE TABLE "{other_table}" AS SELECT * FROM "{TABLE}" WHERE local_id=1')
            db.execute('CREATE TABLE Name2Id (user_name TEXT)')
            db.executemany('INSERT INTO Name2Id VALUES (?)', [(author,), (contact,), (stranger,)])

        provider = self.provider()
        store = Store(Path(self.temp.name) / 'sender-display.sqlite3')
        consumer = WechatSnapshotConsumer(store, provider, provider.scope,
                                          clock=lambda: datetime.fromtimestamp(102, timezone.utc))
        with patch('xunhub.wechat_provider.time.monotonic', return_value=900):
            self.assertEqual(consumer.poll().processed, 3)
        before = {item['id']: item['processing_status'] for item in store.recent_messages()}

        def protobuf_string(number, value):
            payload = value.encode('utf-8') if isinstance(value, str) else value
            return bytes([number << 3 | 2, len(payload)]) + payload

        def room_member(identity, nickname):
            return protobuf_string(1, protobuf_string(1, identity) + protobuf_string(2, nickname))

        path = self.account / 'db_storage' / 'contact' / 'contact.db'
        path.parent.mkdir()
        with closing(sqlite3.connect(path)) as db, db:
            db.execute('PRAGMA page_size=4096')
            db.execute('CREATE TABLE contact (username TEXT, nick_name TEXT, remark TEXT)')
            db.execute('CREATE TABLE stranger (username TEXT, nick_name TEXT)')
            db.execute('CREATE TABLE chat_room (username TEXT, ext_buffer BLOB)')
            db.executemany('INSERT INTO contact VALUES (?, ?, ?)',
                           [(author, '同一个人的个人昵称', '同一个人的联系人备注'),
                            (contact, '联系人昵称', '我的联系人备注')])
            db.execute('INSERT INTO stranger VALUES (?, ?)', (stranger, '陌生人的昵称'))
            db.executemany('INSERT INTO chat_room VALUES (?, ?)',
                           [(CHAT, room_member(author, '一群名片') + room_member(contact, '')),
                            (other_room, room_member(author, '二群名片'))])

        second = WechatScope(provider.scope.account_id, other_room, '虚构第二群')
        with patch('xunhub.wechat_provider.time.monotonic', return_value=1000):
            with provider.open_snapshots({provider.scope: 0, second: 0}) as (snapshots, _):
                primary = snapshots[provider.scope]
                secondary = snapshots[second]
                self.assertEqual([row['sender'] for row in primary.read_page(primary.shards[0], None, 10)],
                                 ['一群名片', '我的联系人备注', '陌生人的昵称'])
                self.assertEqual(secondary.read_page(secondary.shards[0], None, 10)[0]['sender'], '二群名片')
                outcome = consumer.poll(primary)
                self.assertEqual((outcome.processed, outcome.duplicates), (3, 3))
            self.assertEqual(consumer.poll().processed, 0)
        after = store.recent_messages()
        self.assertEqual({item['id']: item['processing_status'] for item in after}, before)
        self.assertCountEqual([item['event']['sender'] for item in after],
                              ['一群名片', '我的联系人备注', '陌生人的昵称'])
        self.assertEqual(sum(path in call for call in self.keys.calls), 1)

        # An unreadable room blob still permits a contact fallback on a
        # fresh event. It cannot replace a stronger already stored name.
        with closing(sqlite3.connect(path)) as db, db:
            db.execute('UPDATE chat_room SET ext_buffer=? WHERE username=?', (b'\x0a\x0fbroken', CHAT))
        with patch('xunhub.wechat_provider.time.monotonic', return_value=1100):
            with provider.open_snapshot(provider.scope) as snapshot:
                row = snapshot.read_page(snapshot.shards[0], None, 10)[0]
                self.assertEqual(row['sender'], '同一个人的联系人备注')
                consumer.poll(snapshot)
        self.assertCountEqual([item['event']['sender'] for item in store.recent_messages()],
                              ['一群名片', '我的联系人备注', '陌生人的昵称'])

    def test_wal_header_is_normalized_only_in_memory_and_no_sqlite_file_is_opened(self):
        database(self.path, [message()])
        original = bytearray(self.path.read_bytes())
        original[18:20] = b'\x02\x02'
        self.path.write_bytes(original)
        provider = self.provider()
        connect = sqlite3.connect
        opened = []

        def memory_only(target, *args, **kwargs):
            self.assertEqual(target, ':memory:')
            opened.append(target)
            return connect(target, *args, **kwargs)

        with patch('xunhub.wechat_provider.sqlite3.connect', side_effect=memory_only):
            with provider.open_snapshot(provider.scope) as snapshot:
                self.assertEqual(snapshot.read_page(snapshot.shards[0], None, 1)[0]['content'], '虚构通知')
        self.assertTrue(opened)
        self.assertEqual(self.path.read_bytes(), bytes(original))
        self.assertEqual(list(self.plain_root.iterdir()), [])

    def test_snapshot_identity_ignores_mtime_and_other_chat_rows_but_changes_for_selected_content(self):
        database(self.path, [message()])
        provider = self.provider()
        with provider.open_snapshot(provider.scope) as snapshot:
            first, generation = snapshot.snapshot_id, snapshot.shards[0].generation
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('INSERT INTO unrelated_chat VALUES (?)', ('另一个无关消息',))
        with provider.open_snapshot(provider.scope) as snapshot:
            self.assertEqual(snapshot.snapshot_id, first)
            self.assertEqual(snapshot.shards[0].generation, generation)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute(f'UPDATE "{TABLE}" SET message_content=?', ('虚构新通知',))
        with provider.open_snapshot(provider.scope) as snapshot:
            self.assertNotEqual(snapshot.snapshot_id, first)
            self.assertEqual(snapshot.shards[0].generation, generation)

    def test_new_shard_is_discovered_and_replacement_changes_generation(self):
        database(self.path, [message()])
        provider = self.provider()
        with provider.open_snapshot(provider.scope) as snapshot:
            first_id, first_generation = snapshot.snapshot_id, snapshot.shards[0].generation
        replacement = self.storage / 'replacement.db'
        database(replacement, [message()])
        os.replace(replacement, self.path)
        database(self.storage / 'message_2.db', [message(2)])
        with provider.open_snapshot(provider.scope) as snapshot:
            self.assertEqual([s.name for s in snapshot.shards], ['message_0.db', 'message_2.db'])
            self.assertNotEqual(snapshot.shards[0].generation, first_generation)
            self.assertNotEqual(snapshot.snapshot_id, first_id)

    def test_current_committed_wal_pages_override_main_and_ignore_old_allocated_tail(self):
        database(self.path, [message(content='旧内容')])
        newer = self.storage / 'fixture-newer.sqlite3'
        database(newer, [message(content='当前提交')])
        data = newer.read_bytes()
        wal, shm = indexed_wal([data[i:i + 4096] for i in range(0, len(data), 4096)], stale_tail=True)
        Path(str(self.path) + '-wal').write_bytes(wal)
        Path(str(self.path) + '-shm').write_bytes(shm)
        provider = self.provider()
        with provider.open_snapshot(provider.scope) as snapshot:
            shard, = snapshot.shards
            self.assertEqual(shard.wal_coverage, 'committed')
            self.assertEqual(snapshot.read_page(shard, None, 10)[0]['content'], '当前提交')

    def test_indexed_empty_wal_generation_does_not_replay_stale_frames(self):
        database(self.path, [message()])
        wal, shm = indexed_wal(stale_tail=True)
        Path(str(self.path) + '-wal').write_bytes(wal)
        Path(str(self.path) + '-shm').write_bytes(shm)
        provider = self.provider()
        with provider.open_snapshot(provider.scope) as snapshot:
            self.assertEqual(snapshot.shards[0].wal_coverage, 'committed')
            self.assertEqual(snapshot.read_page(snapshot.shards[0], None, 1)[0]['content'], '虚构通知')

    def test_incomplete_or_corrupt_wal_index_never_falls_back_to_main(self):
        database(self.path, [message()])
        wal, shm = indexed_wal()
        wal_path, shm_path = Path(str(self.path) + '-wal'), Path(str(self.path) + '-shm')
        variants = [(wal, None), (None, shm), (wal, shm[:60]), (b'bad WAL', shm)]
        for wal_bytes, shm_bytes in variants:
            with self.subTest(wal=wal_bytes is not None, shm=shm_bytes is not None):
                for path, data in ((wal_path, wal_bytes), (shm_path, shm_bytes)):
                    path.unlink(missing_ok=True)
                    if data is not None:
                        path.write_bytes(data)
                provider = self.provider()
                with self.assertRaises(ProviderError):
                    with provider.open_snapshot(provider.scope):
                        self.fail('invalid WAL opened')
                self.assertEqual(list(self.plain_root.iterdir()), [])

    def test_unstable_content_and_file_replacement_are_rejected_before_key_lookup(self):
        database(self.path, [message()])
        original_read = Path.read_bytes
        counter = 0

        def changing(path):
            nonlocal counter
            result = original_read(path)
            if path == self.path:
                counter += 1
                return result[:-1] + bytes([counter % 2])
            return result

        provider = self.provider()
        with patch.object(Path, 'read_bytes', changing):
            with self.assertRaisesRegex(ProviderError, '^source_did_not_stabilize$'):
                with provider.open_snapshot(provider.scope):
                    self.fail('unstable source opened')
        self.assertEqual(self.keys.calls, [])

        def replacing(path):
            result = original_read(path)
            if path == self.path:
                substitute = self.storage / 'replace.tmp'
                substitute.write_bytes(result)
                os.replace(substitute, path)
            return result

        with patch.object(Path, 'read_bytes', replacing):
            with self.assertRaisesRegex(ProviderError, '^source_did_not_stabilize$'):
                with provider.open_snapshot(provider.scope):
                    self.fail('replaced source opened')
        self.assertEqual(self.keys.calls, [])

    def test_hmac_sqlite_and_caller_failure_all_leave_no_plaintext_files(self):
        database(self.path, [message()])
        provider = self.provider()
        with patch('xunhub.wechat_provider.decrypt_page', side_effect=CipherError('page_hmac_mismatch')):
            with self.assertRaises(ProviderError):
                with provider.open_snapshot(provider.scope):
                    self.fail('corrupt page opened')
        self.assertEqual(list(self.plain_root.iterdir()), [])
        with patch('xunhub.wechat_provider.decrypt_page', return_value=bytes(4096)):
            with self.assertRaises(ProviderError):
                with provider.open_snapshot(provider.scope):
                    self.fail('invalid SQLite opened')
        self.assertEqual(list(self.plain_root.iterdir()), [])
        with self.assertRaisesRegex(RuntimeError, '^caller failure$'):
            with provider.open_snapshot(provider.scope) as snapshot:
                raise RuntimeError('caller failure')
        self.assertEqual(list(self.plain_root.iterdir()), [])
        with self.assertRaises(ProviderError):
            snapshot.read_page(snapshot.shards[0], None, 1)

    def test_scope_mismatch_foreign_shard_invalid_limits_and_unsafe_paths_fail_closed(self):
        database(self.path, [message()])
        provider = self.provider()
        with self.assertRaisesRegex(ProviderError, '^selected_scope_mismatch$'):
            with provider.open_snapshot(WechatScope('other', CHAT, '虚构选定群')):
                self.fail('wrong scope opened')
        self.assertEqual(self.keys.calls, [])
        with provider.open_snapshot(provider.scope) as snapshot:
            shard, = snapshot.shards
            for limit in (0, True, 1001, '1'):
                with self.assertRaises(ProviderError):
                    snapshot.read_page(shard, None, limit)
            with self.assertRaises(ProviderError):
                snapshot.read_page(WechatShard('message_9.db', 'foreign'), None, 1)
        for options in (dict(since=-1), dict(since=float('nan')), dict(since=True), dict(account_id='')):
            with self.assertRaises(ProviderError):
                self.provider(**options)
        with self.assertRaises(ProviderError):
            WechatDatabaseProvider(self.account / '..' / self.account.name, CHAT, '虚构群', key_source=self.keys)

    def test_duplicate_shard_names_and_linked_sources_are_rejected(self):
        database(self.path, [message()])
        other = self.account / 'db_storage' / 'duplicate'
        other.mkdir()
        duplicate = other / 'message_0.db'
        database(duplicate, [message()])
        provider = self.provider()
        with self.assertRaisesRegex(ProviderError, '^duplicate_message_shard$'):
            with provider.open_snapshot(provider.scope):
                self.fail('ambiguous shards opened')
        duplicate.unlink()
        try:
            duplicate.symlink_to(self.path)
        except OSError:
            return  # Windows symlink privilege is not present on every runner.
        with self.assertRaises(ProviderError):
            with provider.open_snapshot(provider.scope):
                self.fail('linked source opened')

    def test_utf8_zstd_unknown_and_oversized_bodies_preserve_partial_placeholders(self):
        import zstandard
        zipped = zstandard.ZstdCompressor().compress('压缩虚构通知'.encode())
        too_large = zstandard.ZstdCompressor().compress(b'x' * (4 * 1024 * 1024 + 1))
        malformed = b'\x28\xb5\x2f\xfdinvalid'
        rows = [message(1, content='明文'), message(2, content='UTF8字节'.encode()),
                message(3, content=zipped), message(4, content=b'\xff\xfe'),
                message(5, content=too_large), message(6, content=malformed)]
        database(self.path, rows)
        provider = self.provider()
        with provider.open_snapshot(provider.scope) as snapshot:
            page = snapshot.read_page(snapshot.shards[0], None, 10)
            self.assertEqual([r['content'] for r in page[:3]], ['明文', 'UTF8字节', '压缩虚构通知'])
            self.assertEqual([r['decoded'] for r in page], [True, True, True, False, False, False])
            self.assertEqual([r['content'] for r in page[3:]], ['[未解码消息]'] * 3)

    def test_long_text_utf8_and_zstd_are_bounded_in_characters_and_marked_partial(self):
        import zstandard
        bodies = ['<msg>' + 'x' * 21000 + '</msg>', '签' * 21000]
        values = [value for body in bodies for value in
                  (body, body.encode('utf-8'), zstandard.ZstdCompressor().compress(body.encode('utf-8')))]
        database(self.path, [message(i + 1, content=value) for i, value in enumerate(values)])
        provider = self.provider()
        with provider.open_snapshot(provider.scope) as snapshot:
            rows = snapshot.read_page(snapshot.shards[0], None, 10)
            for row in rows:
                with self.subTest(local_id=row['local_id']):
                    self.assertLessEqual(len(row['content']), 20000)
                    self.assertTrue(row['content'].startswith('[消息过长'))
                    self.assertIn('完整消息未解析', row['content'])
                    self.assertFalse(row['decoded'])

    def test_normal_11329_character_card_and_exact_limit_remain_unchanged(self):
        import zstandard
        bodies = ['签' * 11329, '签' * 20000]
        values = [value for body in bodies for value in
                  (body, body.encode('utf-8'), zstandard.ZstdCompressor().compress(body.encode('utf-8')))]
        database(self.path, [message(i + 1, content=value) for i, value in enumerate(values)])
        provider = self.provider()
        with provider.open_snapshot(provider.scope) as snapshot:
            rows = snapshot.read_page(snapshot.shards[0], None, 10)
            self.assertEqual([row['content'] for row in rows], [bodies[0]] * 3 + [bodies[1]] * 3)
            self.assertTrue(all(row['decoded'] for row in rows))

    def test_truncated_tail_changes_still_change_snapshot_identity(self):
        prefix = '<msg>' + '虚构长卡片' * 5000
        database(self.path, [message(content=prefix + 'A</msg>')])
        provider = self.provider()
        with provider.open_snapshot(provider.scope) as snapshot:
            first = snapshot.snapshot_id
            displayed = snapshot.read_page(snapshot.shards[0], None, 1)[0]['content']
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute(f'UPDATE "{TABLE}" SET message_content=?', (prefix + 'B</msg>',))
        with provider.open_snapshot(provider.scope) as snapshot:
            self.assertEqual(snapshot.read_page(snapshot.shards[0], None, 1)[0]['content'], displayed)
            self.assertNotEqual(snapshot.snapshot_id, first)

    def test_long_card_cannot_block_next_message_in_real_consumer_page(self):
        from xunhub.store import Store
        from xunhub.wechat_background import WechatSnapshotConsumer
        database(self.path, [message(1, content='<msg>' + '签' * 21000 + '</msg>'),
                             message(2, content='虚构后续通知')])
        provider = self.provider()
        store = Store(Path(self.temp.name) / 'hub.sqlite3')
        consumer = WechatSnapshotConsumer(store, provider, provider.scope)
        result = consumer.poll()
        self.assertEqual(result.processed, 2)
        self.assertEqual(store.message_count(), 2)
        self.assertEqual(consumer.poll().processed, 0)

    def test_snapshot_identity_tracks_decoded_content_and_strict_status_for_same_raw(self):
        database(self.path, [message(content=b'unchanged fictional encoded body')])
        provider = self.provider()
        identities = []
        for decoded in [('相同可见内容', False), ('相同可见内容', True), ('恢复后的可见内容', True)]:
            with patch('xunhub.wechat_provider._decode', return_value=decoded):
                with provider.open_snapshot(provider.scope) as snapshot:
                    identities.append(snapshot.snapshot_id)
        self.assertEqual(len(set(identities)), 3)
        # Decoder status must remain a boolean in both rows and identity.
        with patch('xunhub.wechat_provider._decode', return_value=('可见内容', 1)):
            with self.assertRaisesRegex(ProviderError, '^selected_decode_result_invalid$'):
                with provider.open_snapshot(provider.scope):
                    self.fail('non-boolean decode status opened')

    def test_decode_recovery_rescans_completed_snapshot_and_records_recovered_observation(self):
        import json
        from xunhub.store import Store
        from xunhub.wechat_background import WechatSnapshotConsumer
        database(self.path, [message(content=b'unchanged fictional compressed body')])
        provider = self.provider()
        store = Store(Path(self.temp.name) / 'hub-recovery.sqlite3')
        consumer = WechatSnapshotConsumer(store, provider, provider.scope)
        with patch('xunhub.wechat_provider._decode', return_value=('[未解码消息]', False)):
            self.assertEqual(consumer.poll().processed, 1)
        with patch('xunhub.wechat_provider._decode', return_value=('虚构恢复后通知', True)):
            self.assertEqual(consumer.poll().processed, 1)
            self.assertEqual(consumer.poll().processed, 0)
        self.assertEqual(store.message_count(), 1)
        with store.connection() as db:
            observations = [json.loads(row[0]) for row in db.execute(
                'SELECT event_json FROM observations ORDER BY rowid')]
        self.assertEqual(len(observations), 2)
        self.assertEqual(observations[-1]['content'], '虚构恢复后通知')
        self.assertIs(observations[-1]['raw']['decoded'], True)


if __name__ == '__main__':
    unittest.main()
