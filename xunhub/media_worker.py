"""A single background loop that OCRs newly arrived images in bounded batches."""
import threading
import time


class MediaOcrWorker:
    def __init__(self, service, *, interval=60.0, clock=time.monotonic, enabled=True):
        if not isinstance(interval, (int, float)) or isinstance(interval, bool) or not 0 < interval <= 600:
            raise ValueError('interval')
        self.service = service
        self.interval = float(interval)
        self.enabled = bool(enabled)
        self._clock = clock
        self._stop = threading.Event()
        self._thread = None
        self._guard = threading.Lock()

    def run_once(self):
        settings = getattr(self.service, 'settings', None)
        limit = getattr(getattr(settings, 'media', None), 'batch_limit', 20)
        try:
            return int(self.service.run_batch(limit))
        except Exception:
            return 0

    def _run(self):
        while not self._stop.wait(self.interval):
            self.run_once()

    def start(self):
        if not self.enabled:
            return
        with self._guard:
            if self._thread is not None:
                return
            self._stop.clear()
            self._thread = threading.Thread(target=self._run, name='media-ocr', daemon=True)
            self._thread.start()

    def stop(self):
        with self._guard:
            thread, self._thread = self._thread, None
        if thread is None:
            return
        self._stop.set()
        thread.join(timeout=2.0)
        ocr = getattr(self.service, 'ocr', None)
        if ocr is not None:
            try:
                ocr.close()
            except Exception:
                pass
        closer = getattr(self.service, 'close', None)
        if closer is not None:
            try:
                closer()
            except Exception:
                pass
