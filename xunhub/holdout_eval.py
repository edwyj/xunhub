"""Explicit local-model evaluation of the frozen fictional temporal holdout.

References are used only after model calls, for comparison and manual review.
Schema validity and mechanical evidence checks do not establish semantic truth.
"""
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import sqlite3
import stat
import time

from pydantic import ValidationError

from .holdout_cases import (get_holdout_inputs, get_holdout_references,
                            holdout_manifest)
from . import shadow_model
from .shadow_model import LocalShadowAnalyzer
from .shadow_models import (POLICY_VERSION, SCHEMA_VERSION, ShadowDraft,
                            ShadowError, ShadowInput, input_fingerprint,
                            validate_draft)
from .shadow_store import ShadowStore
from .shadow_worker import ShadowWorker


_MAX_SECONDS = 1200
_MAX_CLAIMS = 180
_CASE_COUNT = 60
_STATES = ('queued', 'running', 'retry_wait', 'succeeded', 'failed')
_SHADOW_TABLES = {'shadow_runs', 'shadow_jobs', 'shadow_attempts'}


class _Clock:
    monotonic = staticmethod(time.monotonic)
    sleep = staticmethod(time.sleep)

    @staticmethod
    def now():
        return datetime.now(timezone.utc)


def _linked(path):
    if path.is_symlink():
        return True
    try:
        attributes = path.lstat()
    except FileNotFoundError:
        return False
    # Path.is_junction was added in Python 3.12; the documented Windows
    # minimum is 3.11. lstat exposes this bit without following redirects.
    return bool(getattr(attributes, 'st_file_attributes', 0)
                & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _publish_path(directory):
    """Reject redirects and non-shadow schema before creating any output."""
    directory = Path(directory).expanduser().absolute()
    database = directory / 'shadow.sqlite3'
    for parent in (directory, *directory.parents):
        if _linked(parent) or parent.exists() and not parent.is_dir():
            raise ValueError('unsafe_publish_database')
    for path in (database, Path(str(database) + '-wal'), Path(str(database) + '-shm')):
        if _linked(path) or path.exists() and (
                not path.is_file() or path.stat().st_nlink != 1):
            raise ValueError('unsafe_publish_database')
    if database.exists():
        try:
            connection = sqlite3.connect(database.as_uri() + '?mode=ro', uri=True)
            try:
                names = {row[0] for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type IN ('table','view') AND name NOT LIKE 'sqlite_%'")}
                if names and names != _SHADOW_TABLES:
                    raise ValueError('unsafe_publish_database')
            finally:
                connection.close()
        except sqlite3.Error:
            raise ValueError('unsafe_publish_database') from None
    return database


def _contract_manifest():
    return shadow_model.model_contract_manifest()


def _metadata(value):
    """Report only bounded adapter diagnostics, never arbitrary exception data."""
    result = {}
    if type(value) is not dict:
        return result
    for key in ('provider', 'model', 'requested_model'):
        item = value.get(key)
        if isinstance(item, str) and len(item) <= 200 and item.strip() and all(
                ord(character) >= 32 and ord(character) != 127
                and not 0xD800 <= ord(character) <= 0xDFFF for character in item):
            result[key] = item
    result['model_called'] = value.get('model_called') is True
    usage = value.get('usage')
    result['usage'] = {key: amount for key, amount in usage.items()
        if key in ('prompt_tokens', 'completion_tokens', 'total_tokens')
        and type(amount) is int and 0 <= amount <= 2147483647} if type(usage) is dict else {}
    return result


def _snapshots(store, run_ids):
    runs = [store.get_run(run_id) for run_id in run_ids]
    counts = {state: sum(run['counts'][state] for run in runs) for state in _STATES}
    return runs, counts


def _deadline_equal(actual, expected):
    if actual is None or expected is None:
        return actual is expected
    return datetime.fromisoformat(actual) == datetime.fromisoformat(expected)


def _metrics(records):
    metrics = dict(denominator=_CASE_COUNT, structured_jobs=0, validated_jobs=0,
        kind_matches=0, decision_matches=0, deadline_matches=0, all_fields_match=0,
        urgent_misses=0, false_urgent=0, failed_jobs=0, pending_jobs=0,
        needs_context_jobs=0)
    differences = dict(kind=[], decision=[], deadline_at=[])
    for record in records:
        draft, validation = record['actual_draft'], record['validation']
        result = record.get('result') if validation.get('valid') else None
        actual = dict(kind=draft.get('kind') if draft else None,
            decision=result.get('decision') if result else None,
            deadline_at=result.get('deadline_at') if result else None)
        expected = record['expected']
        structured, validated = draft is not None, result is not None
        metrics['structured_jobs'] += structured
        metrics['validated_jobs'] += validated
        metrics['failed_jobs'] += record['status'] == 'failed'
        metrics['pending_jobs'] += record['status'] in ('queued', 'running', 'retry_wait')
        metrics['needs_context_jobs'] += actual['decision'] == 'needs_context'
        metrics['urgent_misses'] += expected['decision'] == 'urgent' and actual['decision'] != 'urgent'
        metrics['false_urgent'] += expected['decision'] != 'urgent' and actual['decision'] == 'urgent'
        matches = dict(kind=structured and actual['kind'] == expected['kind'],
            decision=validated and actual['decision'] == expected['decision'],
            deadline_at=validated and _deadline_equal(actual['deadline_at'], expected['deadline_at']))
        metrics['kind_matches'] += matches['kind']
        metrics['decision_matches'] += matches['decision']
        metrics['deadline_matches'] += matches['deadline_at']
        metrics['all_fields_match'] += validated and all(matches.values())
        for field, matches_reference in matches.items():
            if not matches_reference:
                differences[field].append(dict(case_id=record['case_id'], expected=expected[field],
                    actual=actual[field], status=record['status'], error_code=record.get('error_code')))
    return metrics, differences


def _latency(attempts):
    values = sorted(attempt['latency_seconds'] for attempt in attempts)
    def percentile(fraction):
        return values[max(0, math.ceil(len(values) * fraction) - 1)] if values else None
    return dict(count=len(values), p50=percentile(.5), p95=percentile(.95),
                max=max(values) if values else None)


def evaluate_holdout(endpoint, model, output, publish_data_dir=None, *, analyzer=None,
                     clock=None, progress=None):
    """Run 3 x 20 frozen points; ``analyzer``/``clock`` injection is test-only.

    The CLI never exposes injection. Reports with an injected analyzer explicitly
    identify themselves as tests, even if that analyzer claims model_called=True.
    """
    LocalShadowAnalyzer(endpoint, model)  # Validate explicit local parameters first.
    output = Path(output).expanduser().absolute()
    if output.exists() or output.is_symlink():
        raise ValueError('output_exists')
    database = _publish_path(publish_data_dir) if publish_data_dir is not None else output / 'shadow.sqlite3'
    # Freeze both files before the first model call. Only inputs enter queue jobs.
    dataset = holdout_manifest()
    cases = get_holdout_inputs()
    references = {reference['case_id']: reference for reference in get_holdout_references()}
    if (dataset.get('suite_id') != 'campus-holdout-v1' or dataset.get('case_count') != _CASE_COUNT
            or len(cases) != _CASE_COUNT or len(references) != _CASE_COUNT
            or {case['case_id'] for case in cases} != set(references)):
        raise ValueError('invalid_holdout_dataset')
    fingerprints = {}
    for case in cases:
        source = ShadowInput.model_validate(case['input'])
        fingerprint = input_fingerprint(source)
        if fingerprint in fingerprints:
            raise ValueError('invalid_holdout_dataset')
        fingerprints[fingerprint] = case['case_id']
    contract = _contract_manifest()
    output.mkdir(parents=True, exist_ok=False)
    store = ShadowStore(database)
    run_ids = [store.create_run(dataset['suite_id'], 'local', cases[offset:offset + 20])
               for offset in range(0, _CASE_COUNT, 20)]
    clock = clock or _Clock()
    started = clock.monotonic()
    started_utc = clock.now().isoformat()
    deadline = started + _MAX_SECONDS
    attempts = []
    by_case = {case['case_id']: [] for case in cases}
    injected = analyzer is not None

    def analyze(source):
        began = clock.monotonic()
        case_id = fingerprints[input_fingerprint(source)]
        attempt = dict(case_id=case_id, number=len(by_case[case_id]) + 1,
            structured_output=False, actual_draft=None, metadata={},
            validation=dict(valid=False, error_code=None), error_code=None)
        try:
            remaining = deadline - clock.monotonic()
            if remaining <= 0:
                raise ShadowError('model_timeout')
            selected = analyzer if injected else LocalShadowAnalyzer(endpoint, model,
                timeout_seconds=min(20, remaining))
            value = selected(source)
            if (type(value) is not tuple or len(value) != 2 or
                    not isinstance(value[0], ShadowDraft) or type(value[1]) is not dict):
                raise ShadowError('invalid_model_output')
            draft, metadata = value
            try:
                draft = ShadowDraft.model_validate(draft.model_dump(mode='json'))
            except (ValidationError, ValueError, TypeError):
                raise ShadowError('invalid_model_output') from None
            attempt.update(structured_output=True, actual_draft=draft.model_dump(mode='json'),
                           metadata=_metadata(metadata))
            try:
                checked = validate_draft(source, draft)
                attempt['validation'] = dict(valid=True, error_code=None,
                    result=checked.model_dump(mode='json'))
            except ShadowError as error:
                attempt['validation'] = dict(valid=False, error_code=error.code)
                attempt['error_code'] = error.code
            return draft, metadata
        except ShadowError as error:
            attempt['error_code'] = error.code
            attempt['validation'] = dict(valid=False, error_code=error.code)
            raise
        except Exception:
            attempt['error_code'] = 'analysis_failed'
            attempt['validation'] = dict(valid=False, error_code='analysis_failed')
            raise ShadowError('analysis_failed', retryable=True) from None
        finally:
            attempt['latency_seconds'] = round(max(0, clock.monotonic() - began), 6)
            attempts.append(attempt)
            by_case[case_id].append(attempt)

    workers = [ShadowWorker(store, analyze, run_id, clock=clock.now) for run_id in run_ids]
    claims = 0
    next_progress = 10
    while claims < _MAX_CLAIMS and clock.monotonic() < deadline:
        runs, counts = _snapshots(store, run_ids)
        terminal = counts['succeeded'] + counts['failed']
        while terminal >= next_progress:
            event = dict(event='holdout_progress', completed_jobs=next_progress,
                         denominator=_CASE_COUNT, claims=claims, counts=counts)
            if progress is not None:
                progress(event)
            next_progress += 10
        if terminal == _CASE_COUNT:
            break
        claimed = False
        for worker in workers:
            if claims >= _MAX_CLAIMS or clock.monotonic() >= deadline:
                break
            if worker.run_once():
                claims += 1
                claimed = True
                attempt = attempts[-1]
                after = store.get_run(worker.run_id)
                job = next(job for job in after['jobs'] if job['case_id'] == attempt['case_id'])
                attempt.update(job_status=job['status'], result=job['result'])
                if job['error_code'] is not None:
                    attempt['error_code'] = job['error_code']
                # Preserve each finished attempt, including the worker/store's
                # result after mechanical validation and metadata checks.
                with (output / 'attempts.jsonl').open('a', encoding='utf-8', newline='\n') as stream:
                    stream.write(json.dumps(attempt, ensure_ascii=False, allow_nan=False) + '\n')
                # Recompute progress after every point, so a "10 completed"
                # event carries exactly that many terminal jobs in its counts.
                break
        if not claimed:
            waits = [(datetime.fromisoformat(job['next_attempt_at']) - clock.now()).total_seconds()
                for run in runs for job in run['jobs']
                if job['status'] == 'retry_wait' and job['next_attempt_at']]
            delay = min(waits) if waits else .1
            clock.sleep(max(.001, min(.25, max(.001, delay), deadline - clock.monotonic())))
    runs, counts = _snapshots(store, run_ids)
    terminal = counts['succeeded'] + counts['failed']
    while terminal >= next_progress:
        if progress is not None:
            progress(dict(event='holdout_progress', completed_jobs=next_progress,
                          denominator=_CASE_COUNT, claims=claims, counts=counts))
        next_progress += 10
    jobs = []
    first_records = []
    for run in runs:
        for job in run['jobs']:
            history = by_case[job['case_id']]
            latest = history[-1] if history else {}
            reference = references[job['case_id']]
            item = {key: job[key] for key in ('case_id', 'input_hash', 'input', 'status',
                'attempts', 'total_attempts', 'error_code', 'result', 'metadata')}
            item.update(run_id=run['id'], category=reference['category'],
                expected=reference['expected'], review_points=reference['review_points'],
                actual_draft=latest.get('actual_draft'),
                validation=latest.get('validation', dict(valid=False, error_code=None)))
            jobs.append(item)
            first = history[0] if history else {}
            first_records.append(dict(case_id=item['case_id'], expected=item['expected'],
                actual_draft=first.get('actual_draft'),
                validation=first.get('validation', dict(valid=False, error_code=None)),
                result=first.get('result'),
                status=('succeeded' if first.get('job_status') == 'succeeded' else
                        'failed' if history else 'queued'), error_code=first.get('error_code')))
    final_metrics, differences = _metrics(jobs)
    first_metrics, first_differences = _metrics(first_records)
    usage = {}
    for attempt in attempts:
        for key, value in attempt['metadata'].get('usage', {}).items():
            usage[key] = usage.get(key, 0) + value
    model_outputs = sum(any(attempt['metadata'].get('model_called') is True
                            for attempt in history) for history in by_case.values())
    model_evaluated = not injected and model_outputs > 0
    completed = terminal == _CASE_COUNT
    report = dict(report_version=1, suite_id=dataset['suite_id'], independent_holdout=True,
        fictional_only=True, provider='local', dataset=dataset, model_contract=contract,
        policy_version=POLICY_VERSION, schema_version=SCHEMA_VERSION,
        requested_model=model, actual_models=sorted({attempt['metadata']['model']
            for attempt in attempts if 'model' in attempt['metadata']}),
        evaluation_type='test_injected_analyzer' if injected else
            'local_model_comparison' if model_evaluated else 'local_model_attempt',
        model_evaluated=model_evaluated, model_output_jobs=model_outputs if not injected else 0,
        denominator=_CASE_COUNT, run_ids=run_ids, store_path=str(database), completed=completed,
        stop_reason='completed' if completed else 'claim_budget_exhausted'
            if claims >= _MAX_CLAIMS else 'time_budget_exhausted',
        counts=counts, total_claims=claims,
        started_utc=started_utc, finished_utc=clock.now().isoformat(),
        elapsed_seconds=round(max(0, clock.monotonic() - started), 6),
        limits=dict(max_claims=_MAX_CLAIMS, max_seconds=_MAX_SECONDS,
                    max_attempts_per_job=3, call_timeout_seconds=20),
        first_attempt_metrics=first_metrics, final_metrics=final_metrics,
        first_attempt_differences=first_differences, differences=differences,
        latency_seconds=_latency(attempts), usage=usage, jobs=jobs, attempts=attempts,
        interpretation=dict(reference='Pre-frozen reference labels for comparison; not human-verified truth.',
            review_points='Manual review guidance only; never string-match scoring.',
            structured_output='Schema-valid output alone does not establish semantic correctness.',
            failed_denominator='All 60 points remain in every metric denominator.'))
    (output / 'report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2,
        allow_nan=False) + '\n', encoding='utf-8', newline='\n')
    return report
