"""FastAPI 진입점.

기동 시 프리셋 자산을 확인하고 GPU worker를 띄운다. 종료 시 worker를 정리한다.

로깅 주의(§8-3): 요청 본문을 로깅하지 않는다. uvicorn 액세스 로그에는 URL만 남고
본문은 남지 않지만, 리버스 프록시 쪽 본문 로깅도 꺼야 한다는 점을 배포 매뉴얼에
명시할 것.
"""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI

from .api.routes import router
from .config import get_settings
from .queue import JobStore
from .security import RequestBodyLimitMiddleware
from .services.generator import build_generator
from .services.preset_registry import list_presets, verify_assets
from .workers.gpu_worker import GpuWorker

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()

    missing = verify_assets()
    if missing:
        # 자산 누락은 런타임이 아니라 부팅에서 잡는다.
        raise RuntimeError(f"프리셋 자산이 없습니다: {', '.join(missing)}")

    if not settings.security.api_keys:
        logger.warning(
            "JOSEON_API_KEYS가 비어 있어 인증이 꺼져 있습니다(API 명세서 v0.1). "
            "서버를 내부망에서만 여십시오(가이드 §8-2).")
    if settings.use_stub_generator:
        logger.warning("StubGenerator로 동작합니다. 실제 추론이 수행되지 않습니다.")

    store = JobStore(max_queue_size=settings.queue.max_queue_size,
                     result_ttl_sec=settings.queue.result_ttl_sec,
                     discard_after_fetch=settings.queue.discard_after_fetch)
    worker = GpuWorker(store, build_generator(settings.use_stub_generator),
                       settings)
    worker.start()

    app.state.job_store = store
    app.state.gpu_worker = worker
    logger.info("기동 완료. 등록된 프리셋: %s", ", ".join(list_presets()))

    try:
        yield
    finally:
        worker.stop()


def create_app() -> FastAPI:
    app = FastAPI(
        title="조선시대의 나의 모습 — 이미지 합성 AI",
        version="0.1.0",
        description=(
            "얼굴 사진 1장 + 승인된 preset_id로 조선시대 인물 합성 이미지를 생성하는 "
            "비동기 작업 API. POST로 접수한 job_id를 GET으로 조회합니다. "
            "기본 구도는 근거리이며 결과 PNG는 기본적으로 한 번만 반환합니다."
        ),
        lifespan=lifespan,
    )
    app.add_middleware(RequestBodyLimitMiddleware)
    app.include_router(router)
    return app


app = create_app()
