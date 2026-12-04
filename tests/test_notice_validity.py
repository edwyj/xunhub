import json
import tempfile
import unittest
from pathlib import Path

from xunhub.analysis import analyze
from xunhub.models import IncomingEvent
from xunhub.store import Store


def notice(content, original='2026-10-19T18:00:00+08:00',
           observed='2026-10-20T08:00:00+08:00', method='onebot', raw=None):
    metadata = {'decoded': True, 'local_type': 1} if method == 'wechat_db' else {}
    metadata.update(raw or {})
    return IncomingEvent(platform='wechat' if method == 'wechat_db' else 'qq',
        source_id='fictional:notice', source_name='虚构通知群', message_id='fictional-1',
        content=content, original_timestamp=original, observed_at=observed,
        capture_method=method, completeness='full', raw=metadata)


class NoticeValidityTests(unittest.TestCase):
    def test_yesterday_tonight_and_undated_urgent_notice_are_digest(self):
        for method in ('onebot', 'wechat_db'):
            for text in ('通知：请今晚签到', '紧急通知：请尽快签到'):
                with self.subTest(method=method, text=text):
                    candidate = analyze(notice(text, method=method))
                    self.assertEqual(candidate.priority, 'digest')
                    self.assertIsNone(candidate.deadline)
                    self.assertTrue(any('核对' in issue for issue in candidate.uncertainties))

    def test_tomorrow_binds_to_original_day_without_inventing_clock(self):
        candidate = analyze(notice('通知：请明天签到'))
        self.assertEqual(candidate.priority, 'immediate')
        self.assertIsNone(candidate.deadline)
        expired = analyze(notice('通知：请明天签到', observed='2026-10-21T08:00:00+08:00'))
        self.assertEqual(expired.priority, 'digest')
        self.assertIsNone(expired.deadline)

    def test_just_crossing_chinese_midnight_is_not_a_duration_threshold(self):
        old = analyze(notice('通知：请今晚签到', original='2026-10-19T23:59:59+08:00',
                             observed='2026-10-19T16:00:01+00:00'))
        self.assertEqual(old.priority, 'digest')
        same_day = analyze(notice('通知：请今晚签到', original='2026-10-20T00:00:00+08:00',
                                  observed='2026-10-20T23:59:59+08:00'))
        self.assertEqual(same_day.priority, 'immediate')

    def test_conflicting_or_invalid_dates_do_not_choose_one_for_backfill(self):
        for content in ('通知：明天讲座，今晚签到', '通知：请2月30日签到'):
            with self.subTest(content=content):
                self.assertEqual(analyze(notice(content)).priority, 'digest')

    def test_explicit_future_cutoff_survives_old_original_or_missing_original(self):
        for original in ('2026-10-19T18:00:00+08:00', None):
            with self.subTest(original=original):
                candidate = analyze(notice('通知：请2026年10月21日12:00前完成签到', original=original))
                self.assertEqual(candidate.priority, 'immediate')
                self.assertEqual(candidate.deadline, '2026-10-21T12:00:00+08:00')

    def test_date_only_future_requirement_is_not_given_a_fictional_cutoff(self):
        candidate = analyze(notice('通知：请10月21日签到'))
        self.assertEqual(candidate.priority, 'immediate')
        self.assertIsNone(candidate.deadline)

    def test_native_missing_original_and_future_original_need_review(self):
        for original in (None, '2026-10-21T08:00:00+08:00'):
            with self.subTest(original=original):
                candidate = analyze(notice('通知：请及时签到', original=original))
                self.assertEqual(candidate.priority, 'digest')

    def test_deadline_equal_to_observation_is_expired(self):
        candidate = analyze(notice('通知：请明天12:00前签到', observed='2026-10-20T12:00:00+08:00'))
        self.assertEqual(candidate.priority, 'digest')

    def test_historical_sample_with_future_cutoff_stays_digest(self):
        candidate = analyze(notice('通知：请2026年10月21日12:00前签到',
                                   raw={'historical_sample': True}))
        self.assertEqual(candidate.priority, 'digest')

    def test_manual_entry_keeps_existing_behavior(self):
        candidate = analyze(notice('通知：请及时签到', original=None, method='manual'))
        self.assertEqual(candidate.priority, 'immediate')

    def test_same_day_delayed_local_notice_without_current_evidence_goes_to_digest(self):
        original = '2026-10-20T08:00:00+08:00'
        observed = '2026-10-20T10:00:00+08:00'
        for method in ('wechat_db', 'qq_db'):
            with self.subTest(method=method):
                raw = {'decoded': True, 'text_complete': True, 'msg_type': 2}
                delayed = analyze(notice('通知：现在请签到', original, observed, method, raw))
                current = analyze(notice('通知：请今天12:00前完成签到', original, observed, method, raw))
                self.assertEqual(delayed.priority, 'digest')
                self.assertTrue(any('补入' in note for note in delayed.uncertainties))
                self.assertEqual(current.priority, 'immediate')

    def test_malformed_persisted_fields_cannot_break_query_or_become_current(self):
        event = json.loads(notice('通知：明天签到').model_dump_json())
        candidate = {'priority': 'immediate', 'deadline': None}
        now = '2026-10-20T08:00:00+08:00'
        rows = []
        for deadline in ([], {}, False, 0):
            rows.append((json.dumps(event), json.dumps({**candidate, 'deadline': deadline}), now))
        rows.extend([
            ('not-json', json.dumps(candidate), now),
            (json.dumps([]), json.dumps(candidate), now),
            (json.dumps(event), 'not-json', now),
            (json.dumps({**event, 'original_timestamp': '2026-10-19T18:00:00'}), json.dumps(candidate), now),
            (json.dumps({**event, 'content': None}), json.dumps(candidate), now),
            (json.dumps(event), json.dumps(candidate), '2026-10-20T08:00:00'),
        ])
        rows.append((json.dumps(event), json.dumps(candidate), now))
        with tempfile.TemporaryDirectory() as directory:
            store = Store(Path(directory) / 'fictional.sqlite3')
            with store.connection() as db:
                results = [db.execute('SELECT xunhub_reminder_current(?,?,?)', row).fetchone()[0]
                           for row in rows]
        self.assertEqual(results, [0] * 10 + [1])

    def test_future_deadline_does_not_validate_corrupt_native_message_fields(self):
        from xunhub.notice_validity import automatic_reminder_current
        candidate = json.dumps({'priority': 'immediate', 'deadline': '2026-10-21T12:00:00+08:00'})
        event = json.loads(notice('通知：请签到').model_dump_json())
        for content in (None, [], {}, 17):
            with self.subTest(content=content):
                self.assertEqual(automatic_reminder_current(json.dumps({**event, 'content': content}),
                    candidate, '2026-10-20T08:00:00+08:00'), 0)
        self.assertEqual(automatic_reminder_current(json.dumps({**event, 'original_timestamp': 'not-a-time'}),
            candidate, '2026-10-20T08:00:00+08:00'), 0)


if __name__ == '__main__':
    unittest.main()
