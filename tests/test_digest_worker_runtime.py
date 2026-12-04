"""Worker runtime switch tests with a fake digest (no model, no threads left running)."""
import unittest
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch

from time import monotonic
from xunhub.local_digest_worker import DigestWorker
from xunhub.notice_validity import CHINA


class FakeTransport:
    def __init__(self):
        self.discarded = 0

    def discard_dead_child(self):
        self.discarded += 1


class FakeDigest:
    def __init__(self):
        self.transport = FakeTransport()
        self.calls = []

    def run_batch(self, day):
        self.calls.append(day)
        return False

    def recovery_marker(self, previous, today):
        return None


def worker(**kwargs):
    digest = FakeDigest()
    value = DigestWorker(digest, enabled=kwargs.pop('enabled', True), hour=20, **kwargs)
    return value, digest


class EnabledSwitchTests(unittest.TestCase):
    def test_disabling_stops_new_requests_but_keeps_digest_readable(self):
        instance, digest = worker()
        instance.set_enabled(False)
        self.assertFalse(instance.request('2026-11-26'))
        self.assertFalse(instance.enabled)
        self.assertIs(digest.transport, instance.digest.transport)

    def test_disabling_clears_running_state_so_the_day_queues_again(self):
        instance, _ = worker()
        instance._pending.append('2026-11-26')
        instance._states['2026-11-26'] = 'running'
        instance.set_enabled(False)
        instance.set_enabled(True)
        self.assertTrue(instance.request('2026-11-26'))

    def test_status_reports_disabled_after_switch_off(self):
        instance, _ = worker()
        instance.set_enabled(False)
        self.assertEqual(instance.status('2026-11-26'), 'disabled')

    def test_disabled_worker_does_not_start_a_thread(self):
        instance, _ = worker(enabled=False)
        instance.start()
        self.assertIsNone(instance._thread)

    def test_urgent_can_be_replaced_and_cleared(self):
        instance, _ = worker()
        marker = object()
        instance.set_urgent(marker)
        self.assertIs(instance.urgent, marker)
        instance.set_urgent(None)
        self.assertIsNone(instance.urgent)


class ScheduleTests(unittest.TestCase):
    def test_bounded_urgent_burst_before_returning_to_digest(self):
        recorded = []

        def run_urgent():
            recorded.append('urgent')
            return True

        instance, digest = worker(urgent=SimpleNamespace(run_next=run_urgent))

        def run_batch(day):
            recorded.append('digest')
            if recorded.count('digest') == 2:
                instance.stop()
            return True

        digest.run_batch = run_batch
        instance._run()
        self.assertEqual(recorded, ['urgent', 'urgent', 'digest', 'urgent', 'urgent', 'digest'])

    def test_enqueue_records_when_the_day_was_queued(self):
        instance, _ = worker(refresh_hours=5)
        instance._schedule(monotonic())
        self.assertIsNotNone(instance.stats['digest']['last_queued_at'])

    def test_successful_batch_clears_the_resume_marker(self):
        instance, _ = worker()
        instance._detect_sleep(wall=datetime(2026, 11, 27, 8, 0, 0), mono=1000.0)
        instance._detect_sleep(wall=datetime(2026, 11, 27, 8, 5, 0), mono=1000.5)
        self.assertIsNotNone(instance.stats['resumed_at'])
        instance._record('digest', instance.clock(), 'ok')
        self.assertIsNone(instance.stats['resumed_at'])

    def test_schedule_enqueues_when_due_then_waits_for_the_interval(self):
        instance, _ = worker(refresh_hours=5)
        instance._schedule(monotonic())
        self.assertTrue(instance._pending)
        instance._next_due = monotonic() + 3600
        instance._pending.clear()
        instance._schedule(monotonic())
        self.assertFalse(instance._pending)

    def test_setting_refresh_hours_makes_the_next_run_due_soon(self):
        instance, _ = worker(refresh_hours=24)
        instance._next_due = monotonic() + 24 * 3600
        instance.set_refresh_hours(5)
        self.assertEqual(instance.refresh_hours, 5)
        self.assertLessEqual(instance._next_due, monotonic() + 1)

    def test_battery_policy_controls_whether_scheduled_days_wait(self):
        instance, _ = worker(on_battery=lambda: True, battery_policy='defer_scheduled')
        instance._schedule(monotonic())
        self.assertIsNone(instance._ready_day())
        instance.set_battery_policy('keep_running')
        self.assertEqual(instance._ready_day(), instance._pending[0])


class UrgentWaitTests(unittest.TestCase):
    def test_wait_attributes_only_overlap_with_digest_batches(self):
        instance, _ = worker()
        start = datetime(2026, 12, 1, 10, tzinfo=CHINA)

        for begin_seconds, end_seconds in ((0, 5), (8, 16), (20, 23)):
            with patch('xunhub.local_digest_worker._now', return_value=start + timedelta(seconds=end_seconds)):
                instance._record('digest', start + timedelta(seconds=begin_seconds), 'ok')

        instance._record_urgent_wait(start + timedelta(seconds=10), start + timedelta(seconds=24))
        wait = instance.stats['urgent_wait']
        self.assertEqual(wait['last_total_seconds'], 14)
        self.assertEqual(wait['last_digest_seconds'], 9)
        self.assertEqual(wait['last_other_seconds'], 5)

        instance._record_urgent_wait(start + timedelta(seconds=25), start + timedelta(seconds=27))

        wait = instance.stats['urgent_wait']
        self.assertEqual(wait['samples'], 2)
        self.assertEqual(wait['last_total_seconds'], 2)
        self.assertEqual(wait['last_digest_seconds'], 0)
        self.assertEqual(wait['last_other_seconds'], 2)
        self.assertEqual(wait['total_seconds'], 16)
        self.assertEqual(wait['digest_seconds'], 9)

    def test_idle_urgent_poll_does_not_replace_sample(self):
        instance, _ = worker()
        start = datetime(2026, 12, 1, 10, tzinfo=CHINA)
        outcomes = iter((True, False))

        def run_urgent():
            had_candidate = next(outcomes)
            if not had_candidate:
                instance.stop()
            return had_candidate

        instance.set_urgent(SimpleNamespace(run_next=run_urgent, last_wait=(start, start + timedelta(seconds=3))))
        instance._run()
        wait = instance.stats['urgent_wait']
        self.assertEqual(wait['samples'], 1)
        self.assertEqual(wait['last_total_seconds'], 3)
        self.assertEqual(wait['total_seconds'], 3)


class SleepDetectionTests(unittest.TestCase):
    def test_sleep_jump_is_recorded_and_dead_child_discarded(self):
        instance, digest = worker()
        start = datetime(2026, 11, 26, 8, 0, 0)
        instance._detect_sleep(wall=start, mono=1000.0)
        self.assertIsNone(instance.stats['resumed_at'])
        # Sleep suspends monotonic() but not the wall clock.
        instance._detect_sleep(wall=start + timedelta(seconds=300), mono=1000.5)
        self.assertEqual(digest.transport.discarded, 1)
        self.assertIsNotNone(instance.stats['resumed_at'])

    def test_small_jitter_is_not_a_resume(self):
        instance, digest = worker()
        start = datetime(2026, 11, 26, 8, 0, 0)
        instance._detect_sleep(wall=start, mono=1000.0)
        instance._detect_sleep(wall=start + timedelta(seconds=30), mono=1000.5)
        self.assertIsNone(instance.stats['resumed_at'])
        self.assertEqual(digest.transport.discarded, 0)


if __name__ == '__main__':
    unittest.main()
