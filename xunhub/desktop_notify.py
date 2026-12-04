"""Persistent, local Windows desktop submissions independent of browser tabs.

An OS submission is not proof that the user saw a notification. Neither a
submission nor a click changes an item's acknowledged/completed state. A
durable attempt whose result was lost on crash is not automatically replayed.

Native contracts: https://learn.microsoft.com/en-us/windows/win32/api/shellapi/ns-shellapi-notifyicondataw
Pywin32 tuple: https://github.com/mhammond/pywin32/blob/main/win32/src/win32gui.i
"""
import json
import os
import sqlite3
import threading
import time
import uuid
from collections.abc import Callable
from concurrent.futures import Future
from contextlib import closing, nullcontext
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .store import Store
from .monitoring import wechat_group_accounts
from .message_display import presentation_candidate
from .wechat_display import stored_sender_prefix
from .notice_duplicates import REPOST_SECONDS, duplicate_notice_key, same_repost_window


# Historical internal channel name retained across balloon -> owned popup
# migration, so already submitted reminders are never replayed automatically.
CHANNEL = 'windows_tray'
_PREFERENCE_SCHEMA = '''CREATE TABLE IF NOT EXISTS desktop_notification_preferences (
    channel TEXT PRIMARY KEY, enabled INTEGER NOT NULL CHECK(enabled IN (0,1)),
    updated_at TEXT NOT NULL)'''


def _utc_now():
    return datetime.now(timezone.utc)


def get_desktop_enabled(data_dir):
    """Return the local preference; an untouched directory defaults to enabled."""
    path = Path(data_dir) / 'xunhub.sqlite3'
    if not path.exists():
        return True
    with closing(sqlite3.connect(path, timeout=2)) as db:
        exists = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='desktop_notification_preferences'").fetchone()
        if not exists:
            return True
        row = db.execute('SELECT enabled FROM desktop_notification_preferences WHERE channel=?', (CHANNEL,)).fetchone()
    return row is None or bool(row[0])


def set_desktop_enabled(data_dir, enabled):
    """Save a preference without cancelling or acknowledging any reminder."""
    if not isinstance(enabled, bool):
        raise ValueError('enabled must be a bool')
    path = Path(data_dir) / 'xunhub.sqlite3'
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, timeout=2)) as db:
        with db:
            db.execute(_PREFERENCE_SCHEMA)
            db.execute('''INSERT INTO desktop_notification_preferences VALUES(?,?,?)
                ON CONFLICT(channel) DO UPDATE SET enabled=excluded.enabled,updated_at=excluded.updated_at''',
                (CHANNEL, int(enabled), _utc_now().isoformat()))


def _bounded_text(value, units):
    clean = ''.join(char for char in str(value) if char >= ' ' or char == '\n')
    return clean.encode('utf-16-le', errors='replace')[:units * 2].decode('utf-16-le', errors='ignore')


@dataclass(frozen=True)
class TrayAction:
    label: str
    activate: Callable[[], str | None] | None
    checked: bool | None = None


def _default_desktop_sink(on_activate, on_exit, tray_actions):
    from .desktop_popup import WindowsPopupSink
    return WindowsPopupSink(on_activate, on_exit=on_exit, tray_actions=tray_actions)


def _system_light_theme():
    """Return whether Windows taskbar/tray uses light mode; defaults to dark."""
    if os.name != 'nt':
        return False
    import winreg
    try:
        path = r'Software\Microsoft\Windows\CurrentVersion\Themes\Personalize'
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path) as key:
            return winreg.QueryValueEx(key, 'SystemUsesLightTheme')[0] != 0
    except OSError:
        return False


class WindowsTraySink:
    """All methods run in the notifier's owning thread, never the UI thread."""
    OPEN_COMMAND = 1
    EXIT_COMMAND = 2
    FIRST_ACTION_COMMAND = 10

    def __init__(self, on_activate=None, *, on_exit=None, tray_actions=None):
        self.on_activate = on_activate
        self.on_exit = on_exit
        self.tray_actions = tray_actions
        self._pending_action = None
        self._menu_appearance = None
        self._menu_dpi_context = nullcontext
        self.hwnd = 0
        self._class_name = 'XunHub.DesktopNotifier.' + uuid.uuid4().hex
        self._registered = False
        self._icon = self._owned_icon = 0
        self._icon_light = None
        self._icon_present = False
        self._restore_icon = False

    def open(self):
        if os.name != 'nt':
            raise OSError('Windows tray is unavailable on this platform')
        import win32api
        import win32con
        import win32gui
        from .desktop_popup import _popup_dpi_context

        self.gui, self.api, self.con = win32gui, win32api, win32con
        self._menu_dpi_context = _popup_dpi_context
        self._instance = win32api.GetModuleHandle(None)
        self._restart_message = win32gui.RegisterWindowMessage('TaskbarCreated')
        self._callback = win32con.WM_APP + 1
        cls = win32gui.WNDCLASS()
        cls.hInstance = self._instance
        cls.lpszClassName = self._class_name
        cls.lpfnWndProc = self._window_proc
        win32gui.RegisterClass(cls)
        self._registered = True
        with self._menu_dpi_context():
            self.hwnd = win32gui.CreateWindow(self._class_name, 'XunHub notifications',
                0, 0, 0, 1, 1, 0, 0, self._instance, None)
        self._refresh_icon(force=True)
        self._add_icon()

    def _load_tray_icon(self, light):
        web_dir = Path(__file__).parent / 'web'
        candidates = (web_dir / 'favicon-light.ico', web_dir / 'favicon.ico') if light else (web_dir / 'favicon.ico',)
        with self._menu_dpi_context():
            width = self.api.GetSystemMetrics(self.con.SM_CXSMICON)
            height = self.api.GetSystemMetrics(self.con.SM_CYSMICON)
        owned = 0
        for icon_path in candidates:
            try:
                owned = self.gui.LoadImage(0, str(icon_path), self.con.IMAGE_ICON,
                    width, height, self.con.LR_LOADFROMFILE)
            except self.gui.error:
                owned = 0
            if owned:
                break
        return owned, owned or self.gui.LoadIcon(0, self.con.IDI_APPLICATION)

    def _refresh_icon(self, *, force=False):
        light = _system_light_theme()
        if not force and light == self._icon_light:
            return
        new_owned, new_icon = self._load_tray_icon(light)
        old_owned = self._owned_icon
        self._owned_icon, self._icon, self._icon_light = new_owned, new_icon, light
        if self._icon_present:
            try:
                self.gui.Shell_NotifyIcon(self.gui.NIM_MODIFY, (self.hwnd, 1,
                    self.gui.NIF_ICON, self._callback, self._icon, 'XunHub · 后台运行'))
            except self.gui.error:
                pass
        if old_owned:
            self.gui.DestroyIcon(old_owned)

    def _window_proc(self, hwnd, message, wparam, lparam):
        if self._menu_appearance is not None and self._menu_appearance.handle_message(message, lparam):
            return 1
        if message == self._restart_message:
            self._restore_icon = True
            self._icon_present = False
            return 0
        if message in (getattr(self.con, 'WM_SETTINGCHANGE', 0x001A), getattr(self.con, 'WM_THEMECHANGE', 0x031A)):
            self._refresh_icon()
            return 0
        if message == self._callback:
            event = lparam & 0xffff
            if event == self.con.WM_LBUTTONDBLCLK:
                self.handle_event('tray_double_click')
            elif event == self.con.WM_RBUTTONUP:
                self._show_menu(hwnd)
            elif event == self.con.WM_USER + 5:  # NIN_BALLOONUSERCLICK
                self.handle_event('balloon_click')
            return 0
        return self.gui.DefWindowProc(hwnd, message, wparam, lparam)

    def _show_menu(self, hwnd):
        if self._menu_appearance is not None:
            return
        con = self.con
        actions = tuple(self.tray_actions()) if self.tray_actions is not None else ()
        entries = []
        separator = (con.MF_SEPARATOR, 0, '')
        callbacks = {}
        if self.on_activate is not None:
            entries.append((con.MF_STRING, self.OPEN_COMMAND, '打开 XunHub'))
            if actions:
                entries.append(separator)
        for command_id, action in enumerate(actions, self.FIRST_ACTION_COMMAND):
            flags = con.MF_STRING | (con.MF_CHECKED if action.checked else 0)
            if self._pending_action is None and action.activate is not None:
                callbacks[command_id] = action.activate
            else:
                flags |= con.MF_GRAYED
            entries.append((flags, command_id, action.label))
        if self._pending_action is not None:
            entries.append((con.MF_STRING | con.MF_GRAYED, 0, '正在应用托盘操作…'))
        if self.on_exit is not None:
            if entries:
                entries.append(separator)
            entries.append((con.MF_STRING, self.EXIT_COMMAND, '退出 XunHub'))
        if not entries:
            return
        command = self._track_menu(hwnd, entries)
        if command == self.OPEN_COMMAND:
            self.handle_event('tray_open')
        elif command == self.EXIT_COMMAND:
            self.handle_event('tray_exit')
        elif command in callbacks:
            self._start_action(callbacks[command])

    def _new_menu(self, entries):
        gui = self.gui
        menu = gui.CreatePopupMenu()
        try:
            for entry in entries:
                gui.AppendMenu(menu, *entry)
        except Exception:
            gui.DestroyMenu(menu)
            raise
        return menu

    def _track_menu(self, hwnd, entries):
        gui, con = self.gui, self.con
        with self._menu_dpi_context():
            x, y = gui.GetCursorPos()
            menu = self._new_menu(entries)
            appearance = None
            try:
                if self._registered:
                    try:
                        from .desktop_tray_menu import create_tray_menu_style

                        labels = tuple(None if flags & con.MF_SEPARATOR else label for flags, _, label in entries)
                        appearance = create_tray_menu_style(gui, con, hwnd, x, y, labels)
                        if appearance is not None:
                            appearance.apply(menu)
                    except Exception:
                        # A failed optional theme must leave the original menu usable.
                        if appearance is not None:
                            gui.DestroyMenu(menu)
                            menu = 0
                            appearance.close()
                            appearance = None
                            menu = self._new_menu(entries)
                self._menu_appearance = appearance
                try:
                    gui.SetForegroundWindow(hwnd)
                except gui.error:
                    # Windows can deny foreground activation according to its focus policy.
                    pass
                flags = con.TPM_RIGHTBUTTON | con.TPM_RETURNCMD | con.TPM_NONOTIFY
                return gui.TrackPopupMenu(menu, flags, x, y, 0, hwnd, None)
            finally:
                self._menu_appearance = None
                if menu:
                    gui.DestroyMenu(menu)
                if appearance is not None:
                    appearance.close()
                # Complete the foreground transition before the next click.
                gui.PostMessage(hwnd, con.WM_NULL, 0, 0)

    def _start_action(self, callback):
        completion = Future()
        self._pending_action = completion

        def run():
            try:
                message = callback()
            except Exception:
                message = '托盘操作未完成。请稍后再试，或在 XunHub 中核对设置。'
            completion.set_result(message)

        threading.Thread(target=run, name='xunhub-tray-action', daemon=True).start()

    def handle_event(self, event):
        """Route shell actions without acknowledging or completing reminders."""
        if event == 'tray_exit':
            callback = self.on_exit
        elif event in ('tray_double_click', 'balloon_click', 'tray_open'):
            callback = self.on_activate
        else:
            return False
        if callback is None:
            return False
        try:
            callback()
        except Exception:
            return False
        return True

    def _add_icon(self):
        gui = self.gui
        gui.Shell_NotifyIcon(gui.NIM_ADD, (self.hwnd, 1,
            gui.NIF_ICON | gui.NIF_MESSAGE | gui.NIF_TIP, self._callback,
            self._icon, 'XunHub · 后台运行'))
        self._icon_present = True
        self._restore_icon = False

    def pump(self):
        if self.gui.PumpWaitingMessages() or not self.gui.IsWindow(self.hwnd):
            raise OSError('Notification window is no longer available')
        if self._restore_icon:
            self._refresh_icon()
            self._add_icon()
        if self._pending_action is not None and self._pending_action.done():
            message = self._pending_action.result()
            self._pending_action = None
            if message:
                try:
                    # This is feedback for a manual command, separate from message reminders.
                    self._show_balloon('XunHub', message)
                except self.gui.error:
                    pass

    def submit(self, title, body):
        self._show_balloon(title, body)

    def _show_balloon(self, title, body):
        if not self._icon_present:
            self._add_icon()
        # NIF_REALTIME prevents an obsolete OS balloon queue. The OS may drop
        # it while busy or quiet; success is recorded only as "submitted".
        flags = self.gui.NIF_INFO | 0x40
        info_flags = self.gui.NIIF_INFO | 0x80  # NIIF_RESPECT_QUIET_TIME
        self.gui.Shell_NotifyIcon(self.gui.NIM_MODIFY, (self.hwnd, 1, flags,
            self._callback, self._icon, 'XunHub', body, 0, title, info_flags))

    def close(self):
        gui = getattr(self, 'gui', None)
        if gui is None:
            return
        try:
            if self.hwnd:
                try:
                    gui.Shell_NotifyIcon(gui.NIM_DELETE, (self.hwnd, 1))
                except Exception:
                    pass
                try:
                    if gui.IsWindow(self.hwnd):
                        gui.DestroyWindow(self.hwnd)
                finally:
                    self.hwnd = 0
                    self._icon_present = False
            if self._registered:
                gui.UnregisterClass(self._class_name, self._instance)
                self._registered = False
        finally:
            icon = self._owned_icon
            self._icon = self._owned_icon = 0
            if icon:
                gui.DestroyIcon(icon)


class DesktopNotifier:
    def __init__(self, data_dir, *, sink_factory=None, poll_interval=2,
                 throttle_seconds=15, retry_initial=5, retry_max=300, clock=_utc_now,
                 on_activate=None, on_exit=None, extra_tray_actions=None):
        self.data_dir = Path(data_dir)
        self.store = Store(self.data_dir / 'xunhub.sqlite3')
        self.sink_factory = sink_factory or (lambda: _default_desktop_sink(
            on_activate, on_exit, self._tray_actions))
        self.extra_tray_actions = extra_tray_actions
        self.poll_interval = max(.01, poll_interval)
        self.throttle_seconds = max(0, throttle_seconds)
        self.retry_initial = max(.01, retry_initial)
        self.retry_max = max(self.retry_initial, retry_max)
        self.clock = clock
        self._stop = threading.Event()
        self._mutex = threading.Lock()
        self._thread = None
        with self.store.connection() as db:
            db.execute(_PREFERENCE_SCHEMA)
            db.executescript('''
                CREATE TABLE IF NOT EXISTS desktop_notification_attempts (
                    id TEXT PRIMARY KEY,
                    reminder_id TEXT NOT NULL REFERENCES reminders(id),
                    channel TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('attempt','submitted','failed')),
                    attempt_number INTEGER NOT NULL,
                    attempted_at TEXT NOT NULL,
                    submitted_at TEXT,
                    retry_after TEXT,
                    error_type TEXT,
                    UNIQUE(channel,reminder_id,attempt_number));
                CREATE INDEX IF NOT EXISTS idx_desktop_notification_reminder
                    ON desktop_notification_attempts(channel,reminder_id,attempt_number);
                CREATE TABLE IF NOT EXISTS desktop_notification_suppressions (
                    reminder_id TEXT PRIMARY KEY REFERENCES reminders(id),
                    representative_reminder_id TEXT NOT NULL REFERENCES reminders(id),
                    reason TEXT NOT NULL,
                    created_at TEXT NOT NULL);
            ''')

    @property
    def running(self):
        return self._thread is not None and self._thread.is_alive()

    def start(self):
        with self._mutex:
            if self.running:
                return self
            self._stop.clear()
            self._thread = threading.Thread(target=self._run, name='xunhub-desktop-notifier', daemon=True)
            self._thread.start()
        return self

    def stop(self):
        self._stop.set()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=3)
        if self.running:
            self._health('unavailable', '本机提醒仍在退出，提交结果可能未知')
            return False
        self._health('stopped', '本机提醒已停止；停止期间不保证提醒')
        return True

    def _health(self, state, detail):
        try:
            self.store.collector_state('desktop-notifier', state, detail)
        except (sqlite3.Error, OSError):
            pass

    def _tray_actions(self):
        try:
            enabled = get_desktop_enabled(self.data_dir)
        except (sqlite3.Error, OSError):
            yield TrayAction('桌面提醒（状态未知）', None)
        else:
            yield TrayAction('桌面提醒', lambda: set_desktop_enabled(self.data_dir, not enabled), enabled)
        if self.extra_tray_actions is not None:
            try:
                yield from self.extra_tray_actions()
            except (sqlite3.Error, OSError):
                yield TrayAction('整理设置暂时不可用', None)

    def _claim(self, now):
        iso = now.astimezone(timezone.utc).isoformat()
        with self.store.connection() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('''
                SELECT r.id AS reminder_id,r.item_id,i.candidate_json,i.status AS item_status,m.event_json,
                       COALESCE(a.attempt_number,0)+1 AS attempt_number
                FROM reminders r JOIN items i ON i.id=r.item_id
                JOIN messages m ON m.id=i.message_id
                LEFT JOIN desktop_notification_attempts a ON a.reminder_id=r.id AND a.channel=?
                    AND NOT EXISTS (SELECT 1 FROM desktop_notification_attempts newer
                        WHERE newer.channel=a.channel AND newer.reminder_id=a.reminder_id
                        AND newer.attempt_number>a.attempt_number)
                WHERE r.status='pending' AND julianday(r.due_at)<=julianday(?) AND i.status IN ('new','snoozed')
                    AND NOT EXISTS (SELECT 1 FROM desktop_notification_suppressions s WHERE s.reminder_id=r.id)
                    AND CASE WHEN json_valid(m.event_json) AND json_valid(i.candidate_json)
                        THEN json_type(m.event_json)='object' AND json_type(i.candidate_json)='object'
                        ELSE 0 END
                    AND (i.status='snoozed' OR xunhub_reminder_current(m.event_json,i.candidate_json,?)=1)
                    AND (a.id IS NULL OR (a.status='failed' AND a.retry_after<=?))
                ORDER BY julianday(r.due_at),r.id LIMIT 1''', (CHANNEL, iso, iso, iso)).fetchone()
            if row is None:
                return 'idle', None
            event = json.loads(row['event_json'])
            key = duplicate_notice_key(event) if row['item_status'] != 'snoozed' else None
            if key:
                recent = db.execute('''SELECT a.reminder_id,m.event_json
                    FROM desktop_notification_attempts a
                    JOIN reminders r ON r.id=a.reminder_id
                    JOIN items i ON i.id=r.item_id JOIN messages m ON m.id=i.message_id
                    WHERE a.channel=? AND a.status='submitted' AND a.reminder_id!=?
                        AND m.source_id=? AND julianday(a.submitted_at) BETWEEN julianday(?) AND julianday(?)
                    ORDER BY a.submitted_at DESC LIMIT 200''',
                    (CHANNEL, row['reminder_id'], event['source_id'],
                     (now - timedelta(seconds=REPOST_SECONDS)).isoformat(), iso)).fetchall()
                for previous in recent:
                    try:
                        evidence = json.loads(previous['event_json'])
                    except (TypeError, ValueError):
                        continue
                    if duplicate_notice_key(evidence) == key and same_repost_window(event, evidence):
                        db.execute('INSERT INTO desktop_notification_suppressions VALUES(?,?,?,?)',
                            (row['reminder_id'], previous['reminder_id'],
                             'same_sender_same_source_short_repost', iso))
                        return 'folded', None
            last = db.execute('''SELECT MAX(submitted_at) FROM desktop_notification_attempts
                WHERE channel=? AND status='submitted' ''', (CHANNEL,)).fetchone()[0]
            if last and (now - datetime.fromisoformat(last)).total_seconds() < self.throttle_seconds:
                return 'throttled', None
            attempt = dict(row)
            if event.get('capture_method') == 'wechat_db':
                attempt['sender_prefix'] = stored_sender_prefix(event, wechat_group_accounts(db))
            attempt['id'] = uuid.uuid4().hex
            db.execute('''INSERT INTO desktop_notification_attempts
                (id,reminder_id,channel,status,attempt_number,attempted_at)
                VALUES(?,?,?,'attempt',?,?)''',
                (attempt['id'], attempt['reminder_id'], CHANNEL, attempt['attempt_number'], iso))
            return 'attempt', attempt

    def _active(self, reminder_id, now):
        with self.store.connection() as db:
            return db.execute('''SELECT 1 FROM reminders r JOIN items i ON i.id=r.item_id
                JOIN messages m ON m.id=i.message_id
                WHERE r.id=? AND r.status='pending' AND julianday(r.due_at)<=julianday(?)
                    AND i.status IN ('new','snoozed')
                    AND CASE WHEN json_valid(m.event_json) AND json_valid(i.candidate_json)
                        THEN json_type(m.event_json)='object' AND json_type(i.candidate_json)='object'
                        ELSE 0 END
                    AND (i.status='snoozed' OR xunhub_reminder_current(m.event_json,i.candidate_json,?)=1)''',
                (reminder_id, now.astimezone(timezone.utc).isoformat(),
                 now.astimezone(timezone.utc).isoformat())).fetchone() is not None

    def _finish(self, attempt, status, now, error_type=None, retry=False):
        delay = min(self.retry_max, self.retry_initial * 2 ** min(attempt['attempt_number'] - 1, 16))
        with self.store.connection() as db:
            db.execute('''UPDATE desktop_notification_attempts
                SET status=?,submitted_at=?,retry_after=?,error_type=? WHERE id=? AND status='attempt' ''',
                (status, now.isoformat() if status == 'submitted' else None,
                 (now + timedelta(seconds=delay)).isoformat() if retry else None,
                 error_type, attempt['id']))

    def poll_once(self, sink, now=None):
        """Submit at most one due reminder; also used by the owning worker."""
        refresh_clock = now is None
        now = (now or self.clock()).astimezone(timezone.utc)
        if not get_desktop_enabled(self.data_dir):
            return 'disabled'
        state, attempt = self._claim(now)
        if attempt is None:
            return state
        if not get_desktop_enabled(self.data_dir):
            self._finish(attempt, 'failed', now, 'DisabledBeforeSubmit', retry=True)
            return 'disabled'
        # Claiming can wait for SQLite's write lock. Production must check the
        # current deadline after that wait; explicit-now callers keep their
        # deliberate snapshot clock for reproducible comparisons.
        if refresh_clock:
            now = self.clock().astimezone(timezone.utc)
        if not self._active(attempt['reminder_id'], now):
            self._finish(attempt, 'failed', now, 'CancelledBeforeSubmit')
            return 'cancelled'
        event = json.loads(attempt['event_json'])
        candidate = presentation_candidate(json.loads(attempt['candidate_json']), event,
                                           attempt.get('sender_prefix'))
        title = _bounded_text('XunHub · ' + candidate.get('title', '重要事项'), 63)
        platform = {'qq': 'QQ', 'wechat': '微信', 'dingtalk': '钉钉', 'manual': '手动'}.get(event.get('platform'), '消息')
        source = platform + ' · ' + event.get('source_name', '未知来源')
        if event.get('capture_method') == 'wechat_db' and event.get('raw', {}).get('sender_name_source'):
            if isinstance(sender := event.get('sender'), str) and sender:
                source += ' · ' + sender
        body = _bounded_text(_bounded_text(source, 60) + '\n' + candidate.get('summary', ''), 215)
        try:
            sink.submit(title, body)
        except Exception as error:
            self._finish(attempt, 'failed', now, type(error).__name__, retry=True)
            return 'failed'
        self._finish(attempt, 'submitted', now)
        return 'submitted'

    def delivery_health(self):
        if not get_desktop_enabled(self.data_dir):
            return 'ready', '本机桌面提醒已关闭；待处理事项和提醒仍保留'
        with self.store.connection() as db:
            row = db.execute('''SELECT a.status FROM desktop_notification_attempts a
                JOIN reminders r ON r.id=a.reminder_id JOIN items i ON i.id=r.item_id
                WHERE a.channel=? AND r.status='pending' AND i.status IN ('new','snoozed')
                    AND NOT EXISTS (SELECT 1 FROM desktop_notification_suppressions s WHERE s.reminder_id=r.id)
                    AND a.status IN ('attempt','failed')
                    AND NOT EXISTS (SELECT 1 FROM desktop_notification_attempts newer
                        WHERE newer.channel=a.channel AND newer.reminder_id=a.reminder_id
                        AND newer.attempt_number>a.attempt_number)
                ORDER BY a.attempted_at LIMIT 1''', (CHANNEL,)).fetchone()
        if row:
            detail = ('存在提交结果未知的提醒，请在收件箱核对' if row['status'] == 'attempt'
                      else '本机提醒提交失败，正在退避重试；请在收件箱核对')
            return 'unavailable', detail
        return 'ready', '本机桌面提醒已就绪'

    @staticmethod
    def _close(sink):
        if sink is not None:
            try:
                sink.close()
            except Exception:
                pass

    def _run(self):
        sink = None
        next_poll = next_open = next_heartbeat = 0
        open_delay = self.retry_initial
        unavailable_detail = '本机提醒正在准备，尚未提交系统通知'
        try:
            while not self._stop.is_set():
                monotonic = time.monotonic()
                try:
                    if sink is None and monotonic >= next_open:
                        sink = self.sink_factory()
                        sink.open()
                        open_delay = self.retry_initial
                        next_poll = 0
                    if sink is not None:
                        sink.pump()
                        if monotonic >= next_poll:
                            self.poll_once(sink)
                            next_poll = monotonic + self.poll_interval
                        if monotonic >= next_heartbeat:
                            self._health(*self.delivery_health())
                            next_heartbeat = monotonic + 2
                    elif monotonic >= next_heartbeat:
                        self._health('unavailable', unavailable_detail)
                        next_heartbeat = monotonic + 2
                except Exception as error:
                    unavailable_detail = '本机提醒暂不可用，正在退避重试（' + type(error).__name__ + '）'
                    self._health('unavailable', unavailable_detail)
                    next_heartbeat = monotonic + 2
                    self._close(sink)
                    sink = None
                    next_open = monotonic + open_delay
                    open_delay = min(self.retry_max, open_delay * 2)
                self._stop.wait(.1)
        finally:
            self._close(sink)
            self._health('stopped', '本机提醒已停止；停止期间不保证提醒')
