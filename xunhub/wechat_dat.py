"""Decrypt WeChat 4.x local image containers (V2 / V1 / legacy XOR).

The AES-128-ECB mode here is forced by WeChat's on-disk container format; this
module only decrypts already-local files and never encrypts. No process, file,
database or network access happens in this module.
"""
import struct

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

V2_MAGIC = b'\x07\x08\x56\x32\x08\x07'
V1_MAGIC = b'\x07\x08\x05\x56\x02\x05'
V1_HEADER_SIZE = 22
LEGACY_KEYS = (0x88, 0x30, 0xFF, 0xE9)
_FOOTER_MAX = 32
_END_MARKS = ((b'\xff\xd8', b'\xff\xd9'),
              (b'\x89PNG\r\n\x1a\n', b'IEND\xaeB`\x82'))


class DatError(ValueError):
    """A safe, content-free decryption failure code."""

    def __init__(self, code):
        self.code = code
        super().__init__(code)


def image_magic(data):
    if not isinstance(data, (bytes, bytearray)) or len(data) < 8:
        return None
    head = bytes(data[:8])
    if head[:3] == b'\xff\xd8\xff':
        return 'jpeg'
    if head[:4] == b'\x89PNG':
        return 'png'
    if head[:4] == b'GIF8':
        return 'gif'
    if head[:4] == b'RIFF':
        return 'webp'
    if head[:4] == b'wxgf':
        return 'wxgf'
    return None


def container_kind(data):
    if not isinstance(data, (bytes, bytearray)) or not data:
        return None
    if bytes(data[:6]) == V2_MAGIC:
        return 'v2'
    if bytes(data[:6]) == V1_MAGIC:
        return 'v1'
    for key in LEGACY_KEYS:
        if image_magic(bytes(b ^ key for b in data[:8])):
            return 'legacy'
    return None


def _xor_key(value):
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 0xFF:
        raise DatError('invalid_key')
    return value


def _aes_key(value):
    if not isinstance(value, str) or len(value) != 16:
        raise DatError('invalid_key')
    try:
        return value.encode('ascii')
    except UnicodeEncodeError:
        raise DatError('invalid_key') from None


def aligned_aes_size(aes_size):
    return aes_size + (16 - aes_size % 16) if aes_size % 16 else aes_size + 16


def strip_container_footer(plain):
    for start, end in _END_MARKS:
        if not plain.startswith(start) or len(plain) <= len(end):
            continue
        if plain.endswith(end):
            return plain
        mark = plain.rfind(end)
        if mark > 0 and len(plain) - mark - len(end) <= _FOOTER_MAX:
            return plain[:mark + len(end)]
    return plain


def _decrypt_v2(data, aes_key, xor_key):
    if len(data) < 31:
        raise DatError('invalid_header')
    key = _aes_key(aes_key)
    key_byte = _xor_key(xor_key)
    aes_size, xor_size = struct.unpack_from('<LL', data, 6)
    block = aligned_aes_size(aes_size)
    offset = 15
    if block > len(data) - offset or xor_size > len(data) - offset - block:
        raise DatError('invalid_header')
    digest = Cipher(algorithms.AES(key), modes.ECB()).decryptor()
    plain = digest.update(data[offset:offset + block]) + digest.finalize()
    pad = plain[-1] if plain else 0
    if 1 <= pad <= 16 and all(byte == pad for byte in plain[-pad:]):
        plain = plain[:-pad]
    middle = data[offset + block:len(data) - xor_size]
    tail = bytes(byte ^ key_byte for byte in data[len(data) - xor_size:])
    out = strip_container_footer(plain + middle + tail)
    if image_magic(out) is None:
        raise DatError('decrypt_invalid')
    return out


def _decrypt_v1(data, xor_key):
    if len(data) <= V1_HEADER_SIZE:
        raise DatError('invalid_header')
    key_byte = _xor_key(xor_key)
    out = bytes(byte ^ key_byte for byte in data[V1_HEADER_SIZE:])
    if image_magic(out) is None:
        raise DatError('decrypt_invalid')
    return out


def _decrypt_legacy(data):
    for key in LEGACY_KEYS:
        out = bytes(byte ^ key for byte in data)
        if image_magic(out) is not None:
            return out
    raise DatError('unsupported')


def decrypt_wechat_dat(data, *, aes_key=None, xor_key=None):
    """Return image bytes for a local WeChat container, or raise ``DatError``."""
    if not isinstance(data, (bytes, bytearray)) or not data:
        raise DatError('empty')
    data = bytes(data)
    kind = container_kind(data)
    if kind == 'v2':
        return _decrypt_v2(data, aes_key, xor_key)
    if kind == 'v1':
        return _decrypt_v1(data, xor_key)
    if kind == 'legacy':
        return _decrypt_legacy(data)
    raise DatError('unsupported')
