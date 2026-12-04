"""Resolve WeChat 4.x image keys from the local client process (read-only).

The AES key is recovered by validating candidate ASCII strings against a real
container probe; keys live only in this process's memory and are never written
to disk or logged. No UI action, injection or client write is performed.
"""
import hashlib
import math
import re
import threading
import time
from pathlib import Path

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from .wechat_dat import image_magic
from .wechat_windows import _CHUNK, _PROCESS_READ, _WindowsKernel, _processes

_MAX_SCAN_BYTES = 8 * 1024 ** 3
_MAX_CANDIDATES = 200_000
_ASCII_RUN = re.compile(rb'(?<![0-9A-Za-z])([0-9A-Za-z]{32})(?![0-9A-Za-z])')
_UTF16_RUN = re.compile(rb'(?:[0-9A-Za-z]\x00){32}')
_TEMPLATE_LIMIT = 32


class KeyScanError(RuntimeError):
    """A safe error code; never carries a key or memory content."""


def derive_image_key(cfg_dword, wxid):
    """WeChat 4.x derivation: AES = md5(str(cfg)+wxid)[:16], XOR = cfg & 0xFF."""
    if isinstance(cfg_dword, bool) or not isinstance(cfg_dword, int) or not 0 < cfg_dword < 2 ** 32:
        raise ValueError('cfg_dword')
    if not isinstance(wxid, str) or not wxid or len(wxid) > 200:
        raise ValueError('wxid')
    digest = hashlib.md5(('%d' % cfg_dword + wxid).encode('utf-8')).hexdigest()
    return digest[:16], cfg_dword & 0xFF


def derive_xor_key(account_dir):
    """Account-level single-byte XOR key from thumbnail tails; 0x88 when unknown."""
    base = Path(account_dir) / 'msg' / 'attach'
    tails = {}
    try:
        templates = sorted(base.glob('*/*/Img/*_t.dat'),
                           key=lambda path: path.stat().st_mtime, reverse=True)[:_TEMPLATE_LIMIT]
    except OSError:
        return 0x88
    for path in templates:
        try:
            with open(path, 'rb') as handle:
                handle.seek(-2, 2)
                tail = handle.read(2)
        except OSError:
            continue
        if len(tail) == 2:
            tails[(tail[0], tail[1])] = tails.get((tail[0], tail[1]), 0) + 1
    for (first, second), _ in sorted(tails.items(), key=lambda item: -item[1]):
        key = first ^ 0xFF
        if second ^ 0xD9 == key:
            return key
    return 0x88


def _valid(key, probe):
    try:
        digest = Cipher(algorithms.AES(key), modes.ECB()).decryptor()
        return image_magic(digest.update(probe) + digest.finalize()) is not None
    except (ValueError, TypeError):
        return False


def _candidates(chunk):
    for match in _ASCII_RUN.finditer(chunk):
        yield match.group(1)[:16]
    for match in _UTF16_RUN.finditer(chunk):
        yield bytes(match.group()[::2])[:16]


class ImageKeySource:
    """Cached image AES/XOR key lookup for one WeChat account directory."""

    def __init__(self, account_dir, *, kernel=None, processes=None, clock=None,
                 timeout=30.0, retry_seconds=600.0):
        self.account_dir = Path(account_dir)
        if not self.account_dir.is_dir():
            raise ValueError('account_dir')
        if not 0 <= timeout <= 60 or not 0 <= retry_seconds <= 86400:
            raise ValueError('timeout')
        self._kernel = kernel
        self._processes = processes or _processes
        self._clock = clock or time.monotonic
        self._timeout, self._retry_seconds = float(timeout), float(retry_seconds)
        self._identity = self._key = self._xor = None
        self._failed_until = 0.0
        self._guard = threading.Lock()

    def _select_process(self):
        try:
            rows = [row for row in self._processes()
                    if str(row.get('name') or '').casefold() == 'weixin.exe']
            ids = {row['pid'] for row in rows}
            main = [row for row in rows if row['ppid'] not in ids]
            if len(main) != 1:
                raise KeyScanError('wechat_process_not_found')
            row = main[0]
            if (isinstance(row['pid'], bool) or not isinstance(row['pid'], int) or row['pid'] <= 0
                    or isinstance(row['create_time'], bool)
                    or not isinstance(row['create_time'], (int, float))
                    or not math.isfinite(row['create_time']) or row['create_time'] <= 0):
                raise KeyScanError('wechat_process_identity_invalid')
            return row['pid'], row['create_time']
        except KeyScanError:
            raise
        except Exception:
            raise KeyScanError('wechat_process_inventory_failed') from None

    def _scan(self, identity, probe):
        if self._kernel is None:
            self._kernel = _WindowsKernel()
        deadline = self._clock() + self._timeout
        handle = self._kernel.open_process(_PROCESS_READ, identity[0])
        if not handle:
            return None
        try:
            pid, created, image = self._kernel.handle_identity(handle)
            if (pid != identity[0] or isinstance(created, bool)
                    or not isinstance(created, (int, float))
                    or not math.isclose(created, identity[1], rel_tol=0, abs_tol=.00001)
                    or not isinstance(image, str) or image.casefold() != 'weixin.exe'):
                return None
            scanned = candidates = 0
            for base, size, state, protect in self._kernel.regions(handle):
                if self._clock() >= deadline:
                    return None
                if (state != 0x1000 or protect & 0x100
                        or protect & 0xff not in (0x02, 0x04, 0x08, 0x20, 0x40, 0x80)):
                    continue
                carry = b''
                for offset in range(0, size, _CHUNK):
                    if self._clock() >= deadline:
                        return None
                    length = min(_CHUNK, size - offset)
                    chunk = self._kernel.read_memory(handle, base + offset, length)
                    scanned += len(chunk)
                    if scanned > _MAX_SCAN_BYTES:
                        return None
                    data = carry + chunk
                    for key in _candidates(data):
                        candidates += 1
                        if candidates > _MAX_CANDIDATES:
                            return None
                        if _valid(key, probe):
                            return key.decode('ascii')
                    carry = data[-31:] if len(chunk) == length else b''
            return None
        finally:
            try:
                self._kernel.close_handle(handle)
            except Exception:
                raise KeyScanError('wechat_process_handle_close_failed') from None

    def resolve(self, probe, *, force=False):
        """Return ``(aes_key, xor_key)`` or ``None``; cached per process identity."""
        if not isinstance(probe, (bytes, bytearray)) or len(probe) < 16:
            raise ValueError('probe')
        probe = bytes(probe[:16])
        with self._guard:
            identity = self._select_process()
            if identity != self._identity:
                self._identity, self._key, self._xor = identity, None, None
                self._failed_until = 0.0
            if self._key is not None and _valid(self._key.encode('ascii'), probe):
                return self._key, self._xor
            if not force and self._clock() < self._failed_until:
                return None
            key = self._scan(identity, probe)
            if key is None:
                self._failed_until = self._clock() + self._retry_seconds
                return None
            self._key, self._xor = key, derive_xor_key(self.account_dir)
            return self._key, self._xor
