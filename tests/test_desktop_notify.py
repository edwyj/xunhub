import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

from xunhub.models import Candidate, IncomingEvent
from xunhub.service import HubService
from xunhub.store import Store


class RecordingSink:
    def __init__(self, fail=0):
        self.fail = fail
        self.messages = []
        self.opened = threading.Event()
        self.closed = threading.Event()

    def open(self):
        self.opened.set()

    def pump(self):
        pass

    def submit(self, title, body):
        if self.fail:
            self.fail -= 1
            raise OSError('private platform error must not be persisted')
        self.messages.append((title, body))

    def close(self):
        self.closed.set()


class DesktopNotifierTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self.temp.name)
        self.store = Store(self.data_dir / 'xunhub.sqlite3')
        self.hub = HubService(self.store, analyzer=lambda value: Candidate(
            title=value.content, summary=value.content, priority='immediate', evidence=value.content))
        self.now = datetime(2030, 1, 1, tzinfo=timezone.utc)
        self.notifiers = []

    def tearDown(self):
        for notifier in self.notifiers:
            notifier.stop()
        self.temp.cleanup()

    def notifier(self, **kwargs):
        try:
            from xunhub.desktop_notify import DesktopNotifier
        except ModuleNotFoundError:
            self.fail('DesktopNotifier is not implemented')
        kwargs.setdefault('clock', lambda: self.now)
        value = DesktopNotifier(self.data_dir, **kwargs)
        self.notifiers.append(value)
        return value

    def reminder(self, text='通知：请及时签到'):
        result = self.hub.ingest(IncomingEvent(platform='qq', source_id='qq:test',
            source_name='测试来源', content=text, capture_method='onebot',
            original_timestamp=self.now, observed_at=self.now))
        reminder = next(row for row in self.store.list_reminders() if row['item_id'] == result['item_id'])
        return result['item_id'], reminder['id']

    def legacy_window_reminder(self, method):
        value = IncomingEvent(platform='qq' if method == 'qq_ui' else 'wechat',
            source_id='legacy:' + method, source_name='旧版窗口测试',
            capture_method=method, content='旧版已经存为紧急事项的签到通知')
        message_id, _ = self.store.save_event(value)
        self.store.finish_analysis(message_id, Candidate(title='旧版紧急事项',
            summary=value.content, evidence=value.content, priority='immediate'))
        item_id = self.store.item_for_message(message_id)
        reminder = next(row for row in self.store.list_reminders() if row['item_id'] == item_id)
        return item_id, reminder['id']

    def attempts(self):
        with self.store.connection() as db:
            return [dict(row) for row in db.execute('SELECT * FROM desktop_notification_attempts ORDER BY attempted_at,id')]

    def test_wechat_header_is_hidden_in_item_and_popup_without_changing_original(self):
        import json

        from xunhub.adapters.wechat_db import normalize_wechat_db
        from xunhub.monitoring import MonitorRegistry

        room, peer, account = 'fictional-class@chatroom', 'wxid_fictional_peer', 'fictional'
        MonitorRegistry(self.store).seed('wechat', account, [
            ('group', room, '虚构班群'), ('direct', peer, '虚构联系人')])
        text = '通知：所有同学现在签到。原文里提到 wxid_fictional_peer，请保留。'
        header = 'wxid_fictional_author:\r\n'
        row = dict(shard='message_0.db', local_id=1, server_id=1, sort_seq=1, local_type=1,
                   create_time=int(self.now.timestamp()), content=header + text, decoded=True,
                   platform_actor_username='wxid_fictional_author', sender='群名片',
                   sender_name_source='group_nickname')
        event = normalize_wechat_db(row, account, room, '虚构班群', historical=False)
        event.observed_at = self.now
        message_id, _ = self.store.save_event(event)
        self.store.finish_analysis(message_id, Candidate(title=' '.join(event.content.split())[:60],
            summary=event.content, evidence=event.content, priority='immediate'))
        item_id = self.store.item_for_message(message_id)
        item = self.store.get_item(item_id)
        self.assertEqual(item['message']['sender'], '群名片')
        self.assertEqual(item['message']['content'], text)
        self.assertTrue(item['title'].startswith('通知：所有同学现在签到。'))
        self.assertEqual(item['summary'], text)
        self.assertEqual(item['evidence'], text)
        self.assertEqual(self.store.recent_messages()[0]['event']['content'], text)
        self.assertEqual(json.loads(self.store.get_message(message_id)['event_json'])['content'], header + text)
        reminder, = self.store.list_reminders()
        self.assertEqual(reminder['title'], item['title'])
        self.assertNotIn('message', reminder)
        self.assertNotIn('event_json', reminder)

        sink = RecordingSink()
        self.assertEqual(self.notifier().poll_once(sink, self.now), 'submitted')
        title, body = sink.messages[0]
        self.assertTrue(title.startswith('XunHub · 通知：所有同学现在签到。'))
        self.assertNotIn('wxid_fictional_author', body)
        self.assertTrue(body.startswith('微信 · 虚构班群 · 群名片\n'))
        self.assertIn('wxid_fictional_peer', body)
        self.assertEqual(self.store.get_item(item_id)['status'], 'new')

        direct = normalize_wechat_db({**row, 'server_id': 2}, account, peer, '虚构联系人')
        self.store.save_event(direct)
        mismatch = normalize_wechat_db({**row, 'server_id': 3, 'platform_actor_username': peer},
                                       account, room, '虚构班群')
        self.store.save_event(mismatch)
        self.assertCountEqual([item['event']['content'] for item in self.store.recent_messages()],
                              [text, header + text, header + text])

    def test_submission_is_persisted_without_acknowledging_and_not_replayed_after_restart(self):
        item_id, reminder_id = self.reminder()
        first = self.notifier()
        sink = RecordingSink()
        self.assertEqual(first.poll_once(sink, self.now), 'submitted')
        self.assertEqual(self.attempts()[0]['status'], 'submitted')
        self.assertEqual(self.attempts()[0]['channel'], 'windows_tray')
        self.assertEqual(self.attempts()[0]['reminder_id'], reminder_id)
        self.assertEqual(self.store.get_item(item_id)['status'], 'new')
        self.assertEqual(self.store.list_reminders()[0]['status'], 'pending')
        second = self.notifier()
        self.assertEqual(second.poll_once(sink, self.now + timedelta(minutes=1)), 'idle')
        self.assertEqual(len(self.attempts()), 1)
        self.assertEqual(len(sink.messages), 1)

    def test_acknowledged_done_and_dismissed_items_do_not_get_submitted(self):
        notifier = self.notifier()
        for state in ('acknowledged', 'done', 'dismissed'):
            item_id, _ = self.reminder()
            self.hub.set_state(item_id, state)
        sink = RecordingSink()
        self.assertEqual(notifier.poll_once(sink, self.now), 'idle')
        self.assertEqual(self.attempts(), [])
        self.assertEqual(sink.messages, [])

    def test_due_at_and_snoozed_new_reminder_are_respected(self):
        item_id, old_id = self.reminder()
        self.store.set_state(item_id, 'snoozed', (self.now + timedelta(minutes=5)).isoformat())
        notifier = self.notifier()
        sink = RecordingSink()
        self.assertEqual(notifier.poll_once(sink, self.now), 'idle')
        self.assertEqual(notifier.poll_once(sink, self.now + timedelta(minutes=6)), 'submitted')
        record = self.attempts()[0]
        self.assertNotEqual(record['reminder_id'], old_id)
        self.assertEqual(self.store.get_item(item_id)['status'], 'snoozed')

    def test_legacy_window_urgent_queue_is_not_dispatched_or_mutated(self):
        pending = [self.legacy_window_reminder(method)
                   for method in ('qq_ui', 'wechat_ui', 'wechat_ocr')]
        before = self.store.list_reminders()
        notifier = self.notifier()
        sink = RecordingSink()
        self.assertEqual(notifier.poll_once(sink, self.now), 'idle')
        self.assertEqual(self.attempts(), [])
        self.assertEqual(self.store.list_reminders(), before)
        self.assertEqual(sink.messages, [])
        for item_id, reminder_id in pending:
            self.assertFalse(notifier._active(reminder_id, self.now))
            self.assertEqual(self.store.get_item(item_id)['status'], 'new')

    def test_user_snooze_reenables_legacy_window_notice_without_sample_flag(self):
        notifier = self.notifier()
        sink = RecordingSink()
        for index, method in enumerate(('qq_ui', 'wechat_ui', 'wechat_ocr')):
            with self.subTest(method=method):
                item_id, old_reminder = self.legacy_window_reminder(method)
                self.store.set_state(item_id, 'snoozed', (self.now - timedelta(seconds=1)).isoformat())
                current = self.now + timedelta(seconds=index * 16)
                self.assertEqual(notifier.poll_once(sink, current), 'submitted')
                attempt = self.attempts()[-1]
                self.assertNotEqual(attempt['reminder_id'], old_reminder)
                self.assertEqual(self.store.get_item(item_id)['status'], 'snoozed')
        self.assertEqual(len(self.attempts()), 3)

    def test_past_deadline_new_item_stays_in_inbox_without_stale_popup(self):
        item_id, _ = self.reminder()
        with self.store.connection() as db:
            db.execute("UPDATE items SET candidate_json=json_set(candidate_json,'$.deadline',?) WHERE id=?",
                ('2030-01-01T07:59:00+08:00', item_id))
        notifier = self.notifier()
        sink = RecordingSink()
        self.assertEqual(notifier.poll_once(sink, self.now), 'idle')
        self.assertEqual(self.attempts(), [])
        self.assertEqual(self.store.get_item(item_id)['status'], 'new')
        self.assertEqual(len(self.store.list_reminders()), 1)

    def test_explicit_snooze_can_remind_even_after_original_deadline_passed(self):
        item_id, _ = self.reminder()
        with self.store.connection() as db:
            db.execute("UPDATE items SET candidate_json=json_set(candidate_json,'$.deadline',?) WHERE id=?",
                ('2030-01-01T07:59:00+08:00', item_id))
        self.store.set_state(item_id, 'snoozed', (self.now - timedelta(seconds=1)).isoformat())
        notifier = self.notifier()
        self.assertEqual(notifier.poll_once(RecordingSink(), self.now), 'submitted')
        self.assertEqual(self.attempts()[0]['status'], 'submitted')
        self.assertEqual(self.store.get_item(item_id)['status'], 'snoozed')

    def test_deadline_is_rechecked_after_claim_before_popup_submission(self):
        item_id, _ = self.reminder()
        notifier = self.notifier()
        claim = notifier._claim
        def expire_after_claim(now):
            result = claim(now)
            with self.store.connection() as db:
                db.execute("UPDATE items SET candidate_json=json_set(candidate_json,'$.deadline',?) WHERE id=?",
                    ('2030-01-01T07:59:00+08:00', item_id))
            return result
        sink = RecordingSink()
        with patch.object(notifier, '_claim', side_effect=expire_after_claim):
            self.assertEqual(notifier.poll_once(sink, self.now), 'cancelled')
        self.assertEqual(sink.messages, [])
        self.assertEqual(self.attempts()[0]['status'], 'failed')

    def test_production_refreshes_clock_after_claim_wait_crosses_deadline(self):
        item_id, _ = self.reminder()
        with self.store.connection() as db:
            db.execute("UPDATE items SET candidate_json=json_set(candidate_json,'$.deadline',?) WHERE id=?",
                ((self.now + timedelta(seconds=1)).isoformat(), item_id))
        instants = iter([self.now, self.now + timedelta(seconds=2)])
        notifier = self.notifier(clock=lambda: next(instants))
        sink = RecordingSink()
        self.assertEqual(notifier.poll_once(sink), 'cancelled')
        self.assertEqual(sink.messages, [])
        self.assertEqual(self.attempts()[0]['status'], 'failed')
        self.assertEqual(self.attempts()[0]['error_type'], 'CancelledBeforeSubmit')
        self.assertEqual(self.store.get_item(item_id)['status'], 'new')
        self.assertEqual(len(self.store.list_reminders()), 1)

    def test_failure_is_persisted_then_retried_after_backoff(self):
        self.reminder()
        notifier = self.notifier(retry_initial=5)
        sink = RecordingSink(fail=1)
        self.assertEqual(notifier.poll_once(sink, self.now), 'failed')
        record = self.attempts()[0]
        self.assertEqual(record['status'], 'failed')
        self.assertEqual(record['error_type'], 'OSError')
        self.assertNotIn('private', str(record))
        self.assertEqual(notifier.poll_once(sink, self.now + timedelta(seconds=4)), 'idle')
        self.assertEqual(notifier.poll_once(sink, self.now + timedelta(seconds=6)), 'submitted')
        records = self.attempts()
        self.assertEqual([row['status'] for row in records], ['failed', 'submitted'])
        self.assertEqual([row['attempt_number'] for row in records], [1, 2])

    def test_acknowledgement_while_waiting_for_retry_cancels_delivery(self):
        item_id, _ = self.reminder()
        notifier = self.notifier()
        sink = RecordingSink(fail=1)
        notifier.poll_once(sink, self.now)
        self.hub.set_state(item_id, 'acknowledged')
        self.assertEqual(notifier.poll_once(sink, self.now + timedelta(minutes=10)), 'idle')
        self.assertEqual(len(self.attempts()), 1)
        self.assertEqual(sink.messages, [])

    def test_rate_limit_survives_restart_and_does_not_create_attempt_until_due(self):
        self.reminder('第一条通知')
        self.reminder('第二条通知')
        first = self.notifier()
        sink = RecordingSink()
        self.assertEqual(first.poll_once(sink, self.now), 'submitted')
        second = self.notifier()
        self.assertEqual(second.poll_once(sink, self.now + timedelta(seconds=14)), 'throttled')
        self.assertEqual(len(self.attempts()), 1)
        self.assertEqual(second.poll_once(sink, self.now + timedelta(seconds=16)), 'submitted')
        self.assertEqual(len(self.attempts()), 2)
        self.assertEqual(len(sink.messages), 2)

    def test_interrupted_attempt_is_not_replayed_as_if_it_definitely_failed(self):
        _, reminder_id = self.reminder()
        notifier = self.notifier()
        with self.store.connection() as db:
            db.execute('''INSERT INTO desktop_notification_attempts
                (id,reminder_id,channel,status,attempt_number,attempted_at)
                VALUES(?,?,'windows_tray','attempt',1,?)''', ('interrupted', reminder_id, self.now.isoformat()))
        restarted = self.notifier()
        self.assertEqual(restarted.poll_once(RecordingSink(), self.now + timedelta(minutes=2)), 'idle')
        self.assertEqual(len(self.attempts()), 1)
        self.assertEqual(self.attempts()[0]['status'], 'attempt')
        self.assertEqual(restarted.delivery_health()[0], 'unavailable')

    def test_confirmed_between_claim_and_submit_is_rechecked(self):
        item_id, _ = self.reminder()
        notifier = self.notifier()
        claim = notifier._claim
        def confirm_after_claim(now):
            result = claim(now)
            self.hub.set_state(item_id, 'done')
            return result
        sink = RecordingSink()
        with patch.object(notifier, '_claim', side_effect=confirm_after_claim):
            self.assertEqual(notifier.poll_once(sink, self.now), 'cancelled')
        self.assertEqual(sink.messages, [])
        self.assertEqual(self.attempts()[0]['error_type'], 'CancelledBeforeSubmit')

    def test_notification_text_is_local_bounded_utf16_and_contains_no_nul(self):
        self.reminder('签到通知\0' + '同学😀' * 300)
        notifier = self.notifier()
        sink = RecordingSink()
        notifier.poll_once(sink, self.now)
        title, body = sink.messages[0]
        self.assertTrue(title.startswith('XunHub'))
        self.assertLessEqual(len(title.encode('utf-16-le')) // 2, 63)
        self.assertLessEqual(len(body.encode('utf-16-le')) // 2, 255)
        self.assertNotIn('\0', title + body)

    def test_disabled_preference_survives_restart_and_reenable_keeps_pending_reminder(self):
        try:
            from xunhub.desktop_notify import get_desktop_enabled, set_desktop_enabled
        except ImportError:
            self.fail('Persistent desktop notification preference is not implemented')
        item_id, _ = self.reminder()
        self.assertTrue(get_desktop_enabled(self.data_dir))
        set_desktop_enabled(self.data_dir, False)
        notifier = self.notifier()
        sink = RecordingSink()
        self.assertFalse(get_desktop_enabled(self.data_dir))
        self.assertEqual(notifier.poll_once(sink, self.now), 'disabled')
        self.assertEqual(self.attempts(), [])
        self.assertEqual(self.store.get_item(item_id)['status'], 'new')
        self.assertEqual(notifier.delivery_health()[0], 'ready')
        self.assertIn('关闭', notifier.delivery_health()[1])
        set_desktop_enabled(self.data_dir, True)
        self.assertTrue(get_desktop_enabled(self.data_dir))
        self.assertEqual(notifier.poll_once(sink, self.now), 'submitted')
        self.assertEqual(self.attempts()[0]['status'], 'submitted')

    def test_thread_heartbeat_and_stop_cancel_long_poll_wait(self):
        sink = RecordingSink()
        notifier = self.notifier(sink_factory=lambda: sink, poll_interval=120)
        notifier.start()
        self.assertTrue(sink.opened.wait(1))
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            states = {row['id']: row['state'] for row in self.store.list_collectors()}
            if states.get('desktop-notifier') == 'ready':
                break
            time.sleep(.01)
        self.assertEqual(states.get('desktop-notifier'), 'ready')
        before = time.monotonic()
        self.assertTrue(notifier.stop())
        self.assertLess(time.monotonic() - before, 1)
        self.assertFalse(notifier.running)
        self.assertTrue(sink.closed.is_set())
        self.assertEqual({row['id']: row['state'] for row in self.store.list_collectors()}['desktop-notifier'], 'stopped')

    def test_sink_initialization_failure_is_healthy_failure_and_can_be_stopped(self):
        class UnavailableSink(RecordingSink):
            def open(self):
                raise OSError('do not persist private detail')
        sink = UnavailableSink()
        notifier = self.notifier(sink_factory=lambda: sink, retry_initial=30)
        notifier.start()
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            rows = self.store.list_collectors()
            if rows and rows[0]['state'] == 'unavailable':
                break
            time.sleep(.01)
        self.assertEqual(rows[0]['state'], 'unavailable')
        self.assertNotIn('private', rows[0]['detail'])
        first_heartbeat = rows[0]['updated_at']
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            rows = self.store.list_collectors()
            if rows[0]['updated_at'] != first_heartbeat:
                break
            time.sleep(.02)
        self.assertNotEqual(rows[0]['updated_at'], first_heartbeat)
        self.assertTrue(notifier.stop())
        self.assertTrue(sink.closed.is_set())

    def test_tray_and_balloon_activation_route_to_inbox_callback_without_ack(self):
        from xunhub.desktop_notify import WindowsTraySink
        item_id, _ = self.reminder()
        opened = []
        sink = WindowsTraySink(on_activate=lambda: opened.append('inbox'))
        sink.handle_event('tray_double_click')
        sink.handle_event('balloon_click')
        sink.handle_event('balloon_timeout')
        self.assertEqual(opened, ['inbox', 'inbox'])
        self.assertEqual(self.store.get_item(item_id)['status'], 'new')
        self.assertEqual(len(self.store.list_reminders()), 1)

    def test_tray_context_menu_toggles_persisted_reminder_setting_and_keeps_open_and_exit(self):
        from xunhub.desktop_notify import get_desktop_enabled, set_desktop_enabled

        opened, exited = Mock(), Mock()
        notifier = self.notifier(on_activate=opened, on_exit=exited)
        set_desktop_enabled(self.data_dir, False)
        sink = notifier.sink_factory()
        sink.hwnd, sink._restart_message, sink._callback = 5, 6, 7
        sink.con = SimpleNamespace(WM_RBUTTONUP=0x205, WM_LBUTTONDBLCLK=0x203,
            WM_USER=0x400, WM_NULL=0, MF_STRING=0, MF_GRAYED=1, MF_CHECKED=8, MF_SEPARATOR=0x800,
            TPM_RIGHTBUTTON=2, TPM_RETURNCMD=0x100, TPM_NONOTIFY=0x80)
        sink.gui = Mock()
        sink.gui.PumpWaitingMessages.return_value = 0
        sink.gui.CreatePopupMenu.return_value = 8
        sink.gui.GetCursorPos.return_value = (10, 20)

        sink.gui.TrackPopupMenu.return_value = sink.OPEN_COMMAND
        sink._window_proc(5, 7, 1, sink.con.WM_RBUTTONUP)
        opened.assert_called_once_with()
        exited.assert_not_called()
        reminder_entries = [
            call.args for call in sink.gui.AppendMenu.call_args_list if call.args[3] == '桌面提醒']
        self.assertEqual(len(reminder_entries), 1)
        _, flags, reminder_command, _ = reminder_entries[0]
        self.assertFalse(flags & (sink.con.MF_CHECKED | sink.con.MF_GRAYED))

        sink.gui.TrackPopupMenu.return_value = reminder_command
        sink._window_proc(5, 7, 1, sink.con.WM_RBUTTONUP)
        sink._pending_action.result(timeout=2)
        sink.pump()
        self.assertTrue(get_desktop_enabled(self.data_dir))

        sink.gui.AppendMenu.reset_mock()
        sink.gui.TrackPopupMenu.return_value = sink.EXIT_COMMAND
        sink._window_proc(5, 7, 1, sink.con.WM_RBUTTONUP)
        sink.gui.AppendMenu.assert_any_call(8, sink.con.MF_CHECKED, reminder_command, '桌面提醒')
        opened.assert_called_once_with()
        exited.assert_called_once_with()
        self.assertEqual(sink.gui.DestroyMenu.call_count, 3)

    def test_tray_releases_brand_icon_after_removing_it_and_preserves_stock_icon(self):
        from xunhub.desktop_notify import WindowsTraySink

        for light, expected_name in ((False, 'favicon.ico'), (True, 'favicon-light.ico')):
            for brand_available in (True, False):
                with self.subTest(light=light, brand_available=brand_available):
                    gui, api = Mock(), Mock()
                    gui.error = OSError
                    gui.CreateWindow.return_value = 10
                    gui.LoadIcon.return_value = 20
                    gui.NIM_ADD, gui.NIM_MODIFY, gui.NIM_DELETE = 0, 1, 2
                    gui.NIF_ICON, gui.NIF_MESSAGE, gui.NIF_TIP = 1, 2, 4
                    gui.LoadImage.return_value = 30
                    if not brand_available:
                        gui.LoadImage.side_effect = OSError('unavailable')
                    con = SimpleNamespace(WM_APP=0x8000, SM_CXSMICON=49, SM_CYSMICON=50,
                        IMAGE_ICON=1, LR_LOADFROMFILE=16, IDI_APPLICATION=32512)
                    api.GetSystemMetrics.side_effect = lambda m: 16 if m == 49 else 20
                    with patch.dict('sys.modules', win32gui=gui, win32api=api, win32con=con), \
                            patch('xunhub.desktop_notify.os', SimpleNamespace(name='nt')), \
                            patch('xunhub.desktop_notify._system_light_theme', return_value=light):
                        sink = WindowsTraySink()
                        sink.open()
                        sink.close()

                    icon_load = gui.LoadImage.call_args_list[0].args
                    self.assertEqual(Path(icon_load[1]).name, expected_name)
                    self.assertEqual(icon_load[2:], (1, 16, 20, 16))
                    add, delete = gui.Shell_NotifyIcon.call_args_list
                    self.assertEqual(add.args[1][4], 30 if brand_available else 20)
                    self.assertEqual(delete.args, (gui.NIM_DELETE, (10, 1)))
                    if brand_available:
                        gui.DestroyIcon.assert_called_once_with(30)
                        self.assertLess(gui.mock_calls.index(call.Shell_NotifyIcon(*delete.args)),
                            gui.mock_calls.index(call.DestroyIcon(30)))
                    else:
                        gui.DestroyIcon.assert_not_called()

    def test_tray_updates_icon_on_system_theme_change(self):
        from xunhub.desktop_notify import WindowsTraySink

        gui, api = Mock(), Mock()
        gui.error = OSError
        gui.CreateWindow.return_value = 10
        gui.LoadIcon.return_value = 20
        gui.NIM_ADD, gui.NIM_MODIFY, gui.NIM_DELETE = 0, 1, 2
        gui.NIF_ICON, gui.NIF_MESSAGE, gui.NIF_TIP = 1, 2, 4
        gui.LoadImage.side_effect = [30, 40]
        con = SimpleNamespace(WM_APP=0x8000, WM_SETTINGCHANGE=0x001A, WM_THEMECHANGE=0x031A,
            SM_CXSMICON=49, SM_CYSMICON=50, IMAGE_ICON=1, LR_LOADFROMFILE=16, IDI_APPLICATION=32512)
        api.GetSystemMetrics.side_effect = lambda m: 24 if m == 49 else 24
        light_state = [True]
        with patch.dict('sys.modules', win32gui=gui, win32api=api, win32con=con), \
                patch('xunhub.desktop_notify.os', SimpleNamespace(name='nt')), \
                patch('xunhub.desktop_notify._system_light_theme', side_effect=lambda: light_state[0]):
            sink = WindowsTraySink()
            sink.open()
            # Same theme message should not reload icon.
            self.assertEqual(sink._window_proc(10, 0x001A, 0, 0), 0)
            self.assertEqual(gui.LoadImage.call_count, 1)
            # Flip to dark taskbar -> swaps to favicon.ico and frees old icon after NIM_MODIFY.
            light_state[0] = False
            self.assertEqual(sink._window_proc(10, 0x001A, 0, 0), 0)
            sink.close()

        first_load, second_load = (c.args for c in gui.LoadImage.call_args_list)
        self.assertEqual(Path(first_load[1]).name, 'favicon-light.ico')
        self.assertEqual(Path(second_load[1]).name, 'favicon.ico')
        add, modify, delete = gui.Shell_NotifyIcon.call_args_list
        self.assertEqual(add.args[1][4], 30)
        self.assertEqual(modify.args[:2], (gui.NIM_MODIFY, (10, 1, gui.NIF_ICON, con.WM_APP + 1, 40, 'XunHub · 后台运行')))
        self.assertLess(gui.mock_calls.index(call.Shell_NotifyIcon(*modify.args)),
            gui.mock_calls.index(call.DestroyIcon(30)))
        self.assertLess(gui.mock_calls.index(call.Shell_NotifyIcon(*delete.args)),
            gui.mock_calls.index(call.DestroyIcon(40)))


if __name__ == '__main__':
    unittest.main()
