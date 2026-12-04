"""Tests for monotonic, immutable daily digest edition numbering."""
from datetime import datetime, timedelta
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from xunhub.local_digest import LocalDigest, SCHEMA, _assign_edition
from xunhub.models import IncomingEvent
from xunhub.monitoring import MonitorRegistry
from xunhub.notice_validity import CHINA
from xunhub.store import Store


class DigestEditionTests(unittest.TestCase):
    def _save_qq_notice(self, store, target, message_id, when, text):
        store.save_event(IncomingEvent(
            message_id=message_id,
            platform='qq',
            capture_method='qq_db',
            source_id=target.source_id,
            source_name=target.name,
            content=text,
            completeness='full',
            original_timestamp=when,
            observed_at=when,
            raw={'account_id': '9000', 'decoded': True, 'msg_type': 2, 'text_complete': True},
        ))

    def test_edition_is_immutable_across_reruns_increments_forward_and_skips_backfill(self):
        with tempfile.TemporaryDirectory() as temp:
            store = Store(Path(temp) / 'hub.sqlite3')
            registry = MonitorRegistry(store)
            registry.seed('qq', '9000', [('group', '1234', '虚构班群')])
            target, = registry.active('qq', '9000')

            day1 = '2026-12-01'
            day2 = '2026-12-02'
            day0 = '2026-11-30'
            t1 = datetime(2026, 12, 1, 15, 0, tzinfo=CHINA)
            t2 = datetime(2026, 12, 2, 15, 0, tzinfo=CHINA)
            t0 = datetime(2026, 11, 30, 15, 0, tzinfo=CHINA)

            self._save_qq_notice(store, target, '1', t1, '通知：明天下午14:00提交实验报告。')
            self._save_qq_notice(store, target, '2', t2, '通知：周五前完成奖学金材料确认。')
            self._save_qq_notice(store, target, '3', t0, '通知：上周班会纪要请查收。')

            clock_now = [t1 + timedelta(hours=1)]
            transport = Mock()
            transport.request_json.side_effect = [
                ({'entries': [{'kind': 'action', 'text': '明天14:00提交实验报告。', 'refs': [1]}]}, {}),
                ({'entries': [{'kind': 'action', 'text': '明天14:00提交实验报告（复跑）。', 'refs': [1]}]}, {}),
                ({'entries': [{'kind': 'action', 'text': '周五前完成奖学金材料确认。', 'refs': [1]}]}, {}),
                ({'entries': [{'kind': 'info', 'text': '上周班会纪要请查收。', 'refs': [1]}]}, {}),
            ]
            digest = LocalDigest(store, {'qq': '9000'}, transport=transport, clock=lambda: clock_now[0])

            # Unsummarized day has no edition.
            self.assertIsNone(digest.view(day1)['edition'])

            # First saved summary on day1 assigns issue 1.
            self.assertTrue(digest.run_batch(day1))
            self.assertEqual(digest.view(day1)['edition'], 1)

            # Re-running the same day (even after deleting local_digest_summaries) keeps issue 1.
            with store.connection() as db:
                db.execute('BEGIN IMMEDIATE')
                db.execute('DELETE FROM local_digest_summaries WHERE day=?', (day1,))
            clock_now[0] = t1 + timedelta(hours=3)
            self.assertTrue(digest.run_batch(day1))
            self.assertEqual(digest.view(day1)['edition'], 1)

            # Newer day gets issue 2; earlier numbered day stays issue 1.
            clock_now[0] = t2 + timedelta(hours=1)
            self.assertTrue(digest.run_batch(day2))
            self.assertEqual(digest.view(day2)['edition'], 2)
            self.assertEqual(digest.view(day1)['edition'], 1)

            # Re-assigning day1 directly or backfilling an older day0 does not allocate or shift issues.
            with store.connection() as db:
                db.execute('BEGIN IMMEDIATE')
                _assign_edition(db, day1, clock_now[0].isoformat())
            self.assertEqual(digest.view(day1)['edition'], 1)
            self.assertEqual(digest.view(day2)['edition'], 2)

            self.assertTrue(digest.run_batch(day0))
            self.assertIsNone(digest.view(day0)['edition'])
            self.assertEqual(digest.view(day1)['edition'], 1)
            self.assertEqual(digest.view(day2)['edition'], 2)

    def test_first_migration_backfills_existing_summary_days_in_chronological_order_once(self):
        with tempfile.TemporaryDirectory() as temp:
            store = Store(Path(temp) / 'hub.sqlite3')
            with store.connection() as db:
                db.executescript(SCHEMA)
                db.execute('BEGIN IMMEDIATE')
                # Insert out of chronological order with multiple jobs on the same day.
                rows = [
                    ('2026-12-03', 'j1', 's1', '{"entries":[],"revisions":{}}', '2026-12-03T10:00:00+08:00'),
                    ('2026-12-01', 'j1', 's1', '{"entries":[],"revisions":{}}', '2026-12-01T21:00:00+08:00'),
                    ('2026-12-01', 'j2', 's2', '{"entries":[],"revisions":{}}', '2026-12-01T18:00:00+08:00'),
                    ('2026-12-02', 'j1', 's1', '{"entries":[],"revisions":{}}', '2026-12-02T09:00:00+08:00'),
                ]
                for row in rows:
                    db.execute('INSERT INTO local_digest_summaries VALUES(?,?,?,?,?)', row)

            digest = LocalDigest(store, {})
            self.assertEqual(digest.view('2026-12-01')['edition'], 1)
            self.assertEqual(digest.view('2026-12-02')['edition'], 2)
            self.assertEqual(digest.view('2026-12-03')['edition'], 3)
            self.assertIsNone(digest.view('2026-11-30')['edition'])

            # Subsequent summary rows for an older day after migration must NOT backfill an edition.
            with store.connection() as db:
                db.execute('BEGIN IMMEDIATE')
                db.execute('INSERT INTO local_digest_summaries VALUES(?,?,?,?,?)',
                           ('2026-11-30', 'j1', 's1', '{"entries":[],"revisions":{}}', '2026-12-03T11:00:00+08:00'))
            digest2 = LocalDigest(store, {})
            self.assertIsNone(digest2.view('2026-11-30')['edition'])
            self.assertEqual(digest2.view('2026-12-01')['edition'], 1)
            self.assertEqual(digest2.view('2026-12-02')['edition'], 2)
            self.assertEqual(digest2.view('2026-12-03')['edition'], 3)


if __name__ == '__main__':
    unittest.main()
