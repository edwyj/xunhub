"""Resolve image file names from the WeChat hardlink index (read-only).

The index maps the image md5 carried by the message XML to the actual local
file name; the local file name is not derived from the md5. Keys are read via
the existing SQLCipher key source and never leave this process.
"""
import re
import sqlite3
from pathlib import Path

from .sqlite_wal import parse_wal
from .wechat_crypto import decrypt_page

_MD5 = re.compile(r'^[0-9a-fA-F]{32}$')
_NAME = re.compile(r'^[0-9A-Za-z_.-]{1,120}$')
_INDEX = Path('hardlink') / 'hardlink.db'


def _usable(md5, name):
    return (isinstance(md5, str) and isinstance(name, str)
            and _MD5.fullmatch(md5) is not None
            and name not in ('.', '..') and _NAME.fullmatch(name) is not None)


def _rank(name):
    if name.endswith('_h.dat'):
        return 0
    if name.endswith('_t.dat'):
        return 2
    if name.endswith('.dat'):
        return 1
    return 3


def image_names_from_connection(connection):
    """Return ``{md5_lower: best_file_name}`` from an already-opened index database."""
    names = {}
    try:
        rows = connection.execute('SELECT md5, file_name FROM image_hardlink_info_v4')
        for md5, name in rows:
            if not _usable(md5, name):
                continue
            key = md5.lower()
            current = names.get(key)
            if current is None or _rank(name) < _rank(current):
                names[key] = name
    except sqlite3.Error:
        return {}
    return names


def _container_finder(account_dir):
    attach = Path(account_dir) / 'msg' / 'attach'

    def find(name):
        for path in list(attach.glob(f'*/*/Img/{name}')) + list(attach.glob(f'*/{name}')):
            parts = path.parts
            if 'attach' not in parts:
                continue
            index = parts.index('attach')
            if index + 1 < len(parts):
                return parts[index + 1]
        return ''

    return find


def read_image_bindings(account_dir, md5s=None, *, key_source=None,
                        connection_factory=None, path_finder=None):
    """``{md5_lower: {file_name, container}}`` for the requested md5s only.

    The container is taken from where the file actually lives (one exact
    file-name match inside the account's attach tree), never from the
    hardlink ``dir2`` mapping, which does not reliably identify the chat.
    """
    wanted = {value.lower() for value in md5s} if md5s is not None else None
    factory = connection_factory or (lambda account: _open_plaintext(account, key_source))
    connection = None
    try:
        connection = factory(Path(account_dir))
        names = image_names_from_connection(connection)
    except Exception:
        return {}
    finally:
        if connection is not None:
            try:
                connection.close()
            except sqlite3.Error:
                pass
    if wanted is not None:
        names = {key: value for key, value in names.items() if key in wanted}
    find = path_finder or _container_finder(account_dir)
    return {key: {'file_name': name, 'container': find(name)}
            for key, name in names.items()}


def _open_plaintext(account_dir, key_source):
    from .wechat_windows import WindowsKeySource
    path = Path(account_dir) / 'db_storage' / _INDEX
    base = path.read_bytes()
    wal_path = Path(str(path) + '-wal')
    parsed = parse_wal(wal_path.read_bytes()) if wal_path.exists() else None
    first = parsed.pages.get(1, base[:4096]) if parsed else base[:4096]
    source = key_source or WindowsKeySource(Path(account_dir))
    key = source.keys_for({path: first})[path]
    pages = parsed.database_pages if parsed is not None and parsed.database_pages is not None \
        else len(base) // 4096
    plain = bytearray()
    for number in range(1, pages + 1):
        encrypted = parsed.pages.get(number) if parsed is not None else None
        if encrypted is None:
            encrypted = base[(number - 1) * 4096:number * 4096]
        plain.extend(decrypt_page(encrypted, number, key))
    image = bytearray(plain)
    image[18:20] = b'\x01\x01'
    connection = sqlite3.connect(':memory:')
    connection.deserialize(bytes(image))
    connection.execute('PRAGMA temp_store=MEMORY')
    connection.execute('PRAGMA query_only=ON')
    connection.execute('PRAGMA trusted_schema=OFF')
    if connection.execute('PRAGMA quick_check').fetchone() != ('ok',):
        connection.close()
        raise ValueError('index_integrity')
    return connection


def read_image_names(account_dir, *, key_source=None, connection_factory=None):
    """Whole index as a dict; any failure degrades to an empty map."""
    factory = connection_factory or (lambda account: _open_plaintext(account, key_source))
    connection = None
    try:
        connection = factory(Path(account_dir))
        return image_names_from_connection(connection)
    except Exception:
        return {}
    finally:
        if connection is not None:
            try:
                connection.close()
            except sqlite3.Error:
                pass


def annotate_rows(rows, names):
    """Attach ``media_file_name`` to image rows whose XML md5 is in the index."""
    for row in rows:
        if not isinstance(row, dict) or row.get('local_type') != 3:
            continue
        content = row.get('content')
        if not isinstance(content, str):
            continue
        match = re.search(r'md5="([0-9a-f]{32})"', content)
        if match:
            name = names.get(match.group(1))
            if name:
                row['media_file_name'] = name
    return rows
