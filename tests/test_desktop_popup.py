import os
import tempfile
import unittest


class PopupBoundsTests(unittest.TestCase):
    def bounds(self, area, **kwargs):
        try:
            from xunhub.desktop_popup import popup_bounds
        except ModuleNotFoundError:
            self.fail('WindowsPopupSink is not implemented')
        return popup_bounds(area, **kwargs)

    def test_primary_monitor_uses_work_area_instead_of_full_screen(self):
        self.assertEqual(self.bounds((0, 0, 1920, 1040)), (1484, 794, 1904, 1024))

    def test_monitor_left_of_primary_preserves_negative_coordinates(self):
        self.assertEqual(self.bounds((-1920, 0, 0, 1040)), (-436, 794, -16, 1024))

    def test_monitor_above_primary_preserves_negative_vertical_coordinates(self):
        self.assertEqual(self.bounds((0, -1440, 2560, 0)), (2124, -246, 2544, -16))

    def test_small_work_area_clamps_popup_inside_available_space(self):
        self.assertEqual(self.bounds((0, 0, 180, 120)), (16, 16, 164, 104))

    def test_invalid_work_area_is_reported_instead_of_showing_off_screen(self):
        with self.assertRaises(ValueError):
            self.bounds((10, 20, 0, 0))


@unittest.skipUnless(os.name == 'nt', 'Windows native controls required')
class HiddenPopupTests(unittest.TestCase):
    """Only create our own fictional hidden controls; never show a notification."""
    def setUp(self):
        try:
            from xunhub.desktop_popup import WindowsPopupSink
        except ModuleNotFoundError:
            self.fail('WindowsPopupSink is not implemented')
        import win32gui
        import win32con
        self.gui, self.con = win32gui, win32con
        self.activations = []
        class HiddenSink(WindowsPopupSink):
            def _show_popup(self, bounds):
                pass
        self.sink = HiddenSink(on_activate=lambda: self.activations.append('inbox'))
        self.sink._register_popup_class()

    def tearDown(self):
        if hasattr(self, 'sink'):
            self.sink.close()

    def build(self):
        return self.sink._build_popup('XunHub 纯虚构测试',
            '这是一条纯虚构提醒，不来自任何真实聊天。', (100, 100, 520, 330))

    def test_hidden_native_window_has_static_text_buttons_and_does_not_change_focus(self):
        before = self.gui.GetForegroundWindow()
        hwnd = self.build()
        children = []
        self.gui.EnumChildWindows(hwnd,
            lambda child, _: children.append((self.gui.GetClassName(child), self.gui.GetWindowText(child))), None)
        self.assertFalse(self.gui.IsWindowVisible(hwnd))
        self.assertEqual(self.gui.GetForegroundWindow(), before)
        self.assertTrue(self.gui.GetWindowLong(hwnd, self.con.GWL_EXSTYLE) & self.con.WS_EX_NOACTIVATE)
        self.assertIn(('Button', '打开 XunHub'), children)
        self.assertIn(('Button', '关闭'), children)
        self.assertIn(('Static', '这是一条纯虚构提醒，不来自任何真实聊天。'), children)

    def test_open_button_routes_callback_and_destroys_own_popup(self):
        hwnd = self.build()
        button = self.gui.GetDlgItem(hwnd, self.sink.OPEN_BUTTON)
        self.gui.SendMessage(hwnd, self.con.WM_COMMAND, self.sink.OPEN_BUTTON, button)
        self.assertEqual(self.activations, ['inbox'])
        self.assertFalse(self.gui.IsWindow(hwnd))
        self.assertEqual(self.sink.popup_hwnd, 0)

    def test_close_button_dismisses_without_activation(self):
        hwnd = self.build()
        button = self.gui.GetDlgItem(hwnd, self.sink.CLOSE_BUTTON)
        self.gui.SendMessage(hwnd, self.con.WM_COMMAND, self.sink.CLOSE_BUTTON, button)
        self.assertEqual(self.activations, [])
        self.assertFalse(self.gui.IsWindow(hwnd))

    def test_window_close_and_expiry_only_destroy_own_popup(self):
        hwnd = self.build()
        self.gui.SendMessage(hwnd, self.con.WM_CLOSE, 0, 0)
        self.assertFalse(self.gui.IsWindow(hwnd))
        hwnd = self.build()
        self.sink._popup_deadline = 100
        self.sink._expire_popup(99)
        self.assertTrue(self.gui.IsWindow(hwnd))
        self.sink._expire_popup(100)
        self.assertFalse(self.gui.IsWindow(hwnd))
        self.assertEqual(self.activations, [])

    def test_submit_uses_popup_without_requiring_or_sending_shell_balloon(self):
        self.sink.submit('XunHub 纯虚构测试', '仅创建自有隐藏窗口，不展示测试通知。')
        self.assertTrue(self.gui.IsWindow(self.sink.popup_hwnd))
        self.assertFalse(self.gui.IsWindowVisible(self.sink.popup_hwnd))
        self.assertGreater(self.sink._popup_deadline, 0)

    def test_submit_renders_at_monitor_dpi_and_restores_owning_thread(self):
        # An unaware host is the case in which Windows used to stretch the popup.
        from ctypes import WinDLL, c_void_p, wintypes

        from xunhub.desktop_popup import popup_bounds

        user = WinDLL('user32')
        try:
            set_context = user.SetThreadDpiAwarenessContext
            get_window_context = user.GetWindowDpiAwarenessContext
            get_thread_context = user.GetThreadDpiAwarenessContext
            awareness = user.GetAwarenessFromDpiAwarenessContext
            get_dpi = user.GetDpiForWindow
        except AttributeError:
            self.skipTest('Per-window DPI control is unavailable')
        set_context.argtypes, set_context.restype = [c_void_p], c_void_p
        get_window_context.argtypes, get_window_context.restype = [wintypes.HWND], c_void_p
        get_thread_context.argtypes, get_thread_context.restype = [], c_void_p
        awareness.argtypes, awareness.restype = [c_void_p], wintypes.INT
        get_dpi.argtypes, get_dpi.restype = [wintypes.HWND], wintypes.UINT

        previous = set_context(-1)
        self.assertIsNotNone(previous)
        try:
            self.sink.submit('XunHub 纯虚构测试', '仅验证清晰度，不展示测试通知。')
            hwnd = self.sink.popup_hwnd
            self.assertEqual(awareness(get_thread_context()), 0)
            self.assertEqual(awareness(get_window_context(hwnd)), 2)

            self.assertIsNotNone(set_context(-3))
            scale = get_dpi(hwnd) / 96
            expected = popup_bounds(self.sink._work_area(), width=round(420 * scale),
                                    height=round(230 * scale), margin=round(16 * scale))
            self.assertEqual(self.gui.GetWindowRect(hwnd), expected)
        finally:
            set_context(previous)

    def test_stop_destroys_popup_and_unregisters_its_class(self):
        hwnd = self.build()
        self.sink.close()
        self.assertFalse(self.gui.IsWindow(hwnd))
        self.assertFalse(self.sink._popup_registered)


class DefaultDesktopSinkTests(unittest.TestCase):
    def test_default_notifier_uses_popup_and_preserves_existing_channel_history(self):
        from xunhub.desktop_notify import CHANNEL, DesktopNotifier
        try:
            from xunhub.desktop_popup import WindowsPopupSink
        except ModuleNotFoundError:
            self.fail('WindowsPopupSink is not implemented')
        with tempfile.TemporaryDirectory() as directory:
            notifier = DesktopNotifier(directory)
            self.assertIsInstance(notifier.sink_factory(), WindowsPopupSink)
            self.assertEqual(CHANNEL, 'windows_tray')


if __name__ == '__main__':
    unittest.main()
