"""Fictional card evidence upgrades; no client or external services are used."""
import json
from datetime import datetime, timedelta
from pathlib import Path
import tempfile
import unittest

from xunhub.adapters.wechat_db import normalize_wechat_db
from xunhub.service import HubService
from xunhub.store import Store


NOW = datetime.fromisoformat('2030-01-02T10:00:00+08:00')


def card(*, trusted=True, historical=False, same_visible=False, server_id=90001, chat='fictional@chatroom'):
    xml = '<msg><appmsg><title>课堂打卡</title><des>请在微信核对</des><type>33</type></appmsg></msg>'
    row = dict(shard='message_0.db', local_id=1, server_id=server_id, sort_seq=1,
               create_time=NOW.timestamp(), local_type=49, content=xml,
               decoded=trusted or same_visible)
    result = normalize_wechat_db(row, 'fictional-account', chat, '虚构班群', historical=historical)
    result.observed_at = NOW
    if not trusted and same_visible:
        # An earlier decoder retained readable text without attesting its
        # origin. Only metadata changes when that evidence becomes verified.
        result.raw = {**result.raw, 'decoded': False, 'card_text_parsed': False}
    return result


class WechatCardEnrichmentTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = Store(Path(self.temp.name) / 'fiction.sqlite3')
        self.hub = HubService(self.store)

    def saved(self, message_id):
        return json.loads(self.store.get_message(message_id)['event_json'])

    def test_placeholder_upgrades_to_trusted_card_and_repeat_is_idempotent(self):
        first = self.hub.ingest(card(trusted=False))
        self.assertEqual(self.store.get_item(first['item_id'])['priority'], 'digest')
        second = self.hub.ingest(card())
        self.assertFalse(second['duplicate'])
        self.assertEqual(second['message_id'], first['message_id'])
        self.assertEqual(second['item_id'], first['item_id'])
        saved = self.saved(first['message_id'])
        self.assertTrue(saved['raw']['decoded'])
        self.assertTrue(saved['raw']['card_text_parsed'])
        self.assertEqual(saved['content'], '课堂打卡\n请在微信核对')
        self.assertEqual(self.store.get_item(first['item_id'])['priority'], 'immediate')
        again = card()
        again.observed_at += timedelta(minutes=1)
        self.assertTrue(self.hub.ingest(again)['duplicate'])
        self.assertEqual(self.store.message_count(), 1)
        self.assertEqual(len(self.store.list_items()), 1)
        self.assertEqual(len(self.store.eligible_reminders(NOW)), 1)
        with self.store.connection() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM observations').fetchone()[0], 2)

    def test_same_visible_text_qualification_upgrade_queues_one_reminder_for_new_item(self):
        first = self.hub.ingest(card(trusted=False, same_visible=True))
        self.assertEqual(self.store.list_reminders(), [])
        second = self.hub.ingest(card())
        self.assertFalse(second['duplicate'])
        self.assertEqual(self.store.get_item(first['item_id'])['status'], 'new')
        self.assertEqual(self.store.get_item(first['item_id'])['priority'], 'immediate')
        self.assertEqual(len(self.store.list_reminders()), 1)
        self.hub.ingest(card())
        self.assertEqual(len(self.store.list_reminders()), 1)

    def test_already_retained_observation_does_not_block_primary_evidence_upgrade(self):
        first = self.hub.ingest(card(trusted=False))
        recovered = card()
        # Older versions retained equal-rank observations without promoting
        # their verified card evidence. A replay must repair that primary row.
        with self.store.connection() as db:
            db.execute('INSERT INTO observations VALUES(?,?,?,?)',
                       ('retained-card', first['message_id'], recovered.model_dump_json(), NOW.isoformat()))
        self.assertFalse(self.hub.ingest(recovered)['duplicate'])
        self.assertTrue(self.saved(first['message_id'])['raw']['card_text_parsed'])
        self.assertEqual(self.store.get_item(first['item_id'])['priority'], 'immediate')
        self.assertEqual(len(self.store.list_reminders()), 1)
        self.assertTrue(self.hub.ingest(card())['duplicate'])

    def test_untrusted_to_untrusted_does_not_replace_primary_evidence(self):
        first = self.hub.ingest(card(trusted=False))
        second = card(trusted=False, same_visible=True)
        second.raw['decoded'] = True
        second.raw['card_text_parsed'] = False
        self.assertTrue(self.hub.ingest(second)['duplicate'])
        self.assertFalse(self.saved(first['message_id'])['raw']['decoded'])
        self.assertEqual(self.store.get_item(first['item_id'])['priority'], 'digest')
        self.assertEqual(self.store.list_reminders(), [])

    def test_equal_rank_other_sources_and_already_trusted_cards_keep_existing_policy(self):
        for number, (method, platform) in enumerate([('onebot', 'qq'), ('manual', 'manual')], 1):
            with self.subTest(method=method):
                first = card(trusted=False, same_visible=True, server_id=70000 + number)
                first.capture_method, first.platform, first.source_id = method, platform, method + ':fictional'
                previous = self.hub.ingest(first)
                second = first.model_copy(deep=True)
                second.content = '通知：另一条正文'
                second.raw.update(decoded=True, card_text_parsed=True)
                self.assertTrue(self.hub.ingest(second)['duplicate'])
                self.assertEqual(self.saved(previous['message_id'])['content'], first.content)
        previous = self.hub.ingest(card())
        updated = card()
        updated.content = '更正：后来的卡片正文'
        self.assertTrue(self.hub.ingest(updated)['duplicate'])
        self.assertEqual(self.saved(previous['message_id'])['content'], '课堂打卡\n请在微信核对')

    def test_historical_reparse_preserves_history_for_storage_and_analysis(self):
        first = self.hub.ingest(card(trusted=False, historical=True))
        recovered = card(historical=False)
        self.assertFalse(self.hub.ingest(recovered)['duplicate'])
        saved = self.saved(first['message_id'])
        self.assertTrue(saved['raw']['historical_sample'])
        self.assertTrue(saved['raw']['decoded'])
        self.assertEqual(self.store.get_item(first['item_id'])['priority'], 'digest')
        self.assertEqual(self.store.list_reminders(), [])
        self.assertEqual(self.store.eligible_reminders(NOW), [])
        self.assertTrue(self.hub.ingest(card(historical=False))['duplicate'])
        self.assertTrue(self.saved(first['message_id'])['raw']['historical_sample'])

    def test_same_visible_qualification_preserves_handled_and_snoozed_states(self):
        for number, state in enumerate(('done', 'acknowledged', 'dismissed', 'snoozed'), 1):
            with self.subTest(state=state):
                first = self.hub.ingest(card(trusted=False, same_visible=True, server_id=number))
                original = self.hub.set_state(first['item_id'], state, minutes=45)
                reminders = [(row['id'], row['due_at']) for row in self.store.list_reminders()]
                second = self.hub.ingest(card(server_id=number))
                self.assertFalse(second['duplicate'])
                item = self.store.get_item(first['item_id'])
                self.assertEqual(item['status'], state)
                self.assertEqual(item['snoozed_until'], original['snoozed_until'])
                self.assertEqual(item['priority'], 'immediate')
                self.assertEqual([(row['id'], row['due_at']) for row in self.store.list_reminders()], reminders)

    def test_same_external_id_in_another_scope_does_not_merge_or_inherit_history(self):
        first = self.hub.ingest(card(trusted=False, historical=True))
        second = self.hub.ingest(card(chat='other-fictional@chatroom'))
        self.assertFalse(second['duplicate'])
        self.assertNotEqual(first['message_id'], second['message_id'])
        self.assertFalse(self.saved(second['message_id'])['raw']['historical_sample'])
        self.assertEqual(self.store.message_count(), 2)


if __name__ == '__main__':
    unittest.main()
