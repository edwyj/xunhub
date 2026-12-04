from datetime import date
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field
import psutil

from . import digest_feedback
from .digest_policy import AttachmentPolicy
from .local_digest import LocalDigest
from .local_digest_worker import DigestWorker
from .local_model_transport import LocalModelTransport
from .local_urgent import LocalUrgent
from .notice_validity import CHINA


class DigestPreference(BaseModel):
    model_config = ConfigDict(extra='forbid')
    source_id: str = Field(min_length=1, max_length=200)
    role: str = Field(max_length=80)
    topics: str = Field(max_length=180)
    attachment_policy: AttachmentPolicy | None = None


class EntryFeedback(BaseModel):
    model_config = ConfigDict(extra='forbid')
    day: date
    feedback_key: str = Field(min_length=1, max_length=128)
    vote: Literal['useful', 'irrelevant'] | None


class MemoryStateUpdate(BaseModel):
    model_config = ConfigDict(extra='forbid')
    state: Literal['done', 'dismissed', 'active']


def _require_json(request):
    if request.headers.get('content-type', '').split(';', 1)[0].strip().lower() != 'application/json':
        raise HTTPException(415, '请使用 JSON 提交。')


def _on_battery():
    try:
        battery = psutil.sensors_battery()
    except (OSError, psutil.Error, NotImplementedError):
        return False
    return battery is not None and battery.power_plugged is False


def create_local_digest_feature(store, accounts, settings, *, include_media_text=True):
    transport, close_model = None, None
    if settings.enabled and settings.server_file:
        from .local_digest_runtime import ManagedDigestTransport
        transport = ManagedDigestTransport(settings.server_file, settings.model_file, settings.model,
            threads=settings.threads, idle_seconds=settings.idle_seconds)
        close_model = transport.close
    elif settings.enabled:
        transport = LocalModelTransport(settings.endpoint, settings.model, timeout_seconds=35)
    digest = LocalDigest(store, accounts, transport=transport, model=settings.model,
                         include_media_text=include_media_text)
    urgent = LocalUrgent(digest, settings.urgent_mode) if transport is not None and settings.urgent_mode != 'off' else None
    worker = DigestWorker(digest, enabled=settings.enabled, hour=settings.hour, close_model=close_model,
                          urgent=urgent, on_battery=_on_battery,
                          refresh_hours=settings.refresh_hours,
                          battery_policy=settings.battery_policy)
    return create_local_digest_router(digest, worker), worker, digest, close_model


def create_local_digest_router(digest, worker):
    router = APIRouter()

    @router.get('/digest')
    def page():
        return FileResponse(Path(__file__).parent / 'web' / 'digest.html', media_type='text/html')

    @router.get('/api/digest')
    def overview(day: date | None = None):
        if day is not None and day > digest.clock().astimezone(CHINA).date():
            raise HTTPException(422, '请选择今天或更早的日期。')
        value = digest.view(day.isoformat() if day else None)
        status = worker.status(value['day'])
        if status and not (status == 'battery_wait' and value['status'] == 'ready'):
            value['status'] = status
        return value

    @router.get('/api/digest/urgent')
    def urgent_status():
        return worker.urgent.status() if worker.urgent is not None else {'mode': 'off', 'decisions': {}}

    @router.post('/api/digest/refresh', status_code=202)
    def refresh(day: date | None = None):
        today = digest.clock().astimezone(CHINA).date()
        if day is not None and day > today:
            raise HTTPException(422, '请选择今天或更早的日期。')
        if not worker.request((day or today).isoformat()):
            raise HTTPException(409, '当前无法开始整理，请查看本地模型状态或稍后再试。')
        return {'queued': True}

    @router.put('/api/digest/preferences')
    def set_preferences(data: DigestPreference, request: Request):
        _require_json(request)
        if not digest.preferences(data.source_id, data.role, data.topics, attachment_policy=data.attachment_policy):
            raise HTTPException(409, '当前未关注该会话，请刷新列表。')
        worker.request(digest.clock().astimezone(CHINA).date().isoformat(), manual=False)
        return {'saved': True}

    @router.put('/api/digest/feedback')
    def save_feedback(data: EntryFeedback, request: Request):
        _require_json(request)
        if data.day > digest.clock().astimezone(CHINA).date():
            raise HTTPException(422, '请选择今天或更早的日期。')
        try:
            digest_feedback.set_feedback(digest, data.day.isoformat(), data.feedback_key, data.vote)
        except ValueError:
            raise HTTPException(409, '这条摘要已更新，请刷新后重新标记。') from None
        return {'saved': True}

    @router.get('/api/digest/preference-suggestions')
    def preference_suggestions():
        return {'suggestions': digest_feedback.suggestions(digest)}

    @router.post('/api/digest/preference-suggestions/{suggestion_id}/{action}')
    def review_suggestion(suggestion_id: str, action: Literal['apply', 'dismiss', 'undo'], request: Request):
        _require_json(request)
        try:
            digest_feedback.decide(digest, suggestion_id, action)
        except ValueError:
            raise HTTPException(409, '这项建议已更新，请刷新后查看。') from None
        return {'saved': True}

    @router.post('/api/digest/memory/{memory_key}/state')
    def update_memory_state(memory_key: str, data: MemoryStateUpdate, request: Request):
        _require_json(request)
        if not 4 <= len(memory_key) <= 80:
            raise HTTPException(422, '事项标识无效。')
        return digest.set_memory_state(memory_key, data.state)

    return router
