"""Read-only discovery of local QQ and WeChat account directories.

Only directory names and the existence of known structure are inspected. No
file is opened or read, no path is written to a log, and candidate paths stay
outside every diagnostic message.
"""
import argparse
import json
import os
from pathlib import Path
import sys


_FILE_ATTRIBUTE_REPARSE_POINT = 0x400
_CLIENTS = ('qq', 'wechat')


def _default_roots(client):
    documents = Path.home() / 'Documents'
    if client == 'qq':
        return [documents / 'Tencent Files']
    if client == 'wechat':
        return [documents / 'xwechat_files', documents / 'WeChat Files']
    raise ValueError('unknown client')


def _is_reparse(path):
    """Treat symlinks/reparse points and unreadable entries as unsafe."""
    try:
        if path.is_symlink():
            return True
        info = path.lstat()
        return bool(getattr(info, 'st_file_attributes', 0) & _FILE_ATTRIBUTE_REPARSE_POINT)
    except (OSError, ValueError):
        return True


def _qq_candidate(account_dir):
    name = account_dir.name
    if not (name.isascii() and name.isdigit()):
        return False
    message_dir = account_dir / 'nt_qq'
    database_dir = message_dir / 'nt_db'
    database = database_dir / 'nt_msg.db'
    if _is_reparse(message_dir) or _is_reparse(database_dir) or _is_reparse(database):
        return False
    return database.is_file()


def _wechat_candidate(account_dir):
    storage = account_dir / 'db_storage'
    if _is_reparse(storage):
        return False
    return storage.is_dir()


def _client_predicate(client):
    if client == 'qq':
        return _qq_candidate
    if client == 'wechat':
        return _wechat_candidate
    raise ValueError('unknown client')


def validate(client, path):
    """Return the account name for one explicitly selected account folder.

    Raises ``ValueError`` for a path that is not a real account directory. The
    caller is responsible for keeping the path out of logs and error messages.
    """
    predicate = _client_predicate(client)
    account_dir = Path(path)
    if _is_reparse(account_dir) or not account_dir.is_dir():
        raise ValueError('account_discovery_invalid_path')
    try:
        if not predicate(account_dir):
            raise ValueError('account_discovery_invalid_path')
    except (OSError, ValueError) as error:
        raise ValueError('account_discovery_invalid_path') from error
    return account_dir.name


def discover(client, roots=None):
    """Return ``{'path': str, 'account': str}`` candidates in stable order.

    ``roots`` overrides the default client folders for tests. Missing roots,
    unreadable entries and malformed structures are skipped without raising.
    """
    predicate = _client_predicate(client)
    if roots is None:
        roots = _default_roots(client)
    found = []
    seen = set()
    for root in roots:
        root = Path(root)
        if _is_reparse(root) or not root.is_dir():
            continue
        try:
            entries = list(root.iterdir())
        except (OSError, ValueError):
            continue
        for account_dir in entries:
            try:
                if _is_reparse(account_dir) or not account_dir.is_dir():
                    continue
                if not predicate(account_dir):
                    continue
            except (OSError, ValueError):
                continue
            path = str(account_dir)
            key = os.path.normcase(path)
            if key in seen:
                continue
            seen.add(key)
            found.append({'path': path, 'account': account_dir.name})
    found.sort(key=lambda item: (item['account'], item['path']))
    return found


def main(argv=None):
    parser = argparse.ArgumentParser(
        description='Discover local QQ or WeChat account folders without reading files.')
    parser.add_argument('client', choices=_CLIENTS)
    parser.add_argument('--json', action='store_true', help='emit JSON on stdout')
    parser.add_argument('--path', default=None, help='validate one account folder instead of scanning')
    args = parser.parse_args(argv)
    try:
        if args.path is not None:
            account = validate(args.client, args.path)
            payload = {'client': args.client, 'path': args.path, 'account': account}
        else:
            payload = {'client': args.client, 'candidates': discover(args.client)}
        sys.stdout.write(json.dumps(payload) + '\n')
    except Exception:
        # Stable code only; never include a path, account name or exception text.
        sys.stderr.write('account_discovery_failed\n')
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
