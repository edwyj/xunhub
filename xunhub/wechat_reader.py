"""Run selected WeChat database scopes without UI or sending APIs.

The stop file interrupts polling waits within 100 ms. An in-progress synchronous
snapshot must finish or hit its own timeout before cleanup can run. This entry
point never starts itself automatically and never prints binding values or text.
"""
import argparse
from contextlib import ExitStack
from dataclasses import dataclass
import json
import math
from pathlib import Path
import re
import sys
import time


class BindingError(ValueError):
    """A non-private, fixed diagnostic for an invalid binding."""


@dataclass(frozen=True, repr=False)
class ChatBinding:
    chat_id: str
    source_name: str


@dataclass(frozen=True, repr=False)
class ReaderBinding:
    account_dir: Path
    account_id: str
    chats: tuple[ChatBinding, ...]
    since: int
    poll_seconds: float


def _text(value, limit):
    return (isinstance(value, str) and 0 < len(value) <= limit and value == value.strip()
            and not re.search(r'[\x00-\x1f\x7f]', value))


def _absolute(path):
    if not isinstance(path, Path) or not path.is_absolute() or '..' in path.parts:
        raise BindingError('wechat_binding_invalid')
    return path


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise BindingError('wechat_binding_invalid')
        result[key] = value
    return result


def load_binding(path: Path, *, allow_empty=False) -> ReaderBinding:
    """Read bounded private JSON, without inspecting any client files/processes."""
    try:
        _absolute(path)
        with path.open('rb') as stream:
            raw = stream.read(65537)
        if len(raw) > 65536:
            raise BindingError('wechat_binding_invalid')
        value = json.loads(raw.decode('utf-8-sig'), object_pairs_hook=_unique_object)
        fields = {'account_dir', 'account_id', 'chats', 'since', 'poll_seconds'}
        if not isinstance(value, dict) or set(value) != fields:
            raise BindingError('wechat_binding_invalid')
        if (not _text(value['account_dir'], 32767)
                or not isinstance(value['account_id'], str)
                or not re.fullmatch(r'[0-9a-f]{20}', value['account_id'])
                or isinstance(value['since'], bool) or not isinstance(value['since'], int)
                or not 0 <= value['since'] <= 253402300799
                or isinstance(value['poll_seconds'], bool)
                or not isinstance(value['poll_seconds'], (int, float))
                or not math.isfinite(value['poll_seconds'])
                or not 1 <= value['poll_seconds'] <= 60):
            raise BindingError('wechat_binding_invalid')
        account = _absolute(Path(value['account_dir']))
        chats = value['chats']
        if not isinstance(chats, list) or not chats and not allow_empty:
            raise BindingError('wechat_binding_invalid')
        selected = []
        identities = set()
        for chat in chats:
            if (not isinstance(chat, dict) or set(chat) != {'chat_id', 'source_name'}
                    or not _text(chat['chat_id'], 512) or not _text(chat['source_name'], 200)
                    or chat['chat_id'] in identities):
                raise BindingError('wechat_binding_invalid')
            identities.add(chat['chat_id'])
            selected.append(ChatBinding(chat['chat_id'], chat['source_name']))
        return ReaderBinding(account, value['account_id'], tuple(selected),
                             value['since'], float(value['poll_seconds']))
    except Exception:
        raise BindingError('wechat_binding_invalid') from None


def _emit(value):
    print(json.dumps(value, ensure_ascii=False), flush=True)


def _error(error):
    # Messages may contain chat content, paths, XML, keys or Pydantic input.
    # Only type names are observable; str(error) is deliberately never used.
    name = type(error).__name__
    return name if re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]{0,79}', name) else 'Exception'


def wait_for_stop(stop_file: Path, seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    while not stop_file.exists():
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        time.sleep(min(.1, remaining))
    return True


def _wait_idle(store, consumers, stop_file, seconds, wait):
    """Heartbeat only while this main flow is making progress through idle time.

    Snapshot work never runs in a separate thread, so these heartbeats cannot
    hide a blocked poll. Rewriting the existing values preserves failures and
    persistent coverage doubts, and touches no unrelated scope.
    """
    keys = {'wechat_background'}
    keys.update(consumer.collector_id for consumer in consumers
                if isinstance(getattr(consumer, 'collector_id', None), str))
    remaining = seconds
    while remaining > 0:
        interval = min(10, remaining)
        if stop_file.exists() or wait(stop_file, interval) or stop_file.exists():
            return True
        remaining -= interval
        for row in store.list_collectors():
            if stop_file.exists():
                return True
            if row['id'] in keys:
                store.collector_state(row['id'], row['state'], row['detail'])
    return False


def _monitor_consumers(store, provider, account_id, previous, targets, factory):
    from .wechat_background import WechatScope

    active = {}
    for target in targets:
        scope = WechatScope(account_id, target.target_id, target.name)
        consumer, old_target = previous.get(scope, (None, None))
        if old_target != target:
            consumer = factory(store, provider, scope, monitor=target)
        active[scope] = consumer, target
    return active


def _remove_inactive_scopes(store, consumers):
    # Collector display state is disposable, unlike committed messages and cursors.
    active = {consumer.collector_id for consumer in consumers}
    with store.connection() as db:
        stale = [row[0] for row in db.execute("SELECT id FROM collectors WHERE id GLOB 'wechat-background:*'")
                 if row[0] not in active]
        db.executemany('DELETE FROM collectors WHERE id=?', [(value,) for value in stale])


def run_reader(binding: ReaderBinding, data_dir: Path, stop_file: Path, *, once=False,
               _store_factory=None, _key_source_factory=None, _provider_factory=None,
               _consumer_factory=None, _registry_factory=None, _waiter=None, _emit=_emit) -> dict:
    """Run the Windows reader with optional isolated single-scope testing seams."""
    _absolute(data_dir)
    _absolute(stop_file)
    summary = dict(stopped=True, once=bool(once), polls=0, failures=0,
                   processed=0, duplicates=0, analysis_failed=0, cleanup_errors=0)
    if stop_file.exists():
        return summary
    if (not isinstance(binding, ReaderBinding) or (_registry_factory is None and len(binding.chats) != 1)
            or data_dir.is_relative_to(binding.account_dir)
            or stop_file.is_relative_to(binding.account_dir)):
        raise BindingError('wechat_binding_invalid')
    if _store_factory is None:
        from .store import Store
        _store_factory = Store
    if _key_source_factory is None:
        from .wechat_windows import WindowsKeySource
        _key_source_factory = WindowsKeySource
    if _provider_factory is None:
        from .wechat_provider import WechatDatabaseProvider
        _provider_factory = WechatDatabaseProvider
    if _consumer_factory is None:
        from .wechat_background import WechatSnapshotConsumer
        _consumer_factory = WechatSnapshotConsumer
    wait = _waiter or wait_for_stop
    store = _store_factory(data_dir / 'xunhub.sqlite3')
    registry = _registry_factory(store) if _registry_factory is not None else None
    consumers = []
    try:
        key_source = _key_source_factory(binding.account_dir)
        if registry is None:
            chat, = binding.chats
            provider = _provider_factory(binding.account_dir, chat.chat_id, chat.source_name,
                                         account_id=binding.account_id, since=binding.since, key_source=key_source)
            consumers = [_consumer_factory(store, provider, provider.scope)]
        else:
            registry.seed('wechat', binding.account_id, [
                ('group' if chat.chat_id.casefold().endswith('@chatroom') else 'direct', chat.chat_id, chat.source_name)
                for chat in binding.chats])
            provider = _provider_factory(binding.account_dir, account_id=binding.account_id, key_source=key_source)
        active = {}
        next_catalog = 0
        scopes_initialized = False
        backoff = 2
        while not stop_file.exists():
            failed = False
            with ExitStack() as snapshots_open:
                if registry is None:
                    polls = [(consumer, ()) for consumer in consumers]
                else:
                    targets = registry.active('wechat', binding.account_id)
                    previous = active
                    active = _monitor_consumers(store, provider, binding.account_id,
                                                previous, targets, _consumer_factory)
                    consumers = [consumer for consumer, _ in active.values()]
                    if not scopes_initialized or previous.keys() != active.keys():
                        _remove_inactive_scopes(store, consumers)
                        scopes_initialized = True
                    if not consumers:
                        store.collector_state('wechat_background', 'stopped', '未选择要监听的微信会话')

                    discover = time.monotonic() >= next_catalog
                    if discover:
                        next_catalog = time.monotonic() + 60
                    selections = {scope: max(binding.since, target.selected_at or 0)
                                  for scope, (_, target) in active.items()}
                    snapshots = {}
                    if selections or discover:
                        try:
                            snapshots, catalog = snapshots_open.enter_context(
                                provider.open_snapshots(selections, discover=discover))
                        except Exception as error:
                            snapshots = dict.fromkeys(selections, error)
                            if not selections:
                                _emit(dict(code='wechat_catalog_failed', error_type=_error(error)))
                        else:
                            if discover:
                                registry.discover('wechat', binding.account_id, catalog)
                    polls = [(consumer, (snapshots[scope],)) for scope, (consumer, _) in active.items()]

                for consumer, arguments in polls:
                    if stop_file.exists():
                        break
                    try:
                        result = consumer.poll(*arguments)
                        summary['polls'] += 1
                        for name in ('processed', 'duplicates', 'analysis_failed'):
                            summary[name] += getattr(result, name)
                    except Exception as error:
                        summary['failures'] += 1
                        failed = True
                        _emit(dict(code='wechat_poll_failed', error_type=_error(error)))
                        if once:
                            raise
            if once or stop_file.exists():
                break
            delay = backoff if failed else binding.poll_seconds
            backoff = min(30, backoff * 2) if failed else 2
            if _wait_idle(store, consumers, stop_file, delay, wait):
                break
    finally:
        for consumer in consumers:
            try:
                consumer.stop()
            except Exception as error:
                summary['cleanup_errors'] += 1
                _emit(dict(code='wechat_cleanup_failed', error_type=_error(error)))
        try:
            # Keep the existing persistent-gap detail when setting final state.
            previous = next((row['detail'] for row in store.list_collectors()
                             if row['id'] == 'wechat_background'), '')
            detail = previous or '微信后台已停止；停止期间覆盖未知'
            store.collector_state('wechat_background', 'stopped', detail)
        except Exception as error:
            summary['cleanup_errors'] += 1
            _emit(dict(code='wechat_cleanup_failed', error_type=_error(error)))
    return summary


def main(argv=None, *, _runner=None) -> int:
    parser = argparse.ArgumentParser(description='XunHub 微信选定会话只读数据库接收')
    parser.add_argument('--binding-file', required=True, type=Path)
    parser.add_argument('--data-dir', required=True, type=Path)
    parser.add_argument('--stop-file', required=True, type=Path)
    parser.add_argument('--once', action='store_true', help='完成一轮快照后退出')
    args = parser.parse_args(argv)
    try:
        _absolute(args.stop_file)
        if args.stop_file.exists():
            _emit(dict(stopped=True, polls=0))
            return 0
        binding = load_binding(args.binding_file, allow_empty=True)
        if _runner is None:
            from .monitoring import MonitorRegistry
            result = run_reader(binding, args.data_dir, args.stop_file, once=args.once,
                                _registry_factory=MonitorRegistry)
        else:
            result = _runner(binding, args.data_dir, args.stop_file, once=args.once)
        _emit(result)
        return 0
    except KeyboardInterrupt:
        _emit(dict(stopped=True, code='wechat_interrupted'))
        return 0
    except Exception as error:
        print(json.dumps(dict(code='wechat_reader_failed', error_type=_error(error))),
              file=sys.stderr, flush=True)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
