import json
from datetime import datetime, timedelta, timezone

from .analysis import analyze
from .models import IncomingEvent


class HubService:
    def __init__(self, store, analyzer=analyze):
        self.store = store
        self.analyzer = analyzer

    def ingest(self, event, *, monitor=None):
        if monitor is None:
            message_id, duplicate = self.store.save_event(event)
        else:
            message_id, duplicate = self.store.save_event(event, monitor=monitor)
            if message_id is None:
                return dict(message_id=None, duplicate=True, item_id=None, processing_status=None,
                            ignored=True, monitor_changed=duplicate == 'monitor_changed')
        if not duplicate:
            self._process(message_id, event)
        message = self.store.get_message(message_id)
        return dict(message_id=message_id, duplicate=duplicate,
                    item_id=self.store.item_for_message(message_id),
                    processing_status=message['processing_status'])

    def _process(self, message_id, event):
        try:
            candidate = self.analyzer(event)
            self.store.finish_analysis(message_id, candidate)
        except Exception as error:
            # Do not log private message content or arbitrary upstream errors.
            self.store.fail_analysis(message_id, type(error).__name__)

    def retry_failed(self):
        count = 0
        after_id = ''
        while rows := self.store.pending_messages(after_id):
            for row in rows:
                self._process(row['id'], IncomingEvent.model_validate_json(row['event_json']))
                if self.store.get_message(row['id'])['processing_status'] == 'done':
                    count += 1
            after_id = rows[-1]['id']
        return count

    def set_state(self, item_id, state, minutes=30):
        if state not in ('new', 'acknowledged', 'done', 'dismissed', 'snoozed'):
            raise ValueError('未知处理状态')
        if not 1 <= minutes <= 1440:
            raise ValueError('稍后提醒应在1至1440分钟之间')
        until = (datetime.now(timezone.utc) + timedelta(minutes=minutes)).isoformat() if state == 'snoozed' else None
        self.store.set_state(item_id, state, until)
        return self.store.get_item(item_id)
