"""HTTP routes for image evidence and on-demand OCR."""
from fastapi import APIRouter, HTTPException, Path
from fastapi.responses import JSONResponse, Response

from .media_ocr import ImageOcr
from .media_service import MediaService, default_evidence_root, default_media_tmp_root, sweep_media_roots
from .media_worker import MediaOcrWorker


def create_media_router(service):
    """Media endpoints; only message id + attachment index are accepted."""
    router = APIRouter()

    def _require(message_id, index=None):
        if not service.exists(message_id):
            raise HTTPException(status_code=404, detail='message_not_found')
        if index is not None and not service.has_ref(message_id, index):
            raise HTTPException(status_code=404, detail='media_not_found')

    @router.get('/api/messages/{message_id}/media')
    def list_media(message_id: str):
        _require(message_id)
        return {'media': service.media_list(message_id)}

    @router.get('/api/messages/{message_id}/media/{index}')
    def media_bytes(message_id: str, index: int = Path(ge=0, le=99)):
        _require(message_id, index)
        result = service.read(message_id, index)
        if result.status == 'ready' and result.data is not None:
            return Response(content=result.data,
                            media_type=result.content_type or 'application/octet-stream')
        return JSONResponse({'status': result.status, 'tier': result.tier}, status_code=409)

    @router.get('/api/messages/{message_id}/media/{index}/ocr')
    def ocr_result(message_id: str, index: int = Path(ge=0, le=99)):
        _require(message_id, index)
        return service.ocr_result(message_id, index)

    @router.post('/api/messages/{message_id}/media/{index}/ocr')
    def ocr_run(message_id: str, index: int = Path(ge=0, le=99)):
        _require(message_id, index)
        return service.run_ocr(message_id, index, manual=True)

    return router


def create_media_feature(store, settings, data_dir):
    """Build the media service, its router and the background OCR worker."""
    evidence = default_evidence_root()
    sweep_media_roots(evidence, default_media_tmp_root())
    service = MediaService(store, settings, ocr=ImageOcr(evidence), evidence_root=evidence)
    enabled = bool(settings.media.enabled and settings.media.auto_ocr)
    worker = MediaOcrWorker(service, interval=settings.media.interval_seconds, enabled=enabled)
    return create_media_router(service), worker
