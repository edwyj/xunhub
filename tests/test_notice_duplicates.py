import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from xunhub.adapters.onebot import normalize_onebot
from xunhub.desktop_notify import DesktopNotifier
from xunhub.service import HubService
from xunhub.store import Store


class RecordingSink:
    def __init__(self):
        self.messages = []
        self.fail = False

    def submit(self, title, body):
        if self.fail:
            raise OSError('test failure')
        self.messages.append((title, body))


class DuplicateNoticeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name)
        self.store = Store(self.path / 'xunhub.sqlite3')
        self.hub = HubService(self.store)
        self.clock = datetime(2030, 1, 1, 10, tzinfo=timezone.utc)
        self.sink = RecordingSink()
        self.notifier = DesktopNotifier(self.path, clock=lambda: self.clock, throttle_seconds=0)

    def tearDown(self):
        self.temp.cleanup()

    def event(self, message_id, offset=0, group=101, sender=201, account=301, **changes):
        payload = dict(post_type='message', message_type='group', group_id=group,
            user_id=sender, self_id=account, message_id=message_id,
            time=(self.clock + timedelta(seconds=offset)).timestamp(),
            sender={'nickname': '虚构老师'},
            message=[{'type': 'text', 'data': {'text': '通知：请同学们现在完成班级签到，确认签到结果后再离开。'}}])
        value = normalize_onebot(payload, {str(group): '虚构班级群'})
        value.observed_at = self.clock
        for key, field in changes.items():
            setattr(value, key, field)
        return value

    def submit(self, event):
        result = self.hub.ingest(event)
        self.notifier.poll_once(self.sink, now=self.clock)
        return result

    def test_short_repost_retains_both_items_but_submits_once(self):
        first = self.submit(self.event(1))
        second = self.submit(self.event(2, 30))
        self.assertEqual(len(self.sink.messages), 1)
        self.assertEqual(len(self.store.list_items()), 2)
        self.assertEqual(self.store.get_item(second['item_id'])['status'], 'new')
        with self.store.connection() as db:
            suppression = db.execute('SELECT * FROM desktop_notification_suppressions').fetchone()
            representative = db.execute('SELECT item_id FROM reminders WHERE id=?',
                (suppression['representative_reminder_id'],)).fetchone()[0]
        self.assertEqual(representative, first['item_id'])

    def test_scope_sender_account_and_window_do_not_merge_distinct_notices(self):
        self.submit(self.event(1))
        for value in (self.event(2, group=102), self.event(3, sender=202),
                      self.event(4, account=302), self.event(5, 181)):
            self.submit(value)
        self.assertEqual(len(self.sink.messages), 5)

    def test_next_day_same_text_and_late_repost_still_notify(self):
        self.submit(self.event(1))
        self.clock += timedelta(days=1)
        self.submit(self.event(2))
        self.clock += timedelta(seconds=181)
        self.submit(self.event(3, -180))
        self.assertEqual(len(self.sink.messages), 3)

    def test_unknown_sender_reply_and_partial_inputs_do_not_fold(self):
        self.submit(self.event(1))
        unknown = self.event(2)
        unknown.raw.pop('user_id')
        self.submit(unknown)
        self.submit(self.event(3, reply_to='301:previous'))
        self.submit(self.event(4, completeness='partial'))
        self.assertEqual(len(self.sink.messages), 4)

    def test_malformed_identity_cannot_block_other_reminders(self):
        self.submit(self.event(1))
        value = self.event(2)
        value.raw['user_id'] = '9' * 5000
        self.submit(value)
        self.assertEqual(len(self.sink.messages), 2)

    def test_different_at_targets_cannot_be_proved_equal_by_display_text(self):
        for message_id, target in ((1, '701'), (2, '702')):
            payload = self.event(message_id).raw
            payload['message'].insert(0, {'type': 'at', 'data': {'qq': target}})
            value = normalize_onebot(payload, {'101': '虚构班级群'})
            value.observed_at = self.clock
            self.submit(value)
        self.assertEqual(len(self.sink.messages), 2)

    def test_old_representative_with_extreme_timezone_cannot_block_new_notice(self):
        first = self.submit(self.event(1))
        with self.store.connection() as db:
            old = json.loads(db.execute('SELECT event_json FROM messages WHERE id=?', (first['message_id'],)).fetchone()[0])
            old['original_timestamp'] = '0001-01-01T00:00:00+14:00'
            db.execute('UPDATE messages SET event_json=? WHERE id=?', (json.dumps(old), first['message_id']))
        self.submit(self.event(2, 1))
        self.assertEqual(len(self.sink.messages), 2)

    def test_card_title_and_unknown_wechat_sender_are_not_repeat_proof(self):
        self.submit(self.event(1))
        for index in (2, 3):
            value = self.event(index, platform='wechat', source_id='wechat-db:fictional',
                capture_method='wechat_db', completeness='partial',
                raw={'local_type': 49, 'decoded': True, 'card_type': '33', 'card_text_parsed': True})
            self.submit(value)
        self.assertEqual(len(self.sink.messages), 3)

    def test_failed_or_unknown_primary_submission_cannot_suppress_another(self):
        self.sink.fail = True
        self.submit(self.event(1))
        self.sink.fail = False
        self.submit(self.event(2, 1))
        self.assertEqual(len(self.sink.messages), 1)
        self.notifier.poll_once(self.sink, now=self.clock + timedelta(seconds=20))
        self.assertEqual(len(self.sink.messages), 1)
        self.assertEqual(self.notifier.delivery_health()[0], 'ready')

    def test_crashed_unknown_result_does_not_count_as_successful_representative(self):
        self.hub.ingest(self.event(1))
        state, attempt = self.notifier._claim(self.clock)
        self.assertEqual(state, 'attempt')
        self.submit(self.event(2, 1))
        self.assertEqual(len(self.sink.messages), 1)

    def test_fold_survives_restart_and_explicit_snooze_can_notify(self):
        self.submit(self.event(1))
        second = self.submit(self.event(2, 30))
        restarted = DesktopNotifier(self.path, clock=lambda: self.clock, throttle_seconds=0)
        restarted.poll_once(self.sink, now=self.clock)
        self.assertEqual(len(self.sink.messages), 1)
        self.hub.set_state(second['item_id'], 'snoozed', 30)
        restarted.poll_once(self.sink, now=self.clock)
        self.assertEqual(len(self.sink.messages), 2)

    def test_body_has_platform_and_source_without_changing_item_state(self):
        result = self.submit(self.event(1))
        self.assertIn('QQ · 虚构班级群', self.sink.messages[0][1])
        self.assertEqual(self.store.get_item(result['item_id'])['status'], 'new')


if __name__ == '__main__':
    unittest.main()
