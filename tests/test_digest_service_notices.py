from datetime import datetime, timedelta
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from tests.test_qq_database_adapter import body as qq_body, row as qq_row, text as qq_text
from xunhub.adapters.qq_database import normalize_qq_database
from xunhub.adapters.wechat_db import normalize_wechat_db
from xunhub.digest_policy import campus_service_notice, named_assignment_addendum
from xunhub.local_digest import LocalDigest, _scope
from xunhub.models import IncomingEvent
from xunhub.monitoring import MonitorRegistry
from xunhub.notice_validity import CHINA
from xunhub.store import Store


class DigestServiceNoticeTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.store = Store(Path(temporary.name) / 'hub.sqlite3')
        registry = MonitorRegistry(self.store)
        registry.seed('qq', '9000', [('group', '1234', '交易群'), ('group', '5678', '另一个群')])
        self.target, self.other = sorted(registry.active('qq', '9000'), key=lambda target: target.target_id)
        self.clock = datetime(2026, 11, 10, 10, tzinfo=CHINA)
        self.day = self.clock.date().isoformat()
        self.transport = Mock()
        self.transport.request_json.return_value = {'entries': []}, {}
        self.digest = LocalDigest(self.store, {'qq': '9000'}, transport=self.transport, clock=lambda: self.clock)

    def add(self, target, number, text):
        self.store.save_event(IncomingEvent(
            platform='qq', source_id=target.source_id, source_name=target.name,
            message_id=str(number), capture_method='qq_db', completeness='full',
            content=text, original_timestamp=self.clock, observed_at=self.clock,
            raw={'account_id': '9000', 'decoded': True, 'msg_type': 2, 'text_complete': True}))

    def test_service_notice_survives_empty_model(self):
        notice = '帮转后勤通知：明天8:00至12:00宿舍东区停水，请东区住宿同学提前储水。'
        self.add(self.target, 1, notice)
        self.assertTrue(self.digest.run_batch(self.day))
        entries = self.digest.view(self.day)['entries']
        self.assertEqual([(entry['kind'], entry['text']) for entry in entries], [('info', notice)])
        for text in ('后勤通知：宿舍东区明天可能8:00停水。', '后勤通知：宿舍东区明天停水。',
                     '室友说宿舍东区明天8:00停水。', '后勤通知：宿舍东区明天8:00会停水吗？'):
            self.assertFalse(campus_service_notice(text), text)

    def test_group_summary_keeps_course_logistics_and_practical_tips_without_chatter(self):
        assignment = '下周五统一交第三章的作业。'
        tip = '建议先到校医院服务台挂号，记得带校园卡。'
        chatter = '大家的生日蛋糕用的是什么奶油啊'
        for number, content in enumerate((assignment, tip, chatter), 1):
            self.add(self.target, number, content)

        def noisy_model(request):
            rows = json.loads(request['messages'][1]['content'])['messages']
            return {'entries': [dict(kind='info', text=row['text'], refs=[row['id']]) for row in rows]}, {}

        self.transport.request_json.side_effect = noisy_model
        self.assertTrue(self.digest.run_batch(self.day))
        expected = [assignment, '群友经验：' + tip]
        self.assertCountEqual([row['text'] for row in self.digest.view(self.day)['entries']], expected)

        # An older model may already have saved the chat as a topic.
        with self.store.connection() as db:
            _, messages = self.digest._state(db, self.day, self.clock)
            noise = next(message for message in messages if message.text == chatter)
            record = json.loads(db.execute('SELECT result FROM local_digest_summaries').fetchone()[0])
            record['entries'].append(dict(kind='info', text=chatter, evidence_ids=[noise.id]))
            record['revisions'][noise.id] = noise.evidence_revision
            db.execute('UPDATE local_digest_summaries SET result=?', (json.dumps(record),))
        self.assertCountEqual([row['text'] for row in self.digest.view(self.day)['entries']], expected)

    def test_prioritizes_a_service_notice_and_then_reads_ordinary_chat_together(self):
        ordinary = ['志愿者活动照片发到群相册了吗？', '已经放进十月活动的相册了。']
        notice = '后勤通知：明天8:00至12:00宿舍东区停水，请东区住宿同学提前储水。'
        for index, message in enumerate(ordinary):
            self.add(self.target, index + 1, message)
            self.clock += timedelta(seconds=10)
        self.add(self.other, 3, notice)

        self.assertTrue(self.digest.run_batch(self.day))
        self.assertTrue(self.digest.run_batch(self.day))
        self.assertFalse(self.digest.run_batch(self.day))
        processed = []
        for call in self.transport.request_json.call_args_list:
            payload = json.loads(call.args[0]['messages'][1]['content'])
            processed.append([row['text'] for row in payload['messages'] if row['focus']])
        self.assertEqual(processed, [[notice], ordinary])

    def test_keeps_result_when_a_different_batch_moves_to_the_front(self):
        self.add(self.other, 1, '图书馆周六有旧书展。')
        entry = {'kind': 'info', 'text': '图书馆周六有旧书展。', 'refs': [1]}
        notice = '后勤通知：明天8:00至12:00宿舍东区停水，请东区住宿同学提前储水。'

        def higher_priority_arrives(_):
            self.add(self.target, 2, notice)
            return {'entries': [entry]}, {}

        self.transport.request_json.side_effect = higher_priority_arrives
        self.assertTrue(self.digest.run_batch(self.day))
        self.assertIn(entry['text'], [row['text'] for row in self.digest.view(self.day)['entries']])

    def test_still_rejects_a_batch_whose_own_inputs_changed(self):
        self.add(self.other, 1, '图书馆周六有旧书展。')

        def same_window_changes(_):
            self.clock += timedelta(seconds=10)
            self.add(self.other, 2, '旧书展改到周日。')
            return {'entries': [{'kind': 'info', 'text': '图书馆周六有旧书展。', 'refs': [1]}]}, {}

        self.transport.request_json.side_effect = same_window_changes
        self.assertTrue(self.digest.run_batch(self.day))
        self.assertEqual(self.digest.view(self.day)['entries'], [])

    def test_sale_filter_is_confirmed_scoped_and_yields_to_user_topics(self):
        plain = '出二手台灯，想要直接私信。'
        mixed = '转让闲置旧书。附学校通知，今天宿舍停水。'
        self.add(self.target, 1, plain)
        self.add(self.target, 2, mixed)
        self.add(self.other, 3, plain)
        self.digest.preferences(self.target.source_id, '', '', attachment_policy='text_only')
        with self.store.connection() as db:
            _, messages = self.digest._state(db, self.day, self.clock)
            self.assertTrue(all(message.rule_kind != 'skip' for message in messages))
            db.execute('INSERT INTO digest_feedback_decisions VALUES(?,?,?,?,?,?)',
                       ('approved', _scope(self.target), '二手买卖', 'irrelevant', 'applied', '[]'))
        with self.store.connection() as db:
            _, messages = self.digest._state(db, self.day, self.clock)
            self.assertEqual([(message.source_id, message.text) for message in messages if message.rule_kind == 'skip'],
                             [(self.target.source_id, plain)])
        self.digest.preferences(self.target.source_id, '', '二手台灯')
        with self.store.connection() as db:
            _, messages = self.digest._state(db, self.day, self.clock)
            self.assertTrue(all(message.rule_kind != 'skip' for message in messages))

    def test_daily_consolidation_preserves_the_single_notice_verbatim(self):
        notice = '后勤通知：宿舍东区明天8:00到12:00停水。'
        self.add(self.target, 1, notice)
        self.add(self.other, 2, '图书馆有旧书展。')
        self.transport.request_json.side_effect = [
            ({'entries': []}, {}),
            ({'entries': [{'kind': 'info', 'text': '图书馆有旧书展。', 'refs': [1]}]}, {}),
            ({'entries': [{'kind': 'info', 'text': '宿舍东区明天停水。', 'refs': [1]}]}, {}),
        ]
        for _ in range(3):
            self.assertTrue(self.digest.run_batch(self.day))
        self.assertFalse(self.digest.run_batch(self.day))
        self.assertEqual([entry['text'] for entry in self.digest.view(self.day)['entries']], [notice])

    def test_a_copy_of_the_notice_does_not_retain_unneeded_rumor_evidence(self):
        notice = '后勤通知：今晚22:00至23:30东区停电。'
        self.add(self.target, 1, '听说今天20:00全校停电？')
        self.add(self.target, 2, notice)
        self.transport.request_json.return_value = ({'entries': [
            {'kind': 'info', 'text': '今晚 22:00 至 23:30 东区停电。', 'refs': [1]},
        ]}, {})
        self.assertTrue(self.digest.run_batch(self.day))
        self.assertFalse(self.digest.run_batch(self.day))
        entries = self.digest.view(self.day)['entries']
        self.assertEqual([(entry['text'], [ref['text'] for ref in entry['evidence']]) for entry in entries],
                         [(notice, [notice])])

    def test_unconfirmed_changes_are_context_without_hiding_an_independent_statement(self):
        notice = '请全班明天16:30到实验楼A206领取教材。'
        rumor = '听说改到实验楼B302了，可能是教室冲突。'
        question = '所以今天要去B302领教材吗？'
        mixed = '明天午间图书馆暂停开放。北门也要关吗？'
        self.digest.preferences(self.target.source_id, '本班学生', '')
        for number, content in enumerate((notice, rumor, question, mixed), 1):
            self.add(self.target, number, content)
        with self.store.connection() as db:
            _, messages = self.digest._state(db, self.day, self.clock)
        by_text = {message.text: message.rule_kind for message in messages}
        self.assertEqual({text: kind for text, kind in by_text.items() if kind in ('unverified', 'question')},
                         {rumor: 'unverified', question: 'question'})

    def test_concrete_temporary_card_window_survives_empty_model(self):
        notice = '明天上午补办校园卡的窗口移到综合楼101，12:00前到，记得带身份证。下午恢复到原窗口。'
        self.add(self.target, 1, notice)
        self.add(self.target, 2, '我没去过综合楼，听朋友说好像以后一直都在那里补办。')
        self.digest.preferences(self.target.source_id, '', '', attachment_policy='text_only')
        self.assertTrue(self.digest.run_batch(self.day))
        entries = self.digest.view(self.day)['entries']
        self.assertEqual([(entry['text'], [ref['text'] for ref in entry['evidence']]) for entry in entries],
                         [(notice, [notice])])
        for variant in ('听说' + notice, notice.replace('综合楼101', '线上登记'), notice.split('下午')[0]):
            self.assertFalse(campus_service_notice(variant))

    def test_voluntary_schedule_is_kept_as_info_without_overriding_personal_focus(self):
        event = '周六14:10至15:40在文化馆二楼开放手工修复演示，感兴趣的同学自愿到场观看。'
        self.add(self.target, 1, event)
        self.assertTrue(self.digest.run_batch(self.day))
        self.assertEqual([(entry['kind'], entry['text']) for entry in self.digest.view(self.day)['entries']],
                         [('info', event)])
        self.digest.preferences(self.target.source_id, '', '只关注课程作业')
        self.assertTrue(self.digest.run_batch(self.day))
        self.assertEqual(self.digest.view(self.day)['entries'], [])

    def test_only_confirmed_class_protects_two_independent_notices_at_the_same_time(self):
        self.digest.preferences(self.target.source_id, '本班学生', '')
        homework = '请全班明天14:10前把第三次数据分析作业交到课程平台。'
        pickup = '明天14:10在教学楼B101领取实验材料，有需要的同学自行前往。'
        self.add(self.target, 1, homework)
        self.add(self.target, 2, pickup)
        self.add(self.target, 3, '听说有需要的同学明天14:10去教学楼B101领取材料？')
        self.add(self.other, 4, '同学们明天14:10去教学楼A203领取另一个班的教材。')
        for _ in range(6):
            if not self.digest.run_batch(self.day):
                break
        self.assertEqual(self.digest.view(self.day)['status'], 'ready')
        entries = self.digest.view(self.day)['entries']
        self.assertCountEqual([(entry['kind'], entry['text'], len(entry['evidence'])) for entry in entries],
                              [('info', homework, 1), ('info', pickup, 1)])

    def test_a_later_qq_reply_keeps_visible_text_and_ignores_other_senders(self):
        def add_native(number, sender, content, reply_to=None):
            self.clock += timedelta(minutes=1)
            event = normalize_qq_database(qq_row(message_id=str(number), sequence=number,
                group_id=self.target.target_id, timestamp=int(self.clock.timestamp()),
                sender_id=sender, reply_to_id=reply_to, body=qq_body(qq_text(content))),
                {self.target.target_id: self.target.name}, '9000', observed_at=self.clock)
            self.store.save_event(event)
            return event

        announcement = '周六09:30至10:15在文化馆一楼开放工艺演示，感兴趣的同学自愿到场观看。'
        add_native(1, '20001', announcement)
        self.assertTrue(self.digest.run_batch(self.day))
        self.assertEqual(self.digest.view(self.day)['entries'][0]['text'], announcement)
        for number in range(2, 6):
            add_native(number, '20002', f'闲聊{number}' * 90)
        add_native(6, '20003', '听说需要交报名费，不知道真的假的。', '1')
        add_native(7, '20002', '扫码报名，先收押金。', '6')
        answer_text = '不用报名。凭校园卡从文化馆东门进。'
        answer = add_native(8, '20001', answer_text, '6')
        self.assertEqual(answer.completeness, 'partial')
        self.assertIn('[未解析内容]', answer.content)

        for _ in range(12):
            if not self.digest.run_batch(self.day):
                break
        value = self.digest.view(self.day)
        self.assertEqual(value['status'], 'ready')
        entry, = value['entries']
        self.assertIn(answer_text, entry['text'])
        self.assertEqual([ref['text'] for ref in entry['evidence']], [announcement, answer_text])

    def test_wechat_itself_has_no_sender_or_reply_id_but_a_named_addendum_can_update_a_digest(self):
        account, chat = 'fictional', 'class@chatroom'
        registry = MonitorRegistry(self.store)
        registry.seed('wechat', account, [('group', chat, '虚构班群')])
        target, = registry.active('wechat', account)
        digest = LocalDigest(self.store, {'wechat': account}, transport=self.transport, clock=lambda: self.clock)
        digest.preferences(target.source_id, '本班学生', '')

        def add(number, content):
            self.clock += timedelta(minutes=1)
            event = normalize_wechat_db(dict(shard='message_0.db', local_id=number, server_id=number,
                sort_seq=number, local_type=1, create_time=int(self.clock.timestamp()),
                content=content, decoded=True), account, chat, target.name, historical=False)
            self.assertIsNone(event.reply_to)
            self.assertEqual(event.sender, '未知发送人')
            self.store.save_event(event.model_copy(update={'observed_at': self.clock}))

        notice = '请全班明天16:15前把线性代数作业交到课程平台。'
        add(1, notice)
        self.assertTrue(digest.run_batch(self.day))
        self.assertEqual(digest.view(self.day)['entries'][0]['text'], notice)

        addendum = '补充：线性代数作业只收PDF格式，之前传Word的同学请重新上传。'
        add(2, addendum)
        for _ in range(4):
            if not digest.run_batch(self.day):
                break
        entry, = digest.view(self.day)['entries']
        self.assertIn('发件人未核实', entry['text'])
        self.assertIn('16:15', entry['text'])
        self.assertIn('只收PDF格式', entry['text'])
        self.assertEqual([part['text'] for part in entry['evidence']], [notice, addendum])

        add(3, '线性代数作业只收Word格式。')
        for _ in range(4):
            if not digest.run_batch(self.day):
                break
        entry, = digest.view(self.day)['entries']
        self.assertEqual(entry['text'], notice)

        for text in ('本次作业只收PDF', '线性代数作业只收PDF吗', '线性代数作业明天请重新上传',
                     '听说线性代数作业只收PDF', '线性代数作业更正为Word格式'):
            with self.subTest(text=text):
                self.assertIsNone(named_assignment_addendum(text))

    def test_saved_day_consolidation_survives_new_pending_messages(self):
        long_notice = '通知：请各位同学本周五前及时在宿舍楼下核对电费余额与水卡余量！'
        trivial = '图书馆有旧书展。'
        concise = '本周五前核对宿舍电费余额与水卡余量。'
        self.add(self.target, 1, long_notice)
        self.add(self.other, 2, trivial)

        def mock_model(request):
            content = json.loads(request['messages'][-1]['content'])
            if 'messages' not in content:
                return {'entries': [{'kind': 'info', 'text': concise, 'refs': [1]}]}, {}
            rows = [row for row in content['messages'] if row['focus']]
            return {'entries': [{'kind': 'info', 'text': rows[0]['text'], 'refs': [rows[0]['id']]}]}, {}

        self.transport.request_json.side_effect = mock_model
        for _ in range(3):
            self.assertTrue(self.digest.run_batch(self.day))
        self.assertFalse(self.digest.run_batch(self.day))
        self.assertEqual([entry['text'] for entry in self.digest.view(self.day)['entries']], [concise])

        # New message arrives later: must stay concise without reverting to verbose window text or dropped chatter.
        self.clock += timedelta(minutes=5)
        self.add(self.other, 3, '社团明天下午在图书馆前集合参加志愿活动。')
        pending_view = self.digest.view(self.day)
        self.assertEqual(pending_view['status'], 'pending')
        self.assertGreater(pending_view['pending'], 0)
        self.assertEqual([entry['text'] for entry in pending_view['entries']], [concise])

    def test_saved_day_consolidation_keeps_old_entries_while_new_window_adds_topic(self):
        notice_a = '通知：本周五前提交图书馆实习报名表。'
        notice_b = '后勤通知：下周一宿舍东区检修停电。'
        notice_c = '图书馆本周六有旧书展。'
        self.add(self.target, 1, notice_a)
        self.add(self.other, 2, notice_b)

        stage = {'phase': 1}

        def mock_model(request):
            content = json.loads(request['messages'][-1]['content'])
            if 'messages' not in content:
                if stage['phase'] == 1:
                    return {'entries': [
                        {'kind': 'info', 'text': '本周五前提交图书馆实习报名表。', 'refs': [1]},
                        {'kind': 'info', 'text': '下周一宿舍东区检修停电。', 'refs': [2]},
                    ]}, {}
                return {'entries': [
                    {'kind': 'info', 'text': '周五前提交图书馆实习报名表。', 'refs': [1]},
                    {'kind': 'info', 'text': '图书馆本周六有旧书展。', 'refs': [3]},
                ]}, {}
            rows = [row for row in content['messages'] if row['focus']]
            return {'entries': [
                {'kind': 'info', 'text': row['text'], 'refs': [row['id']]} for row in rows
            ]}, {}

        self.transport.request_json.side_effect = mock_model
        for _ in range(3):
            self.assertTrue(self.digest.run_batch(self.day))

        # A third message breaks old window signature and introduces a 3rd topic before day:0 reruns.
        stage['phase'] = 2
        self.clock += timedelta(minutes=20)
        self.add(self.other, 3, notice_c)
        self.assertTrue(self.digest.run_batch(self.day))
        interim = [entry['text'] for entry in self.digest.view(self.day)['entries']]
        self.assertIn('本周五前提交图书馆实习报名表。', interim)
        self.assertIn(notice_c, interim)

        # Next batch runs updated day:0 and replaces with fresh consolidation.
        self.assertTrue(self.digest.run_batch(self.day))
        final_texts = [entry['text'] for entry in self.digest.view(self.day)['entries']]
        self.assertEqual(final_texts, ['周五前提交图书馆实习报名表。', '图书馆本周六有旧书展。'])

    def test_legacy_day_row_without_input_evidence_ids_does_not_regress_on_pending_message(self):
        long_notice = '通知：请本学期选修该课程的同学本周五前核对宿舍考勤名单。'
        dropped = '图书馆有旧书展。'
        concise = '本周五前核对宿舍考勤名单。'
        self.add(self.target, 1, long_notice)
        self.add(self.other, 2, dropped)

        def mock_model(request):
            content = json.loads(request['messages'][-1]['content'])
            if 'messages' not in content:
                return {'entries': [{'kind': 'info', 'text': concise, 'refs': [1]}]}, {}
            rows = [row for row in content['messages'] if row['focus']]
            return {'entries': [{'kind': 'info', 'text': rows[0]['text'], 'refs': [rows[0]['id']]}]}, {}

        self.transport.request_json.side_effect = mock_model
        for _ in range(3):
            self.assertTrue(self.digest.run_batch(self.day))

        with self.store.connection() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute("SELECT result FROM local_digest_summaries WHERE day=? AND job_key='day:0'", (self.day,)).fetchone()
            payload = json.loads(row['result'])
            payload.pop('input_evidence_ids', None)
            db.execute("UPDATE local_digest_summaries SET result=? WHERE day=? AND job_key='day:0'",
                       (json.dumps(payload, ensure_ascii=False), self.day))

        self.clock += timedelta(minutes=5)
        self.add(self.other, 3, '明天下午图书馆前举办志愿招募活动。')
        pending_view = self.digest.view(self.day)
        self.assertGreater(pending_view['pending'], 0)
        self.assertEqual([entry['text'] for entry in pending_view['entries']], [concise])
