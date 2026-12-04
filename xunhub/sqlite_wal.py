"""Parse a copied standard SQLite WAL without opening any files.

Format reference: https://www.sqlite.org/fileformat2.html#walformat
(sections 4.1--4.5). Checksums cover stored page bytes, so validate an
encrypted WAL *before* separately decrypting its pages. Compatibility with
any particular SQLCipher/WCDB build must be verified by that caller.

This is not a live database snapshot mechanism: the caller must obtain a
consistent main DB/WAL generation and validate the final reconstructed DB.
"""
from dataclasses import dataclass
import struct
from types import MappingProxyType
from typing import Mapping


class WalFormatError(ValueError):
    """The copied WAL is malformed or contains a corrupt active frame."""


@dataclass(frozen=True)
class WalSnapshot:
    """Latest committed WAL pages, still in their original byte encoding.

    ``database_pages=None`` means no commit exists in this WAL; it does not
    mean that the main database is empty. ``committed_frame_count`` is the
    last commit frame's one-based position (SQLite's mxFrame), not a message
    count. ``validated_frame_count`` includes valid but uncommitted frames.

    ``tail_reason`` reports an uncommitted/incomplete tail, a generation
    boundary (salt mismatch), or all-zero allocation space. None means the
    supplied bytes end cleanly at a commit or after a header alone; it does
    not assert that the supplied copy is current or transactionally stable.
    """

    page_size: int | None
    database_pages: int | None
    pages: Mapping[int, bytes]
    committed_frame_count: int
    validated_frame_count: int
    tail_reason: str | None
    checkpoint_sequence: int | None
    salts: tuple[int, int] | None


def _checksum(data: bytes, endian: str, seed: tuple[int, int]) -> tuple[int, int]:
    a, b = seed
    for first, second in struct.iter_unpack(endian + "II", data):
        a = (a + first + b) & 0xffffffff
        b = (b + second + a) & 0xffffffff
    return a, b


def parse_wal(data: bytes) -> WalSnapshot:
    """Validate copied bytes and return only pages covered by a commit.

    No client, process, key, path, database, or filesystem is accessed.
    Complete frames in the current salt generation must pass their rolling
    checksum, including frames after the last commit. A checksum failure
    raises ``WalFormatError`` rather than silently returning older pages.
    A partial final frame is ignored and explicitly reported. Old-salt
    frames can remain after a normal WAL reset, so the first such frame
    ends this generation and is explicitly reported instead of replayed.
    """
    if not isinstance(data, bytes):
        raise TypeError("WAL input must be bytes")
    if not data:
        return WalSnapshot(None, None, MappingProxyType({}), 0, 0, "empty", None, None)
    if len(data) < 32:
        raise WalFormatError("truncated WAL header")

    magic, version, page_size, checkpoint, salt1, salt2, check1, check2 = struct.unpack(
        ">8I", data[:32])
    if magic not in (0x377f0682, 0x377f0683):
        raise WalFormatError("invalid WAL magic")
    if version != 3007000:
        raise WalFormatError("unsupported WAL format version")
    if not 512 <= page_size <= 65536 or page_size & (page_size - 1):
        raise WalFormatError("invalid WAL page size")
    endian = ">" if magic == 0x377f0683 else "<"
    rolling = _checksum(data[:24], endian, (0, 0))
    if rolling != (check1, check2):
        raise WalFormatError("WAL header checksum mismatch")

    frame_size = 24 + page_size
    committed_pages: dict[int, bytes] = {}
    pending_pages: dict[int, bytes] = {}
    database_pages = None
    committed_count = validated_count = 0
    tail_reason = None
    offset = 32
    view = memoryview(data)
    while offset < len(data):
        # A reset can leave zeroed allocation space. Treat it as an explicit
        # boundary only if the *entire* remaining tail is zero, not one page.
        if not any(view[offset:offset + 24]) and not any(view[offset:]):
            tail_reason = "zeroed_tail"
            break
        if len(data) - offset < frame_size:
            tail_reason = "partial_frame"
            break

        page_number, commit_pages, frame_salt1, frame_salt2, check1, check2 = struct.unpack(
            ">6I", data[offset:offset + 24])
        if (frame_salt1, frame_salt2) != (salt1, salt2):
            tail_reason = "salt_mismatch"
            break
        if not 1 <= page_number <= 0xfffffffe:
            raise WalFormatError(f"invalid WAL frame {validated_count + 1} page number")
        if commit_pages > 0xfffffffe:
            raise WalFormatError(f"invalid WAL frame {validated_count + 1} database size")

        page = data[offset + 24:offset + frame_size]
        rolling = _checksum(data[offset:offset + 8], endian, rolling)
        rolling = _checksum(page, endian, rolling)
        if rolling != (check1, check2):
            raise WalFormatError(f"WAL frame {validated_count + 1} checksum mismatch")
        validated_count += 1
        pending_pages[page_number] = page
        if commit_pages:
            committed_pages.update(pending_pages)
            # A transaction may shrink the database; do not resurrect pages
            # beyond its committed size when constructing a later snapshot.
            committed_pages = {number: value for number, value in committed_pages.items()
                               if number <= commit_pages}
            pending_pages.clear()
            database_pages = commit_pages
            committed_count = validated_count
        offset += frame_size

    if tail_reason is None and validated_count > committed_count:
        tail_reason = "uncommitted_frames"
    return WalSnapshot(page_size, database_pages, MappingProxyType(committed_pages),
                       committed_count, validated_count, tail_reason,
                       checkpoint, (salt1, salt2))
