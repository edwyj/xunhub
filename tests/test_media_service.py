"""MediaService tests with fictional events, files and fake decrypt/OCR."""
import hashlib
import io
import tempfile
import unittest
import json
from datetime import datetime, timezone
from pathlib import Path

from PIL import Image

from xunhub.config import Settings
from xunhub.local_digest import LocalDigest
from xunhub.media_service import MediaService
from xunhub.models import Attachment, IncomingEvent, MediaRef
from xunhub.monitoring import MonitorRegistry
from xunhub.store import Store

MD5 = '423a2b2ad581b1055136945a7475faec'


def jpeg(color='white'):
    image = Image.new('RGB', (32, 16), color)
    output = io.BytesIO()
    image.save(output, format='JPEG')
    return output.getvalue()


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class FakeOcr:
    def __init__(self, texts=('识别结果',)):
        self.texts = list(texts)
        self.calls = 0

    def recognize(self, data):
        self.calls += 1
        text = self.texts[min(self.calls - 1, len(self.texts) - 1)]
        return text

    def close(self):
        pass


def event(source_id='qq:10001', name='虚构群', media=(), platform='qq', message_id='nt:1'):
    return IncomingEvent(platform=platform, source_id=source_id, source_name=name,
                         message_id=message_id, capture_method='qq_db' if platform == 'qq' else 'wechat_db',
                         completeness='partial', content='[图片]',
                         attachments=list(media),
                         original_timestamp=datetime.now(timezone.utc))


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.store = Store(root / 'xunhub.sqlite3')
        self.qq = root / 'qq'
        self.pic = self.qq / 'nt_qq' / 'nt_data' / 'Pic' / '2026-11' / 'Ori'
        self.pic.mkdir(parents=True)
        self.settings = Settings()
        self.clock = FakeClock()
        self.ocr = FakeOcr()

    def tearDown(self):
        self.tmp.cleanup()

    def service(self, decrypt_runner=None, ocr=None):
        return MediaService(self.store, self.settings, qq_account_dir=self.qq,
                            wechat_account_dir=None, ocr=ocr or self.ocr,
                            decrypt_runner=decrypt_runner, clock=self.clock,
                            media_tmp_root=Path(self.tmp.name) / 'tmp')

    def add(self, attachments, source_id='qq:10001', name='虚构群', message_id='nt:1', **kwargs):
        self.store.save_event(event(source_id=source_id, name=name, media=attachments,
                                    message_id=message_id, **kwargs))
        with self.store.connection() as db:
            return db.execute('SELECT id FROM messages ORDER BY created_at DESC, rowid DESC LIMIT 1'
                              ).fetchone()['id']

    def image(self, md5=MD5, name=''):
        return Attachment(kind='image', name='图片', status='unparsed',
                          media=MediaRef(platform='qq', md5=md5, file_name=name))

    def test_attachment_index_is_stable_when_other_attachments_are_filtered(self):
        message_id = self.add([
            Attachment(kind='file', name='文档'),
            self.image(),
            self.image(md5='b' * 32),
        ])
        media = self.service().media_list(message_id)
        self.assertEqual([item['index'] for item in media], [1, 2])

    def test_text_only_source_is_skipped_by_batch(self):
        account, group = '10000', '10001'
        registry = MonitorRegistry(self.store)
        registry.seed('qq', account, [('group', group, '虚构交易群')])
        market, = registry.active('qq', account)
        digest = LocalDigest(self.store, {'qq': account}, transport=None)
        self.assertTrue(digest.preferences(market.source_id, '', '', attachment_policy='text_only'))
        (self.pic / f'{MD5}.jpg').write_bytes(jpeg())
        self.add([self.image()], source_id=market.source_id, name=market.name)
        self.assertEqual(self.service().run_batch(), 0)
        self.assertEqual(self.ocr.calls, 0)

    def test_missing_file_is_reported_without_calling_ocr(self):
        message_id = self.add([self.image()])
        service = self.service()
        self.assertEqual(service.media_list(message_id)[0]['status'], 'missing')
        self.assertEqual(service.run_batch(), 0)
        self.assertEqual(self.ocr.calls, 0)

    def test_ready_ocr_is_cached_and_does_not_touch_items(self):
        (self.pic / f'{MD5}.jpg').write_bytes(jpeg())
        message_id = self.add([self.image()])
        service = self.service()
        with self.store.connection() as db:
            before = [db.execute(f'SELECT count(*) FROM {table}').fetchone()[0]
                      for table in ('items', 'reminders')]
        first = service.run_ocr(message_id, 0)
        self.assertEqual(first['status'], 'ready')
        self.assertEqual(service.run_ocr(message_id, 0)['status'], 'ready')
        self.assertEqual(self.ocr.calls, 1)
        with self.store.connection() as db:
            after = [db.execute(f'SELECT count(*) FROM {table}').fetchone()[0]
                     for table in ('items', 'reminders')]
        self.assertEqual(before, after)

    def test_stale_sha_triggers_a_new_ocr(self):
        path = self.pic / f'{MD5}.jpg'
        path.write_bytes(jpeg('white'))
        message_id = self.add([self.image()])
        ocr = FakeOcr(('第一次', '第二次'))
        service = self.service(ocr=ocr)
        self.assertEqual(service.run_ocr(message_id, 0)['text'], '第一次')
        path.write_bytes(jpeg('black'))
        self.assertEqual(service.run_ocr(message_id, 0)['text'], '第二次')
        self.assertEqual(ocr.calls, 2)

    def test_key_unavailable_is_rate_limited_then_retried(self):
        account = Path(self.tmp.name) / 'wx'
        attach = account / 'msg' / 'attach' / ('c' * 32) / '2026-11' / 'Img'
        attach.mkdir(parents=True)
        (attach / 'abc_h.dat').write_bytes(b'\x07\x08V2\x08\x07' + b'\x00' * 64)
        calls = []

        def runner(account_dir, dat_path, out_path):
            calls.append(1)
            return {'status': 'key_unavailable'}

        media = Attachment(kind='image', name='图片', status='unparsed',
                           media=MediaRef(platform='wechat', md5='d' * 32,
                                          container='c' * 32, file_name='abc_h.dat'))
        self.store.save_event(event(source_id='wechat-db:x', name='虚构群', media=[media],
                                    platform='wechat', message_id='w1'))
        with self.store.connection() as db:
            message_id = db.execute('SELECT id FROM messages').fetchone()['id']
        service = MediaService(self.store, self.settings, qq_account_dir=None,
                               wechat_account_dir=account, ocr=self.ocr,
                               decrypt_runner=runner, clock=self.clock,
                               media_tmp_root=Path(self.tmp.name) / 'tmp')
        self.assertEqual(service.run_ocr(message_id, 0)['status'], 'key_unavailable')
        service.run_ocr(message_id, 0)
        self.assertEqual(len(calls), 1)
        self.clock.now += 601
        service.run_ocr(message_id, 0)
        self.assertEqual(len(calls), 2)

    def test_read_returns_bytes_and_content_type(self):
        path = self.pic / f'{MD5}.jpg'
        path.write_bytes(jpeg())
        message_id = self.add([self.image()])
        result = self.service().read(message_id, 0)
        self.assertEqual(result.status, 'ready')
        self.assertEqual(result.content_type, 'image/jpeg')
        self.assertEqual(result.sha256, hashlib.sha256(path.read_bytes()).hexdigest())

    def test_batch_ocrs_followed_source(self):
        (self.pic / f'{MD5}.jpg').write_bytes(jpeg())
        self.add([self.image()])
        with self.store.connection() as db:
            db.execute("INSERT INTO monitor_targets VALUES(?,?,?,?,?,1,0,NULL)",
                       ('qq', '10000', 'group', '10001', '虚构群'))
        self.assertEqual(self.service().run_batch(), 1)
        self.assertEqual(self.ocr.calls, 1)

    def test_batch_retries_key_unavailable_after_backoff(self):
        account = Path(self.tmp.name) / 'wx2'
        attach = account / 'msg' / 'attach' / ('e' * 32) / '2026-11' / 'Img'
        attach.mkdir(parents=True)
        (attach / 'abc_h.dat').write_bytes(b'\x07\x08V2\x08\x07' + b'\x00' * 64)
        calls = []

        def runner(account_dir, dat_path, out_path):
            calls.append(1)
            return {'status': 'key_unavailable'}

        import hashlib, json
        account_id, target_id = 'acc', 'peer'
        source = 'wechat-db:' + hashlib.sha256(
            json.dumps([account_id, target_id], ensure_ascii=False, separators=(',', ':')).encode()
        ).hexdigest()
        media = Attachment(kind='image', name='图片', status='unparsed',
                           media=MediaRef(platform='wechat', md5='f' * 32,
                                          container='e' * 32, file_name='abc_h.dat'))
        self.store.save_event(event(source_id=source, name='虚构私聊', media=[media],
                                    platform='wechat', message_id='w2'))
        with self.store.connection() as db:
            db.execute("INSERT INTO monitor_targets VALUES(?,?,?,?,?,1,0,NULL)",
                       ('wechat', account_id, 'friend', target_id, '虚构私聊'))
        service = MediaService(self.store, self.settings, qq_account_dir=None,
                               wechat_account_dir=account, ocr=self.ocr,
                               decrypt_runner=runner, clock=self.clock,
                               media_tmp_root=Path(self.tmp.name) / 'tmp')
        self.assertEqual(service.run_batch(), 1)
        self.assertEqual(service.run_batch(), 0)
        self.assertEqual(len(calls), 1)
        self.clock.now += 601
        self.assertEqual(service.run_batch(), 1)
        self.assertEqual(len(calls), 2)

    def test_backfill_binds_old_wechat_images_before_batch(self):
        account = Path(self.tmp.name) / 'wx6'
        container = 'c' * 32
        attach = account / 'msg' / 'attach' / container / '2026-11' / 'Img'
        attach.mkdir(parents=True)
        (attach / 'old_h.dat').write_bytes(b'\x07\x08V2\x08\x07' + b'\x00' * 64)
        xml = '<msg><img md5="' + 'e' * 32 + '" length="10" /></msg>'
        source = 'wechat-db:old'
        legacy = IncomingEvent(platform='wechat', source_id=source, source_name='虚构群',
                               message_id='w6', capture_method='wechat_db', completeness='partial',
                               content=xml, attachments=[Attachment(kind='image', name='图片',
                                                                    status='card_only')],
                               original_timestamp=datetime.now(timezone.utc))
        self.store.save_event(legacy)
        with self.store.connection() as db:
            message_id = db.execute('SELECT id FROM messages').fetchone()['id']
            db.execute("INSERT INTO monitor_targets VALUES(?,?,?,?,?,1,0,NULL)",
                       ('wechat', 'acc', 'group', 'peer6', '虚构群'))

        class FakeHelper:
            def names(self, md5s=None):
                return {'e' * 32: {'file_name': 'old_h.dat', 'container': container}}

            def request(self, dat, out):
                Path(out).write_bytes(jpeg())
                return {'status': 'ok', 'bytes': 1}

            def close(self):
                pass

        service = MediaService(self.store, self.settings, qq_account_dir=None,
                               wechat_account_dir=account, ocr=self.ocr,
                               helper_factory=lambda account: FakeHelper(), clock=self.clock,
                               media_tmp_root=Path(self.tmp.name) / 'tmp')
        self.assertEqual(service.backfill_media(), 1)
        with self.store.connection() as db:
            event = json.loads(db.execute('SELECT event_json FROM messages WHERE id=?',
                                          (message_id,)).fetchone()['event_json'])
        self.assertEqual(event['attachments'][0]['media']['file_name'], 'old_h.dat')
        self.assertEqual(event['attachments'][0]['media']['container'], container)

    def test_default_decrypt_path_reuses_one_long_lived_helper(self):
        account = Path(self.tmp.name) / 'wx5'
        attach = account / 'msg' / 'attach' / ('d' * 32) / '2026-11' / 'Img'
        attach.mkdir(parents=True)
        (attach / 'one_h.dat').write_bytes(b'\x07\x08V2\x08\x07' + b'\x00' * 64)
        created = []

        class FakeHelper:
            def __init__(self):
                self.requests = 0

            def request(self, dat, out, *, force=False):
                self.requests += 1
                Path(out).write_bytes(jpeg())
                return {'status': 'ok', 'bytes': 1}

            def close(self):
                pass

        def factory(account_dir):
            helper = FakeHelper()
            created.append(helper)
            return helper

        media = Attachment(kind='image', name='图片', status='unparsed',
                           media=MediaRef(platform='wechat', md5='a' * 32,
                                          container='d' * 32, file_name='one_h.dat'))
        self.store.save_event(event(source_id='wechat-db:x', name='虚构私聊', media=[media],
                                    platform='wechat', message_id='w5'))
        with self.store.connection() as db:
            message_id = db.execute('SELECT id FROM messages').fetchone()['id']
        service = MediaService(self.store, self.settings, qq_account_dir=None,
                               wechat_account_dir=account, ocr=FakeOcr(('文字一', '文字二')),
                               helper_factory=factory, clock=self.clock,
                               media_tmp_root=Path(self.tmp.name) / 'tmp')
        self.assertEqual(service.run_ocr(message_id, 0)['status'], 'ready')
        self.assertEqual(service.run_ocr(message_id, 0, manual=True)['status'], 'ready')
        self.assertEqual(len(created), 1)
        self.assertEqual(created[0].requests, 2)  # manual re-reads to verify the file sha
        service.close()

    def test_batch_stops_after_key_is_unavailable(self):
        account = Path(self.tmp.name) / 'wx4'
        attach = account / 'msg' / 'attach' / ('b' * 32) / '2026-11' / 'Img'
        attach.mkdir(parents=True)
        calls = []

        def runner(account_dir, dat_path, out_path):
            calls.append(1)
            return {'status': 'key_unavailable'}

        import hashlib, json
        account_id, target_id = 'acc', 'peer4'
        source = 'wechat-db:' + hashlib.sha256(
            json.dumps([account_id, target_id], ensure_ascii=False, separators=(',', ':')).encode()
        ).hexdigest()
        for number in range(3):
            (attach / f'k{number}_h.dat').write_bytes(b'\x07\x08V2\x08\x07' + b'\x00' * 64)
            media = Attachment(kind='image', name='图片', status='unparsed',
                               media=MediaRef(platform='wechat', md5=f'{number}' * 32,
                                              container='b' * 32, file_name=f'k{number}_h.dat'))
            self.store.save_event(event(source_id=source, name='虚构私聊', media=[media],
                                        platform='wechat', message_id=f'w4-{number}'))
        with self.store.connection() as db:
            db.execute("INSERT INTO monitor_targets VALUES(?,?,?,?,?,1,0,NULL)",
                       ('wechat', account_id, 'friend', target_id, '虚构私聊'))
        service = MediaService(self.store, self.settings, qq_account_dir=None,
                               wechat_account_dir=account, ocr=self.ocr,
                               decrypt_runner=runner, clock=self.clock,
                               media_tmp_root=Path(self.tmp.name) / 'tmp')
        self.assertEqual(service.run_batch(limit=20), 1)
        self.assertEqual(len(calls), 1)

    def test_batch_cap_counts_failed_attempts(self):
        account = Path(self.tmp.name) / 'wx3'
        attach = account / 'msg' / 'attach' / ('a' * 32) / '2026-11' / 'Img'
        attach.mkdir(parents=True)
        calls = []

        def runner(account_dir, dat_path, out_path):
            calls.append(1)
            return {'status': 'decrypt_failed'}

        import hashlib, json
        account_id, target_id = 'acc', 'peer3'
        source = 'wechat-db:' + hashlib.sha256(
            json.dumps([account_id, target_id], ensure_ascii=False, separators=(',', ':')).encode()
        ).hexdigest()
        for number in range(3):
            (attach / f'img{number}_h.dat').write_bytes(b'\x07\x08V2\x08\x07' + b'\x00' * 64)
            media = Attachment(kind='image', name='图片', status='unparsed',
                               media=MediaRef(platform='wechat', md5=f'{number}' * 32,
                                              container='a' * 32, file_name=f'img{number}_h.dat'))
            self.store.save_event(event(source_id=source, name='虚构私聊', media=[media],
                                        platform='wechat', message_id=f'w3-{number}'))
        with self.store.connection() as db:
            db.execute("INSERT INTO monitor_targets VALUES(?,?,?,?,?,1,0,NULL)",
                       ('wechat', account_id, 'friend', target_id, '虚构私聊'))
        service = MediaService(self.store, self.settings, qq_account_dir=None,
                               wechat_account_dir=account, ocr=self.ocr,
                               decrypt_runner=runner, clock=self.clock,
                               media_tmp_root=Path(self.tmp.name) / 'tmp')
        self.assertEqual(service.run_batch(limit=1), 1)
        self.assertEqual(len(calls), 1)

    def test_reverted_image_uses_the_matching_sha_text(self):
        path = self.pic / f'{MD5}.jpg'
        original = jpeg('white')
        path.write_bytes(original)
        message_id = self.add([self.image()])
        ocr = FakeOcr(('第一次', '第二次'))
        service = self.service(ocr=ocr)
        self.assertEqual(service.run_ocr(message_id, 0)['text'], '第一次')
        path.write_bytes(jpeg('black'))
        self.assertEqual(service.run_ocr(message_id, 0)['text'], '第二次')
        path.write_bytes(original)
        self.assertEqual(service.run_ocr(message_id, 0)['text'], '第一次')

    def test_media_list_surfaces_unsupported_attempt(self):
        path = self.pic / f'{MD5}.jpg'
        path.write_bytes(jpeg())
        message_id = self.add([self.image()])
        service = self.service()
        with self.store.connection() as db:
            db.execute('''INSERT INTO media_ocr(message_id,media_index,file_sha256,status,result_json,
                              attempts,attempted_epoch,created_at) VALUES(?,?,?,?,?,?,?,?)''',
                       (message_id, 0, 'f' * 64, 'unsupported',
                        '{"status":"unsupported","tier":"original"}', 1, 1.0, '2026-11-24T00:00:00+00:00'))
        self.assertEqual(service.media_list(message_id)[0]['status'], 'unsupported')

    def test_read_rejects_out_of_range_index(self):
        message_id = self.add([self.image()])
        self.assertEqual(self.service().read(message_id, 5).status, 'missing')


if __name__ == '__main__':
    unittest.main()
