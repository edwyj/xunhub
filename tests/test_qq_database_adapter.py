"""Only fictional rows and hand-built protobuf bytes; no QQ access."""
import base64
import json
import unittest
from datetime import datetime, timezone

from xunhub.adapters.qq_database import normalize_qq_database
from xunhub.message_display import event_display, presentation_candidate
from xunhub.store import Store


def varint(value):
    result = bytearray()
    while value > 127:
        result.append((value & 127) | 128)
        value >>= 7
    result.append(value)
    return bytes(result)


def integer(number, value):
    return varint(number << 3) + varint(value)


def blob(number, value):
    value = value.encode('utf-8') if isinstance(value, str) else value
    return varint((number << 3) | 2) + varint(len(value)) + value


def text(value, *metadata):
    return integer(45002, 1) + blob(45101, value) + b''.join(metadata)


def body(*segments):
    return b''.join(blob(40800, segment) for segment in segments)


def card_payload(**changes):
    value = {'app': 'com.tencent.structmsg', 'view': 'news',
             'meta': {'news': {'title': '虚构卡片标题', 'desc': '虚构卡片简介',
                               'jumpUrl': 'https://example.invalid/card'}},
             'prompt': '秘密提示不得展示',
             'config': {'ctime': 1, 'token': '秘密令牌不得展示'}}
    value.update(changes)
    return json.dumps(value, ensure_ascii=False).encode('utf-8')


def card(value=None):
    return integer(45002, 10) + blob(47901, card_payload() if value is None else value)


def row(**changes):
    value = dict(message_id='1234567890123456789', sequence=42, group_id='10001',
                 sender_id='20001', sender_name='虚构老师', timestamp=1792404000,
                 msg_type=2, body=body(text('通知：请今晚签到')), reply_to_id=None)
    value.update(changes)
    return value


class QQDatabaseAdapterTests(unittest.TestCase):
    def normalize(self, value=None, **kwargs):
        return normalize_qq_database(row() if value is None else value,
                                     {'10001': '虚构班群', '10002': '另一个群'},
                                     '30001', **kwargs)

    def assert_partial(self, event):
        self.assertEqual(event.completeness, 'partial')
        self.assertIs(event.raw['text_complete'], False)
        self.assertTrue(event.attachments)

    def test_literal_repeated_40800_layout_yields_complete_text(self):
        literal = bytes.fromhex('82f6130ed0fc1501ea8216066e6f74696365')
        observed = datetime(2026, 10, 21, 1, tzinfo=timezone.utc)
        event = self.normalize(row(body=literal), observed_at=observed)
        self.assertEqual(event.content, 'notice')
        self.assertEqual(event.capture_method, 'qq_db')
        self.assertEqual(event.platform, 'qq')
        self.assertEqual(event.source_id, 'qq:10001')
        self.assertEqual(event.source_name, '虚构班群')
        self.assertEqual(event.message_id, 'nt:1234567890123456789')
        self.assertEqual(event.original_timestamp,
                         datetime(2026, 10, 19, 10, tzinfo=timezone.utc))
        self.assertEqual(event.observed_at, observed)
        self.assertEqual(event.completeness, 'full')
        self.assertEqual(event.attachments, [])
        self.assertIs(event.raw['decoded'], True)
        self.assertIs(event.raw['text_complete'], True)

    def test_all_text_segments_keep_order_and_exact_whitespace(self):
        event = self.normalize(row(body=body(text('第一段\n'), text('  第二段'), text('！'))))
        self.assertEqual(event.content, '第一段\n  第二段！')
        self.assertEqual(event.completeness, 'full')

    def test_known_text_metadata_never_overrides_outer_timestamp(self):
        value = body(text('收到', integer(45001, 123), integer(45102, 0),
                          blob(49154, 'fiction'), integer(49155, 1)))
        event = self.normalize(row(body=value))
        self.assertEqual(event.content, '收到')
        self.assertEqual(event.completeness, 'full')
        self.assertEqual(event.original_timestamp.year, 2026)

    def test_unknown_type_with_text_is_never_own_text(self):
        event = self.normalize(row(body=body(integer(45002, 999) + blob(45101, '伪签到'))))
        self.assert_partial(event)
        self.assertNotIn('伪签到', event.content)

    def test_unknown_field_retains_own_text_but_marks_missing_semantics(self):
        event = self.normalize(row(body=body(text('当前正文', blob(50001, '未知内容')))))
        self.assert_partial(event)
        self.assertIn('当前正文', event.content)
        self.assertNotIn('未知内容', event.content)

    def test_display_omits_all_members_metadata_and_faces_from_an_existing_message(self):
        at_all = text('@全体成员', integer(45102, 1), blob(45105, 'fiction'), integer(45108, 0))
        face = integer(45002, 6) + integer(45003, 2) + integer(47601, 320) + blob(47602, '/庆祝')
        notice = '\n志愿活动今晚开放报名。'
        event = self.normalize(row(body=body(at_all, text(notice), face, face)))
        self.assert_partial(event)
        stored = event.model_dump(mode='json')
        candidate = dict(title=' '.join(event.content.split())[:60], summary=event.content,
                         evidence=event.content, uncertainties=[
                             '当前消息可能不完整，需核对原文', '原文有多个时间，未自动确定截止时间',
                             '附件尚未解析，要求和截止时间可能藏在附件中'])
        expected = '@全体成员' + notice
        visible = Store.public_event(dict(stored))
        self.assertEqual((visible['content'], visible['attachments'], visible['completeness']), (expected, [], 'full'))
        projected = presentation_candidate(candidate, stored)
        self.assertEqual(projected['title'], ' '.join(expected.split()))
        self.assertEqual(projected['evidence'], expected)
        self.assertEqual(projected['uncertainties'], ['原文有多个时间，未自动确定截止时间'])
        self.assertFalse(event_display(stored).has_unreadable_content)
        self.assertEqual(len(stored['attachments']), 3)

    def test_display_preserves_actual_incomplete_attachment_and_literal_brackets(self):
        unknown = integer(45002, 6) + integer(47601, 320) + blob(47901, '未知扩展')
        face = integer(45002, 6) + integer(47601, 43)
        picture = integer(45002, 2) + integer(45411, 20) + integer(45412, 20)
        literal = '文档中写着[未解析消息]'
        event = self.normalize(row(body=body(text(literal), face, unknown, picture)))
        stored = event.model_dump(mode='json')
        visible = Store.public_event(dict(stored))
        self.assertEqual(visible['content'], literal + '[图片]')
        self.assertEqual(visible['completeness'], 'partial')
        self.assertEqual([item['kind'] for item in visible['attachments']], ['other', 'image'])
        self.assertTrue(event_display(stored).has_unreadable_content)
        self.assertIsNone(event_display(dict(stored, content='不匹配' + event.content)))
        self.assertIsNone(event_display(dict(stored, raw={**stored['raw'], 'body_truncated': True})))

    def test_unknown_top_level_field_is_not_a_text_fallback(self):
        event = self.normalize(row(body=blob(45101, '错误根层文字') + body(text('正确正文'))))
        self.assert_partial(event)
        self.assertIn('正确正文', event.content)
        self.assertNotIn('错误根层文字', event.content)

    def test_image_between_text_preserves_visible_order_and_partial_status(self):
        image = integer(45002, 2) + integer(45411, 10) + integer(45412, 20)
        event = self.normalize(row(body=body(text('前'), image, text('后'))))
        self.assert_partial(event)
        self.assertEqual(event.content, '前[图片]后')
        self.assertEqual(event.attachments[0].kind, 'image')

    def test_card_preview_and_media_fallback_are_not_own_text(self):
        for segment in (integer(45002, 31) + blob(48705, '卡片签到'),
                        integer(45002, 2) + blob(45815, '媒体签到'),
                        integer(45002, 16) + blob(48602, '<text>转发签到</text>')):
            with self.subTest(segment=segment[:4]):
                event = self.normalize(row(body=body(segment)))
                self.assert_partial(event)
                self.assertNotIn('签到', event.content)

    def test_verified_card_is_labeled_partial_and_keeps_order_with_own_text(self):
        event = self.normalize(row(body=body(text('当前前文'), card(), text('当前后文'))))
        self.assert_partial(event)
        self.assertIs(event.raw['decoded'], True)
        self.assertIn('虚构卡片标题', event.content)
        self.assertLess(event.content.index('当前前文'), event.content.index('虚构卡片标题'))
        self.assertLess(event.content.index('虚构卡片标题'), event.content.index('虚构卡片简介'))
        self.assertLess(event.content.index('虚构卡片简介'), event.content.index('当前后文'))
        self.assertIn('仅预览', event.content)
        self.assertIn('https://example.invalid/card', event.content)
        self.assertEqual(event.attachments[0].status, 'card_only')
        self.assertIn('卡片', event.attachments[0].name)
        self.assertEqual(event.raw['card_previews'],
                         [{'kind': 'link', 'title': '虚构卡片标题',
                           'description': '虚构卡片简介', 'url': 'https://example.invalid/card'}])

    def test_miniapp_and_feed_previews_keep_their_schemas_and_safe_fields(self):
        miniapp = card_payload(app='com.tencent.miniapp_01',
                              view='view_8C8E89B49BE609866298ADDFF2DBABA4',
                              meta={'detail_1': {'desc': '分享标题', 'title': '应用品牌',
                                                 'qqdocurl': 'https://example.invalid/app'}})
        feed = card_payload(app='com.tencent.feed.lua', view='feed',
                            meta={'feed': {'title': '动态标题', 'forwardMessage': '动态简介',
                                           'jumpUrl': 'data:text/plain,秘密目的地址'}})
        event = self.normalize(row(body=body(card(miniapp), card(feed))))
        self.assert_partial(event)
        self.assertTrue('card_previews' in event.raw)
        self.assertEqual([item['kind'] for item in event.raw['card_previews']],
                         ['miniapp', 'feed'])
        self.assertIn('应用品牌', event.content)
        self.assertIn('https://example.invalid/app', event.content)
        self.assertNotIn('秘密目的地址', event.content)
        self.assertTrue(all(attachment.status == 'card_only'
                            for attachment in event.attachments))

    def test_cards_only_use_unique_kind10_bytes47901_and_leave_others_unknown(self):
        value = card_payload()
        segments = [integer(45002, 31) + blob(47901, value),
                    integer(45002, 10) + blob(48705, value),
                    integer(45002, 10) + blob(45101, value),
                    card(value) + blob(47901, value),
                    card(value) + integer(47901, 1),
                    integer(45002, 10) + integer(47901, 1),
                    card(value) + integer(45002, 10),
                    card(value) + blob(45002, b'\x0a'),
                    card(value) + b'\x80']
        for segment in segments:
            with self.subTest(segment=segment[:8].hex()):
                event = self.normalize(row(body=body(segment)))
                self.assert_partial(event)
                self.assertNotIn('虚构卡片', event.content)
                self.assertNotIn('card_previews', event.raw)

    def test_unknown_malformed_and_forward_cards_preserve_placeholder(self):
        for value in (b'not-json', b'\xff', card_payload(app='com.tencent.multimsg'),
                      card_payload(view='forward'), card_payload(view=None)):
            with self.subTest(value=value[:50]):
                event = self.normalize(row(body=body(card(value))))
                self.assert_partial(event)
                self.assertNotIn('虚构卡片', event.content)
                self.assertNotIn('card_previews', event.raw)
                self.assertEqual(event.attachments[0].status, 'unparsed')

    def test_reference_card_preview_never_becomes_current_message_content(self):
        quoted = card(card_payload(meta={'news': {'title': '引用卡片不得展示'}}))
        reference = integer(45002, 7) + blob(47710, quoted)
        event = self.normalize(row(body=body(reference, card(), text('当前正文'))))
        self.assert_partial(event)
        self.assertNotIn('引用卡片', event.content)
        self.assertNotIn('引用卡片', str(event.raw.get('card_previews')))
        self.assertTrue('card_previews' in event.raw)
        self.assertEqual(len(event.raw['card_previews']), 1)
        self.assertIn('当前正文', event.content)

    def test_card_inner_timestamp_prompt_and_config_never_override_event_facts(self):
        event = self.normalize(row(body=body(card())), historical_sample=True)
        self.assert_partial(event)
        self.assertEqual(event.original_timestamp,
                         datetime(2026, 10, 19, 10, tzinfo=timezone.utc))
        self.assertIs(event.raw['historical_sample'], True)
        self.assertTrue('card_previews' in event.raw)
        visible = event.content + json.dumps(event.raw['card_previews'], ensure_ascii=False)
        self.assertNotIn('秘密提示', visible)
        self.assertNotIn('秘密令牌', visible)
        self.assertNotIn('ctime', visible)
        self.assertNotIn('config', visible)

    def test_card_previews_attachments_and_rendered_text_stay_bounded(self):
        event = self.normalize(row(body=body(*[card() for _ in range(35)])))
        self.assert_partial(event)
        self.assertTrue('card_previews' in event.raw)
        self.assertEqual(len(event.raw['card_previews']), 30)
        self.assertEqual(len(event.attachments), 30)
        long_card = card(card_payload(meta={'news': {'title': '标题', 'desc': '介' * 2000}}))
        event = self.normalize(row(body=body(text('前' * 19800), long_card)))
        self.assert_partial(event)
        self.assertLessEqual(len(event.content), 20000)
        self.assertTrue(event.content.endswith('…（已截断）'))

    def test_card_when_text_budget_is_exhausted_still_shows_explicit_truncation(self):
        for prefix_length in (19995, 19999, 20000):
            with self.subTest(prefix_length=prefix_length):
                event = self.normalize(row(body=body(text('前' * prefix_length), card())))
                self.assert_partial(event)
                self.assertLessEqual(len(event.content), 20000)
                self.assertTrue(event.content.endswith('…（已截断）'))
                self.assertTrue(event.content.startswith('前' * 19994))
                self.assertEqual(event.raw['card_previews'][0]['title'], '虚构卡片标题')
                self.assertEqual(event.attachments[0].status, 'card_only')

    def test_complete_pure_text_at_budget_keeps_its_original_content(self):
        event = self.normalize(row(body=body(text('前' * 20000))))
        self.assertEqual(event.content, '前' * 20000)
        self.assertEqual(event.completeness, 'full')
        self.assertIs(event.raw['text_complete'], True)
        self.assertEqual(event.attachments, [])

    def test_reply_uses_only_provider_resolved_id_and_excludes_quote(self):
        reference = (integer(45002, 7) + integer(47401, 555) + integer(47402, 9)
                     + integer(47403, 1) + blob(47710, text('旧签到要求')))
        value = body(reference, text('已经改了'))
        unresolved = self.normalize(row(body=value))
        self.assert_partial(unresolved)
        self.assertIsNone(unresolved.reply_to)
        self.assertNotIn('旧签到要求', unresolved.content)
        resolved = self.normalize(row(body=value, reply_to_id='987654321012345678'))
        self.assertEqual(resolved.reply_to, 'nt:987654321012345678')
        self.assertIn('已经改了', resolved.content)
        self.assertEqual(resolved.original_timestamp.year, 2026)

    def test_provider_resolved_reply_is_still_not_complete_pure_text(self):
        event = self.normalize(row(reply_to_id='-123'))
        self.assertEqual(event.reply_to, 'nt:-123')
        self.assert_partial(event)

    def test_outer_message_type_and_text_attribute_cannot_hide_non_text_semantics(self):
        for value in (row(msg_type=9), row(msg_type=31),
                      row(body=body(text('正文', integer(45102, 1)))),
                      row(body=body(text('正文', integer(45003, 1))))):
            with self.subTest(msg_type=value['msg_type']):
                event = self.normalize(value)
                self.assert_partial(event)
                self.assertIn('正文' if value['body'] != row()['body'] else '通知', event.content)

    def test_truncated_root_preserves_previous_text_without_full_claim(self):
        event = self.normalize(row(body=body(text('已读到')) + blob(40800, text('丢失'))[:-1]))
        self.assert_partial(event)
        self.assertIn('已读到', event.content)
        self.assertIs(event.raw['decoded'], False)

    def test_malformed_wire_never_claims_full(self):
        bad_values = [b'\x00', b'\x80', b'\x0b', b'\x09\x00', b'\x0d\x00',
                      b'\x12\x03ab', b'\x08' + b'\xff' * 9 + b'\x02',
                      varint((1 << 29) << 3) + b'\x00', b'\x88\x00\x01']
        for broken in bad_values:
            with self.subTest(broken=broken.hex()):
                event = self.normalize(row(body=body(text('前文')) + broken))
                self.assert_partial(event)
                self.assertIs(event.raw['decoded'], False)

    def test_truncated_content_and_wrong_text_wire_are_incomplete(self):
        for broken in (text('安全前文') + b'\x80', integer(45002, 1) + integer(45101, 1),
                       blob(45002, b'\x01') + blob(45101, '伪文字')):
            with self.subTest(broken=broken[:5].hex()):
                event = self.normalize(row(body=body(broken)))
                self.assert_partial(event)
                self.assertIs(event.raw['decoded'], False)

    def test_invalid_utf8_does_not_use_replacement_text(self):
        for value in (body(text(b'\xff\xfe')),
                      body(integer(45002, 7) + blob(47710, text(b'\xff')), text('自己的文字'))):
            with self.subTest(value=value[:6].hex()):
                event = self.normalize(row(body=value))
                self.assert_partial(event)
                self.assertIs(event.raw['decoded'], False)
                self.assertNotIn('\ufffd', event.content)

    def test_missing_or_duplicate_content_type_cannot_authorize_text(self):
        for segment in (blob(45101, '无类型'), text('重复类型', integer(45002, 2)),
                        text('重复文字', blob(45101, '第二个值'))):
            with self.subTest(segment=segment[:6].hex()):
                self.assert_partial(self.normalize(row(body=body(segment))))

    def test_empty_body_and_whitespace_text_cannot_claim_full(self):
        for value in (b'', body(text('')), body(text('  \n'))):
            with self.subTest(value=value[:5].hex()):
                self.assert_partial(self.normalize(row(body=value)))

    def test_nested_reference_depth_is_bounded(self):
        nested = text('最深的旧内容')
        for _ in range(20):
            nested = integer(45002, 7) + blob(47710, nested)
        event = self.normalize(row(body=body(nested, text('自己的内容'))))
        self.assert_partial(event)
        self.assertIs(event.raw['decoded'], False)
        self.assertNotIn('最深的旧内容', event.content)

    def test_field_and_segment_exhaustion_is_bounded_and_incomplete(self):
        for value in (body(text('开头', *[integer(45001, n) for n in range(5000)])),
                      body(*[text('一') for _ in range(1000)])):
            with self.subTest(size=len(value)):
                event = self.normalize(row(body=value))
                self.assert_partial(event)
                self.assertLessEqual(len(event.content), 20000)
                self.assertLessEqual(len(event.attachments), 30)

    def test_content_and_raw_body_are_bounded_without_a_full_claim(self):
        event = self.normalize(row(body=body(text('字' * 25000))))
        self.assert_partial(event)
        self.assertEqual(len(event.content), 20000)
        self.assertIs(event.raw['body_truncated'], True)
        self.assertLessEqual(len(base64.b64decode(event.raw['body_base64'])), 65536)
        self.assertEqual(event.raw['body_size'], len(body(text('字' * 25000))))

    def test_oversized_body_stops_decode_and_retains_bounded_evidence(self):
        event = self.normalize(row(body=body(text('a' * (2 ** 21)))))
        self.assert_partial(event)
        self.assertIs(event.raw['decoded'], False)
        self.assertIs(event.raw['body_truncated'], True)
        self.assertLessEqual(len(base64.b64decode(event.raw['body_base64'])), 65536)

    def test_scope_is_explicit_and_account_is_preserved_without_unknown_fields(self):
        value = row(secret=b'do-not-copy', login='not-selected', group_name='假的群名')
        event = self.normalize(value, historical_sample=True)
        serialized = json.loads(event.model_dump_json())
        self.assertEqual(serialized['raw']['account_id'], '30001')
        self.assertEqual(serialized['raw']['native_message_id'], '1234567890123456789')
        self.assertEqual(serialized['raw']['sequence'], 42)
        self.assertEqual(serialized['raw']['sender_id'], '20001')
        self.assertEqual(serialized['raw']['msg_type'], 2)
        self.assertIs(serialized['raw']['historical_sample'], True)
        self.assertNotIn('secret', serialized['raw'])
        self.assertNotIn('login', serialized['raw'])
        self.assertEqual(event.source_name, '虚构班群')
        with self.assertRaises(ValueError):
            self.normalize(row(group_id='99999'))

    def test_invalid_bound_identity_and_native_ids_are_rejected(self):
        for field, values in [('group_id', ['', '010001', True, 0, None]),
                              ('message_id', ['', '01', '1:2', True, 0, 2 ** 65]),
                              ('sequence', [-1, True, '42', 2 ** 65]),
                              ('reply_to_id', ['', 'nt:12', True, 0])]:
            for value in values:
                with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                    self.normalize(row(**{field: value}))
        for account in ('', '030001', 'not-a-qq-account', True):
            with self.subTest(account=account), self.assertRaises(ValueError):
                normalize_qq_database(row(), {'10001': '班群'}, account)

    def test_unknown_timestamp_is_not_invented_from_inner_timestamp(self):
        for timestamp in (None, 0, -1, True, float('inf'), '1792404000', 10 ** 30):
            with self.subTest(timestamp=timestamp):
                event = self.normalize(row(timestamp=timestamp,
                                           body=body(text('正文', integer(49155, 1792404000)))))
                self.assertIsNone(event.original_timestamp)

    def test_model_display_limits_are_applied(self):
        event = normalize_qq_database(row(sender_name='名' * 200), {'10001': '群' * 200}, '30001')
        self.assertEqual(len(event.source_name), 120)
        self.assertEqual(len(event.sender), 120)
        self.assertEqual(self.normalize(row(sender_name='', sender_id=0)).sender, '未知发送人')

    def test_non_boolean_history_and_non_byte_body_are_rejected(self):
        with self.assertRaises(ValueError):
            self.normalize(historical_sample='false')
        with self.assertRaises(ValueError):
            self.normalize(row(body='not protobuf bytes'))


if __name__ == '__main__':
    unittest.main()
