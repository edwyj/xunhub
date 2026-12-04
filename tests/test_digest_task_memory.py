import json
from datetime import datetime, timedelta
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from tests.test_qq_database_adapter import body, row, text
from xunhub.adapters.qq_database import normalize_qq_database
from xunhub.adapters.wechat_db import normalize_wechat_db
from fastapi import FastAPI
from fastapi.testclient import TestClient
from xunhub.digest_feedback import set_feedback
from xunhub.local_digest import LocalDigest
from xunhub.local_digest_api import create_local_digest_router as digest_api_router
from xunhub.monitoring import MonitorRegistry
from xunhub.notice_validity import CHINA
from xunhub.service import HubService
from xunhub.store import Store


class DigestTaskMemoryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = Store(Path(temp.name) / 'hub.sqlite3')
        registry = MonitorRegistry(self.store)
        registry.seed('wechat', 'fictional', [('group', 'class@chatroom', '虚构班群'),
                                              ('group', 'other@chatroom', '虚构另一班')])
        registry.seed('qq', '9000', [('group', '1234', '虚构课程群')])
        self.chats = {target.target_id: target for platform, account in self.accounts.items()
                      for target in registry.active(platform, account)}
        self.now = datetime(2026, 11, 11, 10, tzinfo=CHINA)
        self.model = Mock()
        self.model.request_json.return_value = {'entries': []}, {}
        self.digest = self.open_digest()
        for target in self.chats.values():
            self.digest.preferences(target.source_id, '本班学生', '')
        self.hub = HubService(self.store)

    accounts = {'wechat': 'fictional', 'qq': '9000'}

    def open_digest(self):
        return LocalDigest(self.store, self.accounts, transport=self.model, clock=lambda: self.now)

    def add(self, chat, number, content, *, days=0, minute=-10, sender='20001', reply=None,
            wechat_actor=None):
        target = self.chats[chat]
        when = self.now + timedelta(days=days, minutes=minute)
        if target.platform == 'wechat':
            event = normalize_wechat_db(dict(shard='message_0.db', local_id=number, server_id=number,
                sort_seq=number, create_time=int(when.timestamp()), local_type=1, content=content,
                sender='未知发送人', decoded=True, platform_actor_username=wechat_actor),
                'fictional', chat, target.name, historical=False)
            event = event.model_copy(update={'observed_at': when})
        else:
            event = normalize_qq_database(row(message_id=str(number), sequence=number, group_id=chat,
                timestamp=int(when.timestamp()), sender_id=sender, body=body(text(content)),
                reply_to_id=str(reply) if reply is not None else None), {chat: target.name}, '9000', observed_at=when)
        return self.hub.ingest(event)['message_id']

    def finish(self, day=None):
        day = day or self.now.date().isoformat()
        for _ in range(10):
            if not self.digest.run_batch(day):
                return self.digest.view(day)
        self.fail('digest did not finish')

    def test_wechat_remembers_previous_day_notice_with_source_bound_supplement(self):
        notice = '请全班明天16:15前把线性代数作业交到课程平台。'
        original = self.add('class@chatroom', 1, notice, days=-1)
        self.add('other@chatroom', 2, notice.replace('16:15', '18:30'), days=-1)
        yesterday = next(entry for entry in self.finish('2026-11-10')['entries'] if notice in entry['text'])
        supplement = self.add('class@chatroom', 3, '补充：线性代数作业只收PDF格式，之前传Word的同学请重新上传。')
        self.add('class@chatroom', 4, '听说线性代数作业延长到今天22:00。', minute=-5)
        self.model.request_json.reset_mock()
        current = self.finish()
        entry, = current['entries']
        self.assertIn('11月11日 16:15', entry['text'])
        self.assertIn('只收PDF格式', entry['text'])
        self.assertIn('发件人未核实', entry['text'])
        self.assertEqual([reference['id'] for reference in entry['evidence']], [original, supplement])
        self.assertEqual(current['scanned'], 2)
        payload = json.loads(self.model.request_json.call_args.args[0]['messages'][1]['content'])
        self.assertIn(notice, [message['text'] for message in payload['messages'] if not message['focus']])
        self.assertIn('11月11日 16:15', payload['task_memory'][0])
        self.assertEqual(self.open_digest().view('2026-11-11')['entries'], [entry])
        self.assertIn(yesterday['text'], [entry['text'] for entry in self.digest.view('2026-11-10')['entries']])
        self.assertEqual(set_feedback(self.digest, '2026-11-11', entry['feedback_key'], 'useful')['feedback_vote'],
                         'useful')

    def test_wechat_sender_header_is_hidden_in_digest_and_cited_evidence(self):
        author = 'wxid_fictional_author'
        original = '请全班明天16:15前把线性代数作业交到课程平台。'
        supplement = '补充：线性代数作业只收PDF格式。'
        self.add('class@chatroom', 1, f'{author}:\n{original}', days=-1, wechat_actor=author)
        self.add('class@chatroom', 2, f'{author}:\n{supplement}', wechat_actor=author)
        entry, = self.finish()['entries']
        self.assertIn('原发件人补充', entry['text'])
        self.assertNotIn(author, entry['text'])
        self.assertEqual([evidence['text'] for evidence in entry['evidence']], [original, supplement])
        payload = json.loads(self.model.request_json.call_args.args[0]['messages'][1]['content'])
        self.assertNotIn(author, json.dumps(payload, ensure_ascii=False))

    def test_wechat_distinguishes_same_different_and_unknown_supplement_senders(self):
        cases = (('线性代数作业', 'wxid_original', '原发件人补充'),
                 ('数字电路作业', 'wxid_other', '来自另一发件人'),
                 ('大学物理作业', None, '发件人未核实'))
        for index, (title, actor, _) in enumerate(cases):
            self.add('class@chatroom', 1 + 2 * index, f'请全班明天16:15前把{title}交到课程平台。',
                     days=-1, wechat_actor='wxid_original')
            self.add('class@chatroom', 2 + 2 * index, f'补充：{title}只收PDF格式。', wechat_actor=actor)
        entries = self.finish()['entries']
        self.assertEqual(len(entries), 3)
        for title, _, expected in cases:
            entry, = [entry for entry in entries if title in entry['text']]
            self.assertIn(expected, entry['text'])
            self.assertIn('只收PDF', entry['text'])
            self.assertNotIn('wxid_', entry['text'])

    def test_qq_verified_reply_updates_cutoff_and_retains_separate_format_evidence(self):
        original = self.add('1234', 1, '请全班明天16:00前把数字电路作业交到课程平台。', days=-1)
        self.add('1234', 2, '更正：数字电路作业截止改为今天19:00。', sender='20002', reply=1)
        correction = self.add('1234', 3, '更正：数字电路作业截止由今天16:00改为今天21:00，其余要求不变。',
                              minute=-7, reply=1)
        supplement = self.add('1234', 4, '补充：数字电路作业只收PDF格式。', minute=-5, reply=3)
        entries = self.finish()['entries']
        current, = [entry for entry in entries if entry['kind'] == 'update']
        self.assertIn('11月11日 21:00', current['text'])
        self.assertIn('交到课程平台', current['text'])
        self.assertIn('只收PDF', current['text'])
        self.assertNotIn('16:00', current['text'])
        self.assertEqual([reference['id'] for reference in current['evidence']], [original, correction, supplement])
        self.now += timedelta(days=1)
        archived = next(entry for entry in self.open_digest().view('2026-11-11')['entries']
                        if entry['kind'] == 'update')
        self.assertIn('已截止', archived['text'])
        self.assertIn('11月11日 21:00', archived['text'])

    def test_cross_day_deadline_change_leads_with_latest_time_and_preserves_feedback(self):
        notice = '请全班于明天16:00前把数字电路作业交到课程平台。'
        before = self.add('1234', 1, notice, days=-1)
        older_change = '更正：数字电路作业截止改为今天19:00。'
        self.add('1234', 2, older_change, minute=-8, reply=1)
        change = '更正：数字电路作业截止由今天19:00改为今天21:00，其余要求不变。'
        latest = self.add('1234', 3, change, minute=-7, reply=2)
        details = self.add('1234', 4, '补充：数字电路作业只收PDF格式。', minute=-6, reply=3)
        self.add('1234', 5, '我已经交了。', minute=-5, reply=3, sender='20002')

        # Verified changes are useful before the batch model has run at all.
        overview = self.digest.view('2026-11-11')
        entry = overview['entries'][0]
        self.assertEqual(entry['text'].splitlines()[0], '数字电路作业改到 11月11日 21:00 截止。')
        self.assertIn('请全班把数字电路作业交到课程平台。', entry['text'])
        self.assertIn('只收PDF', entry['text'])
        self.assertNotIn('16:00', entry['text'])
        self.assertNotIn('19:00', entry['text'])
        self.assertNotIn('已经交了', entry['text'])
        self.assertEqual([ref['id'] for ref in entry['evidence']], [before, latest, details])
        self.assertIn(notice, [ref['text'] for ref in entry['evidence']])
        self.assertTrue(any(change in ref['text'] for ref in entry['evidence']))
        self.model.request_json.assert_not_called()

        set_feedback(self.digest, '2026-11-11', entry['feedback_key'], 'useful')
        self.assertEqual(self.finish()['entries'][0], dict(entry, feedback_vote='useful'))

    def test_two_same_name_assignments_in_one_source_do_not_gain_a_shared_memory(self):
        notice = '请全班明天16:15前把线性代数作业交到课程平台。'
        for number, minute in ((1, -20), (2, -16)):
            self.add('class@chatroom', number, notice.replace('16:15', f'16:{minute + 40}'), days=-1, minute=minute)
        self.add('class@chatroom', 3, '补充：线性代数作业只收PDF格式。')
        self.assertFalse(any(len(entry['evidence']) > 1 for entry in self.finish()['entries']))

    def test_empty_role_and_date_only_deadline_across_days(self):
        target = self.chats['class@chatroom']
        self.digest.preferences(target.source_id, '', '')
        orig = self.add('class@chatroom', 101, '高数第3次作业11月15日前提交到学习通。', days=-2, wechat_actor='teacher')
        supp = self.add('class@chatroom', 102, '高数第3次作业只收PDF格式。', days=0, wechat_actor='teacher')
        view = self.finish()
        entry, = view['entries']
        self.assertIn('11月15日', entry['text'])
        self.assertNotIn('23:59', entry['text'])
        self.assertIn('只收PDF格式', entry['text'])
        self.assertEqual([ref['id'] for ref in entry['evidence']], [orig, supp])
        self.assertIn('11月9日 原通知', entry.get('memory_origin', ''))
        self.assertEqual([ref.get('memory_stage') for ref in entry['evidence']], ['原通知', '后续补充'])

    def test_duplicate_reposted_assignment_roots_with_same_cutoff_merge(self):
        notice = '请全班明天16:00前把数值分析作业提交到学习通。'
        first = self.add('class@chatroom', 201, notice, days=-1, minute=-20, wechat_actor='ta')
        self.add('class@chatroom', 202, notice, days=-1, minute=-15, wechat_actor='ta')
        supp = self.add('class@chatroom', 203, '补充：数值分析作业统一提交到课程平台。', days=0, wechat_actor='ta')
        entry, = self.finish()['entries']
        self.assertIn('统一提交到课程平台', entry['text'])
        self.assertEqual([ref['id'] for ref in entry['evidence']], [first, supp])

    def test_wechat_and_qq_non_reply_same_actor_deadline_changes(self):
        wx_orig = self.add('class@chatroom', 301, '离散数学作业11月13日18:00前提交到学习通。',
                           days=-2, wechat_actor='prof')
        wx_upd = self.add('class@chatroom', 302, '通知：离散数学作业截止时间推迟至11月16日20:00，地点不变，请互相转告。',
                          days=0, wechat_actor='prof')

        qq_orig = self.add('1234', 401, '编译原理作业明天18:00前提交到课程平台。', days=-1, sender='30001')
        self.add('1234', 402, '更正：编译原理作业截止时间改为11月18日20:00', days=0, minute=-20, sender='30002')
        qq_upd = self.add('1234', 403, '编译原理作业截止时间调整为11月15日21:00，请周知', days=0, minute=-10, sender='30001')

        entries = self.finish()['entries']
        wx_entry = next(e for e in entries if '离散数学作业' in e['text'])
        qq_entry = next(e for e in entries if '编译原理作业' in e['text'])
        self.assertIn('11月16日 20:00', wx_entry['text'])
        self.assertEqual([ref['id'] for ref in wx_entry['evidence']], [wx_orig, wx_upd])
        self.assertIn('11月15日 21:00', qq_entry['text'])
        self.assertNotIn('11月18日', qq_entry['text'])
        self.assertEqual([ref['id'] for ref in qq_entry['evidence']], [qq_orig, qq_upd])

    def test_multiple_non_conflicting_supplements_retained_while_conflicting_dropped(self):
        notice = '请全班于明天16:00前把操作系统作业提交到课程平台。'
        self.add('class@chatroom', 501, notice, days=-1, wechat_actor='ta1')
        self.add('class@chatroom', 502, '补充：操作系统作业只收PDF格式。', days=0, minute=-20, wechat_actor='ta1')
        self.add('class@chatroom', 503, '补充：操作系统作业附上代码压缩包。', days=0, minute=-10, wechat_actor='ta1')
        entry, = self.finish()['entries']
        self.assertIn('只收PDF格式', entry['text'])
        self.assertIn('附上代码压缩包', entry['text'])

        self.add('class@chatroom', 504, '补充：操作系统作业只收Word格式。', days=0, minute=-5, wechat_actor='ta1')
        self.assertEqual(self.finish()['entries'], [])

    def test_fourteen_day_lookback_remembers_earlier_assignment(self):
        orig = self.add('class@chatroom', 601, '概率论大作业11月18日20:00前提交到学习通。', days=-12, wechat_actor='ta')
        supp = self.add('class@chatroom', 602, '概率论大作业只收PDF格式。', days=0, wechat_actor='ta')
        entry, = self.finish()['entries']
        self.assertIn('只收PDF格式', entry['text'])
        self.assertEqual([ref['id'] for ref in entry['evidence']], [orig, supp])

    def test_general_summary_cross_day_linking_attaches_origin_and_stage(self):
        prev_day = (self.now - timedelta(days=3)).date().isoformat()
        orig_id = self.add(
            'class@chatroom', 701,
            '本周六将在虚构公益领养中心开展虚构领养志愿活动，欢迎同学们报名。',
            days=-3, wechat_actor='organizer',
        )
        new_id = self.add(
            'class@chatroom', 702,
            '更正：虚构领养志愿活动时间调整为周日下午2点，地点不变。',
            days=0, wechat_actor='organizer',
        )
        # Seed prior day window summary so general cross-day retrieval finds it without special assignment rules.
        self.model.request_json.side_effect = [
            ({'entries': [{'kind': 'action', 'text': '虚构领养志愿活动本周六在领养中心开展，可报名参加。', 'refs': [1]}]}, {}),
            ({'entries': [{'kind': 'update', 'text': '虚构领养志愿活动时间调整为周日下午2点，地点不变。', 'refs': [1]}]}, {}),
        ]
        prev_view = self.finish(prev_day)
        self.assertEqual(len(prev_view['entries']), 1)

        cur_view = self.finish()
        update_entry = next(e for e in cur_view['entries'] if '虚构领养志愿活动' in e['text'])
        self.assertIn('11月8日 原通知', update_entry.get('memory_origin', ''))
        self.assertEqual([ref['id'] for ref in update_entry['evidence']], [orig_id, new_id])
        self.assertEqual([ref.get('memory_stage') for ref in update_entry['evidence']], ['原通知', '后续变动'])

    def test_ongoing_tasks_carry_over_and_done_state_persists(self):
        prev_day = (self.now - timedelta(days=2)).date().isoformat()
        self.add(
            'class@chatroom', 801,
            '第十八届虚构杯软件赛报名截止11月18日14:00，请有意参加的同学按时报名。',
            days=-2, wechat_actor='monitor',
        )
        self.model.request_json.return_value = (
            {'entries': [{'kind': 'action', 'text': '虚构杯软件赛报名截止11月18日14:00。', 'refs': [1]}]},
            {},
        )
        self.finish(prev_day)

        today_view = self.digest.view(self.now.date().isoformat())
        self.assertEqual(len(today_view['ongoing_tasks']), 1)
        task = today_view['ongoing_tasks'][0]
        self.assertIn('虚构杯', task['text'])
        self.assertIn('11月9日 原通知', task['memory_origin'])

        class _StubWorker:
            urgent = None

            def status(self, day=None):
                return 'idle'

        api_app = FastAPI()
        api_app.include_router(digest_api_router(self.digest, _StubWorker()))
        with TestClient(api_app) as client:
            resp = client.post(f"/api/digest/memory/{task['memory_key']}/state", json={'state': 'done'})
            self.assertEqual(resp.status_code, 200)
            after = client.get('/api/digest').json()
            self.assertEqual(after['ongoing_tasks'], [])
