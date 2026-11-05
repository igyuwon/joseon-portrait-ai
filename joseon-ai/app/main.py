"""FastAPI 진입점.

기동 시 프리셋 자산을 확인하고 GPU worker를 띄운다. 종료 시 worker를 정리한다.

로깅 주의(§8-3): 요청 본문을 로깅하지 않는다. uvicorn 액세스 로그에는 URL만 남고
본문은 남지 않지만, 리버스 프록시 쪽 본문 로깅도 꺼야 한다는 점을 배포 매뉴얼에
명시할 것.
"""
from __future__ import annotations

import copy
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI

from .api.routes import router
from .config import get_settings
from .queue import JobStore
from .security import RequestBodyLimitMiddleware
from .services.generator import build_generator
from .services.preset_registry import (list_backgrounds, list_costumes, list_styles,
                                       verify_assets)
from .workers.gpu_worker import GpuWorker

logger = logging.getLogger(__name__)

_LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"


def _configure_logging() -> None:
    """앱 로거(INFO)를 켜고, uvicorn 로그에도 시각을 붙인다.

    uvicorn은 자기 로거만 설정하므로 app.* 의 INFO(거절 사유 등)는 아무 데도 안 나갔고,
    액세스 로그에는 시각이 없어 로그만으로는 "언제" 거절됐는지 알 수 없었다(2026-11-05).
    """
    root = logging.getLogger()
    if not root.handlers:
        # 루트는 WARNING: INFO로 올리면 httpx·huggingface 같은 라이브러리 로그가 쏟아진다.
        logging.basicConfig(level=logging.WARNING, format=_LOG_FORMAT)
    logging.getLogger("app").setLevel(logging.INFO)
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        for handler in logging.getLogger(name).handlers:
            formatter = handler.formatter
            fmt = getattr(formatter, "_fmt", "") or ""
            if formatter is None or "asctime" in fmt:
                continue
            # uvicorn의 포매터(levelprefix·client_addr 등을 채우는 서브클래스)는 그대로 두고
            # 포맷 문자열 앞에 시각만 붙인다. 포매터를 바꿔 끼우면 그 필드들이 없어 깨진다.
            formatter._fmt = "%(asctime)s " + fmt
            formatter._style._fmt = formatter._fmt


@asynccontextmanager
async def lifespan(app: FastAPI):
    _configure_logging()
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
    logger.info("기동 완료. 배경 %s / 의상 %s / 화풍 %s",
                ", ".join(list_backgrounds()), ", ".join(list_costumes()),
                ", ".join(list_styles()))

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


app = create_app()
