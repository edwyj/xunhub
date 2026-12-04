import json
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from xunhub.app import create_app
from xunhub.config import Settings
from xunhub.models import IncomingEvent


ORIGINAL = '2026-10-20T12:00:00+08:00'
OBSERVED = '2026-10-20T12:00:03+08:00'
FINISHED = '2026-10-20T04:00:04+00:00'


class MessageTraceTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.app = create_app(Path(self.directory.name), Settings())
        self.store = self.app.state.store
        self.client = TestClient(self.app, base_url='http://127.0.0.1:8765')

    def tearDown(self):
        self.client.close()
        self.directory.cleanup()

    def save(self, external='message', source='fictional:source', reply_to=None, content='通知：请签到'):
        result = self.app.state.hub.ingest(IncomingEvent(
            platform='wechat', source_id=source, source_name='虚构测试群',
            message_id=external, sender='虚构发送人', content=content,
            original_timestamp=ORIGINAL, observed_at=OBSERVED, capture_method='manual',
            completeness='full', reply_to=reply_to,
            raw={'token': 'PRIVATE_RAW_TOKEN', 'self_id': 'PRIVATE_ACCOUNT_ID',
                 'quoted_xml': '<secret>PRIVATE_XML_BODY</secret>'}))
        return result['message_id'], result['item_id']

    def get_trace(self, message_id):
        response = self.client.get(f'/api/messages/{message_id}/trace')
        self.assertEqual(response.status_code, 200)
        return response.json()

    def desktop_schema(self):
        with self.store.connection() as db:
            db.execute('''CREATE TABLE desktop_notification_attempts (
                id TEXT PRIMARY KEY, reminder_id TEXT, channel TEXT, status TEXT,
                attempt_number INTEGER, attempted_at TEXT, submitted_at TEXT,
                retry_after TEXT, error_type TEXT, private_extra TEXT)''')

    def reminder_id(self, item_id):
        with self.store.connection() as db:
            return db.execute('SELECT id FROM reminders WHERE item_id=?', (item_id,)).fetchone()[0]

    def dump(self):
        with self.store.connection() as db:
            return list(db.iterdump())

    def test_api_returns_known_analysis_time_and_only_whitelisted_metadata_without_writes(self):
        message_id, item_id = self.save()
        with self.store.connection() as db:
            if 'analysis_finished_at' not in {r['name'] for r in db.execute('PRAGMA table_info(messages)')}:
                db.execute('ALTER TABLE messages ADD COLUMN analysis_finished_at TEXT')
            db.execute('UPDATE messages SET analysis_finished_at=? WHERE id=?', (FINISHED, message_id))
            saved = db.execute('SELECT created_at FROM messages WHERE id=?', (message_id,)).fetchone()[0]
        before = self.dump()
        trace = self.get_trace(message_id)
        self.assertEqual(trace['message_id'], message_id)
        self.assertEqual(trace['source_name'], '虚构测试群')
        self.assertEqual(trace['platform'], 'wechat')
        self.assertFalse(trace['historical_sample'])
        self.assertEqual((trace['original_at'], trace['observed_at'], trace['saved_at']),
                         (ORIGINAL, OBSERVED, saved))
        self.assertEqual(trace['analysis'], {'status': 'done', 'finished_at': FINISHED, 'error_type': None})
        self.assertEqual(trace['item'], {'id': item_id, 'status': 'new', 'priority': 'immediate'})
        self.assertIsNone(trace['last_user_action_at'])
        self.assertIsNone(trace['reply_to'])
        self.assertEqual(set(trace), {'message_id', 'source_name', 'platform', 'historical_sample',
            'original_at', 'observed_at', 'saved_at', 'analysis', 'item', 'reminders',
            'last_user_action_at', 'reply_to'})
        for secret in ('PRIVATE_RAW_TOKEN', 'PRIVATE_ACCOUNT_ID', 'PRIVATE_XML_BODY',
                       'event_json', 'external_id', 'source_id', '通知：请签到'):
            self.assertNotIn(secret, json.dumps(trace, ensure_ascii=False))
        self.assertEqual(self.dump(), before)

    def test_old_schema_does_not_invent_analysis_completion_time(self):
        message_id, _ = self.save()
        with self.store.connection() as db:
            if 'analysis_finished_at' in {r['name'] for r in db.execute('PRAGMA table_info(messages)')}:
                db.execute('ALTER TABLE messages DROP COLUMN analysis_finished_at')
        self.assertEqual(self.get_trace(message_id)['analysis'],
                         {'status': 'done', 'finished_at': None, 'error_type': None})

    def test_absent_desktop_table_means_unknown_not_no_attempts(self):
        message_id, _ = self.save()
        reminder = self.get_trace(message_id)['reminders'][0]
        self.assertEqual(reminder['status'], 'pending')
        self.assertIsNone(reminder['desktop_attempts'])
        self.assertIsNone(reminder['suppression'])
        self.assertIsNotNone(reminder['due_at'])

    def test_failed_unknown_and_submitted_attempts_preserve_evidence_without_claiming_seen(self):
        message_id, item_id = self.save()
        reminder_id = self.reminder_id(item_id)
        self.desktop_schema()
        with self.store.connection() as db:
            db.executemany('INSERT INTO desktop_notification_attempts VALUES(?,?,?,?,?,?,?,?,?,?)', [
                ('try-1', reminder_id, 'windows_tray', 'failed', 1, ORIGINAL, None, OBSERVED,
                 'OSError', 'PRIVATE_ATTEMPT_EXTRA'),
                ('try-2', reminder_id, 'windows_tray', 'attempt', 2, OBSERVED, None, None,
                 None, 'PRIVATE_ATTEMPT_EXTRA'),
                ('try-3', reminder_id, 'windows_tray', 'submitted', 3, OBSERVED, FINISHED, None,
                 None, 'PRIVATE_ATTEMPT_EXTRA')])
        trace = self.get_trace(message_id)
        attempts = trace['reminders'][0]['desktop_attempts']
        self.assertEqual([a['status'] for a in attempts], ['submitted', 'attempt', 'failed'])
        self.assertEqual(attempts[0]['submitted_at'], FINISHED)
        self.assertIsNone(attempts[1]['submitted_at'])
        self.assertEqual(attempts[2]['error_type'], 'OSError')
        self.assertEqual(set(attempts[0]), {'id', 'status', 'attempt_number', 'attempted_at',
                                         'submitted_at', 'retry_after', 'error_type'})
        self.assertNotIn('PRIVATE_ATTEMPT_EXTRA', json.dumps(trace))
        self.assertNotIn('seen', json.dumps(trace))
        self.assertEqual(trace['item']['status'], 'new')
        self.assertIsNone(trace['last_user_action_at'])

    def test_present_empty_desktop_table_has_known_empty_attempt_list(self):
        message_id, _ = self.save()
        self.desktop_schema()
        self.assertEqual(self.get_trace(message_id)['reminders'][0]['desktop_attempts'], [])

    def test_only_explicit_user_state_change_sets_last_user_action(self):
        message_id, item_id = self.save()
        with self.store.connection() as db:
            db.execute('INSERT INTO item_history VALUES(?,?,?,?,?)',
                       ('content', item_id, 'new', 'content_changed', FINISHED))
        self.assertIsNone(self.get_trace(message_id)['last_user_action_at'])
        self.app.state.hub.set_state(item_id, 'acknowledged')
        with self.store.connection() as db:
            db.execute("UPDATE item_history SET created_at=? WHERE reason='user_state_change'", (OBSERVED,))
            db.execute('INSERT INTO item_history VALUES(?,?,?,?,?)',
                       ('withdrawn', item_id, 'acknowledged', 'candidate_withdrawn', FINISHED))
        trace = self.get_trace(message_id)
        self.assertEqual(trace['last_user_action_at'], OBSERVED)
        self.assertEqual(trace['item']['status'], 'acknowledged')

    def test_missing_message_returns_404(self):
        self.assertEqual(self.client.get('/api/messages/missing/trace').status_code, 404)

    def test_pending_failed_and_unknown_analysis_metadata_remain_distinct(self):
        event = IncomingEvent(platform='manual', source_id='fictional:pending',
                              source_name='虚构测试群', content='尚未整理')
        message_id, _ = self.store.save_event(event)
        trace = self.get_trace(message_id)
        self.assertEqual(trace['analysis'], {'status': 'pending', 'finished_at': None, 'error_type': None})
        self.assertIsNone(trace['item'])
        self.assertEqual(trace['reminders'], [])
        self.store.fail_analysis(message_id, 'ValueError')
        trace = self.get_trace(message_id)
        self.assertEqual(trace['analysis']['status'], 'failed')
        self.assertEqual(trace['analysis']['error_type'], 'ValueError')
        with self.store.connection() as db:
            db.execute('UPDATE messages SET processing_status=? WHERE id=?', ('PRIVATE_STATE', message_id))
        self.assertEqual(self.get_trace(message_id)['analysis']['status'], 'unknown')

    def test_reply_target_requires_exact_external_id_and_same_source(self):
        foreign_id, _ = self.save('42', source='fictional:other', content='通知：外部事项')
        prefix_id, _ = self.save('420', content='通知：相似编号')
        target_id, target_item = self.save('42', content='通知：原事项')
        reply_id, _ = self.save('reply', reply_to='42', content='这条只是回复')
        before = self.dump()
        trace = self.get_trace(reply_id)
        self.assertEqual(trace['reply_to'], {'message_id': target_id, 'item_id': target_item,
            'title': '通知：原事项', 'original_at': ORIGINAL})
        self.assertNotEqual(trace['reply_to']['message_id'], foreign_id)
        self.assertNotEqual(trace['reply_to']['message_id'], prefix_id)
        self.assertIsNone(trace['item'])
        self.assertEqual(trace['reminders'], [])
        self.assertEqual(self.dump(), before)

    def test_reply_target_without_candidate_still_returns_bounded_title_and_message_link(self):
        target_id, target_item = self.save('plain-target', content='普通对话' * 30)
        self.assertIsNone(target_item)
        reply_id, _ = self.save('plain-reply', reply_to='plain-target', content='同意')
        target = self.get_trace(reply_id)['reply_to']
        self.assertEqual(target['message_id'], target_id)
        self.assertIsNone(target['item_id'])
        self.assertEqual(target['title'], '普通对话' * 15)
        self.assertEqual(target['original_at'], ORIGINAL)

    def test_unresolved_reply_is_null_and_lookup_never_changes_target_reminder(self):
        _, target_item = self.save('target')
        reply_id, _ = self.save('reply', reply_to='TARGET', content='取消旧要求')
        before = self.dump()
        self.assertIsNone(self.get_trace(reply_id)['reply_to'])
        self.assertEqual(self.dump(), before)
        with self.store.connection() as db:
            self.assertEqual(db.execute('SELECT status FROM reminders WHERE item_id=?', (target_item,)).fetchone()[0], 'pending')

    def test_suppression_returns_representative_item_even_after_user_done(self):
        _, first_item = self.save('first')
        message_id, second_item = self.save('second')
        first_reminder = self.reminder_id(first_item)
        second_reminder = self.reminder_id(second_item)
        self.app.state.hub.set_state(first_item, 'done')
        with self.store.connection() as db:
            db.execute('''CREATE TABLE desktop_notification_suppressions (
                reminder_id TEXT PRIMARY KEY, representative_reminder_id TEXT,
                reason TEXT, created_at TEXT, private_extra TEXT)''')
            db.execute('INSERT INTO desktop_notification_suppressions VALUES(?,?,?,?,?)',
                (second_reminder, first_reminder, 'same_sender_same_source_short_repost',
                 FINISHED, 'PRIVATE_SUPPRESSION_EXTRA'))
        trace = self.get_trace(message_id)
        self.assertEqual(trace['reminders'][0]['suppression'], {
            'representative_reminder_id': first_reminder, 'representative_item_id': first_item,
            'reason': 'same_sender_same_source_short_repost', 'created_at': FINISHED})
        self.assertEqual(trace['reminders'][0]['status'], 'pending')
        self.assertEqual(trace['item']['status'], 'new')
        self.assertNotIn('PRIVATE_SUPPRESSION_EXTRA', json.dumps(trace))

    def test_bad_legacy_json_and_times_are_unknown_without_echoing_private_values(self):
        for index, bad_json in enumerate(('not-json PRIVATE_LEGACY', '[]', 'null', '{"raw": 5}')):
            message_id, item_id = self.save(f'bad-{index}')
            with self.store.connection() as db:
                db.execute('UPDATE messages SET event_json=?,created_at=?,processing_status=?,processing_error=? WHERE id=?',
                           (bad_json, 'PRIVATE_BAD_TIME', 'failed', 'OSError: PRIVATE_BAD_PATH', message_id))
                db.execute('UPDATE items SET candidate_json=? WHERE id=?', ('[]', item_id))
            trace = self.get_trace(message_id)
            self.assertIsNone(trace['original_at'])
            self.assertIsNone(trace['observed_at'])
            self.assertIsNone(trace['saved_at'])
            self.assertEqual(trace['analysis']['status'], 'failed')
            self.assertIsNone(trace['analysis']['error_type'])
            self.assertIsNone(trace['item']['priority'])
            self.assertEqual(trace['source_name'], '虚构测试群')
            self.assertNotIn('PRIVATE_', json.dumps(trace))

    def test_malformed_optional_tables_and_attempt_values_do_not_break_trace(self):
        message_id, item_id = self.save()
        self.desktop_schema()
        reminder_id = self.reminder_id(item_id)
        with self.store.connection() as db:
            db.execute('INSERT INTO desktop_notification_attempts VALUES(?,?,?,?,?,?,?,?,?,?)',
                ('bad-attempt', reminder_id, 'windows_tray', 'PRIVATE_STATE', 'PRIVATE_NUMBER',
                 'PRIVATE_TIME', '2026-10-20T12:00:00', 'PRIVATE_TIME',
                 'OSError PRIVATE_PATH', 'PRIVATE_EXTRA'))
        attempt = self.get_trace(message_id)['reminders'][0]['desktop_attempts'][0]
        self.assertEqual(attempt['status'], 'unknown')
        for key in ('attempt_number', 'attempted_at', 'submitted_at', 'retry_after', 'error_type'):
            self.assertIsNone(attempt[key])
        with self.store.connection() as db:
            db.execute('DROP TABLE desktop_notification_attempts')
            db.execute('CREATE TABLE desktop_notification_attempts (unrelated TEXT)')
            db.execute('CREATE TABLE desktop_notification_suppressions (unrelated TEXT)')
            db.execute('DROP TABLE item_history')
        trace = self.get_trace(message_id)
        self.assertIsNone(trace['reminders'][0]['desktop_attempts'])
        self.assertIsNone(trace['reminders'][0]['suppression'])
        self.assertIsNone(trace['last_user_action_at'])

    def test_trace_bounds_reminders_and_attempts_to_fifty_each(self):
        message_id, item_id = self.save()
        self.desktop_schema()
        with self.store.connection() as db:
            db.execute('DELETE FROM reminders WHERE item_id=?', (item_id,))
            for number in range(51):
                reminder = f'reminder-{number:02d}'
                db.execute('INSERT INTO reminders VALUES(?,?,?,?,?)', (reminder, item_id, OBSERVED, 'pending', FINISHED))
                db.executemany('INSERT INTO desktop_notification_attempts VALUES(?,?,?,?,?,?,?,?,?,?)', [
                    (f'{reminder}-{attempt}', reminder, 'windows_tray', 'attempt', attempt,
                     OBSERVED, None, None, None, None) for attempt in range(1, 52)])
        reminders = self.get_trace(message_id)['reminders']
        self.assertEqual(len(reminders), 50)
        self.assertTrue(all(len(r['desktop_attempts']) == 50 for r in reminders))


if __name__ == '__main__':
    unittest.main()
