import unittest
import tempfile
from pathlib import Path
from unittest.mock import patch

from xunhub.window_reader import SnapshotCursor, wait_for_stop, build_ocr_event
from xunhub.config import Settings
from pydantic import ValidationError


class CursorTests(unittest.TestCase):
    def test_ocr_capture_region_rejects_inverted_or_outside_coordinates(self):
        for crop in ((0, .8, 1, .2), (-.1, 0, 1, 1), (0, 0, 1.1, 1)):
            with self.subTest(crop=crop), self.assertRaises(ValidationError):
                Settings(wechat_ocr_regions={'班群': {'crop': crop, 'window_size': [1200, 1400]}})

    def test_ocr_baseline_and_uncertain_change_are_samples_not_live_messages(self):
        for kind in ('baseline', 'uncertain'):
            value = build_ocr_event('测试班群', {'kind': kind, 'content': '通知：请签到'}, 'a' * 64)
            self.assertEqual(value.capture_method, 'wechat_ocr')
            self.assertTrue(value.raw['historical_sample'])
            self.assertIsNone(value.message_id)
            self.assertIsNone(value.original_timestamp)

    def test_ocr_increment_keeps_local_screenshot_evidence_and_unknown_time(self):
        value = build_ocr_event('测试班群', {'kind': 'increment', 'content': '通知：请签到'}, 'a' * 64)
        self.assertFalse(value.raw['historical_sample'])
        self.assertEqual(value.raw['evidence_id'], 'a' * 64)
        self.assertEqual(value.completeness, 'partial')
        self.assertIsNone(value.original_timestamp)

    def test_stop_marker_interrupts_long_poll_wait(self):
        with tempfile.TemporaryDirectory() as directory:
            marker = Path(directory) / 'stop'
            marker.touch()
            with patch('xunhub.window_reader.time.sleep', side_effect=AssertionError('should not sleep')):
                self.assertTrue(wait_for_stop(marker, 30))

    def test_poll_wait_without_stop_marker_finishes(self):
        self.assertFalse(wait_for_stop(None, 0.01))

    def test_first_view_is_baseline_not_new_messages(self):
        cursor = SnapshotCursor()
        self.assertEqual(cursor.new_rows([('1', '旧通知'), ('2', '旧聊天')]), [])
        self.assertEqual(cursor.new_rows([('1', '旧通知'), ('2', '旧聊天'), ('3', '新通知')]), ['新通知'])

    def test_same_text_in_two_distinct_rows_is_not_merged(self):
        cursor = SnapshotCursor()
        cursor.new_rows([('1', '基线')])
        self.assertEqual(cursor.new_rows([('2', '请签到'), ('3', '请签到')]), ['请签到', '请签到'])

    def test_changed_recycled_row_can_be_observed_again(self):
        cursor = SnapshotCursor()
        cursor.new_rows([('1', '旧内容')])
        self.assertEqual(cursor.new_rows([('1', '新通知')]), ['新通知'])

    def test_runtime_ids_are_not_exposed_as_platform_message_ids(self):
        cursor = SnapshotCursor()
        cursor.new_rows([('1', '基线')])
        events = cursor.events([('2', '通知：签到')], '测试群')
        self.assertEqual(len(events), 1)
        self.assertIsNone(events[0].message_id)
        self.assertIsNone(events[0].original_timestamp)
        self.assertEqual(events[0].completeness, 'partial')

    def test_qq_ui_is_not_mislabeled_as_phone_notification(self):
        cursor = SnapshotCursor()
        cursor.new_rows([('1', '基线')])
        events = cursor.events([('2', '通知：签到')], '测试群', platform='qq')
        self.assertEqual(events[0].capture_method, 'qq_ui')
        self.assertTrue(events[0].raw['sample_only'])

    def test_late_media_marker_is_not_silently_lost(self):
        cursor = SnapshotCursor()
        cursor.events([('1', '通知见图片')], '测试群', platform='qq')
        events = cursor.events([('1', '通知见图片')], '测试群', platform='qq', media={'1'})
        self.assertEqual(len(events), 1)
        self.assertEqual(len(events[0].attachments), 1)
        self.assertEqual(cursor.events([('1', '通知见图片')], '测试群', platform='qq', media={'1'}), [])


if __name__ == '__main__':
    unittest.main()
