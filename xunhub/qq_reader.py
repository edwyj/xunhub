"""Replay-safe official QQ local database reader; never sends or logs in.

The stop file interrupts idle waits within 100ms. A synchronous bounded
snapshot must complete or time out before shutdown can finish.
"""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sys
import time

from .config import ROOT, Settings
from .qq_provider import ScopeReadFailure, ScopeReadFallback, read_failure_code
from .service import HubService
from .store import Store


_ROW_LIMIT = 10000
_RECONCILE_SECONDS = 60
_OVERLAP_SECONDS = 120
_RECONCILE_WINDOW = 86400
_RECOVERY_WINDOW = 7 * _RECONCILE_WINDOW
_RECOVERY_GRACE_SECONDS = 10 * 60
_CATALOG_REFRESH_SECONDS = 300


def _safe_error(error):
    name = type(error).__name__
    return name if re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]{0,79}',name) else 'Exception'


class QQReader:
    """Persist raw first and only then the group's time/ID checkpoint.

    IDs are opaque identities; last_id is never a numeric high-water SQL
    filter. Frequent overlap, daily reconciliation and bounded recovery after
    a long interruption cover different late-arrival windows.
    """

    def __init__(self, store, settings, provider, *, clock=time.time, registry=None):
        if (not settings.qq_database.enabled or not settings.qq_account_id
                or (not settings.qq_groups and registry is None) or settings.qq_background.enabled):
            raise ValueError('qq_database_binding_invalid')
        self.store, self.settings, self.provider, self.clock = store,settings,provider,clock
        self.account = settings.qq_account_id
        self.groups = dict(settings.qq_groups)
        self.registry = registry
        self.monitors = {}
        self._unavailable = set()
        self._catalog_observed = None
        self.hub = HubService(store)
        self._restart = True

    def _refresh_targets(self):
        if self.registry is None:
            return
        active = self.registry.active('qq', self.account)
        groups = {target.target_id: target.name for target in active if target.kind == 'group'}
        people = {target.target_id: target.name for target in active if target.kind == 'direct'}
        self.monitors = {('direct:' if target.kind == 'direct' else '') + target.target_id: target
                         for target in active}
        self.groups = {**groups, **{'direct:' + target: name for target, name in people.items()}}
        self.provider.set_targets(groups, people)

    def _catalog_due(self, now):
        return self.registry is not None and (self._catalog_observed is None
            or now - self._catalog_observed >= _CATALOG_REFRESH_SECONDS)

    def _discover(self, entries):
        self.registry.discover('qq', self.account, entries)
        self._catalog_observed = self._now()

    def _selection_start(self, group):
        target = self.monitors.get(group)
        if target is None or target.selected_at is None:
            return None
        # QQ records only second-resolution times. At the selection second, the
        # ordering of a message before or after that Web UI action is unknown.
        return int(target.selected_at) + 1

    def _collector_key(self, target):
        return f'qq_database:{self.account}:{target.kind}:{target.target_id}'

    def collector_keys(self):
        return {'qq_database', *(self._collector_key(target) for target in self.monitors.values())}

    def _report_backfill(self, scopes, states):
        detail = 'XunHub 正在自动补采 QQ 消息'
        gap_detail = detail + '。更早的消息可能没收全，无需操作'
        has_gap = any(state.get('gap') is True for state in states.values())
        self.store.collector_state('qq_database', 'catching_up_with_gap' if has_gap else 'catching_up',
                                   gap_detail if has_gap else detail)
        for scope in scopes:
            target = self.monitors.get(scope)
            if target is not None:
                has_gap = states[scope].get('gap') is True
                self.store.collector_state(self._collector_key(target),
                    'catching_up_with_gap' if has_gap else 'catching_up', gap_detail if has_gap else detail)

    def _report(self, stopped=False):
        if not self.groups:
            self.store.collector_state('qq_database', 'stopped' if stopped else 'paused', '未选择QQ监听对象')
            return
        states = {scope: self.store.qq_database_checkpoint(self.account, scope) or {}
                  for scope in self.groups}
        gap = any(state.get('gap') is True for state in states.values())
        gap_detail = 'QQ 已恢复接收。此前部分时段的消息可能没收全，无需操作'
        healthy_detail = '本地记录已读取；补扫范围外和客户端未同步内容覆盖未知'
        detail = gap_detail if gap else healthy_detail
        if self._unavailable:
            detail = '部分监听对象读取失败；对应会话覆盖未知'
        self.store.collector_state('qq_database','stopped' if stopped else 'gap' if gap else 'receiving',detail)
        for scope, target in self.monitors.items():
            has_gap = states[scope].get('gap') is True
            status = 'gap' if has_gap else 'receiving'
            detail = gap_detail if has_gap else healthy_detail
            if scope in self._unavailable:
                status, detail = 'disconnected', '此会话的本地记录无法读取；覆盖未知'
            self.store.collector_state(self._collector_key(target), 'stopped' if stopped else status, detail)

    def _disconnected(self):
        try:
            for key in self.collector_keys():
                self.store.collector_state(key, 'disconnected',
                    'QQ客户端未确认在线，或本地库读取/存储失败；当前覆盖未知，等待恢复')
        except Exception:
            # Diagnostic storage may be the same failing dependency. It must
            # not replace the original read/write error returned to the runner.
            pass

    def _read(self, since, states, *, fallback_since=None):
        try:
            options = {'fallback_since': fallback_since} if fallback_since else {}
            if self._catalog_due(self._now()):
                options['discover'] = self._discover
            result = self.provider.read(since, **options)
            if not isinstance(result, dict) or set(result) != set(self.groups):
                raise ValueError('qq_database_rows_invalid')
            for group, rows in result.items():
                if isinstance(rows, ScopeReadFailure):
                    continue
                if isinstance(rows, ScopeReadFallback) and group in (fallback_since or {}):
                    rows = rows.rows
                if not isinstance(rows, (list, tuple)) or len(rows) > _ROW_LIMIT:
                    raise ValueError('qq_database_rows_invalid')
            return result
        except Exception as error:
            # Preserve positions while retaining a persistent coverage doubt.
            # A later success is not proof that a failed bounded page was complete.
            failure = dict(code=read_failure_code(error),
                           observed_at=datetime.now(timezone.utc).isoformat())
            for group,state in states.items():
                try:
                    self.store.save_qq_database_checkpoint(self.account,group,
                        {**state,'gap':True,'last_read_failure':failure})
                except Exception:
                    # Keep attempting the other groups and re-raise the read
                    # error even if its diagnostic cannot be persisted.
                    pass
            self._disconnected()
            raise

    def _consume(self, data, selected, states, now, *, initial=False, reconciled=(),
                 recovery_windows=None):
        from .adapters.qq_database import normalize_qq_database
        counts = dict(processed=0,duplicates=0,analysis_failed=0)
        observed = datetime.fromtimestamp(now,timezone.utc)
        for group in selected:
            state = dict(states[group])
            rows = data[group]
            if isinstance(rows, ScopeReadFailure):
                self._unavailable.add(group)
                state.update(gap=True, last_read_failure=dict(code=rows.code, observed_at=observed.isoformat()))
                self.store.save_qq_database_checkpoint(self.account, group, state)
                states[group] = state
                continue
            used_fallback = isinstance(rows, ScopeReadFallback)
            if used_fallback:
                state.update(gap=True, last_read_failure=dict(code='selected_rows_overflow',
                                                               observed_at=observed.isoformat()))
                rows = rows.rows
            events = []
            monitor = self.monitors.get(group)
            direct = monitor is not None and monitor.kind == 'direct'
            target_id = monitor.target_id if monitor is not None else group
            selection_start = self._selection_start(group)
            for row in rows:
                if not isinstance(row,dict) or str(row.get('peer_id' if direct else 'group_id')) != target_id:
                    raise ValueError('qq_database_row_scope_invalid')
                timestamp = row.get('timestamp')
                valid_time = isinstance(timestamp,int) and not isinstance(timestamp,bool) and 0 < timestamp <= now
                if selection_start is not None and (type(timestamp) is not int or timestamp < selection_start):
                    continue
                historical = initial or not valid_time or timestamp <= state['baseline_time']
                event = normalize_qq_database(row,self.groups,self.account,observed_at=observed,
                                              historical_sample=historical,direct=direct)
                events.append((row,event,valid_time))
            # Each Hub ingest commits its raw before attempting analysis.
            # A failure leaves this entire group's previous checkpoint intact.
            rejected = False
            for row,event,valid_time in events:
                result = self.hub.ingest(event, monitor=monitor) if monitor else self.hub.ingest(event)
                if result.get('ignored'):
                    if result.get('monitor_changed', True):
                        rejected = True
                        break
                    continue
                counts['duplicates' if result['duplicate'] else 'processed'] += 1
                counts['analysis_failed'] += result['processing_status'] == 'failed'
                if valid_time:
                    timestamp = row['timestamp']
                    identity = str(row['message_id'])
                    old_id = state['last_id']
                    if timestamp > state['last_time'] or timestamp == state['last_time'] and (
                            not old_id or int(identity)>int(old_id)):
                        state['last_time'],state['last_id'] = timestamp,identity
            if rejected:
                continue
            if initial or group in reconciled:
                state['last_reconciled_at'] = now
                window = (recovery_windows or {}).get(group)
                if window is not None and not used_fallback:
                    start, until = window
                    state['recovery_window'] = dict(since=start, until=until or now + _RECOVERY_GRACE_SECONDS)
                else:
                    state.pop('recovery_window', None)
            if initial:
                state['initialized'] = True
            self.store.save_qq_database_checkpoint(self.account,group,state)
            states[group] = state
        return counts

    def _now(self):
        now = self.clock()
        if isinstance(now,bool) or not isinstance(now,(int,float)) or not 0 <= now <= 253402300799:
            raise ValueError('qq_database_clock_invalid')
        return int(now)

    def poll(self):
        now = self._now()
        states,initial,existing = {},[],[]
        self._unavailable.clear()
        try:
            self._refresh_targets()
            for group in self.groups:
                previous = self.store.qq_database_checkpoint(self.account,group)
                selection_start = self._selection_start(group)
                if previous is None:
                    # A legacy binding takes a historical sample. A Web UI
                    # selection starts at the user's selection, not this poll.
                    baseline = now if selection_start is None else selection_start - 1
                    previous = dict(baseline_time=baseline,last_time=baseline,last_id='',gap=False,
                                    last_reconciled_at=0,initialized=selection_start is not None)
                    self.store.save_qq_database_checkpoint(self.account,group,previous)
                if previous.get('initialized') is False and selection_start is None:
                    initial.append(group)
                else:
                    existing.append(group)
                states[group] = previous
            totals = dict(processed=0,duplicates=0,analysis_failed=0)
            if initial:
                self._report_backfill(initial, states)
                data = self._read(None,states)
                now = self._now()
                result = self._consume(data,initial,states,now,initial=True)
                for name in totals:
                    totals[name] += result[name]
            if existing:
                reconcile = {group for group in existing if self._restart or
                             now-states[group].get('last_reconciled_at',0) >= _RECONCILE_SECONDS}
                since, fallback_since, recovery_windows = {}, {}, {}
                routine_start = now - _RECONCILE_WINDOW
                recovery_start = now - _RECOVERY_WINDOW
                for group, state in states.items():
                    selection_start = self._selection_start(group) or 0
                    if group not in reconcile:
                        since[group] = max(selection_start, routine_start, state['last_time'] - _OVERLAP_SECONDS)
                        continue
                    baseline = max(selection_start, state['baseline_time'])
                    routine = max(baseline, routine_start)
                    since[group] = routine
                    last_success = max(baseline, state.get('last_reconciled_at', 0))
                    if last_success < recovery_start:
                        states[group] = {**state, 'gap': True}
                    previous_window = state.get('recovery_window')
                    if (isinstance(previous_window, dict)
                            and type(previous_window.get('since')) is int
                            and type(previous_window.get('until')) is int
                            and 0 <= previous_window['since'] <= now < previous_window['until']):
                        lower_bound = previous_window['since']
                        until = previous_window['until']
                    elif last_success < routine_start:
                        lower_bound = last_success - _OVERLAP_SECONDS
                        until = None
                    else:
                        continue
                    # QQ can synchronise old messages after its first empty
                    # snapshot. Retain the wide bound without renewing the timer.
                    recovery = max(baseline, recovery_start, lower_bound)
                    if recovery < routine:
                        since[group] = recovery
                        fallback_since[group] = routine
                        recovery_windows[group] = (recovery, until)
                backfill = existing if self._restart else recovery_windows
                if backfill:
                    self._report_backfill(backfill, states)
                data = self._read(since, states, fallback_since=fallback_since)
                now = self._now()
                result = self._consume(data, existing, states, now, reconciled=reconcile,
                                       recovery_windows=recovery_windows)
                for name in totals:
                    totals[name] += result[name]
            elif not initial and self._catalog_due(now):
                self._read({}, states)
            self._restart = False
            self._report()
            return totals
        except Exception:
            self._disconnected()
            raise

    def stop(self):
        self._report(stopped=True)


def wait_for_stop(stop_file,seconds):
    deadline = time.monotonic()+seconds
    while not stop_file.exists():
        remaining = deadline-time.monotonic()
        if remaining <= 0:
            return False
        time.sleep(min(.1,remaining))
    return True


def _wait_idle(store,stop_file,seconds,wait,collector_keys):
    remaining = seconds
    while remaining > 0:
        interval = min(10,remaining)
        if stop_file.exists() or wait(stop_file,interval) or stop_file.exists():
            return True
        remaining -= interval
        # Preserve the most recent failure state; an idle heartbeat never
        # turns an unchanged old database into evidence of a live client.
        for row in store.list_collectors():
            if row['id'] in collector_keys:
                store.collector_state(row['id'],row['state'],row['detail'])
    return False


def _emit(value):
    print(json.dumps(value,ensure_ascii=False),flush=True)


def _canonical_path(path):
    """Resolve existing ancestors only after rejecting link/reparse traversal."""
    if not path.is_absolute() or '..' in path.parts:
        raise ValueError('qq_database_output_path_invalid')
    for component in (*reversed(path.parents),path):
        try:
            info = component.lstat()
        except FileNotFoundError:
            continue
        if component.is_symlink() or getattr(info,'st_file_attributes',0) & 0x400:
            raise ValueError('qq_database_output_path_invalid')
    return path.resolve(strict=False)


def run_reader(settings,data_dir,stop_file,*,once=False,_provider_factory=None,
               _store_factory=Store,_reader_factory=None,_waiter=wait_for_stop,_emit=_emit):
    data_dir,stop_file = Path(data_dir),Path(stop_file)
    summary = dict(stopped=True,once=bool(once),polls=0,failures=0,processed=0,duplicates=0,
                   analysis_failed=0,cleanup_errors=0)
    if stop_file.exists():
        return summary
    # These checks precede Store construction, which creates directories
    # and a writable SQLite file. Lexical containment misses NTFS junctions.
    try:
        account = _canonical_path(Path(settings.qq_database.account_dir))
        data_dir = _canonical_path(data_dir)
        stop_file = _canonical_path(stop_file)
        database = _canonical_path(data_dir/'xunhub.sqlite3')
        if (data_dir.is_relative_to(account) or stop_file.is_relative_to(account)
                or database.is_relative_to(account)):
            raise ValueError('qq_database_output_path_invalid')
    except (OSError,RuntimeError):
        raise ValueError('qq_database_output_path_invalid') from None
    store = _store_factory(data_dir/'xunhub.sqlite3')
    reader = None
    try:
        if _provider_factory is None:
            from .qq_provider import QQDatabaseProvider
            provider = QQDatabaseProvider(account, settings.qq_account_id, settings.qq_groups, people={})
        else:
            provider = _provider_factory(account,settings.qq_account_id,settings.qq_groups)
        if _reader_factory is None:
            from .monitoring import MonitorRegistry
            registry = MonitorRegistry(store)
            registry.seed('qq', settings.qq_account_id,
                          [('group', group, name) for group, name in settings.qq_groups.items()])
            reader = QQReader(store, settings, provider, registry=registry)
        else:
            reader = _reader_factory(store,settings,provider)
        backoff = 2
        while not stop_file.exists():
            failed = False
            try:
                result = reader.poll()
                summary['polls'] += 1
                for name in ('processed','duplicates','analysis_failed'):
                    summary[name] += result[name]
            except Exception as error:
                summary['failures'] += 1
                failed = True
                _emit(dict(code='qq_database_poll_failed',error_type=_safe_error(error)))
                if once:
                    raise
            if once or stop_file.exists():
                break
            delay = backoff if failed else settings.qq_database.poll_seconds
            backoff = min(30,backoff*2) if failed else 2
            if _wait_idle(store,stop_file,delay,_waiter,reader.collector_keys()):
                break
    finally:
        if reader is not None:
            try:
                reader.stop()
            except Exception as error:
                summary['cleanup_errors'] += 1
                _emit(dict(code='qq_database_cleanup_failed',error_type=_safe_error(error)))
    return summary


def main(argv=None,*,_runner=None):
    parser = argparse.ArgumentParser(description='XunHub QQ选定会话本地库只读接收')
    parser.add_argument('--config',type=Path,default=ROOT/'config'/'local.json')
    parser.add_argument('--data-dir',type=Path,default=ROOT/'data')
    parser.add_argument('--stop-file',type=Path,required=True)
    parser.add_argument('--once',action='store_true')
    args = parser.parse_args(argv)
    try:
        if not args.stop_file.is_absolute() or '..' in args.stop_file.parts:
            raise ValueError('qq_database_output_path_invalid')
        if args.stop_file.exists():
            _emit(dict(stopped=True,polls=0))
            return 0
        settings = Settings.load(args.config)
        _emit((_runner or run_reader)(settings,args.data_dir,args.stop_file,once=args.once))
        return 0
    except KeyboardInterrupt:
        _emit(dict(stopped=True,code='qq_database_interrupted'))
        return 0
    except Exception as error:
        print(json.dumps(dict(code='qq_database_reader_failed',error_type=_safe_error(error))),
              file=sys.stderr,flush=True)
        return 1


if __name__=='__main__':
    raise SystemExit(main())
