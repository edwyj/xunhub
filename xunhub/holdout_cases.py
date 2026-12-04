"""Frozen fictional temporal holdout inputs, separate from reference answers.

Importing this module reads neither file. Model registration must call only
``get_holdout_inputs``; references are exclusively for post-call evaluation.
These snapshots measure decisions with past context, not persisted item merging.
"""
import hashlib
import json
from pathlib import Path

from .shadow_models import ShadowInput


SUITE_ID = 'campus-holdout-v1'
_FIXTURES = Path(__file__).resolve().parents[1] / 'research' / 'fixtures'
_INPUTS = _FIXTURES / 'campus-holdout-v1-inputs.json'
_REFERENCES = _FIXTURES / 'campus-holdout-v1-reference.json'


def get_holdout_inputs():
    """Return newly parsed, schema-checked input snapshots without any answers."""
    cases = json.loads(_INPUTS.read_text(encoding='utf-8'))
    if (not isinstance(cases, list) or len(cases) != 60 or
            any(not isinstance(case, dict) or set(case) != {'case_id', 'input'}
                for case in cases)):
        raise ValueError('invalid holdout inputs')
    return [dict(case_id=case['case_id'],
                 input=ShadowInput.model_validate(case['input']).model_dump(mode='json'))
            for case in cases]


def get_holdout_references():
    """Load a fresh answer copy only for the evaluator, never for the model."""
    return json.loads(_REFERENCES.read_text(encoding='utf-8'))


def holdout_manifest():
    """Identify the exact fixture bytes frozen before the first model call."""
    return dict(suite_id=SUITE_ID, case_count=60,
                inputs_sha256=hashlib.sha256(_INPUTS.read_bytes()).hexdigest(),
                reference_sha256=hashlib.sha256(_REFERENCES.read_bytes()).hexdigest())
