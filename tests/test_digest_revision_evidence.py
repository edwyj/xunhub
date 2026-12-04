"""Keep exact-source corrections visible through model rewriting."""
from datetime import datetime
import json
from types import SimpleNamespace
import unittest

from xunhub.local_digest import _keep_rule_evidence, _saved_topics
from xunhub.notice_validity import CHINA


class DigestRevisionEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 11, 10, 11, tzinfo=CHINA)
        self.original = SimpleNamespace(id='assignment', source_id='fictional-class',
            external_id='1', reply_to=None, sent_at='2026-11-10T10:00:00+08:00', actor='teacher',
            evidence_revision='a', deadline=None, rule_kind='action', complete=True,
            service_notice=False, optional_activity=False,
            text='请今天16:00前提交作业。')
        self.correction = SimpleNamespace(id='extension', source_id='fictional-class',
            external_id='2', reply_to='1', sent_at='2026-11-10T10:10:00+08:00', actor='teacher',
            evidence_revision='b', deadline=None, rule_kind='update', complete=True,
            service_notice=False, optional_activity=False,
            text='作业截止由16:00延长到今天21:00，仍交课程平台。')

    def test_portal_only_info_does_not_supplant_the_trusted_extension(self):
        portal = dict(kind='info', text='在课程平台提交作业。', evidence_ids=['extension'])
        entries = _keep_rule_evidence([portal], [self.correction], [self.original, self.correction], self.now)
        authoritative = [entry for entry in entries if entry['kind'] == 'update']
        self.assertEqual(len(authoritative), 1)
        self.assertIn('21:00', authoritative[0]['text'])
        self.assertEqual(authoritative[0]['evidence_ids'], ['extension', 'assignment'])

    def test_old_point_is_hidden_even_if_model_labeled_it_as_information(self):
        record = {'result': json.dumps(dict(entries=[
            dict(kind='info', text='今天16:00前交作业。', evidence_ids=['assignment']),
            dict(kind='update', text='截止延长到21:00。', evidence_ids=['extension', 'assignment']),
        ], revisions={'assignment': 'a', 'extension': 'b'}))}
        entries = _saved_topics(record, {'assignment': self.original, 'extension': self.correction},
                               self.now, {'assignment'})
        self.assertEqual([entry['kind'] for entry in entries], ['update'])

    def test_correction_keeps_direction_when_both_times_are_cited(self):
        self.original.text = '请今天16:20前在志愿平台签到。'
        self.correction.text = '更正：志愿活动签到截止由今天16:20调整为今天20:10，仍在志愿平台签到。'
        wrong = dict(kind='update', text='今天16:20之前完成活动签到。', evidence_ids=['extension', 'assignment'])
        old_deadline = dict(wrong, text='今天16:20截止，请注意。')
        reversed_change = dict(wrong, text='从20:10改回16:20。')
        good = dict(wrong, text='签到原截止16:20，现为20:10，仍在志愿平台。')
        record = {'result': json.dumps(dict(entries=[wrong, old_deadline, reversed_change, good],
                                            revisions={'assignment': 'a', 'extension': 'b'}))}
        entries = _saved_topics(record, {'assignment': self.original, 'extension': self.correction},
                               self.now, {'assignment'})
        self.assertEqual(entries, [good])

    def test_cached_exemption_is_hidden_but_cited_public_condition_stays(self):
        self.original.text = '新成员必须参加培训，已通过测验的同学不用参加。'
        self.correction.text = '我过了，下午准备去买眼镜。'
        self.correction.speaker = 'other'
        condition = dict(kind='info', text='已通过测验的同学不用参加培训。', evidence_ids=['assignment'])
        record = {'result': json.dumps(dict(entries=[condition,
            dict(kind='info', text='下午无需参加培训。', evidence_ids=['assignment', 'extension']),
        ], revisions={'assignment': 'a', 'extension': 'b'}))}
        self.assertEqual(_saved_topics(record, {'assignment': self.original, 'extension': self.correction},
                                      self.now, set()), [condition])

    def test_cached_invented_clock_is_hidden(self):
        self.original.text = '16:10实验签到，19:35提交实验报告。'
        safe = dict(kind='info', text='16:10实验签到。', evidence_ids=['assignment'])
        record = {'result': json.dumps(dict(entries=[safe,
            dict(kind='info', text='16:35实验签到。', evidence_ids=['assignment']),
        ], revisions={'assignment': 'a'}))}
        self.assertEqual(_saved_topics(record, {'assignment': self.original}, self.now, set()), [safe])

    def test_clear_correction_does_not_append_the_unverified_parent(self):
        self.original.rule_kind = 'unverified'
        self.original.text = '听说17:00前要交作业。'
        entries = _keep_rule_evidence([], [self.correction], [self.original, self.correction], self.now)
        self.assertEqual(entries[0]['evidence_ids'], ['extension'])

    def test_independent_service_notice_does_not_join_another_notices_correction(self):
        self.original.service_notice = True
        self.original.rule_kind = None
        self.original.text = '图书馆通知：西馆一楼16:15至17:00暂停开放。'
        self.correction.text = '更正：西馆二楼17:30至18:15暂停开放，一楼照常。'
        east = SimpleNamespace(**vars(self.original))
        east.id, east.external_id = 'east', '3'
        east.text = '图书馆通知：东馆二楼13:20至14:10暂停开放。'
        mixed = dict(kind='update', text=east.text + self.original.text + self.correction.text,
                     evidence_ids=['east', 'assignment', 'extension'])
        messages = [east, self.original, self.correction]
        entries = _keep_rule_evidence([mixed], messages, messages, self.now)
        self.assertEqual([(entry['text'], entry['evidence_ids']) for entry in entries], [
            (east.text, ['east']), (self.correction.text, ['extension', 'assignment']),
        ])
