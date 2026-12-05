import hashlib
import hmac
import json
import re
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, ValidationError

from . import __version__
from .adapters.onebot import normalize_onebot
from .config import ROOT, Settings
from .desktop_digest_actions import DesktopDigestActions
from .desktop_identity import desktop_instance_key
from .local_digest_api import create_local_digest_feature
from .media_api import create_media_feature
from .model_api import create_model_controller, create_model_router
from .models import IncomingEvent, MISSED_SOURCE_PREFIX
from .message_trace import message_trace
from .monitoring import MonitorConflict, MonitorRegistry
from .notice_validity import CHINA
from .service import HubService
from .store import Store
from .shadow_api import create_shadow_router
from .ui_state import UiStateStore

MAX_BODY = 256 * 1024


class LocalRequestGate:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http':
            return await self.app(scope, receive, send)
        headers = {k.decode('latin1').lower(): v.decode('latin1') for k, v in scope['headers']}
        host = headers.get('host', '')
        hostname = urlsplit('http://' + host).hostname
        error = None
        if hostname not in ('127.0.0.1', 'localhost', '::1'):
            error = JSONResponse({'detail': '仅允许本机访问'}, status_code=400)
        origin = headers.get('origin')
        if origin:
            parsed = urlsplit(origin)
            if parsed.netloc != host or parsed.scheme not in ('http', 'https'):
                error = JSONResponse({'detail': '拒绝来自其他网站的请求'}, status_code=403)
        root_navigation = (
            error is None
            and scope['method'] == 'GET'
            and scope['path'] == '/'
            and headers.get('sec-fetch-mode') == 'navigate'
            and headers.get('sec-fetch-dest') == 'document'
        )
        if headers.get('sec-fetch-site') == 'cross-site' and not root_navigation:
            error = JSONResponse({'detail': '拒绝来自其他网站的请求'}, status_code=403)
        if error:
            return await error(scope, receive, send)
        if scope['method'] in ('POST', 'PUT', 'PATCH'):
            chunks = []
            size = 0
            while True:
                message = await receive()
                if message['type'] == 'http.disconnect':
                    return
                chunk = message.get('body', b'')
                size += len(chunk)
                if size > MAX_BODY:
                    return await JSONResponse({'detail': '内容过大，请拆分导入'}, status_code=413)(scope, receive, send)
                chunks.append(chunk)
                if not message.get('more_body'):
                    break
            delivered = False

            async def replay():
                nonlocal delivered
                if not delivered:
                    delivered = True
                    return {'type': 'http.request', 'body': b''.join(chunks), 'more_body': False}
                return await receive()
            await self.app(scope, replay, send)
        else:
            await self.app(scope, receive, send)


class ManualImport(BaseModel):
    model_config = ConfigDict(extra='forbid')
    platform: Literal['wechat', 'qq', 'dingtalk', 'manual'] = 'manual'
    source_name: str = Field(min_length=1, max_length=120)
    content: str = Field(min_length=1, max_length=20000)
    sender: str = Field(default='手动导入', max_length=120)
    original_timestamp: AwareDatetime | None = None
    completeness: Literal['full', 'partial', 'notification_only', 'unknown'] = 'partial'


class MissedImport(ManualImport):
    source_name: str = Field(default='补记', max_length=120)
    missed: Literal['summary', 'reminder']
    digest_day: date


class StateInput(BaseModel):
    state: Literal['new', 'acknowledged', 'done', 'dismissed', 'snoozed']
    minutes: int = Field(default=30, ge=1, le=1440)


class InboxReadInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    read: bool = Field(strict=True)


class DesktopNotificationInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    enabled: bool


class MonitorSelectionInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    platform: Literal['qq', 'wechat']
    kind: Literal['group', 'direct']
    target_id: str = Field(min_length=1, max_length=512)
    enabled: bool = Field(strict=True)
    name: str | None = Field(default=None, min_length=1, max_length=120)
    revision: int | None = Field(default=None, ge=0, strict=True)


class OnboardingInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    status: Literal['pending', 'paused', 'skipped', 'done']
    step: int = Field(ge=0, le=5, strict=True)


class UiStateInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    sources_intro_shown: bool | None = Field(default=None, strict=True)
    onboarding: OnboardingInput | None = None


def _monitor_accounts(settings, registry):
    accounts = {}
    if settings.qq_database.enabled:
        accounts['qq'] = settings.qq_account_id
        registry.seed('qq', accounts['qq'], [('group', key, name) for key, name in settings.qq_groups.items()])
    if settings.wechat_database.enabled:
        from .wechat_reader import BindingError, load_binding
        try:
            binding = load_binding(Path(settings.wechat_database.binding_file), allow_empty=True)
        except BindingError:
            return accounts
        accounts['wechat'] = binding.account_id
        registry.seed('wechat', binding.account_id, [
            ('group' if chat.chat_id.casefold().endswith('@chatroom') else 'direct', chat.chat_id, chat.source_name)
            for chat in binding.chats
        ])
    return accounts


def create_app(data_dir=None, settings=None, *, desktop_host=False):
    settings = settings or Settings.load()
    data_path = Path(data_dir or ROOT / 'data')
    store = Store(data_path / 'xunhub.sqlite3')
    ui_state = UiStateStore(data_path)
    hub = HubService(store)
    monitor_registry = MonitorRegistry(store)
    monitor_accounts = _monitor_accounts(settings, monitor_registry)
    shadow_router, shadow = create_shadow_router(data_path, settings.shadow.enabled)
    (digest_router, digest_worker, digest, close_model) = create_local_digest_feature(
        store, monitor_accounts, settings.local_digest,
        include_media_text=settings.media.include_ocr_in_digest)
    model_controller = create_model_controller(store, settings, digest, digest_worker)
    model_router = create_model_router(model_controller)
    desktop_digest_actions = DesktopDigestActions(model_controller, digest, digest_worker)
    media_router, media_worker = create_media_feature(store, settings, data_path)

    @asynccontextmanager
    async def lifespan(_):
        hub.retry_failed()
        try:
            shadow.start()
        except Exception:
            shadow.unavailable = True
        model_controller.reconcile()
        digest_worker.start()
        media_worker.start()
        desktop_digest_actions.start()
        try:
            yield
        finally:
            desktop_digest_actions.stop()
            media_worker.stop()
            digest_worker.stop()
            model_controller.close()
            try:
                shadow.stop()
            except Exception:
                pass

    app = FastAPI(title='XunHub', version=__version__, lifespan=lifespan, docs_url=None, redoc_url=None)
    app.add_middleware(LocalRequestGate)
    app.state.store, app.state.hub = store, hub
    app.state.shadow = shadow
    app.state.desktop_digest_actions = desktop_digest_actions
    app.include_router(shadow_router)
    app.include_router(digest_router)
    app.include_router(media_router)
    app.include_router(model_router)

    @app.middleware('http')
    async def response_headers(request, call_next):
        response = await call_next(request)
        response.headers['Cache-Control'] = 'no-store'
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['Referrer-Policy'] = 'no-referrer'
        response.headers['Cross-Origin-Resource-Policy'] = 'same-origin'
        response.headers['Content-Security-Policy'] = "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
        return response

    @app.get('/api/health')
    def health():
        from .desktop_notify import get_desktop_enabled
        notifier = next((c for c in store.list_collectors() if c['id'] == 'desktop-notifier'), None)
        managed = bool(notifier and notifier['state'] in ('ready', 'unavailable') and
                       (datetime.now(timezone.utc) - datetime.fromisoformat(notifier['updated_at'])).total_seconds() <= 60)
        return {'status': 'ok', 'messages': store.message_count(), 'processing': store.processing_counts(),
                'analysis': 'rules', 'notification_scope': 'desktop_runtime' if managed else 'browser_open_only',
                'desktop_notifications': {'managed': managed, 'available': bool(managed and notifier['state'] == 'ready'),
                    'enabled': get_desktop_enabled(data_path), 'detail': notifier['detail'] if notifier else ''}}

    if desktop_host:
        instance_key = desktop_instance_key(data_path)

        @app.get('/api/desktop/identity')
        def desktop_identity():
            return {'app': 'xunhub-desktop', 'instance': instance_key}

    @app.post('/api/notifications/desktop')
    def desktop_notification_settings(data: DesktopNotificationInput):
        from .desktop_notify import set_desktop_enabled
        set_desktop_enabled(data_path, data.enabled)
        return {'enabled': data.enabled}

    @app.get('/api/inbox')
    def inbox(curated: bool = False):
        if curated:
            return store.curated_inbox(digest_worker.digest.attachment_policies())
        return {'items': store.list_items()}

    @app.post('/api/inbox/read-all')
    def read_all_inbox(request: Request):
        if request.headers.get('content-type', '').split(';', 1)[0].strip().lower() != 'application/json':
            raise HTTPException(415, '请使用 JSON 提交读状态。')
        return {'marked': store.mark_inbox_read(digest_worker.digest.attachment_policies(), read=True)}

    @app.get('/api/items/{item_id}')
    def item_detail(item_id: str, curated: bool = False):
        if curated:
            items = store.curated_inbox(digest_worker.digest.attachment_policies(), item_id=item_id)['items']
            item = items[0] if items else None
        else:
            item = store.get_item(item_id)
        if item is None:
            raise HTTPException(404, '未找到这条事项')
        return item

    @app.put('/api/items/{item_id}/read')
    def set_inbox_item_read(item_id: str, data: InboxReadInput):
        changed = store.mark_inbox_read(digest_worker.digest.attachment_policies(), read=data.read, item_id=item_id)
        if not changed:
            raise HTTPException(404, '未找到这条事项')
        return {'id': item_id, 'is_read': data.read}

    @app.get('/api/messages/recent')
    def recent_messages(limit: int = Query(default=50, ge=1, le=200)):
        return {'messages': store.recent_messages(limit)}

    @app.get('/api/messages/{message_id}/trace')
    def trace(message_id: str):
        result = message_trace(store, message_id)
        if result is None:
            raise HTTPException(404, '未找到这条消息')
        return result

    @app.get('/api/evidence/{image_id}')
    def evidence(image_id: str):
        if not re.fullmatch('[a-f0-9]{64}', image_id) or not store.has_evidence(image_id):
            raise HTTPException(404, '未找到截图证据')
        directory = (data_path / 'evidence').resolve()
        file = (directory / (image_id + '.png')).resolve()
        if file.parent != directory or not file.is_file():
            raise HTTPException(404, '未找到截图证据')
        return FileResponse(file, media_type='image/png')

    @app.get('/api/reminders')
    def reminders():
        return {'reminders': store.eligible_reminders()}

    def monitor_targets():
        return [target for platform, account in monitor_accounts.items()
                for target in monitor_registry.list(platform, account)]

    @app.get('/api/monitoring')
    def monitoring():
        return {'platforms': {platform: platform in monitor_accounts for platform in ('qq', 'wechat')},
                'targets': [dict(target.for_ui(), source_id=target.source_id) for target in monitor_targets()]}

    @app.put('/api/monitoring')
    def configure_monitoring(data: MonitorSelectionInput):
        account = monitor_accounts.get(data.platform)
        if account is None:
            raise HTTPException(409, '这个平台尚未配置本机数据库采集')
        try:
            monitor_registry.configure(data.platform, account, data.kind, data.target_id,
                                       data.enabled, name=data.name, revision=data.revision)
        except MonitorConflict as error:
            raise HTTPException(409, str(error)) from None
        except ValueError as error:
            raise HTTPException(422, str(error)) from None
        return monitoring()

    @app.get('/api/ui-state')
    def get_ui_state():
        return ui_state.load()

    @app.put('/api/ui-state')
    def put_ui_state(data: UiStateInput):
        patch = data.model_dump(exclude_none=True)
        try:
            return ui_state.update(patch)
        except ValueError:
            raise HTTPException(422, '新手引导状态无效') from None

    @app.get('/api/sources')
    def sources(status_only: bool = False):
        result = []
        targets = {target.source_id: target for target in monitor_targets() if target.enabled or not status_only}
        received, configured = {}, {}
        if not status_only:
            received = {s['id']: s for s in store.list_sources()}
            qq_method = 'qq_db' if settings.qq_database.enabled else 'onebot'
            configured = {f'qq:{key}': {'id': f'qq:{key}', 'name': name, 'platform': 'qq', 'method': qq_method}
                          for key, name in settings.qq_groups.items()}
            for name in settings.qq_group_names:
                if name not in settings.qq_groups.values():
                    actual = next((s for method in ('qq_db', 'onebot', 'qq_ui') for s in received.values()
                                   if s['platform'] == 'qq' and s['method'] == method and s['name'] == name), None)
                    key = actual['id'] if actual else 'qq-pending:' + hashlib.sha256(name.encode()).hexdigest()[:12]
                    configured[key] = dict(id=key, name=name, platform='qq', method='onebot')
            for name in settings.wechat_chats:
                actual = next((s for s in received.values() if s['platform'] == 'wechat'
                               and s['method'] == 'wechat_db' and s['name'] == name), None)
                if any(target.platform == 'wechat' and target.name == name for target in targets.values()):
                    continue
                key = actual['id'] if actual else 'wechat:' + hashlib.sha256(name.encode()).hexdigest()[:16]
                configured[key] = dict(id=key, name=name, platform='wechat',
                                       method='wechat_db' if actual else 'wechat_ui')
        for key, target in targets.items():
            if target.enabled or target.revision or key in received:
                configured[key] = dict(id=key, name=target.name, platform=target.platform,
                                       method='qq_db' if target.platform == 'qq' else 'wechat_db')
        for key, source in configured.items():
            source.update(coverage='unknown', last_received_at=None, status='not_received')
            if key in received:
                source.update(received.pop(key), status='received')
                if source['platform'] == 'qq' and settings.qq_database.enabled:
                    source['method'] = 'qq_db'
                if source.get('sample_count', 0) and not source.get('live_count', 0):
                    source['status'] = 'sample'
            result.append(source)
        preferred_names = {(s['platform'], s['name']) for s in result
                           if s['method'] in ('onebot', 'wechat_db', 'qq_db') and s['status'] in ('received', 'sample')}
        for source in received.values():
            if (source['method'] in ('qq_ui', 'wechat_ui', 'wechat_ocr')
                    and (source['platform'], source['name']) in preferred_names):
                continue
            source['status'] = 'demo' if source['method'] == 'demo' else 'manual' if source['method'] == 'manual' else 'received'
            if source.get('sample_count', 0) and not source.get('live_count', 0):
                source['status'] = 'sample'
            result.append(source)
        active_collector_states = {'starting', 'connecting', 'receiving', 'recovering', 'gap',
                                   'catching_up', 'catching_up_with_gap'}
        collectors = store.list_collectors()
        for collector in collectors:
            age = (datetime.now(timezone.utc) - datetime.fromisoformat(collector['updated_at'])).total_seconds()
            if collector['state'] in active_collector_states and age > 60:
                collector.update(state='unknown', detail=collector['detail'] + '；状态已超过一分钟未更新，当前覆盖未知')
        for source in result:
            target = targets.get(source['id'])
            if target:
                source['monitoring_enabled'] = target.enabled
                if not target.enabled:
                    source.update(collector_state='stopped', collector_detail='已取消关注，历史记录可查看')
                    continue
            backend_override = scoped = None
            key = source['platform'] + '-ui:' + hashlib.sha256(source['name'].encode()).hexdigest()[:16]
            if source['platform'] == 'qq' and settings.qq_database.enabled and source['id'] in configured:
                key = 'qq_database'
                if target:
                    scoped = f'qq_database:{target.account_id}:{target.kind}:{target.target_id}'
                    if any(c['id'] == scoped for c in collectors):
                        key = scoped
                        backend = next((c for c in collectors if c['id'] == 'qq_database'), None)
                        if backend and backend['state'] in ('recovering', 'disconnected', 'stopped'):
                            backend_override = backend
            if (source['platform'] == 'qq' and source['method'] == 'onebot'
                    and any(c['id'] == 'qq_background' for c in collectors)
                    and (source['id'] in configured or source['name'] in settings.qq_group_names)):
                key = 'qq_background'
            if (source['platform'] == 'wechat' and source['method'] == 'wechat_db'
                    and (target is not None or source['name'] in settings.wechat_chats)):
                scoped = 'wechat-background:' + source['id'].removeprefix('wechat-db:')
                key = next((backend for backend in (scoped, 'wechat_background', 'wechat_db_probe')
                            if any(c['id'] == backend for c in collectors)), key)
                backend = next((c for c in collectors if c['id'] == 'wechat_background'), None)
                # A scope heartbeat can remain fresh just after its owning
                # process exits. A definite process failure/stop wins over that
                # active snapshot; aggregate gap alone does not affect peers.
                if (key == scoped and backend
                        and backend['state'] in ('recovering', 'disconnected', 'stopped')):
                    backend_override = backend
            collector = next((c for c in collectors if c['id'] == key), None)
            if collector:
                if backend_override and collector['state'] in active_collector_states:
                    source.update(collector_state=backend_override['state'],
                        collector_detail=backend_override['detail'] + '；该会话此前状态：' + collector['detail'])
                else:
                    source.update(collector_state=collector['state'], collector_detail=collector['detail'])
            if (status_only and scoped and key != scoped
                    and source.get('collector_state') in ('receiving', 'catching_up', 'catching_up_with_gap')):
                # A platform heartbeat alone does not confirm a newly followed conversation.
                source.update(collector_state='unknown', collector_detail='此会话尚无独立接收状态')
        return {'sources': result, 'collectors': collectors,
                'receiver_enabled': bool(settings.onebot_secret) and not settings.qq_database.enabled,
                'coverage_note': '最近收到消息不代表历史完整；未配置或未收到时不声称连接成功'}

    @app.post('/api/messages', status_code=201)
    def manual(data: ManualImport):
        if not data.content.strip():
            raise HTTPException(422, '请输入消息内容')
        source = 'manual:' + data.platform + ':' + hashlib.sha256(data.source_name.strip().encode()).hexdigest()[:16]
        return hub.ingest(IncomingEvent(**data.model_dump(), source_id=source, capture_method='manual'))

    @app.post('/api/digest/missed', status_code=201)
    def report_missed(data: MissedImport):
        now = digest.clock().astimezone(CHINA)
        if data.digest_day > now.date():
            raise HTTPException(422, '请选择今天或更早的简报日期。')
        text = data.content.strip()
        if not text:
            raise HTTPException(422, '请输入消息原文。')
        original = data.original_timestamp
        if original is not None and original > now:
            raise HTTPException(422, '原消息时间不能晚于现在。')
        original = original.astimezone(timezone.utc) if original else None
        day = data.digest_day.isoformat()
        name = data.source_name.strip() or '补记'
        source = f'{MISSED_SOURCE_PREFIX}{day}:{data.platform}:' + hashlib.sha256(name.encode()).hexdigest()[:16]
        # An exact retry after an uncertain response has the same identity.
        identity = json.dumps([data.missed, text, data.sender, data.completeness,
                               original.isoformat() if original else None], ensure_ascii=False, separators=(',', ':'))
        event = IncomingEvent(platform=data.platform, source_id=source, source_name=name,
                              message_id=hashlib.sha256(identity.encode()).hexdigest(), sender=data.sender,
                              content=text, original_timestamp=original, capture_method='manual',
                              completeness=data.completeness, raw={'digest_missed': data.missed})
        return dict(hub.ingest(event), digest_day=day)

    @app.post('/api/items/{item_id}/state')
    def state(item_id: str, data: StateInput):
        try:
            return hub.set_state(item_id, data.state, data.minutes)
        except KeyError:
            raise HTTPException(404, '未找到这条事项')

    @app.post('/api/retry')
    def retry():
        return {'processed': hub.retry_failed()}

    @app.post('/ingest/onebot')
    async def onebot(request: Request):
        if settings.qq_database.enabled:
            raise HTTPException(503, '当前使用QQ本机接收，旧接收入口已停用')
        if not settings.onebot_secret:
            raise HTTPException(503, '接收入口未配置密钥')
        body = await request.body()
        signature = 'sha1=' + hmac.new(settings.onebot_secret.encode(), body, hashlib.sha1).hexdigest()
        if not hmac.compare_digest(signature, request.headers.get('x-signature', '')):
            raise HTTPException(401, '签名不正确')
        try:
            payload = json.loads(body)
            if not isinstance(payload, dict):
                raise ValueError('事件应为对象')
            event = normalize_onebot(payload, settings.qq_groups)
        except (ValueError, TypeError, ValidationError):
            raise HTTPException(422, '事件格式无效，请检查上游消息配置')
        if event is None:
            return {'ignored': True}
        return hub.ingest(event)

    @app.post('/api/demo')
    def demo():
        now = datetime.now(timezone(timedelta(hours=8)))
        due = now + timedelta(minutes=50)
        texts = [f'通知：请同学们{due:%Y年%m月%d日 %H:%M}前完成班级签到。',
                 '学校通知：本周开放志愿服务报名，要求见附件，请有意向的同学留意。',
                 '临时调课通知：明天上午的课程改到教学楼A203，请相互转告。',
                 '今天食堂的面条不错。']
        results = []
        for index, text in enumerate(texts):
            results.append(hub.ingest(IncomingEvent(platform='wechat' if index % 2 == 0 else 'qq',
                source_id=f'demo:{index % 2}', source_name='示例班级群' if index % 2 == 0 else '示例通知群',
                message_id=f'demo-{index}', sender='示例老师', content=text, original_timestamp=now,
                capture_method='demo', completeness='full',
                attachments=[dict(kind='file', name='示例要求.pdf')] if index == 1 else [])))
        return {'demo': True, 'results': results}

    web = Path(__file__).parent / 'web'
    if web.exists():
        app.mount('/static', StaticFiles(directory=web), name='static')

        @app.get('/')
        def home():
            return FileResponse(web / 'digest.html', media_type='text/html')

        @app.get('/inbox')
        def inbox_page():
            return FileResponse(web / 'index.html')

    return app
