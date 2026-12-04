"""A long-lived decryption helper child for WeChat image containers.

The web process never opens the client; this child holds the account-level
image key in memory so one user image view unlocks every locally downloaded
image until the client restarts. Keys are never written or logged.
"""
import sys
import threading
from pathlib import Path

from .window_ocr import _JsonLineWorker

_HELPER_TIMEOUT = 150.0


class MediaHelper:
    def __init__(self, account_dir, *, timeout=_HELPER_TIMEOUT, worker_factory=None):
        self.account_dir = Path(account_dir)
        self.timeout = timeout
        self._factory = worker_factory or self._spawn
        self._worker = None
        self._lock = threading.Lock()

    def _spawn(self, account):
        root = Path(__file__).resolve().parent.parent
        command = [sys.executable, '-m', 'xunhub.wechat_media', 'serve',
                   '--account-dir', str(self.account_dir)]
        return _JsonLineWorker(command, timeout=self.timeout, cap=self.timeout, cwd=root)

    def request(self, dat_path, out_path, *, force=False):
        payload = {'dat': str(dat_path), 'out': str(out_path)}
        if force:
            payload['force'] = True
        with self._lock:
            if self._worker is None:
                self._worker = self._factory(self.account_dir)
            try:
                result = self._worker.request(payload)
            except Exception:
                self._drop()
                raise
            if not isinstance(result, dict):
                self._drop()
                raise RuntimeError('helper_response_invalid')
            return result

    def names(self, md5s=None):
        """md5 -> {file_name, container} from the hardlink index (helper-cached)."""
        payload = {'action': 'names'}
        if md5s is not None:
            payload['md5s'] = list(md5s)
        with self._lock:
            if self._worker is None:
                self._worker = self._factory(self.account_dir)
            try:
                result = self._worker.request(payload)
            except Exception:
                self._drop()
                raise
            if not isinstance(result, dict) or result.get('status') != 'ok':
                return {}
            bindings = result.get('bindings')
            return bindings if isinstance(bindings, dict) else {}

    def _drop(self):
        worker, self._worker = self._worker, None
        if worker is not None:
            try:
                worker.close(force=True)
            except Exception:
                pass

    def close(self):
        with self._lock:
            self._drop()
