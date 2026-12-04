from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from xunhub.local_digest import LocalDigest
from xunhub.local_urgent import LocalUrgent, _iso
from xunhub.models import Candidate, IncomingEvent
from xunhub.monitoring import MonitorRegistry
from xunhub.notice_validity import CHINA
from xunhub.store import Store


class LocalUrgentPriorityTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store = Store(Path(directory.name) / 'test.sqlite3')
        registry = MonitorRegistry(self.store)
        registry.seed('qq', '9000', [('group', '1234', 'A 课程群'), ('group', '5678', 'B 课程群')])
        self.targets = {target.target_id: target for target in registry.active('qq', '9000')}
        self.now = datetime(2026, 12, 1, 10, tzinfo=CHINA)
        self.digest = LocalDigest(self.store, {'qq': '9000'}, model='test', clock=lambda: self.now)
        for target in self.targets.values():
            self.digest.preferences(target.source_id, '本班学生', '')
        self.urgent = LocalUrgent(self.digest, 'observe')

    def add(self, target_id, message_id, deadline, *, age=10, analysis_delay=0):
        target = self.targets[target_id]
        arrival = self.now - timedelta(seconds=age)
        text = f'今天9:50开放上传，请全班今天{deadline}前提交实验报告。'
        event = IncomingEvent(platform='qq', source_id=target.source_id, source_name=target.name,
                              message_id=message_id, capture_method='qq_db', completeness='full',
                              content=text, original_timestamp=arrival, observed_at=arrival,
                              raw={'account_id': '9000', 'decoded': True, 'msg_type': 2, 'text_complete': True})
        with patch('xunhub.store.now_iso', return_value=_iso(arrival)):
            row, _ = self.store.save_event(event)
        analyzed_at = arrival + timedelta(seconds=analysis_delay)
        with patch('xunhub.store.now_iso', return_value=_iso(analyzed_at)):
            self.store.finish_analysis(row, Candidate(title='实验报告', summary=text, evidence=text,
                                                       priority='digest'))

    def test_deadline_can_outrank_source_order(self):
        self.add('1234', 'first', '10:45')
        self.add('5678', 'sooner', '10:01')
        self.assertEqual(self.urgent._next(self.now).event.message_id, 'sooner')

    def test_real_cutoff_takes_priority_over_a_nearly_expired_candidate(self):
        self.add('1234', 'newer', '10:01')
        self.add('1234', 'waiting', '10:45', age=290)
        self.assertEqual(self.urgent._next(self.now).event.message_id, 'newer')

    def test_older_candidate_goes_first_with_the_same_cutoff(self):
        self.add('1234', 'newer', '10:45')
        self.add('5678', 'waiting', '10:45', age=30)
        self.assertEqual(self.urgent._next(self.now).event.message_id, 'waiting')

    def test_time_ready_for_check_breaks_ties_when_analysis_finishes_late(self):
        self.add('1234', 'first_observed', '10:45', age=30, analysis_delay=26)
        self.add('5678', 'first_ready', '10:45', age=10)
        self.assertEqual(self.urgent._next(self.now).event.message_id, 'first_ready')

    def test_past_cutoff_and_expired_freshness_still_disqualify(self):
        self.add('1234', 'expired', '09:59')
        self.add('1234', 'old', '10:01', age=300)
        self.add('5678', 'valid', '10:03')
        self.assertEqual(self.urgent._next(self.now).event.message_id, 'valid')

    def test_wait_begins_after_rule_analysis_and_empty_poll_clears_its_sample(self):
        self.add('1234', 'ready', '10:03', age=20, analysis_delay=8)
        with patch('xunhub.local_urgent.judge_urgent', return_value=None):
            self.assertTrue(self.urgent.run_next())
            self.assertEqual(self.urgent.last_wait, (self.now - timedelta(seconds=12), self.now))
            self.assertFalse(self.urgent.run_next())
            self.assertIsNone(self.urgent.last_wait)
