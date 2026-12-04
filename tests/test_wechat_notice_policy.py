"""Fictional visible card bodies and persisted legacy candidates only."""
import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from xunhub.analysis import analyze
from xunhub.desktop_notify import DesktopNotifier
from xunhub.models import Candidate, IncomingEvent
from xunhub.service import HubService
from xunhub.store import Store
import xunhub.notice_validity as policy


NOW = datetime.fromisoformat('2030-01-02T10:00:00+08:00')


def event(text='通知：请今晚签到', *, raw=None, original=None):
    return IncomingEvent(platform='wechat', source_id='wechat-db:fictional',
        source_name='虚构班群', content=text, capture_method='wechat_db',
        completeness='full', original_timestamp=original or NOW,
        observed_at=NOW, raw=raw if raw is not None else {'decoded': True, 'local_type': 1})


def card(kind='33', **changes):
    return dict(decoded=True, local_type=49, card_type=kind, card_text_parsed=True, **changes)


class WechatAutomaticPolicyTests(unittest.TestCase):
    def test_only_explicit_decoded_text_and_reviewed_visible_cards_are_automatic(self):
        self.assertTrue(hasattr(policy, 'wechat_automatic_text'), 'missing shared WeChat automatic gate')
        for raw in [{'decoded': True, 'local_type': 1},
                    {'decoded': True, 'local_type': (12 << 32) | 1},
                    *(card(kind) for kind in ('5', '33', '36'))]:
            with self.subTest(raw=raw):
                self.assertTrue(policy.wechat_automatic_text(raw))

    def test_coercible_flags_and_unreviewed_types_cannot_pass_the_gate(self):
        self.assertTrue(hasattr(policy, 'wechat_automatic_text'), 'missing strict WeChat automatic gate')
        invalid = [None, [], {}, {'local_type': 1}]
        invalid += [dict(decoded=value, local_type=1) for value in (False, 1, 'true', None)]
        invalid += [dict(decoded=True, local_type=value) for value in (True, 1.0, '1', -1, 10000)]
        invalid += [dict(decoded=True, local_type=49, card_type=value, card_text_parsed=True)
                    for value in (5, 33, '57', '19', '', None)]
        invalid += [dict(decoded=True, local_type=49, card_type='33', card_text_parsed=value)
                    for value in (False, 1, 'true', None)]
        for raw in invalid:
            with self.subTest(raw=raw):
                self.assertFalse(policy.wechat_automatic_text(raw))

    def test_visible_checkin_cards_are_urgent_without_confirming_a_deadline(self):
        for kind in ('5', '33', '36'):
            with self.subTest(kind=kind):
                candidate = analyze(event('今日打卡', raw=card(kind)))
                self.assertIsNotNone(candidate)
                self.assertEqual(candidate.priority, 'immediate')
                self.assertIsNone(candidate.deadline)
                self.assertEqual(candidate.deadline_note, '')
                self.assertTrue(any('卡片' in issue and '核对' in issue for issue in candidate.uncertainties))

    def test_card_visible_cutoff_is_not_promoted_to_a_confirmed_requirement(self):
        for text, priority in [('通知：请明天12:00前完成签到', 'immediate'),
                               ('通知：请明天12:00前报名', 'digest')]:
            with self.subTest(text=text):
                candidate = analyze(event(text, raw=card()))
                self.assertEqual(candidate.priority, priority)
                self.assertIsNone(candidate.deadline)
                self.assertEqual(candidate.deadline_note, '')

    def test_checkin_completion_chat_is_ignored_but_new_instruction_is_kept(self):
        for text in ('我已经打卡啦', '我打卡了', '已打卡'):
            with self.subTest(text=text):
                self.assertIsNone(analyze(event(text)))
        instruction = analyze(event('请大家现在打卡'))
        self.assertIsNotNone(instruction)
        self.assertEqual(instruction.priority, 'immediate')

    def test_explicit_completion_orders_never_create_an_item_or_automatic_reminder(self):
        with tempfile.TemporaryDirectory() as folder:
            store = Store(Path(folder) / 'xunhub.sqlite3')
            hub = HubService(store)
            for action in ('签到', '打卡'):
                for text in (action + '已完成', '已完成' + action, action + '成功',
                             action + '已经完成', '已经完成' + action):
                    with self.subTest(text=text):
                        self.assertIsNone(analyze(event(text)))
                        hub.ingest(event(text))
            self.assertEqual(store.list_items(), [])
            self.assertEqual(store.eligible_reminders(NOW), [])

    def test_completion_text_with_a_new_instruction_or_correction_is_still_a_candidate(self):
        for text in ('已完成打卡的同学请提交材料', '通知：打卡已完成后还需填报材料',
                     '取消：打卡成功提示有误', '更正：签到已完成状态需重新核对',
                     '全体同学：签到已完成后提交材料'):
            with self.subTest(text=text):
                self.assertIsNotNone(analyze(event(text)))

    def test_untrusted_decoding_and_reference_xml_stay_digest_without_deadline(self):
        variants = [{}, {'decoded': False, 'local_type': 1},
                    {'decoded': 1, 'local_type': 1}, {'decoded': 'true', 'local_type': 1},
                    {'decoded': True, 'local_type': True}, card('57'), card('unknown')]
        text = '<appmsg><title>收到</title><refermsg>通知：请明天12:00前签到</refermsg></appmsg>'
        for raw in variants:
            with self.subTest(raw=raw):
                candidate = analyze(event(text, raw=raw))
                self.assertEqual(candidate.priority, 'digest')
                self.assertIsNone(candidate.deadline)
                self.assertTrue(any('核对' in issue for issue in candidate.uncertainties))

    def test_system_and_sticker_metadata_cannot_create_an_action_candidate(self):
        for kind in (47, 10000, 11000):
            with self.subTest(kind=kind):
                self.assertIsNone(analyze(event('虚构系统通知：有人修改了签到群名',
                    raw={'decoded': True, 'local_type': kind})))

    def test_card_dates_still_bind_to_original_sending_day(self):
        yesterday = NOW - timedelta(days=1)
        old = analyze(event('今晚打卡', raw=card(), original=yesterday))
        today = analyze(event('明天打卡', raw=card(), original=yesterday))
        self.assertIsNotNone(old)
        self.assertIsNotNone(today)
        self.assertEqual(old.priority, 'digest')
        self.assertEqual(today.priority, 'immediate')

    def test_legacy_future_deadline_does_not_bypass_strict_metadata_or_renew_a_card(self):
        candidate = json.dumps({'priority': 'immediate', 'deadline': '2030-01-03T12:00:00+08:00'})
        variants = [{}, {'decoded': 1, 'local_type': 1}, card('57'), card('unknown')]
        for raw in variants:
            with self.subTest(raw=raw):
                self.assertEqual(policy.automatic_reminder_current(event(raw=raw).model_dump_json(),
                    candidate, NOW.isoformat()), 0)
        self.assertEqual(policy.automatic_reminder_current(
            event('打卡', raw=card(), original=NOW - timedelta(days=1)).model_dump_json(),
            candidate, NOW.isoformat()), 0)

    def test_legacy_reference_candidate_is_blocked_at_every_delivery_stage_but_snooze_is_preserved(self):
        with tempfile.TemporaryDirectory() as folder:
            store = Store(Path(folder) / 'xunhub.sqlite3')
            raw_event = event('通知：请明天12:00前签到', raw=card('57'))
            message_id, _ = store.save_event(raw_event)
            store.finish_analysis(message_id, Candidate(title='虚构旧引用候选', summary=raw_event.content,
                evidence=raw_event.content, priority='immediate', deadline='2030-01-03T12:00:00+08:00'))
            item_id = store.item_for_message(message_id)
            with store.connection() as db:
                reminder_id = db.execute('SELECT id FROM reminders WHERE item_id=?', (item_id,)).fetchone()[0]
                db.execute('UPDATE reminders SET due_at=? WHERE id=?', (NOW.isoformat(), reminder_id))
            notifier = DesktopNotifier(folder, clock=lambda: NOW)
            try:
                self.assertEqual(store.eligible_reminders(NOW), [])
                self.assertEqual(notifier._claim(NOW), ('idle', None))
                self.assertFalse(notifier._active(reminder_id, NOW))
                store.set_state(item_id, 'snoozed', NOW.isoformat())
                snoozed = store.eligible_reminders(NOW)
                self.assertEqual(len(snoozed), 1)
                self.assertTrue(notifier._active(snoozed[0]['id'], NOW))
            finally:
                notifier.stop()


if __name__ == '__main__':
    unittest.main()
