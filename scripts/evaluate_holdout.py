"""Compare an explicitly selected local model against the frozen fictional holdout."""
import argparse
import json
from pathlib import Path
import sqlite3
import sys


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from xunhub.holdout_eval import evaluate_holdout
from xunhub.shadow_models import ShadowError


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--endpoint', required=True)
    parser.add_argument('--model', required=True)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--publish-data-dir', type=Path)
    args = parser.parse_args(argv)
    try:
        report = evaluate_holdout(args.endpoint, args.model, args.output,
            publish_data_dir=args.publish_data_dir,
            progress=lambda event: print(json.dumps(event, ensure_ascii=False), flush=True))
    except ShadowError as error:
        print(error.code, file=sys.stderr)
        return 2
    except ValueError as error:
        code = str(error)
        print(code if code in ('output_exists', 'unsafe_publish_database',
                              'invalid_holdout_dataset') else 'invalid_input', file=sys.stderr)
        return 2
    except (OSError, sqlite3.Error):
        print('output_unavailable', file=sys.stderr)
        return 2
    print(json.dumps(dict(event='holdout_complete', run_ids=report['run_ids'],
        model_evaluated=report['model_evaluated'], completed=report['completed'],
        counts=report['counts'], first_attempt_metrics=report['first_attempt_metrics'],
        final_metrics=report['final_metrics']), ensure_ascii=False), flush=True)
    return 0 if report['completed'] and not report['counts']['failed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
