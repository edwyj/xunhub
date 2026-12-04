"""Experimental, local OCR of an already allowlisted window.

This module never discovers windows or changes their focus/state. Windows.Media.Ocr
is officially supported for desktop apps with package identity; the PowerShell
5.1 bridge is an experimentally verified local path, not a portability promise.
"""
import ctypes
import hashlib
import io
import json
import math
import os
from pathlib import Path
import queue
import re
import subprocess
import sys
import threading

from PIL import Image, ImageStat


DEFAULT_CROP = (0.03, 0.17, 0.97, 0.79)
_CAPTURE_TIMEOUT = 5
_OCR_TIMEOUT = 15
_CJK_SPACE = re.compile(r'(?<=[\u3400-\u9fff]) +(?=[\u3400-\u9fff])')


def _hidden_process_options():
    return {'creationflags': subprocess.CREATE_NO_WINDOW} if os.name == 'nt' else {}


def _validated_crop(crop):
    try:
        values = tuple(float(value) for value in crop)
    except (TypeError, ValueError):
        raise ValueError('截图区域必须为四个规范化坐标') from None
    if (len(values) != 4 or not all(math.isfinite(value) for value in values)
            or not 0 <= values[0] < values[2] <= 1
            or not 0 <= values[1] < values[3] <= 1):
        raise ValueError('截图区域必须位于窗口内且具有正面积')
    return values


def _prepare_frame(image, crop):
    width, height = image.size
    left, top, right, bottom = _validated_crop(crop)
    box = (round(left * width), round(top * height), round(right * width), round(bottom * height))
    if box[2] - box[0] < 16 or box[3] - box[1] < 16:
        raise RuntimeError('截图区域过小，当前覆盖未知')
    result = image.crop(box).convert('RGB')
    sample = result.copy()
    sample.thumbnail((256, 256))
    try:
        if max(ImageStat.Stat(sample).stddev) < 3:
            result.close()
            raise RuntimeError('截图近乎纯色，当前覆盖未知')
    finally:
        sample.close()
    return result


def _normalize_text(text):
    return _CJK_SPACE.sub('', text.replace('\r\n', '\n').replace('\r', '\n')).strip()


def _window_visibility(hwnd):
    from ctypes import wintypes
    user = ctypes.WinDLL('user32', use_last_error=True)
    user.IsWindowVisible.argtypes = [wintypes.HWND]
    user.IsWindowVisible.restype = wintypes.BOOL
    user.IsIconic.argtypes = [wintypes.HWND]
    user.IsIconic.restype = wintypes.BOOL
    return bool(user.IsWindowVisible(hwnd)), bool(user.IsIconic(hwnd))


def _enable_dpi_awareness():
    """Opt this isolated capture process into physical-pixel window coordinates."""
    user = ctypes.WinDLL('user32', use_last_error=True)
    try:
        context = user.SetProcessDpiAwarenessContext
        context.argtypes = [ctypes.c_void_p]
        context.restype = ctypes.c_bool
        if context(ctypes.c_void_p(-4)):  # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2
            return
        # An embedding host may have set process awareness already. A thread-local
        # context still protects all coordinate calls in this capture subprocess.
        thread_context = user.SetThreadDpiAwarenessContext
        thread_context.argtypes = [ctypes.c_void_p]
        thread_context.restype = ctypes.c_void_p
        if thread_context(ctypes.c_void_p(-4)):
            return
    except AttributeError:
        pass
    try:
        shcore = ctypes.WinDLL('shcore', use_last_error=True)
        shcore.SetProcessDpiAwareness.argtypes = [ctypes.c_int]
        shcore.SetProcessDpiAwareness.restype = ctypes.c_long
        if shcore.SetProcessDpiAwareness(2) == 0:
            return
    except (AttributeError, OSError):
        pass
    try:
        user.SetProcessDPIAware.restype = ctypes.c_bool
        if user.SetProcessDPIAware():
            return
    except AttributeError:
        pass
    raise RuntimeError('截图进程无法确认像素坐标，当前覆盖未知')


def _print_window_image(hwnd):
    """Copy only hwnd with GDI resources released even when PrintWindow fails."""
    from ctypes import wintypes
    user = ctypes.WinDLL('user32', use_last_error=True)
    gdi = ctypes.WinDLL('gdi32', use_last_error=True)
    user.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user.GetWindowRect.restype = wintypes.BOOL
    user.GetWindowDC.argtypes = [wintypes.HWND]
    user.GetWindowDC.restype = wintypes.HDC
    user.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
    user.PrintWindow.argtypes = [wintypes.HWND, wintypes.HDC, wintypes.UINT]
    user.PrintWindow.restype = wintypes.BOOL
    gdi.CreateCompatibleDC.argtypes = [wintypes.HDC]
    gdi.CreateCompatibleDC.restype = wintypes.HDC
    gdi.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
    gdi.CreateCompatibleBitmap.restype = wintypes.HBITMAP
    gdi.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
    gdi.SelectObject.restype = wintypes.HGDIOBJ
    gdi.DeleteObject.argtypes = [wintypes.HGDIOBJ]
    gdi.DeleteDC.argtypes = [wintypes.HDC]

    class BitmapInfoHeader(ctypes.Structure):
        _fields_ = [('size', wintypes.DWORD), ('width', wintypes.LONG),
                    ('height', wintypes.LONG), ('planes', wintypes.WORD),
                    ('bit_count', wintypes.WORD), ('compression', wintypes.DWORD),
                    ('size_image', wintypes.DWORD), ('x_pixels_per_meter', wintypes.LONG),
                    ('y_pixels_per_meter', wintypes.LONG), ('colors_used', wintypes.DWORD),
                    ('colors_important', wintypes.DWORD)]

    class BitmapInfo(ctypes.Structure):
        _fields_ = [('header', BitmapInfoHeader), ('colors', wintypes.DWORD * 3)]

    gdi.GetDIBits.argtypes = [wintypes.HDC, wintypes.HBITMAP, wintypes.UINT,
                             wintypes.UINT, ctypes.c_void_p, ctypes.POINTER(BitmapInfo), wintypes.UINT]
    gdi.GetDIBits.restype = ctypes.c_int
    rectangle = wintypes.RECT()
    if not user.GetWindowRect(hwnd, ctypes.byref(rectangle)):
        raise RuntimeError('目标窗口尺寸不可读')
    width, height = rectangle.right - rectangle.left, rectangle.bottom - rectangle.top
    if width < 16 or height < 16 or width > 8192 or height > 8192 or width * height > 20000000:
        raise RuntimeError('目标窗口尺寸不适合截图')
    source = memory = bitmap = previous = None
    try:
        source = user.GetWindowDC(hwnd)
        if not source:
            raise RuntimeError('目标窗口截图不可用')
        memory = gdi.CreateCompatibleDC(source)
        bitmap = gdi.CreateCompatibleBitmap(source, width, height)
        if not memory or not bitmap:
            raise RuntimeError('目标窗口截图不可用')
        previous = gdi.SelectObject(memory, bitmap)
        if not previous or previous == ctypes.c_void_p(-1).value:
            raise RuntimeError('目标窗口截图不可用')
        if not user.PrintWindow(hwnd, memory, 2):
            raise RuntimeError('目标窗口未提供截图')
        # GetDIBits requires the bitmap to be deselected from the memory DC.
        gdi.SelectObject(memory, previous)
        previous = None
        info = BitmapInfo()
        info.header.size = ctypes.sizeof(BitmapInfoHeader)
        info.header.width, info.header.height = width, -height
        info.header.planes, info.header.bit_count = 1, 32
        pixels = ctypes.create_string_buffer(width * height * 4)
        if gdi.GetDIBits(memory, bitmap, 0, height, pixels, ctypes.byref(info), 0) != height:
            raise RuntimeError('目标窗口截图像素不可读')
        return Image.frombytes('RGB', (width, height), pixels.raw, 'raw', 'BGRX')
    finally:
        if memory and previous:
            gdi.SelectObject(memory, previous)
        if bitmap:
            gdi.DeleteObject(bitmap)
        if memory:
            gdi.DeleteDC(memory)
        if source:
            user.ReleaseDC(hwnd, source)


def _capture_native(hwnd):
    if os.name != 'nt':
        raise RuntimeError('窗口OCR需要Windows')
    _enable_dpi_awareness()
    visible, minimized = _window_visibility(hwnd)
    if not visible or minimized:
        raise RuntimeError('目标窗口不可见或已最小化，当前覆盖未知')
    image = _print_window_image(hwnd)
    visible, minimized = _window_visibility(hwnd)
    if not visible or minimized:
        image.close()
        raise RuntimeError('截图期间目标窗口状态改变，当前覆盖未知')
    return image


def _capture_window(window):
    """Bound synchronous PrintWindow inside a child that can be killed safely."""
    hwnd = int(window.handle)
    if hwnd <= 0:
        raise RuntimeError('目标窗口句柄无效')
    rectangle = window.rectangle()
    expected_size = (rectangle.width(), rectangle.height())
    try:
        result = subprocess.run([sys.executable, '-m', 'xunhub.window_ocr', '--capture', str(hwnd)],
                                cwd=Path(__file__).resolve().parent.parent,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                check=True, timeout=_CAPTURE_TIMEOUT, **_hidden_process_options())
        if len(result.stdout) > 32 * 1024 * 1024:
            raise RuntimeError('窗口截图超出大小限制')
        with Image.open(io.BytesIO(result.stdout)) as image:
            current = window.rectangle()
            if image.size != expected_size or (current.width(), current.height()) != expected_size:
                raise RuntimeError('截图尺寸与窗口校准不一致，当前覆盖未知')
            return image.convert('RGB')
    except subprocess.TimeoutExpired:
        raise TimeoutError('窗口截图超时，当前覆盖未知') from None
    except (subprocess.SubprocessError, OSError, ValueError):
        raise RuntimeError('窗口截图不可用，当前覆盖未知') from None


class _JsonLineWorker:
    """A private, serialized JSON-line worker with bounded reads and owned cleanup."""
    def __init__(self, command, timeout=15, *, cap=15, cwd=None):
        self.timeout = min(float(timeout), cap)
        self._lock = threading.Lock()
        self._responses = queue.Queue()
        self._closed = False
        self.process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=subprocess.DEVNULL, text=True, encoding='utf-8',
                                        errors='strict', bufsize=1, cwd=cwd,
                                        **_hidden_process_options())
        self._thread = threading.Thread(target=self._read_responses, daemon=True)
        self._thread.start()

    def _read_responses(self):
        try:
            while True:
                line = self.process.stdout.readline(262145)
                if not line or len(line) > 262144 or not line.endswith('\n'):
                    break
                self._responses.put(line)
        except (OSError, UnicodeError, ValueError):
            pass
        finally:
            self._responses.put(None)

    def request(self, payload):
        with self._lock:
            if self._closed:
                raise RuntimeError('OCR辅助进程已关闭')
            try:
                self.process.stdin.write(json.dumps(payload, ensure_ascii=False) + '\n')
                self.process.stdin.flush()
                response = self._responses.get(timeout=self.timeout)
                if response is None:
                    raise RuntimeError('OCR辅助进程不可用')
                data = json.loads(response)
                if not isinstance(data, dict):
                    raise ValueError('invalid response')
                return data
            except queue.Empty:
                self.close(force=True)
                raise TimeoutError('OCR识别超时，当前覆盖未知') from None
            except (OSError, ValueError, TypeError):
                self.close()
                raise RuntimeError('OCR辅助进程响应异常') from None

    def close(self, force=False):
        if self._closed:
            return
        self._closed = True
        if force and self.process.poll() is None:
            self.process.kill()
        try:
            self.process.stdin.close()
        except (OSError, ValueError):
            pass
        try:
            self.process.wait(timeout=0.3)
        except subprocess.TimeoutExpired:
            self.process.terminate()
            try:
                self.process.wait(timeout=0.5)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=1)
        self._thread.join(timeout=1)
        self.process.stdout.close()


class WindowsOCRReader:
    def __init__(self, data_dir, crop=None):
        self.crop = _validated_crop(DEFAULT_CROP if crop is None else crop)
        self.evidence_dir = Path(data_dir).resolve() / 'evidence'
        self._worker = None
        self._closed = False
        self._last = None

    def _start_worker(self):
        if os.name != 'nt':
            raise RuntimeError('Windows本地OCR在当前系统不可用')
        # Use the Windows PowerShell 5.1 executable, never pwsh / PowerShell 7.
        executable = Path(os.environ.get('WINDIR', 'C:/Windows')) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
        script = Path(__file__).with_name('windows_ocr.ps1')
        return _JsonLineWorker([str(executable), '-NoLogo', '-NoProfile', '-NonInteractive',
                                '-File', str(script),
                                '-EvidenceRoot', str(self.evidence_dir)], timeout=_OCR_TIMEOUT)

    def read(self, window):
        if self._closed:
            raise RuntimeError('OCR读取器已关闭')
        full = _capture_window(window)
        try:
            frame = _prepare_frame(full, self.crop)
        finally:
            full.close()
        try:
            output = io.BytesIO()
            frame.save(output, format='PNG')
            data = output.getvalue()
            width, height = frame.size
        finally:
            frame.close()
        identity = hashlib.sha256(data).hexdigest()
        if self._last and self._last['evidence_id'] == identity:
            return dict(self._last, frame_changed=False)
        self.evidence_dir.mkdir(parents=True, exist_ok=True)
        image_path = self.evidence_dir / (identity + '.png')
        if not image_path.exists() or hashlib.sha256(image_path.read_bytes()).hexdigest() != identity:
            temporary = image_path.with_suffix('.tmp')
            temporary.write_bytes(data)
            os.replace(temporary, image_path)
        try:
            if self._worker is None:
                self._worker = self._start_worker()
            result = self._worker.request({'path': str(image_path)})
            text = result.get('text')
            if 'error' in result or not isinstance(text, str) or len(text) > 100000:
                raise RuntimeError('OCR未返回可用文字，当前覆盖未知')
            text = _normalize_text(text)
            if not text:
                raise RuntimeError('截图未识别到文字，当前覆盖未知')
        except Exception:
            if self._worker is not None:
                self._worker.close()
                self._worker = None
            raise
        self._last = dict(text=text, evidence_id=identity, frame_changed=True,
                          width=width, height=height)
        return dict(self._last)

    def close(self):
        self._closed = True
        if self._worker is not None:
            self._worker.close()
            self._worker = None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        self.close()


if __name__ == '__main__':
    if len(sys.argv) != 3 or sys.argv[1] != '--capture':
        sys.exit(2)
    try:
        with _capture_native(int(sys.argv[2])) as capture:
            capture.save(sys.stdout.buffer, format='PNG')
    except Exception:
        sys.exit(1)
