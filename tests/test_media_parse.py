"""Media reference parsing from fictional adapter rows only."""
import hashlib
import unittest

from xunhub.adapters.qq_database import normalize_qq_database
from xunhub.adapters.wechat_db import normalize_wechat_db
from tests.test_qq_database_adapter import blob, body, integer, row


class QQImageMediaTests(unittest.TestCase):
    def test_image_element_exposes_md5_and_size(self):
        md5 = bytes.fromhex('423a2b2ad581b1055136945a7475faec')
        segment = (integer(45002, 2) + blob(45406, md5) + integer(45405, 13017)
                   + integer(45411, 383) + integer(45412, 315))
        event = normalize_qq_database(row(body=body(segment)), {'10001': '虚构群'}, '10000')
        self.assertEqual(len(event.attachments), 1)
        media = event.attachments[0].media
        self.assertIsNotNone(media)
        self.assertEqual(media.md5, '423a2b2ad581b1055136945a7475faec')
        self.assertEqual(media.length, 13017)
        self.assertEqual(media.platform, 'qq')
        self.assertEqual(media.container, '')

    def test_md5_wrong_length_is_not_used(self):
        segment = integer(45002, 2) + blob(45406, b'short') + integer(45411, 10)
        event = normalize_qq_database(row(body=body(segment)), {'10001': '虚构群'}, '10000')
        self.assertEqual(len(event.attachments), 1)
        self.assertIsNone(event.attachments[0].media)

    def test_md5_non_image_segment_is_not_used(self):
        segment = integer(45002, 1) + blob(45101, '普通文字')
        event = normalize_qq_database(row(body=body(segment)), {'10001': '虚构群'}, '10000')
        self.assertEqual(event.attachments, [])


class WechatImageMediaTests(unittest.TestCase):
    def test_image_xml_yields_md5_and_container(self):
        xml = '<msg><img md5="59c517e4c0b9f02c12a146df0114ff9d" length="1234" /></msg>'
        event = normalize_wechat_db(dict(shard='message_0.db', local_id=1, sort_seq=1,
                                         local_type=3, create_time=1792404000, content=xml),
                                    'acc', '123@chatroom', '虚构群')
        self.assertEqual(len(event.attachments), 1)
        media = event.attachments[0].media
        self.assertIsNotNone(media)
        self.assertEqual(media.md5, '59c517e4c0b9f02c12a146df0114ff9d')
        self.assertEqual(media.length, 1234)
        self.assertEqual(media.platform, 'wechat')
        self.assertEqual(media.container, hashlib.md5(b'123@chatroom').hexdigest())

    def test_image_without_md5_has_no_media(self):
        event = normalize_wechat_db(dict(shard='message_0.db', local_id=1, sort_seq=1,
                                         local_type=3, create_time=1792404000,
                                         content='[图片]'),
                                    'acc', '123@chatroom', '虚构群')
        self.assertEqual(len(event.attachments), 1)
        self.assertIsNone(event.attachments[0].media)

    def test_text_message_has_no_media(self):
        event = normalize_wechat_db(dict(shard='message_0.db', local_id=1, sort_seq=1,
                                         local_type=1, create_time=1792404000,
                                         content='虚构通知', decoded=True),
                                    'acc', '123@chatroom', '虚构群')
        self.assertEqual(event.attachments, [])


if __name__ == '__main__':
    unittest.main()
