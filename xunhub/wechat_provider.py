"""Read explicitly selected conversations from stable copied client bytes.

DB/WAL/SHM are read twice with unchanged file identities and byte equality.
Current WAL commits and every effective encrypted page are authenticated
before a private SQLite in-memory image is queried. No plaintext database
or key is written to disk. Only selected rows survive until context exit.

This is a bounded-copy consistency check, not a native client read lock or
proof of platform delivery completeness. Catalog discovery reads only names
and identifiers, never unselected message bodies.
"""
from bisect import bisect_right
from contextlib import contextmanager
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import time

from .adapters.wechat_db import _actor_username
from .wechat_background import WechatCursor, WechatScope, WechatShard
from .wechat_contacts import contact_labels
from .wechat_crypto import CipherError, CipherKey, decrypt_page
from .wechat_hardlink import annotate_rows, read_image_names
from .wechat_snapshot import current_wal


_BODY_LIMIT = 4 * 1024 * 1024
# IncomingEvent.content uses a character limit, independently of decompression
# byte limits. Oversized cards must remain ingestible without claiming a full
# decode or blocking every later row in the same consumer page.
_CONTENT_LIMIT = 20000
_TRUNCATED_PREFIX = '[消息过长，以下仅为截取内容，完整消息未解析]\n'
_MESSAGE_NAME = re.compile(r'message_[0-9]+\.db')
_SQLITE_HEADER = b'SQLite format 3\x00'


class ProviderError(ValueError):
    """A safe error code; client paths, keys and message contents are omitted."""


def _safe_path(path, *, required=True):
    path = Path(path)
    if not path.is_absolute() or '..' in path.parts:
        raise ProviderError('selected_path_invalid')
    for component in (*reversed(path.parents), path):
        try:
            info = component.lstat()
        except FileNotFoundError:
            if component == path and not required:
                continue
            raise ProviderError('selected_path_missing') from None
        if component.is_symlink() or getattr(info, 'st_file_attributes', 0) & 0x400:
            raise ProviderError('selected_path_invalid')
    return path.resolve(strict=required)


def _text(value):
    return isinstance(value, str) and value.strip() and not re.search(r'[\x00-\x1f]', value)


def _fingerprint(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, separators=(',', ':'),
                                     allow_nan=False).encode('utf-8')).hexdigest()


def _message_table(chat_id):
    return 'Msg_' + hashlib.md5(chat_id.encode('utf-8')).hexdigest()


def _bounded_text(content):
    if len(content) <= _CONTENT_LIMIT:
        return content, True
    return (_TRUNCATED_PREFIX + content[:_CONTENT_LIMIT - len(_TRUNCATED_PREFIX)], False)


def _decode(raw):
    if isinstance(raw, str):
        return _bounded_text(raw)
    if not isinstance(raw, bytes):
        return '[未解码消息]', False
    if raw.startswith(b'\x28\xb5\x2f\xfd'):
        try:
            import zstandard
        except ImportError:
            return '[未解码消息]', False
        try:
            # max_output_size alone does not constrain frames whose header
            # advertises a known content size; check it before allocation.
            size = zstandard.frame_content_size(raw)
            if size != zstandard.CONTENTSIZE_UNKNOWN and size > _BODY_LIMIT:
                return '[未解码消息]', False
            raw = zstandard.ZstdDecompressor(max_window_size=4096).decompress(
                raw, max_output_size=_BODY_LIMIT, allow_extra_data=False)
        except zstandard.ZstdError:
            return '[未解码消息]', False
    try:
        if len(raw) <= _BODY_LIMIT:
            return _bounded_text(raw.decode('utf-8'))
    except UnicodeError:
        pass
    return '[未解码消息]', False


class _MemorySnapshot:
    def __init__(self, scope, shards, rows, identity):
        self.scope, self.shards, self.snapshot_id = scope, tuple(shards), identity
        self._rows = rows
        self._cursors = {name: tuple((row['sort_seq'], row['local_id']) for row in values)
                         for name, values in rows.items()}
        self._closed = False

    def read_page(self, shard, after, limit):
        if self._closed:
            raise ProviderError('snapshot_closed')
        if not isinstance(shard, WechatShard) or shard not in self.shards:
            raise ProviderError('snapshot_shard_mismatch')
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 1000:
            raise ProviderError('snapshot_limit_invalid')
        if after is not None and (not isinstance(after, WechatCursor)
                or any(isinstance(value, bool) or not isinstance(value, int)
                       for value in (after.sort_seq, after.local_id))
                or after.sort_seq < 0 or after.local_id < 1):
            raise ProviderError('snapshot_cursor_invalid')
        start = (bisect_right(self._cursors[shard.name], (after.sort_seq, after.local_id))
                 if after is not None else 0)
        return [dict(row) for row in self._rows[shard.name][start:start + limit]]

    def close(self):
        self._closed = True
        self._rows.clear()
        self._cursors.clear()


class WechatDatabaseProvider:
    """Fixed account selection, rediscovered on every snapshot.

    ``since`` is an inclusive original-message timestamp, fixed by setup;
    it is never advanced according to polling time. ``temp_root`` remains
    accepted for callers, but no temporary directory or plaintext file is
    created. Python SQLite must support ``Connection.deserialize``.
    """

    def __init__(self, account_dir, chat_id=None, source_name=None, *, account_id=None,
                 since=0, key_source=None, temp_root=None):
        try:
            self.account_dir = _safe_path(account_dir)
            self.storage = _safe_path(self.account_dir / 'db_storage')
            if not self.account_dir.is_dir() or not self.storage.is_dir():
                raise ProviderError('selected_path_invalid')
        except ProviderError:
            raise
        except (OSError, TypeError, ValueError):
            raise ProviderError('selected_path_invalid') from None
        if account_id is None:
            account_id = hashlib.sha256(self.account_dir.name.encode('utf-8')).hexdigest()[:20]
        if (not _text(account_id) or (chat_id, source_name) != (None, None)
                and not all(_text(value) for value in (chat_id, source_name))):
            raise ProviderError('selected_scope_invalid')
        if (isinstance(since, bool) or not isinstance(since, (int, float))
                or isinstance(since, float) and not math.isfinite(since)
                or not 0 <= since <= 0x7fffffffffffffff):
            raise ProviderError('selected_since_invalid')
        self.account_id = account_id.strip()
        self.scope = (WechatScope(self.account_id, chat_id.strip(), source_name.strip())
                      if chat_id is not None else None)
        self.since = since
        if key_source is None:
            from .wechat_windows import WindowsKeySource
            key_source = WindowsKeySource(self.account_dir)
        self._key_source = key_source
        self._media_names_cache = None
        self._media_names_at = 0.0
        self._contact_cache = {}
        self._contact_cache_until = 0.0

    def _media_names(self):
        """Cached md5 -> local file name map from the hardlink index."""
        now = time.monotonic()
        if self._media_names_cache is not None and now - self._media_names_at < 300:
            return self._media_names_cache
        names = read_image_names(self.account_dir, key_source=self._key_source)
        self._media_names_cache, self._media_names_at = names, now
        return names

    def _discover(self):
        _safe_path(self.storage)
        paths, names = [], set()
        def failed(error):
            raise ProviderError('message_discovery_failed') from None
        for directory, folders, files in os.walk(self.storage, followlinks=False, onerror=failed):
            for name in folders:
                _safe_path(Path(directory) / name)
            for name in files:
                if not _MESSAGE_NAME.fullmatch(name):
                    continue
                path = _safe_path(Path(directory) / name)
                if not path.is_file() or not path.is_relative_to(self.storage):
                    raise ProviderError('selected_path_invalid')
                if name in names:
                    raise ProviderError('duplicate_message_shard')
                paths.append(path)
                names.add(name)
        if not paths:
            raise ProviderError('message_databases_missing')
        return tuple(sorted(paths, key=lambda path: path.name))

    def _signature(self, path):
        _safe_path(path, required=False)
        try:
            info = path.stat()
        except FileNotFoundError:
            return None
        return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns

    def _copied_sources(self, discover=None):
        discover = discover or self._discover
        for _ in range(3):
            try:
                files = discover()
                paths = tuple(part for path in files for part in
                              (path, Path(str(path) + '-wal'), Path(str(path) + '-shm')))
                before = {path: self._signature(path) for path in paths}
                first = {path: path.read_bytes() if before[path] is not None else None for path in paths}
                middle = {path: self._signature(path) for path in paths}
                second = {path: path.read_bytes() if middle[path] is not None else None for path in paths}
                after = {path: self._signature(path) for path in paths}
                if before == middle == after and first == second and discover() == files:
                    return files, first, before
            except OSError:
                continue
        raise ProviderError('source_did_not_stabilize')

    @contextmanager
    def _sqlite_image(self, plaintext):
        if not hasattr(sqlite3.Connection, 'deserialize'):
            raise ProviderError('sqlite_memory_deserialize_unavailable')
        if plaintext[:16] != _SQLITE_HEADER:
            raise ProviderError('decrypted_database_header_invalid')
        # This finished private image has no WAL file. SQLite's deserialize
        # cannot open a WAL-mode header, so use rollback journal header flags
        # only in the isolated memory image. Source bytes remain unchanged.
        image = bytearray(plaintext)
        image[18:20] = b'\x01\x01'
        connection = sqlite3.connect(':memory:')
        try:
            connection.deserialize(bytes(image))
            del image
            connection.execute('PRAGMA temp_store=MEMORY')
            connection.execute('PRAGMA query_only=ON')
            connection.execute('PRAGMA trusted_schema=OFF')
            if connection.execute('PRAGMA quick_check').fetchone() != ('ok',):
                raise ProviderError('snapshot_integrity_check_failed')
            yield connection
        except sqlite3.Error:
            raise ProviderError('snapshot_sqlite_invalid') from None
        finally:
            connection.close()

    def _selected_rows(self, plaintext):
        with self._sqlite_image(plaintext) as connection:
            return self._rows_for(connection, _message_table(self.scope.chat_id), self.since)

    def _rows_for(self, connection, table, since):
        try:
            if not connection.execute('SELECT 1 FROM sqlite_schema WHERE type=? AND name=?',
                                      ('table', table)).fetchone():
                return None, None
            columns = {column[1] for column in connection.execute(f'PRAGMA table_info("{table}")')}
            sender_column = 'real_sender_id' if 'real_sender_id' in columns else 'NULL'
            has_mapping = bool(sender_column != 'NULL' and connection.execute(
                'SELECT 1 FROM sqlite_schema WHERE type=? AND name=?', ('table', 'Name2Id')).fetchone())
            if has_mapping:
                mapping_columns = {column[1].casefold() for column in
                                   connection.execute('PRAGMA table_info("Name2Id")')}
                has_mapping = 'user_name' in mapping_columns and 'rowid' not in mapping_columns
            actors = {}

            def actor_for(sender_id):
                nonlocal has_mapping
                if not has_mapping or type(sender_id) is not int or sender_id <= 0:
                    return None
                if sender_id not in actors:
                    try:
                        selected = connection.execute(
                            'SELECT user_name FROM "Name2Id" WHERE rowid=?', (sender_id,)).fetchone()
                    except sqlite3.Error:
                        # An incompatible optional mapping cannot block message collection.
                        has_mapping = False
                        return None
                    actors[sender_id] = _actor_username(selected[0]) if selected else None
                return actors[sender_id]

            query = (f'SELECT local_id,server_id,sort_seq,create_time,local_type,message_content,{sender_column} '
                     f'FROM "{table}" WHERE create_time>=? ORDER BY sort_seq,local_id')
            rows, fingerprints, previous = [], [], None
            for local_id, server_id, sort_seq, timestamp, local_type, raw, sender_id in connection.execute(query, (since,)):
                if (any(isinstance(value, bool) or not isinstance(value, int) or value < minimum
                        for value, minimum in ((local_id, 1), (sort_seq, 0), (local_type, 0)))
                        or isinstance(timestamp, bool) or not isinstance(timestamp, (int, float))
                        or isinstance(timestamp, float) and not math.isfinite(timestamp)
                        or server_id is not None and not isinstance(server_id, (int, str))):
                    raise ProviderError('selected_row_invalid')
                cursor = sort_seq, local_id
                if previous is not None and cursor <= previous:
                    raise ProviderError('selected_row_order_invalid')
                previous = cursor
                content, decoded = _decode(raw)
                if not isinstance(content, str) or not isinstance(decoded, bool):
                    raise ProviderError('selected_decode_result_invalid')
                row = dict(local_id=local_id, server_id=server_id, sort_seq=sort_seq,
                           create_time=timestamp, local_type=local_type, content=content,
                           sender='未知发送人', decoded=decoded)
                if actor := actor_for(sender_id):
                    row['platform_actor_username'] = actor
                rows.append(row)
                body = raw if isinstance(raw, bytes) else str(raw).encode('utf-8')
                fingerprints.append([local_id, server_id, sort_seq, timestamp, local_type,
                                     type(raw).__name__, hashlib.sha256(body).hexdigest(),
                                     # The immutable snapshot includes returned
                                     # decode results, not only client bytes.
                                     # Dependency/decoder recovery must replay a
                                     # previously completed selected snapshot.
                                     _fingerprint(row)])
            if any(row['local_type'] == 3 for row in rows):
                annotate_rows(rows, self._media_names())
            return rows, _fingerprint(fingerprints)
        except sqlite3.Error:
            raise ProviderError('snapshot_sqlite_invalid') from None

    def _database_images(self, discover=None):
        try:
            files, copied, signatures = self._copied_sources(discover)
            formats, first_pages = {}, {}
            for path in files:
                base, wal, shm = (copied[part] for part in
                                  (path, Path(str(path) + '-wal'), Path(str(path) + '-shm')))
                if not base or len(base) % 4096:
                    raise ProviderError('database_page_alignment')
                if (wal is None) != (shm is None):
                    raise ProviderError('wal_index_missing')
                parsed = current_wal(wal, shm) if wal is not None else None
                if parsed is not None and parsed.page_size != 4096:
                    raise ProviderError('unsupported_page_size')
                formats[path] = parsed
                first_pages[path] = parsed.pages.get(1, base[:4096]) if parsed else base[:4096]
            keys = self._key_source.keys_for(first_pages)
            if (not isinstance(keys, dict)
                    or any(not isinstance(keys.get(path), CipherKey) for path in files)):
                raise ProviderError('database_keys_incomplete')
            for path in files:
                base, parsed, key = copied[path], formats[path], keys[path]
                pages = parsed.database_pages if parsed and parsed.database_pages is not None else len(base) // 4096
                plaintext = bytearray()
                for number in range(1, pages + 1):
                    encrypted = (parsed.pages.get(number) if parsed is not None else None)
                    if encrypted is None:
                        encrypted = base[(number - 1) * 4096:number * 4096]
                    plaintext.extend(decrypt_page(encrypted, number, key))
                generation = _fingerprint([path.relative_to(self.storage).as_posix(),
                                           *signatures[path][:2], key.salt.hex()])
                shard = WechatShard(path.name, generation, 'committed' if parsed is not None else 'main_only')
                yield shard, plaintext
        except ProviderError:
            raise
        except CipherError:
            raise ProviderError('database_page_authentication_failed') from None
        except Exception:
            raise ProviderError('wechat_snapshot_failed') from None

    def _catalog_ids(self, connection):
        tables = {row[0] for row in connection.execute(
            "SELECT name FROM sqlite_schema WHERE type='table' AND name GLOB 'Msg_*'")}
        if not tables or not connection.execute(
                'SELECT 1 FROM sqlite_schema WHERE type=? AND name=?', ('table', 'Name2Id')).fetchone():
            return {}
        ids = {}
        own_id = re.sub(r'_[0-9a-f]{4}$', '', self.account_dir.name, flags=re.IGNORECASE)
        try:
            users = connection.execute('SELECT DISTINCT user_name FROM "Name2Id"')
            for (chat_id,) in users:
                if not isinstance(chat_id, str) or chat_id == own_id:
                    continue
                if re.fullmatch(r'[A-Za-z0-9_-]{1,118}@chatroom', chat_id):
                    kind = 'group'
                elif re.fullmatch(r'wxid_[A-Za-z0-9_-]{1,123}', chat_id):
                    kind = 'direct'
                else:
                    continue
                if _message_table(chat_id) in tables:
                    ids[chat_id] = kind
        except sqlite3.Error:
            return {}
        return ids

    def _contact_labels(self, lookups):
        now = time.monotonic()
        if now >= self._contact_cache_until:
            self._contact_cache.clear()
            self._contact_cache_until = now + 60
        missing = lookups - self._contact_cache.keys()
        if missing:
            contact_path = self.storage / 'contact' / 'contact.db'
            self._contact_cache.update(dict.fromkeys(missing))
            try:
                if contact_path.is_file():
                    for _, plaintext in self._database_images(lambda: (_safe_path(contact_path),)):
                        with self._sqlite_image(plaintext) as connection:
                            self._contact_cache.update(contact_labels(connection, missing))
            except (ProviderError, OSError):
                pass
        return self._contact_cache

    @contextmanager
    def open_snapshots(self, selections, *, discover=False):
        """Reuse one authenticated set of shards for the chosen conversations."""
        for scope, since in selections.items():
            if (not isinstance(scope, WechatScope) or scope.account_id != self.account_id
                    or not all(_text(value) for value in (scope.chat_id, scope.source_name))):
                raise ProviderError('selected_scope_mismatch')
            if (type(since) not in (int, float) or not math.isfinite(since)
                    or not 0 <= since <= 0x7fffffffffffffff):
                raise ProviderError('selected_since_invalid')
        tables = {scope: _message_table(scope.chat_id) for scope in selections}
        retained = {scope: {} for scope in selections}
        manifests = {scope: [] for scope in selections}
        failures, ids = {}, {}
        if selections or discover:
            for shard, plaintext in self._database_images():
                with self._sqlite_image(plaintext) as connection:
                    if discover:
                        ids.update(self._catalog_ids(connection))
                    for scope, since in selections.items():
                        if scope in failures:
                            continue
                        try:
                            rows, digest = self._rows_for(connection, tables[scope], since)
                        except ProviderError as error:
                            failures[scope] = ProviderError(str(error))
                            retained[scope].clear()
                            manifests[scope].clear()
                            continue
                        if rows is not None:
                            for row in rows:
                                row['shard'] = shard.name
                            retained[scope][shard.name] = tuple(rows)
                            manifests[scope].append((shard, digest))
                del plaintext
        actors = {scope: {row['platform_actor_username'] for rows in shards.values() for row in rows
                          if 'platform_actor_username' in row} for scope, shards in retained.items()}
        rooms = {scope: scope.chat_id for scope in selections if scope.chat_id.casefold().endswith('@chatroom')}
        lookups = {(None, chat_id) for chat_id in ids}
        for scope, usernames in actors.items():
            lookups.update((None, username) for username in usernames)
            if scope in rooms:
                lookups.update((rooms[scope], username) for username in usernames)
        labels = self._contact_labels(lookups)
        catalog = tuple((ids[chat_id], chat_id, (labels.get((None, chat_id)) or (chat_id,))[0])
                        for chat_id in sorted(ids))
        snapshots = dict(failures)
        for scope, since in selections.items():
            if scope not in failures:
                manifest = manifests[scope]
                sender_labels = {}
                for username in actors[scope]:
                    label = labels.get((rooms.get(scope), username)) or labels.get((None, username))
                    if label:
                        sender_labels[username] = label
                for rows in retained[scope].values():
                    for row in rows:
                        if label := sender_labels.get(row.get('platform_actor_username')):
                            row['sender'], row['sender_name_source'] = label[0][:120], label[1]
                parts = [scope.account_id, scope.chat_id, since,
                         [[shard.name, shard.generation, digest] for shard, digest in manifest]]
                if sender_labels:
                    parts.append(sorted(sender_labels.items()))
                identity = _fingerprint(parts)
                snapshots[scope] = _MemorySnapshot(scope, [shard for shard, _ in manifest], retained[scope], identity)
        try:
            yield snapshots, catalog
        finally:
            for snapshot in snapshots.values():
                if isinstance(snapshot, _MemorySnapshot):
                    snapshot.close()

    @contextmanager
    def open_snapshot(self, scope):
        if self.scope is None or scope != self.scope:
            raise ProviderError('selected_scope_mismatch')
        with self.open_snapshots({scope: self.since}) as (snapshots, _):
            snapshot = snapshots[scope]
            if isinstance(snapshot, ProviderError):
                raise snapshot
            yield snapshot
