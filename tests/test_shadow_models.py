"""Fictional protocol/grounding checks, not a model quality benchmark."""
import unittest
from datetime import datetime, timezone

from pydantic import ValidationError

from xunhub.shadow_models import ShadowDraft, ShadowError, ShadowInput, validate_draft


def sample(**changes):
    value = dict(target=dict(id='m1', source='fictional:class',
        text='请全班在2026年10月22日12:10前完成签到。',
        original_at='2026-10-22T11:59:00+08:00', completeness='full'),
        context=[], now='2026-10-22T12:00:00+08:00')
    value.update(changes)
    return ShadowInput.model_validate(value)


def draft(**changes):
    value = dict(kind='action', title='完成签到', summary='全班需要在12:10前完成签到。',
        evidence=[dict(message_id='m1', quote='请全班在2026年10月22日12:10前完成签到。')],
        deadline=dict(message_id='m1', quote='请全班在2026年10月22日12:10前完成签到。',
                      at='2026-10-22T12:10:00+08:00'), immediate=False, uncertainties=[])
    value.update(changes)
    return ShadowDraft.model_validate(value)


class ShadowModelContractTests(unittest.TestCase):
    def test_near_deadline_is_calculated_and_far_deadline_cannot_claim_urgent(self):
        self.assertEqual(validate_draft(sample(), draft()).decision, 'urgent')
        source = sample(target={**sample().target.model_dump(),
            'text': '请在2026年10月22日13:40前完成签到。'})
        result = validate_draft(source, draft(immediate=True,
            evidence=[dict(message_id='m1', quote=source.target.text)],
            deadline=dict(message_id='m1', quote=source.target.text,
                          at='2026-10-22T13:40:00+08:00')))
        self.assertEqual(result.decision, 'digest')
        self.assertEqual(validate_draft(sample(now='2026-10-22T13:00:00+08:00'), draft()).decision,
                         'digest')

    def test_unknown_id_modified_quote_and_context_only_evidence_are_rejected(self):
        for evidence in ([dict(message_id='invented', quote='请全班')],
                         [dict(message_id='m1', quote='不用签到')],
                         [dict(message_id='m1', quote=' ')]):
            with self.subTest(evidence=evidence), self.assertRaises((ShadowError, ValidationError)):
                validate_draft(sample(), draft(evidence=evidence))
        source = sample(context=[dict(id='old', source='fictional:class', text='旧通知',
                                     original_at='2026-10-22T11:00:00+08:00')])
        with self.assertRaises(ShadowError):
            validate_draft(source, draft(evidence=[dict(message_id='old', quote='旧通知')]))

    def test_deadline_requires_own_single_cutoff_clause_and_exact_interpretation(self):
        for text, at in (('2026年10月22日12:10活动开始。', '2026-10-22T12:10:00+08:00'),
                         ('2026年10月22日12:10前交表，13:00开会。', '2026-10-22T12:10:00+08:00'),
                         ('请在2026年10月22日12:10前交表。', '2026-10-23T12:10:00+08:00')):
            source = sample(target={**sample().target.model_dump(), 'text': text})
            with self.subTest(text=text), self.assertRaises(ShadowError):
                validate_draft(source, draft(evidence=[dict(message_id='m1', quote=text)],
                    deadline=dict(message_id='m1', quote=text, at=at)))

    def test_relative_date_anchors_to_original_message_day(self):
        text = '请全班明天12:10前完成签到。'
        source = sample(target={**sample().target.model_dump(), 'text': text,
                               'original_at': '2026-10-21T23:30:00+08:00'})
        result = validate_draft(source, draft(evidence=[dict(message_id='m1', quote=text)],
            deadline=dict(message_id='m1', quote=text, at='2026-10-22T12:10:00+08:00')))
        self.assertEqual(result.decision, 'urgent')

    def test_partial_truncated_and_future_input_cannot_be_silenced_or_confirm_deadline(self):
        sources = [sample(target={**sample().target.model_dump(), 'completeness': 'partial'}),
                   sample(context_truncated=True),
                   sample(target={**sample().target.model_dump(),
                                  'original_at': '2026-10-22T12:01:00+08:00'})]
        for source in sources:
            with self.subTest(source=source.target.id):
                result = validate_draft(source, draft(kind='irrelevant'))
                self.assertEqual(result.decision, 'needs_context')
                self.assertIsNone(result.deadline_at)
                self.assertIsNone(result.draft.deadline)

    def test_immediate_without_deadline_requires_current_evidence(self):
        text = '现在请全班立即签到。'
        source = sample(target={**sample().target.model_dump(), 'text': text})
        self.assertEqual(validate_draft(source, draft(deadline=None, immediate=True,
            evidence=[dict(message_id='m1', quote=text)])).decision, 'urgent')
        self.assertEqual(validate_draft(sample(), draft(deadline=None, immediate=True)).decision,
                         'needs_context')
        self.assertEqual(validate_draft(sample(), draft(kind='information')).decision, 'digest')

    def test_future_cross_source_duplicate_context_and_input_budget_are_rejected(self):
        base = dict(id='c1', source='fictional:class', text='上下文',
                    original_at='2026-10-22T11:00:00+08:00')
        for context in ([{**base, 'original_at': '2026-10-22T12:00:00+08:00'}],
                        [{**base, 'source': 'fictional:other'}], [base, base],
                        [{**base, 'id': 'm1'}], [{**base, 'text': '字' * 20000}]):
            with self.subTest(context=context[0]['id']), self.assertRaises(ValidationError):
                sample(context=context)
        with self.assertRaises(ValidationError):
            sample(expected={'decision': 'urgent'})

    def test_unknown_error_details_are_never_exposed(self):
        error = ShadowError('secret-private-path', retryable=True)
        self.assertEqual(error.code, 'analysis_failed')
        self.assertEqual(str(error), 'analysis_failed')
        self.assertTrue(error.retryable)

    def test_partial_context_cannot_confirm_or_silence_a_conclusion(self):
        source = sample(context=[dict(id='c1', source='fictional:class', text='部分卡片',
            original_at='2026-10-22T11:00:00+08:00', completeness='partial')])
        for kind in ('irrelevant', 'action'):
            result = validate_draft(source, draft(kind=kind, evidence=[
                dict(message_id='m1', quote=source.target.text),
                dict(message_id='c1', quote='部分卡片')]))
            self.assertEqual(result.decision, 'needs_context')
            self.assertIsNone(result.deadline_at)

    def test_seconds_in_deadline_are_preserved_and_never_truncated(self):
        text = '截至2026年10月22日12:10:59完成签到。'
        source = sample(target={**sample().target.model_dump(), 'text': text},
                        now='2026-10-22T12:10:30+08:00')
        fields = dict(evidence=[dict(message_id='m1', quote=text)])
        with self.assertRaises(ShadowError):
            validate_draft(source, draft(**fields, deadline=dict(message_id='m1',
                quote=text, at='2026-10-22T12:10:00+08:00')))
        result = validate_draft(source, draft(**fields, deadline=dict(message_id='m1',
            quote=text, at='2026-10-22T12:10:59+08:00')))
        self.assertEqual(result.decision, 'urgent')
        self.assertEqual(result.deadline_at.second, 59)

    def test_explicit_year_never_falls_back_to_message_year(self):
        for year in ('3026', '12345', '0000'):
            text = f'请在{year}年10月22日12:10前完成签到。'
            source = sample(target={**sample().target.model_dump(), 'text': text})
            with self.subTest(year=year), self.assertRaises(ShadowError):
                validate_draft(source, draft(evidence=[dict(message_id='m1', quote=text)],
                    deadline=dict(message_id='m1', quote=text, at='2026-10-22T12:10:00+08:00')))

    def test_ambiguous_day_or_day_part_is_not_partially_confirmed(self):
        for text in ('请在2026年10月22日或23日12:10前交表。',
                     '请在23日或2026年10月22日12:10前交表。',
                     '请在今天晚上12:10前交表。'):
            source = sample(target={**sample().target.model_dump(), 'text': text})
            with self.subTest(text=text), self.assertRaises(ShadowError):
                validate_draft(source, draft(evidence=[dict(message_id='m1', quote=text)],
                    deadline=dict(message_id='m1', quote=text, at='2026-10-22T12:10:00+08:00')))


if __name__ == '__main__':
    unittest.main()
