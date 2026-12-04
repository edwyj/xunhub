"""Unit tests for unified brief compression, adaptive grouping and controlled polish."""
from datetime import datetime
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from xunhub.adapters.wechat_db import normalize_wechat_db
from xunhub.analysis import analyze
from xunhub.digest_brief import (
    build_brief, compress_brief_text, extract_brief_highlights, polish_brief, source_context_hint,
)
from xunhub.digest_policy import actionable_coursework
from xunhub.local_digest import LocalDigest
from xunhub.models import IncomingEvent
from xunhub.monitoring import MonitorRegistry
from xunhub.notice_validity import CHINA
from xunhub.store import Store
from xunhub.wechat_display import presentation_candidate, readable_wechat_text, wechat_non_attachment_type


class DigestBriefUnitTests(unittest.TestCase):
    def test_source_context_hint_extracts_course_and_skips_generic_groups(self):
        self.assertEqual(source_context_hint('虚构课设2026-2'), '虚构课设')
        self.assertEqual(source_context_hint('虚构网络课（2026春）'), '虚构网络课')
        self.assertEqual(source_context_hint('操作系统课程群'), '操作系统')
        for generic in ('虚构班群', '虚构淘宝群', '志愿通知群', 'QQ群 123456', '补记', ''):
            self.assertEqual(source_context_hint(generic), '', generic)

    def test_compress_brief_text_strips_emojis_greetings_and_filler_while_weaving_course(self):
        comp = compress_brief_text(
            '提醒一下数学竞赛获奖的同学，记得在科协系统上进行一下报名，没完成报名就没有获奖证书 [玫瑰][玫瑰]',
            kind='action',
            source_name='虚构班群',
        )
        self.assertNotIn('[玫瑰]', comp)
        self.assertNotIn('提醒一下', comp)
        self.assertNotIn('进行一下', comp)
        self.assertIn('数学竞赛获奖的同学', comp)
        self.assertIn('科协系统', comp)
        self.assertIn('报名', comp)
        self.assertIn('获奖证书', comp)

        hw = compress_brief_text(
            '下周三统一交第 9、10 两章的作业，请确认是否已准备好相关材料。',
            kind='info',
            source_name='虚构课设2026-2',
        )
        self.assertEqual(hw, '下周三交虚构课设第 9、10 两章的作业')
        self.assertNotIn('请确认是否已准备好相关材料', hw)

        hw2 = compress_brief_text(
            '下周三交虚构课设第 9、10 两章作业，需准备材料。',
            kind='info',
            source_name='虚构课设2026-2',
        )
        self.assertEqual(hw2, '下周三交虚构课设第 9、10 两章作业')

    def test_extract_brief_highlights_covers_chinese_clocks_ranges_and_cues(self):
        lecture = compress_brief_text(
            '更正：讲座时间改为 10 点半~11 点半，地点不变，辛苦老师们跟同学转达。',
            kind='update',
            source_name='虚构班群',
        )
        self.assertEqual(lecture, '更正：讲座时间改为 10 点半~11 点半，地点不变')
        self.assertEqual(extract_brief_highlights(lecture), ['10 点半~11 点半', '地点不变'])

        self.assertEqual(
            extract_brief_highlights('明天 10点~11点半在 203 室答疑'),
            ['明天 10点~11点半'],
        )
        self.assertEqual(
            extract_brief_highlights('虚构杯报名 2026 年 10 月 8 日 10:00—12 月 18 日 14:00 截止'),
            ['2026 年 10 月 8 日 10:00—12 月 18 日 14:00 截止'],
        )
        self.assertEqual(
            extract_brief_highlights('虚构领养志愿活动招募，时间 12.5 11:00~18:00，地点虚构活动中心'),
            ['12.5 11:00~18:00'],
        )
        self.assertEqual(extract_brief_highlights('下周三交虚构课设第 9、10 两章作业'), ['下周三'])
        self.assertEqual(extract_brief_highlights('数学竞赛获奖同学需在科协系统完成报名，否则无证书'),
                         ['否则无证书'])
        self.assertEqual(extract_brief_highlights('明晚 8 点前提交实验报告，仅收 PDF 格式'),
                         ['明晚 8 点前', '仅收 PDF'])
        # Restraint guard drops non-time cues when total highlight coverage exceeds 65%.
        self.assertEqual(extract_brief_highlights('明晚 8 点前提交，仅收 PDF，否则无证书'),
                         ['明晚 8 点前', '仅收 PDF'])
        self.assertEqual(extract_brief_highlights('本周六下午 2 点半至 4 点在综合楼报告厅的新生培训现已取消'),
                         ['本周六下午 2 点半至 4 点', '已取消'])
        self.assertEqual(extract_brief_highlights('「虚构班群」有未读取的附件，可以回原会话查看'), [])
        self.assertEqual(extract_brief_highlights('课程考核 3.5分 以上有一点难度，地点待定'), [])
        self.assertEqual(extract_brief_highlights('群友经验：寒假去校医院拔智齿通常操作较温和，可提前挂号'), [])
        self.assertEqual(extract_brief_highlights('下周讲座提前至周二下午举行'), ['提前', '周二下午'])

        # Extra keywords merge without overlapping primary spans or duplicating.
        merged = extract_brief_highlights(
            '明天 10点~11点半在 203 室提交实验报告',
            extra_keywords=['明天 10点', '实验报告', '实验报告'],
        )
        self.assertEqual(merged, ['明天 10点~11点半', '实验报告'])

        brief = build_brief([
            dict(kind='update', text='更正：讲座时间改为 10 点半~11 点半，地点不变，辛苦老师们跟同学转达。',
                 evidence=[{'id': 'm1', 'source': '虚构班群'}]),
        ])
        self.assertEqual(brief['paragraphs'][0]['segments'][0]['highlights'], ['10 点半~11 点半', '地点不变'])

        decorated = compress_brief_text(
            '@全体成员 转发学院通知：虚构杯报名截止12月18日14:00 ⚠️🕒',
            kind='action',
            source_name='虚构班群',
        )
        self.assertEqual(decorated, '虚构杯报名截止12月18日14:00')

        ocr = compress_brief_text('[图片识别] 明晚19:30在203签到 [微笑]', kind='info', source_name='虚构班群')
        self.assertIn('[图片识别]', ocr)
        self.assertNotIn('[微笑]', ocr)
        self.assertIn('19:30', ocr)

    def test_build_brief_single_paragraph_for_few_items_and_grouped_for_many(self):
        few = [
            dict(kind='info', text='周六北门民乐观摩，自愿免报名。', evidence=[{'id': 'm1', 'source': '志愿通知群'}]),
            dict(kind='action', text='下周三交第 9、10 章作业，请确认是否已准备好相关材料。',
                 feedback_key='fk-hw', evidence=[{'id': 'm2', 'source': '虚构课设2026-2'}]),
        ]
        brief = build_brief(few)
        self.assertEqual(brief['mode'], 'assembled')
        self.assertEqual(len(brief['paragraphs']), 1)
        self.assertEqual(brief['paragraphs'][0]['group'], 'all')
        self.assertEqual(brief['paragraphs'][0]['label'], '')
        segs = brief['paragraphs'][0]['segments']
        self.assertEqual([seg['entry_index'] for seg in segs], [1, 0])
        self.assertEqual(segs[0]['id'], 'fk-hw')
        self.assertIn('虚构课设', segs[0]['text'])

        many = [
            dict(kind='info', text='图书馆周六旧书展。', evidence=[{'id': 'm1', 'source': '志愿通知群'}]),
            dict(kind='action', text='明晚20:00前提交实验报告。', evidence=[{'id': 'm2', 'source': '操作系统课程群'}]),
            dict(kind='action', text='数学竞赛获奖同学需在科协系统报名。', evidence=[{'id': 'm3', 'source': '虚构班群'}]),
            dict(kind='action', text='实验报告只收PDF格式。', evidence=[{'id': 'm4', 'source': '操作系统课程群'}]),
            dict(kind='info', text='群友经验：先去校医院服务台挂号。', evidence=[{'id': 'm5', 'source': '虚构班群'}]),
        ]
        grouped = build_brief(many)
        self.assertEqual([p['group'] for p in grouped['paragraphs']], ['todo', 'info'])
        self.assertEqual([p['label'] for p in grouped['paragraphs']], ['变动与待办', '可留意'])
        # Same-source items from 操作系统课程群 stay adjacent in todo.
        self.assertEqual([s['entry_index'] for s in grouped['paragraphs'][0]['segments']], [1, 3, 2])
        self.assertEqual([s['entry_index'] for s in grouped['paragraphs'][1]['segments']], [0, 4])

    def test_build_brief_separates_missed_entries_and_formats_overview_changes(self):
        entries = [
            dict(kind='info', text='手动补记的消息原文。', missed='summary',
                 evidence=[{'id': 'miss-1', 'source': '补记'}]),
            dict(kind='update', text='数字电路作业改到 11月11日 21:00 截止。\n请全班把数字电路作业交到课程平台。',
                 overview_change=True, feedback_key='fk-upd',
                 evidence=[{'id': 'u1', 'source': '虚构班群'}]),
        ]
        brief = build_brief(entries)
        self.assertEqual([p['group'] for p in brief['paragraphs']], ['todo', 'missed'])
        todo_seg = brief['paragraphs'][0]['segments'][0]
        self.assertTrue(todo_seg.get('overview_change'))
        self.assertIn('11月11日 21:00', todo_seg['text'])
        self.assertEqual(brief['paragraphs'][1]['segments'][0]['id'], 'missed:miss-1')

    def test_brief_separates_required_actions_from_uncertain_details(self):
        examples = [
            ('verify', '实验报告需提交，截止时间待确认。', '实验报告须提交，截止时间另行通知。'),
            ('update', '讲座可能改期，等正式确认。', '群里有人说讲座可能改期。'),
            ('update', '选课同学的讲座改为10:30，地点待定。', '讲座改为10:30，仅面向选课同学，地点待定。'),
            ('verify', '必须提交第二次实验报告。', '听说必须提交第二次实验报告。'),
            ('verify', '有未读取的附件，可回原会话查看。', '附件见群文件。'),
            ('info', '志愿者可自愿报名，地点待定。', '志愿者可自愿报名，地点待定。'),
            ('verify', '需提交实验报告，截止时间待确认。', '请完成今日签到。'),
            ('update', '讲座将延期。', '听说讲座要延期。'),
            ('verify', '报告截止时间待确认。', '报告截止时间尚未公布。'),
        ]
        entries = [dict(kind=kind, text=text, evidence=[{'id': str(i), 'text': quote}])
                   for i, (kind, text, quote) in enumerate(examples)]
        paragraphs = build_brief(entries)['paragraphs']
        self.assertEqual([row['group'] for row in paragraphs], ['todo', 'info'])
        todo, info = ({seg['entry_index']: seg for seg in row['segments']} for row in paragraphs)
        self.assertEqual(list(todo), [2, 0])
        self.assertEqual(todo[0]['kind'], 'action')
        self.assertEqual(todo[0]['verification'], '截止时间待确认')
        self.assertEqual(todo[2]['verification'], '地点待定')
        self.assertIn('选课同学', todo[2]['text'])
        self.assertEqual(info[1]['verification'], '变动待确认')
        self.assertEqual(info[4]['verification'], '需核对原文')
        self.assertEqual(info[5]['verification'], '地点待定')
        self.assertEqual(info[6]['kind'], 'verify')
        self.assertEqual(info[7]['verification'], '变动待确认')
        self.assertNotIn('将延期', info[7]['text'])
        self.assertEqual(info[8]['kind'], 'verify')
        self.assertEqual(entries[0]['kind'], 'verify')

    def test_polish_brief_accepts_grounded_output_and_falls_back_on_hallucination(self):
        entries = [
            dict(kind='action', text='下周三统一交第 9、10 两章的作业，请确认是否已准备好相关材料。',
                 evidence=[{'id': 'm1', 'source': '虚构课设2026-2', 'text': '下周三统一交第9、10两章的作业'}]),
            dict(kind='info', text='周六14:00北门有民乐观摩，自愿参加。',
                 evidence=[{'id': 'm2', 'source': '志愿通知群', 'text': '周六14:00北门有民乐观摩，自愿参加。'}]),
        ]
        baseline = build_brief(entries)
        transport = Mock()
        transport.request_json.return_value = ({'segments': [
            {'entry_index': 0, 'group': 'todo', 'text': '下周三交虚构课设第9、10章作业'},
            {'entry_index': 1, 'group': 'info', 'text': '周六14:00北门民乐观摩（自愿）'},
        ]}, {})
        polished = polish_brief(transport, entries, baseline)
        self.assertEqual(polished['mode'], 'polished')
        self.assertEqual([s['text'] for s in polished['paragraphs'][0]['segments']], [
            '下周三交虚构课设第9、10章作业',
            '周六14:00北门民乐观摩（自愿）',
        ])

        # Hallucinated clock falls back cleanly to assembled baseline.
        transport.request_json.return_value = ({'segments': [
            {'entry_index': 0, 'group': 'todo', 'text': '下周三交虚构课设第9、10章作业'},
            {'entry_index': 1, 'group': 'info', 'text': '周六15:00北门民乐观摩（自愿）'},
        ]}, {})
        fallback = polish_brief(transport, entries, baseline)
        self.assertEqual(fallback, baseline)
        self.assertEqual(fallback['mode'], 'assembled')

        # Dropped entry falls back cleanly to assembled baseline.
        transport.request_json.return_value = ({'segments': [
            {'entry_index': 0, 'group': 'todo', 'text': '下周三交虚构课设第9、10章作业'},
        ]}, {})
        self.assertEqual(polish_brief(transport, entries, baseline), baseline)


class DigestBriefIntegrationTests(unittest.TestCase):
    def test_view_returns_brief_and_passes_source_hint_to_window_model(self):
        with tempfile.TemporaryDirectory() as temp:
            store = Store(Path(temp) / 'hub.sqlite3')
            registry = MonitorRegistry(store)
            registry.seed('qq', '9000', [('group', '1234', '虚构课设2026-2')])
            target, = registry.active('qq', '9000')
            clock = datetime(2026, 12, 2, 16, tzinfo=CHINA)
            day = clock.date().isoformat()
            store.save_event(IncomingEvent(
                platform='qq', source_id=target.source_id, source_name=target.name,
                message_id='1', capture_method='qq_db', completeness='full',
                content='提醒一下，下周三统一交第 9、10 两章的作业 [玫瑰]',
                original_timestamp=clock, observed_at=clock,
                raw={'account_id': '9000', 'decoded': True, 'msg_type': 2, 'text_complete': True},
            ))
            transport = Mock()
            transport.request_json.return_value = ({'entries': [
                {'kind': 'action', 'text': '下周三交虚构课设第9、10章作业', 'refs': [1]},
            ]}, {})
            digest = LocalDigest(store, {'qq': '9000'}, transport=transport, clock=lambda: clock)
            digest.preferences(target.source_id, '本课程学生', '')
            self.assertTrue(digest.run_batch(day))
            payload = json.loads(transport.request_json.call_args.args[0]['messages'][1]['content'])
            self.assertEqual(payload.get('source_hint'), '虚构课设')

            view = digest.view(day)
            self.assertIn('brief', view)
            self.assertEqual(view['brief']['mode'], 'assembled')
            seg, = view['brief']['paragraphs'][0]['segments']
            self.assertEqual(seg['entry_index'], 0)
            self.assertEqual(seg['text'], '下周三交虚构课设第9、10章作业')
            self.assertEqual(view['entries'][0]['text'], '下周三交虚构课设第9、10章作业')
            self.assertEqual(view['entries'][0]['kind'], 'action')

    def test_homework_is_classified_as_todo_while_voluntary_and_tips_stay_info(self):
        self.assertTrue(actionable_coursework('下周三统一交第 9、10 两章的作业，请确认是否已准备好相关材料。'))
        self.assertTrue(actionable_coursework('下周三交虚构课设第 9、10 两章作业'))
        self.assertFalse(actionable_coursework('周六14:00在文化馆北门有民乐观摩，感兴趣的同学自愿参加、无需报名。'))
        self.assertFalse(actionable_coursework('群友经验：去校医院先在服务台挂号，记得带校园卡。'))
        self.assertFalse(actionable_coursework('明天是不是要交作业？'))
        self.assertFalse(actionable_coursework('帮转后勤通知：明天8:00至12:00宿舍东区停水，请东区住宿同学提前储水。'))

        entries = [
            dict(kind='info', text='下周三交第 9、10 两章作业。',
                 evidence=[{'id': 'm1', 'source': '虚构课设2026-2'}]),
            dict(kind='action', text='数学竞赛获奖同学需在科协系统报名。',
                 evidence=[{'id': 'm2', 'source': '虚构班群'}]),
            dict(kind='info', text='周六14:00在文化馆北门有民乐观摩，自愿参加、无需报名。',
                 evidence=[{'id': 'm3', 'source': '志愿通知群'}]),
            dict(kind='info', text='群友经验：先去校医院服务台挂号。',
                 evidence=[{'id': 'm4', 'source': '虚构班群'}]),
        ]
        brief = build_brief(entries)
        self.assertEqual([p['group'] for p in brief['paragraphs']], ['todo', 'info'])
        todo_segs = brief['paragraphs'][0]['segments']
        self.assertEqual([s['entry_index'] for s in todo_segs], [0, 1])
        self.assertEqual(todo_segs[0]['kind'], 'action')
        self.assertIn('虚构课设', todo_segs[0]['text'])

    def test_wechat_raw_xml_is_replaced_with_plain_chinese_and_pat_is_skipped(self):
        img_xml = '<?xml version="1.0"?>\n<msg><img aeskey="44c2043ec19fb6aa" md5="59c517e4c0b9f02c12a146df0114ff9d" length="94189" /></msg>'
        pat_xml = '<sysmsg type="pat"><pat><fromusername>wxid_a</fromusername></pat></sysmsg>'
        self.assertEqual(readable_wechat_text(img_xml, local_type=3), '图片消息')
        self.assertEqual(readable_wechat_text(pat_xml, local_type=10002), '拍一拍提醒')
        self.assertTrue(wechat_non_attachment_type(10002, pat_xml))
        self.assertTrue(wechat_non_attachment_type(47, '<msg><emoji /></msg>'))
        self.assertTrue(wechat_non_attachment_type((62 << 32) | 49, '"甲同学" 拍了拍 "乙同学"'))
        self.assertTrue(wechat_non_attachment_type((8 << 32) | 49, '[动画表情]'))
        self.assertTrue(wechat_non_attachment_type((2001 << 32) | 49, '[微信红包]'))
        self.assertTrue(wechat_non_attachment_type(49, '"甲同学" 拍了拍 "乙同学" 后转手给自己俩耳光'))
        self.assertFalse(wechat_non_attachment_type(3, img_xml))
        self.assertFalse(wechat_non_attachment_type((6 << 32) | 49, '实验报告模板.docx'))

        with tempfile.TemporaryDirectory() as temp:
            store = Store(Path(temp) / 'hub.sqlite3')
            registry = MonitorRegistry(store)
            registry.seed('wechat', 'acct', [('group', 'class3@chatroom', '虚构班群')])
            target, = registry.active('wechat', 'acct')
            clock = datetime(2026, 12, 2, 16, 3, tzinfo=CHINA)
            day = clock.date().isoformat()
            img_event = normalize_wechat_db(dict(
                shard='message_0.db', local_id=1, server_id=101, sort_seq=1,
                local_type=3, create_time=int(clock.timestamp()), content=img_xml, decoded=True,
            ), 'acct', 'class3@chatroom', '虚构班群', historical=False)
            pat_event = normalize_wechat_db(dict(
                shard='message_0.db', local_id=2, server_id=102, sort_seq=2,
                local_type=10002, create_time=int(clock.timestamp()) + 10, content=pat_xml, decoded=True,
            ), 'acct', 'class3@chatroom', '虚构班群', historical=False)
            pat_appmsg_event = normalize_wechat_db(dict(
                shard='message_0.db', local_id=3, server_id=103, sort_seq=3,
                local_type=266287972401, create_time=int(clock.timestamp()) + 20,
                content='"甲同学" 拍了拍 "乙同学"', decoded=True,
            ), 'acct', 'class3@chatroom', '虚构班群', historical=False)
            self.assertIsNone(analyze(pat_event))
            self.assertIsNone(analyze(pat_appmsg_event))
            store.save_event(img_event.model_copy(update={'observed_at': clock}))
            store.save_event(pat_event.model_copy(update={'observed_at': clock}))
            store.save_event(pat_appmsg_event.model_copy(update={'observed_at': clock}))

            # Public event & inbox presentation never leak raw XML.
            public = Store.public_event(img_event.model_dump(mode='json'))
            self.assertEqual(public['content'], '图片消息')
            projected = presentation_candidate(
                {'title': img_xml[:60], 'summary': img_xml, 'evidence': img_xml},
                img_event.model_dump(mode='json'), '',
            )
            self.assertEqual(projected['title'], '图片消息')
            self.assertNotIn('aeskey', projected['evidence'])

            # In watch-policy group: pat is skipped; image attachment evidence shows plain text, not XML.
            transport = Mock()
            transport.request_json.return_value = ({'entries': []}, {})
            digest = LocalDigest(store, {'wechat': 'acct'}, transport=transport, clock=lambda: clock)
            self.assertTrue(digest.preferences(target.source_id, '', '', attachment_policy='watch'))
            self.assertTrue(digest.run_batch(day))
            view = digest.view(day)
            entry, = view['entries']
            self.assertEqual(len(entry['evidence']), 1)
            self.assertEqual(entry['evidence'][0]['text'], '图片消息')
            self.assertNotIn('aeskey', entry['evidence'][0]['text'])
            self.assertNotIn('<?xml', entry['evidence'][0]['text'])


if __name__ == '__main__':
    unittest.main()
