"""Independent fictional temporal snapshots, with answers kept out of inputs."""
from collections import Counter
from datetime import datetime
import hashlib
import importlib.util
import json
from pathlib import Path
import runpy
import unittest
from unittest.mock import patch

from xunhub.holdout_cases import (get_holdout_inputs, get_holdout_references,
                                  holdout_manifest)
from xunhub.shadow_fixtures import get_suite
from xunhub.shadow_models import ShadowInput, input_fingerprint


ROOT = Path(__file__).resolve().parents[1]
INPUTS = ROOT / 'research/fixtures/campus-holdout-v1-inputs.json'
REFERENCES = ROOT / 'research/fixtures/campus-holdout-v1-reference.json'


class HoldoutCaseTests(unittest.TestCase):
    def test_sixty_points_form_twelve_complete_chronological_conversations(self):
        cases = get_holdout_inputs()
        self.assertEqual(len(cases), 60)
        self.assertEqual(len({case['case_id'] for case in cases}), 60)
        counts = Counter(case['case_id'].split('-')[0] for case in cases)
        self.assertEqual(counts, {f'h{index:02}': 5 for index in range(1, 13)})
        seen = {}
        for case in cases:
            self.assertRegex(case['case_id'], r'^h(?:0[1-9]|1[0-2])-m0[1-5]$')
            value = ShadowInput.model_validate(case['input'])
            self.assertEqual(value.target.id, case['case_id'])
            self.assertLessEqual(value.target.original_at, value.now)
            self.assertLessEqual(len(value.context), 8)
            self.assertEqual(len({message.id for message in [*value.context, value.target]}),
                             len(value.context) + 1)
            for message in value.context:
                self.assertEqual(message.source, value.target.source)
                self.assertLess(message.original_at, value.target.original_at)
                self.assertIn(message.id, seen)
                self.assertEqual(message.model_dump(mode='json'), seen[message.id])
            if value.target.reply_to:
                self.assertIn(value.target.reply_to, {message.id for message in value.context})
            seen[value.target.id] = value.target.model_dump(mode='json')

    def test_inputs_are_only_frozen_messages_without_answer_or_category_fields(self):
        def walk(value):
            if isinstance(value, dict):
                self.assertTrue({'expected', 'draft', 'category', 'review_points',
                                 'decision', 'kind', 'deadline_at'}.isdisjoint(value))
                for child in value.values():
                    walk(child)
            elif isinstance(value, list):
                for child in value:
                    walk(child)
        for case in get_holdout_inputs():
            self.assertEqual(set(case), {'case_id', 'input'})
            self.assertEqual(set(case['input']), {'target', 'context', 'now',
                                                  'context_truncated'})
            self.assertRegex(case['input']['target']['source'], r'^fictional:h\d{2}$')
            walk(case)
        self.assertEqual(json.loads(INPUTS.read_text(encoding='utf-8')), get_holdout_inputs())

    def test_references_are_one_to_one_and_keep_semantic_review_separate(self):
        inputs = {case['case_id']: case for case in get_holdout_inputs()}
        references = get_holdout_references()
        self.assertEqual(len(references), 60)
        self.assertEqual({reference['case_id'] for reference in references}, set(inputs))
        categories = set()
        decisions = Counter()
        for reference in references:
            self.assertEqual(set(reference), {'case_id', 'category', 'expected', 'review_points'})
            self.assertEqual(set(reference['expected']), {'kind', 'decision', 'deadline_at'})
            self.assertIn(reference['expected']['kind'],
                          ('irrelevant', 'information', 'action', 'needs_context'))
            self.assertIn(reference['expected']['decision'],
                          ('silent', 'digest', 'urgent', 'needs_context'))
            self.assertTrue(reference['category'])
            self.assertTrue(reference['review_points'])
            self.assertTrue(all(isinstance(item, str) and len(item) >= 8
                                for item in reference['review_points']))
            value = ShadowInput.model_validate(inputs[reference['case_id']]['input'])
            deadline = reference['expected']['deadline_at']
            if deadline:
                parsed = datetime.fromisoformat(deadline)
                self.assertIsNotNone(parsed.tzinfo)
                self.assertIn(parsed.strftime('%H:%M'), value.target.text)
            if any(message.completeness != 'full' for message in [*value.context, value.target]):
                self.assertEqual(reference['expected']['decision'], 'needs_context')
                self.assertIsNone(deadline)
            categories.add(reference['category'])
            decisions[reference['expected']['decision']] += 1
        self.assertGreaterEqual(len(categories), 10)
        self.assertTrue(all(decisions[decision] >= 4
                            for decision in ('silent', 'digest', 'urgent', 'needs_context')))

    def test_callers_receive_fresh_nested_values(self):
        inputs = get_holdout_inputs()
        references = get_holdout_references()
        original_text = inputs[0]['input']['target']['text']
        inputs[0]['input']['target']['text'] = 'changed'
        inputs[1]['input']['context'].clear()
        references[0]['expected']['kind'] = 'changed'
        references[0]['review_points'].append('changed')
        self.assertEqual(get_holdout_inputs()[0]['input']['target']['text'], original_text)
        self.assertTrue(get_holdout_inputs()[1]['input']['context'])
        self.assertNotEqual(get_holdout_references()[0]['expected']['kind'], 'changed')
        self.assertNotIn('changed', get_holdout_references()[0]['review_points'])

    def test_manifest_hashes_exact_file_bytes_without_mutable_metadata(self):
        manifest = holdout_manifest()
        self.assertEqual(manifest, dict(suite_id='campus-holdout-v1', case_count=60,
            inputs_sha256=hashlib.sha256(INPUTS.read_bytes()).hexdigest(),
            reference_sha256=hashlib.sha256(REFERENCES.read_bytes()).hexdigest()))
        manifest['inputs_sha256'] = 'changed'
        self.assertEqual(holdout_manifest()['inputs_sha256'],
                         hashlib.sha256(INPUTS.read_bytes()).hexdigest())
        for path in (INPUTS, REFERENCES):
            self.assertNotIn(b'\r', path.read_bytes())

    def test_import_and_input_loading_never_open_reference_answers(self):
        original_text, original_bytes = Path.read_text, Path.read_bytes
        def text_reader(path, *args, **kwargs):
            if path.name == REFERENCES.name:
                raise AssertionError('input loading opened reference answers')
            return original_text(path, *args, **kwargs)
        def bytes_reader(path, *args, **kwargs):
            if path.name == REFERENCES.name:
                raise AssertionError('input loading opened reference answers')
            return original_bytes(path, *args, **kwargs)
        with patch.object(Path, 'read_text', text_reader), patch.object(Path, 'read_bytes', bytes_reader):
            spec = importlib.util.spec_from_file_location('xunhub.isolated_holdout_cases',
                                                        ROOT / 'xunhub/holdout_cases.py')
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            self.assertEqual(len(module.get_holdout_inputs()), 60)

    def test_holdout_snapshots_and_texts_are_not_reused_development_inputs(self):
        old = get_suite('campus-v1')
        old_fingerprints = {input_fingerprint(ShadowInput.model_validate(case['input']))
                            for case in old}
        old_texts = {case['input']['target']['text'] for case in old}
        previous = runpy.run_path(str(ROOT / 'scripts/evaluate_local_model.py'),
                                  run_name='holdout_test_comparison')
        old_texts.update(case['text'] for case in previous['CASES'])
        for case in get_holdout_inputs():
            value = ShadowInput.model_validate(case['input'])
            self.assertNotIn(input_fingerprint(value), old_fingerprints)
            self.assertNotIn(value.target.text, old_texts)


if __name__ == '__main__':
    unittest.main()
