"""이미지 생성 API 서버(FastAPI 진입점).

기동 시 프리셋 자산을 확인하고 GPU worker를 띄운다. 종료 시 worker를 정리한다.

엔드포인트(routes.py):
    POST   /api/v1/generations            생성 접수 → job_id
    GET    /api/v1/generations/{job_id}   상태·결과 조회
    DELETE /api/v1/generations/{job_id}   취소 요청
    GET    /health                        서버·모델 상태
    GET    /api/v1/system/metrics         VM 자원 지표(CPU·메모리·디스크·GPU)

설정은 JOSEON_ 환경변수로 읽는다(src/config/settings.py).

실행 (프로젝트 루트에서):
    uvicorn src.inference.generation_api:api --host 0.0.0.0 --port 8077 --workers 1

로그를 남기지 않는다(운영 요구, 2026-11-16). 앱은 로그를 쓰지 않고, uvicorn 액세스 로그도
기동 때 끈다. 거절·실패 사유는 응답의 status·reason_code와 /health로만 확인한다.
리버스 프록시를 두면 그쪽 로깅도 꺼야 한다.
"""
from __future__ import annotations

import copy
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI

from .routes import router
from ..config.settings import get_settings
from .queue import JobStore
from .security import RequestBodyLimitMiddleware
from . import input_quality
from .generator import build_generator
from .preset_registry import verify_assets
from .gpu_worker import GpuWorker

def _disable_access_log() -> None:
    """uvicorn 액세스 로그(클라이언트 주소·경로의 job_id·상태 코드)를 끈다.

    실행 옵션(--no-access-log)에 기대지 않고 여기서 꺼서, 어떻게 띄우든 요청 기록이 남지 않게 한다.
    """
    logging.getLogger("uvicorn.access").disabled = True


@asynccontextmanager
async def lifespan(app: FastAPI):
    _disable_access_log()
    settings = get_settings()

    missing = verify_assets()
    if missing:
        # 자산 누락은 런타임이 아니라 부팅에서 잡는다.
        raise RuntimeError(f"프리셋 자산이 없습니다: {', '.join(missing)}")
    detector_model = input_quality.face_detector_model_path()
    if settings.input_quality.face_detector != "haar" and not detector_model.exists():
        raise RuntimeError(f"얼굴 검출 모델이 없습니다: {detector_model}")

    store = JobStore(max_queue_size=settings.queue.max_queue_size,
                     result_ttl_sec=settings.queue.result_ttl_sec,
                     discard_after_fetch=settings.queue.discard_after_fetch)
    worker = GpuWorker(store, build_generator(settings.use_stub_generator),
                       settings)
    worker.start()

    app.state.job_store = store
    app.state.gpu_worker = worker

    try:
        yield
    finally:
        worker.stop()


def _openapi_without_auth(app: FastAPI):
    """인증을 끄고 운영할 때(JOSEON_API_KEYS 비어 있음) OpenAPI에서 X-API-Key와 401을 뺀다.

    인증 의존성은 항상 등록돼 있어 문서에는 보안 스킴·401이 남는데, 실제로는 동작하지 않아
    연동 쪽이 "명세와 다르다"고 혼동했다(이슈 #25 1번, #29). 문서는 매 요청 설정을 다시
    읽으므로 키를 넣고 재기동하면 다시 나타난다.
    """
    original = app.openapi

    def openapi():
        if get_settings().security.api_keys:
            return original()
        schema = copy.deepcopy(original())
        schema.get("components", {}).pop("securitySchemes", None)
        for path_item in schema.get("paths", {}).values():
            for operation in path_item.values():
                if not isinstance(operation, dict):
                    continue
                operation.pop("security", None)
                operation.get("responses", {}).pop("401", None)
        return schema

    return openapi


def create_app() -> FastAPI:
    app = FastAPI(
        title="조선시대의 나의 모습 — 이미지 합성 AI",
        version="0.1.0",
        description=(
            "얼굴 사진 1장 + 승인된 background_id·costume_id·style_id로 조선시대 인물 합성 이미지를 생성하는 "
            "비동기 작업 API. POST로 접수한 job_id를 GET으로 조회합니다. "
            "기본 구도는 근거리이며 결과 PNG는 기본적으로 한 번만 반환합니다."
        ),
        lifespan=lifespan,
    )
    app.add_middleware(RequestBodyLimitMiddleware)
    app.include_router(router)
    app.openapi = _openapi_without_auth(app)
    return app


api = create_app()
