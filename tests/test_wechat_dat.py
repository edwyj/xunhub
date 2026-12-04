"""Synthetic V2/V1/legacy containers only; no WeChat client or real keys."""
import struct
import unittest

from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from xunhub.wechat_dat import DatError, container_kind, decrypt_wechat_dat, image_magic

KEY = '0123456789abcdef'
JPEG = b'\xff\xd8\xff' + b'\x00' * 1200 + b'\xff\xd9'
PNG = b'\x89PNG\r\n\x1a\n' + b'\x00' * 1200 + b'IEND\xaeB`\x82'


def v2_container(plain, *, aes_size=1024, xor_size=64, key=KEY, xor=0x88):
    aes_plain = plain[:aes_size]
    rest = plain[aes_size:len(plain) - xor_size]
    tail = plain[-xor_size:]
    padder = padding.PKCS7(128).padder()
    padded = padder.update(aes_plain) + padder.finalize()
    encryptor = Cipher(algorithms.AES(key.encode()), modes.ECB()).encryptor()
    ciphertext = encryptor.update(padded) + encryptor.finalize()
    header = (b'\x07\x08\x56\x32\x08\x07'
              + struct.pack('<LL', aes_size, xor_size) + b'\x00')
    return header + ciphertext + rest + bytes(b ^ xor for b in tail)


class V2Tests(unittest.TestCase):
    def test_roundtrip_reports_magic(self):
        data = v2_container(JPEG)
        self.assertEqual(container_kind(data), 'v2')
        out = decrypt_wechat_dat(data, aes_key=KEY, xor_key=0x88)
        self.assertEqual(out, JPEG)
        self.assertEqual(image_magic(out), 'jpeg')

    def test_aligned_aes_size_includes_extra_block(self):
        # aes_size=1024 is already aligned; ciphertext must be 1040 bytes
        data = v2_container(JPEG)
        aes_size, xor_size = struct.unpack_from('<LL', data, 6)
        middle = len(JPEG) - aes_size - xor_size
        self.assertEqual(len(data) - 15 - xor_size - middle, aes_size + 16)

    def test_container_footer_is_trimmed(self):
        plain = JPEG + b'footer-bytes-12345678901'
        out = decrypt_wechat_dat(v2_container(plain), aes_key=KEY, xor_key=0x88)
        self.assertEqual(out, JPEG)

    def test_bad_padding_or_magic_raises_dat_error(self):
        data = bytearray(v2_container(JPEG))
        data[15] ^= 0xFF  # corrupt the first AES ciphertext block
        with self.assertRaises(DatError) as raised:
            decrypt_wechat_dat(bytes(data), aes_key=KEY, xor_key=0x88)
        self.assertIn(raised.exception.code, ('decrypt_invalid', 'invalid_header'))

    def test_truncated_header_is_rejected(self):
        with self.assertRaises(DatError):
            decrypt_wechat_dat(b'\x07\x08\x56\x32\x08\x07\x00', aes_key=KEY, xor_key=0x88)

    def test_png_roundtrip(self):
        out = decrypt_wechat_dat(v2_container(PNG), aes_key=KEY, xor_key=0x88)
        self.assertEqual(out, PNG)


class OtherContainerTests(unittest.TestCase):
    def test_legacy_xor_is_detected_without_a_key(self):
        data = bytes(b ^ 0x88 for b in JPEG)
        self.assertEqual(container_kind(data), 'legacy')
        self.assertEqual(decrypt_wechat_dat(data, aes_key=None, xor_key=None), JPEG)

    def test_v1_uses_single_byte_xor(self):
        header = b'\x07\x08\x05\x56\x02\x05' + b'\x01' * 16
        data = header + bytes(b ^ 0x30 for b in JPEG)
        self.assertEqual(container_kind(data), 'v1')
        self.assertEqual(decrypt_wechat_dat(data, aes_key=None, xor_key=0x30), JPEG)

    def test_unknown_bytes_raise_unsupported(self):
        with self.assertRaises(DatError) as raised:
            decrypt_wechat_dat(b'\x00' * 64, aes_key=None, xor_key=None)
        self.assertEqual(raised.exception.code, 'unsupported')


if __name__ == '__main__':
    unittest.main()
