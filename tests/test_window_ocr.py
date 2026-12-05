import hashlib
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from PIL import Image, ImageDraw, ImageFont
from xunhub import window_ocr


class WindowOCRTests(unittest.TestCase):
    def setUp(self):
        self.ocr = window_ocr
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)

    @staticmethod
    def frame():
        image = Image.new('RGB', (200, 120), 'white')
        ImageDraw.Draw(image).rectangle((50, 30, 149, 89), fill='navy')
        ImageDraw.Draw(image).line((0, 0, 199, 119), fill='black', width=3)
        return image

    def test_crop_limits_evidence_to_requested_region(self):
        image = self.frame()
        cropped = self.ocr._prepare_frame(image, (0.1, 0.1, 0.9, 0.9))
        self.assertEqual(cropped.size, (160, 96))
        self.assertEqual(cropped.getpixel((50, 30)), image.getpixel((70, 42)))

    def test_invalid_crop_and_nearly_solid_frames_fail_closed(self):
        for crop in ((0, 0, 2, 1), (0.5, 0, 0.1, 1), (0, 0, float('nan'), 1)):
            with self.subTest(crop=crop), self.assertRaises(ValueError):
                self.ocr.WindowsOCRReader(self.directory.name, crop=crop)
        for color in ('black', 'white', (120, 121, 120)):
            with self.subTest(color=color), self.assertRaises(RuntimeError):
                self.ocr._prepare_frame(Image.new('RGB', (100, 100), color), (0, 0, 1, 1))

    def test_normalization_preserves_lines_and_digit_english_boundaries(self):
        result = self.ocr._normalize_text('学 校 通 知\r\n截止 19:30，A I 12 34，2026 年\n报名\t截 止')
        self.assertEqual(result, '学校通知\n截止 19:30，A I 12 34，2026 年\n报名\t截止')

    def test_reader_saves_hashed_png_reuses_unchanged_frame_and_closes(self):
        worker_code = "import sys,json\nfor line in sys.stdin:\n print(json.dumps({'text':'学 校 通 知\\n截止 19:30'},ensure_ascii=False),flush=True)"
        worker = self.ocr._JsonLineWorker([sys.executable, '-X', 'utf8', '-u', '-c', worker_code], timeout=2)
        self.addCleanup(worker.close)
        with patch.object(self.ocr, '_capture_window', side_effect=lambda window: self.frame()), \
                patch.object(self.ocr.WindowsOCRReader, '_start_worker', return_value=worker):
            with self.ocr.WindowsOCRReader(self.directory.name, crop=(0, 0, 1, 1)) as reader:
                first = reader.read(object())
                second = reader.read(object())
                self.assertTrue(first['frame_changed'])
                self.assertFalse(second['frame_changed'])
                self.assertEqual(first['text'], '学校通知\n截止 19:30')
                self.assertEqual((first['width'], first['height']), (200, 120))
                image_path = Path(self.directory.name) / 'evidence' / (first['evidence_id'] + '.png')
                self.assertEqual(hashlib.sha256(image_path.read_bytes()).hexdigest(), first['evidence_id'])
                with Image.open(image_path) as saved:
                    self.assertEqual(saved.size, (200, 120))
            self.assertIsNotNone(worker.process.poll())
            with self.assertRaises(RuntimeError):
                reader.read(object())

    def test_worker_timeout_kills_only_helper_and_reader_retries(self):
        slow = self.ocr._JsonLineWorker([sys.executable, '-u', '-c', 'import time;time.sleep(60)'], timeout=0.15)
        fast = self.ocr._JsonLineWorker([sys.executable, '-X', 'utf8', '-u', '-c', "import sys,json\nfor l in sys.stdin: print(json.dumps({'text':'通知'}),flush=True)"], timeout=2)
        self.addCleanup(slow.close)
        self.addCleanup(fast.close)
        with patch.object(self.ocr, '_capture_window', side_effect=lambda window: self.frame()), \
                patch.object(self.ocr.WindowsOCRReader, '_start_worker', side_effect=[slow, fast]):
            with self.ocr.WindowsOCRReader(self.directory.name, crop=(0, 0, 1, 1)) as reader:
                with self.assertRaises(TimeoutError):
                    reader.read(object())
                self.assertIsNotNone(slow.process.poll())
                self.assertEqual(reader.read(object())['text'], '通知')

    def test_malformed_or_failed_worker_response_is_not_a_success(self):
        for output in ('not-json', '{"text":22}', '{"error":"ocr_failed"}', '{"text":"   "}'):
            worker = self.ocr._JsonLineWorker([sys.executable, '-u', '-c', 'import sys;sys.stdin.readline();print(' + repr(output) + ',flush=True)'], timeout=2)
            self.addCleanup(worker.close)
            with self.subTest(output=output), patch.object(self.ocr, '_capture_window', return_value=self.frame()), \
                    patch.object(self.ocr.WindowsOCRReader, '_start_worker', return_value=worker):
                with self.ocr.WindowsOCRReader(self.directory.name, crop=(0, 0, 1, 1)) as reader:
                    with self.assertRaises(RuntimeError):
                        reader.read(object())
                self.assertIsNotNone(worker.process.poll())

    def test_capture_subprocess_timeout_is_bounded(self):
        class Window:
            handle = 123
            def rectangle(self):
                return SimpleNamespace(width=lambda: 300, height=lambda: 200)
        with patch.object(self.ocr.subprocess, 'run', side_effect=subprocess.TimeoutExpired('capture', 5)) as run:
            with self.assertRaises(TimeoutError):
                self.ocr._capture_window(Window())
        args, kwargs = run.call_args
        self.assertIn('--capture', args[0])
        self.assertEqual(args[0][-1], '123')
        self.assertLessEqual(kwargs['timeout'], 15)

    def test_capture_rejects_dpi_virtualized_size_instead_of_saving_partial_frame(self):
        class Window:
            handle = 123
            def rectangle(self):
                return SimpleNamespace(width=lambda: 300, height=lambda: 200)
        import io
        output = io.BytesIO()
        Image.new('RGB', (150, 100), 'white').save(output, format='PNG')
        result = subprocess.CompletedProcess([], 0, stdout=output.getvalue())
        with patch.object(self.ocr.subprocess, 'run', return_value=result):
            with self.assertRaises(RuntimeError):
                self.ocr._capture_window(Window())

    @unittest.skipUnless(os.name == 'nt', 'Windows DPI handling')
    def test_dpi_awareness_precedes_all_capture_coordinates(self):
        dpi_ready = []
        def visibility(hwnd):
            self.assertEqual(dpi_ready, [True])
            return True, False
        with patch.object(self.ocr, '_enable_dpi_awareness', create=True,
                          side_effect=lambda: dpi_ready.append(True)), \
                patch.object(self.ocr, '_window_visibility', side_effect=visibility), \
                patch.object(self.ocr, '_print_window_image', side_effect=lambda hwnd: self.frame()):
            with self.ocr._capture_native(123) as image:
                self.assertEqual(image.size, (200, 120))

    @unittest.skipUnless(os.name == 'nt', 'Windows native API')
    def test_native_capture_rejects_invisible_and_minimized_without_printing(self):
        with patch.object(self.ocr, '_enable_dpi_awareness', create=True), \
                patch.object(self.ocr, '_window_visibility', return_value=(True, True)), \
                patch.object(self.ocr, '_print_window_image') as capture:
            with self.assertRaises(RuntimeError):
                self.ocr._capture_native(123)
            capture.assert_not_called()
        with patch.object(self.ocr, '_enable_dpi_awareness', create=True), \
                patch.object(self.ocr, '_window_visibility', return_value=(False, False)), \
                patch.object(self.ocr, '_print_window_image') as capture:
            with self.assertRaises(RuntimeError):
                self.ocr._capture_native(123)
            capture.assert_not_called()

    @unittest.skipUnless(os.name == 'nt', 'Windows native OCR integration')
    def test_actual_winrt_recognizes_only_generated_fictional_image(self):
        font_path = Path(os.environ.get('WINDIR', 'C:/Windows')) / 'Fonts' / 'msyh.ttc'
        if not font_path.exists():
            self.skipTest('Chinese system test font unavailable')
        powershell = font_path.parent.parent / 'System32/WindowsPowerShell/v1.0/powershell.exe'
        probe = subprocess.run(
            [str(powershell), '-NoLogo', '-NoProfile', '-NonInteractive', '-Command',
             "$ErrorActionPreference = 'Stop'; "
             "$language = [Windows.Globalization.Language,Windows.Globalization,ContentType=WindowsRuntime]::new('zh-Hans-CN'); "
             "$ocr = [Windows.Media.Ocr.OcrEngine,Windows.Foundation,ContentType=WindowsRuntime]; "
             "[Console]::WriteLine($null -ne $ocr::TryCreateFromLanguage($language))"],
            capture_output=True, timeout=10,
        )
        self.assertEqual(probe.returncode, 0, probe.stderr)
        if probe.stdout.strip() == b'False':
            self.skipTest('WinRT zh-Hans-CN OCR recognizer unavailable')
        self.assertEqual(probe.stdout.strip(), b'True')
        image = Image.new('RGB', (900, 220), 'white')
        draw = ImageDraw.Draw(image)
        font = ImageFont.truetype(str(font_path), 48)
        draw.text((30, 20), '虚构测试通知', fill='black', font=font)
        draw.text((30, 100), '今晚19:30前完成签到', fill='black', font=font)
        with patch.object(self.ocr, '_capture_window', return_value=image):
            with self.ocr.WindowsOCRReader(self.directory.name, crop=(0, 0, 1, 1)) as reader:
                result = reader.read(object())
                self.assertIn('测试通知', result['text'])
                self.assertIn('签到', result['text'])
                # OCR may return a full-width colon or spaces around punctuation.
                self.assertIn('19', result['text'])
                self.assertIn('30', result['text'])


if __name__ == '__main__':
    unittest.main()
