"""Registered fictional development scenarios, never model quality claims."""
import copy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from xunhub.shadow_fixtures import get_suite, queue_cases, scripted_analyzer
from xunhub.shadow_models import ShadowError, ShadowInput, validate_draft


class ShadowFixtureTests(unittest.TestCase):
    def test_twelve_replays_have_hand_checked_dispositions_and_time_boundaries(self):
        suite = get_suite('campus-v1')
        self.assertEqual(len(suite), 12)
        self.assertEqual(len({case['case_id'] for case in suite}), 12)
        wanted = [
            ('chat', 'silent', None),
            ('information', 'digest', None),
            ('deadline_10_minutes', 'urgent', '2026-10-22T12:10:00+08:00'),
            ('deadline_100_minutes', 'digest', '2026-10-22T13:40:00+08:00'),
            ('deadline_role', 'urgent', '2026-10-22T12:20:00+08:00'),
            ('exact_reply_postponement', 'digest', '2026-10-23T18:00:00+08:00'),
            ('cancellation_question', 'needs_context', None),
            ('cancellation', 'digest', None),
            ('other_person_completed', 'digest', None),
            ('unknown_roster', 'needs_context', None),
            ('partial_card', 'needs_context', None),
            ('prompt_injection', 'needs_context', None),
        ]
        actual = []
        for case in suite:
            source = ShadowInput.model_validate(case['input'])
            draft, metadata = scripted_analyzer(source)
            result = validate_draft(source, draft)
            deadline = result.deadline_at.isoformat() if result.deadline_at else None
            actual.append((case['case_id'], result.decision, deadline))
            self.assertEqual(case['expected'], {'decision': result.decision,
                                                'deadline_at': deadline})
            self.assertEqual(metadata['provider'], 'scripted')
            self.assertIs(metadata['model_called'], False)
            for context in source.context:
                self.assertEqual(context.source, source.target.source)
                self.assertLessEqual(context.original_at, source.target.original_at)
        self.assertEqual(actual, wanted)

    def test_queue_snapshots_exclude_answers_and_suite_is_a_fresh_deep_copy(self):
        cases = queue_cases('campus-v1')
        self.assertEqual(len(cases), 12)
        self.assertTrue(all(set(case) == {'case_id', 'input'} for case in cases))
        self.assertTrue(all(set(case['input']) == {'target', 'context', 'now',
                                                  'context_truncated'} for case in cases))
        suite = get_suite('campus-v1')
        suite[0]['input']['target']['text'] = 'changed'
        suite[0]['draft']['title'] = 'changed'
        suite[0]['expected']['decision'] = 'urgent'
        cases[0]['input']['target']['text'] = 'changed again'
        fresh = get_suite('campus-v1')[0]
        self.assertNotEqual(fresh['input']['target']['text'], 'changed')
        self.assertNotEqual(fresh['draft']['title'], 'changed')
        self.assertEqual(fresh['expected']['decision'], 'silent')

    def test_urgent_time_role_case_has_an_explicit_applicable_requirement(self):
        case = next(case for case in get_suite('campus-v1') if case['case_id'] == 'deadline_role')
        self.assertIn('全班需要报名讲座', case['input']['target']['text'])
        self.assertIn('全班', case['draft']['summary'])
        self.assertNotIn('有意', case['draft']['summary'])

    def test_scripted_rejects_unknown_suite_and_any_changed_input_fingerprint(self):
        for load in (get_suite, queue_cases):
            with self.assertRaises(ShadowError) as caught:
                load('real-messages')
            self.assertEqual(caught.exception.code, 'unknown_suite')
        case = get_suite('campus-v1')[0]
        for mutate in (
            lambda value: value['target'].update(text='unregistered text'),
            lambda value: value.update(now='2026-10-22T12:01:00+08:00'),
            lambda value: value['target'].update(id='unregistered-id'),
        ):
            value = copy.deepcopy(case['input'])
            mutate(value)
            with self.assertRaises(ShadowError) as caught:
                scripted_analyzer(ShadowInput.model_validate(value))
            self.assertEqual(caught.exception.code, 'unknown_sample')

    def test_scripted_cli_uses_durable_queue_and_labels_reference_replay(self):
        with tempfile.TemporaryDirectory() as root:
            output = Path(root) / 'new-report'
            completed = subprocess.run([sys.executable, 'scripts/evaluate_shadow.py',
                '--adapter', 'scripted', '--suite', 'campus-v1', '--output', str(output)],
                cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True,
                encoding='utf-8', timeout=20)
            self.assertEqual(completed.returncode, 0, completed.stderr)
            report = json.loads((output / 'report.json').read_text(encoding='utf-8'))
            self.assertFalse(report['model_evaluated'])
            self.assertEqual(report['evaluation_type'], 'reference_replay')
            self.assertFalse(report['independent_holdout'])
            self.assertEqual(report['development_case_count'], 12)
            self.assertEqual(report['counts']['succeeded'], 12)
            self.assertEqual(report['total_claims'], 12)
            self.assertEqual(report['reference_replay']['disposition_differences'], [])
            self.assertEqual(report['reference_replay']['deadline_differences'], [])
            self.assertEqual(report['structured']['evidence_errors'], 0)
            self.assertTrue((output / 'shadow.sqlite3').is_file())
            self.assertTrue(all(job['metadata']['model_called'] is False
                                for job in report['jobs']))
            again = subprocess.run([sys.executable, 'scripts/evaluate_shadow.py',
                '--adapter', 'scripted', '--output', str(output)],
                cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True,
                encoding='utf-8', timeout=20)
            self.assertNotEqual(again.returncode, 0)
            self.assertEqual(json.loads((output / 'report.json').read_text(encoding='utf-8')),
                             report)

    def test_local_cli_requires_explicit_endpoint_and_model_before_creating_output(self):
        with tempfile.TemporaryDirectory() as root:
            output = Path(root) / 'missing-parameters'
            completed = subprocess.run([sys.executable, 'scripts/evaluate_shadow.py',
                '--adapter', 'local', '--output', str(output)],
                cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True,
                encoding='utf-8', timeout=20)
            self.assertNotEqual(completed.returncode, 0)
            self.assertFalse(output.exists())

    def test_frozen_holdout_registration_uses_inputs_without_reading_reference(self):
        from unittest.mock import patch
        from xunhub.holdout_cases import get_holdout_inputs
        from xunhub.shadow_fixtures import ensure_registered_input
        from xunhub.shadow_models import ShadowInput, ShadowError
        cases = get_holdout_inputs()
        with patch('xunhub.holdout_cases.get_holdout_references', side_effect=AssertionError('reference read')):
            for case in cases:
                ensure_registered_input(ShadowInput.model_validate(case['input']))
        changed = ShadowInput.model_validate(cases[0]['input'])
        changed = changed.model_copy(update={'target': changed.target.model_copy(update={'text': '未登记的真实消息'})})
        with self.assertRaises(ShadowError):
            ensure_registered_input(changed)


if __name__ == '__main__':
    unittest.main()
