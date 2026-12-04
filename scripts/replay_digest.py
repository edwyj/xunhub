"""Replay fictional cases through the native capture-to-digest path."""
from collections import Counter
from argparse import ArgumentParser
from datetime import datetime, timedelta
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import time
import unicodedata

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from xunhub.local_digest import LocalDigest, _scope
from xunhub.local_digest_runtime import ManagedDigestTransport
from xunhub.local_digest_summary import conversation_windows
from xunhub.models import IncomingEvent
from xunhub.monitoring import MonitorRegistry
from xunhub.notice_validity import CHINA
from xunhub.service import HubService
from xunhub.store import Store

START = datetime(2026, 11, 10, 10, tzinfo=CHINA)
DAY = START.date().isoformat()
ACCOUNTS = {'wechat': 'fictional-wechat', 'qq': '9300000'}
NAMES = {'class': '虚构课程群', 'volunteer': '虚构志愿群', 'market': '虚构校园集市', 'club': '虚构活动群'}
MODEL_ALIAS = 'xunhub-qwen-digest'


def save(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


def log(path, value):
    with path.open('a', encoding='utf-8') as stream:
        stream.write(json.dumps(value, ensure_ascii=False) + '\n')


class RecordingTransport(ManagedDigestTransport):
    def __init__(self, output, options):
        super().__init__(options.server, options.model, MODEL_ALIAS, threads=options.threads, idle_seconds=60,
                         timeout_seconds=40, log_path=output / 'llama.log')
        self.output = output
        self.limit = options.request_cap
        self.case = None
        self.count = 0

    def request_json(self, payload):
        if self.count >= self.limit:
            raise RuntimeError('replay request limit reached')
        self.count += 1
        request = dict(case=self.case, sequence=self.count, payload=payload)
        started = time.monotonic()
        log(self.output / 'requests.jsonl', request)
        try:
            response, metrics = super().request_json(payload)
        except Exception as error:
            log(self.output / 'responses.jsonl', dict(case=self.case, sequence=self.count,
                error=getattr(error, 'code', type(error).__name__), seconds=round(time.monotonic()-started, 2)))
            raise
        log(self.output / 'responses.jsonl', dict(case=self.case, sequence=self.count, response=response,
            metrics=metrics, seconds=round(time.monotonic()-started, 2)))
        return response, metrics


def build(case, condition, directory, transport):
    store = Store(directory / 'xunhub.sqlite3')
    registry = MonitorRegistry(store)
    sources = {}
    for index, source in enumerate(dict.fromkeys(message['source'] for message in case['messages'])):
        platform = 'wechat' if source == 'class' else 'qq'
        target_id = f'fictional_{source}@chatroom' if platform == 'wechat' else str(931000 + index)
        account = ACCOUNTS[platform]
        registry.seed(platform, account, [('group', target_id, NAMES.get(source, '虚构' + source))])
        sources[source] = next(target for target in registry.active(platform, account)
                               if target.target_id == target_id)
    hub = HubService(store)
    numbered = {}
    moments = []
    for number, message in enumerate(case['messages'], 1):
        target = sources[message['source']]
        moment = START + timedelta(minutes=message.get('at', number - 1))
        moments.append(moment)
        sender = message.get('sender', '虚构群公告发件人')
        actor = 'fictional-' + hashlib.sha256(sender.encode()).hexdigest()[:10]
        reply = message.get('reply_to')
        if reply is not None and (not 1 <= reply < number or case['messages'][reply - 1]['source'] != message['source']):
            raise ValueError(f'invalid reply {case["id"]}/{number}')
        raw = dict(account_id=target.account_id, sender_id=actor, platform_actor_id=actor, decoded=True)
        if target.platform == 'wechat':
            raw.update(local_type=1)
        else:
            raw.update(msg_type=2, text_complete=True)
        event = IncomingEvent(platform=target.platform, source_id=target.source_id, source_name=target.name,
            message_id=f'fiction-{number}', sender=sender, content=message['text'], completeness='full',
            capture_method=target.platform + '_db', original_timestamp=moment, observed_at=moment,
            reply_to=f'fiction-{reply}' if reply is not None else None,
            raw=raw)
        saved = hub.ingest(event)
        if saved['processing_status'] != 'done' or saved['duplicate']:
            raise RuntimeError(f'ingest failed for {case["id"]}/{number}')
        numbered[saved['message_id']] = number
    clock = max(moments) + timedelta(minutes=10)
    digest = LocalDigest(store, ACCOUNTS, transport=transport, model=MODEL_ALIAS, clock=lambda: clock)
    for source, target in sources.items():
        digest.preferences(target.source_id, '本班学生' if source == 'class' else '', '',
                           attachment_policy='text_only' if source == 'market' else 'context')
    if condition == 'approved':
        preference = case['preferences']
        target = sources[preference['source']]
        # The consent/feedback path already has its own tests. Seed the approved
        # end state to isolate the impact of adding a *single* approved rule.
        with store.connection() as db:
            db.execute('INSERT INTO digest_feedback_decisions VALUES(?,?,?,?,?,?)',
                       ('fictional-approved', _scope(target), preference['topic'], preference['feedback'],
                        'applied', '[]'))
    with store.connection() as db:
        state, messages = digest._state(db, DAY, clock)
    windows = conversation_windows(messages, state)
    active = {source: state[target.source_id].get('approved_guidelines', ()) for source, target in sources.items()}
    if condition == 'approved' and active[preference['source']] != (preference['guideline'],):
        raise RuntimeError(f'approval treatment mismatch in {case["id"]}')
    return digest, numbered, state, windows


def replay(case, condition, output, transport, dry_run):
    label = f'{case["id"]}-{condition}'
    directory = output / label
    directory.mkdir()
    digest, numbered, state, windows = build(case, condition, directory, transport)
    counts = Counter(state[window.source_id]['name'] for window in windows)
    plan = dict(case=case['id'], condition=condition, messages=len(numbered), window_counts=dict(counts),
                windows=[dict(source=state[window.source_id]['name'], focus=[numbered[msg.id] for msg in window.messages],
                              context=[numbered[msg.id] for msg in window.context],
                              evidence_fields=[[numbered[msg.id], msg.rule_kind, msg.deadline]
                                               for msg in (*window.context, *window.messages)]) for window in windows])
    log(output / 'input-summary.jsonl', plan)
    if dry_run:
        print(label, json.dumps(dict(counts), ensure_ascii=False), flush=True)
        return
    transport.case = label
    started = time.monotonic()
    before = transport.count
    try:
        # A window produces at most three model topics plus its rule evidence.
        # Each day-merge step consumes multiple topics, so the input count bounds
        # even a fixture with many protected notices.
        for _ in range(2 * len(numbered) + 1):
            if not digest.run_batch(DAY):
                break
        value = digest.view(DAY)
        if value['status'] != 'ready' or value['pending']:
            raise RuntimeError(f'digest did not finish for {label}')
        entries = [dict(kind=entry['kind'], text=entry['text'],
                        evidence=[numbered[part['id']] for part in entry['evidence']])
                   for entry in value['entries']]
        result = dict(case=case['id'], condition=condition, entries=entries,
                      seconds=round(time.monotonic()-started, 2), requests=transport.count-before)
    except Exception as error:
        result = dict(case=case['id'], condition=condition,
                      error=getattr(error, 'code', type(error).__name__),
                      seconds=round(time.monotonic()-started, 2), requests=transport.count-before)
    save(directory / 'result.json', result)
    log(output / 'results.jsonl', result)
    print(json.dumps(result, ensure_ascii=False), flush=True)
    return 'error' not in result


def _normalize(text):
    return ''.join(unicodedata.normalize('NFKC', text).casefold().split())


def score_run(output):
    """Check frozen, objective evidence constraints. Fact quality is reviewed separately."""
    cases = {case['id']: case for case in json.loads((output / 'cases.json').read_text(encoding='utf-8-sig'))}
    scored = []
    for line in (output / 'results.jsonl').read_text(encoding='utf-8').splitlines():
        result = json.loads(line)
        case = cases[result['case']]
        expected = case.get('expected', {})
        if result['condition'] == 'approved':
            expected = case.get('preferences', {}).get('expected', expected)
        gates = expected.get('gates', {})
        if not gates:
            continue
        entries = result.get('entries', [])
        evidence = [set(entry['evidence']) for entry in entries]
        cited = set().union(*evidence)
        kinds = {entry['kind'] for entry in entries}
        texts = [_normalize(entry['text']) for entry in entries]
        checks = {}
        for gate, value in gates.items():
            if gate == 'separate_evidence':
                checks[gate] = all(set(group) <= cited and all(len(set(group) & refs) <= 1 for refs in evidence)
                                   for group in value)
            elif gate == 'cooccurring_evidence':
                checks[gate] = all(any(set(group) <= refs for refs in evidence) for group in value)
            elif gate == 'forbidden_evidence':
                checks[gate] = cited.isdisjoint(value)
            elif gate == 'forbidden_kinds':
                checks[gate] = kinds.isdisjoint(value)
            elif gate == 'forbidden_text':
                checks[gate] = all(not any(_normalize(term) in text for text in texts) for term in value)
            elif gate == 'required_text':
                checks[gate] = all(any(_normalize(term) in text for text in texts) for term in value)
            elif gate == 'min_entries':
                checks[gate] = len(entries) >= value
            elif gate == 'max_entries':
                checks[gate] = len(entries) <= value
            else:
                raise ValueError(f'Unknown objective gate: {gate}')
        scored.append(dict(case=result['case'], condition=result['condition'], checks=checks,
                           passed='error' not in result and all(checks.values())))
    if scored:
        path = output / 'gates.json'
        with path.open('x', encoding='utf-8') as stream:
            json.dump(scored, stream, ensure_ascii=False, indent=2)
            stream.write('\n')
        print(f'Objective checks: {sum(row["passed"] for row in scored)}/{len(scored)} cases', flush=True)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('--input', type=Path, help='JSON array of fictional replay cases')
    parser.add_argument('--output', type=Path, help='New directory to retain this run')
    parser.add_argument('--score', type=Path, help='Check frozen objectives of a previously saved run')
    parser.add_argument('--check', action='store_true')
    parser.add_argument('--case', action='append', default=[])
    parser.add_argument('--server', type=Path, help='CPU llama.cpp llama-server executable')
    parser.add_argument('--model', type=Path, help='Local GGUF weights')
    parser.add_argument('--threads', type=int, default=4)
    parser.add_argument('--request-cap', type=int, default=28)
    options = parser.parse_args()
    if options.score:
        score_run(options.score.resolve())
        return 0
    if not options.input or not options.output:
        parser.error('provide --input and --output for a new replay')
    if not 1 <= options.threads <= 16 or options.request_cap < 1:
        parser.error('threads must be 1–16 and the request cap must be positive')
    if not options.check:
        if not options.server or not options.model or not options.server.is_file() or not options.model.is_file():
            parser.error('provide existing --server and --model files for CPU replay')
    input_bytes = options.input.read_bytes()
    cases = json.loads(input_bytes.decode('utf-8-sig'))
    if not isinstance(cases, list) or not cases:
        parser.error('case file must contain a nonempty array')
    if any(not isinstance(case, dict) or not isinstance(case.get('id'), str)
           or not re.fullmatch(r'[a-z0-9][a-z0-9_-]{0,79}', case['id'])
           or not isinstance(case.get('messages'), list) or not case['messages'] for case in cases):
        parser.error('cases need a lowercase id and a nonempty list of messages')
    case_ids = {case['id'] for case in cases}
    if len(case_ids) != len(cases):
        parser.error('case IDs must be unique')
    if options.case:
        if not set(options.case) <= case_ids:
            parser.error('unknown case')
        cases = [case for case in cases if case['id'] in options.case]
    output = options.output.resolve()
    output.mkdir(parents=True)
    (output / 'cases.json').write_bytes(input_bytes)
    (output / 'replay_digest.py').write_bytes(Path(__file__).read_bytes())
    version = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip()
    patch = subprocess.check_output(['git', 'diff', '--no-ext-diff', 'HEAD', '--', 'xunhub'], cwd=ROOT)
    if patch:
        (output / 'production.patch').write_bytes(patch)
    save(output / 'environment.json', dict(commit=version, data='fictional only',
         case_sha256=hashlib.sha256(input_bytes).hexdigest(), model=options.model.name if options.model else None,
         server=options.server.name if options.server else None, threads=options.threads, gpu_layers=0,
         context=2048, request_cap=options.request_cap, dry_run=options.check, subset=options.case))
    print(f'Output: {output}', flush=True)
    transport = None if options.check else RecordingTransport(output, options)
    failed = False
    try:
        for case in cases:
            failed |= replay(case, 'baseline', output, transport, options.check) is False
            if 'preferences' in case:
                failed |= replay(case, 'approved', output, transport, options.check) is False
    finally:
        if transport:
            transport.close()
    if not options.check:
        score_run(output)
    return int(failed)


if __name__ == '__main__':
    sys.exit(main())
