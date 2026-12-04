"""Local-only HTTP endpoints for the runtime model settings."""
from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from .local_model_transport import LocalModelTransportError

from .model_settings import ModelController, ModelSettingsStore, SettingsError, resolve
from .local_model_transport import LocalModelTransport


def create_model_controller(store, settings, digest, worker):
    """Build the controller from file defaults plus any stored overrides."""
    base = settings.local_digest
    settings_store = ModelSettingsStore(store)

    def build_transport():
        current = resolve(base, settings_store.load())
        if base.server_file:
            from .local_digest_runtime import ManagedDigestTransport
            return ManagedDigestTransport(base.server_file, base.model_file, base.model,
                                          threads=current['threads'],
                                          idle_seconds=current['idle_seconds'])
        return LocalModelTransport(base.endpoint, base.model, timeout_seconds=35)

    def build_urgent(mode):
        from .local_urgent import LocalUrgent
        return LocalUrgent(digest, mode)

    worker.close_model = None  # the controller owns transport lifecycle from now on
    return ModelController(digest, worker, base, settings_store,
                           transport_factory=build_transport, urgent_factory=build_urgent,
                           configured=bool((base.server_file and base.model_file)
                                           or getattr(base, 'endpoint', '')))


def create_model_router(controller):
    router = APIRouter()

    def _json(request):
        if request.headers.get('content-type', '').split(';', 1)[0].strip().lower() != 'application/json':
            raise HTTPException(415, '请使用 JSON 提交模型设置')

    def _failure(error):
        code = getattr(error, 'code', 'invalid_changes')
        status = 409 if code in ('not_configured', 'model_unavailable', 'cleanup_unknown') else 422
        raise HTTPException(status, {'code': code, 'field': getattr(error, 'field', None)}) from None

    def _body(state):
        from .model_settings import KEYS
        settings = {key: state[key] for key in KEYS}
        return {'settings': settings, 'state': state}

    @router.get('/api/model/settings')
    def read_settings():
        state = controller.state()
        return _body(state)

    @router.put('/api/model/settings')
    async def write_settings(request: Request):
        _json(request)
        try:
            changes = await request.json()
        except (ValueError, UnicodeDecodeError):
            raise HTTPException(422, {'code': 'invalid_changes'}) from None
        if not isinstance(changes, dict):
            raise HTTPException(422, {'code': 'invalid_changes'})
        try:
            state = await run_in_threadpool(controller.apply, changes)
        except (SettingsError, LocalModelTransportError) as error:
            _failure(error)
        return _body(state)

    @router.post('/api/model/settings/preset')
    async def apply_preset(request: Request):
        _json(request)
        try:
            body = await request.json()
            name = body['name']
        except (ValueError, KeyError, TypeError, UnicodeDecodeError):
            raise HTTPException(422, {'code': 'invalid_changes'}) from None
        try:
            state = await run_in_threadpool(controller.apply_preset, name)
        except (SettingsError, LocalModelTransportError) as error:
            _failure(error)
        return _body(state)

    @router.post('/api/model/settings/reset')
    async def reset_settings(request: Request):
        _json(request)
        try:
            body = await request.json()
            keys = body['keys']
        except (ValueError, KeyError, TypeError, UnicodeDecodeError):
            raise HTTPException(422, {'code': 'invalid_changes'}) from None
        if not isinstance(keys, list) or not keys or not all(isinstance(key, str) for key in keys):
            raise HTTPException(422, {'code': 'invalid_changes'})
        try:
            state = await run_in_threadpool(controller.reset, keys)
        except (SettingsError, LocalModelTransportError) as error:
            _failure(error)
        return _body(state)

    return router
