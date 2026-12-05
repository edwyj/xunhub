"""Digest integration: OCR text enters windows as marked image evidence only."""
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from xunhub.local_digest import LocalDigest
from xunhub.local_digest_summary import _message_row
from xunhub.media_service import SCHEMA as MEDIA_SCHEMA
from xunhub.models import Attachment, IncomingEvent, MediaRef
from xunhub.notice_validity import CHINA
from xunhub.store import Store

MD5 = '423a2b2ad581b1055136945a7475faec'
ACCOUNT = '10000'
SOURCE = 'qq:10001'
# The message falls on different dates in UTC and the digest's timezone.
MESSAGE_TIME = datetime(2026, 12, 5, 17, 20, tzinfo=timezone.utc)
DIGEST_TIME = MESSAGE_TIME.astimezone(CHINA) + timedelta(minutes=5)
DIGEST_DAY = DIGEST_TIME.date().isoformat()


def file_event(message_id='nt:9'):
    return IncomingEvent(platform='qq', source_id=SOURCE, source_name='虚构群',
                         message_id=message_id, capture_method='qq_db', completeness='partial',
                         content='[文件]', raw={'account_id': ACCOUNT},
                         attachments=[Attachment(kind='file', name='资料.pdf', status='card_only')],
                         original_timestamp=MESSAGE_TIME)


def image_event(message_id='nt:1', text='[图片]'):
    return IncomingEvent(platform='qq', source_id=SOURCE, source_name='虚构群',
                         message_id=message_id, capture_method='qq_db', completeness='partial',
                         content=text, raw={'account_id': ACCOUNT},
                         attachments=[Attachment(kind='image', name='图片', status='unparsed',
                                                 media=MediaRef(platform='qq', md5=MD5))],
                         original_timestamp=MESSAGE_TIME)


class DigestMediaTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / 'xunhub.sqlite3')
        with self.store.connection() as db:
            db.execute("INSERT INTO monitor_targets VALUES(?,?,?,?,?,1,0,NULL)",
                       ('qq', ACCOUNT, 'group', '10001', '虚构群'))
        self.message_id, _ = self.store.save_event(image_event())

    def tearDown(self):
        self.tmp.cleanup()

    def digest(self, **kwargs):
        return LocalDigest(self.store, {'qq': ACCOUNT}, clock=lambda: DIGEST_TIME, **kwargs)

    def add_ocr(self, text='签到截止 19:30'):
        with self.store.connection() as db:
            db.executescript(MEDIA_SCHEMA)
            db.execute('''INSERT INTO media_ocr(message_id,media_index,file_sha256,status,result_json,
                              attempts,attempted_epoch,created_at)
                          VALUES(?,?,?,?,?,?,?,?)''',
                       (self.message_id, 0, 'f' * 64, 'ready',
                        json.dumps({'status': 'ready', 'text': text, 'tier': 'original'}),
                        1, 1.0, '2026-11-24T00:00:00+00:00'))

    def state(self, digest=None):
        with self.store.connection() as db:
            return (digest or self.digest())._state(db, DIGEST_DAY, DIGEST_TIME)

    def test_media_text_enters_summary_window_marked(self):
        self.add_ocr()
        _, messages = self.state()
        self.assertIn('签到截止 19:30', messages[0].media_text)
        row = _message_row(messages[0], 1, focus=True)
        self.assertIn('[图片识别]', row.get('media_text', ''))
        self.assertIn('签到截止 19:30', row.get('media_text', ''))

    def test_only_one_ocr_row_per_image_is_used(self):
        with self.store.connection() as db:
            db.executescript(MEDIA_SCHEMA)
            for sha, text, stamp in (('1' * 64, '旧图文字', '2026-11-24T00:00:00+00:00'),
                                     ('2' * 64, '新图文字', '2026-11-24T01:00:00+00:00')):
                db.execute('''INSERT INTO media_ocr(message_id,media_index,file_sha256,status,
                                  result_json,attempts,attempted_epoch,created_at)
                              VALUES(?,?,?,?,?,?,?,?)''',
                           (self.message_id, 0, sha, 'ready',
                            json.dumps({'status': 'ready', 'text': text, 'tier': 'original'}),
                            1, 1.0, stamp))
        _, messages = self.state()
        self.assertEqual(messages[0].media_text, '新图文字')

    def test_evidence_ignores_non_image_attachments(self):
        self.store.save_event(file_event())
        _, messages = self.state()
        flags = {message.id: message.evidence().get('has_media', False) for message in messages}
        self.assertIn(False, flags.values())

    def test_evidence_flags_image_attachments(self):
        _, messages = self.state()
        self.assertTrue(messages[0].evidence()['has_media'])

    def test_media_text_changes_evidence_revision(self):
        _, before = self.state()
        self.add_ocr()
        _, after = self.state()
        self.assertNotEqual(before[0].evidence_revision, after[0].evidence_revision)
        self.assertNotEqual(before[0].revision, after[0].revision)

    def test_include_media_text_false_hides_text(self):
        self.add_ocr()
        _, messages = self.state(self.digest(include_media_text=False))
        self.assertEqual(messages[0].media_text, '')

    def test_media_text_does_not_change_rule_kind_or_items(self):
        _, before = self.state()
        self.add_ocr()
        _, after = self.state()
        self.assertEqual(before[0].rule_kind, after[0].rule_kind)
        with self.store.connection() as db:
            items = db.execute('SELECT count(*) FROM items').fetchone()[0]
            reminders = db.execute('SELECT count(*) FROM reminders').fetchone()[0]
        self.assertEqual((items, reminders), (0, 0))


class TransportRaceTests(unittest.TestCase):
    def test_disabling_mid_batch_does_not_raise_attribute_error(self):
        class Vanishing:
            def __init__(self, digest):
                self.digest = digest

            def request_json(self, payload):
                self.digest.transport = None
                return {'entries': []}, {}

        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / 'x.sqlite3')
            with store.connection() as db:
                db.execute("INSERT INTO monitor_targets VALUES(?,?,?,?,?,1,0,NULL)",
                           ('qq', ACCOUNT, 'group', '10001', '虚构群'))
            store.save_event(IncomingEvent(
                platform='qq', source_id=SOURCE, source_name='虚构群', message_id='nt:10',
                capture_method='qq_db', completeness='full', content='校园讲座开放。',
                raw={'account_id': ACCOUNT}, original_timestamp=MESSAGE_TIME,
            ))
            digest = LocalDigest(store, {'qq': ACCOUNT}, model='m', clock=lambda: DIGEST_TIME)
            digest.transport = Vanishing(digest)
            self.assertTrue(digest.run_batch(DIGEST_DAY))
            self.assertIsNone(digest.transport)


if __name__ == '__main__':
    unittest.main()
