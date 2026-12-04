"""Fictional decoded rows only; this module never opens WeChat databases."""
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from xunhub.adapters.wechat_db import normalize_wechat_db
from xunhub.service import HubService
from xunhub.store import Store


def row(**changes):
    value = dict(shard='message_0.db', local_id=7, server_id=1234567890123456789,
                 sort_seq=42, create_time=1792404000, local_type=1,
                 content='通知：请今晚签到', sender='虚构老师')
    value.update(changes)
    return value


class WechatDBTests(unittest.TestCase):
    def normalize(self, value=None, account='fiction-account', chat='fiction-group',
                  name='虚构班群', historical=True):
        return normalize_wechat_db(row() if value is None else value,
                                   account, chat, name, historical=historical)

    def test_text_preserves_original_timestamp_and_is_historical_by_default(self):
        event = self.normalize()
        self.assertEqual(event.platform, 'wechat')
        self.assertEqual(event.capture_method, 'wechat_db')
        self.assertEqual(event.content, '通知：请今晚签到')
        self.assertEqual(event.original_timestamp,
                         datetime(2026, 10, 19, 10, 0, tzinfo=timezone.utc))
        self.assertEqual(event.completeness, 'full')
        self.assertEqual(event.attachments, [])
        self.assertIs(event.raw['historical_sample'], True)

    def test_historical_signin_cannot_create_an_immediate_reminder(self):
        with tempfile.TemporaryDirectory() as directory:
            store = Store(Path(directory) / 'fiction.sqlite3')
            HubService(store).ingest(self.normalize())
            self.assertEqual(store.list_items()[0]['priority'], 'digest')
            self.assertEqual(store.eligible_reminders(), [])

    def test_sticker_metadata_is_retained_without_becoming_an_action_candidate(self):
        for kind in (47, 11000):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as directory:
                store = Store(Path(directory) / 'fiction.sqlite3')
                value = self.normalize(row(local_type=kind, content='<emoji title="签到表情"/>'))
                HubService(store).ingest(value)
                self.assertEqual(store.message_count(), 1)
                self.assertEqual(store.list_items(), [])

    def test_server_id_is_stable_across_shards_and_numeric_representation(self):
        first = self.normalize()
        second = self.normalize(row(shard='message_9.db', local_id=2,
                                    server_id='1234567890123456789'))
        self.assertEqual(first.message_id, second.message_id)
        self.assertNotEqual(first.message_id, self.normalize(account='other-account').message_id)

    def test_signed_nonzero_server_id_is_retained_as_platform_identity(self):
        first = self.normalize(row(server_id=-1234567890123456789))
        second = self.normalize(row(server_id='-1234567890123456789', shard='message_2.db'))
        self.assertEqual(first.message_id, second.message_id)
        self.assertIn('-1234567890123456789', first.message_id)
        self.assertIs(first.raw['local_id_fallback'], False)
        self.assertEqual(first.raw['server_id'], '-1234567890123456789')

    def test_source_is_scoped_to_account_and_chat_independently_of_display_name(self):
        first = self.normalize()
        renamed = self.normalize(name='改名后的班群')
        self.assertEqual(first.source_id, renamed.source_id)
        self.assertNotEqual(first.source_id, self.normalize(chat='other-group').source_id)
        self.assertNotEqual(first.source_id, self.normalize(account='other-account').source_id)
        self.assertNotIn('fiction-account', first.source_id)
        self.assertNotIn('fiction-group', first.source_id)

    def test_zero_or_missing_server_id_uses_account_shard_and_local_id(self):
        first = self.normalize(row(server_id=0))
        without_server = row()
        without_server.pop('server_id')
        self.assertEqual(first.message_id, self.normalize(without_server).message_id)
        self.assertEqual(first.message_id, self.normalize(row(server_id='0')).message_id)
        self.assertIs(first.raw['local_id_fallback'], True)
        self.assertNotEqual(first.message_id, self.normalize(row(server_id=0, shard='message_1.db')).message_id)
        self.assertNotEqual(first.message_id, self.normalize(row(server_id=0, local_id=8)).message_id)
        self.assertNotEqual(first.message_id, self.normalize(row(server_id=0), account='other-account').message_id)

    def test_low_32_bits_identify_text_without_misclassifying_subtype_bits(self):
        event = self.normalize(row(local_type=(12 << 32) | 1))
        self.assertEqual(event.completeness, 'full')
        self.assertEqual(event.attachments, [])
        self.assertEqual(event.raw['local_type'], (12 << 32) | 1)

    def test_media_is_a_partial_card_even_when_a_body_is_present(self):
        for kind, expected in [(3, 'image'), (34, 'audio'), (43, 'video'), (49, 'other'), (999, 'other')]:
            with self.subTest(kind=kind):
                event = self.normalize(row(local_type=kind, content='<fictional-card/>'))
                self.assertEqual(event.completeness, 'partial')
                self.assertEqual(event.attachments[0].kind, expected)
                self.assertEqual(event.attachments[0].status, 'card_only')
                if kind == 49:
                    self.assertIn('未解析', event.content)
                    self.assertEqual(event.raw['card_xml'], '<fictional-card/>')
                else:
                    self.assertEqual(event.content, '<fictional-card/>')

    def test_decoded_mini_program_exposes_visible_fields_and_keeps_original_evidence(self):
        xml = ('wxid_fictional:\n<msg><appmsg><title>课堂打卡</title><des>请在微信核对</des>'
               '<type>33</type><url>https://fiction.invalid/秘密签到</url></appmsg></msg>')
        event = self.normalize(row(local_type=49, content=xml, decoded=True), historical=False)
        self.assertEqual(event.content, '课堂打卡\n请在微信核对')
        self.assertEqual(event.completeness, 'partial')
        self.assertEqual(event.raw['card_xml'], xml)
        self.assertEqual(event.raw['card_type'], '33')
        self.assertIs(event.raw['card_text_parsed'], True)
        self.assertIs(event.raw['decoded'], True)
        self.assertNotIn('秘密', event.content)

    def test_reply_never_exposes_referenced_requirement_as_own_text(self):
        xml = ('<msg><appmsg><title>收到</title><type>57</type>'
               '<refermsg><content>今晚签到</content></refermsg></appmsg></msg>')
        event = self.normalize(row(local_type=49, content=xml, decoded=True))
        self.assertEqual(event.content, '收到')
        self.assertIs(event.raw['card_text_parsed'], False)
        self.assertEqual(event.raw['card_xml'], xml)

    def test_failed_decode_cannot_be_complete_or_enable_card_parsing(self):
        event = self.normalize(row(content='未解码摘要', decoded=False))
        self.assertEqual(event.completeness, 'partial')
        self.assertIs(event.raw['decoded'], False)
        xml = '<msg><appmsg><title>签到</title><type>33</type></appmsg></msg>'
        event = self.normalize(row(local_type=49, content=xml, decoded=False))
        self.assertIs(event.raw['card_text_parsed'], False)
        self.assertIn('未解析', event.content)

    def test_empty_text_is_not_claimed_complete(self):
        event = self.normalize(row(content='  '))
        self.assertEqual(event.completeness, 'partial')

    def test_missing_sender_defaults_without_inventing_an_identity(self):
        value = row()
        value.pop('sender')
        self.assertEqual(self.normalize(value).sender, '未知发送人')

    def test_platform_actor_is_account_scoped_and_never_derived_from_message_text(self):
        username = 'wxid_fictional_actor'
        first = self.normalize(row(platform_actor_username=username))
        second = self.normalize(row(platform_actor_username=username, real_sender_id=99,
                                    shard='message_9.db', local_id=18))
        separate = self.normalize(row(platform_actor_username=username), account='other-account')
        actor = first.raw.get('platform_actor_id', '')
        self.assertRegex(actor, r'^wechat-actor:[0-9a-f]{32}$')
        self.assertEqual(actor, second.raw.get('platform_actor_id'))
        self.assertNotEqual(actor, separate.raw.get('platform_actor_id'))
        self.assertNotIn(username, json.dumps(first.raw))
        for value in (None, '0', 7, username + '\n', 'fiction@chatroom', '昵称'):
            with self.subTest(value=value):
                event = self.normalize(row(platform_actor_username=value, real_sender_id=7,
                                           sender=username, content=username + ':通知'))
                self.assertNotIn('platform_actor_id', event.raw)
                self.assertEqual(event.content, username + ':通知')

    def test_raw_metadata_is_serializable_and_excludes_unknown_binary_fields(self):
        event = self.normalize(row(compress_content=b'not-decoded', unknown_secret=b'omit-me'))
        saved = json.loads(event.model_dump_json())
        self.assertEqual(saved['raw']['shard'], 'message_0.db')
        self.assertEqual(saved['raw']['local_id'], 7)
        self.assertEqual(saved['raw']['sort_seq'], 42)
        self.assertNotIn('compress_content', saved['raw'])
        self.assertNotIn('unknown_secret', saved['raw'])

    def test_false_historical_flag_requires_an_explicit_boolean(self):
        self.assertIs(self.normalize(historical=False).raw['historical_sample'], False)
        with self.assertRaises(ValueError):
            self.normalize(historical='false')

    def test_missing_required_metadata_is_rejected(self):
        for field in ('shard', 'local_id', 'sort_seq', 'create_time', 'local_type', 'content'):
            with self.subTest(field=field):
                value = row()
                value.pop(field)
                with self.assertRaises(ValueError):
                    self.normalize(value)

    def test_invalid_identity_or_display_name_is_rejected(self):
        for field in ('account', 'chat', 'name'):
            for invalid in ('', '   ', None, 7, b'bytes'):
                with self.subTest(field=field, invalid=invalid):
                    with self.assertRaises(ValueError):
                        self.normalize(**{field: invalid})

    def test_invalid_fields_are_rejected_instead_of_coerced(self):
        bad = [('shard', '../message_0.db'), ('shard', r'C:\private\message_0.db'),
               ('shard', ''), ('shard', b'message_0.db'), ('shard', 'message\n0.db'),
               ('local_id', 0), ('local_id', True), ('local_id', '7'),
               ('server_id', 'not-an-id'), ('server_id', True),
               ('sort_seq', -1), ('sort_seq', '42'), ('sort_seq', True),
               ('create_time', None), ('create_time', '1792404000'),
               ('create_time', True), ('create_time', float('nan')),
               ('create_time', float('inf')), ('create_time', 1e30), ('create_time', 10 ** 400),
               ('local_type', '1'), ('local_type', True), ('local_type', -1),
               ('content', b'not-decoded'), ('content', None), ('sender', 42)]
        for field, invalid in bad:
            with self.subTest(field=field, invalid=invalid):
                with self.assertRaises(ValueError):
                    self.normalize(row(**{field: invalid}))

    def test_non_dictionary_row_is_rejected(self):
        with self.assertRaises(ValueError):
            self.normalize([])


if __name__ == '__main__':
    unittest.main()
