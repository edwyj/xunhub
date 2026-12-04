"""OCR in-memory images through the existing Windows OCR bridge.

Images are transcoded to PNG in a dedicated evidence directory under a
sha256 name (the script's contract), read once, and removed immediately.
Only line text is produced; this bridge has no word coordinates.
"""
import hashlib
import io
import os
from pathlib import Path

from PIL import Image, UnidentifiedImageError

from .window_ocr import _JsonLineWorker

_TEXT_LIMIT = 20000
_MARKER = '…（已截断）'
_MAX_EDGE = 4000
_MAX_SOURCE_EDGE = 20000


class OcrError(RuntimeError):
    """A safe, content-free OCR failure code."""

    def __init__(self, code):
        self.code = code
        super().__init__(code)


def _default_worker(evidence_root, timeout=15.0):
    executable = Path(os.environ.get('WINDIR', 'C:/Windows')) / (
        'System32/WindowsPowerShell/v1.0/powershell.exe')
    script = Path(__file__).with_name('windows_ocr.ps1')
    return _JsonLineWorker([str(executable), '-NoLogo', '-NoProfile', '-NonInteractive',
                            '-File', str(script), '-EvidenceRoot', str(evidence_root)],
                           timeout=timeout)


class ImageOcr:
    def __init__(self, evidence_root, *, worker_factory=None, timeout=15.0):
        self.root = Path(evidence_root)
        self._factory = worker_factory or (lambda root: _default_worker(root, timeout))
        self._worker = None
        self._closed = False

    def _clip(self, text):
        if len(text) <= _TEXT_LIMIT:
            return text
        return text[:_TEXT_LIMIT - len(_MARKER)] + _MARKER

    def _png(self, image_bytes):
        try:
            with Image.open(io.BytesIO(image_bytes)) as image:
                if image.width > _MAX_SOURCE_EDGE or image.height > _MAX_SOURCE_EDGE:
                    raise OcrError('ocr_unreadable')
                frame = image.convert('RGB')
                try:
                    if max(frame.size) > _MAX_EDGE:
                        frame.thumbnail((_MAX_EDGE, _MAX_EDGE))
                    output = io.BytesIO()
                    frame.save(output, format='PNG')
                    return output.getvalue()
                finally:
                    frame.close()
        except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError):
            raise OcrError('ocr_unreadable') from None

    def recognize(self, image_bytes):
        if self._closed:
            raise OcrError('ocr_closed')
        if not isinstance(image_bytes, (bytes, bytearray)) or not image_bytes:
            raise OcrError('ocr_unreadable')
        png = self._png(bytes(image_bytes))
        name = hashlib.sha256(png).hexdigest() + '.png'
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            path = self.root / name
            path.write_bytes(png)
        except OSError:
            raise OcrError('ocr_failed') from None
        try:
            if self._worker is None:
                try:
                    self._worker = self._factory(self.root)
                except Exception:
                    raise OcrError('ocr_unavailable') from None
            try:
                response = self._worker.request({'path': str(path)})
            except Exception:
                self._drop_worker()
                raise OcrError('ocr_failed') from None
            text = response.get('text') if isinstance(response, dict) else None
            if not isinstance(text, str):
                raise OcrError('ocr_failed')
            return self._clip(text)
        finally:
            try:
                path.unlink()
            except OSError:
                pass

    def _drop_worker(self):
        worker, self._worker = self._worker, None
        if worker is not None:
            try:
                worker.close(force=True)
            except Exception:
                pass

    def close(self):
        self._closed = True
        self._drop_worker()
