"""Fictional notice wording only; no clients, stored conversations or network."""
from dataclasses import FrozenInstanceError
from datetime import datetime, timedelta
import unittest

from xunhub.analysis import analyze
from xunhub.models import IncomingEvent


NOW = datetime.fromisoformat('2030-01-02T18:00:00+08:00')


def event(text, **changes):
    values = dict(platform='qq', source_id='qq:fictional', source_name='虚构通知群',
                  content=text, original_timestamp=NOW, observed_at=NOW,
                  capture_method='onebot', completeness='full')
    values.update(changes)
    return IncomingEvent(**values)


class NoticeIntentTests(unittest.TestCase):
    def test_interface_classifies_without_mutable_result(self):
        from xunhub.notice_intent import classify_notice
        value = classify_notice('请大家现在签到')
        self.assertEqual(value.kind, 'request')
        self.assertTrue(value.reason)
        with self.assertRaises(FrozenInstanceError):
            value.kind = 'question'

    def test_pure_questions_are_reviewable_without_deadline(self):
        for text in ('签到在哪里？', '请问还要打卡吗', '打卡取消了吗',
                     '签到截止今晚20:00吗？', '明天12:00前还需要提交材料吗？'):
            with self.subTest(text=text):
                candidate = analyze(event(text))
                self.assertIsNotNone(candidate)
                self.assertEqual(candidate.priority, 'digest')
                self.assertIsNone(candidate.deadline)
                self.assertEqual(candidate.deadline_note, '')
                self.assertTrue(any('询问' in issue for issue in candidate.uncertainties))

    def test_negative_completion_is_retained_as_failure_not_as_success(self):
        for text in ('我没打卡成功', '我还没有签到', '打卡未完成', '签到失败了'):
            with self.subTest(text=text):
                candidate = analyze(event(text))
                self.assertIsNotNone(candidate)
                self.assertEqual(candidate.priority, 'digest')
                self.assertIsNone(candidate.deadline)
                self.assertTrue(any('反馈' in issue for issue in candidate.uncertainties))

    def test_no_registration_clause_is_not_an_action(self):
        from xunhub.notice_intent import classify_notice
        for text in ('志愿活动无需报名，到场出示学生证即可。', '这次讲座不需要报名。'):
            with self.subTest(text=text):
                self.assertEqual(classify_notice(text).kind, 'ambiguous')
        self.assertEqual(classify_notice('无需报名，仍需签到').kind, 'request')
        self.assertEqual(classify_notice('通知：今天无需签到').kind, 'change')

    def test_true_completion_without_new_request_has_no_candidate(self):
        for text in ('我已经打卡啦', '我签到完了', '打卡成功', '已完成签到',
                     '签到已经完成', '签到成功，谢谢老师'):
            with self.subTest(text=text):
                self.assertIsNone(analyze(event(text)))

    def test_completion_condition_must_not_swallow_a_new_instruction(self):
        for text in ('已打卡者请提交材料', '还没签到者抓紧',
                     '已完成打卡的同学请提交材料', '通知：打卡已完成后还需填报材料',
                     '全体同学：签到已完成后提交材料'):
            with self.subTest(text=text):
                candidate = analyze(event(text))
                self.assertIsNotNone(candidate)
                self.assertEqual(candidate.priority, 'immediate')

    def test_explicit_change_remains_urgent_and_explicitly_requires_review(self):
        for text in ('通知：今晚签到取消，请勿重复签到', '通知：讲座改期到明天',
                     '通知：报名改到明天上午', '更正：签到已完成状态需重新核对'):
            with self.subTest(text=text):
                candidate = analyze(event(text))
                self.assertIsNotNone(candidate)
                self.assertEqual(candidate.priority, 'immediate')
                self.assertTrue(any('变更' in issue or '取消' in issue
                                    for issue in candidate.uncertainties))

    def test_a_question_clause_cannot_hide_a_later_explicit_request(self):
        for text in ('签到在哪里？请大家今晚20:00前完成签到',
                     '我没签到成功怎么办？还没签到的同学请抓紧签到',
                     '打卡取消了吗？通知：请大家照常打卡'):
            with self.subTest(text=text):
                candidate = analyze(event(text))
                self.assertIsNotNone(candidate)
                self.assertEqual(candidate.priority, 'immediate')
        self.assertEqual(analyze(event('签到在哪里？请大家今晚20:00前完成签到')).deadline,
                         '2030-01-02T20:00:00+08:00')

    def test_later_question_does_not_downgrade_an_earlier_request(self):
        result = analyze(event('请大家现在签到。有人没找到入口吗？'))
        self.assertIsNotNone(result)
        self.assertEqual(result.priority, 'immediate')

    def test_announced_cutoff_after_completion_keeps_new_material_requirement(self):
        from xunhub.notice_intent import classify_notice
        text = '我已打卡成功，通知：今晚20:00前提交材料'
        self.assertEqual(classify_notice(text).kind, 'request')
        result = analyze(event(text))
        self.assertIsNotNone(result)
        self.assertEqual(result.priority, 'immediate')
        self.assertEqual(result.deadline, '2030-01-02T20:00:00+08:00')

    def test_embedded_whether_or_how_does_not_replace_the_main_command(self):
        from xunhub.notice_intent import classify_notice
        for text in ('请大家今晚20:00前核对是否完成签到',
                     '已完成签到的同学请在今晚20:00前说明如何提交材料'):
            with self.subTest(text=text):
                self.assertEqual(classify_notice(text).kind, 'request')
                result = analyze(event(text))
                self.assertIsNotNone(result)
                self.assertEqual(result.priority, 'immediate')
                self.assertEqual(result.deadline, '2030-01-02T20:00:00+08:00')

    def test_colloquial_cancel_questions_are_not_definite_changes(self):
        from xunhub.notice_intent import classify_notice
        for text in ('打卡是不是取消了', '签到取消了没'):
            with self.subTest(text=text):
                self.assertEqual(classify_notice(text).kind, 'question')
                result = analyze(event(text))
                self.assertIsNotNone(result)
                self.assertEqual(result.priority, 'digest')
                self.assertIsNone(result.deadline)

    def test_negative_completion_variants_remain_reviewable_feedback(self):
        from xunhub.notice_intent import classify_notice
        for text in ('打卡没有完成', '签到未能完成'):
            with self.subTest(text=text):
                self.assertEqual(classify_notice(text).kind, 'feedback')
                result = analyze(event(text))
                self.assertIsNotNone(result)
                self.assertEqual(result.priority, 'digest')
                self.assertIsNone(result.deadline)

    def test_completed_with_le_before_action_does_not_create_a_new_notice(self):
        from xunhub.notice_intent import classify_notice
        text = '我已经完成了签到'
        self.assertEqual(classify_notice(text).kind, 'feedback')
        self.assertIsNone(analyze(event(text)))

    def test_question_cancel_and_definite_cancel_have_distinct_intent(self):
        from xunhub.notice_intent import classify_notice
        self.assertEqual(classify_notice('打卡取消了吗').kind, 'question')
        self.assertEqual(classify_notice('通知：打卡取消').kind, 'change')
        self.assertEqual(classify_notice('我没打卡成功').kind, 'feedback')
        self.assertEqual(classify_notice('已打卡者请提交材料').kind, 'request')

    def test_existing_history_window_and_native_time_guards_still_win(self):
        for changes in ({'raw': {'historical_sample': True}}, {'capture_method': 'wechat_ocr'},
                        {'original_timestamp': NOW - timedelta(days=1)}):
            with self.subTest(changes=changes):
                self.assertEqual(analyze(event('通知：今晚签到取消', **changes)).priority, 'digest')

    def test_wechat_type_and_card_guards_still_win(self):
        for raw in ({'decoded': False, 'local_type': 1},
                    {'decoded': True, 'local_type': 49, 'card_type': '57', 'card_text_parsed': False}):
            result = analyze(event('请大家今晚20:00前签到', capture_method='wechat_db',
                                   platform='wechat', raw=raw))
            self.assertEqual(result.priority, 'digest')
            self.assertIsNone(result.deadline)
        result = analyze(event('请大家今晚20:00前签到', capture_method='wechat_db', platform='wechat',
            raw={'decoded': True, 'local_type': 49, 'card_type': '33', 'card_text_parsed': True}))
        self.assertEqual(result.priority, 'immediate')
        self.assertIsNone(result.deadline)

    def test_short_visible_card_and_unrelated_chat_keep_previous_baseline(self):
        self.assertEqual(analyze(event('今日打卡', capture_method='wechat_db', platform='wechat',
            raw={'decoded': True, 'local_type': 49, 'card_type': '33', 'card_text_parsed': True})).priority,
            'immediate')
        self.assertIsNone(analyze(event('今天食堂真好吃')))
