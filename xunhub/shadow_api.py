"""Isolated fictional shadow runs. Never consumes the real message database."""
import hashlib
import json
from pathlib import Path
import re
import threading

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse
from starlette.concurrency import run_in_threadpool

from .shadow_fixtures import queue_cases, scripted_analyzer
from .shadow_store import ShadowStore
from .shadow_worker import ShadowWorker


class ShadowController:
    def __init__(self, data_dir, enabled=False):
        self.enabled = enabled
        self.path = Path(data_dir) / 'shadow.sqlite3'
        self._store = None
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread = None
        self.unavailable = False

    def store(self):
        if not self.enabled:
            raise RuntimeError('shadow disabled')
        if self.unavailable:
            raise RuntimeError('shadow unavailable')
        with self._lock:
            if self._store is None:
                self._store = ShadowStore(self.path)
            return self._store

    def start(self):
        if not self.enabled:
            return
        self.unavailable = False
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name='xunhub-shadow', daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        self._wake.set()
        if self._thread:
            # Finish the local scripted job and close its database before shutdown returns.
            self._thread.join()

    def wake(self):
        self._wake.set()

    def _run(self):
        while not self._stop.is_set():
            try:
                store = self.store()
                run_id = store.next_run(provider='scripted')
                if run_id and ShadowWorker(store, scripted_analyzer, run_id).run_once():
                    continue
            except Exception:
                # Errors belong to this optional subsystem; never log raw input,
                # credentials, exception bodies or take the inbox down with it.
                pass
            self._wake.wait(.5)
            self._wake.clear()


def _run_id(value):
    if not re.fullmatch('[a-f0-9]{32}', value):
        raise HTTPException(404, '未找到这次影子试用')
    return value


def _available(operation):
    try:
        return operation()
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(503, '影子分析暂时不可用，正式收件箱仍可使用') from None


def _public_run(run):
    if run is None:
        raise HTTPException(404, '未找到这次影子试用')
    # A stable projection revision: GET/reload never enqueues or regenerates it.
    state = [(job['id'], job['result']) for job in run['jobs'] if job['result'] is not None]
    version = hashlib.sha256(json.dumps(state, sort_keys=True, ensure_ascii=False,
        separators=(',', ':')).encode('utf-8')).hexdigest()[:16]
    return {**run, 'summary_version': version, 'shadow': True,
            'fictional_only': True, 'real_model_configured': False}


def _ensure_enabled(controller):
    if not controller.enabled:
        raise HTTPException(404, {'code': 'shadow_disabled',
            'message': '影子试用默认关闭，如需试用请在配置中将shadow.enabled设为true'})


def create_shadow_router(data_dir, enabled=False):
    controller = ShadowController(data_dir, enabled)
    router = APIRouter()

    @router.get('/shadow', include_in_schema=False)
    def page():
        return FileResponse(Path(__file__).parent / 'web' / 'shadow.html')

    @router.get('/api/shadow/runs')
    def runs():
        _ensure_enabled(controller)
        return _available(lambda: {'shadow': True, 'fictional_only': True,
            'real_model_configured': False, 'runs': controller.store().list_runs()})

    @router.post('/api/shadow/runs', status_code=201)
    async def create_run(request: Request):
        _ensure_enabled(controller)
        try:
            payload = await request.json()
        except (ValueError, UnicodeError, RecursionError):
            raise HTTPException(422, '请选择已登记的虚构场景') from None
        if (type(payload) is not dict or set(payload) != {'suite'}
                or payload['suite'] != 'campus-v1'):
            raise HTTPException(422, '请选择已登记的虚构场景')
        run_id = await run_in_threadpool(_available,
            lambda: controller.store().create_run('campus-v1', 'scripted', queue_cases('campus-v1')))
        controller.wake()
        return {'run_id': run_id, 'provider': 'scripted', 'model_called': False,
                'shadow': True, 'fictional_only': True}

    @router.get('/api/shadow/runs/{run_id}')
    def run(run_id: str):
        _ensure_enabled(controller)
        _run_id(run_id)
        return _available(lambda: _public_run(controller.store().get_run(run_id)))

    @router.post('/api/shadow/runs/{run_id}/retry')
    def retry(run_id: str):
        _ensure_enabled(controller)
        _run_id(run_id)
        def retry_failed():
            store = controller.store()
            run = store.get_run(run_id)
            if run is None:
                raise HTTPException(404, '未找到这次影子试用')
            if run['provider'] != 'scripted':
                raise HTTPException(409, '本地模型试验请通过命令行明确启动')
            return store.retry_failed(run_id)
        count = _available(retry_failed)
        controller.wake()
        return {'retried': count}

    return router, controller
