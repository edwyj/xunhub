import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from xunhub.desktop_notify import DesktopNotifier
from xunhub.models import Candidate, IncomingEvent
from xunhub.service import HubService
from xunhub.store import Store
from tests.test_notice_duplicates import RecordingSink


class CachedIntentDeliveryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name)
        self.store = Store(self.path / 'xunhub.sqlite3')
        self.clock = datetime(2030, 1, 1, 10, tzinfo=timezone.utc)
        self.hub = HubService(self.store, analyzer=lambda value: Candidate(
            title='旧规则产生的候选', summary=value.content, evidence=value.content,
            priority='immediate', deadline=(self.clock + timedelta(hours=1)).isoformat()))

    def tearDown(self):
        self.temp.cleanup()

    def ingest(self, content):
        return self.hub.ingest(IncomingEvent(platform='qq', source_id='qq:fictional',
            source_name='虚构班级群', content=content, capture_method='onebot', completeness='full',
            original_timestamp=self.clock, observed_at=self.clock))

    def test_stored_question_and_completion_do_not_bypass_new_delivery_guard(self):
        for content in ('签到在哪里？', '请问还要打卡吗？', '我打卡没有完成', '我已经完成了签到'):
            self.ingest(content)
        self.assertEqual(self.store.eligible_reminders(self.clock), [])
        sink = RecordingSink()
        DesktopNotifier(self.path, clock=lambda: self.clock, throttle_seconds=0).poll_once(sink, now=self.clock)
        self.assertEqual(sink.messages, [])

    def test_user_requested_snooze_bypasses_automatic_intent_filter(self):
        result = self.ingest('签到在哪里？')
        self.hub.set_state(result['item_id'], 'snoozed', 30)
        self.assertEqual(len(self.store.eligible_reminders(self.clock)), 1)

    def test_real_request_keeps_automatic_reminder(self):
        self.ingest('请同学们尽快完成签到')
        self.assertEqual(len(self.store.eligible_reminders(self.clock)), 1)
