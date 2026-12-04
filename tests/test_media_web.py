"""Media HTTP endpoints with a temp store, temp files and fake OCR."""
import io
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

from xunhub.config import Settings
from xunhub.media_api import create_media_router
from xunhub.media_service import MediaService
from xunhub.models import Attachment, IncomingEvent, MediaRef
from xunhub.store import Store

MD5 = '423a2b2ad581b1055136945a7475faec'


def jpeg():
    image = Image.new('RGB', (24, 12), 'white')
    output = io.BytesIO()
    image.save(output, format='JPEG')
    return output.getvalue()


class FakeOcr:
    def recognize(self, data):
        return '签到 19:30'

    def close(self):
        pass


class MediaWebTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.store = Store(root / 'xunhub.sqlite3')
        self.account = root / 'qq'
        self.ori = self.account / 'nt_qq' / 'nt_data' / 'Pic' / '2026-11' / 'Ori'
        self.ori.mkdir(parents=True)
        self.service = MediaService(self.store, Settings(), qq_account_dir=self.account,
                                    wechat_account_dir=None, ocr=FakeOcr(),
                                    media_tmp_root=root / 'tmp', evidence_root=root / 'evidence')
        app = FastAPI()
        app.include_router(create_media_router(self.service))
        self.client = TestClient(app, base_url='http://127.0.0.1:8767')
        self.message_id = self.add()

    def tearDown(self):
        self.tmp.cleanup()

    def add(self):
        event = IncomingEvent(platform='qq', source_id='qq:10001', source_name='虚构群',
                              message_id='nt:1', capture_method='qq_db', completeness='partial',
                              content='[图片]', original_timestamp=datetime.now(timezone.utc),
                              attachments=[Attachment(kind='image', name='图片', status='unparsed',
                                                      media=MediaRef(platform='qq', md5=MD5))])
        message_id, _ = self.store.save_event(event)
        return message_id

    def test_unknown_message_is_404(self):
        self.assertEqual(self.client.get('/api/messages/nope/media').status_code, 404)

    def test_media_list_and_image_bytes(self):
        (self.ori / f'{MD5}.jpg').write_bytes(jpeg())
        listing = self.client.get(f'/api/messages/{self.message_id}/media')
        self.assertEqual(listing.status_code, 200)
        self.assertEqual(listing.json()['media'][0]['index'], 0)
        response = self.client.get(f'/api/messages/{self.message_id}/media/0')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers['content-type'], 'image/jpeg')
        self.assertEqual(response.content, jpeg())

    def test_missing_file_is_409(self):
        response = self.client.get(f'/api/messages/{self.message_id}/media/0')
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()['status'], 'missing')

    def test_out_of_range_index_is_404_and_bad_index_is_rejected(self):
        self.assertEqual(self.client.get(f'/api/messages/{self.message_id}/media/9').status_code, 404)
        self.assertIn(self.client.get(f'/api/messages/{self.message_id}/media/..').status_code, (404, 422))

    def test_ocr_get_and_post(self):
        (self.ori / f'{MD5}.jpg').write_bytes(jpeg())
        before = self.client.get(f'/api/messages/{self.message_id}/media/0/ocr').json()
        self.assertEqual(before['status'], 'none')
        posted = self.client.post(f'/api/messages/{self.message_id}/media/0/ocr')
        self.assertEqual(posted.status_code, 200)
        self.assertEqual(posted.json()['status'], 'ready')
        self.assertEqual(posted.json()['text'], '签到 19:30')
        after = self.client.get(f'/api/messages/{self.message_id}/media/0/ocr').json()
        self.assertEqual(after['text'], '签到 19:30')


if __name__ == '__main__':
    unittest.main()
