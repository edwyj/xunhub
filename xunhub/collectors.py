"""Opt-in read-only collectors. Starting the web app never starts these."""
import argparse
import asyncio
import json
import os
import sys
from collections import deque
from pathlib import Path
from urllib.parse import urlsplit

from websockets.asyncio.client import connect

from .adapters.onebot import normalize_onebot
from .config import ROOT, Settings
from .service import HubService
from .store import Store


def resolve_groups(configured, names, available):
    if not isinstance(available, list):
        raise ValueError('上游未返回有效群列表')
    by_id = {str(g['group_id']): str(g['group_name']) for g in available
             if isinstance(g, dict) and 'group_id' in g and 'group_name' in g}
    result = {}
    for group_id, name in configured.items():
        if group_id not in by_id:
            raise ValueError('选定群不在当前账号群列表中，请核对登录账号')
        result[group_id] = name
    for name in names:
        matches = [group_id for group_id, title in by_id.items() if title == name]
        if len(matches) != 1:
            raise ValueError('选定群未找到或存在同名群，请在本机配置中填写准确群号')
        result[matches[0]] = name
    if not result:
        raise ValueError('尚未选择测试群，已停止接收')
    return result


async def _rpc(socket, action, pending):
    echo = 'xunhub-' + action
    await socket.send(json.dumps({'action': action, 'params': {}, 'echo': echo}))
    async with asyncio.timeout(10):
        for _ in range(300):
            payload = json.loads(await socket.recv())
            if isinstance(payload, dict) and payload.get('echo') == echo:
                if payload.get('status') != 'ok' or payload.get('retcode') != 0:
                    raise ValueError('上游接口未成功返回，请核对登录与接口配置')
                return payload.get('data')
            if isinstance(payload, dict):
                if len(pending) >= 300:
                    raise ValueError('初始化事件过多，覆盖未知，请重新检查接入')
                pending.append(payload)
    raise ValueError('上游接口响应过多，初始化未完成')


async def collect_qq(url, store, settings, access_token='', probe=False, limit=None):
    parsed = urlsplit(url)
    if parsed.scheme not in ('ws', 'wss') or parsed.hostname not in ('127.0.0.1', 'localhost', '::1') or parsed.query or parsed.username:
        raise ValueError('仅连接本机回环WS地址；远端请先建SSH隧道，令牌放环境变量')
    hub = HubService(store)
    store.collector_state('qq', 'connecting', '正在连接，尚不能确认覆盖')
    saved = 0
    try:
        headers = {'Authorization': f'Bearer {access_token}'} if access_token else None
        async with connect(url, additional_headers=headers, open_timeout=10, max_size=256 * 1024,
                           ping_interval=20, ping_timeout=20, proxy=None) as socket:
            pending = deque()
            status = await _rpc(socket, 'get_status', pending)
            if not isinstance(status, dict) or not status.get('online'):
                raise ValueError('当前QQ未确认在线，未启动采集')
            available = await _rpc(socket, 'get_group_list', pending)
            groups = resolve_groups(settings.qq_groups, settings.qq_group_names, available)
            del available
            if probe:
                store.collector_state('qq', 'stopped', '只读接入检查已结束，未开始采集')
                return {'matched_groups': len(groups), 'saved': 0, 'probe': True}
            store.collector_state('qq', 'receiving', '指定群监听已建立；启动前和离线期间覆盖未知')
            while True:
                try:
                    payload = pending.popleft() if pending else json.loads(await asyncio.wait_for(socket.recv(), timeout=25))
                except asyncio.TimeoutError:
                    await socket.ping()
                    store.collector_state('qq', 'receiving', '连接仍在；无新消息不能证明没有消息')
                    continue
                if not isinstance(payload, dict):
                    continue
                if payload.get('post_type') == 'meta_event' and isinstance(payload.get('status'), dict):
                    if payload['status'].get('online') is False:
                        raise ValueError('上游QQ已离线，存在未覆盖时段')
                event = normalize_onebot(payload, groups)
                if event:
                    hub.ingest(event)
                    saved += 1
                store.collector_state('qq', 'receiving', '连接有活动；历史和离线补采尚未验证')
                if limit is not None and saved >= limit:
                    store.collector_state('qq', 'stopped', '有界接收已结束')
                    return {'matched_groups': len(groups), 'saved': saved}
    except BaseException:
        store.collector_state('qq', 'disconnected', '连接中断或初始化失败，可能漏采；需重新检查接入')
        raise


def main():
    parser = argparse.ArgumentParser(description='XunHub 只读采集器（独立启动）')
    parser.add_argument('platform', choices=['qq'])
    parser.add_argument('--url', default='ws://127.0.0.1:3001')
    parser.add_argument('--config', default=None)
    parser.add_argument('--data-dir', default=str(ROOT / 'data'))
    parser.add_argument('--probe', action='store_true', help='只核对账号在线和选定群，不采消息')
    args = parser.parse_args()
    try:
        result = asyncio.run(collect_qq(args.url, Store(Path(args.data_dir) / 'xunhub.sqlite3'),
            Settings.load(args.config), access_token=os.environ.get('XUNHUB_QQ_ACCESS_TOKEN', ''), probe=args.probe))
        print(json.dumps(result, ensure_ascii=False))
    except KeyboardInterrupt:
        print('已停止接收；停止期间覆盖未知。')
    except Exception as error:
        # Exception strings can contain endpoint credentials; print only controlled text.
        print('未完成连接，请核对登录、令牌、接口和群白名单。错误类型：' + type(error).__name__, file=sys.stderr)
        sys.exit(1)


if __name__ == '__main__':
    main()
