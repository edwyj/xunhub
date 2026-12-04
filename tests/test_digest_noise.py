import json
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from xunhub.local_digest_summary import conversation_windows, summarize_day_batch, summarize_window


def _message(number, text, kind=None, *, speaker='unknown'):
    return SimpleNamespace(id=str(number), source_id='class', text=text, rule_kind=kind,
                           sent_at=f'2026-11-10T17:{number:02d}:00+08:00',
                           deadline=None, complete=True, speaker=speaker)


class DigestNoiseTests(unittest.TestCase):
    def setUp(self):
        self.model = Mock()
        self.source = {'role': '本班学生'}

    def summarize(self, messages, entries):
        self.model.request_json.return_value = {'entries': entries}, {}
        window, = conversation_windows(messages)
        return summarize_window(self.model, window, self.source)

    def test_chatter_can_return_an_empty_summary(self):
        result = self.summarize([
            _message(1, '收到。', 'skip'),
            _message(2, '我的伞差点翻了。'),
            _message(3, '先去吃饭，晚点聊。'),
        ], [])
        prompt = self.model.request_json.call_args.args[0]['messages'][0]['content']
        self.assertIn('{"entries":[]}', prompt)
        self.assertIn('个人闲聊', prompt)
        self.assertEqual(result, [])

    def test_factual_reply_stays_available_beside_chatter(self):
        result = self.summarize([
            _message(1, '今晚20:00前完成实验签到。', 'action'),
            _message(2, '没选小组也需要签到吗？', 'question'),
            _message(3, '要，包括没选实验小组的同学。'),
            _message(4, '收到。', 'skip'),
            _message(5, '食堂多了一个窗口，待会儿去看看。'),
        ], [{'kind': 'action', 'text': '今晚20:00前签到，包括未选组同学。', 'refs': [1, 3, 4]}])
        request = self.model.request_json.call_args.args[0]['messages']
        self.assertIn('适用对象若由答复补充就引用答复', request[0]['content'])
        self.assertIn('勿混入旁边的闲聊', request[0]['content'])
        body = json.loads(request[1]['content'])
        self.assertEqual(body['messages'][2]['text'], '要，包括没选实验小组的同学。')
        self.assertEqual(result[0]['evidence_ids'], ['1', '3'])

    def test_speculation_is_not_sent_to_the_window_model(self):
        confirmation = '文化馆通知：讲座按原计划在北厅举行。'
        result = self.summarize([
            _message(1, confirmation),
            _message(2, '听说讲座改到南厅了。', 'unverified'),
            _message(3, '所以要去南厅吗？', 'question'),
        ], [dict(kind='info', text=confirmation, refs=[1]),
             dict(kind='info', text='讲座改到南厅。', refs=[2])])
        self.assertEqual([(entry['text'], entry['evidence_ids']) for entry in result], [(confirmation, ['1'])])
        request = self.model.request_json.call_args.args[0]['messages'][1]['content']
        self.assertEqual([row['text'] for row in json.loads(request)['messages']], [confirmation, '所以要去南厅吗？'])

    def test_exact_clock_must_be_supported_as_a_whole(self):
        original = _message(1, '16:10实验签到，晚上7点35分提交实验报告。')
        result = self.summarize([original], [
            dict(kind='action', text='16:35实验签到。', refs=[1]),
            dict(kind='action', text='19:35提交实验报告。', refs=[1]),
        ])
        self.assertEqual([entry['text'] for entry in result], ['19:35提交实验报告。'])

    def test_day_rejects_recombined_clocks_and_retains_original_topic(self):
        agenda = dict(kind='action', text='16:10实验签到，19:35提交实验报告。', evidence_ids=['1'])
        unrelated = dict(kind='info', text='图书馆有旧书展。', evidence_ids=['2'])
        self.model.request_json.return_value = {'entries': [
            dict(kind='action', text='16:35实验签到。', refs=[1]),
            dict(kind='info', text=unrelated['text'], refs=[2]),
        ]}, {}
        self.assertEqual(summarize_day_batch(self.model, [agenda, unrelated]), [agenda, unrelated])

    def test_inferred_deadline_does_not_supply_a_calendar_date(self):
        notice = _message(1, '今天20:00前完成班级签到。', 'action')
        notice.deadline = '2026-11-10T20:00:00+08:00'
        result = self.summarize([notice], [
            dict(kind='action', text='2026-11-10 20:00前完成班级签到。', refs=[1]),
            dict(kind='action', text='明天20:00前完成班级签到。', refs=[1]),
            dict(kind='action', text='今天20:00前完成班级签到。', refs=[1]),
        ])
        self.assertEqual([entry['text'] for entry in result], [notice.text])

    def test_explicit_calendar_date_allows_equivalent_format(self):
        notice = _message(1, '11月12日14:30领取材料。')
        result = self.summarize([notice], [
            dict(kind='info', text='12月11日14:30领取材料。', refs=[1]),
            dict(kind='info', text='11/12 14:30领取材料。', refs=[1]),
        ])
        self.assertEqual([entry['text'] for entry in result], ['11/12 14:30领取材料。'])

    def test_clock_stays_with_its_event_stage_and_day(self):
        notice = _message(1, '周三16:10前签到，周四16:40正式开场。')
        good = '周三下午4点10分前签到，周四16:40开场。'
        result = self.summarize([notice], [
            dict(kind='info', text='周三16:40前签到，周四16:10开场。', refs=[1]),
            dict(kind='info', text='周四16:10前签到，周三16:40开场。', refs=[1]),
            dict(kind='info', text=good, refs=[1]),
        ])
        self.assertEqual([entry['text'] for entry in result], [good])

    def test_clock_may_use_the_stated_day_without_a_conflicting_date(self):
        notice = _message(1, '请在今天16:10前完成签到，培训16:40正式开始。')
        result = self.summarize([notice], [
            dict(kind='action', text='今天16:10前签到，今天16:40开场。', refs=[1]),
        ])
        self.assertEqual(len(result), 1)

    def test_day_merge_does_not_swap_submission_and_registration(self):
        source = dict(kind='action', text='今天17:25前完成报名，明天19:10前提交实验记录。', evidence_ids=['1'])
        context = dict(kind='info', text='图书馆有书展。', evidence_ids=['2'])
        self.model.request_json.return_value = {'entries': [
            dict(kind='action', text='今天17:25前提交实验记录，明天19:10前报名。', refs=[1]),
            dict(kind='info', text=context['text'], refs=[2]),
        ]}, {}
        self.assertEqual(summarize_day_batch(self.model, [source, context]), [source, context])

    def test_day_uses_original_schedule_when_prior_summary_lacks_roles(self):
        source = dict(kind='action', text='培训两个环节分别在16:10和16:40。', evidence_ids=['1'])
        context = dict(kind='info', text='图书馆有书展。', evidence_ids=['2'])
        self.model.request_json.return_value = {'entries': [
            dict(kind='action', text='培训16:40签到，16:10开场。', refs=[1]),
            dict(kind='info', text=context['text'], refs=[2]),
        ]}, {}
        original = {'1': ('培训16:10签到，16:40开场。', 'unknown'), '2': (context['text'], 'unknown')}
        self.assertEqual(summarize_day_batch(self.model, [source, context], original), [source, context])

    def test_day_merge_can_drop_chatter_and_keeps_action_evidence(self):
        self.model.request_json.return_value = {'entries': []}, {}
        action = dict(kind='action', text='今晚20:00前完成签到。', evidence_ids=['1'])
        chatter = dict(kind='info', text='先去吃饭，晚点聊。', evidence_ids=['2'])
        result = summarize_day_batch(self.model, [action, chatter])
        prompt = self.model.request_json.call_args.args[0]['messages'][0]['content']
        self.assertIn('普通回执、闲聊和无关交易可略过', prompt)
        self.assertEqual(result, [action])

    def test_personal_pass_requires_named_assessment_from_confirmed_self(self):
        for speaker, body, allowed in (
            ('self', '我已通过实验室准入测验。', True),
            ('other', '我已通过实验室准入测验。', False),
            ('unknown', '我已通过实验室准入测验。', False),
            ('self', '我过了，下午去买眼镜。', False),
            ('self', '我已通过消防安全测验。', False),
            ('self', '我没通过实验室准入测验。', False),
            ('self', '我已通过实验室准入测验吗？', False),
            ('self', '如果我已通过实验室准入测验，可以不去吗？', False),
        ):
            with self.subTest(speaker=speaker, body=body):
                result = self.summarize([_message(1, body, speaker=speaker)],
                    [dict(kind='info', text='你已通过实验室准入测验。', refs=[1])])
                row, = json.loads(self.model.request_json.call_args.args[0]['messages'][1]['content'])['messages']
                self.assertEqual(row.get('speaker', 'unknown'), speaker)
                self.assertEqual(bool(result), allowed)

    def test_day_rejects_implicit_personal_exemption_but_preserves_audience(self):
        notice = dict(kind='info', text='已通过线上测验的同学不用参加培训。', evidence_ids=['1'])
        other = dict(kind='info', text='仪器演示可自愿旁听。', evidence_ids=['2'])
        evidence = {'1': (notice['text'], 'unknown'), '2': (other['text'], 'other')}
        self.model.request_json.return_value = {'entries': [
            dict(kind='info', text='下午无需参加培训。', refs=[1]),
            dict(kind='info', text=other['text'], refs=[2]),
        ]}, {}
        self.assertEqual(summarize_day_batch(self.model, [notice, other], evidence), [notice, other])
        self.model.request_json.return_value[0]['entries'][0]['text'] = '如果通过线上测验，就不用参加培训。'
        topics = summarize_day_batch(self.model, [notice, other], evidence)
        self.assertEqual(topics[0]['text'], '如果通过线上测验，就不用参加培训。')
