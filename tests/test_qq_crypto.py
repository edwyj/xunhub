"""Fictional QQNT pages only; fixtures use independent cryptography KDF/MAC."""
import unittest
from unittest.mock import patch

from cryptography.hazmat.primitives import hashes, hmac
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

from xunhub.qq_crypto import QQCipherError, QQCipherKey, decrypt_page, verify_page_key


RAW = bytes(range(32))
SALT = bytes(range(64, 80))


def fictional_page(number=1, raw=RAW, salt=SALT):
    plain = bytearray(bytes(range(256)) * 16)
    plain[-48:] = bytes(48)
    if number == 1:
        plain[:16] = b'SQLite format 3\x00'
        plain[16:18] = b'\x10\x00'
        plain[20] = 80  # SQLite reserve is independent of the crypto trailer.
    offset, iv = (16 if number == 1 else 0), bytes(range(16))
    encoder = Cipher(algorithms.AES(raw), modes.CBC(iv)).encryptor()
    ciphertext = encoder.update(bytes(plain[offset:4048])) + encoder.finalize()
    mac_key = PBKDF2HMAC(algorithm=hashes.SHA512(), length=32,
                        salt=bytes(value ^ 0x3a for value in salt), iterations=2).derive(raw)
    signer = hmac.HMAC(mac_key, hashes.SHA1())
    signer.update(ciphertext + iv + number.to_bytes(4, 'little'))
    return ((salt if offset else b'') + ciphertext + iv + signer.finalize() + bytes(12),
            bytes(plain))


class QQCryptoTests(unittest.TestCase):
    def test_authenticates_48_byte_trailer_and_preserves_sqlite_reserve80(self):
        page, expected = fictional_page()
        key = QQCipherKey(RAW, SALT)
        self.assertTrue(verify_page_key(page, key))
        plain = decrypt_page(page, 1, key)
        self.assertEqual(plain, expected)
        self.assertEqual(plain[20], 80)
        self.assertEqual(len(plain), 4096)

    def test_later_page_uses_original_little_endian_page_number(self):
        page, expected = fictional_page(0x01020304)
        key = QQCipherKey(RAW, SALT)
        self.assertEqual(decrypt_page(page, 0x01020304, key), expected)
        with self.assertRaisesRegex(QQCipherError, '^page_hmac_mismatch$'):
            decrypt_page(page, 0x04030201, key)

    def test_wrong_key_salt_or_authenticated_bytes_never_return_plaintext(self):
        page, _ = fictional_page()
        key = QQCipherKey(RAW, SALT)
        for wrong in (QQCipherKey(bytes(32), SALT), QQCipherKey(RAW, bytes(16))):
            self.assertFalse(verify_page_key(page, wrong))
            with self.assertRaises(QQCipherError):
                decrypt_page(page, 1, wrong)
        for position in (0, 16, 4047, 4048, 4063, 4064, 4083):
            damaged = bytearray(page)
            damaged[position] ^= 1
            with self.subTest(position=position):
                self.assertFalse(verify_page_key(bytes(damaged), key))
                with patch('xunhub.qq_crypto.Cipher') as aes:
                    with self.assertRaises(QQCipherError):
                        decrypt_page(bytes(damaged), 1, key)
                    aes.assert_not_called()

    def test_exact_byte_shapes_numbers_and_secret_safe_errors(self):
        page, _ = fictional_page()
        key = QQCipherKey(RAW, SALT)
        for bad in (None, b'', page[:-1], page + b'x', bytearray(page)):
            self.assertFalse(verify_page_key(bad, key))
            with self.assertRaisesRegex(QQCipherError, '^invalid_encrypted_page$'):
                decrypt_page(bad, 1, key)
        for number in (0, -1, 2**32, True, 1.0, '1'):
            with self.assertRaisesRegex(QQCipherError, '^invalid_page_number$'):
                decrypt_page(page, number, key)
        self.assertFalse(verify_page_key(page, RAW))
        with self.assertRaisesRegex(QQCipherError, '^invalid_cipher_key$'):
            decrypt_page(page, 1, RAW)

    def test_key_material_is_validated_and_hidden_from_repr(self):
        key = QQCipherKey(RAW, SALT)
        for secret in (RAW.hex(), SALT.hex(), repr(RAW), repr(SALT)):
            self.assertNotIn(secret, repr(key))
        for bad in (None, b'', bytes(31), bytes(33), bytearray(32), 'private-key'):
            with self.assertRaisesRegex(QQCipherError, '^invalid_raw_key$'):
                QQCipherKey(bad, SALT)
        for bad in (None, bytes(15), bytes(17), bytearray(16), 'private-salt'):
            with self.assertRaisesRegex(QQCipherError, '^invalid_salt$'):
                QQCipherKey(RAW, bad)


if __name__ == '__main__':
    unittest.main()
