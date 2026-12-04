"""Read only explicitly selected QQ conversations from authenticated copied bytes.

No SQLite connection opens the client's path. DB/WAL/SHM are copied twice,
their identities and bytes must agree, and only a private in-memory image
is queried. This bounded consistency check cannot prove platform delivery.
"""
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
import re
import sqlite3
import struct

from .qq_crypto import QQCipherError, decrypt_page
from .wechat_snapshot import current_wal


_PAGE_SIZE = 4096
_OUTER_HEADER = 1024
_MAX_PAGES = 150000
_ROW_LIMIT = 10000
_CATALOG_ROWS = 2048
_CATALOG_TARGETS = 300
_METADATA_ROWS = 1500
_METADATA_PAGES = 16384
_SQLITE_HEADER = b'SQLite format 3\x00'


class ProviderError(ValueError):
    """Fixed diagnostic codes only; never a client path, key or message."""


@dataclass(frozen=True)
class ScopeReadFailure:
    code: str


@dataclass(frozen=True)
class ScopeReadFallback:
    rows: tuple[dict, ...]


_READ_FAILURE_CODES = frozenset({
    'selected_path_invalid', 'selected_path_missing', 'selected_row_invalid',
    'selected_scope_invalid', 'source_metadata_unavailable', 'snapshot_size_limit',
    'source_did_not_stabilize', 'database_page_alignment', 'wal_index_missing',
    'wal_snapshot_invalid', 'unsupported_page_size', 'decrypted_database_header_invalid',
    'logical_page_bound_unverified', 'nonzero_pages_outside_logical_bound',
    'database_page_missing', 'sqlite_memory_deserialize_unavailable',
    'snapshot_integrity_check_failed', 'selected_table_schema_unsupported',
    'selected_rows_overflow', 'snapshot_sqlite_invalid', 'selected_since_invalid',
    'database_page_authentication_failed', 'qq_snapshot_failed',
})


def read_failure_code(error):
    """Expose reviewed provider codes; never arbitrary exception text or names."""
    if (type(error) is ProviderError and len(error.args) == 1
            and type(error.args[0]) is str and error.args[0] in _READ_FAILURE_CODES):
        return error.args[0]
    return 'read_failed'


def _decimal(value):
    return (isinstance(value, str) and re.fullmatch(r'[1-9][0-9]{0,18}', value)
            and int(value) <= 0x7fffffffffffffff)


def _catalog_label(value):
    if isinstance(value, str) and not any(ord(c) < 32 for c in value):
        return value.strip()[:120]
    return ''


def _safe_path(path, *, required=True):
    if not path.is_absolute() or '..' in path.parts:
        raise ProviderError('selected_path_invalid')
    for component in (*reversed(path.parents), path):
        try:
            info = component.lstat()
        except FileNotFoundError:
            if not required:
                return path
            raise ProviderError('selected_path_missing') from None
        if component.is_symlink() or getattr(info, 'st_file_attributes', 0) & 0x400:
            raise ProviderError('selected_path_invalid')
    return path


def _native_id(value):
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        raise ProviderError('selected_row_invalid')
    if isinstance(value, str) and not re.fullmatch(r'-?(?:0|[1-9][0-9]{0,19})', value):
        raise ProviderError('selected_row_invalid')
    number = int(value)
    if not -(1 << 63) <= number < 1 << 64:
        raise ProviderError('selected_row_invalid')
    return str(number)


class QQDatabaseProvider:
    """Fixed account and an explicit conversation whitelist for each read.

    ``signature`` is metadata identity only, not online evidence. A caller
    must keep validating the live key source even when metadata is equal.
    """

    def __init__(self, account_dir, account_id, groups, *, people=None, key_source=None):
        try:
            account = Path(account_dir)
            if (not account.is_absolute() or '..' in account.parts
                    or not _decimal(account_id) or account.name != account_id
                    or people is None and not groups):
                raise ProviderError('selected_scope_invalid')
        except (TypeError, OSError):
            raise ProviderError('selected_scope_invalid') from None
        self.account_dir = account
        self.account_id = account_id
        self.set_targets(groups, {} if people is None else people)
        self.path = account/'nt_qq'/'nt_db'/'nt_msg.db'
        self._paths = (self.path, Path(str(self.path)+'-wal'), Path(str(self.path)+'-shm'))
        self._key_source = key_source
        self._metadata_key_sources = {name: key_source for name in ('group_info.db', 'profile_info.db')
                                      if key_source is not None}

    def set_targets(self, groups, people):
        for targets in (groups, people):
            if not isinstance(targets, dict) or any(
                    not _decimal(target) or not isinstance(name, str)
                    or not name.strip() or len(name.strip()) > 120
                    for target, name in targets.items()):
                raise ProviderError('selected_scope_invalid')
        self.groups = dict(groups)
        self.people = dict(people)

    @staticmethod
    def _columns(connection, table):
        schema = connection.execute('SELECT type,sql FROM sqlite_schema WHERE name=?', (table,)).fetchone()
        if (not schema or schema[0] != 'table' or not isinstance(schema[1], str)
                or not re.match(r'^CREATE\s+TABLE\b', schema[1], re.IGNORECASE)):
            raise ProviderError('selected_table_schema_unsupported')
        return {row[1] for row in connection.execute(f'PRAGMA table_info({table})')}

    def _catalog_entries(self, connection):
        for table, kind, names, prefix in (
                ('group_msg_table', 'group', self.groups, 'QQ群 '),
                ('c2c_msg_table', 'direct', self.people, 'QQ私聊 ')):
            try:
                columns = self._columns(connection, table)
            except ProviderError:
                continue
            if not {'40001', '40003', '40030', '40033', '40050', '40011', '40800'} <= columns:
                continue
            # Catalog reads only conversation and sender metadata from a bounded
            # slice. A private nickname is usable only on a row sent by the peer.
            nick = '"40093"' if kind == 'direct' and '40093' in columns else 'NULL'
            candidates = {}
            for target, sender, name in connection.execute(
                    f'SELECT "40030","40033",{nick} FROM {table} ORDER BY "40001" DESC LIMIT ?',
                    (_CATALOG_ROWS,)):
                target_id = str(target)
                if not _decimal(target_id):
                    continue
                if target_id not in candidates and len(candidates) >= _CATALOG_TARGETS:
                    continue
                peer_name = _catalog_label(name) if sender == target else ''
                if target_id not in candidates or not candidates[target_id]:
                    candidates[target_id] = names.get(target_id) or peer_name
            for target_id, name in candidates.items():
                yield kind, target_id, name or prefix + target_id

    def _file_signature(self, path):
        _safe_path(path, required=False)
        try:
            info = path.stat()
        except FileNotFoundError:
            return None
        if not path.is_file():
            raise ProviderError('selected_path_invalid')
        return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns

    def signature(self):
        """Return only safe stat identities without reading ciphertext or keys."""
        return self._source_signature(self._paths)

    def _source_signature(self, paths):
        try:
            return tuple(self._file_signature(path) for path in paths)
        except ProviderError:
            raise
        except OSError:
            raise ProviderError('source_metadata_unavailable') from None

    def _copied_sources(self, paths=None):
        signature = self.signature if paths is None else lambda: self._source_signature(paths)
        max_pages = _MAX_PAGES if paths is None else _METADATA_PAGES
        paths = self._paths if paths is None else paths
        _safe_path(self.account_dir)
        _safe_path(paths[0])

        def check_sizes(identities):
            # Recheck every stat phase, including the middle phase before
            # opening a second copy. A checked old length is not an I/O bound.
            limits = (_OUTER_HEADER+max_pages*_PAGE_SIZE,
                      max_pages*(_PAGE_SIZE+24)*2+32,
                      max_pages*(_PAGE_SIZE+24)*2+32)
            if (identities[0] is None or any(value is not None and not 0 <= value[2] <= limit
                                            for value,limit in zip(identities,limits))):
                raise ProviderError('snapshot_size_limit')

        def copied(path,identity):
            if identity is None:
                return None
            expected = identity[2]
            with path.open('rb') as stream:
                # One extra byte detects growth without allocating an
                # unbounded read. Short reads also invalidate this attempt.
                value = stream.read(expected+1)
            if len(value) != expected:
                raise OSError('source_copy_length_changed')
            return value

        for _ in range(3):
            try:
                before = signature()
                check_sizes(before)
                first = tuple(copied(path,identity) for path,identity in zip(paths,before))
                middle = signature()
                check_sizes(middle)
                second = tuple(copied(path,identity) for path,identity in zip(paths,middle))
                after = signature()
                check_sizes(after)
                if before == middle == after and first == second:
                    return first
            except OSError:
                continue
        raise ProviderError('source_did_not_stabilize')

    def _plaintext(self, base, wal, shm, *, key_source=None):
        if not base or len(base) <= _OUTER_HEADER or (len(base)-_OUTER_HEADER) % _PAGE_SIZE:
            raise ProviderError('database_page_alignment')
        if (wal is None) != (shm is None):
            raise ProviderError('wal_index_missing')
        try:
            parsed = current_wal(wal,shm) if wal is not None else None
        except (ValueError, TypeError, struct.error):
            raise ProviderError('wal_snapshot_invalid') from None
        if parsed is not None and parsed.page_size != _PAGE_SIZE:
            raise ProviderError('unsupported_page_size')
        physical = (len(base)-_OUTER_HEADER)//_PAGE_SIZE
        committed = parsed.database_pages if parsed is not None else None
        container = committed if committed is not None else physical
        if not 1 <= container <= _MAX_PAGES:
            raise ProviderError('snapshot_size_limit')
        # Use the CURRENT committed page one before deciding logical size.
        # WAL growth must not be truncated against an older main header.
        first = parsed.pages.get(1,base[_OUTER_HEADER:_OUTER_HEADER+_PAGE_SIZE]) if parsed else \
                base[_OUTER_HEADER:_OUTER_HEADER+_PAGE_SIZE]
        if key_source is None:
            if self._key_source is None:
                from .qq_windows import WindowsQQKeySource
                self._key_source = WindowsQQKeySource(self.account_dir)
            key_source = self._key_source
        key = key_source.key_for(first)
        page_one = decrypt_page(first,1,key)
        if (len(page_one) != _PAGE_SIZE or page_one[:16] != _SQLITE_HEADER
                or page_one[16:18] != b'\x10\x00'):
            raise ProviderError('decrypted_database_header_invalid')
        logical = struct.unpack_from('>I',page_one,28)[0]
        if (page_one[24:28] != page_one[92:96] or not 1 <= logical <= container):
            raise ProviderError('logical_page_bound_unverified')
        # A preallocated suffix can only be ignored with zero evidence in
        # both sources, even if one of those pages would be overridden.
        if (any(memoryview(base)[_OUTER_HEADER+logical*_PAGE_SIZE:])
                or parsed is not None and any(any(page) for number,page in parsed.pages.items()
                                             if number > logical)):
            raise ProviderError('nonzero_pages_outside_logical_bound')
        plain = bytearray(page_one)
        for number in range(2,logical+1):
            encrypted = parsed.pages.get(number) if parsed else None
            if encrypted is None:
                start = _OUTER_HEADER+(number-1)*_PAGE_SIZE
                encrypted = base[start:start+_PAGE_SIZE]
            if len(encrypted) != _PAGE_SIZE:
                raise ProviderError('database_page_missing')
            plain.extend(decrypt_page(encrypted,number,key))
        return plain

    @contextmanager
    def _snapshot_connection(self, plaintext):
        if not hasattr(sqlite3.Connection,'deserialize'):
            raise ProviderError('sqlite_memory_deserialize_unavailable')
        # Deserialize cannot open a WAL-mode image. Only this private image
        # changes journal flags; SQLite reserve bytes remain untouched.
        plaintext[18:20] = b'\x01\x01'
        connection = sqlite3.connect(':memory:')
        try:
            connection.deserialize(plaintext)
            connection.execute('PRAGMA temp_store=MEMORY')
            connection.execute('PRAGMA query_only=ON')
            connection.execute('PRAGMA trusted_schema=OFF')
            if connection.execute('PRAGMA quick_check').fetchall() != [('ok',)]:
                raise ProviderError('snapshot_integrity_check_failed')
            yield connection
        except sqlite3.Error:
            raise ProviderError('snapshot_sqlite_invalid') from None
        finally:
            connection.close()

    def _selected_rows(self, plaintext, since, discover, fallback_since):
        with self._snapshot_connection(plaintext) as connection:
            if discover is not None:
                discover(tuple(self._catalog_entries(connection)))
            retained = {}
            for direct, table, targets in ((False, 'group_msg_table', self.groups),
                                           (True, 'c2c_msg_table', self.people)):
                try:
                    retained.update(self._read_table(connection, table, targets, since,
                                                     fallback_since, direct=direct))
                except (ProviderError, sqlite3.Error) as error:
                    if not (self.groups and self.people):
                        raise
                    code = read_failure_code(error) if isinstance(error, ProviderError) else 'snapshot_sqlite_invalid'
                    retained.update({('direct:' if direct else '') + target: ScopeReadFailure(code)
                                     for target in targets})
            if retained and all(isinstance(value, ScopeReadFailure) for value in retained.values()):
                raise ProviderError(next(iter(retained.values())).code)
            return retained

    def _group_names(self, connection):
        if not {'60001', '60007'} <= self._columns(connection, 'group_list'):
            return []
        return connection.execute('SELECT "60001", "60007" FROM group_list ORDER BY "60001" LIMIT ?',
                                  (_METADATA_ROWS,)).fetchall()

    def _buddy_names(self, connection):
        if '1002' not in self._columns(connection, 'buddy_list'):
            return []
        for table in ('profile_info_v6', 'profile_info_v2'):
            try:
                columns = self._columns(connection, table)
            except ProviderError:
                continue
            if not {'1002', '20002'} <= columns:
                continue
            remark = 'p."20009"' if '20009' in columns else 'NULL'
            rows = connection.execute(f'''SELECT b."1002", {remark}, p."20002"
                FROM buddy_list b JOIN {table} p ON b."1002"=p."1002"
                ORDER BY b."1002" LIMIT ?''', (_METADATA_ROWS,))
            return [(account, _catalog_label(custom) or _catalog_label(nickname))
                    for account, custom, nickname in rows]
        return []

    def _catalog_with_names(self, entries):
        from .qq_windows import KeySourceError, WindowsQQKeySource

        names = {(kind, target): name for kind, target, name in entries}
        for kind, filename, lookup in (('group', 'group_info.db', self._group_names),
                                      ('direct', 'profile_info.db', self._buddy_names)):
            path = self.path.with_name(filename)
            paths = (path, Path(str(path) + '-wal'), Path(str(path) + '-shm'))
            try:
                copied = self._copied_sources(paths)
                if filename not in self._metadata_key_sources:
                    # An optional name lookup must not take the normal message
                    # reader's key cache or full scan budget.
                    self._metadata_key_sources[filename] = WindowsQQKeySource(self.account_dir, _timeout=3.0)
                snapshot = self._plaintext(*copied, key_source=self._metadata_key_sources[filename])
                del copied
                with self._snapshot_connection(snapshot) as connection:
                    rows = lookup(connection)
                del snapshot
            except (ProviderError, QQCipherError, KeySourceError, OSError):
                continue
            for identity, value in rows:
                if type(identity) is int and -(2 ** 31) <= identity < 0:
                    identity += 2 ** 32
                target, name = str(identity), _catalog_label(value)
                if _decimal(target) and name and (kind == 'group' or target != self.account_id):
                    names[kind, target] = name
        return tuple((kind, target, name) for (kind, target), name in names.items())

    def _read_table(self, connection, table, targets, since, fallback_since, *, direct=False):
        retained = {}
        if targets:
            columns = self._columns(connection, table)
            if not {'40001','40003','40030','40033','40050','40011','40800'} <= columns:
                raise ProviderError('selected_table_schema_unsupported')
            card = '"40090"' if not direct and '40090' in columns else 'NULL'
            nick = '"40093"' if '40093' in columns else 'NULL'
            # C2C 40850 identifies a reaction target, not a group-style reply.
            reply = '"40850"' if not direct and '40850' in columns else 'NULL'
            fields = f'"40001","40003","40030","40033","40050","40011","40800",{card},{nick},{reply}'
            for target in targets:
                scope = 'direct:' + target if direct else target
                used_fallback = False
                if since is None:
                    sql = f'SELECT {fields} FROM {table} WHERE "40030"=? ORDER BY "40050" DESC,"40001" DESC LIMIT 20'
                    values = connection.execute(sql,(int(target),)).fetchall()
                    values.reverse()
                else:
                    sql = f'SELECT {fields} FROM {table} WHERE "40030"=? AND "40050">=? ORDER BY "40050","40001" LIMIT ?'
                    values = connection.execute(sql,(int(target),since[scope],_ROW_LIMIT+1)).fetchall()
                    if len(values) > _ROW_LIMIT and scope in fallback_since:
                        # Retry the normal window in the same verified snapshot.
                        used_fallback = True
                        values = connection.execute(sql, (int(target), fallback_since[scope],
                                                          _ROW_LIMIT + 1)).fetchall()
                    if len(values) > _ROW_LIMIT:
                        if used_fallback:
                            retained[scope] = ScopeReadFailure('selected_rows_overflow')
                            continue
                        raise ProviderError('selected_rows_overflow')
                rows = []
                for native,sequence,selected,sender,timestamp,msg_type,body,card,nick,reply_seq in values:
                    if (str(selected) != target or isinstance(sequence,bool) or not isinstance(sequence,int)
                            or not 0 <= sequence < 1 << 64 or not isinstance(msg_type,int)
                            or msg_type < 0 or not isinstance(body,(bytes,type(None)))):
                        raise ProviderError('selected_row_invalid')
                    identity = _native_id(native)
                    reply_id = None
                    if isinstance(reply_seq,int) and not isinstance(reply_seq,bool) and reply_seq > 0:
                        matches = connection.execute('SELECT "40001" FROM group_msg_table WHERE "40030"=? AND "40003"=? LIMIT 2',
                                                     (int(target),reply_seq)).fetchall()
                        if len(matches)==1:
                            reply_id = _native_id(matches[0][0])
                    sender_name = next((s.strip()[:120] for s in (card,nick) if isinstance(s,str) and s.strip()),'未知发送人')
                    message = dict(message_id=identity,sequence=sequence,
                                   sender_id=_native_id(sender if sender is not None else 0),
                                   sender_name=sender_name,timestamp=timestamp,msg_type=msg_type,
                                   body=body if body is not None else b'',reply_to_id=reply_id)
                    message['peer_id' if direct else 'group_id'] = target
                    rows.append(message)
                retained[scope] = ScopeReadFallback(tuple(rows)) if used_fallback else tuple(rows)
        return retained

    def read(self, since=None, *, discover=None, fallback_since=None):
        scopes = {*self.groups, *('direct:' + target for target in self.people)}
        if since is not None and (not isinstance(since,dict) or set(since) != scopes
                or any(isinstance(value,bool) or not isinstance(value,int) or not 0 <= value <= 253402300799
                       for value in since.values())):
            raise ProviderError('selected_since_invalid')
        if fallback_since is not None and (since is None or not isinstance(fallback_since, dict)
                or any(scope not in since or type(value) is not int or not since[scope] < value <= 253402300799
                       for scope, value in fallback_since.items())):
            raise ProviderError('selected_since_invalid')
        if not scopes and discover is None:
            return {}
        try:
            base,wal,shm = self._copied_sources()
            plain = self._plaintext(base,wal,shm)
            del base,wal,shm
            entries = [] if discover is not None else None
            try:
                rows = self._selected_rows(plain, since, entries.extend if entries is not None else None,
                                           fallback_since or {})
            finally:
                del plain
            if entries is not None:
                discover(self._catalog_with_names(entries))
            return rows
        except ProviderError:
            raise
        except QQCipherError:
            raise ProviderError('database_page_authentication_failed') from None
        except Exception:
            raise ProviderError('qq_snapshot_failed') from None
