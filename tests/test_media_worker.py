"""Worker and config tests; no real OCR, files or clients."""
import time
import unittest
from types import SimpleNamespace

from pydantic import ValidationError

from xunhub.config import MediaSettings
from xunhub.media_worker import MediaOcrWorker


class FakeService:
    def __init__(self):
        self.calls = 0
        self.limits = []
        self.settings = SimpleNamespace(media=SimpleNamespace(batch_limit=20))

    def run_batch(self, limit=20):
        self.calls += 1
        self.limits.append(limit)
        return 0


def wait_for(predicate, timeout=2.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


class WorkerTests(unittest.TestCase):
    def test_worker_runs_batch_until_stopped(self):
        service = FakeService()
        worker = MediaOcrWorker(service, interval=0.02)
        worker.start()
        self.assertTrue(wait_for(lambda: service.calls >= 1))
        worker.stop()
        stopped_at = service.calls
        time.sleep(0.1)
        self.assertEqual(service.calls, stopped_at)

    def test_disabled_worker_never_runs(self):
        service = FakeService()
        worker = MediaOcrWorker(service, interval=0.02, enabled=False)
        worker.start()
        time.sleep(0.1)
        worker.stop()
        self.assertEqual(service.calls, 0)

    def test_run_once_survives_service_errors(self):
        class Broken(FakeService):
            def run_batch(self, limit=20):
                raise RuntimeError('fictional')
        worker = MediaOcrWorker(Broken(), interval=1.0)
        self.assertEqual(worker.run_once(), 0)


class SweepTests(unittest.TestCase):
    def test_stale_files_are_removed_and_fresh_files_kept(self):
        import os
        import tempfile
        from pathlib import Path
        from xunhub.media_service import sweep_media_roots
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            old = root / 'old.bin'
            new = root / 'new.bin'
            old.write_bytes(b'x')
            new.write_bytes(b'y')
            os.utime(old, (1, 1))
            removed = sweep_media_roots(root, now=10_000.0, max_age=600.0)
            self.assertEqual(removed, 1)
            self.assertFalse(old.exists())
            self.assertTrue(new.exists())


class ConfigTests(unittest.TestCase):
    def test_defaults(self):
        media = MediaSettings()
        self.assertTrue(media.enabled)
        self.assertTrue(media.auto_ocr)
        self.assertTrue(media.include_ocr_in_digest)
        self.assertEqual(media.batch_limit, 20)
        self.assertEqual(media.interval_seconds, 60)

    def test_bounds(self):
        with self.assertRaises(ValidationError):
            MediaSettings(batch_limit=101)
        with self.assertRaises(ValidationError):
            MediaSettings(interval_seconds=10)


if __name__ == '__main__':
    unittest.main()
