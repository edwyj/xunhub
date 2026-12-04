"""Select the committed WAL prefix using a stable Windows wal-index copy.

WCDB's improved checkpoint can restart the header without truncating old
physical frames. Its current mxFrame, rather than the allocated file length,
therefore determines which generation is live. No files or locks are opened.
Sources: sqlite.org/walformat.html and Tencent/sqlcipher src/wal.c.
"""
import struct

from .sqlite_wal import _checksum, parse_wal


def current_wal(wal: bytes, shm: bytes):
    """Validate two native little-endian Windows index headers and WAL prefix.

    The caller must copy DB, WAL and SHM consistently and repeat the copy.
    These checks reject mismatched copies; they do not acquire a native read
    transaction or prove delivery of messages absent from the local client.
    """
    if len(shm) < 100 or shm[:48] != shm[48:96]:
        raise ValueError('wal_index_headers_unstable')
    header = shm[:48]
    if (struct.unpack_from('<I', header)[0] != 3007000 or header[12] != 1
            or _checksum(header[:40], '<', (0, 0)) != struct.unpack_from('<II', header, 40)):
        raise ValueError('wal_index_header_invalid')
    if len(wal) < 32 or header[32:40] != wal[16:24]:
        raise ValueError('wal_index_generation_mismatch')
    prefix = parse_wal(wal[:32])
    size = struct.unpack_from('<H', header, 14)[0]
    size = 65536 if size == 1 else size
    frames, pages = struct.unpack_from('<II', header, 16)
    # Recovery starts from a zeroed index. With no current valid frames,
    # SQLite never learns szPage/nPage from a frame, so both can remain 0.
    # The independently verified WAL header still supplies the page size.
    empty_recovery = frames == 0 and pages == 0 and size == 0
    if ((size != prefix.page_size and not empty_recovery)
            or header[13] != (struct.unpack_from('>I', wal)[0] & 1)):
        raise ValueError('wal_index_format_mismatch')
    backfill = struct.unpack_from('<I', shm, 96)[0]
    if backfill > frames:
        raise ValueError('wal_index_backfill_invalid')
    if frames == 0:
        return prefix
    end = 32 + frames * (24 + size)
    if end > len(wal):
        raise ValueError('wal_index_prefix_missing')
    parsed = parse_wal(wal[:end])
    if (parsed.committed_frame_count != frames or parsed.database_pages != pages
            or struct.unpack_from('>II', wal, end - size - 8)
            != struct.unpack_from('<II', header, 24)):
        raise ValueError('wal_index_commit_mismatch')
    return parsed
