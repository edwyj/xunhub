"""Delivery checks for legacy candidates, using only fictional temporary data."""
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from xunhub.desktop_notify import DesktopNotifier
from xunhub.models import Candidate, IncomingEvent
from xunhub.store import Store


class RecordingSink:
    def __init__(self):
        self.messages = []

    def submit(self, title, body):
        self.messages.append((title, body))


class NoticeDeliveryValidityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self.temp.name)
        self.store = Store(self.data_dir / 'xunhub.sqlite3')
        self.now = datetime.fromisoformat('2030-01-02T10:00:00+08:00')
        self.notifiers = []

    def tearDown(self):
        for notifier in self.notifiers:
            notifier.stop()
        self.temp.cleanup()

    def notifier(self, **kwargs):
        kwargs.setdefault('clock', lambda: self.now)
        value = DesktopNotifier(self.data_dir, **kwargs)
        self.notifiers.append(value)
        return value

    def legacy_candidate(self, content='通知：今晚签到', *, method='onebot',
                         original='2030-01-01T20:00:00+08:00', deadline=None):
        # Force the old immediate classification so analysis cannot hide a
        # missing delivery-time check by downgrading newly ingested messages.
        platform = 'manual' if method == 'manual' else 'wechat' if method == 'wechat_db' else 'qq'
        observed = (datetime.fromisoformat(original) + timedelta(seconds=1)).isoformat() if original else '2030-01-01T20:00:01+08:00'
        event = IncomingEvent(platform=platform,
            source_id='fictional:' + method, source_name='虚构测试来源',
            capture_method=method, content=content, original_timestamp=original,
            observed_at=observed, raw={'decoded': True, 'local_type': 1} if method == 'wechat_db' else {})
        message_id, _ = self.store.save_event(event)
        self.store.finish_analysis(message_id, Candidate(title=content,
            summary=content, evidence=content, priority='immediate', deadline=deadline))
        item_id = self.store.item_for_message(message_id)
        with self.store.connection() as db:
            reminder_id = db.execute('SELECT id FROM reminders WHERE item_id=?', (item_id,)).fetchone()[0]
            db.execute('UPDATE reminders SET due_at=? WHERE id=?',
                       ('2030-01-01T20:00:01+08:00', reminder_id))
        return item_id, reminder_id

    def test_legacy_native_candidate_is_filtered_next_day_without_reanalysis(self):
        notifier = self.notifier()
        sink = RecordingSink()
        for method in ('onebot', 'wechat_db'):
            with self.subTest(method=method):
                item_id, reminder_id = self.legacy_candidate(method=method)
                before = self.store.get_item(item_id)
                self.assertEqual(self.store.eligible_reminders(self.now), [])
                self.assertFalse(notifier._active(reminder_id, self.now))
                self.assertEqual(notifier.poll_once(sink, self.now), 'idle')
                self.assertEqual(sink.messages, [])
                self.assertEqual(self.store.get_item(item_id), before)
        self.assertEqual(len(self.store.list_reminders()), 2)

    def test_original_tomorrow_remains_current_today_but_not_the_following_day(self):
        item_id, reminder_id = self.legacy_candidate('通知：明天签到')
        self.assertEqual([row['item_id'] for row in self.store.eligible_reminders(self.now)], [item_id])
        self.assertTrue(self.notifier()._active(reminder_id, self.now))
        self.assertEqual(self.store.eligible_reminders(self.now + timedelta(days=1)), [])
        self.assertFalse(self.notifier()._active(reminder_id, self.now + timedelta(days=1)))

    def test_explicit_future_deadline_is_not_lost_when_original_message_is_old(self):
        item_id, _ = self.legacy_candidate('通知：1月3日20:00前签到',
            deadline='2030-01-03T20:00:00+08:00')
        self.assertEqual([row['item_id'] for row in self.store.eligible_reminders(self.now)], [item_id])
        sink = RecordingSink()
        self.assertEqual(self.notifier().poll_once(sink, self.now), 'submitted')
        self.assertEqual(len(sink.messages), 1)

    def test_desktop_resume_skips_aged_undated_local_reminder_but_keeps_future_cutoff(self):
        original = '2030-01-02T08:00:00+08:00'
        stale, stale_reminder = self.legacy_candidate('通知：现在请签到',
            method='wechat_db', original=original)
        current, _ = self.legacy_candidate('通知：今天11:00前提交',
            method='wechat_db', original=original, deadline='2030-01-02T11:00:00+08:00')
        self.assertEqual([row['item_id'] for row in self.store.eligible_reminders(self.now)], [current])
        notifier = self.notifier()
        self.assertFalse(notifier._active(stale_reminder, self.now))
        sink = RecordingSink()
        self.assertEqual(notifier.poll_once(sink, self.now), 'submitted')
        self.assertEqual(len(sink.messages), 1)
        self.assertIn('今天11:00前提交', sink.messages[0][0])
        self.assertEqual(notifier.poll_once(sink, self.now), 'idle')
        self.assertEqual(self.store.get_item(stale)['status'], 'new')

    def test_missing_native_original_time_is_not_automatic_but_manual_entry_remains_valid(self):
        self.legacy_candidate('通知：请及时签到', original=None)
        manual_id, _ = self.legacy_candidate('通知：手动添加签到', method='manual', original=None)
        self.assertEqual([row['item_id'] for row in self.store.eligible_reminders(self.now)], [manual_id])
        sink = RecordingSink()
        self.assertEqual(self.notifier().poll_once(sink, self.now), 'submitted')
        self.assertIn('手动添加签到', sink.messages[0][0])

    def test_500_legacy_native_rows_do_not_hide_a_current_reminder(self):
        event = IncomingEvent(platform='qq', source_id='fictional:backlog',
            source_name='虚构旧队列', capture_method='onebot', content='通知：今晚签到',
            original_timestamp='2030-01-01T20:00:00+08:00',
            observed_at='2030-01-01T20:00:01+08:00')
        old = Candidate(title='虚构旧签到', summary=event.content,
                        evidence=event.content, priority='immediate')
        with self.store.connection() as db:
            db.executemany('INSERT INTO messages(id,source_id,event_json,created_at) VALUES(?,?,?,?)',
                [(f'old-m{n}', event.source_id, event.model_dump_json(), '2000-01-01') for n in range(500)])
            db.executemany('INSERT INTO items(id,message_id,candidate_json,created_at,updated_at) VALUES(?,?,?,?,?)',
                [(f'old-i{n}', f'old-m{n}', old.model_dump_json(), '2000-01-01', '2000-01-01') for n in range(500)])
            db.executemany('INSERT INTO reminders(id,item_id,due_at,created_at) VALUES(?,?,?,?)',
                [(f'old-r{n}', f'old-i{n}', '2000-01-01T00:00:00+00:00', '2000-01-01') for n in range(500)])
        item_id, _ = self.legacy_candidate('通知：现在请签到', original=self.now.isoformat())
        self.assertEqual([row['item_id'] for row in self.store.eligible_reminders(self.now)], [item_id])
        state, attempt = self.notifier()._claim(self.now)
        self.assertEqual(state, 'attempt')
        self.assertEqual(attempt['item_id'], item_id)

    def test_production_rechecks_current_day_after_claim_crosses_midnight(self):
        item_id, _ = self.legacy_candidate()
        instants = iter([datetime.fromisoformat('2030-01-01T23:59:59+08:00'),
                         datetime.fromisoformat('2030-01-02T00:00:01+08:00')])
        notifier = self.notifier(clock=lambda: next(instants))
        sink = RecordingSink()
        self.assertEqual(notifier.poll_once(sink), 'cancelled')
        self.assertEqual(sink.messages, [])
        self.assertEqual(self.store.get_item(item_id)['status'], 'new')
        with self.store.connection() as db:
            attempt = db.execute('SELECT status,error_type FROM desktop_notification_attempts').fetchone()
        self.assertEqual(tuple(attempt), ('failed', 'CancelledBeforeSubmit'))

    def test_explicit_snooze_bypasses_validity_but_respects_due_time_and_user_state(self):
        item_id, _ = self.legacy_candidate(original=None, deadline='2000-01-01T00:00:00+00:00')
        until = self.now + timedelta(minutes=5)
        self.store.set_state(item_id, 'snoozed', until.isoformat())
        notifier = self.notifier()
        sink = RecordingSink()
        self.assertEqual(notifier.poll_once(sink, self.now), 'idle')
        self.assertEqual(notifier.poll_once(sink, until), 'submitted')
        self.assertEqual(self.store.get_item(item_id)['status'], 'snoozed')
        self.assertEqual(len(sink.messages), 1)
        self.store.set_state(item_id, 'done')
        self.assertEqual(self.store.eligible_reminders(until), [])

    def corrupted_candidates_with_current_notice(self):
        corrupted = []
        # These are actual malformed/scalar rows, including explicit snoozes.
        # The valid current notice must still get through the same queue.
        for field in ('event_json', 'candidate_json'):
            for payload in ('not-json', '[]', 'null', '"text"', '42'):
                for state in ('new', 'snoozed'):
                    item_id, reminder_id = self.legacy_candidate(original=self.now.isoformat())
                    with self.store.connection() as db:
                        db.execute('UPDATE items SET status=? WHERE id=?', (state, item_id))
                        if field == 'event_json':
                            db.execute('UPDATE messages SET event_json=? WHERE id=(SELECT message_id FROM items WHERE id=?)',
                                       (payload, item_id))
                        else:
                            db.execute('UPDATE items SET candidate_json=? WHERE id=?', (payload, item_id))
                    corrupted.append(reminder_id)
        valid_id, valid_reminder = self.legacy_candidate('通知：当前有效的新签到', original=self.now.isoformat())
        return corrupted, valid_id, valid_reminder

    def test_malformed_persisted_json_does_not_block_eligible_current_notice(self):
        _, valid_id, _ = self.corrupted_candidates_with_current_notice()
        self.assertEqual([row['item_id'] for row in self.store.eligible_reminders(self.now)], [valid_id])

    def test_malformed_persisted_json_does_not_block_claim_of_current_notice(self):
        _, valid_id, _ = self.corrupted_candidates_with_current_notice()
        state, attempt = self.notifier()._claim(self.now)
        self.assertEqual(state, 'attempt')
        self.assertEqual(attempt['item_id'], valid_id)

    def test_malformed_persisted_json_is_inactive_while_current_notice_stays_active(self):
        corrupted, _, valid_reminder = self.corrupted_candidates_with_current_notice()
        notifier = self.notifier()
        for reminder_id in corrupted:
            with self.subTest(reminder_id=reminder_id):
                self.assertFalse(notifier._active(reminder_id, self.now))
        self.assertTrue(notifier._active(valid_reminder, self.now))


if __name__ == '__main__':
    unittest.main()
