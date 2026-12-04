"""Hardlink-index binding tests with fictional sqlite tables only."""
import sqlite3
import tempfile
import unittest
from pathlib import Path

from xunhub.adapters.wechat_db import normalize_wechat_db
from xunhub.models import MediaRef
from xunhub.wechat_hardlink import (annotate_rows, image_names_from_connection,
                                    read_image_bindings, read_image_names)

MD5 = '59c517e4c0b9f02c12a146df0114ff9d'


def hardlink_connection(rows):
    connection = sqlite3.connect(':memory:')
    connection.execute('CREATE TABLE image_hardlink_info_v4('
                       'md5 TEXT, file_name TEXT, file_size INTEGER, dir1 INTEGER, dir2 INTEGER, type INTEGER)')
    connection.executemany('INSERT INTO image_hardlink_info_v4 VALUES(?,?,?,?,?,?)', rows)
    return connection


class IndexTests(unittest.TestCase):
    def test_names_are_lowercased_and_validated(self):
        connection = hardlink_connection([
            (MD5, 'tier_t.dat', 10, 1, 2, 2),
            (MD5, 'tier_h.dat', 10, 1, 2, 2),
            (MD5, 'tier_mid.dat', 10, 1, 2, 2),
            ('ABCDEF0123456789ABCDEF0123456789', 'aaaa_h.dat', 10, 1, 2, 2),
            ('not-a-md5', 'evil_h.dat', 10, 1, 2, 2),
            (MD5, '../escape.dat', 10, 1, 2, 2),
        ])
        names = image_names_from_connection(connection)
        self.assertEqual(names[MD5], 'tier_h.dat')
        self.assertEqual(names['abcdef0123456789abcdef0123456789'], 'aaaa_h.dat')
        self.assertNotIn('not-a-md5', names)
        self.assertEqual(len(names), 2)

    def test_bindings_take_container_from_local_layout(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            account = Path(tmp)
            target = account / 'msg' / 'attach' / ('9' * 32) / '2026-11' / 'Img' / 'tier_h.dat'
            target.parent.mkdir(parents=True)
            target.write_bytes(b'x')
            connection = hardlink_connection([(MD5, 'tier_h.dat', 10, 1, 2, 2)])
            bindings = read_image_bindings(account, [MD5],
                                           connection_factory=lambda value: connection)
        self.assertEqual(bindings[MD5]['file_name'], 'tier_h.dat')
        self.assertEqual(bindings[MD5]['container'], '9' * 32)

    def test_read_image_names_uses_injected_connection(self):
        connection = hardlink_connection([(MD5, 'x_h.dat', 1, 1, 2, 2)])
        names = read_image_names(Path('.'), connection_factory=lambda account: connection)
        self.assertEqual(names, {MD5: 'x_h.dat'})

    def test_annotate_rows_sets_file_name_for_image_rows(self):
        rows = [dict(local_type=3, content=f'<msg><img md5="{MD5}" /></msg>'),
                dict(local_type=3, content='[图片]'),
                dict(local_type=1, content='普通文字')]
        annotate_rows(rows, {MD5: 'x_h.dat'})
        self.assertEqual(rows[0]['media_file_name'], 'x_h.dat')
        self.assertNotIn('media_file_name', rows[1])
        self.assertNotIn('media_file_name', rows[2])


class AdapterBindingTests(unittest.TestCase):
    def test_adapter_carries_file_name_into_media(self):
        xml = f'<msg><img md5="{MD5}" length="10" /></msg>'
        event = normalize_wechat_db(dict(shard='message_0.db', local_id=1, sort_seq=1,
                                         local_type=3, create_time=1792404000, content=xml,
                                         media_file_name='x_h.dat'),
                                    'acc', '123@chatroom', '虚构群')
        self.assertEqual(event.attachments[0].media.file_name, 'x_h.dat')

    def test_uppercase_md5_is_normalized(self):
        ref = MediaRef(platform='wechat', md5='ABCDEF0123456789ABCDEF0123456789')
        self.assertEqual(ref.md5, 'abcdef0123456789abcdef0123456789')

    def test_file_name_with_separators_is_rejected(self):
        with self.assertRaises(ValueError):
            MediaRef(platform='wechat', md5=MD5, file_name='../x.dat')
        with self.assertRaises(ValueError):
            MediaRef(platform='wechat', md5=MD5, file_name='a/b.dat')


if __name__ == '__main__':
    unittest.main()
