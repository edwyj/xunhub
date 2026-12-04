"""Sample idle XunHub usage for a bounded window and write a JSON report.

Counts only llama children of the XunHub web process (matched by command line),
so unrelated llama instances on the same machine are not attributed to XunHub.
"""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import time

import psutil

INTERVAL_SECONDS = 15
MAX_MINUTES = 240


def parse_args(argv=None):
    parser = argparse.ArgumentParser(prog='sample_idle')
    parser.add_argument('--minutes', type=int, required=True)
    parser.add_argument('--output', required=True)
    parser.add_argument('--interval', type=float, default=INTERVAL_SECONDS)
    parser.add_argument('--port', type=int, default=8767)
    args = parser.parse_args(argv)
    if not 1 <= args.minutes <= MAX_MINUTES:
        raise ValueError('minutes must be within 1..%d' % MAX_MINUTES)
    if not 1 <= args.interval <= 300:
        raise ValueError('interval must be within 1..300 seconds')
    return args


def _model_children():
    pids = []
    for process in psutil.process_iter(['pid', 'cmdline']):
        try:
            command = ' '.join(process.info['cmdline'] or [])
        except (psutil.Error, TypeError):
            continue
        normalized = command.replace('\\', '/').lower()
        executable = normalized.split(' ', 1)[0]
        if 'llama-server' in executable and 'xunhub' in normalized:
            pids.append(process.info['pid'])
    return sorted(set(pids))


def _xunhub_process(port):
    needle = f'--port {port}'
    for process in psutil.process_iter(['pid', 'cmdline']):
        try:
            command = ' '.join(process.info['cmdline'] or [])
        except (psutil.Error, TypeError):
            continue
        normalized = command.replace('\\', '/').lower()
        executable = normalized.split(' ', 1)[0]
        if 'python' in executable and 'xunhub' in normalized and needle in command:
            return process
    return None


def service_stats(port, *, port_override=None):
    """Queue depth and last batch seconds from the live service (None on failure)."""
    import urllib.request
    url = 'http://127.0.0.1:%d/api/model/settings' % (port_override or port)
    try:
        with urllib.request.urlopen(url, timeout=5) as response:
            body = json.loads(response.read().decode('utf-8'))
        digest = (((body.get('state') or {}).get('stats') or {}).get('digest') or {})
        return {'queue_depth': digest.get('queue_depth'),
                'last_batch_seconds': digest.get('last_seconds')}
    except Exception:
        return {'queue_depth': None, 'last_batch_seconds': None}


def sample_once(*, queue_depth=None, last_batch_seconds=None, child_pids=None,
                power_plugged=None, port=8767):
    process = _xunhub_process(port)
    memory = process.memory_info().rss / 1024 ** 2 if process is not None else 0.0
    cpu = process.cpu_percent(interval=None) if process is not None else 0.0
    battery = psutil.sensors_battery()
    return {
        'timestamp': datetime.now(timezone.utc).isoformat(),
        'cpu_percent': round(float(cpu), 1),
        'rss_mib': round(memory, 1),
        'model_children': len(child_pids) if child_pids is not None else len(_model_children()),
        'queue_depth': queue_depth,
        'power_plugged': power_plugged if power_plugged is not None
        else (battery.power_plugged if battery is not None else None),
        'last_batch_seconds': last_batch_seconds,
    }


def _summary(samples):
    memory = [row['rss_mib'] for row in samples]
    children = [row['model_children'] for row in samples]
    return {
        'samples': len(samples),
        'rss_mib_peak': max(memory) if memory else None,
        'rss_mib_avg': round(sum(memory) / len(memory), 1) if memory else None,
        'model_children_peak': max(children) if children else 0,
        'with_model_children': sum(1 for value in children if value),
    }


def write_report(path, samples):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({'samples': samples, 'summary': _summary(samples)},
                               ensure_ascii=False, indent=2), encoding='utf-8')
    return path


def main(argv=None):
    args = parse_args(argv)
    deadline = time.monotonic() + args.minutes * 60
    samples = []
    while True:
        stats = service_stats(args.port)
        samples.append(sample_once(port=args.port, **stats))
        if time.monotonic() + args.interval > deadline:
            break
        time.sleep(args.interval)
    write_report(args.output, samples)
    print(json.dumps(_summary(samples), ensure_ascii=False))
    return 0


if __name__ == '__main__':
    sys.exit(main())
