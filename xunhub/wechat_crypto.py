"""Authenticate/decrypt copied SQLCipher 4 pages using an explicit raw key.

This small codec supports only the reviewed 4096-byte page, 80-byte reserve,
AES-256-CBC/HMAC-SHA512 layout, with little-endian page numbers. It performs
no file, process, client, database, or network access. It does not derive a
raw encryption key from a password or establish snapshot consistency.

Format references:
https://www.zetetic.net/sqlcipher/design/
https://www.zetetic.net/sqlcipher/sqlcipher-api/#cipher_plaintext_header_size
https://github.com/sqlcipher/sqlcipher/blob/v4.6.1/src/sqlcipher.c
"""
from dataclasses import dataclass, field
import hashlib
import hmac
import struct

from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes


_PAGE_SIZE = 4096
_RESERVE_SIZE = 80
_PAYLOAD_END = _PAGE_SIZE - _RESERVE_SIZE
_HMAC_START = _PAYLOAD_END + 16
_SQLITE_HEADER = b'SQLite format 3\x00'


class CipherError(ValueError):
    """Invalid key/page or failed authentication; messages are safe codes only."""


@dataclass(frozen=True)
class CipherKey:
    """Explicit 32-byte AES key and 16-byte database salt.

    ``plaintext_header=True`` selects the reviewed 16-byte SQLite magic
    header mode. Its salt must come from the caller, outside that page.
    Otherwise page one's first 16 bytes must equal ``salt``. This codec
    never infers a mode from a key's length or a database's content.

    Secret fields are excluded from repr, including the derived MAC key.
    Python bytes remain in managed memory; no secure-erasure claim is made.
    """

    raw_key: bytes = field(repr=False)
    salt: bytes = field(repr=False)
    plaintext_header: bool = False
    _hmac_key: bytes = field(init=False, repr=False, compare=False)

    def __post_init__(self):
        if not isinstance(self.raw_key, bytes) or len(self.raw_key) != 32:
            raise CipherError('invalid_raw_key')
        if not isinstance(self.salt, bytes) or len(self.salt) != 16:
            raise CipherError('invalid_salt')
        if not isinstance(self.plaintext_header, bool):
            raise CipherError('invalid_plaintext_header')
        mac_salt = bytes(value ^ 0x3a for value in self.salt)
        object.__setattr__(self, '_hmac_key', hashlib.pbkdf2_hmac(
            'sha512', self.raw_key, mac_salt, 2, dklen=32))


def _authenticate(encrypted_page: bytes, page_number: int, key: CipherKey) -> int:
    if not isinstance(key, CipherKey):
        raise CipherError('invalid_cipher_key')
    if not isinstance(encrypted_page, bytes) or len(encrypted_page) != _PAGE_SIZE:
        raise CipherError('invalid_encrypted_page')
    if (isinstance(page_number, bool) or not isinstance(page_number, int)
            or not 1 <= page_number <= 0xffffffff):
        raise CipherError('invalid_page_number')

    offset = 16 if page_number == 1 else 0
    if page_number == 1:
        if key.plaintext_header:
            if encrypted_page[:16] != _SQLITE_HEADER:
                raise CipherError('page_header_mismatch')
        elif not hmac.compare_digest(encrypted_page[:16], key.salt):
            raise CipherError('page_salt_mismatch')

    # Authenticate ciphertext + IV, followed by the original database page
    # number (also for a page copied from WAL). The HMAC itself is excluded.
    signature = hmac.new(key._hmac_key, encrypted_page[offset:_HMAC_START], hashlib.sha512)
    signature.update(struct.pack('<I', page_number))
    if not hmac.compare_digest(signature.digest(), encrypted_page[_HMAC_START:]):
        raise CipherError('page_hmac_mismatch')
    return offset


def verify_page_key(first_page: bytes, key: CipherKey) -> bool:
    """Return whether exactly one first page authenticates with this key.

    This validates the page encoding and its MAC, without decrypting data
    or claiming that an entire SQLite database is structurally sound.
    Malformed pages and invalid key objects return False.
    """
    try:
        _authenticate(first_page, 1, key)
    except CipherError:
        return False
    return True


def decrypt_page(encrypted_page: bytes, page_number: int, key: CipherKey) -> bytes:
    """Authenticate before decrypting one page; raise ``CipherError`` on failure.

    ``page_number`` is the original one-based database page number, never
    the WAL frame position. Page one restores the SQLite magic (or preserves
    its explicitly selected plaintext header); all reserve bytes become 0.
    No plaintext is returned for an unauthenticated page.
    """
    offset = _authenticate(encrypted_page, page_number, key)
    iv = encrypted_page[_PAYLOAD_END:_HMAC_START]
    try:
        decoder = Cipher(algorithms.AES(key.raw_key), modes.CBC(iv)).decryptor()
        plaintext = decoder.update(encrypted_page[offset:_PAYLOAD_END]) + decoder.finalize()
    except (TypeError, ValueError, UnsupportedAlgorithm):
        raise CipherError('page_decryption_failed') from None
    prefix = _SQLITE_HEADER if offset else b''
    return prefix + plaintext + bytes(_RESERVE_SIZE)
