"""Fictional SQLCipher 4 pages, independently encrypted in memory only."""
import unittest

from cryptography.hazmat.primitives import hashes, hmac
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

from xunhub.wechat_crypto import CipherError, CipherKey, decrypt_page, verify_page_key


RAW_KEY = bytes(range(32))
SALT = bytes(range(32, 48))
SQLITE_HEADER = b'SQLite format 3\x00'


def fictional_page(page_number=1, *, plaintext_header=False):
    """Encrypt a known plaintext using the documented on-disk format.

    The fixture uses cryptography's PBKDF2/HMAC APIs; production uses hashlib
    and hmac. Neither the encryption nor its expected plaintext calls the
    implementation under test.
    """
    plaintext = bytearray(bytes(range(256)) * 16)
    plaintext[-80:] = bytes(80)
    if page_number == 1:
        plaintext[:16] = SQLITE_HEADER
    offset = 16 if page_number == 1 else 0
    iv = bytes(range(240, 256))
    encoder = Cipher(algorithms.AES(RAW_KEY), modes.CBC(iv)).encryptor()
    ciphertext = encoder.update(bytes(plaintext[offset:4016])) + encoder.finalize()
    mac_key = PBKDF2HMAC(algorithm=hashes.SHA512(), length=32,
                        salt=bytes(value ^ 0x3a for value in SALT),
                        iterations=2).derive(RAW_KEY)
    signature = hmac.HMAC(mac_key, hashes.SHA512())
    signature.update(ciphertext + iv + page_number.to_bytes(4, 'little'))
    prefix = (SQLITE_HEADER if plaintext_header else SALT) if page_number == 1 else b''
    return prefix + ciphertext + iv + signature.finalize(), bytes(plaintext)


class WechatCryptoTests(unittest.TestCase):
    def test_first_page_authenticates_then_restores_sqlite_header_and_zero_reserve(self):
        encrypted, plaintext = fictional_page()
        key = CipherKey(RAW_KEY, SALT)
        self.assertTrue(verify_page_key(encrypted, key))
        self.assertEqual(decrypt_page(encrypted, 1, key), plaintext)

    def test_later_page_has_no_salt_offset_and_authenticates_little_endian_page_number(self):
        encrypted, plaintext = fictional_page(0x01020304)
        self.assertEqual(decrypt_page(encrypted, 0x01020304, CipherKey(RAW_KEY, SALT)), plaintext)
        with self.assertRaisesRegex(CipherError, '^page_hmac_mismatch$'):
            decrypt_page(encrypted, 0x04030201, CipherKey(RAW_KEY, SALT))

    def test_wrong_key_and_wrong_salt_fail_without_returning_plaintext(self):
        encrypted, _ = fictional_page()
        for key in (CipherKey(bytes(32), SALT), CipherKey(RAW_KEY, bytes(16))):
            with self.subTest(kind='wrong credential'):
                self.assertFalse(verify_page_key(encrypted, key))
                with self.assertRaises(CipherError) as caught:
                    decrypt_page(encrypted, 1, key)
                self.assertRegex(str(caught.exception), '^[a-z_]+$')

    def test_ciphertext_iv_hmac_and_salt_tampering_are_rejected(self):
        encrypted, _ = fictional_page()
        key = CipherKey(RAW_KEY, SALT)
        for offset in (0, 16, 4015, 4016, 4031, 4032, 4095):
            with self.subTest(offset=offset):
                damaged = bytearray(encrypted)
                damaged[offset] ^= 1
                self.assertFalse(verify_page_key(bytes(damaged), key))
                with self.assertRaises(CipherError):
                    decrypt_page(bytes(damaged), 1, key)

    def test_plaintext_header_requires_explicit_mode_and_external_salt(self):
        encrypted, plaintext = fictional_page(plaintext_header=True)
        key = CipherKey(RAW_KEY, SALT, plaintext_header=True)
        self.assertTrue(verify_page_key(encrypted, key))
        self.assertEqual(decrypt_page(encrypted, 1, key), plaintext)
        self.assertFalse(verify_page_key(encrypted, CipherKey(RAW_KEY, SALT)))
        damaged = b'X' + encrypted[1:]
        self.assertFalse(verify_page_key(damaged, key))
        with self.assertRaisesRegex(CipherError, '^page_header_mismatch$'):
            decrypt_page(damaged, 1, key)

    def test_key_material_requires_exact_byte_lengths_and_stays_out_of_repr(self):
        key = CipherKey(b'fictional-secret-key-material-12', b'fictional-salt12')
        self.assertNotIn(key.raw_key.decode(), repr(key))
        self.assertNotIn(key.salt.decode(), repr(key))
        for raw_key in (b'', bytes(31), bytes(33), bytearray(32), None, 'sensitive'):
            with self.subTest(field='raw_key'):
                with self.assertRaisesRegex(CipherError, '^invalid_raw_key$'):
                    CipherKey(raw_key, SALT)
        for salt in (b'', bytes(15), bytes(17), bytearray(16), None, 'sensitive'):
            with self.subTest(field='salt'):
                with self.assertRaisesRegex(CipherError, '^invalid_salt$'):
                    CipherKey(RAW_KEY, salt)
        with self.assertRaisesRegex(CipherError, '^invalid_plaintext_header$'):
            CipherKey(RAW_KEY, SALT, plaintext_header=1)

    def test_page_must_be_exactly_one_immutable_4096_byte_page(self):
        encrypted, _ = fictional_page()
        key = CipherKey(RAW_KEY, SALT)
        for page in (b'', encrypted[:-1], encrypted + b'\x00', bytearray(encrypted), None):
            with self.subTest(kind=type(page).__name__):
                self.assertFalse(verify_page_key(page, key))
                with self.assertRaisesRegex(CipherError, '^invalid_encrypted_page$'):
                    decrypt_page(page, 1, key)

    def test_invalid_page_number_and_key_object_have_safe_error_codes(self):
        encrypted, _ = fictional_page()
        key = CipherKey(RAW_KEY, SALT)
        for number in (0, -1, 2 ** 32, True, 1.0, '1'):
            with self.subTest(number=number):
                with self.assertRaisesRegex(CipherError, '^invalid_page_number$'):
                    decrypt_page(encrypted, number, key)
        self.assertFalse(verify_page_key(encrypted, RAW_KEY))
        with self.assertRaisesRegex(CipherError, '^invalid_cipher_key$'):
            decrypt_page(encrypted, 1, RAW_KEY)


if __name__ == '__main__':
    unittest.main()
