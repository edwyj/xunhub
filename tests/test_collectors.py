import asyncio
import json
import tempfile
import unittest
from pathlib import Path

from websockets.asyncio.server import serve

from xunhub.collectors import collect_qq, resolve_groups
from xunhub.config import Settings
from xunhub.store import Store


class SelectionTests(unittest.TestCase):
    def test_names_resolve_only_selected_groups(self):
        result = resolve_groups({}, ['通知群'], [dict(group_id=1, group_name='通知群'), dict(group_id=2, group_name='其他群')])
        self.assertEqual(result, {'1': '通知群'})

    def test_ambiguous_group_name_fails_closed(self):
        with self.assertRaises(ValueError):
            resolve_groups({}, ['通知群'], [dict(group_id=1, group_name='通知群'), dict(group_id=2, group_name='通知群')])

    def test_missing_selected_group_never_falls_back_to_all_groups(self):
        with self.assertRaises(ValueError):
            resolve_groups({}, ['通知群'], [dict(group_id=2, group_name='其他群')])

    def test_empty_selection_is_rejected(self):
        with self.assertRaises(ValueError):
            resolve_groups({}, [], [dict(group_id=2, group_name='其他群')])


class LiveProtocolTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_websocket_filters_then_persists_selected_event(self):
        authorization = []
        async def server(socket):
            authorization.append(socket.request.headers.get('Authorization'))
            request = json.loads(await socket.recv())
            await socket.send(json.dumps(dict(status='ok', retcode=0, echo=request['echo'], data={'online': True, 'good': True})))
            request = json.loads(await socket.recv())
            await socket.send(json.dumps(dict(post_type='message', message_type='group', group_id=123,
                message_id=10, self_id=9, time=1792404000, sender={'nickname': '老师'},
                message=[dict(type='text', data={'text': '通知：初始化期间的签到'})])))
            await socket.send(json.dumps(dict(status='ok', retcode=0, echo=request['echo'], data=[{'group_id': 123, 'group_name': '通知群'}])))
            for group in [999, 123]:
                await socket.send(json.dumps(dict(post_type='message', message_type='group', group_id=group,
                    message_id=11, self_id=9, time=1792404000, sender={'nickname': '老师'},
                    message=[dict(type='text', data={'text': '通知：今晚签到'})])))
            await socket.wait_closed()
        with tempfile.TemporaryDirectory() as directory:
            store = Store(Path(directory) / 'hub.sqlite3')
            async with serve(server, '127.0.0.1', 0) as endpoint:
                port = endpoint.sockets[0].getsockname()[1]
                result = await asyncio.wait_for(collect_qq(f'ws://127.0.0.1:{port}', store,
                    Settings(qq_group_names=['通知群']), access_token='test-only', limit=2), timeout=5)
            self.assertEqual(result['saved'], 2)
            self.assertEqual(store.message_count(), 2)
            self.assertEqual(store.list_items()[0]['message']['source_name'], '通知群')
            self.assertEqual(authorization, ['Bearer test-only'])


if __name__ == '__main__':
    unittest.main()
