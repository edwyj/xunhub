import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from tests.test_core import event
from xunhub.service import HubService
from xunhub.store import Store


class AnalysisTimestampTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / 'hub.sqlite3'

    def tearDown(self):
        self.temp.cleanup()

    def timestamp(self, store, identifier):
        with store.connection() as db:
            return db.execute('SELECT analysis_finished_at FROM messages WHERE id=?', (identifier,)).fetchone()[0]

    def test_finish_records_actual_completion_and_failure_clears_it(self):
        store = Store(self.path)
        before = datetime.now(timezone.utc)
        result = HubService(store).ingest(event())
        finished = datetime.fromisoformat(self.timestamp(store, result['message_id']))
        self.assertGreaterEqual(finished, before)
        self.assertLessEqual(finished, datetime.now(timezone.utc))
        store.fail_analysis(result['message_id'], 'ExampleFailure')
        self.assertIsNone(self.timestamp(store, result['message_id']))

    def test_old_schema_upgrade_preserves_unknown_time_and_user_data(self):
        with sqlite3.connect(self.path) as db:
            db.execute('CREATE TABLE messages(id TEXT PRIMARY KEY,source_id TEXT,external_id TEXT,event_json TEXT,processing_status TEXT,processing_error TEXT,created_at TEXT)')
            db.execute("INSERT INTO messages VALUES('old','test',NULL,'{}','done',NULL,'2020-01-01T00:00:00Z')")
        db.close()
        store = Store(self.path)
        self.assertIsNone(self.timestamp(store, 'old'))
        Store(self.path)
        self.assertEqual(store.get_message('old')['created_at'], '2020-01-01T00:00:00Z')

    def test_upgraded_pending_evidence_has_no_stale_completion_time(self):
        store = Store(self.path)
        first = event(completeness='partial')
        result = HubService(store).ingest(first)
        self.assertIsNotNone(self.timestamp(store, result['message_id']))
        store.save_event(event('补齐后的通知：请签到', completeness='full'))
        self.assertIsNone(self.timestamp(store, result['message_id']))


if __name__ == '__main__':
    unittest.main()
