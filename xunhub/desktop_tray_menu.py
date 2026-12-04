"""Measure and paint XunHub's native tray-menu rows in physical pixels."""
import ctypes
from ctypes import Structure, wintypes

from .desktop_popup import _DrawItem, _light_theme, _window_dpi


_LIGHT = dict(paper=0xFAF9FA, selected=0xEFEBEF, ink=0x27242A, muted=0x6D6770,
              line=0xE0DCE2, check=0x78335A)
_DARK = dict(paper=0x222125, selected=0x343238, ink=0xF3F0F3, muted=0xA5A0AA,
             line=0x403D45, check=0xF0B5D7)


class _HighContrast(Structure):
    _fields_ = [('size', wintypes.UINT), ('flags', wintypes.DWORD), ('scheme', wintypes.LPWSTR)]


class _AccessibleMenuItem(Structure):
    # MSAAMENUINFO keeps owner-drawn menu names available to assistive software.
    _fields_ = [('signature', wintypes.DWORD), ('length', wintypes.DWORD), ('text', wintypes.LPWSTR)]


class _MeasureItem(Structure):
    _fields_ = [('type', wintypes.UINT), ('control_id', wintypes.UINT), ('item_id', wintypes.UINT),
                ('width', wintypes.UINT), ('height', wintypes.UINT), ('data', ctypes.c_size_t)]


def _high_contrast():
    info = _HighContrast()
    info.size = ctypes.sizeof(info)
    query = ctypes.WinDLL('user32').SystemParametersInfoW
    query.argtypes = [wintypes.UINT, wintypes.UINT, ctypes.c_void_p, wintypes.UINT]
    query.restype = wintypes.BOOL
    return not query(0x0042, info.size, ctypes.byref(info), 0) or bool(info.flags & 1)


def create_tray_menu_style(gui, con, hwnd, x, y, labels):
    """Move the invisible owner to the menu's monitor before measuring its font."""
    gui.SetWindowPos(hwnd, 0, x, y, 0, 0, con.SWP_NOSIZE | con.SWP_NOZORDER | con.SWP_NOACTIVATE)
    dpi = _window_dpi(hwnd)
    if not dpi or _high_contrast():
        return None
    return TrayMenuStyle(gui, con, hwnd, dpi, labels, light=_light_theme())


class TrayMenuStyle:
    """Own the font and brushes for exactly one opened popup menu."""
    def __init__(self, gui, con, hwnd, dpi, labels, *, light):
        self.gui, self.con = gui, con
        self.labels = labels
        self.items = {}
        for index, label in enumerate(labels, 1):
            name = label or ''
            info = _AccessibleMenuItem(0xAA0DF00D, len(name.encode('utf-16-le')) // 2, name)
            self.items[ctypes.addressof(info)] = (index, info)
        self.dpi = dpi
        self.font = self.check_pen = 0
        self.brushes = {}
        palette = _LIGHT if light else _DARK
        self.colors = {name: (rgb >> 16) | (rgb & 0x00FF00) | ((rgb & 255) << 16)
                       for name, rgb in palette.items()}
        try:
            font = gui.SystemParametersInfo(con.SPI_GETNONCLIENTMETRICS)['lfMenuFont']
            font.lfHeight = -self._px(14)
            font.lfQuality = con.ANTIALIASED_QUALITY
            self.font = gui.CreateFontIndirect(font)
            for name in ('paper', 'selected', 'line'):
                self.brushes[name] = gui.CreateSolidBrush(self.colors[name])
            self.check_pen = gui.CreatePen(con.PS_SOLID, max(1, self._px(1.5)), self.colors['check'])
            dc = gui.GetDC(hwnd)
            try:
                previous = gui.SelectObject(dc, self.font)
                try:
                    sizes = [gui.DrawText(dc, label, -1, (0, 0, 0, 0),
                             con.DT_CALCRECT | con.DT_SINGLELINE | con.DT_NOPREFIX)
                             for label in labels if label is not None]
                finally:
                    gui.SelectObject(dc, previous)
            finally:
                gui.ReleaseDC(hwnd, dc)
            self.width = max(self._px(164), max((bounds[2] for _, bounds in sizes), default=0) + self._px(60))
            self.height = max(self._px(34), max((height for height, _ in sizes), default=0) + self._px(12))
        except Exception:
            self.close()
            raise

    def _px(self, amount):
        return round(self.dpi * amount / 96)

    def apply(self, menu):
        from win32gui_struct import PackMENUINFO, PackMENUITEMINFO

        con, gui = self.con, self.gui
        gui.SetMenuInfo(menu, PackMENUINFO(dwStyle=con.MNS_NOCHECK, hbrBack=int(self.brushes['paper'])))
        for address, (index, _) in self.items.items():
            kind = con.MFT_OWNERDRAW | (con.MFT_SEPARATOR if self.labels[index - 1] is None else 0)
            item, _ = PackMENUITEMINFO(fType=kind, dwItemData=address)
            gui.SetMenuItemInfo(menu, index - 1, True, item)

    def measure(self, index):
        return self.width, self._px(10) if self.labels[index - 1] is None else self.height

    def handle_message(self, message, lparam):
        if not lparam or message not in (self.con.WM_MEASUREITEM, self.con.WM_DRAWITEM):
            return False
        measuring = message == self.con.WM_MEASUREITEM
        item = (_MeasureItem if measuring else _DrawItem).from_address(lparam)
        if item.type != self.con.ODT_MENU or item.data not in self.items:
            return False
        index, _ = self.items[item.data]
        if measuring:
            item.width, item.height = self.measure(index)
        else:
            self._paint(item, self.labels[index - 1])
        return True

    def _paint(self, item, label):
        gui, con, dc = self.gui, self.con, item.dc
        left, top, right, bottom = item.rect.left, item.rect.top, item.rect.right, item.rect.bottom
        gui.FillRect(dc, (left, top, right, bottom), self.brushes['paper'])
        mid = (top + bottom) // 2
        if label is None:
            inset = self._px(12)
            gui.FillRect(dc, (left + inset, mid, right - inset, mid + max(1, self._px(1))), self.brushes['line'])
            return

        disabled = bool(item.state & (con.ODS_GRAYED | con.ODS_DISABLED))
        state = gui.SaveDC(dc)
        try:
            if item.state & con.ODS_SELECTED and not disabled:
                x, y, radius = self._px(5), self._px(2), self._px(8)
                gui.SelectObject(dc, self.brushes['selected'])
                gui.SelectObject(dc, gui.GetStockObject(con.NULL_PEN))
                gui.RoundRect(dc, left + x, top + y, right - x, bottom - y, radius, radius)
            if item.state & con.ODS_CHECKED:
                gui.SelectObject(dc, self.check_pen)
                gui.Polyline(dc, ((left + self._px(13), mid),
                                 (left + self._px(16), mid + self._px(3)),
                                 (left + self._px(22), mid - self._px(4))))
            gui.SelectObject(dc, self.font)
            gui.SetBkMode(dc, con.TRANSPARENT)
            gui.SetTextColor(dc, self.colors['muted' if disabled else 'ink'])
            gui.DrawText(dc, label, -1, (left + self._px(32), top, right - self._px(16), bottom),
                         con.DT_SINGLELINE | con.DT_VCENTER | con.DT_NOPREFIX | con.DT_END_ELLIPSIS)
        finally:
            gui.RestoreDC(dc, state)

    def close(self):
        for handle in (self.font, self.check_pen, *self.brushes.values()):
            if handle:
                self.gui.DeleteObject(handle)
