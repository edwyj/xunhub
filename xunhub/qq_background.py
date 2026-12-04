"""Read-only OneBot consumer. Does not install a backend or log into QQ.

Recent-history overlap is evidence of overlap, never a complete delivery guarantee.
Opaque message IDs are compared as sets; no numeric sequence arithmetic is used.
"""
import argparse
import asyncio
import json
import os
import sys
import time
import uuid
from collections import deque
from pathlib import Path
from urllib.parse import urlsplit

from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, InvalidMessage

from .adapters.onebot import normalize_onebot
from .collectors import resolve_groups
from .config import ROOT, Settings
from .service import HubService
from .store import Store

HISTORY_COUNT = 100
HEARTBEAT_SECONDS = 10


class _UpstreamOffline(Exception):
    """Transport may remain open while the QQ session needs to recover."""


class _Session:
    def __init__(self, socket, store, settings, started_at):
        self.socket, self.store, self.settings = socket, store, settings
        self.hub = HubService(store)
        self.account = settings.qq_account_id
        self.groups = None
        self.pending = deque()
        self.started_at = started_at

    def event(self, payload):
        if payload.get('post_type') == 'meta_event':
            if isinstance(payload.get('status'), dict) and payload['status'].get('online') is False:
                raise _UpstreamOffline('QQ 后台离线，覆盖未知')
            return
        if payload.get('post_type') != 'message' or payload.get('message_type') != 'group':
            return
        if self.groups is None:
            if len(self.pending) >= 300:
                raise ValueError('初始化事件过多，未确认覆盖')
            self.pending.append(payload)
            return
        if str(payload.get('group_id')) not in self.groups:
            return
        if str(payload.get('self_id')) != self.account:
            raise ValueError('事件账号与配置不符')
        event = normalize_onebot(payload, self.groups)
        previous = self.store.qq_history_window(self.account, str(payload['group_id']))
        baseline_time = (previous or {}).get('baseline_time') or self.started_at
        if payload['time'] < baseline_time:
            event.raw = {**event.raw, 'historical_sample': True}
        self.hub.ingest(event)

    async def receive(self):
        payload = json.loads(await self.socket.recv())
        if not isinstance(payload, dict):
            raise ValueError('后台响应格式无效')
        return payload

    async def rpc(self, action, params=None):
        echo = uuid.uuid4().hex
        await self.socket.send(json.dumps(dict(action=action, params=params or {}, echo=echo)))
        async with asyncio.timeout(10):
            while True:
                payload = await self.receive()
                if payload.get('echo') == echo:
                    if payload.get('status') != 'ok' or payload.get('retcode') != 0:
                        raise ValueError('后台只读接口失败，未确认覆盖')
                    return payload.get('data')
                self.event(payload)

    async def initialize(self):
        login = await self.rpc('get_login_info')
        if not isinstance(login, dict) or str(login.get('user_id')) != self.account:
            raise ValueError('QQ 登录账号与配置不符，停止采集')
        status = await self.rpc('get_status')
        if not isinstance(status, dict):
            raise ValueError('QQ 状态格式无效')
        if status.get('online') is not True:
            raise _UpstreamOffline('QQ 未确认在线')
        available = await self.rpc('get_group_list')
        self.groups = resolve_groups(self.settings.qq_groups, self.settings.qq_group_names, available)
        while self.pending:
            self.event(self.pending.popleft())

    async def sync_history(self):
        for group in self.groups:
            previous = self.store.qq_history_window(self.account, group)
            baseline_time = (previous or {}).get('baseline_time') or self.started_at
            response = await self.rpc('get_group_msg_history', dict(group_id=group,
                count=HISTORY_COUNT, reverse_order=False, disable_get_url=True, parse_mult_msg=False))
            rows = response.get('messages') if isinstance(response, dict) else None
            if not isinstance(rows, list) or len(rows) > HISTORY_COUNT:
                raise ValueError('群历史格式或数量无效')
            # Validate the whole page before saving any of it or advancing the window.
            events, ids = [], []
            for row in rows:
                if not isinstance(row, dict):
                    raise ValueError('群历史消息格式无效')
                payload = dict(row)
                post_type = payload.get('post_type', 'message')
                if (post_type not in ('message', 'message_sent')
                        or post_type == 'message_sent' and str(payload.get('user_id')) != self.account):
                    raise ValueError('群历史消息类型或本人发送者与请求不符')
                for key, value in [('post_type', 'message'), ('message_type', 'group'),
                                   ('group_id', group), ('self_id', self.account)]:
                    if key == 'post_type' and post_type == 'message_sent':
                        continue
                    if key in payload and str(payload[key]) != str(value):
                        raise ValueError('群历史来源与请求不符')
                    payload.setdefault(key, value)
                # The history API labels our own rows message_sent. Normalize
                # only the adapter input; retain that original evidence in raw.
                event = normalize_onebot({**payload, 'post_type': 'message'}, self.groups)
                event.raw = payload
                if payload['time'] < baseline_time or (previous is None and payload['time'] == baseline_time):
                    event.raw = {**event.raw, 'historical_sample': True}
                events.append(event)
                ids.append(str(payload['message_id']))
            for event in events:
                # Analysis may fail after raw commit; raw remains retryable in HubService.
                # A raw write failure propagates and leaves the previous window intact.
                self.hub.ingest(event)
            gap = bool(previous and (
                (previous['ids'] and not set(ids).intersection(previous['ids']))
                or (not previous['ids'] and len(ids) == HISTORY_COUNT)))
            self.store.save_qq_history_window(self.account, group,
                ids or (previous or {}).get('ids', []), gap=gap, baseline_time=baseline_time)
        self.report()

    def report(self, stopped=False):
        gap = any((self.store.qq_history_window(self.account, group) or {}).get('gap')
                  for group in self.groups)
        detail = ('近期记录已比对；至少一个选定群存在未核对缺口，后续重叠不会清除此标记' if gap else
                  '近期记录已比对；启动前、更早历史和附件覆盖仍未知')
        self.store.collector_state('qq_background', 'stopped' if stopped else 'gap' if gap else 'receiving', detail)


async def collect_background_qq(url, store, settings, access_token='', once=False,
                                poll_seconds=30, retry_seconds=3):
    parsed = urlsplit(url)
    if (parsed.scheme not in ('ws', 'wss') or parsed.hostname not in ('127.0.0.1', 'localhost', '::1')
            or parsed.query or parsed.fragment or parsed.username or parsed.password):
        raise ValueError('仅连接本机回环 WS；令牌通过环境变量设置')
    if not settings.qq_account_id or not settings.qq_account_id.isdecimal():
        raise ValueError('先配置明确的 qq_account_id，防止连接到其他账号')
    if poll_seconds <= 0 or retry_seconds <= 0:
        raise ValueError('轮询与重试间隔必须为正')
    headers = {'Authorization': f'Bearer {access_token}'} if access_token else None
    started_at = int(time.time())
    try:
        while True:
            store.collector_state('qq_background', 'connecting', '后台连接中，覆盖未知')
            try:
                async with connect(url, additional_headers=headers, open_timeout=10,
                        max_size=4 * 1024 * 1024, ping_interval=20, ping_timeout=20, proxy=None) as socket:
                    session = _Session(socket, store, settings, started_at)
                    await session.initialize()
                    await session.sync_history()
                    if once:
                        session.report(stopped=True)
                        return dict(matched_groups=len(session.groups), once=True)
                    next_sync = asyncio.get_running_loop().time() + poll_seconds
                    next_heartbeat = asyncio.get_running_loop().time() + HEARTBEAT_SECONDS
                    while True:
                        remaining = next_sync - asyncio.get_running_loop().time()
                        if remaining <= 0:
                            await session.sync_history()
                            next_sync = asyncio.get_running_loop().time() + poll_seconds
                            next_heartbeat = asyncio.get_running_loop().time() + HEARTBEAT_SECONDS
                            continue
                        try:
                            heartbeat_wait = max(0, next_heartbeat - asyncio.get_running_loop().time())
                            session.event(await asyncio.wait_for(session.receive(), min(remaining, heartbeat_wait)))
                        except asyncio.TimeoutError:
                            pass
                        # This heartbeat runs in the receiving loop, so a
                        # hung RPC/storage/receiver cannot be hidden by a
                        # separate health thread. It never pulls history.
                        if asyncio.get_running_loop().time() >= next_heartbeat:
                            session.report()
                            next_heartbeat = asyncio.get_running_loop().time() + HEARTBEAT_SECONDS
            except (ConnectionClosed, OSError, TimeoutError, _UpstreamOffline, InvalidMessage) as error:
                # A forwarding socket can accept TCP before its upstream is ready.
                # Retry a truncated handshake, not a malformed HTTP peer or an auth rejection.
                if isinstance(error, InvalidMessage) and not isinstance(error.__cause__, (EOFError, OSError)):
                    raise
                store.collector_state('qq_background', 'disconnected',
                    '后台中断；等待重连后比对近期记录，中断覆盖未知')
                if once:
                    raise
                await asyncio.sleep(retry_seconds)
    except asyncio.CancelledError:
        store.collector_state('qq_background', 'stopped', '后台采集已停止；停止期间覆盖未知')
        raise
    except Exception:
        store.collector_state('qq_background', 'disconnected',
                              '后台校验或存储失败；未确认覆盖，需检查后重启')
        raise


def main():
    parser = argparse.ArgumentParser(description='XunHub QQ 后台只读采集（不安装后台、不登录、不发送）')
    parser.add_argument('--url', default='ws://127.0.0.1:3101')
    parser.add_argument('--config', default=None)
    parser.add_argument('--data-dir', default=str(ROOT / 'data'))
    parser.add_argument('--once', action='store_true', help='核对账号并拉取一轮近期历史后退出')
    parser.add_argument('--stop-file', default=None)
    parser.add_argument('--token-file', default='')
    parser.add_argument('--poll-seconds', type=float, default=30)
    args = parser.parse_args()
    try:
        token = os.environ.get('XUNHUB_QQ_ACCESS_TOKEN', '')
        if not token and args.token_file:
            token = Path(args.token_file).read_text(encoding='utf-8-sig').strip()
        if args.token_file and (not token or len(token) > 4096 or any(c.isspace() for c in token)):
            raise ValueError('接口令牌文件无效')
        result = asyncio.run(run_until_stopped(collect_background_qq(args.url,
            Store(Path(args.data_dir) / 'xunhub.sqlite3'), Settings.load(args.config),
            token, once=args.once, poll_seconds=args.poll_seconds), args.stop_file))
        print(json.dumps(result, ensure_ascii=False))
    except KeyboardInterrupt:
        print('后台采集已停止；停止期间覆盖未知。')
    except Exception as error:
        print('后台采集未完成；请检查账号、白名单、接口与存储。错误类型：' + type(error).__name__, file=sys.stderr)
        sys.exit(1)


async def run_until_stopped(action, stop_file=None):
    """Cancel through the collector's cleanup even during connect or backoff."""
    if stop_file and Path(stop_file).exists():
        action.close()
        return None
    task = asyncio.create_task(action)
    async def watch():
        while not Path(stop_file).exists():
            await asyncio.sleep(.1)
    watcher = asyncio.create_task(watch()) if stop_file else None
    try:
        if watcher is None:
            return await task
        done, _ = await asyncio.wait([task, watcher], return_when=asyncio.FIRST_COMPLETED)
        if task in done:
            return await task
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        return None
    finally:
        if watcher:
            watcher.cancel()
            await asyncio.gather(watcher, return_exceptions=True)
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


if __name__ == '__main__':
    main()
