"""Run the registered fictional development suite through the durable shadow queue.

Scripted results are reference replays, not a measurement of model accuracy.
Local calls require explicit parameters and never start a model process.
"""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import time


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from xunhub.shadow_fixtures import get_suite, queue_cases, scripted_analyzer
from xunhub.shadow_model import LocalShadowAnalyzer
from xunhub.shadow_models import ShadowError, ShadowInput, input_fingerprint
from xunhub.shadow_store import ShadowStore
from xunhub.shadow_worker import ShadowWorker


_MAX_CLAIMS = 72
_MAX_SECONDS = 300


def _drive(store, worker, run_id, deadline):
    claims = 0
    while claims < _MAX_CLAIMS and time.monotonic() < deadline:
        snapshot = store.get_run(run_id)
        counts = snapshot['counts']
        if not any(counts[state] for state in ('queued', 'running', 'retry_wait')):
            break
        if worker.run_once():
            claims += 1
            continue
        # No ready claim is not completion: a retry may still be in backoff.
        waits = []
        for job in snapshot['jobs']:
            if job['status'] == 'retry_wait' and job['next_attempt_at']:
                due = datetime.fromisoformat(job['next_attempt_at'])
                waits.append((due - datetime.now(timezone.utc)).total_seconds())
        delay = max(.01, min(waits)) if waits else .1
        time.sleep(max(0, min(.25, delay, deadline - time.monotonic())))
    return claims, store.get_run(run_id)


def _report(run, cases, attempts, claims, elapsed, provider):
    expected = {case['case_id']: case['expected'] for case in cases}
    dispositions, deadlines = [], []
    errors = {'evidence_errors': 0, 'deadline_errors': 0, 'other_failures': 0}
    jobs = []
    for job in run['jobs']:
        result = job['result']
        if job['status'] == 'succeeded':
            want = expected[job['case_id']]
            if result['decision'] != want['decision']:
                dispositions.append(dict(case_id=job['case_id'], expected=want['decision'],
                                         actual=result['decision']))
            if result['deadline_at'] != want['deadline_at']:
                deadlines.append(dict(case_id=job['case_id'], expected=want['deadline_at'],
                                      actual=result['deadline_at']))
        elif job['error_code'] == 'invalid_evidence':
            errors['evidence_errors'] += 1
        elif job['error_code'] == 'deadline_unverified':
            errors['deadline_errors'] += 1
        elif job['status'] == 'failed':
            errors['other_failures'] += 1
        jobs.append({key: job[key] for key in ('case_id', 'input', 'status', 'attempts',
                                              'error_code', 'result', 'metadata')})
    usage = {}
    for attempt in attempts:
        for key, value in attempt.get('metadata', {}).get('usage', {}).items():
            if type(value) is int and 0 <= value <= 2147483647:
                usage[key] = usage.get(key, 0) + value
    latencies = [attempt['latency_seconds'] for attempt in attempts]
    comparison = dict(disposition_differences=dispositions, deadline_differences=deadlines)
    pending = sum(run['counts'][state] for state in ('queued', 'running', 'retry_wait'))
    model_output_jobs = len({attempt['case_id'] for attempt in attempts
                             if attempt.get('metadata', {}).get('model_called') is True})
    model_evaluated = provider == 'local' and model_output_jobs > 0
    report = dict(report_version=1, suite_id=run['suite_id'], provider=provider,
        run_id=run['id'], policy_version=run['policy_version'], schema_version=run['schema_version'],
        development_case_count=len(cases), independent_holdout=False,
        model_evaluated=model_evaluated,
        attempted_jobs=len({attempt['case_id'] for attempt in attempts}),
        model_output_jobs=model_output_jobs,
        evaluation_type=('reference_replay' if provider == 'scripted' else
                         'local_model_comparison' if model_evaluated else 'local_model_attempt'),
        completed=pending == 0, counts=run['counts'], total_claims=claims,
        elapsed_seconds=round(elapsed, 6),
        limits=dict(max_claims=_MAX_CLAIMS, max_seconds=_MAX_SECONDS),
        structured=dict(outputs=sum(item['structured_output'] for item in attempts),
                        passed_jobs=run['counts']['succeeded'], **errors),
        latency_seconds=dict(count=len(latencies), minimum=min(latencies, default=0),
            maximum=max(latencies, default=0),
            mean=sum(latencies) / len(latencies) if latencies else 0),
        usage=usage, jobs=jobs, attempts=attempts)
    report['reference_replay' if provider == 'scripted' else 'model_comparison'] = comparison
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--adapter', required=True, choices=('scripted', 'local'))
    parser.add_argument('--suite', default='campus-v1', choices=('campus-v1',))
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--endpoint')
    parser.add_argument('--model')
    args = parser.parse_args(argv)
    if args.adapter == 'local' and (not args.endpoint or not args.model):
        parser.error('local adapter requires explicit --endpoint and --model')
    if args.adapter == 'scripted' and (args.endpoint is not None or args.model is not None):
        parser.error('--endpoint and --model require the local adapter')
    try:
        # Validate endpoint/model before any directory/database is created.
        if args.adapter == 'local':
            LocalShadowAnalyzer(args.endpoint, args.model)
        cases = get_suite(args.suite)
        args.output.mkdir(parents=True, exist_ok=False)
        store = ShadowStore(args.output / 'shadow.sqlite3')
        run_id = store.create_run(args.suite, args.adapter, queue_cases(args.suite))
        started = time.monotonic()
        deadline = started + _MAX_SECONDS
        attempts = []
        fingerprints = {input_fingerprint(ShadowInput.model_validate(case['input'])):
            case['case_id'] for case in cases}

        def analyze(source):
            began = time.monotonic()
            attempt = dict(case_id=fingerprints[input_fingerprint(source)],
                           structured_output=False)
            try:
                if args.adapter == 'scripted':
                    draft, metadata = scripted_analyzer(source)
                else:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise ShadowError('model_timeout')
                    draft, metadata = LocalShadowAnalyzer(args.endpoint, args.model,
                        timeout_seconds=min(20, remaining))(source)
                attempt.update(structured_output=True, metadata=metadata)
                return draft, metadata
            except ShadowError as error:
                attempt['error_code'] = error.code
                raise
            finally:
                attempt['latency_seconds'] = round(time.monotonic() - began, 6)
                attempts.append(attempt)

        worker = ShadowWorker(store, analyze, run_id)
        claims, snapshot = _drive(store, worker, run_id, deadline)
        report = _report(snapshot, cases, attempts, claims, time.monotonic() - started,
                         args.adapter)
        (args.output / 'report.json').write_text(json.dumps(report, ensure_ascii=False,
            indent=2, allow_nan=False) + '\n', encoding='utf-8', newline='\n')
        print(json.dumps(dict(run_id=run_id, evaluation_type=report['evaluation_type'],
                              completed=report['completed'], counts=report['counts'])))
        return 0 if report['completed'] and not report['counts']['failed'] else 1
    except ShadowError as error:
        print(error.code, file=sys.stderr)
        return 2
    except OSError:
        print('output_unavailable', file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
