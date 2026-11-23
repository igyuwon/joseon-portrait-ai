"""생성·조회·취소 엔드포인트.

가이드 §4.1의 경로와 §4.2의 상태를 그대로 따른다. HTTP 코드 ↔ 작업 상태 매핑은
가이드에서 "추가 확정 필요"로 남긴 부분이라, 여기서는 아래 방침을 **제안**으로
구현하고 주석에 근거를 남긴다.

  POST   202 Accepted  — 접수 성공(QUEUED)
         200 OK        — 입력 품질 불합격(INPUT_REJECTED). 오류가 아니라 정상적인
                         판정 결과이고 서비스가 재촬영 화면으로 분기해야 하므로
                         2xx + reason_code로 돌려준다.
         404           — 승인되지 않은 background_id / costume_id / style_id
         422           — 필수 필드 누락, 잘못된 Base64, 허용하지 않는 필드
         413           — 본문 초과
         429           — 대기열 포화
  GET    200           — 상태 조회(모든 상태)
         404           — 없는 job_id
  DELETE 202 Accepted  — 취소 확정(CANCELLED). 생성 중이어도 즉시 취소된다
         409           — 이미 종료된 작업
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status

from ..config.settings import get_settings
from .queue import (JobNotCancellableError, JobNotFoundError, QueueFullError)
from .schemas import (ApiError, CancelAccepted, GenerationAccepted, GenerationRequest,
                       GenerationResult, HealthResponse, ImagePayload, JobStatus,
                       ReasonCode, VmMetricsResponse)
from .security import require_api_key
from . import input_quality, system_metrics
from .preset_registry import (UnknownBackgroundError, UnknownCostumeError,
                                        UnknownStyleError, resolve)

router = APIRouter()

# VM 자원 지표 경로. 관리자 시스템이 세 AI 서버를 같은 방식으로 부른다(2026-11-23 요청).
VM_METRICS_PATH = "/api/v1/system/metrics"


def _store(request: Request):
    return request.app.state.job_store


def _require_ready(request: Request) -> None:
    """모델 적재가 끝나기 전에는 생성 접수를 받지 않는다(503 MODEL_LOADING).

    /health가 loading을 돌려주는 동안 백엔드는 요청을 보내지 않기로 했지만, 들어오더라도
    큐에 넣어 대기 시간 초과(QUEUE_TIMEOUT)로 흘려보내는 것보다 즉시 거절이 낫다.
    """
    worker = request.app.state.gpu_worker
    if worker.load_error is not None:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                            detail="MODEL_LOAD_FAILED")
    if not worker.ready.is_set():
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                            detail="MODEL_LOADING")


@router.post("/api/v1/generations",
             response_model=GenerationAccepted,
             status_code=status.HTTP_202_ACCEPTED,
             summary="근거리 인물 이미지 생성 접수",
             responses={
                 200: {"model": GenerationAccepted, "description": "입력 품질 거절 (INPUT_REJECTED)"},
                 400: {"model": ApiError, "description": "잘못된 Content-Length"},
                 401: {"model": ApiError, "description": "인증 실패"},
                 404: {"model": ApiError,
                       "description": "UNKNOWN_BACKGROUND / UNKNOWN_COSTUME / UNKNOWN_STYLE"},
                 413: {"model": ApiError, "description": "요청 본문 크기 초과"},
                 429: {"model": ApiError, "description": "QUEUE_FULL"},
                 503: {"model": ApiError, "description": "MODEL_LOADING (기동 직후 모델 적재 중)"},
             },
             dependencies=[Depends(require_api_key)])
def create_generation(payload: GenerationRequest, request: Request,
                      response: Response) -> GenerationAccepted:
    # CPU 이미지 검사·디코딩은 threadpool에서 실행해 상태 조회를 막지 않는다.
    _require_ready(request)
    settings = get_settings()
    store = _store(request)

    # 승인된 background_id·costume_id·style_id만 허용한다(§11 완료 정의 1번).
    # 명세 1.5절: 배경 → 의상 → 화풍 순서로 검사해 처음 틀린 것 하나만 404로 알린다.
    try:
        preset = resolve(payload.background_id, payload.costume_id, payload.style_id)
    except UnknownBackgroundError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND,
                            detail=ReasonCode.UNKNOWN_BACKGROUND.value) from None
    except UnknownCostumeError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND,
                            detail=ReasonCode.UNKNOWN_COSTUME.value) from None
    except UnknownStyleError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND,
                            detail=ReasonCode.UNKNOWN_STYLE.value) from None

    data = payload.face_image.decode()
    if len(data) > settings.security.max_request_bytes:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail="face_image too large")

    # 입력 품질 검사. 불합격이면 큐에 넣지 않으므로 GPU를 전혀 쓰지 않는다(§3.1).
    decoded, report = input_quality.validate(
        data, payload.face_image.mime_type, settings.input_quality,
        settings.security.allowed_mime_types)

    if decoded is None:
        job = store.record_rejected_input(
            background_id=preset.background_id.value, costume_id=preset.costume_id.value,
            style_id=preset.style_id, input_quality=report)
        response.status_code = status.HTTP_200_OK
        return GenerationAccepted(job_id=job.job_id, status=job.status,
                                  reason_code=job.reason_code)

    try:
        job = store.enqueue(
            background_id=preset.background_id.value, costume_id=preset.costume_id.value,
            style_id=preset.style_id, face_image=decoded.image,
            face_box=decoded.face_box, input_quality=report)
    except QueueFullError:
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                            detail=ReasonCode.QUEUE_FULL.value) from None

    # worker가 이미 실행을 시작했어도 접수 응답은 계약대로 QUEUED를 반환한다.
    return GenerationAccepted(job_id=job.job_id, status=JobStatus.QUEUED)


@router.get("/api/v1/generations/{job_id}",
            response_model=GenerationResult,
            summary="작업 상태 및 결과 조회",
            description="기본 설정에서는 결과 이미지를 한 번만 반환합니다. 수신 후 보관·전달하고 조회를 종료하세요.",
            responses={401: {"model": ApiError, "description": "인증 실패"},
                       404: {"model": ApiError, "description": "작업 없음"}},
            dependencies=[Depends(require_api_key)])
def get_generation(job_id: str, request: Request) -> GenerationResult:
    store = _store(request)
    try:
        job = store.read_result(
            job_id, include_rejected=get_settings().output_quality.return_rejected_image)
    except JobNotFoundError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND,
                            detail="job not found") from None

    result: ImagePayload | None = None
    if job.result_bytes is not None:
        result = ImagePayload.from_bytes(job.result_bytes, job.result_mime)

    return GenerationResult(
        job_id=job.job_id, status=job.status, reason_code=job.reason_code,
        input_quality=job.input_quality, output_quality=job.output_quality,
        result=result)


@router.delete("/api/v1/generations/{job_id}",
               response_model=CancelAccepted,
               status_code=status.HTTP_202_ACCEPTED,
               summary="작업 취소 요청",
               responses={401: {"model": ApiError, "description": "인증 실패"},
                          404: {"model": ApiError, "description": "작업 없음"},
                          409: {"model": ApiError, "description": "이미 종료된 작업"}},
               dependencies=[Depends(require_api_key)])
def cancel_generation(job_id: str, request: Request) -> CancelAccepted:
    store = _store(request)
    try:
        job = store.cancel(job_id)
    except JobNotFoundError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND,
                            detail="job not found") from None
    except JobNotCancellableError as exc:
        # 이미 끝난 작업. §4.3의 "SUCCEEDED와 취소의 경합" 처리다.
        raise HTTPException(status_code=status.HTTP_409_CONFLICT,
                            detail=f"job already finished: {exc}") from None
    return CancelAccepted(job_id=job.job_id, status=job.status)


@router.get("/health", response_model=HealthResponse,
            responses={503: {"model": HealthResponse,
                             "description": "모델 적재 중(loading) 또는 적재 실패(error)"}})
async def health(request: Request, response: Response) -> HealthResponse:
    queued, running = _store(request).counts()
    worker = request.app.state.gpu_worker
    if worker.load_error is not None:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return HealthResponse(status="error", model_loaded=False, queued=queued,
                              running=running, detail=worker.load_error)
    if not worker.ready.is_set():
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return HealthResponse(status="loading", model_loaded=False, queued=queued,
                              running=running)
    return HealthResponse(status="ok", model_loaded=True, queued=queued, running=running)


@router.get(VM_METRICS_PATH, response_model=VmMetricsResponse,
            summary="VM 자원 지표 조회",
            description="CPU·메모리·디스크·GPU·서버 프로세스 지표. 모델 적재 중에도 응답한다. "
                        "CPU 사용률을 재느라 응답까지 약 0.3초 걸린다.",
            responses={401: {"model": ApiError, "description": "인증 실패"}},
            dependencies=[Depends(require_api_key)])
def vm_metrics() -> VmMetricsResponse:
    # async가 아닌 def로 둔다. CPU 표본 대기와 nvidia-smi 호출이 threadpool에서 돌아
    # 상태 조회·접수를 막지 않는다.
    return VmMetricsResponse(**system_metrics.collect(get_settings().data_dir))
