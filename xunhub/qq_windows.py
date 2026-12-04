"""Bounded, explicit-account QQNT key discovery through read/query only.

Import and construction never enumerate or open a client process. Only
``key_for`` accesses the unique installed official QQ main process. The
selected page's salt and HMAC bind every accepted key to that database.
No dumps, disk caches, key logs, writes, injection or sending APIs exist.

HMAC anchor/raw-literal discovery ideas are adapted from the MIT-licensed
1zyao/ntqq-db-toolkit at fe1b9893557f79b1d77e19bfa167a47ba1b7c73a and
q957506633/qq-nt-export at bec1504170f99e2752793320711c5653f3803670.
See THIRD_PARTY_NOTICES.md. Their command-line/export code is not imported.
"""
import hashlib
import math
from pathlib import Path, PureWindowsPath
import re
import threading
import time

from .qq_crypto import QQCipherKey, verify_page_key
from .wechat_windows import _WindowsKernel


_ANCHOR = b'\x09HMAC_SHA1'
_LITERAL = re.compile(rb"[xX]'([0-9a-fA-F]{96})'")
_PROCESS_READ = 0x0400 | 0x0010
_CHUNK = 1024 * 1024
_OVERLAP = 1152
_MAX_ADDRESS = 0x800000000000
_OFFICIAL_ROOT = PureWindowsPath(r'C:\Program Files\Tencent\QQNT')


class KeySourceError(RuntimeError):
    """Safe diagnostic codes only, never memory bytes, paths or keys."""


def _processes():
    import psutil
    rows = []
    for process in psutil.process_iter(['pid', 'name', 'exe', 'cmdline', 'create_time']):
        try:
            rows.append(dict(process.info))
        except psutil.NoSuchProcess:
            continue
    return rows


def _safe_account(path):
    """Require an explicit numeric account root without reparse traversal."""
    try:
        selected = Path(path)
        if (not selected.is_absolute() or '..' in selected.parts
                or not re.fullmatch(r'[1-9][0-9]{0,19}', selected.name)):
            raise KeySourceError('qq_selected_account_invalid')
        for part in (selected, *selected.parents):
            info = part.lstat()
            if part.is_symlink() or getattr(info, 'st_file_attributes', 0) & 0x400:
                raise KeySourceError('qq_selected_account_invalid')
        if not selected.is_dir():
            raise KeySourceError('qq_selected_account_invalid')
        return selected.resolve(strict=True)
    except (OSError, ValueError, TypeError):
        raise KeySourceError('qq_selected_account_invalid') from None


def _official_image(value):
    if not isinstance(value, str):
        return False
    image = PureWindowsPath(value)
    return (image.is_absolute() and '..' not in image.parts
            and image.name.casefold() == 'qq.exe'
            and image.is_relative_to(_OFFICIAL_ROOT))


class WindowsQQKeySource:
    def __init__(self, account_dir, *, _kernel=None, _processes=None,
                 _clock=None, _timeout=40.0, _max_bytes=2 * 1024**3,
                 _max_candidates=1200):
        self.account_dir = _safe_account(account_dir)
        if (isinstance(_timeout, bool) or not isinstance(_timeout, (int, float))
                or not math.isfinite(_timeout) or not 0 < _timeout <= 40
                or isinstance(_max_bytes, bool) or not isinstance(_max_bytes, int)
                or not 0 < _max_bytes <= 2 * 1024**3
                or isinstance(_max_candidates, bool) or not isinstance(_max_candidates, int)
                or not 0 < _max_candidates <= 1200):
            raise KeySourceError('qq_key_scan_bounds_invalid')
        self._kernel = _kernel
        self._processes = _processes or globals()['_processes']
        self._clock, self._timeout = _clock or time.monotonic, _timeout
        self._max_bytes, self._max_candidates = _max_bytes, _max_candidates
        self._identity, self._key = None, None
        self._guard = threading.Lock()

    def _select_process(self):
        try:
            rows = []
            for row in self._processes():
                command = row.get('cmdline')
                if (str(row.get('name') or '').casefold() == 'qq.exe'
                        and _official_image(row.get('exe'))
                        and isinstance(command, (list, tuple)) and command
                        and all(isinstance(arg, str) for arg in command)
                        and not any(arg.startswith('--type=') or arg == '--type'
                                    for arg in command)):
                    rows.append(row)
            if not rows:
                raise KeySourceError('qq_process_not_found')
            if len(rows) != 1:
                raise KeySourceError('qq_process_ambiguous')
            row = rows[0]
            pid, created = row['pid'], row['create_time']
            if (isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0
                    or isinstance(created, bool) or not isinstance(created, (int, float))
                    or not math.isfinite(created) or created <= 0):
                raise KeySourceError('qq_process_identity_invalid')
            return pid, created, str(PureWindowsPath(row['exe'])).casefold()
        except KeySourceError:
            raise
        except Exception:
            raise KeySourceError('qq_process_inventory_failed') from None

    def _check_deadline(self, deadline):
        if self._clock() >= deadline:
            raise KeySourceError('qq_key_scan_timeout')

    def _validate_handle(self, handle, identity):
        try:
            pid, created, image = self._kernel.handle_identity(handle)
            if (isinstance(pid, bool) or pid != identity[0]
                    or isinstance(created, bool) or not isinstance(created, (int, float))
                    or not math.isfinite(created) or created <= 0
                    or not math.isclose(created, identity[1], rel_tol=0, abs_tol=.00001)
                    or not isinstance(image, str) or image.casefold() != 'qq.exe'):
                raise KeySourceError('qq_process_changed')
        except KeySourceError:
            raise
        except Exception:
            raise KeySourceError('qq_process_identity_failed') from None

    def _scan(self, handle, first, deadline):
        salt, scanned = first[:16], 0
        salt_hex = salt.hex().encode('ascii')
        tried = set()

        def candidate(material, *, password=False):
            self._check_deadline(deadline)
            tag = (password, material)
            if tag in tried:
                return None
            if len(tried) >= self._max_candidates:
                raise KeySourceError('qq_key_scan_limit')
            tried.add(tag)
            raw = (hashlib.pbkdf2_hmac('sha512', material, salt, 4000, dklen=32)
                   if password else material)
            key = QQCipherKey(raw, salt)
            self._check_deadline(deadline)
            return key if verify_page_key(first, key) else None

        for base, size, state, protect in self._kernel.regions(handle):
            self._check_deadline(deadline)
            if (isinstance(base, bool) or not isinstance(base, int)
                    or isinstance(size, bool) or not isinstance(size, int)
                    or not 0 <= base < _MAX_ADDRESS or not 0 < size <= _MAX_ADDRESS - base):
                raise KeySourceError('qq_memory_layout_invalid')
            if (state != 0x1000 or protect & 0x100
                    or protect & 0xff not in (0x02, 0x04, 0x08, 0x20, 0x40, 0x80)):
                continue
            carry, offset = b'', 0
            while offset < size:
                self._check_deadline(deadline)
                remaining = self._max_bytes - scanned
                if remaining <= 0:
                    raise KeySourceError('qq_key_scan_limit')
                length = min(_CHUNK, size - offset, remaining)
                scanned += length  # Bound requested reads, including inaccessible pages.
                chunk = self._kernel.read_memory(handle, base + offset, length)
                if not isinstance(chunk, bytes) or len(chunk) > length:
                    raise KeySourceError('qq_memory_read_invalid')
                data, data_base = carry + chunk, base + offset - len(carry)
                self._check_deadline(deadline)
                for match in _LITERAL.finditer(data):
                    literal = match.group(1).lower()
                    if literal[64:] == salt_hex:
                        key = candidate(bytes.fromhex(literal[:64].decode('ascii')))
                        if key is not None:
                            return key
                start = 0
                while True:
                    self._check_deadline(deadline)
                    at = data.find(_ANCHOR, start)
                    if at < 0:
                        break
                    start = at + 1
                    aligned = ((data_base + at - 1) // 16) * 16 - data_base
                    for distance in range(0, 513, 16):
                        positions = ((aligned - distance, aligned + distance)
                                     if distance else (aligned,))
                        for position in positions:
                            if not 0 <= position <= len(data) - 16:
                                continue
                            material = data[position:position + 16]
                            if (not all(33 <= value < 127 for value in material)
                                    or all(chr(value).isalnum() for value in material)):
                                continue
                            key = candidate(material, password=True)
                            if key is not None:
                                return key
                carry = data[-_OVERLAP:] if len(chunk) == length else b''
                offset += length
        raise KeySourceError('qq_key_unavailable')

    def key_for(self, first_page: bytes) -> QQCipherKey:
        """Return one page-authenticated key bound to the current QQ process.

        Every call reopens a read/query handle to verify its creation time,
        even when a cached key avoids a memory scan. Failure clears cache.
        """
        with self._guard:
            handle = None
            try:
                if not isinstance(first_page, bytes) or len(first_page) != 4096:
                    raise KeySourceError('qq_selected_page_invalid')
                if _safe_account(self.account_dir) != self.account_dir:
                    raise KeySourceError('qq_selected_account_invalid')
                identity = self._select_process()
                if identity != self._identity:
                    self._identity, self._key = None, None
                deadline = self._clock() + self._timeout
                if self._kernel is None:
                    self._kernel = _WindowsKernel()
                handle = self._kernel.open_process(_PROCESS_READ, identity[0])
                if not handle:
                    raise KeySourceError('qq_process_access_denied')
                self._validate_handle(handle, identity)
                self._check_deadline(deadline)
                key = self._key
                if key is None or not verify_page_key(first_page, key):
                    self._identity, self._key = None, None
                    key = self._scan(handle, first_page, deadline)
                self._check_deadline(deadline)
                self._validate_handle(handle, identity)
                if self._select_process() != identity:
                    raise KeySourceError('qq_process_changed')
                self._identity, self._key = identity, key
                return key
            except KeySourceError:
                self._identity, self._key = None, None
                raise
            except Exception:
                self._identity, self._key = None, None
                raise KeySourceError('qq_memory_scan_failed') from None
            finally:
                if handle:
                    try:
                        self._kernel.close_handle(handle)
                    except Exception:
                        self._identity, self._key = None, None
                        raise KeySourceError('qq_process_handle_close_failed') from None
