"""Strict local image resolution inside bound account directories."""
import os
import tempfile
import unittest
from pathlib import Path

from xunhub.media_refs import resolve_media
from xunhub.models import MediaRef

MD5 = '423a2b2ad581b1055136945a7475faec'
WECHAT_MD5 = '59c517e4c0b9f02c12a146df0114ff9d'
CONTAINER = '3882f6be37277b582270d4e5d7f7ab4c'


class QQResolutionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.account = Path(self.tmp.name, 'qq')
        self.pic = self.account / 'nt_qq' / 'nt_data' / 'Pic'
        self.pic.mkdir(parents=True)
        self.media = MediaRef(platform='qq', md5=MD5)

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, relative, size=16):
        path = self.pic / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b'x' * size)
        return path

    def test_original_is_found(self):
        self.write(f'2026-10/Ori/{MD5}.jpg')
        found = resolve_media(self.media, qq_account_dir=self.account, wechat_account_dir=None)
        self.assertEqual(found.status, 'ready')
        self.assertEqual(found.tier, 'original')

    def test_symlink_is_rejected(self):
        target = Path(self.tmp.name, 'outside.jpg')
        target.write_bytes(b'x' * 16)
        link = self.pic / '2026-10' / 'Ori' / f'{MD5}.jpg'
        link.parent.mkdir(parents=True)
        try:
            os.symlink(target, link)
        except (OSError, NotImplementedError):
            self.skipTest('symlink unavailable')
        found = resolve_media(self.media, qq_account_dir=self.account, wechat_account_dir=None)
        self.assertEqual(found.status, 'missing')

    def test_thumb_fallback(self):
        self.write(f'2026-10/Thumb/{MD5}_720.jpg')
        found = resolve_media(self.media, qq_account_dir=self.account, wechat_account_dir=None)
        self.assertEqual((found.status, found.tier), ('thumb_only', 'thumb'))

    def test_duplicate_originals_are_ambiguous(self):
        self.write(f'2026-10/Ori/{MD5}.jpg', 16)
        self.write(f'2026-09/Ori/{MD5}.jpg', 32)
        found = resolve_media(self.media, qq_account_dir=self.account, wechat_account_dir=None)
        self.assertEqual(found.status, 'ambiguous')

    def test_oversized_is_reported(self):
        self.write(f'2026-10/Ori/{MD5}.jpg', 20 * 1024 * 1024 + 1)
        found = resolve_media(self.media, qq_account_dir=self.account, wechat_account_dir=None)
        self.assertEqual(found.status, 'too_large')


class WechatResolutionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.account = Path(self.tmp.name, 'wx')
        self.attach = self.account / 'msg' / 'attach' / CONTAINER / '2026-11' / 'Img'
        self.attach.mkdir(parents=True)

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, name, size=16):
        path = self.attach / name
        path.write_bytes(b'x' * size)
        return path

    def resolve(self, file_name):
        media = MediaRef(platform='wechat', md5=WECHAT_MD5, container=CONTAINER, file_name=file_name)
        return resolve_media(media, qq_account_dir=None, wechat_account_dir=self.account)

    def test_original_tier(self):
        self.write('abc_h.dat')
        found = self.resolve('abc_h.dat')
        self.assertEqual((found.status, found.tier), ('ready', 'original'))

    def test_preview_tier(self):
        self.write('abc.dat')
        found = self.resolve('abc.dat')
        self.assertEqual((found.status, found.tier), ('preview_only', 'mid'))

    def test_thumb_tier(self):
        self.write('abc_t.dat')
        found = self.resolve('abc_t.dat')
        self.assertEqual((found.status, found.tier), ('thumb_only', 'thumb'))

    def test_container_is_required_and_never_crosses_chats(self):
        self.write('abc_h.dat')
        media = MediaRef(platform='wechat', md5=WECHAT_MD5, container='d' * 32,
                         file_name='abc_h.dat')
        found = resolve_media(media, qq_account_dir=None, wechat_account_dir=self.account)
        self.assertEqual(found.status, 'missing')

    def test_missing_index_name_is_not_guessed(self):
        self.write(f'{WECHAT_MD5}_h.dat')
        found = self.resolve('')
        self.assertEqual(found.status, 'missing')

    def test_path_escape_via_symlink_is_rejected(self):
        outside = Path(self.tmp.name, 'outside.dat')
        outside.write_bytes(b'x' * 16)
        try:
            os.symlink(outside, self.attach / 'abc.dat')
        except (OSError, NotImplementedError):
            self.skipTest('symlink unavailable')
        self.assertEqual(self.resolve('abc.dat').status, 'missing')

    def test_empty_container_is_missing(self):
        self.write('abc_h.dat')
        self.assertEqual(self.resolve('abc_h.dat').status, 'ready')
        missing = MediaRef(platform='wechat', md5=WECHAT_MD5, file_name='abc_h.dat')
        self.assertEqual(resolve_media(missing, qq_account_dir=None,
                                       wechat_account_dir=self.account).status, 'missing')

    def test_absent_name_is_missing(self):
        other = self.account / 'msg' / 'attach' / ('b' * 32) / '2026-11' / 'Img'
        other.mkdir(parents=True)
        (other / 'present_h.dat').write_bytes(b'x' * 16)
        self.assertEqual(self.resolve('abc_h.dat').status, 'missing')


if __name__ == '__main__':
    unittest.main()
