"""OCR bridge tests with a fake worker; no PowerShell or real images."""
import hashlib
import io
import tempfile
import unittest
from pathlib import Path

from PIL import Image

from xunhub.media_ocr import ImageOcr, OcrError


class FakeWorker:
    def __init__(self, response):
        self.response = response
        self.requests = []
        self.closed = False

    def request(self, payload):
        self.requests.append(payload)
        if isinstance(self.response, Exception):
            raise self.response
        return self.response

    def close(self, force=False):
        self.closed = True


def jpeg_bytes():
    image = Image.new('RGB', (64, 32), 'white')
    output = io.BytesIO()
    image.save(output, format='JPEG')
    return output.getvalue()


class SizingWorker:
    def __init__(self):
        self.size = None
        self.closed = False

    def request(self, payload):
        with Image.open(payload['path']) as image:
            self.size = image.size
        return {'text': 'ok'}

    def close(self, force=False):
        self.closed = True


class ImageOcrTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_png_is_named_by_sha256_and_removed(self):
        worker = FakeWorker({'text': '签到 19:30'})
        ocr = ImageOcr(self.root, worker_factory=lambda root: worker)
        text = ocr.recognize(jpeg_bytes())
        self.assertEqual(text, '签到 19:30')
        request = worker.requests[0]
        name = Path(request['path']).name
        self.assertRegex(name, r'^[0-9a-f]{64}\.png$')
        self.assertFalse(Path(request['path']).exists())
        self.assertEqual(list(self.root.iterdir()), [])
        ocr.close()
        self.assertTrue(worker.closed)

    def test_long_text_is_clipped_and_marked(self):
        worker = FakeWorker({'text': '字' * 50000})
        ocr = ImageOcr(self.root, worker_factory=lambda root: worker)
        text = ocr.recognize(jpeg_bytes())
        self.assertLessEqual(len(text), 20000)
        self.assertTrue(text.endswith('…（已截断）'))

    def test_large_image_is_downscaled_before_transcode(self):
        worker = SizingWorker()
        ocr = ImageOcr(self.root, worker_factory=lambda root: worker)
        image = Image.new('RGB', (8000, 200), 'white')
        output = io.BytesIO()
        image.save(output, format='PNG')
        self.assertEqual(ocr.recognize(output.getvalue()), 'ok')
        self.assertLessEqual(max(worker.size), 4000)

    def test_absurd_dimensions_are_rejected(self):
        worker = SizingWorker()
        ocr = ImageOcr(self.root, worker_factory=lambda root: worker)
        image = Image.new('RGB', (10, 10), 'white')
        output = io.BytesIO()
        image.save(output, format='PNG')
        data = bytearray(output.getvalue())
        with self.assertRaises(OcrError) as raised:
            # patch the IHDR width to an absurd value without allocating pixels
            data[16:20] = (30000).to_bytes(4, 'big')
            ocr.recognize(bytes(data))
        self.assertEqual(raised.exception.code, 'ocr_unreadable')
        self.assertIsNone(worker.size)

    def test_worker_error_is_sanitized(self):
        worker = FakeWorker(RuntimeError('private-path-in-error'))
        ocr = ImageOcr(self.root, worker_factory=lambda root: worker)
        with self.assertRaises(OcrError) as raised:
            ocr.recognize(jpeg_bytes())
        self.assertNotIn('private', str(raised.exception))
        self.assertEqual(raised.exception.code, 'ocr_failed')
        self.assertEqual(list(self.root.iterdir()), [])

    def test_non_image_bytes_raise_ocr_error(self):
        worker = FakeWorker({'text': 'x'})
        ocr = ImageOcr(self.root, worker_factory=lambda root: worker)
        with self.assertRaises(OcrError) as raised:
            ocr.recognize(b'not an image')
        self.assertEqual(raised.exception.code, 'ocr_unreadable')
        self.assertEqual(worker.requests, [])

    def test_after_close_recognize_fails(self):
        worker = FakeWorker({'text': 'x'})
        ocr = ImageOcr(self.root, worker_factory=lambda root: worker)
        ocr.close()
        with self.assertRaises(OcrError):
            ocr.recognize(jpeg_bytes())


if __name__ == '__main__':
    unittest.main()
