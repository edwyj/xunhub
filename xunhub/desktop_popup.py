"""Own visible desktop reminders without relying on Windows shell balloons.

The floating window is nonmodal and never requests foreground activation.
Only its buttons, a close message, expiry, and owning sink can dismiss it.
No action in this module acknowledges or completes a reminder.

Native behavior: https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-setwindowpos
"""
import ctypes
import os
import time
import uuid
from contextlib import contextmanager
from ctypes import Structure, wintypes

from .desktop_notify import WindowsTraySink, _bounded_text


_LIGHT = dict(paper=0xFAFAFA, ink=0x22262B, muted=0x5B6169, line=0xDFE2E5,
              action=0x354B5E, action_pressed=0x283C4D, on_action=0xFFFFFF)
_DARK = dict(paper=0x17181B, ink=0xF0F0F2, muted=0xB0B1B9, line=0x34363D,
             action=0xD1D9E2, action_pressed=0xB5C0CC, on_action=0x171C24)
_CONTEXT_NOTE = '请在 XunHub 核对原文，提交提醒不代表已知晓。'
_BASE_DPI = 96


@contextmanager
def _popup_dpi_context():
    """Use physical pixels for this popup without changing the tray or process."""
    try:
        set_context = ctypes.WinDLL('user32').SetThreadDpiAwarenessContext
    except AttributeError:
        yield
        return
    set_context.argtypes = [ctypes.c_void_p]
    set_context.restype = ctypes.c_void_p
    previous = set_context(-4) or set_context(-3)  # per-monitor V2, then V1
    try:
        yield
    finally:
        if previous:
            set_context(previous)


def _window_dpi(hwnd):
    try:
        get_dpi = ctypes.WinDLL('user32').GetDpiForWindow
    except AttributeError:
        return 0
    get_dpi.argtypes = [wintypes.HWND]
    get_dpi.restype = wintypes.UINT
    return get_dpi(hwnd)


class _DrawItem(Structure):
    _fields_ = [('type', wintypes.UINT), ('control_id', wintypes.UINT),
                ('item_id', wintypes.UINT), ('action', wintypes.UINT), ('state', wintypes.UINT),
                ('window', wintypes.HWND), ('dc', wintypes.HDC), ('rect', wintypes.RECT),
                ('data', wintypes.LPARAM)]


def _notice_text(title, body):
    headline = _bounded_text(title, 120).removeprefix('XunHub · ')
    body = _bounded_text(body, 500)
    first, separator, rest = body.partition('\n')
    # Notifications produced by DesktopNotifier carry a platform and source on their first line.
    if separator and first.startswith(('微信 · ', 'QQ · ', '钉钉 · ', '手动 · ', '消息 · ')):
        return headline, first, rest.removesuffix('\n' + _CONTEXT_NOTE).strip()
    return headline, '', body


def _light_theme():
    import winreg
    try:
        path = r'Software\Microsoft\Windows\CurrentVersion\Themes\Personalize'
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path) as key:
            return winreg.QueryValueEx(key, 'AppsUseLightTheme')[0] != 0
    except OSError:
        return True


def popup_bounds(work_area, width=420, height=230, margin=16):
    """Return an outer LTRB rectangle inside the chosen monitor work area."""
    left, top, right, bottom = work_area
    if right <= left or bottom <= top:
        raise ValueError('The monitor work area is empty')
    gap = max(0, min(margin, (right - left - 1) // 2, (bottom - top - 1) // 2))
    width = max(1, min(width, right - left - 2 * gap))
    height = max(1, min(height, bottom - top - 2 * gap))
    return right - gap - width, bottom - gap - height, right - gap, bottom - gap


class WindowsPopupSink(WindowsTraySink):
    """Keep the tray as an entry point; ``submit`` only shows our own window."""
    OPEN_BUTTON = 1001
    CLOSE_BUTTON = 1002

    def __init__(self, on_activate=None, *, on_exit=None, tray_actions=None):
        super().__init__(on_activate, on_exit=on_exit, tray_actions=tray_actions)
        self._popup_class_name = 'XunHub.DesktopPopup.' + uuid.uuid4().hex
        self._popup_registered = False
        self.popup_hwnd = 0
        self._popup_deadline = 0
        self._fonts = {}
        self._brushes = {}
        self._muted_labels = set()
        self._colors = {}
        self._divider_y = None

    def open(self):
        super().open()
        self._register_popup_class()

    def _register_popup_class(self):
        if self._popup_registered:
            return
        if os.name != 'nt':
            raise OSError('Windows desktop controls are unavailable')
        import win32api
        import win32con
        import win32gui
        self.gui, self.con, self.api = win32gui, win32con, win32api
        self._instance = win32api.GetModuleHandle(None)
        cls = win32gui.WNDCLASS()
        cls.hInstance = self._instance
        cls.lpszClassName = self._popup_class_name
        cls.hCursor = win32gui.LoadCursor(0, win32con.IDC_ARROW)
        cls.lpfnWndProc = self._popup_proc
        win32gui.RegisterClass(cls)
        self._popup_registered = True

    def _popup_proc(self, hwnd, message, wparam, lparam):
        if message == self.con.WM_MOUSEACTIVATE:
            return self.con.MA_NOACTIVATE
        if message == self.con.WM_ERASEBKGND and self._brushes:
            self._paint_card(hwnd, wparam)
            return 1
        if message == self.con.WM_CTLCOLORSTATIC and self._brushes:
            self.gui.SetBkMode(wparam, self.con.TRANSPARENT)
            self.gui.SetTextColor(wparam, self._colors['muted' if lparam in self._muted_labels else 'ink'])
            return self._brushes['paper']
        if message == self.con.WM_DRAWITEM and wparam in (self.OPEN_BUTTON, self.CLOSE_BUTTON) and lparam:
            self._paint_button(_DrawItem.from_address(lparam))
            return 1
        if message == self.con.WM_COMMAND and (wparam >> 16) == self.con.BN_CLICKED:
            command = wparam & 0xffff
            if command == self.OPEN_BUTTON:
                try:
                    if self.on_activate is not None:
                        self.on_activate()
                except Exception:
                    pass
                self._dismiss_popup()
                return 0
            if command == self.CLOSE_BUTTON:
                self._dismiss_popup()
                return 0
        if message == self.con.WM_CLOSE:
            self._dismiss_popup()
            return 0
        if message == self.con.WM_DESTROY:
            if self.popup_hwnd == hwnd:
                self.popup_hwnd = 0
                self._popup_deadline = 0
            return 0
        return self.gui.DefWindowProc(hwnd, message, wparam, lparam)

    def _paint_card(self, hwnd, dc):
        rect = self.gui.GetClientRect(hwnd)
        self.gui.FillRect(dc, rect, self._brushes['paper'])
        self.gui.FrameRect(dc, rect, self._brushes['line'])
        if self._divider_y is not None:
            left, top, right, bottom = rect
            y = self._divider_y
            self.gui.FillRect(dc, (left + 1, y, right - 1, y + 1), self._brushes['line'])

    def _paint_button(self, item):
        gui, con, dc = self.gui, self.con, item.dc
        bounds = item.rect.left, item.rect.top, item.rect.right, item.rect.bottom
        primary = item.control_id == self.OPEN_BUTTON
        pressed = bool(item.state & con.ODS_SELECTED)
        background = ('action_pressed' if pressed else 'action') if primary else ('line' if pressed else 'paper')
        gui.FillRect(dc, bounds, self._brushes['paper'])
        brush = gui.SelectObject(dc, self._brushes[background])
        pen = gui.SelectObject(dc, gui.GetStockObject(con.NULL_PEN))
        try:
            gui.RoundRect(dc, *bounds, 10, 10)
        finally:
            gui.SelectObject(dc, pen)
            gui.SelectObject(dc, brush)
        font = gui.SelectObject(dc, self._fonts['button'])
        try:
            gui.SetBkMode(dc, con.TRANSPARENT)
            gui.SetTextColor(dc, self._colors['on_action' if primary else 'muted'])
            gui.DrawText(dc, gui.GetWindowText(item.window), -1, bounds,
                         con.DT_SINGLELINE | con.DT_CENTER | con.DT_VCENTER | con.DT_NOPREFIX)
            if item.state & con.ODS_FOCUS:
                gui.DrawFocusRect(dc, (bounds[0] + 2, bounds[1] + 2, bounds[2] - 2, bounds[3] - 2))
        finally:
            gui.SelectObject(dc, font)

    def _message_font(self):
        return self.gui.SystemParametersInfo(self.con.SPI_GETNONCLIENTMETRICS)['lfMessageFont']

    def _setup_appearance(self, message_font, scale):
        for name, rgb in (_LIGHT if _light_theme() else _DARK).items():
            self._colors[name] = self.api.RGB(rgb >> 16, (rgb >> 8) & 255, rgb & 255)
        for name in ('paper', 'line', 'action', 'action_pressed'):
            self._brushes[name] = self.gui.CreateSolidBrush(self._colors[name])
        message_font.lfQuality = self.con.ANTIALIASED_QUALITY
        for name, height, weight in (('brand', 12, 600), ('title', 20, 600), ('body', 14, 400), ('button', 13, 600)):
            message_font.lfHeight = -round(height * scale)
            message_font.lfWeight = weight
            self._fonts[name] = self.gui.CreateFontIndirect(message_font)

    def _measure(self, text, width, font):
        if not text:
            return 0
        gui, con = self.gui, self.con
        dc = gui.GetDC(self.popup_hwnd)
        previous = gui.SelectObject(dc, self._fonts[font])
        try:
            height, _ = gui.DrawText(dc, text, -1, (0, 0, width, 0),
                                     con.DT_CALCRECT | con.DT_WORDBREAK | con.DT_NOPREFIX)
            return height
        finally:
            gui.SelectObject(dc, previous)
            gui.ReleaseDC(self.popup_hwnd, dc)

    def _fit(self, text, width, height, font):
        if self._measure(text, width, font) <= height:
            return text
        lower, upper = 0, len(text)
        while upper - lower > 1:
            mid = (lower + upper) // 2
            if self._measure(text[:mid].rstrip() + '…', width, font) <= height:
                lower = mid
            else:
                upper = mid
        return text[:lower].rstrip() + '…' if lower else ''

    def _text_control(self, text, bounds, font, *, muted=False, single=False):
        if not text or bounds[2] < 1 or bounds[3] < 1:
            return
        gui, con = self.gui, self.con
        text_style = (con.SS_LEFTNOWORDWRAP | con.SS_ENDELLIPSIS) if single else con.SS_LEFT
        control = gui.CreateWindow('STATIC', text, con.WS_CHILD | con.WS_VISIBLE | con.SS_NOPREFIX | text_style,
                                   *bounds, self.popup_hwnd, 0, self._instance, None)
        if muted:
            self._muted_labels.add(control)
        gui.SendMessage(control, con.WM_SETFONT, self._fonts[font], False)

    def _build_popup(self, title, body, bounds=None):
        """Construct all controls while hidden, then return the owned HWND."""
        self._register_popup_class()
        self._dismiss_popup()
        gui, con = self.gui, self.con
        work_area = None
        if bounds is None:
            work_area = self._work_area()
            left, top = work_area[:2]
            # Create on the target monitor first so GetDpiForWindow can give
            # its actual DPI before laying out any child controls or fonts.
            bounds = (left, top, left + 1, top + 1)
        left, top, right, bottom = bounds
        message_font = self._message_font()
        extended = con.WS_EX_TOPMOST | con.WS_EX_TOOLWINDOW | con.WS_EX_NOACTIVATE
        self.popup_hwnd = gui.CreateWindowEx(extended, self._popup_class_name,
            'XunHub · 重要事项提醒', con.WS_POPUP | con.WS_CLIPCHILDREN,
            left, top, right - left, bottom - top, 0, 0, self._instance, None)
        hwnd = self.popup_hwnd
        dpi = _window_dpi(hwnd)
        scale = max(.75, dpi / _BASE_DPI if dpi else abs(message_font.lfHeight) / 12)
        if work_area is not None:
            left, top, right, bottom = popup_bounds(work_area, width=round(420 * scale),
                                                    height=round(230 * scale), margin=round(16 * scale))
            gui.SetWindowPos(hwnd, 0, left, top, right - left, bottom - top, con.SWP_NOACTIVATE | con.SWP_NOZORDER)
        _, _, width, height = gui.GetClientRect(hwnd)
        scale = min(scale, max(.6, min(width / 336, height / 198)))
        self._setup_appearance(message_font, scale)
        pad = min(round(18 * scale), width // 10, height // 10)
        content_width = width - 2 * pad
        action_height = max(1, min(round(33 * scale), height // 4))
        action_y = height - pad - action_height
        close_width = max(1, min(round(50 * scale), content_width // 3))
        open_width = min(round(114 * scale), content_width)
        head_height = min(round(24 * scale), max(1, (action_y - pad) // 3))
        gap = min(round(8 * scale), height // 22)
        self._divider_y = action_y - gap if action_y > pad + head_height + gap else None
        title_y = pad + head_height + gap
        text_end = max(title_y, action_y - 2 * gap)
        headline, source, summary = _notice_text(title, body)
        title_height = min(self._measure(headline, content_width, 'title'), round(55 * scale), text_end - title_y)
        title = self._fit(headline, content_width, title_height, 'title')
        self._text_control('XunHub', (pad, pad, content_width - close_width, head_height), 'brand', muted=True, single=True)
        self._text_control(title, (pad, title_y, content_width, title_height), 'title')
        body_y = title_y + title_height + gap
        if source and text_end - body_y >= round(20 * scale):
            source_height = round(19 * scale)
            self._text_control(source, (pad, body_y, content_width, source_height), 'brand', muted=True, single=True)
            body_y += source_height + min(3, gap)
        body_height = max(0, text_end - body_y)
        text = self._fit(summary, content_width, body_height, 'body')
        self._text_control(text, (pad, body_y, content_width, body_height), 'body')
        style = con.WS_CHILD | con.WS_VISIBLE | con.WS_TABSTOP | con.BS_OWNERDRAW
        gui.CreateWindow('BUTTON', '关闭', style, width - pad - close_width, pad, close_width,
                         head_height, hwnd, self.CLOSE_BUTTON, self._instance, None)
        gui.CreateWindow('BUTTON', '打开 XunHub', style, width - pad - open_width, action_y, open_width,
                         action_height, hwnd, self.OPEN_BUTTON, self._instance, None)
        return hwnd

    def _work_area(self):
        foreground = self.gui.GetForegroundWindow()
        monitor = self.api.MonitorFromWindow(foreground, self.con.MONITOR_DEFAULTTONEAREST)
        return self.api.GetMonitorInfo(monitor)['Work']

    def _show_popup(self, bounds):
        left, top, right, bottom = bounds
        self.gui.SetWindowPos(self.popup_hwnd, self.con.HWND_TOPMOST,
            left, top, right - left, bottom - top,
            self.con.SWP_NOACTIVATE | self.con.SWP_SHOWWINDOW)

    def submit(self, title, body):
        with _popup_dpi_context():
            try:
                hwnd = self._build_popup(title, body)
                self._popup_deadline = time.monotonic() + 30
                self._show_popup(self.gui.GetWindowRect(hwnd))
            except Exception:
                self._dismiss_popup()
                raise

    def _dismiss_popup(self):
        hwnd, self.popup_hwnd = self.popup_hwnd, 0
        self._popup_deadline = 0
        if hwnd and self.gui.IsWindow(hwnd):
            self.gui.DestroyWindow(hwnd)
        for handle in (*self._fonts.values(), *self._brushes.values()):
            self.gui.DeleteObject(handle)
        self._fonts.clear()
        self._brushes.clear()
        self._muted_labels.clear()
        self._divider_y = None

    def _expire_popup(self, now):
        if self.popup_hwnd and self._popup_deadline and now >= self._popup_deadline:
            self._dismiss_popup()

    def pump(self):
        super().pump()
        self._expire_popup(time.monotonic())

    def close(self):
        try:
            self._dismiss_popup()
            if self._popup_registered:
                self.gui.UnregisterClass(self._popup_class_name, self._instance)
                self._popup_registered = False
        finally:
            super().close()
