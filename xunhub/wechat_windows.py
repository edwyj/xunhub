"""Explicit-account, read-only Windows WeChat database key source.

The configuration object layout, XOR material and candidate discovery algorithm
are adapted from fanyuantaier/wechatauto-replica, wechatauto/db.py at commit
d322c4a9b1124228820bab363e5676016f188fc6 (Apache-2.0). See
THIRD_PARTY_NOTICES.md for attribution, modifications and the complete license.

No client is inspected on import or construction. Only keys_for opens a process,
using QUERY_INFORMATION | VM_READ. Keys and candidates remain in this object's
memory. No account discovery, cache file, process write, UI or sending API exists.
"""
import ctypes
from ctypes import wintypes
from pathlib import Path, PureWindowsPath
import math
import re
import struct
import threading
import time

from .wechat_crypto import CipherKey, verify_page_key


CONFIG_CIPHER_NAME = b'com.Tencent.WCDB.Config.Cipher'
CONFIG_XOR_MASK = bytes.fromhex(
    'd2c7442458020000004889442450488b'
    '450048844c2448488944254048584c24')
_LITERAL = re.compile(rb"[xX]'([0-9a-fA-F]{64,192})'")
_CHUNK = 1024 * 1024
_MAX_ADDRESS = 0x800000000000
_MAX_NODE_CANDIDATES = 4096
_PROCESS_READ = 0x0400 | 0x0010


class KeySourceError(RuntimeError):
    """A safe diagnostic code; never contains paths, memory bytes or keys."""


def _parse_config_blob(blob):
    if not isinstance(blob, bytes) or not 0 < len(blob) <= 1024:
        return set()
    decoded = bytes(value ^ CONFIG_XOR_MASK[i % len(CONFIG_XOR_MASK)]
                    for i, value in enumerate(blob))
    found = set()
    for match in _LITERAL.finditer(decoded):
        run = match.group(1)
        starts = [0]
        if len(run) > 96:
            starts += list(range(0, len(run) - 63, 32)) + [len(run) - 64]
        for offset in dict.fromkeys(starts):
            raw = bytes.fromhex(run[offset:offset + 64].decode('ascii'))
            if len(raw) != 32 or len(set(raw)) < 15:
                continue
            found.add((raw, None))
            if offset + 96 <= len(run):
                found.add((raw, bytes.fromhex(run[offset + 64:offset + 96].decode('ascii'))))
    return found


class _MemoryBasicInformation(ctypes.Structure):
    _fields_ = [('base', ctypes.c_void_p), ('allocation', ctypes.c_void_p),
                ('allocation_protect', wintypes.DWORD), ('alignment', wintypes.DWORD),
                ('size', ctypes.c_size_t), ('state', wintypes.DWORD),
                ('protect', wintypes.DWORD), ('kind', wintypes.DWORD),
                ('alignment2', wintypes.DWORD)]


class _WindowsKernel:
    def __init__(self):
        if not hasattr(ctypes, 'WinDLL') or ctypes.sizeof(ctypes.c_void_p) != 8:
            raise KeySourceError('wechat_requires_windows_x64')
        self.api = ctypes.WinDLL('kernel32', use_last_error=True)
        self.api.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        self.api.OpenProcess.restype = wintypes.HANDLE
        self.api.CloseHandle.argtypes = [wintypes.HANDLE]
        self.api.CloseHandle.restype = wintypes.BOOL
        self.api.GetProcessId.argtypes = [wintypes.HANDLE]
        self.api.GetProcessId.restype = wintypes.DWORD
        self.api.GetProcessTimes.argtypes = [wintypes.HANDLE,
            ctypes.POINTER(wintypes.FILETIME), ctypes.POINTER(wintypes.FILETIME),
            ctypes.POINTER(wintypes.FILETIME), ctypes.POINTER(wintypes.FILETIME)]
        self.api.GetProcessTimes.restype = wintypes.BOOL
        self.api.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD,
            wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
        self.api.QueryFullProcessImageNameW.restype = wintypes.BOOL
        self.api.VirtualQueryEx.argtypes = [wintypes.HANDLE, ctypes.c_void_p,
                                            ctypes.c_void_p, ctypes.c_size_t]
        self.api.VirtualQueryEx.restype = ctypes.c_size_t
        self.api.ReadProcessMemory.argtypes = [wintypes.HANDLE, ctypes.c_void_p,
                                               ctypes.c_void_p, ctypes.c_size_t,
                                               ctypes.POINTER(ctypes.c_size_t)]
        self.api.ReadProcessMemory.restype = wintypes.BOOL

    def open_process(self, access, pid):
        return self.api.OpenProcess(access, False, pid)

    def close_handle(self, handle):
        self.api.CloseHandle(handle)

    def handle_identity(self, handle):
        """Query the actual open handle before any address-space inspection.

        All three APIs need only the existing QUERY_INFORMATION permission.
        The full executable path stays local and is reduced to its name.
        """
        created, exited, kernel, user = (wintypes.FILETIME() for _ in range(4))
        pid = self.api.GetProcessId(handle)
        image, length = ctypes.create_unicode_buffer(32768), wintypes.DWORD(32768)
        if (not pid or not self.api.GetProcessTimes(handle, ctypes.byref(created),
                ctypes.byref(exited), ctypes.byref(kernel), ctypes.byref(user))
                or not self.api.QueryFullProcessImageNameW(handle, 0, image, ctypes.byref(length))):
            raise KeySourceError('wechat_process_identity_failed')
        ticks = (created.dwHighDateTime << 32) | created.dwLowDateTime
        return pid, ticks / 10000000 - 11644473600, PureWindowsPath(image.value).name

    def regions(self, handle):
        address = 0
        for _ in range(1000000):
            info = _MemoryBasicInformation()
            result = self.api.VirtualQueryEx(handle, ctypes.c_void_p(address),
                                             ctypes.byref(info), ctypes.sizeof(info))
            if not result:
                return
            base, size = info.base or 0, info.size
            if size <= 0 or base + size <= address:
                raise KeySourceError('wechat_memory_layout_invalid')
            yield base, size, info.state, info.protect
            address = base + size
            if address >= _MAX_ADDRESS:
                return
        raise KeySourceError('wechat_memory_scan_limit')

    def read_memory(self, handle, address, size):
        if not 0 <= address < _MAX_ADDRESS or not 0 < size <= _CHUNK:
            return b''
        buf, count = ctypes.create_string_buffer(size), ctypes.c_size_t()
        self.api.ReadProcessMemory(handle, ctypes.c_void_p(address), buf, size,
                                    ctypes.byref(count))
        return buf.raw[:min(count.value, size)]


def _processes():
    import psutil
    rows = []
    for process in psutil.process_iter(['pid', 'ppid', 'name', 'create_time']):
        try:
            rows.append(dict(process.info))
        except psutil.NoSuchProcess:
            continue
    return rows


def _safe_path(path):
    """Reject traversal/reparse components before resolving a selected path."""
    if not isinstance(path, Path) or not path.is_absolute() or '..' in path.parts:
        raise KeySourceError('wechat_selected_path_invalid')
    try:
        for part in (path, *path.parents):
            info = part.lstat()
            if part.is_symlink() or getattr(info, 'st_file_attributes', 0) & 0x400:
                raise KeySourceError('wechat_selected_path_invalid')
        return path.resolve(strict=True)
    except (OSError, ValueError):
        raise KeySourceError('wechat_selected_path_invalid') from None


class WindowsKeySource:
    def __init__(self, account_dir: Path, *, _kernel=None, _processes=None,
                 _clock=None, _timeout=60.0):
        self.account_dir = _safe_path(account_dir)
        self.storage = _safe_path(self.account_dir / 'db_storage')
        try:
            if not self.storage.is_dir() or not 0 < _timeout <= 60:
                raise KeySourceError('wechat_selected_path_invalid')
        except (OSError, ValueError, TypeError):
            raise KeySourceError('wechat_selected_path_invalid') from None
        self._kernel, self._processes = _kernel, _processes or globals()['_processes']
        self._clock, self._timeout = _clock or time.monotonic, _timeout
        self._identity, self._candidates, self._keys = None, None, {}
        self._guard = threading.Lock()

    def _select_process(self):
        try:
            rows = [p for p in self._processes()
                    if str(p.get('name') or '').casefold() == 'weixin.exe']
            ids = {p['pid'] for p in rows}
            main = [p for p in rows if p['ppid'] not in ids]
            if not main:
                raise KeySourceError('wechat_process_not_found')
            if len(main) != 1:
                raise KeySourceError('wechat_process_ambiguous')
            row = main[0]
            if (isinstance(row['pid'], bool) or not isinstance(row['pid'], int) or row['pid'] <= 0
                    or isinstance(row['create_time'], bool)
                    or not isinstance(row['create_time'], (int, float))
                    or not math.isfinite(row['create_time'])
                    or row['create_time'] <= 0):
                raise KeySourceError('wechat_process_identity_invalid')
            return row['pid'], row['create_time']
        except KeySourceError:
            raise
        except Exception:
            raise KeySourceError('wechat_process_inventory_failed') from None

    def _validate_pages(self, first_pages):
        if not isinstance(first_pages, dict) or not first_pages:
            raise KeySourceError('wechat_selected_pages_invalid')
        selected = {}
        for original, first in first_pages.items():
            path = _safe_path(original)
            try:
                if (not path.is_file() or not path.is_relative_to(self.storage)
                        or not re.fullmatch(r'(?:contact|message_[0-9]+|hardlink)\.db', path.name)
                        or not isinstance(first, bytes) or len(first) != 4096):
                    raise KeySourceError('wechat_selected_pages_invalid')
            except (OSError, ValueError):
                raise KeySourceError('wechat_selected_pages_invalid') from None
            selected[original] = first
        return selected

    def _check_deadline(self, deadline):
        if self._clock() >= deadline:
            raise KeySourceError('wechat_key_scan_timeout')

    def _find(self, handle, needles, deadline, *, on_match=None):
        found = {needle: [] for needle in needles}
        last = {needle: None for needle in needles}
        match_count = 0
        overlap = max(map(len, needles)) - 1
        scanned = 0
        for base, size, state, protect in self._kernel.regions(handle):
            self._check_deadline(deadline)
            if (state != 0x1000 or protect & 0x100
                    or protect & 0xff not in (0x02, 0x04, 0x08, 0x20, 0x40, 0x80)):
                continue
            carry = b''
            for offset in range(0, size, _CHUNK):
                self._check_deadline(deadline)
                length = min(_CHUNK, size - offset)
                scanned += length
                if scanned > 16 * 1024 ** 3:
                    raise KeySourceError('wechat_memory_scan_limit')
                chunk = self._kernel.read_memory(handle, base + offset, length)
                data = carry + chunk
                for needle in needles:
                    start = 0
                    while True:
                        position = data.find(needle, start)
                        if position < 0:
                            break
                        address = base + offset - len(carry) + position
                        if last[needle] != address:
                            last[needle] = address
                            if on_match is None:
                                found[needle].append(address)
                                match_count += 1
                                if match_count > 256:
                                    raise KeySourceError('wechat_memory_scan_limit')
                            elif on_match(needle, address):
                                return found
                        start = position + 1
                carry = data[-overlap:] if overlap and len(chunk) == length else b''
        return found

    def _scan(self, identity, selected_pages):
        if self._kernel is None:
            self._kernel = _WindowsKernel()
        deadline = self._clock() + self._timeout
        handle = None
        try:
            handle = self._kernel.open_process(_PROCESS_READ, identity[0])
            if not handle:
                raise KeySourceError('wechat_process_access_denied')
            try:
                pid, created, image = self._kernel.handle_identity(handle)
                if (pid != identity[0] or isinstance(pid, bool)
                        or isinstance(created, bool) or not isinstance(created, (int, float))
                        or not math.isfinite(created) or created <= 0
                        # FILETIME -> Unix double conversions can round by a
                        # few microseconds between Win32 and psutil.
                        or not math.isclose(created, identity[1], rel_tol=0, abs_tol=.00001)
                        or not isinstance(image, str) or image.casefold() != 'weixin.exe'):
                    raise KeySourceError('wechat_process_changed')
            except KeySourceError:
                raise
            except Exception:
                raise KeySourceError('wechat_process_identity_failed') from None
            addresses = self._find(handle, [CONFIG_CIPHER_NAME], deadline)[CONFIG_CIPHER_NAME]
            if not addresses:
                return set()
            pairs = {struct.pack('<QQ', address, len(CONFIG_CIPHER_NAME)): address
                     for address in addresses}
            candidates = set()
            pending = dict(selected_pages)
            checked_nodes = 0

            def inspect_node(pair, location):
                nonlocal checked_nodes
                self._check_deadline(deadline)
                checked_nodes += 1
                if checked_nodes > _MAX_NODE_CANDIDATES:
                    raise KeySourceError('wechat_memory_scan_limit')
                if location < 0x10010:
                    return False
                node = self._kernel.read_memory(handle, location - 0x10, 0x50)
                if len(node) < 0x30 or node[0x10:0x20] != pair:
                    return False
                pointer = struct.unpack_from('<Q', node, 0x28)[0]
                if not 0x10000 <= pointer < _MAX_ADDRESS - 0xb0:
                    return False
                obj = self._kernel.read_memory(handle, pointer + 0x88, 0x28)
                if len(obj) < 0x18:
                    return False
                address, length = struct.unpack_from('<QQ', obj, 0x08)
                if not 0 < length <= 1024 or not 0x10000 <= address < _MAX_ADDRESS - length:
                    return False
                blob = self._kernel.read_memory(handle, address, length)
                if len(blob) != length:
                    return False
                new_candidates = _parse_config_blob(blob) - candidates
                candidates.update(new_candidates)
                for path, first in list(pending.items()):
                    self._check_deadline(deadline)
                    if self._match(first, new_candidates) is not None:
                        del pending[path]
                self._check_deadline(deadline)
                return not pending

            # Pointer/length copies are common in a long-running client. Inspect
            # each bounded candidate immediately instead of retaining all copies;
            # only authentication of every requested page permits early exit.
            self._find(handle, list(pairs), deadline, on_match=inspect_node)
            return candidates
        except KeySourceError:
            raise
        except Exception:
            raise KeySourceError('wechat_memory_scan_failed') from None
        finally:
            if handle:
                try:
                    self._kernel.close_handle(handle)
                except Exception:
                    raise KeySourceError('wechat_process_handle_close_failed') from None

    @staticmethod
    def _match(first, candidates):
        # Prefer standard encrypted headers; explicit salt is only used for a
        # plaintext SQLite header, never to change a standard database's layout.
        for raw, _ in candidates:
            key = CipherKey(raw, first[:16])
            if verify_page_key(first, key):
                return key
        if first[:16] == b'SQLite format 3\x00':
            for raw, salt in candidates:
                if salt is not None:
                    key = CipherKey(raw, salt, plaintext_header=True)
                    if verify_page_key(first, key):
                        return key
        return None

    def keys_for(self, first_pages: dict[Path, bytes]) -> dict[Path, CipherKey]:
        with self._guard:
            selected = self._validate_pages(first_pages)
            identity = self._select_process()
            if identity != self._identity:
                self._identity, self._candidates, self._keys = identity, None, {}
            invalid = any(path in self._keys and not verify_page_key(first, self._keys[path])
                          for path, first in selected.items())
            if invalid:
                self._candidates, self._keys = None, {}
            found = {path: self._keys[path] for path in selected if path in self._keys}
            cached_candidates = self._candidates is not None
            if len(found) != len(selected):
                if self._candidates is None:
                    self._candidates = self._scan(identity,
                        {path: first for path, first in selected.items() if path not in found})
                for path, first in selected.items():
                    if path not in found:
                        key = self._match(first, self._candidates)
                        if key is not None:
                            found[path] = key
                if cached_candidates and len(found) != len(selected):
                    self._candidates = self._scan(identity,
                        {path: first for path, first in selected.items() if path not in found})
                    for path, first in selected.items():
                        if path not in found:
                            key = self._match(first, self._candidates)
                            if key is not None:
                                found[path] = key
            if self._select_process() != identity:
                self._identity, self._candidates, self._keys = None, None, {}
                raise KeySourceError('wechat_process_changed')
            if len(found) != len(selected):
                self._candidates, self._keys = None, {}
                raise KeySourceError('wechat_keys_incomplete')
            self._keys.update(found)
            return found
