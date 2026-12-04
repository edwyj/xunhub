import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from xunhub.analysis import analyze
from xunhub.models import IncomingEvent
from xunhub.service import HubService
from xunhub.store import Store


def event(content='请同学们今晚20:00前完成班级签到', **overrides):
    data = dict(platform='qq', source_id='qq:test', source_name='测试班群',
                message_id='100', sender='测试老师', content=content,
                original_timestamp='2026-10-19T18:00:00+08:00',
                observed_at='2026-10-19T18:00:02+08:00', capture_method='onebot')
    data.update(overrides)
    return IncomingEvent(**data)


class AnalysisTests(unittest.TestCase):
    def test_window_observation_future_absolute_date_is_not_a_confirmed_live_deadline(self):
        content = '通知：请于2030年1月1日20:00前完成签到'
        for method in ('qq_ui', 'wechat_ui', 'wechat_ocr'):
            with self.subTest(method=method):
                result = analyze(event(content, capture_method=method, original_timestamp=None))
                self.assertEqual(result.priority, 'digest')
                self.assertIsNone(result.deadline)
                self.assertEqual(result.deadline_note, '')
                self.assertEqual(result.evidence, content)
                self.assertTrue(any('新观察不等于' in issue for issue in result.uncertainties))

    def test_window_metadata_time_does_not_establish_independent_arrival_freshness(self):
        result = analyze(event('通知：请今天20:00前完成签到', capture_method='qq_ui'))
        self.assertEqual(result.priority, 'digest')
        self.assertIsNone(result.deadline)

    def test_manual_notice_with_original_time_keeps_existing_urgent_behavior(self):
        result = analyze(event(capture_method='manual'))
        self.assertEqual(result.priority, 'immediate')
        self.assertEqual(result.deadline, '2026-10-19T20:00:00+08:00')

    def test_scrolling_old_ocr_history_never_queues_a_fresh_urgent_notice(self):
        from xunhub.ocr_cursor import OCRCursor
        from xunhub.window_reader import build_ocr_event
        cursor = OCRCursor()
        cursor.observe('旧通知第一页开头\n本周学校课程安排提醒\n请同学们核对活动地点\n此前报名登记记录说明')
        observation = cursor.observe('本周学校课程安排提醒\n请同学们核对活动地点\n此前报名登记记录说明\n历史消息：请于昨天晚上完成签到')
        self.assertEqual(observation['kind'], 'increment')
        value = build_ocr_event('测试群', observation, 'a' * 64)
        self.assertEqual(analyze(value).priority, 'digest')
        self.assertTrue(value.raw['sample_only'])

    def test_ocr_screenshot_evidence_does_not_turn_chat_into_candidate(self):
        from xunhub.window_reader import build_ocr_event
        value = build_ocr_event('测试群', {'kind': 'increment', 'content': '今天食堂真好吃'}, 'a' * 64)
        self.assertIsNone(analyze(value))

    def test_ocr_date_is_not_promoted_to_confirmed_deadline(self):
        result = analyze(event('通知：请2026年10月19日20:00前完成签到', capture_method='wechat_ocr', original_timestamp=None))
        self.assertIsNone(result.deadline)
        self.assertTrue(any('OCR' in issue for issue in result.uncertainties))

    def test_signin_has_source_evidence_and_anchored_deadline(self):
        result = analyze(event())
        self.assertEqual(result.priority, 'immediate')
        self.assertEqual(result.deadline, '2026-10-19T20:00:00+08:00')
        self.assertIn('签到', result.evidence)
        self.assertTrue(result.uncertainties)

    def test_chat_is_not_turned_into_task(self):
        self.assertIsNone(analyze(event('今天食堂真好吃')))

    def test_already_completed_signin_is_not_actionable(self):
        self.assertIsNone(analyze(event('我已经签到啦，大家聊会天')))

    def test_cancellation_is_kept_as_notice_not_silently_discarded(self):
        result = analyze(event('通知：今晚签到取消，请勿重复签到'))
        self.assertIsNotNone(result)
        self.assertIn('核对', ' '.join(result.uncertainties))

    def test_tomorrow_is_based_on_original_message_not_processing_day(self):
        result = analyze(event('请明天12:30前提交作业'))
        self.assertEqual(result.deadline, '2026-10-20T12:30:00+08:00')

    def test_missing_original_time_does_not_invent_relative_deadline(self):
        result = analyze(event('请明天12:30前提交作业', original_timestamp=None))
        self.assertIsNone(result.deadline)
        self.assertTrue(any('原消息时间' in x for x in result.uncertainties))

    def test_conflicting_times_are_not_chosen_arbitrarily(self):
        result = analyze(event('通知：原定今晚20:00，可能改到21:00，请等确认'))
        self.assertIsNone(result.deadline)
        self.assertTrue(any('多个时间' in x for x in result.uncertainties))

    def test_ambiguous_attachment_stays_unread(self):
        result = analyze(event('通知：报名要求见附件', completeness='partial',
                               attachments=[dict(kind='file', name='要求.pdf', status='card_only')]))
        self.assertTrue(any('附件' in x for x in result.uncertainties))
        self.assertTrue(any('不完整' in x for x in result.uncertainties))

    def test_attachment_without_text_is_visible_for_review(self):
        result = analyze(event('', attachments=[dict(kind='image', name='通知截图')]))
        self.assertIsNotNone(result)
        self.assertEqual(result.priority, 'digest')
        self.assertTrue(any('附件' in x for x in result.uncertainties))

    def test_historical_visible_sample_does_not_trigger_live_urgent_reminder(self):
        result = analyze(event('通知：请今晚签到', raw={'historical_sample': True}))
        self.assertEqual(result.priority, 'digest')
        self.assertTrue(any('历史样本' in x for x in result.uncertainties))

    def test_signin_start_time_is_not_a_past_deadline(self):
        result = analyze(event('通知：今天18:00开始签到，请尽快完成', observed_at='2026-10-19T18:01:00+08:00'))
        self.assertIsNone(result.deadline)
        self.assertEqual(result.priority, 'immediate')

    def test_relative_deadline_does_not_bind_to_earlier_today(self):
        result = analyze(event('今天发个通知，请明天17:00前提交材料'))
        self.assertEqual(result.deadline, '2026-10-20T17:00:00+08:00')
        self.assertEqual(result.priority, 'immediate')

    def test_activity_date_does_not_replace_registration_deadline(self):
        result = analyze(event('通知：10月21日举办活动，请10月19日20:00前报名'))
        self.assertEqual(result.deadline, '2026-10-19T20:00:00+08:00')
        self.assertEqual(result.priority, 'immediate')


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / 'hub.sqlite3'
        self.store = Store(self.path)
        self.hub = HubService(self.store)

    def tearDown(self):
        self.tmp.cleanup()

    def test_repeated_observed_at_only_changes_do_not_append_evidence(self):
        self.hub.ingest(event())
        self.hub.ingest(event(observed_at='2026-10-19T18:01:00+08:00'))
        with self.store.connection() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM observations').fetchone()[0], 1)

    def test_changed_evidence_is_saved_once_even_when_primary_is_not_upgraded(self):
        self.hub.ingest(event('通知：第一份原文', completeness='full'))
        self.hub.ingest(event('通知：后来不同的原文', completeness='full'))
        self.hub.ingest(event('通知：后来不同的原文', completeness='full', observed_at='2026-10-19T18:02:00+08:00'))
        with self.store.connection() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM observations').fetchone()[0], 2)

    def test_qq_rebuilt_old_signin_row_is_reviewable_without_queueing_fresh_alert(self):
        from xunhub.window_reader import SnapshotCursor
        cursor = SnapshotCursor()
        content = '旧消息记录：请大家及时完成签到'
        cursor.events([('old-runtime-id', content)], '匿名测试群', 'qq')
        observations = cursor.events([('rebuilt-runtime-id', content)], '匿名测试群', 'qq')
        self.assertEqual(len(observations), 1)
        result = self.hub.ingest(observations[0])
        item = self.store.get_item(result['item_id'])
        self.assertEqual(item['priority'], 'digest')
        self.assertIsNone(item['deadline'])
        self.assertEqual(item['evidence'], content)
        self.assertEqual(item['status'], 'new')
        self.assertEqual(self.store.list_reminders(), [])

    def test_dispatch_skips_expired_new_notice_but_keeps_explicit_snooze(self):
        from xunhub.models import Candidate
        clock = datetime(2030, 1, 2, tzinfo=timezone.utc)
        hub = HubService(self.store, analyzer=lambda value: Candidate(title='旧急件', summary='旧急件',
            priority='immediate', deadline='2030-01-01T20:00:00+08:00', evidence=value.content))
        result = hub.ingest(event())
        self.assertEqual(len(self.store.list_reminders()), 1)
        self.assertEqual(self.store.eligible_reminders(clock), [])
        hub.set_state(result['item_id'], 'snoozed', minutes=30)
        self.assertEqual(len(self.store.eligible_reminders(clock)), 1)

    def test_stable_message_id_is_idempotent(self):
        first = self.hub.ingest(event())
        second = self.hub.ingest(event())
        self.assertEqual(first['message_id'], second['message_id'])
        self.assertTrue(second['duplicate'])
        self.assertEqual(len(self.store.list_items()), 1)
        self.assertEqual(len(self.store.list_reminders()), 1)

    def test_no_platform_id_does_not_merge_identical_messages(self):
        self.hub.ingest(event(message_id=None))
        self.hub.ingest(event(message_id=None, sender='另一位老师'))
        self.assertEqual(self.store.message_count(), 2)

    def test_same_id_in_other_group_is_separate(self):
        self.hub.ingest(event())
        self.hub.ingest(event(source_id='qq:other'))
        self.assertEqual(self.store.message_count(), 2)

    def test_more_complete_observation_updates_candidate_without_second_item(self):
        first = self.hub.ingest(event('通知：签到要求稍后补充', completeness='notification_only'))
        self.hub.set_state(first['item_id'], 'acknowledged')
        second = self.hub.ingest(event('通知：今晚20:00前签到', completeness='full'))
        self.assertEqual(first['message_id'], second['message_id'])
        self.assertEqual(len(self.store.list_items()), 1)
        item = self.store.get_item(second['item_id'])
        self.assertIn('20:00', item['evidence'])
        self.assertEqual(item['status'], 'new')
        self.assertEqual(len(self.store.list_reminders()), 1)

    def test_completeness_only_upgrade_preserves_done_state(self):
        first = self.hub.ingest(event(completeness='partial'))
        self.hub.set_state(first['item_id'], 'done')
        self.hub.ingest(event(completeness='full'))
        self.assertEqual(self.store.get_item(first['item_id'])['status'], 'done')
        self.assertEqual(self.store.list_reminders(), [])

    def test_completeness_only_upgrade_preserves_snooze(self):
        first = self.hub.ingest(event(completeness='partial'))
        item = self.hub.set_state(first['item_id'], 'snoozed', minutes=45)
        before = self.store.list_reminders()[0]
        self.hub.ingest(event(completeness='full'))
        after = self.store.get_item(first['item_id'])
        self.assertEqual(after['snoozed_until'], item['snoozed_until'])
        self.assertEqual(self.store.list_reminders()[0]['id'], before['id'])

    def test_missing_time_completed_to_urgent_queues_one_reminder(self):
        first = self.hub.ingest(event('请明天12:30前提交作业', completeness='partial', original_timestamp=None))
        self.assertEqual(self.store.list_reminders(), [])
        full = event('请明天12:30前提交作业', completeness='full')
        self.hub.ingest(full)
        self.hub.ingest(full)
        item = self.store.get_item(first['item_id'])
        self.assertEqual(item['priority'], 'immediate')
        self.assertEqual(item['status'], 'new')
        self.assertEqual(len(self.store.list_reminders()), 1)

    def test_urgent_time_completion_respects_user_states(self):
        for state in ('acknowledged', 'done', 'dismissed', 'snoozed'):
            with self.subTest(state=state):
                first = self.hub.ingest(event('请明天12:30前提交作业', message_id=state, completeness='partial', original_timestamp=None))
                self.hub.set_state(first['item_id'], state, minutes=45)
                before = [(row['id'], row['due_at']) for row in self.store.list_reminders()]
                self.hub.ingest(event('请明天12:30前提交作业', message_id=state, completeness='full'))
                self.assertEqual(self.store.get_item(first['item_id'])['status'], state)
                self.assertEqual([(row['id'], row['due_at']) for row in self.store.list_reminders()], before)

    def test_corrected_original_time_cancels_stale_urgent_reminder(self):
        first = self.hub.ingest(event('请明天12:30前提交作业', completeness='partial'))
        self.assertEqual(len(self.store.list_reminders()), 1)
        self.hub.ingest(event('请明天12:30前提交作业', completeness='full', original_timestamp='2026-10-18T18:00:00+08:00'))
        self.assertEqual(self.store.get_item(first['item_id'])['priority'], 'digest')
        self.assertEqual(self.store.list_reminders(), [])

    def test_non_actionable_fuller_content_withdraws_old_candidate(self):
        first = self.hub.ingest(event('签到', completeness='partial'))
        self.hub.ingest(event('我已经签到啦', completeness='full'))
        item = self.store.get_item(first['item_id'])
        self.assertEqual(item['status'], 'withdrawn')
        self.assertIn('我已经签到啦', item['evidence'])
        self.assertEqual(self.store.list_reminders(), [])

    def test_restore_processes_all_batches_without_failure_starvation(self):
        for index in range(101):
            self.store.save_event(event(message_id=str(index)))
        def partly_broken(value):
            if value.message_id == '0':
                raise RuntimeError('one bad message')
            return analyze(value)
        result = HubService(self.store, analyzer=partly_broken).retry_failed()
        self.assertEqual(result, 100)
        self.assertEqual(self.store.processing_counts(), {'done': 100, 'failed': 1})

    def test_analysis_failure_keeps_raw_message_and_can_retry(self):
        def broken(_):
            raise RuntimeError('analysis unavailable')
        hub = HubService(self.store, analyzer=broken)
        result = hub.ingest(event())
        self.assertEqual(result['processing_status'], 'failed')
        self.assertEqual(self.store.message_count(), 1)
        self.assertEqual(self.hub.retry_failed(), 1)
        self.assertEqual(len(self.store.list_items()), 1)

    def test_state_survives_restart_and_cancels_reminder(self):
        result = self.hub.ingest(event())
        item_id = result['item_id']
        self.hub.set_state(item_id, 'acknowledged')
        reopened = Store(self.path)
        self.assertEqual(reopened.get_item(item_id)['status'], 'acknowledged')
        self.assertEqual(reopened.list_reminders(), [])

    def test_reading_source_does_not_mark_item_acknowledged(self):
        result = self.hub.ingest(event())
        item = self.store.get_item(result['item_id'])
        self.assertEqual(item['status'], 'new')
        self.assertEqual(item['message']['content'], event().content)

    def test_expired_notice_not_queued_as_new_urgent_notification(self):
        result = self.hub.ingest(event(observed_at='2026-10-20T10:00:00+08:00'))
        item = self.store.get_item(result['item_id'])
        self.assertEqual(item['priority'], 'digest')
        self.assertTrue(any('已过' in x for x in item['uncertainties']))
        self.assertEqual(self.store.list_reminders(), [])

    def test_unknown_state_rejected(self):
        result = self.hub.ingest(event())
        with self.assertRaises(ValueError):
            self.hub.set_state(result['item_id'], 'whatever')


if __name__ == '__main__':
    unittest.main()
