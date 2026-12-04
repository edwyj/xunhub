import json
import hashlib
import hmac
import tempfile
import unittest
from pathlib import Path
from datetime import datetime, timezone

from fastapi.testclient import TestClient
from xunhub.analysis import analyze
from xunhub.app import create_app
from xunhub.config import Settings
from xunhub.models import IncomingEvent
from xunhub.notice_validity import automatic_reminder_current
from xunhub.service import HubService
from xunhub.store import Store


def event(**updates):
    values = dict(platform='qq', source_id='qq:9001', source_name='虚构群',
        message_id='nt:11', content='通知：现在请签到', capture_method='qq_db',
        original_timestamp='2026-10-21T18:00:00+08:00', observed_at='2026-10-21T18:00:01+08:00',
        completeness='full', raw={'decoded': True, 'text_complete': True, 'msg_type': 2})
    values.update(updates)
    return IncomingEvent(**values)


class QQDatabaseIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def settings(self, **extra):
        return Settings(qq_account_id='10001', qq_groups={'9001': '虚构群'},
            qq_database=dict(enabled=True, account_dir=str(self.root/'10001')), **extra)

    def test_explicit_database_config_and_one_qq_backend(self):
        settings = self.settings()
        self.assertTrue(settings.qq_database.enabled)
        with self.assertRaises(ValueError):
            self.settings(qq_background=dict(enabled=True))
        for data in ({'enabled':True}, {'enabled':True,'account_dir':str(self.root/'10001')}):
            with self.assertRaises(ValueError):
                Settings(qq_database=data)

    def test_database_plain_text_is_native_and_partial_is_never_automatic(self):
        source = event()
        candidate = analyze(source)
        self.assertEqual(candidate.priority, 'immediate')
        self.assertEqual(automatic_reminder_current(source.model_dump_json(), candidate.model_dump_json(),
            source.observed_at.isoformat()), 1)
        for changes in ({'completeness':'partial'}, {'raw':{'decoded':True}},
                        {'raw':{'decoded':True,'text_complete':False}},
                        {'raw':{'decoded':True,'text_complete':True,'msg_type':9}}):
            with self.subTest(changes=changes):
                partial = event(**changes)
                self.assertEqual(analyze(partial).priority, 'digest')
                self.assertEqual(automatic_reminder_current(partial.model_dump_json(), candidate.model_dump_json(),
                    partial.observed_at.isoformat()), 0)

    def test_database_historical_and_expired_keep_digest(self):
        for changes in ({'raw':{'decoded':True,'text_complete':True,'msg_type':2,'historical_sample':True}},
                        {'original_timestamp':'2026-10-20T18:00:00+08:00'}):
            self.assertEqual(analyze(event(**changes)).priority, 'digest')

    def test_database_future_timestamp_does_not_authorize_immediate_submission(self):
        source = event(original_timestamp='2026-10-21T18:10:00+08:00')
        self.assertEqual(analyze(source).priority,'digest')
        forged = analyze(event())
        self.assertEqual(automatic_reminder_current(source.model_dump_json(),forged.model_dump_json(),
            source.observed_at.isoformat()),0)

    def test_visible_miniapp_card_keeps_partial_digest_without_deadline_or_automatic_delivery(self):
        from xunhub.adapters.qq_database import normalize_qq_database
        from tests.test_qq_database_adapter import row,body,integer,blob
        value = {'app':'com.tencent.miniapp_01',
            'view':'view_8C8E89B49BE609866298ADDFF2DBABA4',
            'meta':{'detail_1':{'title':'虚构签到小程序','desc':'紧急通知：请今晚23:30前完成签到',
                'qqdocurl':'https://example.invalid/check-in'}},
            'prompt':'已全部完成，不用签到','config':{'token':'fictional-private-token','ctime':1}}
        source = normalize_qq_database(row(msg_type=11,timestamp=1792584000,
            body=body(integer(45002,10)+blob(47901,json.dumps(value)))),
            {'10001':'虚构班群'},'30001',observed_at=datetime(2026,10,21,12,0,1,tzinfo=timezone.utc))
        self.assertIn('请今晚23:30前完成签到',source.content)
        self.assertNotIn('不用签到',source.content)
        self.assertNotIn('fictional-private-token',source.content)
        candidate = analyze(source)
        self.assertEqual(candidate.priority,'digest')
        self.assertIsNone(candidate.deadline)
        self.assertEqual(source.completeness,'partial')
        self.assertFalse(source.raw['text_complete'])
        self.assertEqual(automatic_reminder_current(source.model_dump_json(),candidate.model_dump_json(),
            source.observed_at.isoformat()),0)

    def test_source_method_changes_without_rewriting_old_message_or_user_state(self):
        store = Store(self.root/'hub.sqlite3')
        hub = HubService(store)
        old = hub.ingest(event(capture_method='onebot',message_id='old-11'))
        hub.set_state(old['item_id'],'acknowledged')
        hub.ingest(event(raw={'decoded':True,'text_complete':True,'msg_type':2,'historical_sample':True}))
        self.assertEqual(store.list_sources()[0]['method'],'qq_db')
        self.assertEqual(json.loads(store.get_message(old['message_id'])['event_json'])['capture_method'],'onebot')
        self.assertEqual(store.get_item(old['item_id'])['status'],'acknowledged')

    def test_persistent_checkpoint_is_independent_of_onebot_window(self):
        store = Store(self.root/'hub.sqlite3')
        value = dict(baseline_time=100,last_time=120,last_id='11',gap=False)
        store.save_qq_database_checkpoint('10001','9001',value)
        reopened = Store(store.path)
        self.assertEqual(reopened.qq_database_checkpoint('10001','9001'),value)
        self.assertIsNone(reopened.qq_history_window('10001','9001'))

    def test_database_repost_key_requires_complete_own_text_and_exact_author(self):
        from xunhub.notice_duplicates import duplicate_notice_key
        raw = {'decoded':True,'text_complete':True,'msg_type':2,'account_id':'10001','sender_id':'20001'}
        full = event(raw=raw).model_dump(mode='json')
        key = duplicate_notice_key(full)
        self.assertIsNotNone(key)
        self.assertNotEqual(key,duplicate_notice_key(event(raw={**raw,'sender_id':'20002'}).model_dump(mode='json')))
        for changes in ({'completeness':'partial'},{'reply_to':'nt:10'},
                        {'raw':{**raw,'historical_sample':True}}, {'raw':{**raw,'text_complete':False}}):
            self.assertIsNone(duplicate_notice_key(event(**{'raw':raw,**changes}).model_dump(mode='json')))

    def test_runtime_uses_reader_without_ssh_dependency(self):
        from xunhub.runtime import BackgroundSupervisor
        supervisor = BackgroundSupervisor(self.settings(),self.root)
        self.assertEqual([s.key for s in supervisor.sources],['qq_database'])
        command = supervisor._command(supervisor.sources[0],self.root/'stop')
        self.assertIn('xunhub.qq_reader',command)
        self.assertIsNone(supervisor._start_dependency(supervisor.sources[0],None))
        supervisor.stop()

    def test_source_page_uses_active_database_method_over_old_onebot_source(self):
        settings = self.settings()
        app = create_app(self.root,settings)
        store = Store(self.root/'xunhub.sqlite3')
        HubService(store).ingest(event(capture_method='onebot',message_id='old-11'))
        store.collector_state('qq_background','stopped','旧通道停止')
        store.collector_state('qq_database','receiving','数据库读取中')
        with TestClient(app,base_url='http://127.0.0.1') as client:
            source = client.get('/api/sources').json()['sources'][0]
        self.assertEqual(source['method'],'qq_db')
        self.assertEqual(source['collector_state'],'receiving')

    def test_database_backend_rejects_old_signed_onebot_ingress(self):
        settings = self.settings(onebot_secret='fictional-test-secret')
        app = create_app(self.root,settings)
        payload = dict(post_type='message',message_type='group',group_id=9001,
            self_id=10001,user_id=20001,message_id=777,time=1792576800,
            message=[dict(type='text',data={'text':'虚构测试通知'})],sender={'nickname':'虚构老师'})
        body = json.dumps(payload).encode()
        signature = 'sha1='+hmac.new(settings.onebot_secret.encode(),body,hashlib.sha1).hexdigest()
        with TestClient(app,base_url='http://127.0.0.1') as client:
            response = client.post('/ingest/onebot',content=body,headers={'x-signature':signature})
            self.assertEqual(response.status_code,503)
            self.assertFalse(client.get('/api/sources').json()['receiver_enabled'])
        self.assertEqual(Store(self.root/'xunhub.sqlite3').message_count(),0)

    def test_reader_to_desktop_submits_only_new_complete_text_and_restart_does_not_repeat(self):
        from xunhub.qq_reader import QQReader
        from xunhub.desktop_notify import DesktopNotifier
        from tests.test_qq_reader import message
        from tests.test_notice_duplicates import RecordingSink
        clock = [int(datetime(2030,1,1,10,tzinfo=timezone.utc).timestamp())]
        rows = [message(1,clock[0]-10)]
        class Provider:
            def read(self,since=None):
                return {'9001':tuple(rows if since is None else
                    (row for row in rows if row['timestamp']>=since['9001']))}
        store = Store(self.root/'xunhub.sqlite3')
        reader = QQReader(store,self.settings(),Provider(),clock=lambda:clock[0])
        notifier = DesktopNotifier(self.root,throttle_seconds=0)
        sink = RecordingSink()
        reader.poll()
        now = lambda: datetime.fromtimestamp(clock[0],timezone.utc)
        self.assertEqual(notifier.poll_once(sink,now=now()),'idle')
        clock[0] += 10
        rows.extend([message(2,clock[0]-1),{**message(3,clock[0]-1),'msg_type':9}])
        self.assertEqual(reader.poll()['processed'],2)
        self.assertEqual(notifier.poll_once(sink,now=now()),'submitted')
        self.assertEqual(len(sink.messages),1)
        QQReader(Store(store.path),self.settings(),Provider(),clock=lambda:clock[0]).poll()
        self.assertEqual(notifier.poll_once(sink,now=now()),'idle')
        self.assertEqual(len(sink.messages),1)
        self.assertEqual({row['status'] for row in store.list_items()},{'new'})
