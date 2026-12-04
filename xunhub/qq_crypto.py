"""Authenticate copied QQNT SHA1 pages before decrypting them in memory.

The caller removes QQ's 1024-byte outer header. This codec accepts exactly
4096-byte pages with a 48-byte crypto trailer (IV, SHA1 MAC, padding).
SQLite's own reserve byte is preserved, including the observed value 80.
No files, clients, processes or networks are accessed.

Format/discovery ideas: 1zyao/ntqq-db-toolkit at
fe1b9893557f79b1d77e19bfa167a47ba1b7c73a (MIT); see THIRD_PARTY_NOTICES.md.
"""
from dataclasses import dataclass, field
import hashlib
import hmac
import struct

from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes


_PAGE_SIZE = 4096
_DATA_END = 4048
_MAC_START = 4064
_MAC_END = 4084
_SQLITE_HEADER = b'SQLite format 3\x00'


class QQCipherError(ValueError):
    """A safe diagnostic code, containing no page or key material."""


# Retain the existing page-codec exception naming convention for consumers.
CipherError = QQCipherError


@dataclass(frozen=True)
class QQCipherKey:
    """A verified database's raw AES key and salt, excluded from repr.

    Python manages these bytes in memory; no secure-erasure claim is made.
    The Windows source derives raw keys from password candidates using
    PBKDF2-HMAC-SHA512, 4000 iterations. A raw key is not a password.
    """

    raw_key: bytes = field(repr=False)
    salt: bytes = field(repr=False)
    _hmac_key: bytes = field(init=False, repr=False, compare=False)

    def __post_init__(self):
        if not isinstance(self.raw_key, bytes) or len(self.raw_key) != 32:
            raise QQCipherError('invalid_raw_key')
        if not isinstance(self.salt, bytes) or len(self.salt) != 16:
            raise QQCipherError('invalid_salt')
        object.__setattr__(self, '_hmac_key', hashlib.pbkdf2_hmac(
            'sha512', self.raw_key, bytes(value ^ 0x3a for value in self.salt),
            2, dklen=32))


def _authenticate(page: bytes, number: int, key: QQCipherKey) -> int:
    if not isinstance(key, QQCipherKey):
        raise QQCipherError('invalid_cipher_key')
    if not isinstance(page, bytes) or len(page) != _PAGE_SIZE:
        raise QQCipherError('invalid_encrypted_page')
    if (isinstance(number, bool) or not isinstance(number, int)
            or not 1 <= number <= 0xffffffff):
        raise QQCipherError('invalid_page_number')
    offset = 16 if number == 1 else 0
    if offset and not hmac.compare_digest(page[:16], key.salt):
        raise QQCipherError('page_salt_mismatch')
    signer = hmac.new(key._hmac_key, page[offset:_MAC_START], hashlib.sha1)
    signer.update(struct.pack('<I', number))
    if not hmac.compare_digest(signer.digest(), page[_MAC_START:_MAC_END]):
        raise QQCipherError('page_hmac_mismatch')
    return offset


def verify_page_key(page: bytes, key: QQCipherKey) -> bool:
    """Check a first page's salt and HMAC without decrypting any content."""
    try:
        _authenticate(page, 1, key)
    except QQCipherError:
        return False
    return True


def decrypt_page(page: bytes, number: int, key: QQCipherKey) -> bytes:
    """Authenticate one original database page and return its plaintext.

    ``number`` is its one-based database number, including for WAL pages.
    Page one restores SQLite's magic; its header's reserve value is never
    rewritten to the crypto trailer length. The crypto trailer is zeroed.
    """
    offset = _authenticate(page, number, key)
    try:
        decoder = Cipher(algorithms.AES(key.raw_key),
                         modes.CBC(page[_DATA_END:_MAC_START])).decryptor()
        plain = decoder.update(page[offset:_DATA_END]) + decoder.finalize()
    except (TypeError, ValueError, UnsupportedAlgorithm):
        raise QQCipherError('page_decryption_failed') from None
    return (_SQLITE_HEADER if offset else b'') + plain + bytes(48)
